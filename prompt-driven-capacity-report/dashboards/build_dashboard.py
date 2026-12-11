#!/usr/bin/env python3
"""Generate connect-capacity.json, a Grafana 12 dashboard for the capacity lab.

Every metric, label and span name the dashboard uses lives in METRICS / LABELS /
SPANS below, so a rename is a one-line change. Run:

    python3 build_dashboard.py            # writes connect-capacity.json next to this file
    python3 build_dashboard.py -o out.json

No third-party dependencies (stdlib only).

Naming evidence (where each name form came from) is in datadog-mapping.md,
section "Where the names come from".
"""
from __future__ import annotations

import argparse
import json
import pathlib

import native_promql as nq
# Fixed per-app / per-workload colours shared with the relative-usage dashboard (sibling file).
from build_relative_dashboard import (APP_COLOURS, DD_NATIVE_CPU, DD_NATIVE_RSS, OTHER, WORKLOAD_COLOURS,
                                      colour_overrides, compare_timeseries)

# ---------------------------------------------------------------------------
# ONE mapping: logical key -> Prometheus series name as it lands in Prometheus.
# ---------------------------------------------------------------------------
METRICS = {
    # node_exporter (host truth)
    "mem_total": "node_memory_MemTotal_bytes",
    "mem_free": "node_memory_MemFree_bytes",
    "mem_available": "node_memory_MemAvailable_bytes",
    "mem_cached": "node_memory_Cached_bytes",
    "mem_buffers": "node_memory_Buffers_bytes",
    "mem_slab_reclaimable": "node_memory_SReclaimable_bytes",
    "swap_total": "node_memory_SwapTotal_bytes",
    "swap_free": "node_memory_SwapFree_bytes",
    "oom_kill": "node_vmstat_oom_kill",
    "major_faults": "node_vmstat_pgmajfault",
    "psi_memory_some": "node_pressure_memory_waiting_seconds_total",
    "psi_memory_full": "node_pressure_memory_stalled_seconds_total",
    "cpu_seconds": "node_cpu_seconds_total",
    # attribution exporter (:9464/metrics)
    "content_rss": "connect_content_rss_bytes",
    "content_cpu": "connect_content_cpu_cores",
    "content_processes": "connect_content_processes",
    "content_reported_rss": "connect_content_reported_rss_bytes",
    "content_reported_cpu": "connect_content_reported_cpu",
    "unattributed_rss": "connect_content_unattributed_rss_bytes",
    # Connect server OTel metrics (OTel name -> Prometheus name)
    "worker_pool_busy": "worker_pool_busy",                          # worker.pool.busy
    "worker_pool_size": "worker_pool_size",                          # worker.pool.size
    "worker_pool_utilization": "worker_pool_utilization_ratio",      # worker.pool.utilization (unit 1)
    "requests_rejected": "requests_rejected_total",                  # requests.rejected
    "queue_size": "queue_items_size",                                # queue.items.size
    "queue_age": "queue_items_age_seconds",                          # queue.items.age
    "http_duration_bucket": "http_server_request_duration_seconds_bucket",  # http.server.request.duration
    "http_duration_count": "http_server_request_duration_seconds_count",
    "users_active": "users_active",                                  # users.active
    "process_count": "process_count",                                # process.count
    "job_duration_bucket": "job_duration_seconds_bucket",            # job.duration
    "job_completion": "job_completion_total",                        # job.completion
    "job_cancelled": "job_cancelled_total",                          # job.cancelled
    # span-derived metrics (otelcol spanmetrics + signal_to_metrics -> Prometheus OTLP)
    "span_duration_bucket": "traces_span_metrics_duration_milliseconds_bucket",
    "span_calls": "traces_span_metrics_calls_total",
    "span_cache_size": "cache_size_bytes",                           # signal_to_metrics cache.size (By)
    "span_rss": "content_memory_rss_bytes",                          # signal_to_metrics content.memory.rss (By)
    "span_cache_requests": "cache_requests_total",                   # signal_to_metrics cache.requests (sum)
    "span_search_duration_bucket": "search_duration_milliseconds_bucket",  # signal_to_metrics search.duration (ms)
}

# Label names as they land in Prometheus (OTel dots -> underscores).
LABELS = {
    "node": "instance",
    "connect_job": "job",
    "content_guid": "content_guid",
    "content_name": "content_name",
    "workload": "workload",
    "job_type": "job_type",
    "application_type": "application_type",
    "rejection_reason": "rejection_reason",
    "rejection_type": "rejection_type",
    "queue_name": "queue_name",
    "job_status": "job_status",
    "job_exit_code": "job_exit_code",
    "cancel_reason": "job_cancel_reason",
    "process_tag": "process_tag",
    "users_window": "window",
    "users_role": "role",
    "span_name": "span_name",
    "cache_hit": "cache_hit",
}

# Span names and span attributes (TraceQL / spanmetrics span_name values).
SPANS = {
    "startup": "worker.process.startup",
    "search": "search.request",
    "sample": "content.resource.sample",
    "telemetry_write": "telemetry.write",
}

DASHBOARD_UID = "connect-capacity"
DASHBOARD_TITLE = "Connect capacity and health (telemetry lab)"
RELATIVE_UID, NATIVE_UID = "connect-relative-usage", "connect-native-otel"
PHASE_TAG = "load-phase"  # tag used by push_phase_annotations.py

