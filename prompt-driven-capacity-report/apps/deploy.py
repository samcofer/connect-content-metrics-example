#!/usr/bin/env python3
# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = ["requests>=2.31", "rsconnect-python>=1.30", "posit-sdk>=0.17"]
# ///
"""Deploy (or delete) the capacity-report stand-in apps on Posit Connect.

    export CONNECT_SERVER=https://connect.example.com CONNECT_API_KEY=...   # admin key
    uv run apps/deploy.py                          # deploy the five core apps
    uv run apps/deploy.py --title-prefix demo-telemetry- --apps search-svc geo-svc
    uv run apps/deploy.py --only resource-burner   # opt-in sixth app, nothing else touched
    uv run apps/deploy.py --delete --only resource-burner   # delete just that app
    uv run apps/deploy.py --delete                 # delete everything in out/deployed.json

resource-burner (steady BURN_MB / BURN_CORES load, "workload: analytics") is not part
of the default set; deploy it with --only/--apps. A partial delete (--only/--apps) also
removes any workload child tag (e.g. "analytics") that no remaining content uses.

Per app it: creates (or reuses, by name) the content item, PATCHes runtime settings
(min/max processes, max_conns_per_process, idle_timeout) plus otel_enabled and
metrics_collection_enabled BEFORE the first bundle so the first process starts with
Traces on, sets the content environment CONTENT_NAME (the content name) and WORKLOAD
(the workload tag value) that labcommon puts on every span as content.name and
workload, deploys the bundle with rsconnect-python (--guid), tags it
"workload: production|dev-test|analytics", schedules nightly-batch every 15 minutes (posit-sdk
content.schedule, the experimental schedule API), and writes out/deployed.json.

Equivalent without PEP 723:
    uv run --python 3.12 --with rsconnect-python --with posit-sdk --with requests apps/deploy.py
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import time
import warnings

import requests

HERE = pathlib.Path(__file__).resolve().parent
OUT = HERE / "out" / "deployed.json"
sys.path.insert(0, str(HERE))
import sync_shared  # noqa: E402

RUNTIME = {"min_processes": 1, "max_processes": 1, "idle_timeout": 3600}
APPS = {
    "search-svc": {"kind": "fastapi", "workload": "production", "max_conns_per_process": 50},
    "geo-svc": {"kind": "fastapi", "workload": "production", "max_conns_per_process": 50},
    "lookup-svc": {"kind": "fastapi", "workload": "production", "max_conns_per_process": 4},
    "sandbox-dev": {"kind": "fastapi", "workload": "dev-test", "max_conns_per_process": 50},
    "nightly-batch": {"kind": "notebook", "workload": "production", "schedule_minutes": 15},
    "resource-burner": {"kind": "fastapi", "workload": "analytics", "max_conns_per_process": 10},
}
DEFAULT_APPS = ["search-svc", "geo-svc", "lookup-svc", "sandbox-dev", "nightly-batch"]
TAG_PARENT = "workload"


class Connect:
    def __init__(self, server: str, key: str, verify: bool = True) -> None:
        self.base = server.rstrip("/") + "/__api__/"
        self.s = requests.Session()
        self.s.headers["Authorization"] = f"Key {key}"
        self.s.verify = verify

    def req(self, method: str, path: str, ok=(200, 201, 204), **kw):
        r = self.s.request(method, self.base + path, timeout=60, **kw)
        if r.status_code not in ok:
            raise RuntimeError(f"{method} {path} -> {r.status_code}: {r.text[:300]}")
        return r.json() if r.content and "json" in r.headers.get("content-type", "") else None


def slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "-", text).strip("-")[:64]


def ensure_tags(c: Connect, state: dict, apps) -> dict:
    """Return {workload value: tag id} (only the values `apps` need) under 'workload'."""
    tags = c.req("GET", "v1/tags") or []
    parent = next((t for t in tags if t["name"] == TAG_PARENT and not t.get("parent_id")), None)
    if parent is None:
        parent = c.req("POST", "v1/tags", json={"name": TAG_PARENT})
        state["created_tag_ids"].append(parent["id"])
    out = {}
    for value in sorted({APPS[a]["workload"] for a in apps}):
        child = next((t for t in tags if t["name"] == value and t.get("parent_id") == parent["id"]), None)
        if child is None:
            child = c.req("POST", "v1/tags", json={"name": value, "parent_id": parent["id"]})
            if parent["id"] not in state["created_tag_ids"]:
                state["created_tag_ids"].append(child["id"])
        out[value] = child["id"]
    return out


def find_or_create(c: Connect, me: dict, name: str, title: str, app: str) -> dict:
    found = c.req("GET", "v1/content", params={"name": name, "owner_guid": me["guid"]}) or []
    if found:
        return found[0]
    return c.req("POST", "v1/content", json={
        "name": name, "title": title,
        "description": f"Capacity-report stand-in app ({app}). Safe to delete."})


def settings_for(spec: dict) -> dict:
    body = {"otel_enabled": True, "metrics_collection_enabled": True}
    if spec["kind"] == "fastapi":
        body.update(RUNTIME, max_conns_per_process=spec["max_conns_per_process"])
    return body


def rsconnect_deploy(app: str, spec: dict, guid: str, title: str, args) -> None:
    exe = shutil.which("rsconnect", path=os.path.dirname(sys.executable)) or "rsconnect"
    cmd = [exe, "deploy", spec["kind"], "--guid", guid, "--title", title]
    if args.insecure:
        cmd.append("--insecure")
    d = HERE / app
    if spec["kind"] == "fastapi":
        cmd += ["--entrypoint", "app:app", str(d)]
    else:
        cmd += [str(d / f"{app}.ipynb"), str(d / "labcommon.py"), str(d / ".python-version")]
    # rsconnect reads CONNECT_SERVER / CONNECT_API_KEY from the environment (no key on argv).
    print(f"[{app}] rsconnect deploy {spec['kind']} --guid {guid}", flush=True)
    subprocess.run(cmd, check=True, cwd=d, env={**os.environ, "CONNECT_SERVER": args.server,
                                                 "CONNECT_API_KEY": args.api_key})


def reap_stale_jobs(c: Connect, guid: str, app: str, wait_s: float = 20) -> None:
    """Keep only the newest running app process (all apps here run max_processes=1).

    Observed on 2026.11.1: a deploy leaves the bundle-validation worker (served under
    /content/<guid>/_bundleN) running next to the live one until idle_timeout, so the
    per-content RSS and CPU read double for up to an hour after every deploy.
    """
    deadline = time.time() + wait_s
    while True:
        jobs = [j for j in c.req("GET", f"v1/content/{guid}/jobs") or []
                if j.get("status") == 0 and str(j.get("tag", "")).startswith("run_")]
        if len(jobs) > 1 or time.time() > deadline:
            break
        time.sleep(3)
    jobs.sort(key=lambda j: j.get("start_time") or "")
    for j in jobs[:-1]:
        c.req("DELETE", f"v1/content/{guid}/jobs/{j['key']}", ok=(200, 204, 404, 409))
        print(f"[{app}] stopped stale job {j['key']} (started {j.get('start_time')})", flush=True)


def schedule(args, guid: str, minutes: int) -> dict:
    from posit import connect  # experimental schedule API (posit-sdk >= 0.17)

    client = connect.Client(url=args.server, api_key=args.api_key)
    if args.insecure:
        client.session.verify = False
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", FutureWarning)
        sched = client.content.get(guid).schedule.create(type="minute", n=minutes, timezone="UTC")
    return {k: sched.get(k) for k in ("id", "type", "schedule", "next_run", "activate")}


def parse_env(pairs) -> dict:
    out = {}
    for p in pairs or []:
        k, _, v = p.partition("=")
        out[k] = v
    return out


def save(state: dict, rec: dict) -> None:
    state["items"] = [i for i in state["items"] if i["guid"] != rec["guid"]] + [rec]
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(state, indent=2) + "\n")


def deploy(args) -> int:
    sync_shared.sync()
    c = Connect(args.server, args.api_key, verify=not args.insecure)
    me = c.req("GET", "v1/user")
    state = json.loads(OUT.read_text()) if OUT.exists() else {}
    if state.get("server") != args.server or state.get("deleted_at"):
        state = {}
    state = {"server": args.server, "deployed_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
             "title_prefix": args.title_prefix, "items": state.get("items", []),
             "created_tag_ids": state.get("created_tag_ids", [])}
    tag_ids = ensure_tags(c, state, args.apps)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(state, indent=2) + "\n")  # persist created tag ids early
    global_env = parse_env(args.env)
    for app in args.apps:
        spec = APPS[app]
        title = f"{args.title_prefix}{app}"
        item = find_or_create(c, me, slug(title), title, app)
        guid = item["guid"]
        rec = {"app": app, "guid": guid, "name": item["name"], "title": title}
        save(state, rec)  # recorded before anything can fail, so --delete can clean up
        c.req("PATCH", f"v1/content/{guid}", json=settings_for(spec))
        # CONTENT_NAME / WORKLOAD become the content.name / workload span attributes
        # (labcommon). Set before the bundle, so every process the deploy starts has them.
        # Connect 2026.11.1 also restarts the item's processes itself whenever this PATCH
        # adds, changes or removes a variable (an unchanged re-run restarts nothing).
        env = {"CONTENT_NAME": item["name"], "WORKLOAD": spec["workload"], **global_env,
               **parse_env(a.split(":", 1)[1] for a in (args.app_env or [])
                           if a.split(":", 1)[0] == app)}
        # Set via the content API (keeps values off argv); retried because a
        # just-created item intermittently returned 500 here on 2026.11.1.
        for attempt in range(6):
            try:
                c.req("PATCH", f"v1/content/{guid}/environment",
                      json=[{"name": k, "value": v} for k, v in env.items()])
                break
            except RuntimeError:
                if attempt == 5:
                    raise
                time.sleep(3)
        rsconnect_deploy(app, spec, guid, title, args)
        c.req("PATCH", f"v1/content/{guid}", json=settings_for(spec))  # re-assert after deploy
        if spec["kind"] == "fastapi" and RUNTIME["max_processes"] == 1:
            reap_stale_jobs(c, guid, app)
        c.req("POST", f"v1/content/{guid}/tags", ok=(200, 201, 204, 409),
              json={"tag_id": tag_ids[spec["workload"]]})
        sched = schedule(args, guid, spec["schedule_minutes"]) if spec.get("schedule_minutes") and not args.no_schedule else None
        got = c.req("GET", f"v1/content/{guid}")
        rec = {"app": app, "guid": guid, "name": got["name"], "title": got["title"],
               "kind": spec["kind"], "workload": spec["workload"], "content_url": got.get("content_url"),
               "dashboard_url": got.get("dashboard_url"), "env_names": sorted(env),
               "settings": {k: got.get(k) for k in settings_for(spec)}, "schedule": sched}
        save(state, rec)
        print(f"[{app}] {guid} {json.dumps(rec['settings'])} schedule={bool(sched)}", flush=True)
    print(f"wrote {OUT}")
    return 0


def prune_tags(c: Connect, state: dict, workloads: set, deleted_apps: list) -> None:
    """Delete workload child tags left unused after a partial delete.

    A tag goes only if no content carries it AND either this script created it or no
    other app in APPS uses that workload value (e.g. "analytics" is resource-burner's).
    """
    tags = c.req("GET", "v1/tags") or []
    parent = next((t for t in tags if t["name"] == TAG_PARENT and not t.get("parent_id")), None)
    if parent is None:
        return
    for value in sorted(workloads):
        child = next((t for t in tags if t["name"] == value and t.get("parent_id") == parent["id"]), None)
        if child is None:
            continue
        if c.req("GET", f"v1/tags/{child['id']}/content"):
            print(f"kept tag {value} ({child['id']}): still in use")
            continue
        others = {a for a, s in APPS.items() if s["workload"] == value} - set(deleted_apps)
        if child["id"] in state.get("created_tag_ids", []) or not others:
            c.req("DELETE", f"v1/tags/{child['id']}", ok=(200, 204, 404))
            state["created_tag_ids"] = [t for t in state.get("created_tag_ids", []) if t != child["id"]]
            print(f"deleted tag {value} ({child['id']})")


def delete(args) -> int:
    if not OUT.exists():
        print(f"nothing to delete ({OUT} missing)")
        return 0
    state = json.loads(OUT.read_text())
    c = Connect(args.server or state["server"], args.api_key, verify=not args.insecure)
    partial = args.apps_given
    workloads, apps_done = set(), []
    for item in state.get("items", []):
        if (partial and item["app"] not in args.apps) or item.get("deleted"):
            continue
        c.req("DELETE", f"v1/content/{item['guid']}", ok=(200, 204, 404))
        item["deleted"] = True
        workloads.add(APPS.get(item["app"], {}).get("workload"))
        apps_done.append(item["app"])
        print(f"deleted {item['app']} {item['guid']}")
        shutil.rmtree(HERE / item["app"] / "rsconnect-python", ignore_errors=True)
    if partial and any(not i.get("deleted") for i in state.get("items", [])):
        # others remain: drop the deleted records (a redeploy gets a new GUID) and prune tags
        state["items"] = [i for i in state["items"] if not i.get("deleted")]
        prune_tags(c, state, workloads - {None}, apps_done)
    elif all(i.get("deleted") for i in state.get("items", [])):
        for tag_id in reversed(state.get("created_tag_ids", [])):
            c.req("DELETE", f"v1/tags/{tag_id}", ok=(200, 204, 404))
            print(f"deleted tag {tag_id}")
        state["created_tag_ids"] = []
        state["deleted_at"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    OUT.write_text(json.dumps(state, indent=2) + "\n")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--server", default=os.environ.get("CONNECT_SERVER", ""))
    ap.add_argument("--api-key", default=os.environ.get("CONNECT_API_KEY", ""), help=argparse.SUPPRESS)
    ap.add_argument("--apps", nargs="+", choices=list(APPS), default=None,
                    help="apps to act on (default: the five core apps; --delete: everything recorded)")
    ap.add_argument("--only", metavar="NAME[,NAME]", help="comma-separated alternative to --apps")
    ap.add_argument("--title-prefix", default="", help='e.g. "demo-telemetry-"')
    ap.add_argument("--env", action="append", metavar="KEY=VAL", help="env var for every app (repeatable)")
    ap.add_argument("--app-env", action="append", metavar="APP:KEY=VAL", help="env var for one app (repeatable)")
    ap.add_argument("--no-schedule", action="store_true", help="skip the nightly-batch schedule")
    ap.add_argument("--insecure", action="store_true", help="skip TLS verification")
    ap.add_argument("--delete", action="store_true", help="delete the content in out/deployed.json")
    args = ap.parse_args()
    if not args.api_key or (not args.server and not args.delete):
        ap.error("CONNECT_SERVER and CONNECT_API_KEY must be set")
    if args.only:
        names = [n.strip() for n in args.only.split(",") if n.strip()]
        bad = [n for n in names if n not in APPS]
        if bad or not names:
            ap.error(f"--only: unknown app(s) {bad or names}; choose from {', '.join(APPS)}")
        args.apps = list(dict.fromkeys((args.apps or []) + names))
    args.apps_given = args.apps is not None
    if args.apps is None:
        args.apps = list(DEFAULT_APPS)
    return delete(args) if args.delete else deploy(args)


if __name__ == "__main__":
    sys.exit(main())
