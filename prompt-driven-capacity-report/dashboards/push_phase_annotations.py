#!/usr/bin/env python3
"""Draw the load-generator phases on the capacity dashboard as Grafana region annotations.

Reads load/out/timeline.json ({"phases":[{"name","start","end","concurrency","scenario","notes"}]})
and POSTs one org-level region annotation per phase, tagged "load-phase" + the phase name. The
dashboard's "Load phases" annotation query shows every annotation tagged "load-phase".

Auth: GRAFANA_TOKEN (service-account token) or GRAFANA_USER + GRAFANA_PASSWORD from the environment.

    GRAFANA_USER=admin GRAFANA_PASSWORD=... python3 push_phase_annotations.py \
        --grafana http://127.0.0.1:3000 [--timeline ../load/out/timeline.json] [--replace]
    python3 push_phase_annotations.py --grafana ... --delete     # remove all load-phase annotations

Stdlib only. Prints the created annotation ids.
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import os
import pathlib
import sys
import urllib.parse
import urllib.request

TAG = "load-phase"
HERE = pathlib.Path(__file__).resolve().parent


class Grafana:
    def __init__(self, base: str):
        self.base = base.rstrip("/")
        tok = os.environ.get("GRAFANA_TOKEN")
        if tok:
            self.auth = f"Bearer {tok}"
        else:
            user, pw = os.environ.get("GRAFANA_USER"), os.environ.get("GRAFANA_PASSWORD")
            if not (user and pw):
                sys.exit("set GRAFANA_TOKEN, or GRAFANA_USER and GRAFANA_PASSWORD")
            self.auth = "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode()

    def call(self, method: str, path: str, body: dict | None = None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Authorization": self.auth, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:  # noqa: S310 - operator-supplied URL
            raw = r.read()
        return json.loads(raw) if raw else None


def ms(ts: str) -> int:
    return int(dt.datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp() * 1000)


def delete_all(g: Grafana) -> int:
    n = 0
    while True:
        items = g.call("GET", "/api/annotations?" + urllib.parse.urlencode({"tags": TAG, "limit": 500, "type": "annotation"}))
        if not items:
            return n
        for a in items:
            g.call("DELETE", f"/api/annotations/{a['id']}")
            n += 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--grafana", required=True, help="Grafana base URL")
    ap.add_argument("--timeline", default=str(HERE.parent / "load" / "out" / "timeline.json"))
    ap.add_argument("--replace", action="store_true", help="delete existing load-phase annotations first")
    ap.add_argument("--delete", action="store_true", help="only delete existing load-phase annotations")
    args = ap.parse_args()

    g = Grafana(args.grafana)
    if args.delete or args.replace:
        print(f"deleted {delete_all(g)} existing '{TAG}' annotations")
        if args.delete:
            return 0

    phases = json.loads(pathlib.Path(args.timeline).read_text())["phases"]
    ids = []
    for p in phases:
        if not p.get("end"):  # loadgen leaves end=null on the phase still running
            print(f"{p['name']:32} skipped (no end yet; rerun with --replace after the load run)")
            continue
        text = f"{p['name']}: concurrency={p.get('concurrency')} scenario={p.get('scenario')}"
        if p.get("notes"):
            text += f" - {p['notes']}"
        res = g.call("POST", "/api/annotations", {
            "time": ms(p["start"]), "timeEnd": ms(p["end"]), "tags": [TAG, p["name"]], "text": text})
        ids.append(res.get("id"))
        print(f"{p['name']:32} {p['start']} -> {p['end']}  id={res.get('id')}")
    print(json.dumps({"created": ids}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