M, L, S = METRICS, LABELS, SPANS
PROM = {"type": "prometheus", "uid": "${prom}"}
TEMPO = {"type": "tempo", "uid": "${tempo}"}

NODE = f'{L["node"]}=~"$node"'
CJOB = f'{L["connect_job"]}=~"$connect_job"'
CNAME = f'{L["content_name"]}=~"$content_name"'


def mem(key: str) -> str:
    return f'{M[key]}{{{NODE}}}'


def named(expr: str) -> str:
    """Attach content_name to a series keyed by content_guid, natively, and apply $content_name.

    The name comes from the content_name span label (content.name set by the content), else from
    Connect's own job metrics (ContentNameEnrichmentEnabled), else the guid itself, so the panel never
    goes blank because of the join. No exporter involved (native_promql.named / select).
    """
    return nq.select(nq.named(expr), workload=False)


def native(kind: str, *labels: str) -> str:
    """Native per-app series (content.resource.sample spans), filtered by $content_name."""
    return nq.by(kind, *labels, workload=False)


# ---------------------------------------------------------------------------
# Panel helpers
# ---------------------------------------------------------------------------
_ids = iter(range(1, 10_000))


def target(expr: str, legend: str = "", ref: str = "A", instant: bool = False, fmt: str = "time_series") -> dict:
    t = {"datasource": PROM, "refId": ref, "expr": expr, "legendFormat": legend or "__auto",
         "range": not instant, "instant": instant, "format": fmt}
    return t


def refs(*items) -> list:
    out = []
    for i, it in enumerate(items):
        expr, legend = it if isinstance(it, tuple) else (it, "")
        out.append(target(expr, legend, chr(ord("A") + i)))
    return out


def timeseries(title, targets, desc, unit="short", stack=False, bars=False, w=12, h=8,
               overrides=None, minv=None, maxv=None, ds=PROM, colour=None) -> dict:
    custom = {
        "drawStyle": "bars" if bars else "line",
        "lineWidth": 1,
        "fillOpacity": 60 if stack else (80 if bars else 10),
        "stacking": {"mode": "normal" if stack else "none", "group": "A"},
        "showPoints": "never",
        "spanNulls": False,
    }
    defaults = {"unit": unit, "custom": custom}
    if colour is not None:
        defaults["color"] = colour
    if minv is not None:
        defaults["min"] = minv
    if maxv is not None:
        defaults["max"] = maxv
    return {
        "type": "timeseries", "title": title, "description": desc, "datasource": ds,
        "targets": targets, "_w": w, "_h": h,
        "fieldConfig": {"defaults": defaults, "overrides": overrides or []},
        "options": {"legend": {"displayMode": "table", "placement": "bottom", "calcs": ["lastNotNull", "max"]},
                    "tooltip": {"mode": "multi", "sort": "desc"}},
    }


def stat(title, expr, desc, unit="percentunit", thresholds=None, w=4, h=4, color_mode="background") -> dict:
    steps = thresholds or [{"color": "green", "value": None}]
    return {
        "type": "stat", "title": title, "description": desc, "datasource": PROM,
        "targets": [target(expr, title)], "_w": w, "_h": h,
        "fieldConfig": {"defaults": {"unit": unit, "decimals": 1,
                                     "thresholds": {"mode": "absolute", "steps": steps}}, "overrides": []},
        "options": {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                    "colorMode": color_mode, "graphMode": "area", "textMode": "value_and_name"},
    }


def table(title, targets, desc, w=12, h=8, unit="short", ds=PROM, transformations=None) -> dict:
    return {
        "type": "table", "title": title, "description": desc, "datasource": ds,
        "targets": targets, "_w": w, "_h": h,
        "fieldConfig": {"defaults": {"unit": unit}, "overrides": []},
        "options": {"showHeader": True, "cellHeight": "sm"},
        "transformations": transformations or [],
    }


def text(title, content, w=24, h=8) -> dict:
    return {"type": "text", "title": title, "_w": w, "_h": h,
            "options": {"mode": "markdown", "content": content}}


def line_override(name_regex: str, dash: bool = True, color: str | None = None) -> dict:
    props = [
        {"id": "custom.stacking", "value": {"mode": "none", "group": "A"}},
        {"id": "custom.fillOpacity", "value": 0},
        {"id": "custom.lineWidth", "value": 2},
    ]
    if dash:
        props.append({"id": "custom.lineStyle", "value": {"fill": "dash", "dash": [10, 10]}})
    if color:
        props.append({"id": "color", "value": {"mode": "fixed", "fixedColor": color}})
    return {"matcher": {"id": "byRegexp", "options": name_regex}, "properties": props}


def dd(text_: str) -> str:
    return f"Datadog equivalent: {text_}"


