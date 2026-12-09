#!/usr/bin/env python3
"""Run every Prometheus target in a dashboard JSON (default connect-capacity.json) against a Prometheus.

Substitutes the dashboard variables, executes each query as an instant query and
prints OK (has data) / EMPTY (valid, no series) / ERROR (PromQL rejected).
Exit code 1 if any query is rejected. Stdlib only.

    python3 check_queries.py --prom http://127.0.0.1:9090 \
        [--node 127.0.0.1:9100] [--connect-job connect] [--content '.*'] [--workload '.*'] \
        [--dashboard connect-relative-usage.json] \
        [--time 2026-01-01T12:00:00Z]

--time evaluates at a past instant (RFC3339 or epoch), e.g. inside a finished load phase:
the 2 m rate() panels are EMPTY a few minutes after the load stops.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys
import urllib.error
import urllib.parse
import urllib.request


def get(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=30) as r:  # noqa: S310 - operator-supplied URL
        return json.load(r)


def first_label(prom: str, metric: str, label: str) -> str:
    q = urllib.parse.urlencode({"match[]": metric})
    vals = get(f"{prom}/api/v1/label/{label}/values?{q}").get("data", [])
    return vals[0] if vals else ".*"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--prom", required=True)
    ap.add_argument("--dashboard", default=str(pathlib.Path(__file__).with_name("connect-capacity.json")))
    ap.add_argument("--node")
    ap.add_argument("--connect-job")
    ap.add_argument("--content", default=".*")
    ap.add_argument("--workload", default=".*")
    ap.add_argument("--rate-interval", default="2m")
    ap.add_argument("--job-window", default="30m")
    ap.add_argument("--range", default="1h")
    ap.add_argument("--time", help="evaluation instant (RFC3339 or epoch); default now")
    args = ap.parse_args()

    dash = json.loads(pathlib.Path(args.dashboard).read_text())
    node = args.node or first_label(args.prom, "node_memory_MemTotal_bytes", "instance")
    cjob = args.connect_job or first_label(args.prom, "worker_pool_size", "job")
    subs = {"$__rate_interval": args.rate_interval, "$__range": args.range, "$job_window": args.job_window,
            "$node": node, "$connect_job": cjob, "$content_name": args.content, "$workload": args.workload}
    print(f"vars: node={node!r} connect_job={cjob!r} content_name={args.content!r} time={args.time or 'now'}\n")

    bad = 0
    counts = {"OK": 0, "EMPTY": 0, "ERROR": 0}
    for p in dash["panels"]:
        for t in p.get("targets", []):
            if t.get("datasource", {}).get("type") != "prometheus":
                print(f"SKIP   [{p['title']}] {t['refId']} (non-Prometheus datasource)")
                continue
            expr = t["expr"]
            for k in sorted(subs, key=len, reverse=True):
                expr = expr.replace(k, subs[k])
            url = f"{args.prom}/api/v1/query?" + urllib.parse.urlencode(
                {"query": expr, **({"time": args.time} if args.time else {})})
            try:
                res = get(url)
                n = len(res["data"]["result"])
                status = "OK" if n else "EMPTY"
                detail = f"{n} series"
            except urllib.error.HTTPError as e:  # 400 = parse / execution error
                status, detail = "ERROR", json.loads(e.read() or b"{}").get("error", str(e))
                bad += 1
            counts[status] += 1
            print(f"{status:6} [{p['title']}] {t['refId']}: {detail}")
    print(f"\nsummary: {counts}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
