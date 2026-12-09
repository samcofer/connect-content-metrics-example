# /// script
# requires-python = ">=3.10"
# dependencies = ["httpx", "pandas", "pyyaml"]
# ///
"""Export a capacity/health evidence bundle for one time window.

Pulls a declarative metric list (metrics.yaml) from Prometheus (query_range at a 15 s step,
downsampled to 1 minute), span aggregates from Tempo (TraceQL search + optional TraceQL
metrics), and content inventory + per-job metrics from the Connect REST API. Writes
bundle.json (the contract shape) plus one CSV per series.

Every series carries its source and the exact query behind it, so a report can cite the metric
behind each claim. Metrics whose Prometheus name cannot be resolved, or that return no samples,
are recorded under "missing" instead of failing the export.

    uv run --with httpx,pandas,pyyaml export_bundle.py \
        --prom http://127.0.0.1:9090 --tempo http://127.0.0.1:3200 \
        --connect http://127.0.0.1:3939 --timeline ../load/out/timeline.json --out out

CONNECT_API_KEY (env) is needed for the Connect part; without it that part is skipped and noted.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import json
import math
import os
import re
import statistics
import string
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

import httpx
import pandas as pd
import yaml

HERE = Path(__file__).resolve().parent
UTC = dt.timezone.utc


# --------------------------------------------------------------------------- helpers
def parse_time(s: str) -> dt.datetime:
    s = s.strip()
    if re.fullmatch(r"\d+(\.\d+)?", s):
        return dt.datetime.fromtimestamp(float(s), UTC)
    t = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def parse_duration(s: str) -> float:
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(ms|s|m|min|h|d)?", str(s).strip())
    if not m:
        raise ValueError(f"bad duration: {s}")
    n, u = float(m.group(1)), (m.group(2) or "s")
    return n * {"ms": 0.001, "s": 1, "m": 60, "min": 60, "h": 3600, "d": 86400}[u]


def rfc3339(t: dt.datetime) -> str:
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def finite(v: Any) -> Optional[float]:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def stats_of(values: List[float]) -> Dict[str, Optional[float]]:
    if not values:
        return {"min": None, "median": None, "p95": None, "max": None, "last": None}
    s = sorted(values)
    p95 = s[min(len(s) - 1, max(0, math.ceil(0.95 * len(s)) - 1))]
    return {"min": s[0], "median": statistics.median(s), "p95": p95, "max": s[-1], "last": values[-1]}


def series_id(base: str, labels: Dict[str, str]) -> str:
    if not labels:
        return base
    return base + "[" + ",".join(f"{k}={labels[k]}" for k in sorted(labels)) + "]"


def downsample(points: List[Tuple[float, float]], rule: str, how: str = "mean") -> List[List[Any]]:
    """[(epoch_s, value)] -> [[RFC3339 minute, value]] aggregated per `rule` bucket."""
    if not points:
        return []
    df = pd.DataFrame(points, columns=["ts", "v"])
    df.index = pd.to_datetime(df["ts"], unit="s", utc=True)
    r = df["v"].resample(rule)
    agg = getattr(r, how)().dropna()
    return [[ts.strftime("%Y-%m-%dT%H:%M:%SZ"), round(float(v), 6)] for ts, v in agg.items()]


class Bundle:
    def __init__(self) -> None:
        self.series: List[dict] = []
        self.missing: List[dict] = []
        self._ids: set = set()

    def add_series(self, s: dict) -> None:
        sid = s["id"]
        if sid in self._ids:  # keep ids unique
            sid = f"{sid}#{hashlib.sha1(json.dumps(s['labels'], sort_keys=True).encode()).hexdigest()[:6]}"
            s["id"] = sid
        self._ids.add(sid)
        self.series.append(s)

    def add_missing(self, metric: str, reason: str, **extra: Any) -> None:
        extra.setdefault("id", metric)
        self.missing.append({"metric": metric, "reason": reason, **extra})


# --------------------------------------------------------------------------- Prometheus
class Prom:
    def __init__(self, url: str, verify: bool, timeout: float = 60.0) -> None:
        self.url = url.rstrip("/")
        self.c = httpx.Client(timeout=timeout, verify=verify)

    def names(self, start: dt.datetime, end: dt.datetime) -> List[str]:
        r = self.c.get(f"{self.url}/api/v1/label/__name__/values",
                       params={"start": start.timestamp(), "end": end.timestamp()})
        r.raise_for_status()
        return r.json().get("data", [])

    def query_range(self, q: str, start: dt.datetime, end: dt.datetime, step: float) -> List[dict]:
        r = self.c.post(f"{self.url}/api/v1/query_range",
                        data={"query": q, "start": start.timestamp(), "end": end.timestamp(), "step": step})
        body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
        if r.status_code != 200 or body.get("status") != "success":
            raise RuntimeError(f"HTTP {r.status_code}: {body.get('error') or r.text[:300]}")
        return body["data"]["result"]


def resolve_candidates(cands: Iterable[Any], names: List[str], nameset: set) -> Tuple[Optional[str], Optional[str]]:
    """First candidate present in Prometheus -> (name, unit_override)."""
    for c in cands:
        unit = None
        if isinstance(c, dict):
            unit, c = c.get("unit"), c["name"]
        if c.startswith("re:"):
            rx = re.compile(c[3:])
            hit = sorted(n for n in names if rx.search(n))
            if hit:
                return hit[0], unit
        elif c in nameset:
            return c, unit
    return None, None


def run_prometheus(cfg: dict, args, start, end, bundle: Bundle, rule: str) -> None:
    d = cfg.get("defaults", {})
    step = parse_duration(args.step or d.get("step", "15s"))
    span = (end - start).total_seconds()
    if span / step > 10000:  # Prometheus caps a range query at 11000 points per series
        step = math.ceil(span / 10000)
    prom = Prom(args.prom, verify=not args.insecure)
    names = prom.names(start, end)
    nameset = set(names)
    subs_base = {
        "node": args.node_selector if args.node_selector is not None else d.get("node_selector", ""),
        "connect": args.connect_selector if args.connect_selector is not None else d.get("connect_selector", ""),
        "win": d.get("win", "1m"),
        "win_otel": d.get("win_otel", "5m"),
        "win_long": d.get("win_long", "15m"),
    }
    fallback_sel = d.get("connect_selector_fallback", "")
    retry_win = d.get("win_retry", "4m")
    print(f"[prom] {len(names)} metric names in window; step={step}s", file=sys.stderr)

    for e in cfg.get("prometheus", []):
        eid, metric, source = e["id"], e.get("metric", e["id"]), e.get("source", "prometheus")
        cands = e["candidates"]
        subs = dict(subs_base)
        unit = e.get("unit")
        resolved: Dict[str, str] = {}
        if isinstance(cands, dict):
            for var, lst in cands.items():
                n, u = resolve_candidates(lst, names, nameset)
                if not n:
                    bundle.add_missing(metric, f"no Prometheus metric matched candidates for ${var}: {lst}", id=eid, source=source)
                    resolved = {}
                    break
                resolved[var] = n
                unit = u or unit
            if not resolved:
                continue
        else:
            n, u = resolve_candidates(cands, names, nameset)
            if not n:
                bundle.add_missing(metric, f"no Prometheus metric matched candidates {cands}", id=eid, source=source)
                continue
            resolved["metric"] = n
            unit = u or unit
        subs.update(resolved)
        query = string.Template(e["query"]).safe_substitute(subs)
        note = None
        try:
            result = prom.query_range(query, start, end, step)
            if not result and "$win" in e["query"] and subs["win"] != retry_win:
                q2 = string.Template(e["query"]).safe_substitute({**subs, "win": retry_win})
                result = prom.query_range(q2, start, end, step)
                if result:
                    query, note = q2, f"rate window {subs['win']} empty (sparse scrape); used {retry_win}"
            if not result and e.get("uses_connect_selector") and subs["connect"] != fallback_sel:
                q2 = string.Template(e["query"]).safe_substitute({**subs, "connect": fallback_sel})
                result = prom.query_range(q2, start, end, step)
                if result:
                    query, note = q2, f"connect selector {subs['connect']!r} matched nothing; used fallback {fallback_sel!r}"
        except Exception as ex:  # noqa: BLE001 - recorded, not fatal
            bundle.add_missing(metric, f"query failed: {ex}", id=eid, source=source, query=query)
            continue
        kept = 0
        for r in result[: args.max_series]:
            labels = {k: v for k, v in r.get("metric", {}).items() if k != "__name__"}
            pts = [(float(t), f) for t, v in r.get("values", []) if (f := finite(v)) is not None]
            if not pts:
                continue
            s = {
                "id": series_id(eid, labels),
                "metric": metric,
                "source": source,
                "query": query,
                "resolved_metric": resolved if len(resolved) > 1 else resolved.get("metric"),
                "labels": labels,
                "unit": unit,
                "stats": stats_of([v for _, v in pts]),
                "points": downsample(pts, rule),
                "raw_step_seconds": step,
                "raw_samples": len(pts),
            }
            if note:
                s["note"] = note
            bundle.add_series(s)
            kept += 1
        if len(result) > args.max_series:
            bundle.add_missing(metric, f"truncated: {len(result)} series returned, kept first {args.max_series}", id=eid, source=source, query=query)
        if kept == 0:
            bundle.add_missing(metric, f"resolved to {resolved} but the query returned no samples in the window",
                               id=eid, source=source, query=query)
        print(f"[prom] {eid}: {resolved} -> {kept} series", file=sys.stderr)


# --------------------------------------------------------------------------- Tempo
def _attr_value(v: dict) -> Any:
    for k in ("stringValue", "boolValue", "doubleValue"):
        if k in v:
            return v[k]
    if "intValue" in v:
        return int(v["intValue"])
    return None


def _strip_scope(k: str) -> str:
    return k.split(".", 1)[1] if k.startswith(("span.", "resource.")) else k


def run_tempo(cfg: dict, args, start, end, bundle: Bundle, rule: str) -> dict:
    c = httpx.Client(timeout=args.tempo_timeout, verify=not args.insecure)
    base = args.tempo.rstrip("/")
    summary: Dict[str, Any] = {}
    for e in cfg.get("tempo", []):
        eid, metric, unit = e["id"], e.get("metric", e["id"]), e.get("unit")
        q = e["traceql"]
        params = {"q": q, "start": int(start.timestamp()), "end": int(end.timestamp()) + 1,
                  "limit": args.tempo_limit, "spss": args.tempo_spss}
        try:
            r = c.get(f"{base}/api/search", params=params)
            r.raise_for_status()
            traces = r.json().get("traces", []) or []
        except Exception as ex:  # noqa: BLE001
            bundle.add_missing(metric, f"Tempo search failed: {ex}", id=eid, source="tempo", query=q)
            continue
        value_key = e.get("value", "duration")
        hit_key = _strip_scope(e["hit_attr"]) if e.get("hit_attr") else None
        groups: Dict[str, List[Tuple[float, float, Any]]] = {}
        for t in traces:
            sets = t.get("spanSets") or ([t["spanSet"]] if t.get("spanSet") else [])
            seen = set()
            for ss in sets:
                for sp in ss.get("spans", []):
                    if sp.get("spanID") in seen:
                        continue
                    seen.add(sp.get("spanID"))
                    attrs = {_strip_scope(a["key"]): _attr_value(a.get("value", {})) for a in sp.get("attributes", [])}
                    ts = int(sp.get("startTimeUnixNano", 0)) / 1e9
                    if value_key == "duration":
                        val = int(sp.get("durationNanos", 0)) / 1e6
                    else:
                        val = finite(attrs.get(_strip_scope(value_key)))
                        if val is None:
                            continue
                    guid = attrs.get("content.guid") or "(none)"
                    groups.setdefault(guid, []).append((ts, val, attrs.get(hit_key) if hit_key else None))
        if not groups:
            bundle.add_missing(metric, f"no matching spans in Tempo for the window ({len(traces)} traces returned)",
                               id=eid, source="tempo", query=q)
        truncated = len(traces) >= args.tempo_limit
        summary[eid] = {"metric": metric, "query": q, "traces_returned": len(traces),
                        "sample_truncated": truncated, "by_content_guid": {}}
        for guid, rows in sorted(groups.items()):
            rows.sort()
            vals = [v for _, v, _ in rows]
            labels = {"content_guid": guid}
            per = {"spans": len(rows), **{k: v for k, v in stats_of(vals).items() if k != "last"},
                   "p50": statistics.median(vals)}
            hits = [h for _, _, h in rows if h is not None]
            if hits:
                hb = [h in (True, "true", "True", 1) for h in hits]
                per["cache_hit_ratio"] = round(sum(hb) / len(hb), 4)
            summary[eid]["by_content_guid"][guid] = per
            query_desc = f"tempo /api/search q={q} (client-side aggregation by content.guid)"
            bundle.add_series({
                "id": series_id(eid, labels), "metric": metric, "source": "tempo", "query": query_desc,
                "labels": labels, "unit": unit, "stats": stats_of(vals),
                "points": downsample([(t, v) for t, v, _ in rows], rule, "mean"),
                "raw_samples": len(rows), "sample_truncated": truncated,
            })
            bundle.add_series({
                "id": series_id(eid + "_count", labels), "metric": metric + " (spans per minute)", "source": "tempo",
                "query": query_desc, "labels": labels, "unit": "spans",
                "stats": stats_of([v for _, v in downsample([(t, 1.0) for t, _, _ in rows], rule, "sum")]),
                "points": downsample([(t, 1.0) for t, _, _ in rows], rule, "sum"),
                "sample_truncated": truncated,
            })
            if hits:
                hp = [(t, 1.0 if h in (True, "true", "True", 1) else 0.0) for t, _, h in rows if h is not None]
                bundle.add_series({
                    "id": series_id(eid + "_cache_hit_ratio", labels), "metric": metric + " cache.hit ratio",
                    "source": "tempo", "query": query_desc, "labels": labels, "unit": "ratio",
                    "stats": stats_of([v for _, v in downsample(hp, rule)]), "points": downsample(hp, rule),
                    "sample_truncated": truncated,
                })
        # TraceQL metrics (needs local-blocks; Tempo caps the range, 3h by default).
        mq = e.get("metrics_query")
        if mq and not args.no_tempo_metrics:
            try:
                r = c.get(f"{base}/api/metrics/query_range",
                          params={"q": mq, "start": int(start.timestamp()), "end": int(end.timestamp()), "step": "60s"})
                if r.status_code != 200:
                    raise RuntimeError(f"HTTP {r.status_code}: {r.text[:200]}")
                for s in r.json().get("series", []) or []:
                    labels = {_strip_scope(l["key"]).replace(".", "_"): str(_attr_value(l.get("value", {})))
                              for l in s.get("labels", [])}
                    pts = [(int(x["timestampMs"]) / 1000.0, f) for x in s.get("samples", [])
                           if (f := finite(x.get("value"))) is not None]
                    if not pts:
                        continue
                    is_dur = "quantile_over_time(duration" in mq
                    bundle.add_series({
                        "id": series_id(eid + "_traceql", labels), "metric": metric + " (TraceQL metrics)",
                        "source": "tempo", "query": f"tempo /api/metrics/query_range q={mq}", "labels": labels,
                        "unit": "seconds" if is_dur else "spans_per_step",
                        "stats": stats_of([v for _, v in pts]), "points": downsample(pts, rule),
                    })
            except Exception as ex:  # noqa: BLE001
                bundle.add_missing(metric + " (TraceQL metrics)", f"TraceQL metrics query failed: {ex}",
                                   id=eid + "_traceql", source="tempo", query=mq)
        print(f"[tempo] {eid}: {len(traces)} traces, {len(groups)} content groups", file=sys.stderr)
    return summary


# --------------------------------------------------------------------------- Connect REST
RUNTIME_FIELDS = ["min_processes", "max_processes", "max_conns_per_process", "load_factor", "idle_timeout",
                  "init_timeout", "read_timeout", "connection_timeout"]


def run_connect(args, start, end, bundle: Bundle, rule: str) -> Tuple[List[dict], List[dict]]:
    key = os.environ.get("CONNECT_API_KEY", "")
    if not key:
        bundle.add_missing("connect-api", "CONNECT_API_KEY not set; Connect content/jobs not exported")
        return [], []
    base = args.connect.rstrip("/") + "/__api__"
    c = httpx.Client(timeout=60.0, verify=not args.insecure, headers={"Authorization": f"Key {key}"})

    def get(path: str, **params) -> Any:
        r = c.get(base + path, params=params or None)
        r.raise_for_status()
        return r.json()

    try:
        tags = get("/v1/tags")
        content = get("/v1/content", include="tags")
    except Exception as ex:  # noqa: BLE001
        bundle.add_missing("connect-api", f"content list failed: {ex}")
        return [], []
    tag_by_id = {t["id"]: t for t in tags}
    rx = re.compile(args.content_regex) if args.content_regex else None
    inventory, jobs_out = [], []
    for item in content:
        name = item.get("name") or ""
        title = item.get("title") or ""
        if rx and not (rx.search(name) or rx.search(title)):
            continue
        tag_pairs = []
        for t in item.get("tags") or []:
            parent = tag_by_id.get(t.get("parent_id"), {}).get("name")
            tag_pairs.append(f"{parent}: {t.get('name')}" if parent else t.get("name"))
        workload = next((p.split(": ", 1)[1] for p in tag_pairs if p.lower().startswith("workload: ")), None)
        inv = {"guid": item.get("guid"), "name": name, "title": title, "app_mode": item.get("app_mode"),
               "content_category": item.get("content_category"), "tags": tag_pairs, "workload": workload,
               "runtime": {f: item.get(f) for f in RUNTIME_FIELDS},
               "py_version": item.get("py_version"), "r_version": item.get("r_version")}
        inventory.append(inv)
        if len(inventory) > args.max_content:
            continue
        guid = item.get("guid")
        try:
            jobs = get(f"/v1/content/{guid}/jobs")
            jobs = jobs if isinstance(jobs, list) else jobs.get("results", [])
        except Exception as ex:  # noqa: BLE001
            inv["jobs_error"] = str(ex)[:200]
            continue
        mem_pts: List[Tuple[float, float, str]] = []
        cpu_pts: List[Tuple[float, float, str]] = []
        conn_pts: List[Tuple[float, float, str]] = []
        for j in jobs:
            js = parse_time(j["start_time"]) if j.get("start_time") else None
            je = parse_time(j["end_time"]) if j.get("end_time") else None
            if js and js > end or (je and je < start):
                continue  # job does not overlap the window
            rec = {"content_guid": guid, "content_name": name, "workload": workload, "job_key": j.get("key"),
                   "tag": j.get("tag"), "status": j.get("status"), "exit_code": j.get("exit_code"),
                   "start_time": j.get("start_time"), "end_time": j.get("end_time"), "samples": 0}
            try:
                m = get(f"/v1/content/{guid}/jobs/{j.get('key')}/metrics")
                samples = m.get("samples", []) if isinstance(m, dict) else (m or [])
            except Exception as ex:  # noqa: BLE001
                rec["metrics_error"] = str(ex)[:160]
                samples = []
            mems, cpus = [], []
            for s in samples:
                try:
                    ts = parse_time(str(s["timestamp"]))
                except Exception:  # noqa: BLE001
                    continue
                if ts < start or ts > end:
                    continue
                t = ts.timestamp()
                if (v := finite(s.get("memory_bytes"))) is not None:
                    mems.append(v); mem_pts.append((t, v, rec["job_key"]))
                if (v := finite(s.get("cpu_fraction"))) is not None:
                    cpus.append(v); cpu_pts.append((t, v, rec["job_key"]))
                if (v := finite(s.get("connections"))) is not None:
                    conn_pts.append((t, v, rec["job_key"]))
            rec["samples"] = len(mems)
            if mems:
                rec.update(peak_memory_bytes=max(mems), mean_memory_bytes=statistics.fmean(mems))
            if cpus:
                rec.update(peak_cpu_fraction=max(cpus), mean_cpu_fraction=statistics.fmean(cpus))
            jobs_out.append(rec)
        labels = {"content_guid": guid, "content_name": name, **({"workload": workload} if workload else {})}
        for mid, unit, pts in (("connect_job_memory_bytes", "bytes", mem_pts),
                               ("connect_job_cpu_fraction", "cpu_fraction", cpu_pts),
                               ("connect_job_connections", "connections", conn_pts)):
            if not pts:
                continue
            pts.sort()
            agg = _sum_per_minute_across_jobs(pts, rule)
            bundle.add_series({
                "id": series_id(mid, labels), "metric": mid.replace("connect_job_", "job metrics "), "source": "connect-api",
                "query": f"GET /__api__/v1/content/{guid}/jobs + /jobs/{{key}}/metrics (summed across jobs per minute)",
                "labels": labels, "unit": unit, "stats": stats_of([v for _, v in agg]),
                "points": agg, "raw_samples": len(pts),
            })
    if not any(s["source"] == "connect-api" for s in bundle.series):
        bundle.add_missing("connect job metrics (memory_bytes/cpu_fraction)",
                           "no per-job metric samples in the window (MetricsCollectionEnabled off, off-host "
                           "execution, or no running jobs)", source="connect-api")
    print(f"[connect] {len(inventory)} content items, {len(jobs_out)} jobs overlapping window", file=sys.stderr)
    return inventory, jobs_out


def _sum_per_minute_across_jobs(pts: List[Tuple[float, float, str]], rule: str) -> List[List[Any]]:
    """Mean per job per minute, then summed across concurrent jobs of the same content item."""
    df = pd.DataFrame(pts, columns=["ts", "v", "job"])
    df.index = pd.to_datetime(df["ts"], unit="s", utc=True)
    per_job = df.groupby("job")["v"].resample(rule).mean().dropna()
    total = per_job.groupby(level=1).sum().sort_index()
    return [[ts.strftime("%Y-%m-%dT%H:%M:%SZ"), round(float(v), 6)] for ts, v in total.items()]


# --------------------------------------------------------------------------- outputs
def write_csvs(bundle: Bundle, out: Path) -> None:
    d = out / "csv"
    d.mkdir(parents=True, exist_ok=True)
    for old in d.glob("*.csv"):
        old.unlink()
    for s in bundle.series:
        stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", s["id"]).strip("_")[:90]
        stem += "_" + hashlib.sha1(s["id"].encode()).hexdigest()[:6]
        s["csv"] = f"csv/{stem}.csv"
        with open(out / s["csv"], "w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["timestamp", "value", "series_id", "metric", "source", "unit"])
            for ts, v in s["points"]:
                w.writerow([ts, v, s["id"], s["metric"], s["source"], s["unit"]])


def validate(b: dict) -> List[str]:
    errs = []
    for k in ("window", "timeline", "series", "missing"):
        if k not in b:
            errs.append(f"missing top-level key {k}")
    for k in ("start", "end"):
        if k not in b.get("window", {}):
            errs.append(f"window.{k} missing")
    for i, s in enumerate(b.get("series", [])):
        for k in ("id", "metric", "source", "query", "labels", "unit", "stats", "points"):
            if k not in s:
                errs.append(f"series[{i}] missing {k}")
        if s.get("source") not in ("prometheus", "tempo", "connect-api", "exporter"):
            errs.append(f"series[{i}] bad source {s.get('source')}")
        if set(s.get("stats", {})) != {"min", "median", "p95", "max", "last"}:
            errs.append(f"series[{i}] stats keys {sorted(s.get('stats', {}))}")
        for p in s.get("points", [])[:3]:
            if not (isinstance(p, list) and len(p) == 2):
                errs.append(f"series[{i}] bad point {p}")
    for i, m in enumerate(b.get("missing", [])):
        if "metric" not in m or "reason" not in m:
            errs.append(f"missing[{i}] lacks metric/reason")
    ids = [s["id"] for s in b.get("series", [])]
    if len(ids) != len(set(ids)):
        errs.append("duplicate series ids")
    return errs


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--prom", help="Prometheus base URL")
    ap.add_argument("--tempo", help="Tempo HTTP base URL")
    ap.add_argument("--connect", help="Connect base URL (CONNECT_API_KEY env for the key)")
    ap.add_argument("--timeline", help="load/out/timeline.json; window = first phase start .. last phase end")
    ap.add_argument("--load-summary",
                    help="load/out/summary.json (client-side status/latency per phase and svc); "
                         "default: summary.json next to --timeline")
    ap.add_argument("--start", help="RFC3339 or epoch; overrides timeline")
    ap.add_argument("--end", help="RFC3339 or epoch; overrides timeline")
    ap.add_argument("--last", help="window ending now, e.g. 30m (used when no timeline/start)")
    ap.add_argument("--out", default=str(HERE / "out"))
    ap.add_argument("--metrics", default=str(HERE / "metrics.yaml"))
    ap.add_argument("--step", help="Prometheus query step (default from metrics.yaml, 15s)")
    ap.add_argument("--node-selector", help='PromQL matchers for node_exporter, e.g. instance="host:9100"')
    ap.add_argument("--connect-selector", help='PromQL matchers for Connect OTel series (default service_name="posit-connect")')
    ap.add_argument("--content-regex", help="only export Connect content whose name/title matches")
    ap.add_argument("--max-content", type=int, default=100, help="max content items to pull jobs for")
    ap.add_argument("--max-series", type=int, default=60, help="max series kept per metric entry")
    ap.add_argument("--tempo-limit", type=int, default=2000, help="max traces per Tempo search")
    ap.add_argument("--tempo-spss", type=int, default=50, help="spans per span set in Tempo search")
    ap.add_argument("--no-tempo-metrics", action="store_true", help="skip TraceQL metrics queries")
    ap.add_argument("--tempo-timeout", type=float, default=60.0, help="seconds per Tempo request")
    ap.add_argument("--insecure", action="store_true", help="skip TLS verification")
    ap.add_argument("--set", action="append", default=[], metavar="KEY=VALUE",
                    help="override a metrics.yaml default, e.g. --set win=3m (repeatable)")
    args = ap.parse_args()

    cfg = yaml.safe_load(Path(args.metrics).read_text())
    for kv in args.set:
        k, _, v = kv.partition("=")
        cfg.setdefault("defaults", {})[k.strip()] = v.strip()
    rule = cfg.get("defaults", {}).get("downsample", "1min")

    timeline: List[dict] = []
    if args.timeline and Path(args.timeline).exists():
        timeline = json.loads(Path(args.timeline).read_text()).get("phases", [])
    elif args.timeline:
        print(f"warning: timeline {args.timeline} not found", file=sys.stderr)
    if args.start:
        start = parse_time(args.start)
        end = parse_time(args.end) if args.end else dt.datetime.now(UTC)
    elif timeline:
        # loadgen rewrites timeline.json after every phase; the phase in progress has end=null.
        start = min(parse_time(p["start"]) for p in timeline if p.get("start"))
        ends = [parse_time(p["end"]) for p in timeline if p.get("end")]
        end = parse_time(args.end) if args.end else (max(ends) if ends else dt.datetime.now(UTC))
    else:
        end = parse_time(args.end) if args.end else dt.datetime.now(UTC)
        start = end - dt.timedelta(seconds=parse_duration(args.last or "30m"))
    if end <= start:
        print("error: window end <= start", file=sys.stderr)
        return 2
    load_summary = None
    ls_path = Path(args.load_summary) if args.load_summary else (
        Path(args.timeline).with_name("summary.json") if args.timeline else None)
    if ls_path and ls_path.exists():
        load_summary = json.loads(ls_path.read_text())
    elif args.load_summary:
        print(f"warning: load summary {args.load_summary} not found", file=sys.stderr)

    bundle = Bundle()
    tempo_summary, inventory, jobs = {}, [], []
    if args.prom:
        try:
            run_prometheus(cfg, args, start, end, bundle, rule)
        except Exception as ex:  # noqa: BLE001
            bundle.add_missing("prometheus", f"Prometheus unavailable: {ex}")
    else:
        bundle.add_missing("prometheus", "--prom not given")
    if args.tempo:
        tempo_summary = run_tempo(cfg, args, start, end, bundle, rule)
    else:
        bundle.add_missing("tempo", "--tempo not given")
    if args.connect:
        inventory, jobs = run_connect(args, start, end, bundle, rule)
    else:
        bundle.add_missing("connect-api", "--connect not given")

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    write_csvs(bundle, out)
    doc = {
        "window": {"start": rfc3339(start), "end": rfc3339(end)},
        "timeline": timeline,
        "series": bundle.series,
        "missing": bundle.missing,
        # Extras beyond the contract (consumers may ignore):
        "content": inventory,
        "connect_jobs": jobs,
        "tempo_summary": tempo_summary,
        # load generator's own view (HTTP status incl. 503 rejections, client latency) per phase/svc
        "load_summary": load_summary,
        "meta": {
            "generated_at": rfc3339(dt.datetime.now(UTC)),
            "generator": "prompt-driven-capacity-report/bundle/export_bundle.py",
            "points": f"{rule} mean of {args.step or cfg.get('defaults', {}).get('step', '15s')} samples, [RFC3339 UTC, value]",
            "stats": "min/median/p95/max/last over the raw (pre-downsample) samples in the window",
            "sources": {"prometheus": bool(args.prom), "tempo": bool(args.tempo), "connect-api": bool(args.connect)},
        },
    }
    errs = validate(doc)
    (out / "bundle.json").write_text(json.dumps(doc, indent=1, default=str))
    by_src: Dict[str, int] = {}
    for s in bundle.series:
        by_src[s["source"]] = by_src.get(s["source"], 0) + 1
    print(json.dumps({"bundle": str(out / "bundle.json"), "window": doc["window"], "series": len(bundle.series),
                      "by_source": by_src, "missing": len(bundle.missing), "contract_errors": errs}, indent=1))
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main())