# ---------------------------------------------------------------------------
# Rows
# ---------------------------------------------------------------------------
def row_memory() -> list:
    total, free, avail = mem("mem_total"), mem("mem_free"), mem("mem_available")
    cached, buffers, sreclaim = mem("mem_cached"), mem("mem_buffers"), mem("mem_slab_reclaimable")
    anon = f"{total} - {free} - {buffers} - {cached} - {sreclaim}"
    used_naive = f"{total} - {free}"
    red_at_80 = [{"color": "green", "value": None}, {"color": "orange", "value": 0.8}, {"color": "red", "value": 0.9}]
    low_is_bad = [{"color": "red", "value": None}, {"color": "orange", "value": 0.1}, {"color": "green", "value": 0.2}]
    return [
        timeseries(
            "Memory truth: what 'used' is made of",
            refs((anon, "apps / anon (not reclaimable)"), (f"{cached} + {buffers}", "page cache + buffers (reclaimable)"),
                 (sreclaim, "reclaimable slab"), (free, "free"),
                 (used_naive, "used = total - free (naive tile)"), (avail, "available (MemAvailable)")),
            "Stacked areas add up to MemTotal. The dashed line is what a used-based tile (total - free) reports; "
            "the solid line is MemAvailable, what the kernel can hand out without swapping. The gap between them is "
            "page cache + reclaimable slab, which the kernel drops under pressure. "
            + dd("system.mem.used (naive), system.mem.usable (MemAvailable), system.mem.cached, "
                 "system.mem.buffered, system.mem.slab_reclaimable, system.mem.free, system.mem.total."),
            unit="bytes", stack=True, w=12, h=9,
            overrides=[line_override("used = total.*", dash=True, color="red"),
                       line_override("available.*", dash=False, color="green")]),
        stat("used % (total - free)", f"({used_naive}) / {total}",
             "What a naive used-memory alert watches. It counts page cache, so it reads high on any busy host "
             "and pages people for memory the kernel would hand back. "
             + dd("system.mem.used / system.mem.total (do not alert on this)."),
             thresholds=red_at_80, w=3, h=9),
        stat("available %", f"{avail} / {total}",
             "MemAvailable / MemTotal: headroom before reclaim gets expensive. Alert when this is LOW, not when used is high. "
             + dd("system.mem.pct_usable."),
             thresholds=low_is_bad, w=3, h=9),
        stat("used % honest (1 - available)", f"1 - {avail} / {total}",
             "Real memory commitment. Compare with the naive tile on the left. "
             + dd("1 - system.mem.pct_usable."),
             thresholds=red_at_80, w=3, h=9),
        stat("swap used", f'{mem("swap_total")} - {mem("swap_free")}',
             "Swap in use right now. " + dd("system.swap.used (and system.swap.pct_free)."),
             unit="bytes", thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 1}], w=3, h=9),
        timeseries("OOM kills", refs((f'increase({mem("oom_kill")}[$__rate_interval])', "OOM kills")),
                   "Kernel OOM killer invocations (from /proc/vmstat oom_kill). Pair with job exit code 137 in the Jobs row. "
                   + dd("oom_kill.oom_process.count (needs system-probe, system_probe_config.enable_oom_kill: true)."),
                   bars=True, w=8, h=7),
        timeseries("Major page faults /s", refs((f'rate({mem("major_faults")}[$__rate_interval])', "major faults/s")),
                   "Pages read back from disk. Rises when page cache or anon memory has been squeezed out: the early "
                   "warning that 'available' is really gone. "
                   + dd("no system.* metric; use Live Processes / process-based metrics, or a custom check reading /proc/vmstat pgmajfault."),
                   w=8, h=7),
        timeseries("Memory pressure (PSI)", refs(
            (f'rate({mem("psi_memory_some")}[$__rate_interval])', "some: share of time a task stalled on memory"),
            (f'rate({mem("psi_memory_full")}[$__rate_interval])', "full: share of time all tasks stalled")),
            "Linux pressure stall information for memory. Non-zero = the host is spending time reclaiming. "
            + dd("no built-in system.* metric (documented system check has none); custom check on /proc/pressure/memory."),
            unit="percentunit", w=8, h=7),
    ]


def row_attribution() -> list:
    n, wl = L["content_name"], L["workload"]
    rest = "host used, not in native samples"
    apps, wls = colour_overrides(APP_COLOURS), colour_overrides(WORKLOAD_COLOURS)
    return [
        timeseries("RSS by content (native, span-reported) + rest of host used",
                   refs((native("rss", n), "{{" + n + "}}"),
                        (f"{nq.host_mem_used()} - {nq.total('rss')}", rest)),
                   "Connect-native: RSS each content process reports for its process subtree on its "
                   "content.resource.sample span (every 15 s; Connect forwards the span, the collector turns it "
                   "into a metric), summed per content item, stacked with the rest of host used memory (MemTotal - "
                   "MemAvailable): Connect server, OS, other host services, content without samples. "
                   + dd(DD_NATIVE_RSS + "; rest = system.mem.total - system.mem.usable minus the sum."),
                   unit="bytes", stack=True, w=12, h=8,
                   overrides=apps + colour_overrides({rest: WORKLOAD_COLOURS["untagged"]}), colour=OTHER),
        timeseries("CPU cores by content (native, span-reported)",
                   refs((native("cpu", n), "{{" + n + "}}")),
                   "CPU cores per content item: deriv() of the cumulative CPU seconds each process reports, summed "
                   "over its processes. Each sample totals the process subtree, so work in child processes is "
                   "included. "
                   + dd(DD_NATIVE_CPU + "."),
                   unit="short", stack=True, w=12, h=8, overrides=apps, colour=OTHER),
        timeseries("RSS by workload (production vs dev-test)",
                   refs((native("rss", wl), "{{" + wl + "}}")),
                   "Same span-reported RSS split by the workload span attribute (from the content's WORKLOAD env "
                   "var; untagged until set). Shows how much of the host the dev/test sandbox takes from "
                   "production. " + dd(DD_NATIVE_RSS.replace("content.name", "workload") + "."),
                   unit="bytes", stack=True, w=8, h=8, overrides=wls, colour=OTHER),
        timeseries("CPU by workload",
                   refs((native("cpu", wl), "{{" + wl + "}}")),
                   "Span-reported CPU cores split by the workload span attribute. "
                   + dd(DD_NATIVE_CPU.replace("sum by content.name", "sum by workload") + "."),
                   unit="short", stack=True, w=8, h=8, overrides=wls, colour=OTHER),
        timeseries("Processes sampled per content",
                   refs((native("processes", n), "{{" + n + "}}")),
                   "Content processes (job_key) currently emitting content.resource.sample spans, per content item. "
                   + dd("count of distinct job.key per content.name on the span metric."),
                   w=8, h=8, overrides=apps, colour=OTHER),
        table("Current attribution snapshot (native)", [
            target(native("rss", n, wl), "", "A", instant=True, fmt="table"),
            target(native("cpu", n, wl), "", "B", instant=True, fmt="table"),
            target(native("processes", n, wl), "", "C", instant=True, fmt="table")],
            "One row per content item from the content spans. A=RSS bytes, B=CPU cores, C=processes sampled. "
            + dd("Query Value / Table widget over the span-based metrics."),
            w=24, h=7,
            transformations=[{"id": "merge", "options": {}},
                             {"id": "organize", "options": {"excludeByName": {"Time": True},
                                                            "renameByName": {"Value #A": "RSS (bytes)", "Value #B": "CPU cores",
                                                                             "Value #C": "processes sampled"}}}]),
    ]


