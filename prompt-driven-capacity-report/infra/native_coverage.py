#!/usr/bin/env python3
"""Native OTel coverage check for the capacity lab (stdlib only, read-only).

For every Connect content item with a running process, checks that its CPU and memory
reach Prometheus only by the native path:

  content process --OTLP--> Connect's own collector --[OTLPEndpoint]--> lab collector
  (content spans with is_public=true)  (drops the rest, strips is_public)  (span -> series)

plus Connect's own server metrics. Per running item it needs:

  * content_memory_rss_bytes and content_cpu_{user,system}_seconds for the RUNNING job
    (job_key from GET /__api__/v1/system/processes), seen within --window;
  * labels content_name (= the Connect content name) and workload (= the item's tag under
    the "workload" category) on those series;
  * at least one Connect-native per-content series within --native-lookback:
    job_completion_total / job_duration_seconds_count or server spanmetrics
    (traces_span_metrics_calls_total) under --connect-selector.

Bypass checks (telemetry that went around Connect) fail the run too:

  * Tempo spans that still carry is_public (Connect deletes it before forwarding);
  * series under a posit-connect-content-* service name that are not span-derived
    (Connect drops content metrics before the [OTLPEndpoint]; span-derived series
    always carry content_guid);
  * a running process whose OTLP endpoint is the lab collector (--collector-ports)
    instead of Connect's own (reads /proc/<pid>/environ; sudo -n when needed;
    only the OTLP endpoint, CONTENT_NAME and WORKLOAD are kept, nothing is printed
    but host:port and those two names);
  * OTEL_EXPORTER_OTLP_* set in an item's content environment (names only).

Expected gaps, reported but not failing: rendered content (jupyter/rmd/quarto-static)
emits no content spans, so it has only Connect-native job metrics; static content has
no process. The exporter's connect_content_* series are never used for the verdict;
--compare-exporter prints them in a separate section labelled EXTERNAL.

    export CONNECT_SERVER=http://127.0.0.1:3939      # key: CONNECT_API_KEY or ~/.connect_api_key
    python3 infra/native_coverage.py                  # exit 0 pass, 1 unexpected gaps, 2 error
    python3 infra/native_coverage.py --wait 300       # retry every 15 s until pass or timeout
    python3 infra/native_coverage.py --compare-exporter --exclude '^smoke-'

Output names content items only; --show-guids adds GUID prefixes. Job keys and the API
key are never printed.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

RENDERED_MODES = {"jupyter-static", "rmd-static", "quarto-static"}
STATIC_MODES = {"static"}
CONTENT_SVC_RE = re.compile(r"^posit-connect-content-([0-9a-fA-F-]{36})$")
OTLP_ENDPOINT_VARS = ("OTEL_EXPORTER_OTLP_ENDPOINT", "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT",
                      "OTEL_EXPORTER_OTLP_METRICS_ENDPOINT", "OTEL_EXPORTER_OTLP_LOGS_ENDPOINT")
KEEP_ENV = set(OTLP_ENDPOINT_VARS) | {"CONTENT_NAME", "WORKLOAD", "CONNECT_CONTENT_GUID"}
REQUIRED = ("content_memory_rss_bytes", "content_cpu_user_seconds", "content_cpu_system_seconds")
# Span-derived series that only some apps produce (cache, search) and the content
# spanmetrics. Cumulative ones keep label sets from before a cutover until the collector
# restarts, so these are reported as notes, never as gaps.
OPTIONAL_DERIVED = ("cache_size_bytes", "cache_requests_total", "search_duration_milliseconds_count")


class Fail(Exception):
    pass


# ---------------------------------------------------------------- HTTP


def http_json(url: str, headers: dict | None = None, timeout: float = 30.0):
    req = urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.load(resp)


class Connect:
    def __init__(self, server: str, key: str) -> None:
        self.base = server.rstrip("/")
        self._h = {"Authorization": f"Key {key}"}

    def get(self, path: str, ok404: bool = False):
        try:
            return http_json(self.base + path, self._h)
        except urllib.error.HTTPError as e:
            if ok404 and e.code == 404:
                return None
            raise Fail(f"Connect GET {path.split('?')[0]} -> HTTP {e.code}") from None
        except urllib.error.URLError as e:
            raise Fail(f"Connect unreachable ({e.reason})") from None


class Prom:
    def __init__(self, url: str) -> None:
        self.url = url.rstrip("/")

    def query(self, q: str) -> list:
        u = f"{self.url}/api/v1/query?" + urllib.parse.urlencode({"query": q})
        try:
            data = http_json(u)
        except urllib.error.HTTPError as e:
            raise Fail(f"Prometheus query failed (HTTP {e.code}): {q}") from None
        except urllib.error.URLError as e:
            raise Fail(f"Prometheus unreachable ({e.reason})") from None
        if data.get("status") != "success":
            raise Fail(f"Prometheus query error: {data.get('error')}: {q}")
        return data["data"]["result"]


# ---------------------------------------------------------------- collection


def read_key() -> str:
    key = os.environ.get("CONNECT_API_KEY", "").strip()
    if not key:
        p = os.path.expanduser("~/.connect_api_key")
        if os.path.exists(p):
            with open(p) as fh:
                key = fh.read().strip()
    if not key:
        raise Fail("no API key: set CONNECT_API_KEY or create ~/.connect_api_key")
    return key


def fetch_procs(c: Connect) -> list:
    data = c.get("/__api__/v1/system/processes", ok404=True)
    if data is None:  # before 2026.11.0: the internal process map
        data = c.get("/__api__/metrics/procs")
    rows = data if isinstance(data, list) else (data or {}).get("results", [])
    out = []
    for r in rows:
        pid = r.get("pid")
        try:
            pid = int(pid) if pid not in (None, "") else None
        except (TypeError, ValueError):
            pid = None
        out.append({"guid": r.get("content_guid") or r.get("app_guid"),
                    "type": str(r.get("type") or ""), "job_key": r.get("job_key"),
                    "pid": pid if pid and pid > 0 else None})
    return [r for r in out if r["guid"]]


def fetch_workloads(c: Connect) -> dict:
    """guid -> sorted list of workload tag values (children of the "workload" category)."""
    tags = c.get("/__api__/v1/tags") or []
    cats = [t for t in tags if t.get("name", "").lower() == "workload" and not t.get("parent_id")]
    out: dict = {}
    for cat in cats:
        for child in (t for t in tags if t.get("parent_id") == cat["id"]):
            for item in c.get(f"/__api__/v1/tags/{child['id']}/content") or []:
                out.setdefault(item["guid"], []).append(child["name"])
    return {g: sorted(v) for g, v in out.items()}


def read_proc_env(pid: int) -> tuple:
    """(dict of KEEP_ENV vars, None) or ({}, reason). Everything else is dropped unread."""
    path = f"/proc/{pid}/environ"
    raw = None
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except PermissionError:
        try:
            r = subprocess.run(["sudo", "-n", "cat", path], capture_output=True, timeout=10)
            if r.returncode == 0:
                raw = r.stdout
            else:
                return {}, "not readable (no passwordless sudo)"
        except (OSError, subprocess.TimeoutExpired):
            return {}, "not readable"
    except FileNotFoundError:
        return {}, "pid not on this host"
    except OSError as e:
        return {}, f"not readable ({e.strerror})"
    env = {}
    for chunk in raw.split(b"\0"):
        k, sep, v = chunk.partition(b"=")
        if sep and k.decode(errors="replace") in KEEP_ENV:
            env[k.decode()] = v.decode(errors="replace")
    del raw
    return env, None


def series_by_guid(results: list) -> dict:
    out: dict = {}
    for r in results:
        g = r["metric"].get("content_guid")
        if g:
            out.setdefault(g, []).append({"labels": r["metric"], "value": float(r["value"][1])})
    return out


def scalar_by_guid(results: list) -> dict:
    return {r["metric"].get("content_guid"): float(r["value"][1]) for r in results
            if r["metric"].get("content_guid")}


def tempo_bypass(tempo: str, seconds: int) -> dict:
    now = int(time.time())
    q = "{ span.is_public != nil } | select(resource.service.name)"
    u = f"{tempo.rstrip('/')}/api/search?" + urllib.parse.urlencode(
        {"q": q, "start": now - seconds, "end": now, "limit": 50})
    try:
        data = http_json(u)
    except (urllib.error.URLError, OSError) as e:
        return {"checked": False, "error": str(getattr(e, "reason", e)), "traces": 0, "services": []}
    svcs = set()
    traces = data.get("traces") or []
    for t in traces:
        for ss in t.get("spanSets") or [t.get("spanSet") or {}]:
            for sp in ss.get("spans") or []:
                for a in sp.get("attributes") or []:
                    if a.get("key") == "service.name":
                        svcs.add(a.get("value", {}).get("stringValue", ""))
        if t.get("rootServiceName"):
            svcs.add(t["rootServiceName"])
    svcs.discard("<root span not yet received>")
    return {"checked": True, "error": None, "traces": len(traces), "services": sorted(svcs)}


def collect(args, c: Connect, p: Prom) -> dict:
    content = c.get("/__api__/v1/content") or []
    procs = fetch_procs(c)
    workloads = fetch_workloads(c)
    W, LB, sel = args.window, args.native_lookback, args.connect_selector
    req = {m: series_by_guid(p.query(f'last_over_time({m}{{content_guid!=""}}[{W}])')) for m in REQUIRED}
    rend = {m: series_by_guid(p.query(f'last_over_time({m}{{content_guid!=""}}[{args.render_lookback}])'))
            for m in REQUIRED}
    opt = {m: series_by_guid(p.query(
        f'count by (content_guid, job_key, content_name, workload) (last_over_time({m}{{content_guid!=""}}[{W}]))'))
        for m in OPTIONAL_DERIVED}
    opt["traces_span_metrics_calls_total (content)"] = series_by_guid(p.query(
        'count by (content_guid, content_name, workload) (last_over_time(traces_span_metrics_calls_total'
        f'{{service_name=~"posit-connect-content-.+",content_guid!=""}}[{W}]))'))
    cpu = {}
    for m in ("content_cpu_user_seconds", "content_cpu_system_seconds"):
        for g, v in scalar_by_guid(p.query(f'sum by (content_guid) (rate({m}{{content_guid!=""}}[{W}]))')).items():
            cpu[g] = cpu.get(g, 0.0) + v
    native = {
        "jobs": scalar_by_guid(p.query(
            f'count by (content_guid) (last_over_time({{__name__=~"job_completion_total|job_duration_seconds_count",'
            f'{sel},content_guid!=""}}[{LB}]))')),
        "server_spans": scalar_by_guid(p.query(
            f'count by (content_guid) (last_over_time(traces_span_metrics_calls_total{{{sel},content_guid!=""}}[{LB}]))')),
    }
    bypass_metrics = [{"metric": r["metric"].get("__name__"), "service_name": r["metric"].get("service_name"),
                       "series": int(float(r["value"][1]))}
                      for r in p.query('count by (__name__, service_name) ({service_name=~"posit-connect-content-.+",'
                                       'content_guid="",__name__!="target_info"})')]
    external = None
    if args.compare_exporter:  # EXTERNAL: connect-content-exporter, comparison only
        external = {
            "rss": scalar_by_guid(p.query("sum by (content_guid) (connect_content_rss_bytes)")),
            "cpu": scalar_by_guid(p.query(f"sum by (content_guid) (avg_over_time(connect_content_cpu_cores[{W}]))")),
        }
    tempo = tempo_bypass(args.tempo, args.tempo_window) if args.tempo else None
    return {"content": content, "procs": procs, "workloads": workloads, "req": req, "rend": rend, "opt": opt,
            "cpu": cpu, "native": native, "bypass_metrics": bypass_metrics, "external": external,
            "tempo": tempo}


# ---------------------------------------------------------------- evaluation


def kind_of(mode: str) -> str:
    if mode in STATIC_MODES:
        return "static"
    if mode in RENDERED_MODES:
        return "rendered"
    return "interactive"


SHORT = {"content_memory_rss_bytes": "rss", "content_cpu_user_seconds": "cpu_user",
         "content_cpu_system_seconds": "cpu_system"}


def add_gap(row: dict, msg: str, metric: str | None = None) -> None:
    """Collect a gap; the same message for several metrics prints once with the list."""
    ms = row["_g"].setdefault(msg, [])
    if metric and SHORT.get(metric, metric) not in ms:
        ms.append(SHORT.get(metric, metric))


def check_labels(row: dict, series: list, name: str, wl: list, metric: str) -> tuple:
    """Return (content_name ok, workload ok) for the series of the running jobs."""
    names = {s["labels"].get("content_name") for s in series}
    wls = {s["labels"].get("workload") for s in series}
    n_ok = names == {name}
    if None in names:
        add_gap(row, "content_name label missing", metric)
    elif not n_ok:
        add_gap(row, f"content_name={','.join(sorted(n for n in names if n))}, Connect name is {name}", metric)
    if not wl:
        if wls != {None}:
            add_gap(row, f"workload label {','.join(sorted(w for w in wls if w))} but no workload tag", metric)
        else:
            add_gap(row, "item has no workload tag, so no workload label")
        w_ok = False
    elif len(wl) > 1:
        add_gap(row, f"item has {len(wl)} workload tags ({','.join(wl)})")
        w_ok = False
    else:
        w_ok = wls == {wl[0]}
        if None in wls:
            add_gap(row, f"workload label missing (tag {wl[0]})", metric)
        elif not w_ok:
            add_gap(row, f"workload={','.join(sorted(w for w in wls if w))}, tag is {wl[0]}", metric)
    return n_ok, w_ok


def evaluate(args, d: dict) -> dict:
    inc = re.compile(args.include) if args.include else None
    exc = re.compile(args.exclude) if args.exclude else None
    ports = {int(x) for x in args.collector_ports.split(",") if x.strip()}
    procs_by: dict = {}
    for r in d["procs"]:
        procs_by.setdefault(r["guid"], []).append(r)
    rows, idle, bypass = [], [], []
    env_overrides = []
    c = d["_client"]
    for item in sorted(d["content"], key=lambda i: i.get("name") or ""):
        name, guid, mode = item.get("name") or "", item["guid"], item.get("app_mode") or "unknown"
        if (inc and not inc.search(name)) or (exc and exc.search(name)):
            continue
        kind = kind_of(mode)
        wl = d["workloads"].get(guid, [])
        running = procs_by.get(guid, [])
        nat_jobs = int(d["native"]["jobs"].get(guid, 0))
        nat_spans = int(d["native"]["server_spans"].get(guid, 0))
        row = {"name": name, "guid": guid, "mode": mode, "kind": kind, "workload_tag": ",".join(wl) or None,
               "otel_enabled": item.get("otel_enabled"), "procs": len(running), "reporting": 0,
               "rss_bytes": None, "cpu_cores": None, "content_name_ok": None, "workload_ok": None,
               "native_jobs": nat_jobs, "native_server_spans": nat_spans,
               "gaps": [], "expected": [], "notes": [], "verbose": [], "_g": {}}
        (idle if not running else rows).append(row)
        if kind != "static":
            env_names = c.get(f"/__api__/v1/content/{guid}/environment", ok404=True) or []
            over = sorted(n for n in env_names if n.startswith("OTEL_EXPORTER_OTLP"))
            if over:
                env_overrides.append(name)
                add_gap(row, f"content env sets {','.join(over)}: can route spans around Connect")
            if running and kind == "interactive" and not {"CONTENT_NAME", "WORKLOAD"} <= set(env_names):
                row["notes"].append("content env lacks CONTENT_NAME/WORKLOAD")
        if kind == "rendered":
            # A render is short-lived: judge it by the series of its renders within
            # --render-lookback, running or not, not by the running job.
            if not (nat_jobs or nat_spans):
                add_gap(row, f"no Connect-native job metrics in {args.native_lookback}")
            ss_all = {m: d["rend"][m].get(guid, []) for m in REQUIRED}
            if any(ss_all.values()):
                row["native_render"] = True
                for m in REQUIRED:
                    if not ss_all[m]:
                        add_gap(row, f"no native series from renders in {args.render_lookback}", m)
                        continue
                    n_ok, w_ok = check_labels(row, ss_all[m], name, wl, m)
                    row["content_name_ok"] = n_ok if row["content_name_ok"] is None else (row["content_name_ok"] and n_ok)
                    row["workload_ok"] = w_ok if row["workload_ok"] is None else (row["workload_ok"] and w_ok)
                rss = ss_all["content_memory_rss_bytes"]
                row["rss_bytes"] = max(s["value"] for s in rss) if rss else None
                row["reporting"] = len({s["labels"].get("job_key") for s in rss})
                row["notes"].append(f"native series from {row['reporting']} render(s) in the last "
                                    f"{args.render_lookback}; rss = the largest last sample")
            else:
                row["expected"].append(f"rendered: no content spans in the last {args.render_lookback}, "
                                       "Connect-native job metrics only")
            if item.get("otel_enabled") is not True:
                row["notes"].append("otel_enabled is not true")
            continue
        if not running:
            if kind == "static":
                row["expected"].append("static: no process to measure")
            else:
                row["notes"].append("not running (no process to measure)")
            continue
        if kind == "interactive" and item.get("otel_enabled") is not True:
            add_gap(row, "otel_enabled is not true: Connect injects no OTel SDK")
        if not (nat_jobs or nat_spans):
            add_gap(row, f"no Connect-native per-content series in {args.native_lookback}")
        run_keys = {r["job_key"] for r in running if r["job_key"]}
        for m in REQUIRED:
            ss = d["req"][m].get(guid, [])
            cur = [s for s in ss if s["labels"].get("job_key") in run_keys]
            if m == "content_memory_rss_bytes":
                row["reporting"] = len({s["labels"].get("job_key") for s in cur})
                row["rss_bytes"] = sum(s["value"] for s in cur) if cur else None
            if not ss:
                if kind == "interactive":
                    add_gap(row, f"no native series in the last {args.window}", m)
                continue
            if not cur:
                add_gap(row, "series only from older processes, the running one is not reporting", m)
                continue
            n_ok, w_ok = check_labels(row, cur, name, wl, m)
            row["content_name_ok"] = n_ok if row["content_name_ok"] is None else (row["content_name_ok"] and n_ok)
            row["workload_ok"] = w_ok if row["workload_ok"] is None else (row["workload_ok"] and w_ok)
        if guid in d["cpu"] and row["reporting"]:
            row["cpu_cores"] = d["cpu"][guid]
        if row["reporting"] and row["reporting"] < len(run_keys):
            row["notes"].append(f"{row['reporting']} of {len(run_keys)} running processes reporting")
        if len(running) > 1 and kind == "interactive":
            row["notes"].append(f"{len(running)} processes running")
        for m, by in d["opt"].items():
            ss = by.get(guid, [])
            if ss and not any(s["labels"].get("content_name") and s["labels"].get("workload") for s in ss):
                row["verbose"].append(f"{m}: no series with both labels yet")
        if not args.no_proc_env:
            stale_env = set()
            for r in running:
                if not r["pid"]:
                    continue
                env, why = read_proc_env(r["pid"])
                if why:
                    row["notes"].append(f"process env not checked: {why}")
                    continue
                if env.get("CONNECT_CONTENT_GUID") not in (None, guid):
                    row["notes"].append("process env not checked: pid belongs to other content")
                    continue
                for var in OTLP_ENDPOINT_VARS:
                    val = env.get(var)
                    if not val:
                        continue
                    u = urllib.parse.urlsplit(val)
                    port = u.port or (443 if u.scheme == "https" else 80)
                    if port in ports or u.hostname not in ("127.0.0.1", "localhost", "::1"):
                        add_gap(row, f"process {var} -> {u.hostname}:{port} (not Connect's collector)")
                        bypass.append(name)
                if kind == "interactive":
                    for var, want in (("CONTENT_NAME", name), ("WORKLOAD", wl[0] if len(wl) == 1 else None)):
                        if want and env.get(var) != want:
                            stale_env.add(f"{var}={env.get(var) or '(unset)'}")
            if stale_env:
                row["notes"].append(f"running process has {', '.join(sorted(stale_env))}: it started before "
                                    "the content env was set, restart it")
    for r in rows + idle:
        r["gaps"] = [f"{m} ({', '.join(ms)})" if ms else m for m, ms in r.pop("_g").items()]

    checks = []
    t = d["tempo"]
    if t is None:
        checks.append({"name": "traces", "ok": True, "text": "Tempo check skipped (--tempo '')"})
    elif not t["checked"]:
        checks.append({"name": "traces", "ok": False, "text": f"Tempo not reachable ({t['error']})"})
    else:
        names = [svc_name(s, d["content"]) for s in t["services"]]
        checks.append({"name": "traces", "ok": t["traces"] == 0,
                       "text": f"spans still carrying is_public in the last {args.tempo_window}s: "
                               f"{t['traces']} traces" + (f" ({', '.join(names)})" if names else "")})
    bm = d["bypass_metrics"]
    checks.append({"name": "metrics", "ok": not bm,
                   "text": f"non-span series under posit-connect-content-* service names: {len(bm)}"
                           + (" (" + ", ".join(f"{b['metric']}@{svc_name(b['service_name'], d['content'])}"
                                               for b in bm[:8]) + ")" if bm else "")})
    if not args.no_proc_env:
        checks.append({"name": "process env", "ok": not bypass,
                       "text": "running processes whose OTLP endpoint is not Connect's collector: "
                               f"{len(set(bypass))}" + (f" ({', '.join(sorted(set(bypass)))})" if bypass else "")})
    checks.append({"name": "content env", "ok": not env_overrides,
                   "text": f"items with OTEL_EXPORTER_OTLP_* in their content env: {len(env_overrides)}"
                           + (f" ({', '.join(env_overrides)})" if env_overrides else "")})
    # Per-item gaps already cover the process-env and content-env checks.
    failed_checks = sum(1 for ch in checks if not ch["ok"] and ch["name"] in ("traces", "metrics"))
    gap_items = sum(1 for r in rows + idle if r["gaps"])
    for r in rows:
        r["verdict"] = "GAP" if r["gaps"] else "EXPECTED GAP" if r["expected"] else "NATIVE"
    for r in idle:
        r["verdict"] = ("GAP" if r["gaps"] else "EXPECTED GAP" if r["expected"]
                        else "NATIVE (last render)" if r.get("native_render") else "IDLE")
    return {"rows": rows, "idle": idle, "checks": checks, "gap_items": gap_items,
            "findings": sum(len(r["gaps"]) for r in rows + idle) + failed_checks,
            "unexpected": gap_items + failed_checks}


def svc_name(svc: str, content: list) -> str:
    m = CONTENT_SVC_RE.match(svc or "")
    if not m:
        return svc or "?"
    g = m.group(1)
    return next((i.get("name") for i in content if i["guid"] == g), f"deleted content {g[:8]}")


# ---------------------------------------------------------------- output


def fmt_mib(b):
    return "-" if b is None else f"{b / 1048576:.0f}"


def fmt_cpu(c):
    return "-" if c is None else f"{c:.2f}"


def fmt_ok(v):
    return "-" if v is None else ("ok" if v else "BAD")


def render(args, d: dict, res: dict) -> str:
    out = []
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    out.append(f"Native OTel coverage  {now}  window {args.window}, Connect-native lookback {args.native_lookback}")
    out.append("Native sources: span-derived series from Connect-forwarded content spans; Connect server "
               f"metrics ({args.connect_selector}). connect_content_* (exporter) is not used.")
    g = (lambda r: f" {r['guid'][:8]}") if args.show_guids else (lambda r: "")
    hdr = (f"{'content':<26} {'mode':<15} {'workload tag':<12} {'procs':>5} {'rss MiB':>8} {'cpu':>6} "
           f"{'name lbl':>8} {'wl lbl':>6} {'connect-native':>16}  verdict")
    out.append("\nRUNNING CONTENT (has a process now)")
    out.append(hdr)
    for r in res["rows"]:
        procs = f"{r['reporting']}/{r['procs']}"
        cn = f"jobs={r['native_jobs']} spans={r['native_server_spans']}"
        out.append(f"{(r['name'] + g(r))[:26]:<26} {r['mode'][:15]:<15} {(r['workload_tag'] or '-')[:12]:<12} "
                   f"{procs:>5} {fmt_mib(r['rss_bytes']):>8} {fmt_cpu(r['cpu_cores']):>6} "
                   f"{fmt_ok(r['content_name_ok']):>8} {fmt_ok(r['workload_ok']):>6} {cn:>16}  {r['verdict']}")
    if res["idle"]:
        out.append("\nNOT RUNNING")
        for r in res["idle"]:
            why = "; ".join(r["expected"] + r["notes"]) or "-"
            cn = f"jobs={r['native_jobs']} spans={r['native_server_spans']}"
            out.append(f"{(r['name'] + g(r))[:26]:<26} {r['mode'][:15]:<15} {(r['workload_tag'] or '-')[:12]:<12} "
                       f"{cn:>16}  {r['verdict']}: {why}")
    out.append("\nBYPASS CHECKS (content telemetry that did not pass through Connect)")
    for ch in res["checks"]:
        out.append(f"  {'ok ' if ch['ok'] else 'BAD'}  {ch['name']:<12} {ch['text']}")
    details = [(r, x) for r in res["rows"] + res["idle"] for x in r["gaps"]]
    if details:
        out.append("\nUNEXPECTED GAPS")
        out.extend(f"  - {r['name']}: {x}" for r, x in details)
    notes = [(r, x) for r in res["rows"]
             for x in r["notes"] + r["expected"] + (r["verbose"] if args.verbose else [])]
    if notes:
        out.append("\nNOTES")
        out.extend(f"  - {r['name']}: {x}" for r, x in notes)
    if d["external"] is not None:
        out.append("\nEXTERNAL COMPARISON: connect-content-exporter (/proc), NOT native, not used for the verdict")
        out.append(f"{'content':<26} {'native rss MiB':>14} {'EXTERNAL rss MiB':>16} {'native cpu':>10} {'EXTERNAL cpu':>12}")
        for r in res["rows"]:
            er, ec = d["external"]["rss"].get(r["guid"]), d["external"]["cpu"].get(r["guid"])
            out.append(f"{r['name'][:26]:<26} {fmt_mib(r['rss_bytes']):>14} {fmt_mib(er):>16} "
                       f"{fmt_cpu(r['cpu_cores']):>10} {fmt_cpu(ec):>12}")
    native = sum(1 for r in res["rows"] if r["verdict"] == "NATIVE")
    expected = sum(1 for r in res["rows"] + res["idle"] if r["verdict"] == "EXPECTED GAP")
    verdict = "PASS" if res["unexpected"] == 0 else "FAIL"
    bad = sum(1 for ch in res["checks"] if not ch["ok"] and ch["name"] in ("traces", "metrics"))
    out.append(f"\nSUMMARY: running {len(res['rows'])}, native {native}, expected gaps {expected}, "
               f"items with unexpected gaps {res['gap_items']}, failed bypass checks {bad} -> {verdict}")
    return "\n".join(out)


def run_once(args, c: Connect, p: Prom) -> tuple:
    d = collect(args, c, p)
    d["_client"] = c
    return d, evaluate(args, d)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--connect", default=os.environ.get("CONNECT_SERVER", "http://127.0.0.1:3939"))
    ap.add_argument("--prom", default="http://127.0.0.1:9090")
    ap.add_argument("--tempo", default="http://127.0.0.1:3200", help="'' skips the trace bypass check")
    ap.add_argument("--window", default="3m", help="freshness window for content series (default 3m)")
    ap.add_argument("--native-lookback", default="24h", help="lookback for Connect-native series (default 24h)")
    ap.add_argument("--render-lookback", default="1h",
                    help="rendered content: lookback for series from its renders (default 1h)")
    ap.add_argument("--tempo-window", type=int, default=900, help="seconds searched for is_public spans")
    ap.add_argument("--connect-selector", default='service_name="posit-connect"',
                    help="selects one copy of Connect's metrics (default the OTLP copy)")
    ap.add_argument("--include", help="regex: only content names matching it")
    ap.add_argument("--exclude", help="regex: skip content names matching it")
    ap.add_argument("--collector-ports", default="4317,4318",
                    help="lab collector ports a content process must not export to")
    ap.add_argument("--no-proc-env", action="store_true", help="skip the /proc/<pid>/environ check")
    ap.add_argument("--compare-exporter", action="store_true",
                    help="also print the exporter's connect_content_* values, labelled EXTERNAL")
    ap.add_argument("--show-guids", action="store_true", help="print GUID prefixes next to names")
    ap.add_argument("--verbose", action="store_true", help="also note optional span-derived series without labels")
    ap.add_argument("--wait", type=int, default=0, help="retry for up to N seconds until no unexpected gaps")
    ap.add_argument("--interval", type=int, default=15)
    ap.add_argument("--json", metavar="PATH", help="also write the result as JSON")
    args = ap.parse_args()
    try:
        c, p = Connect(args.connect, read_key()), Prom(args.prom)
        deadline = time.time() + args.wait
        while True:
            d, res = run_once(args, c, p)
            if res["unexpected"] == 0 or time.time() + args.interval > deadline:
                break
            who = sorted({r["name"] for r in res["rows"] + res["idle"] if r["gaps"]})
            print(f"waiting: {res['unexpected']} unexpected gaps ({', '.join(who) or 'bypass checks'}); "
                  f"retry in {args.interval}s", file=sys.stderr, flush=True)
            time.sleep(args.interval)
    except Fail as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    print(render(args, d, res))
    if args.json:
        safe = {k: v for k, v in res.items()}
        with open(args.json, "w") as fh:
            json.dump(safe, fh, indent=1, default=str)
    return 0 if res["unexpected"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