def row_exporter() -> list:
    """The attribution exporter (/proc subtree): not Connect-native, kept to compare against."""
    n, wl = L["content_name"], L["workload"]
    rss, cpu = M["content_rss"], M["content_cpu"]
    unattributed = "unattributed (host used - attributed)"
    apps, pairs = colour_overrides(APP_COLOURS), colour_overrides(APP_COLOURS, "( .*)?")
    xp = "External exporter, not Connect-native. "
    return [
        compare_timeseries("RSS per app: native (solid) vs external exporter (dashed)",
                           native("rss", n), f'sum by ({n}) ({rss}{{{CNAME}}})',
                           "Span-reported RSS (the app's process subtree) against the exporter's /proc subtree "
                           "RSS for the same app. Both walk the same subtree, so a gap means unsampled processes. "
                           + dd(DD_NATIVE_RSS + ", overlaid with the OpenMetrics check on :9464."), "bytes"),
        compare_timeseries("CPU per app: native (solid) vs external exporter (dashed)",
                           native("cpu", n), f'sum by ({n}) ({cpu}{{{CNAME}}})',
                           "Span-reported CPU cores against the exporter's subtree CPU cores. resource-burner burns "
                           "CPU in child processes, and both sources count them. "
                           + dd(DD_NATIVE_CPU + ", overlaid with the OpenMetrics check on :9464."), "short"),
        timeseries("External exporter: RSS by content (measured) + unattributed",
                   refs((f'sum by ({n}) ({rss}{{{CNAME}}})', "{{" + n + "}}"),
                        (f'{M["unattributed_rss"]}', unattributed)),
                   xp + "Process-subtree RSS per content item from the attribution exporter (/proc subtree joined to "
                   "Connect's PID -> content mapping), stacked with the unattributed remainder the exporter reports "
                   "(host used minus attributed RSS: Connect server, OS, uninstrumented processes). "
                   + dd("OpenMetrics check on :9464 (custom metrics, namespace + metric name), or Live Processes "
                        "process-based metrics proc.* grouped by a content tag."),
                   unit="bytes", stack=True, w=12, h=8,
                   overrides=apps + colour_overrides({unattributed: WORKLOAD_COLOURS["untagged"]}), colour=OTHER),
        timeseries("External exporter: processes per content",
                   refs((f'sum by ({n}) ({M["content_processes"]}{{{CNAME}}})', "{{" + n + "}}")),
                   xp + "Running processes Connect reports per content (min/max processes in action). "
                   + dd("OpenMetrics check on :9464; Live Processes count."),
                   w=12, h=8, overrides=apps, colour=OTHER),
        timeseries("External exporter: RSS measured vs Connect-reported",
                   refs((f'sum by ({n}) ({rss}{{{CNAME}}})', "{{" + n + "}} measured"),
                        (f'sum by ({n}) ({M["content_reported_rss"]}{{{CNAME}}})', "{{" + n + "}} Connect-reported")),
                   xp + "Measured subtree RSS against Connect's own number (/__api__/metrics/procs ram). Rendered "
                   "content (the notebook) shows the undercount: Connect sees the supervisor, not the kernel. "
                   + dd("OpenMetrics check on :9464 (both series)."),
                   unit="bytes", w=12, h=8,
                   overrides=pairs + [line_override(".*Connect-reported", dash=True)], colour=OTHER),
        timeseries("External exporter: CPU measured vs Connect-reported",
                   refs((f'sum by ({n}) ({cpu}{{{CNAME}}})', "{{" + n + "}} measured"),
                        (f'sum by ({n}) ({M["content_reported_cpu"]}{{{CNAME}}})', "{{" + n + "}} Connect-reported")),
                   xp + "Measured CPU cores against Connect's cpu_current for the same PIDs. "
                   + dd("OpenMetrics check on :9464 (both series)."),
                   unit="short", w=12, h=8,
                   overrides=pairs + [line_override(".*Connect-reported", dash=True)], colour=OTHER),
        table("External exporter: attribution snapshot", [
            target(f'sum by ({n}, {wl}) ({rss}{{{CNAME}}})', "", "A", instant=True, fmt="table"),
            target(f'sum by ({n}, {wl}) ({cpu}{{{CNAME}}})', "", "B", instant=True, fmt="table"),
            target(f'sum by ({n}, {wl}) ({M["content_reported_rss"]}{{{CNAME}}})', "", "C", instant=True, fmt="table"),
            target(f'sum by ({n}, {wl}) ({M["content_processes"]}{{{CNAME}}})', "", "D", instant=True, fmt="table")],
            xp + "One row per content item. A=RSS bytes, B=CPU cores, C=Connect-reported RSS bytes, D=processes. "
            + dd("Query Value / Table widget over the same OpenMetrics metrics."),
            w=24, h=7,
            transformations=[{"id": "merge", "options": {}},
                             {"id": "organize", "options": {"excludeByName": {"Time": True},
                                                            "renameByName": {"Value #A": "RSS (bytes)", "Value #B": "CPU cores",
                                                                             "Value #C": "Connect-reported RSS (bytes)",
                                                                             "Value #D": "processes"}}}]),
    ]


def row_capacity() -> list:
    at, rr, rt = L["application_type"], L["rejection_reason"], L["rejection_type"]
    q = L["queue_name"]
    return [
        timeseries("Worker pool utilization by application type",
                   refs((f'max by ({at}) ({M["worker_pool_utilization"]}{{{CJOB}}})', "{{" + at + "}}")),
                   "Busy / available workers (0-1) per application type. Sustained 1.0 = new requests queue or are "
                   "rejected. " + dd("worker.pool.utilization (OTLP metric from Connect via the Agent OTLP receiver)."),
                   unit="percentunit", minv=0, maxv=1, w=8, h=8),
        timeseries("Worker pool busy vs size",
                   refs((f'sum by ({at}) ({M["worker_pool_busy"]}{{{CJOB}}})', "{{" + at + "}} busy"),
                        (f'sum by ({at}) ({M["worker_pool_size"]}{{{CJOB}}})', "{{" + at + "}} size")),
                   "Absolute busy workers against pool size. " + dd("worker.pool.busy, worker.pool.size."),
                   w=8, h=8, overrides=[line_override(".* size", dash=True)]),
        timeseries("Requests rejected by reason",
                   refs((f'sum by ({rr}, {rt}) (increase({M["requests_rejected"]}{{{CJOB}}}[$__rate_interval]))',
                         "{{" + rr + "}} / {{" + rt + "}}")),
                   "Requests Connect turned away (reason: capacity / license / auth). Capacity rejections mean "
                   "max_conns_per_process x max_processes was hit. The series only exists after the first rejection. "
                   + dd("requests.rejected (OTLP cumulative sum -> Datadog count), by rejection.reason."),
                   bars=True, w=8, h=8),
        timeseries("Queue size by queue",
                   refs((f'max by ({q}) ({M["queue_size"]}{{{CJOB}}})', "{{" + q + "}}")),
                   "Items waiting in Connect's internal job queues. " + dd("queue.items.size."),
                   w=8, h=8),
        timeseries("Oldest queued item age",
                   refs((f'max by ({q}) ({M["queue_age"]}{{{CJOB}}})', "{{" + q + "}}")),
                   "Age of the oldest waiting item per queue. Rising age = work is backing up. " + dd("queue.items.age."),
                   unit="s", w=8, h=8),
        timeseries("HTTP request duration (Connect server)",
                   refs((f'histogram_quantile(0.50, sum by (le) (rate({M["http_duration_bucket"]}{{{CJOB}}}[$__rate_interval])))', "p50"),
                        (f'histogram_quantile(0.95, sum by (le) (rate({M["http_duration_bucket"]}{{{CJOB}}}[$__rate_interval])))', "p95"),
                        (f'histogram_quantile(0.99, sum by (le) (rate({M["http_duration_bucket"]}{{{CJOB}}}[$__rate_interval])))', "p99")),
                   "Latency of every HTTP request Connect served (proxy to content included). "
                   + dd("http.server.request.duration (OTLP histogram -> distribution; p95:http.server.request.duration)."),
                   unit="s", w=8, h=8),
        timeseries("HTTP requests/s by status",
                   refs((f'sum by (http_response_status_code) (rate({M["http_duration_count"]}{{{CJOB}}}[$__rate_interval]))',
                         "{{http_response_status_code}}")),
                   "Request throughput through Connect by status code (503/429-style failures show here). "
                   + dd("count of http.server.request.duration by http.response.status_code."),
                   unit="reqps", stack=True, w=8, h=8),
        timeseries("Users active",
                   refs((f'sum by ({L["users_window"]}) ({M["users_active"]}{{{CJOB}}})', "{{" + L["users_window"] + "}}")),
                   "Distinct active users per rolling window (summed over roles). " + dd("users.active by window, role."),
                   w=8, h=8),
        timeseries("Running content processes by tag",
                   refs((f'sum by ({L["process_tag"]}) ({M["process_count"]}{{{CJOB}}})', "{{" + L["process_tag"] + "}}")),
                   "Processes Connect supervises, by process tag (run_fastapi_app, render, ...). " + dd("process.count by process.tag."),
                   stack=True, w=8, h=8),
    ]


def row_jobs() -> list:
    n, st, ec = L["content_name"], L["job_status"], L["job_exit_code"]
    jsel = f'{CJOB},{CNAME}'
    return [
        timeseries("Job duration p95 per content",
                   refs((f'histogram_quantile(0.95, sum by (le, {n}) (rate({M["job_duration_bucket"]}{{{jsel}}}[$job_window])))',
                         "{{" + n + "}} p95"),
                        (f'histogram_quantile(0.50, sum by (le, {n}) (rate({M["job_duration_bucket"]}{{{jsel}}}[$job_window])))',
                         "{{" + n + "}} p50")),
                   "Job (process) lifetime per content: renders, scheduled notebooks, app workers. $job_window sets the "
                   "rate window; widen it for jobs that run every 15 min. "
                   + dd("job.duration (OTLP histogram -> distribution) by content.name; p95:job.duration."),
                   unit="s", w=12, h=8, overrides=[line_override(".* p50", dash=True)]),
        timeseries("Job completions by status / exit code",
                   refs((f'sum by ({n}, {st}, {ec}) (increase({M["job_completion"]}{{{jsel}}}[$job_window]))',
                         "{{" + n + "}} {{" + st + "}} exit={{" + ec + "}}")),
                   "Completed jobs per content, status and exit code. Exit 137 = 128 + SIGKILL: the OOM killer or an explicit "
                   "kill (e.g. a job kill order). Interactive content stopped normally can also exit 130/137/143; Connect "
                   "records those as success. Confirm OOM with the OOM kills panel. " + dd("job.completion (OTLP sum -> count) by content.name, job.status, job.exit_code."),
                   bars=True, w=12, h=8),
        stat("Jobs killed by SIGKILL (failed, exit 137) in range",
             f'sum(increase({M["job_completion"]}{{{jsel},{st}="failure",{ec}="137"}}[$__range])) or vector(0)',
             "Jobs that failed with exit code 137 (SIGKILL) in the selected range: the OOM killer or an explicit kill "
             "such as a job kill order. Not proof of OOM on its own; confirm with the OOM kills panel. "
             + dd("sum:job.completion{job.exit_code:137,job.status:failure}.as_count(); confirm with oom_kill.oom_process.count."),
             unit="short", thresholds=[{"color": "green", "value": None}, {"color": "red", "value": 1}], w=6, h=7),
        table("Job outcomes in range (non-zero exits first)",
              [target(f'sort_desc(sum by ({n}, {st}, {ec}) (increase({M["job_completion"]}{{{jsel}}}[$__range])))',
                      "", "A", instant=True, fmt="table")],
              "Every content / status / exit-code combination seen in the range. "
              + dd("Table widget on job.completion by content.name, job.status, job.exit_code."),
              w=12, h=7,
              transformations=[{"id": "organize", "options": {"excludeByName": {"Time": True},
                                                              "renameByName": {"Value": "jobs"}}}]),
        timeseries("Jobs cancelled by reason",
                   refs((f'sum by ({L["cancel_reason"]}) (increase({M["job_cancelled"]}{{{CJOB}}}[$job_window]))',
                         "{{" + L["cancel_reason"] + "}}")),
                   "Cancelled jobs (for example killed for idle timeout or by an admin). " + dd("job.cancelled by job.cancel.reason."),
                   bars=True, w=6, h=7),
    ]


def row_cache() -> list:
    g, hit, sn = L["content_guid"], L["cache_hit"], L["span_name"]
    search_sel = f'{sn}="{S["search"]}"'
    startup_sel = f'{sn}="{S["startup"]}"'
    lat = lambda qtl: (f'histogram_quantile({qtl}, sum by (le, {g}, {hit}) '
                       f'(rate({M["span_duration_bucket"]}{{{search_sel}}}[$__rate_interval])))')
    return [
        timeseries("Search latency p50 / p95 by cache hit",
                   refs((named(lat(0.95)), "{{content_name}} p95 hit={{" + hit + "}}"),
                        (named(lat(0.50)), "{{content_name}} p50 hit={{" + hit + "}}")),
                   f"Duration of '{S['search']}' spans split by the cache.hit span attribute (otelcol spanmetrics, "
                   "dimension cache.hit). Hits should be near-flat; misses carry the real CPU cost. "
                   + dd(f"APM > Generate Metrics on span {S['search']}: duration percentiles grouped by @cache.hit, content.guid."),
                   unit="ms", w=12, h=8, overrides=[line_override(".* p50 .*", dash=True)]),
        timeseries("Cache size per content (from spans)",
                   refs((named(f'max by ({g}) (last_over_time({M["span_cache_size"]}{{{g}!=""}}[{nq.SAMPLE_WINDOW}]))'),
                         "{{content_name}}")),
                   "cache.size_bytes as self-reported on content spans (otelcol signal_to_metrics gauge). "
                   "search-svc should climb without bound, geo-svc should plateau at CACHE_MAX_BYTES, lookup-svc stays 0. "
                   + dd("APM > Generate Metrics on @cache.size_bytes (max), grouped by content.guid."),
                   unit="bytes", w=12, h=8),
        timeseries("Cache hit ratio",
                   refs((named(f'sum by ({g}) (rate({M["span_cache_requests"]}{{{hit}="true"}}[$__rate_interval])) / '
                               f'sum by ({g}) (rate({M["span_cache_requests"]}[$__rate_interval]))'), "{{content_name}}")),
                   "Share of searches answered from cache, per content. "
                   + dd(f"span-based count metric on {S['search']} grouped by @cache.hit, then a ratio formula."),
                   unit="percentunit", minv=0, maxv=1, w=12, h=8),
        timeseries("Search duration p95 (span attribute)",
                   refs((named(f'histogram_quantile(0.95, sum by (le, {g}) (rate({M["span_search_duration_bucket"]}[$__rate_interval])))'),
                         "{{content_name}}")),
                   "search.duration_ms measured inside the handler (excludes proxy / queueing), as a histogram from "
                   "signal_to_metrics. Gap vs the span-duration panel = time outside the handler. "
                   + dd("APM > Generate Metrics on @search.duration_ms (p95)."),
                   unit="ms", w=12, h=8),
        timeseries("Cold start p95 (worker.process.startup, spanmetrics)",
                   refs((named(f'histogram_quantile(0.95, sum by (le, {g}) (rate({M["span_duration_bucket"]}{{{startup_sel}}}[$job_window])))'),
                         "{{content_name}}")),
                   "Connect's own worker start span, turned into a histogram by otelcol spanmetrics. "
                   + dd(f"trace.{S['startup']} span metrics, or APM > Generate Metrics on span {S['startup']} duration."),
                   unit="ms", w=12, h=8),
        timeseries("Cold start p50 / p95 (TraceQL metrics)",
                   [{"datasource": TEMPO, "refId": "A", "queryType": "traceql", "metricsQueryType": "range",
                     "query": f'{{name="{S["startup"]}"}} | quantile_over_time(duration, .5, .95) by (span.content.guid)',
                     "limit": 20, "tableType": "traces"}],
                   "Same span via Tempo TraceQL metrics. Needs Tempo metrics-generator local-blocks (enabled on the lab "
                   "Tempo); on a Tempo without it this panel errors. "
                   + dd(f"APM trace explorer / span-based distribution on {S['startup']}."),
                   unit="s", w=12, h=8, ds=TEMPO),
        table("Recent worker starts (Tempo search)",
              [{"datasource": TEMPO, "refId": "A", "queryType": "traceql",
                "query": f'{{name="{S["startup"]}"}} | select(span.content.guid, span.runtime.type, span.job.key)',
                "limit": 50, "spss": 5, "tableType": "spans"}],
              "Individual worker.process.startup spans with content guid, runtime type and job key; click a trace id "
              "to open the full start-up trace. " + dd(f"APM Trace Explorer query operation_name:{S['startup']}."),
              w=24, h=9, ds=TEMPO, unit="short"),
    ]


PHASES_MD = """
Load phases (from `load/out/timeline.json`; each phase is `--phase-seconds` long, default 180 s).
Run `python3 dashboards/push_phase_annotations.py` after a load run to draw them as shaded regions
(annotation toggle **Load phases** at the top of the dashboard).

| Phase | What the load does | What to look for |
| --- | --- | --- |
| idle-0 | nothing | baseline: lookup-svc's fixed dataset, Connect server, OS |
| sessions-1 / -2 / -4 | 1, 2, 4 sessions per production svc | cache growth per svc, latency hit vs miss |
| sessions-8-concurrent-search | 8 sessions per svc + bursts of simultaneous searches | worker pool utilization, lookup-svc capacity rejections (max_conns_per_process=4) |
| page-cache-peak | large file written + re-read on the host | naive used% jumps, available% barely moves |
| memory-pressure-incident | /hog in search-svc + geo-svc, plus an allocator outside Connect (nightly-batch may overlap) | available% falls, host used not in native samples rises, major faults, PSI, OOM kills / exit 137 |
| devtest-overlap | 4 sessions per production svc + 6 sandbox-dev sessions | workload=dev-test share of RSS / CPU |
| cooldown | load stops | what is released (geo LRU) vs retained (search-svc unbounded cache) |

Request-rate panels below show the same phases as traffic.
"""


def row_concurrency() -> list:
    g, sn = L["content_guid"], L["span_name"]
    return [
        text("Load phases", PHASES_MD, w=12, h=11),
        timeseries("Search requests/s per content (spanmetrics)",
                   refs((named(f'sum by ({g}) (rate({M["span_calls"]}{{{sn}="{S["search"]}"}}[$__rate_interval]))'),
                         "{{content_name}}")),
                   "Requests per second each stand-in service handled; the step pattern is the load timeline. "
                   + dd(f"trace.{S['search']}.hits (APM span metrics) by content.guid."),
                   unit="reqps", stack=True, w=12, h=11),
        timeseries("Host CPU busy (cores)",
                   refs((f'sum(rate({M["cpu_seconds"]}{{{NODE},mode!="idle",mode!="iowait",mode!="steal"}}[$__rate_interval]))', "busy cores"),
                        (f'count(count by (cpu) ({M["cpu_seconds"]}{{{NODE}}}))', "cores")),
                   "Whole-host CPU in cores against core count. " + dd("system.cpu.user + system.cpu.system (percent) x cores; system.load.norm.1."),
                   w=24, h=7, overrides=[line_override("cores", dash=True)]),
    ]


# ---------------------------------------------------------------------------
# Assembly
# ---------------------------------------------------------------------------
ROWS = [
    ("1. Memory truth (host)", row_memory),
    ("2. Attribution (native: content spans via Connect)", row_attribution),
    ("3. Capacity signals (Connect server)", row_capacity),
    ("4. Jobs", row_jobs),
    ("5. Cache internals (from content spans)", row_cache),
    ("6. Concurrency / load phases", row_concurrency),
    ("7. External exporter (comparison, not Connect-native)", row_exporter),
]


def layout() -> list:
    panels, y = [], 0
    for title, fn in ROWS:
        panels.append({"type": "row", "title": title, "collapsed": False, "id": next(_ids),
                       "gridPos": {"h": 1, "w": 24, "x": 0, "y": y}, "panels": []})
        y += 1
        x, row_h = 0, 0
        for p in fn():
            w, h = p.pop("_w"), p.pop("_h")
            if x + w > 24:
                x, y = 0, y + row_h
                row_h = 0
            p["id"] = next(_ids)
            p["gridPos"] = {"h": h, "w": w, "x": x, "y": y}
            panels.append(p)
            x += w
            row_h = max(row_h, h)
        y += row_h
    return panels


def templating() -> list:
    def ds_var(name, ds_type, label):
        return {"name": name, "label": label, "type": "datasource", "query": ds_type,
                "current": {}, "hide": 0, "refresh": 1, "regex": "", "options": [], "includeAll": False, "multi": False}

    def query_var(name, label, query, multi=False, include_all=False, all_value=None, sort=1):
        v = {"name": name, "label": label, "type": "query", "datasource": PROM,
             "definition": query, "query": {"query": query, "refId": f"{name}-var",
                                            "qryType": 3 if query.startswith("query_result(") else 1},
             "refresh": 2, "sort": sort, "regex": "", "hide": 0, "multi": multi, "includeAll": include_all,
             "current": {}, "options": []}
        if include_all:
            v["allValue"] = all_value or ".*"
            v["current"] = {"selected": True, "text": ["All"], "value": ["$__all"]}
        return v

    return [
        ds_var("prom", "prometheus", "Prometheus"),
        ds_var("tempo", "tempo", "Tempo"),
        query_var("node", "Host (node_exporter instance)", f'label_values({M["mem_total"]}, {L["node"]})'),
        query_var("connect_job", "Connect metrics source (scrape job)",
                  f'label_values({M["worker_pool_size"]}, {L["connect_job"]})'),
        # Native names (span label / Connect job metrics) plus the exporter's, in one list.
        {**query_var("content_name", "Content",
                     f'query_result(group by ({L["content_name"]}) ({nq.named(nq.universe())})'
                     f' or group by ({L["content_name"]}) ({M["content_processes"]}))',
                     multi=True, include_all=True),
         "regex": nq.label_regex(L["content_name"])},
        {"name": "job_window", "label": "Job rate window", "type": "custom", "query": "15m,30m,1h,3h",
         "current": {"selected": True, "text": "30m", "value": "30m"}, "hide": 0, "multi": False, "includeAll": False,
         "options": [{"selected": v == "30m", "text": v, "value": v} for v in ("15m", "30m", "1h", "3h")]},
    ]


def annotations() -> dict:
    return {"list": [
        {"builtIn": 1, "datasource": {"type": "grafana", "uid": "-- Grafana --"}, "enable": True, "hide": True,
         "iconColor": "rgba(0, 211, 255, 1)", "name": "Annotations & Alerts", "type": "dashboard",
         "target": {"limit": 100, "matchAny": False, "tags": [], "type": "dashboard"}},
        {"datasource": {"type": "grafana", "uid": "-- Grafana --"}, "enable": True, "hide": False,
         "iconColor": "rgba(255, 152, 48, 0.4)", "name": "Load phases",
         "target": {"limit": 200, "matchAny": False, "tags": [PHASE_TAG], "type": "tags"}},
    ]}


def build() -> dict:
    return {
        "uid": DASHBOARD_UID,
        "title": DASHBOARD_TITLE,
        "description": "Single-host Posit Connect capacity / health view for the telemetry lab. Every panel "
                       "description names the Datadog equivalent.",
        "tags": ["posit-connect", "capacity", "telemetry-lab"],
        "timezone": "utc",
        "editable": True,
        "graphTooltip": 1,
        "refresh": "30s",
        "time": {"from": "now-1h", "to": "now"},
        "schemaVersion": 41,
        "version": 1,
        "templating": {"list": templating()},
        "annotations": annotations(),
        "panels": layout(),
        "links": [{"title": title, "type": "link", "url": f"/d/{uid}", "icon": "dashboard", "keepTime": True,
                   "includeVars": False, "targetBlank": False, "tags": [], "asDropdown": False, "tooltip": tip}
                  for title, uid, tip in (
                      ("Connect relative resource usage", RELATIVE_UID,
                       "Per-app share of memory and CPU, native vs external exporter (build_relative_dashboard.py)"),
                      ("Connect native OTel per-app usage", NATIVE_UID,
                       "Native-only per-app view with jobs, requests and coverage (build_native_dashboard.py)"))],
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("-o", "--output", default=str(pathlib.Path(__file__).with_name("connect-capacity.json")))
    args = ap.parse_args()
    dash = build()
    pathlib.Path(args.output).write_text(json.dumps(dash, indent=2) + "\n")
    n = sum(1 for p in dash["panels"] if p["type"] != "row")
    print(f"wrote {args.output}: {n} panels in {len(ROWS)} rows")


if __name__ == "__main__":
    main()
