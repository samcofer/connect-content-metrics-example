#!/usr/bin/env python3
"""Generate connect-native-otel.json: per-app CPU / RAM from Posit Connect's native OpenTelemetry only.

No external exporter: every series is either a Connect server metric (OTLP) or a metric the lab
collector derives from spans (Connect's server spans, and the content.resource.sample spans the
content emits and Connect forwards because they carry is_public=true). The shared PromQL, label
contract and name fallback live in native_promql.py. Run:

    python3 build_native_dashboard.py            # writes connect-native-otel.json next to this file
    python3 build_native_dashboard.py -o out.json

Check every query against a Prometheus:

    python3 check_queries.py --prom http://127.0.0.1:9090 --dashboard connect-native-otel.json

No third-party dependencies (stdlib only).
"""
from __future__ import annotations

import argparse
import json
import pathlib

import native_promql as nq
from build_relative_dashboard import (APP_COLOURS, DD_NATIVE_CPU as DD_CPU, DD_NATIVE_RSS as DD_RSS, DD_SAMPLE,
                                      OTHER, WORKLOAD_COLOURS, bargauge, colour_overrides, merged_table,
                                      native_usage_table, pct_timeseries, pie, row, stat, target)
from native_promql import CJOB, CONTENT_OP_SPANS, G, M, N, SPAN, SPANS, WL

DASHBOARD_UID = "connect-native-otel"
DASHBOARD_TITLE = "Connect native OTel per-app usage"
CAPACITY_UID, RELATIVE_UID = "connect-capacity", "connect-relative-usage"
DASHBOARD_TAGS = ["posit-connect", "capacity", "telemetry-lab", "otel-native"]
PROM = {"type": "prometheus", "uid": "${prom}"}
ST, EC = "job_status", "job_exit_code"


def dd(text_: str) -> str:
    return f" Datadog equivalent: {text_}"


DD_JOBS = "Connect OTLP metric via the Agent OTLP receiver; content.name comes from ContentNameEnrichmentEnabled"


def timeseries(title: str, targets: list, desc: str, unit: str, colours: dict | None = None, stack: bool = True,
               w: int = 12, h: int = 9, suffix: str = "", bars: bool = False, dashed: str | None = None) -> dict:
    overrides = colour_overrides(colours if colours is not None else APP_COLOURS, suffix)
    if dashed:
        overrides.append({"matcher": {"id": "byRegexp", "options": dashed}, "properties": [
            {"id": "custom.lineStyle", "value": {"fill": "dash", "dash": [10, 10]}},
            {"id": "custom.stacking", "value": {"mode": "none", "group": "A"}},
            {"id": "custom.fillOpacity", "value": 0}, {"id": "custom.lineWidth", "value": 2}]})
    return {
        "type": "timeseries", "title": title, "description": desc, "datasource": PROM, "targets": targets,
        "_w": w, "_h": h,
        "fieldConfig": {"defaults": {"unit": unit, "color": OTHER, "custom": {
            "drawStyle": "bars" if bars else "line", "lineWidth": 1, "showPoints": "never", "spanNulls": False,
            "fillOpacity": 80 if bars else (60 if stack else 10),
            "stacking": {"mode": "normal" if stack else "none", "group": "A"}}},
            "overrides": overrides},
        "options": {"legend": {"displayMode": "table", "placement": "right", "showLegend": True,
                               "calcs": ["mean", "max", "lastNotNull"], "sortBy": "Mean", "sortDesc": True},
                    "tooltip": {"mode": "multi", "sort": "desc"}},
    }


def refs(*items: tuple) -> list:
    return [target(expr, legend, chr(ord("A") + i)) for i, (expr, legend) in enumerate(items)]


def text(title: str, content: str, w: int = 24, h: int = 6) -> dict:
    return {"type": "text", "title": title, "_w": w, "_h": h, "options": {"mode": "markdown", "content": content}}


# ---------------------------------------------------------------------------
# Coverage: native resource samples vs what Connect knows about
# ---------------------------------------------------------------------------
def coverage_table() -> dict:
    rss = M["rss"]
    sample_sel = f'{G}!=""'
    cols = [
        ("A", "Connect jobs completed (since Connect start)", "short", 150,
         nq.select(nq.named(f'sum by ({G}) ({M["job_completion"]}{{{CJOB}, {G}!=""}})'))),
        ("B", "native RSS samples in range", "short", 130,
         nq.select(nq.named(f'sum by ({G}) (count_over_time({rss}{{{sample_sel}}}[$__range]))'))),
        ("C", "last native sample", "dateTimeFromNow", 140,
         f'({nq.select(nq.named(f"max by ({G}) (max_over_time(timestamp({rss}{{{sample_sel}}})[$__range:]))"))}) * 1000'),
        ("D", "sample processes with content_name", "short", 130,
         nq.select(nq.named(f'count by ({G}) (last_over_time({rss}{{{G}!="", {N}!=""}}[$__range]))'))),
        ("E", "sample processes with workload", "short", 130,
         nq.select(nq.named(f'count by ({G}) (last_over_time({rss}{{{G}!="", {WL}!=""}}[$__range]))'))),
        ("F", "content op spans in range", "short", 120,
         nq.select(nq.named(f'sum by ({G}) (increase({M["span_calls"]}{{{CONTENT_OP_SPANS}}}[$__range]))'))),
    ]
    red_if_missing = [{"matcher": {"id": "byName", "options": "native RSS samples in range"},
                       "properties": [{"id": "noValue", "value": "none"},
                                      {"id": "custom.cellOptions", "value": {"type": "color-background"}},
                                      {"id": "thresholds", "value": {"mode": "absolute", "steps": [
                                          {"color": "red", "value": None}, {"color": "green", "value": 1}]}}]}]
    return merged_table(
        "Coverage: which content has native resource samples", cols,
        "One row per content item seen natively (Connect job metrics, content.resource.sample spans, or content "
        "spans). A row with Connect jobs but no native RSS samples is content Connect runs that emits no "
        "content.resource.sample span in the range: rendered documents and notebooks between runs, apps without "
        "the sampler, content with Traces disabled. Content that never ran a job is only counted in the 'Content "
        "items in Connect' tile. The content_name / workload columns show whether the span labels have arrived; "
        "until then names come from Connect's job metrics and the workload reads 'untagged'. Content with no name "
        "anywhere is listed by its GUID."
        + dd(f"Table widget: job.completion by content.name (OTLP) next to a count of {SPANS['sample']} spans "
             "by content.name (APM > Generate Metrics, count)."),
        [(N, "Content", 200), (WL, "Workload", 110), (G, "GUID", 290)], "native RSS samples in range",
        h=12, extra_overrides=red_if_missing)


# ---------------------------------------------------------------------------
# Layout
# ---------------------------------------------------------------------------
INTRO_MD = f"""
**Native only.** Every panel reads Posit Connect's own OpenTelemetry: Connect server metrics over OTLP
(`job.completion`, `job.duration`, `content.count`, carrying `content.name`) and metrics the collector
derives from spans: Connect's server spans, and the `{SPANS['sample']}` span each content process
emits every 15 s and Connect forwards (`is_public=true`). No external exporter.

Each sample totals the content's process subtree (the process running the sampler and its live
descendants), so CPU and memory in child processes count toward their app (resource-burner burns its CPU in
child processes). **What it does not see:** content that emits no sample spans (rendered documents between
runs, content without the sampler), and a descendant reparented out of the subtree: see **Coverage**.
Names and workload come from span attributes `content.name` / `workload`; until those arrive, names
come from Connect's job metrics and the workload reads `untagged`. Compare against the external
exporter in [Connect relative resource usage](/d/{RELATIVE_UID}).
"""


def panels_spec() -> list:
    n_leg, wl_leg = "{{" + N + "}}", "{{" + WL + "}}"
    req_rate = nq.select(nq.named(
        f'sum by ({G}, {SPAN}) (rate({M["span_calls"]}{{{CONTENT_OP_SPANS}}}[$__rate_interval]))'))
    req_p95 = nq.select(nq.named(
        f'histogram_quantile(0.95, sum by (le, {G}, {SPAN}) '
        f'(rate({M["span_duration_bucket"]}{{{CONTENT_OP_SPANS}}}[$__rate_interval])))'))

    def worker_p95(span: str) -> str:
        return nq.select(nq.named(
            f'histogram_quantile(0.95, sum by (le, {G}) (rate({M["span_duration_bucket"]}'
            f'{{{G}!="", {SPAN}="{span}"}}[$job_window])))'))

    jobs_inc = nq.select(nq.named(
        f'sum by ({G}, {ST}, {EC}) (increase({M["job_completion"]}{{{CJOB}, {G}!=""}}[$job_window]))'))
    jobs_range = nq.select(nq.named(
        f'sum by ({G}, {ST}, {EC}) (increase({M["job_completion"]}{{{CJOB}, {G}!=""}}[$__range]))'))

    def job_q(q: float) -> str:
        return nq.select(nq.named(
            f'histogram_quantile({q}, sum by (le, {G}) (rate({M["job_duration_bucket"]}{{{CJOB}, {G}!=""}}[$job_window])))'))

    native_rss_total, native_cpu_total = nq.total("rss"), nq.total("cpu")
    covered, rest = "covered by native samples (all apps)", "host used, not in native samples"
    split_colours = {covered: WORKLOAD_COLOURS["production"], rest: WORKLOAD_COLOURS["untagged"]}
    samples_per_app = nq.select(nq.named(f'sum by ({G}) (count_over_time({M["rss"]}{{{G}!=""}}[$__range]))'))
    return [
        text("What 'native' means here", INTRO_MD, h=7),

        row("Per-app memory and CPU (content.resource.sample spans)"),
        timeseries("RSS by app (span-reported)", refs((nq.by("rss", N), n_leg)),
                   "Resident memory each app reports for its own process subtree (content.memory.rss_bytes on "
                   f"{SPANS['sample']}, summed over the app's processes = job_key). Stacked." + dd(DD_RSS + "."),
                   "bytes"),
        timeseries("CPU cores by app (span-reported)", refs((nq.by("cpu", N), n_leg)),
                   "CPU cores per app: deriv() of the cumulative content.cpu.user_seconds + system_seconds per "
                   "process over $__rate_interval, summed over the app's processes. Stacked." + dd(DD_CPU + "."),
                   "short"),

        row("Share by app and by workload"),
        pie("Memory share by app", nq.by("rss", N), n_leg,
            "Current span-reported RSS per app as a share of the selected apps." + dd(DD_RSS + ", Pie chart widget."),
            "bytes", APP_COLOURS),
        pie("CPU share by app", nq.by("cpu", N), n_leg,
            "Current span-reported CPU cores per app as a share of the selected apps." + dd(DD_CPU + ", Pie chart widget."),
            "short", APP_COLOURS),
        pie("Memory share by workload", nq.by("rss", WL), wl_leg,
            "Span-reported RSS summed by the workload span attribute (untagged = no workload label yet)."
            + dd(DD_RSS.replace("grouped by content.name", "grouped by workload") + ", Pie chart widget."),
            "bytes", WORKLOAD_COLOURS, w=6, labels=("name", "percent")),
        pie("CPU share by workload", nq.by("cpu", WL), wl_leg,
            "Span-reported CPU cores summed by the workload span attribute."
            + dd(DD_CPU.replace("sum by content.name", "sum by workload") + ", Pie chart widget."),
            "short", WORKLOAD_COLOURS, w=6, labels=("name", "percent")),
        pct_timeseries("Relative memory over time by app", nq.by("rss", N), n_leg,
                       "Each app's span-reported RSS as a percentage of the selected apps (100% stacked); tooltip "
                       "and legend show bytes." + dd(DD_RSS + ", Timeseries widget, area, divided by the ungrouped sum."),
                       "bytes", w=12),
        pct_timeseries("Relative CPU over time by app", nq.by("cpu", N), n_leg,
                       "Each app's span-reported CPU cores as a percentage of the selected apps (100% stacked)."
                       + dd(DD_CPU + ", Timeseries widget, area, divided by the ungrouped sum."),
                       "short", w=12),
        pct_timeseries("Relative memory over time by workload", nq.by("rss", WL), wl_leg,
                       "Span-reported RSS share per workload (100% stacked)."
                       + dd(DD_RSS.replace("grouped by content.name", "grouped by workload") + "."),
                       "bytes", w=12, colours=WORKLOAD_COLOURS),
        pct_timeseries("Relative CPU over time by workload", nq.by("cpu", WL), wl_leg,
                       "Span-reported CPU share per workload (100% stacked)."
                       + dd(DD_CPU.replace("sum by content.name", "sum by workload") + "."),
                       "short", w=12, colours=WORKLOAD_COLOURS),

        row("Per-app detail"),
        native_usage_table(),
        bargauge("RSS ranking (span-reported)", nq.by("rss", N),
                 "Apps ranked by current span-reported RSS." + dd(DD_RSS + ", Top List widget."), "bytes"),
        bargauge("CPU ranking (span-reported)", nq.by("cpu", N),
                 "Apps ranked by current span-reported CPU cores." + dd(DD_CPU + ", Top List widget."), "short"),

        row("Connect-native jobs and requests (server OTLP + spans)"),
        timeseries("Job completions by status / exit code",
                   refs((jobs_inc, n_leg + " {{" + ST + "}} exit={{" + EC + "}}")),
                   "Completed jobs per app, status and exit code over $job_window (Connect's job.completion). "
                   "Exit 137 = SIGKILL (OOM killer or an explicit kill); interactive content stopped normally can "
                   "also exit 130/137/143 and is recorded as success."
                   + dd(f"job.completion by content.name, job.status, job.exit_code ({DD_JOBS}); as_count()."),
                   "short", suffix="( .*)?", bars=True, w=12, h=8),
        timeseries("Job duration p95 / p50 per app",
                   refs((job_q(0.95), n_leg + " p95"), (job_q(0.50), n_leg + " p50")),
                   "Process (job) lifetime per app from Connect's job.duration histogram over $job_window: "
                   "renders, scheduled notebooks, app workers." + dd(f"p95:job.duration by content.name ({DD_JOBS})."),
                   "s", suffix="( .*)?", stack=False, w=12, h=8, dashed=".* p50$"),
        merged_table("Job outcomes in range", [("A", "jobs", "short", 80, f"sort_desc({jobs_range})")],
              "Every app / status / exit-code combination completed in the dashboard range."
              + dd(f"Table widget on job.completion by content.name, job.status, job.exit_code ({DD_JOBS})."),
              [(N, "Content", 200), (WL, "Workload", 110), (ST, "Status", 90), (EC, "Exit code", 80)], "jobs",
              w=8, h=9),
        timeseries("Content requests/s per app (content spans)", refs((req_rate, n_leg + " {{" + SPAN + "}}")),
                   "Operation spans the content emits and Connect forwards (search.request, report.load, ...; the "
                   f"sampler and {SPANS['telemetry_write']} side-write spans excluded), per second, from the "
                   "collector's spanmetrics. Connect's own spans carry no per-request content id here, so this is "
                   "the per-app request rate." + dd("APM trace metrics trace.<span>.hits by content.name, or "
                                                    "APM > Generate Metrics (count) on the content spans."),
                   "reqps", suffix="( .*)?", w=8, h=9),
        timeseries("Content request latency p95 per app", refs((req_p95, n_leg + " {{" + SPAN + "}}")),
                   "p95 duration of the same content operation spans (spanmetrics histogram)."
                   + dd("p95 of APM trace metric trace.<span>.duration by content.name."),
                   "ms", suffix="( .*)?", stack=False, w=8, h=9),
        timeseries("Connect worker start and connect p95 per app",
                   refs((worker_p95(SPANS["startup"]), n_leg + " start"),
                        (worker_p95(SPANS["conn_await"]), n_leg + " connect")),
                   f"Connect's own spans per app over $job_window: {SPANS['startup']} (cold start of a content "
                   f"process) and {SPANS['conn_await']} (Connect waiting to reach a worker; about one per worker "
                   "process, not one per request)."
                   + dd(f"APM trace metrics trace.{SPANS['startup']}.duration / trace.{SPANS['conn_await']}.duration "
                        "by content.guid, p95."),
                   "ms", suffix="( .*)?", stack=False, w=24, h=8, dashed=".* connect$"),
        row("Coverage (native resource samples vs what Connect knows)"),
        stat("Content items in Connect",
             f'max({M["content_count"]}{{{CJOB}, content_type="", access_type="", runtime_language=""}})',
             "Connect's content.count, all content items (ignores the filters)." + dd("content.count (OTLP gauge)."),
             "short", w=5),
        stat("With a completed Connect job",
             f'count(count by ({G}) ({M["job_completion"]}{{{CJOB}, {G}!=""}})) or vector(0)',
             "Content items with at least one job.completion series since Connect started."
             + dd("count of content.name values on job.completion."), "short", w=5),
        stat("With native resource samples in range",
             f'count(count by ({G}) (last_over_time({M["rss"]}{{{G}!=""}}[$__range]))) or vector(0)',
             f"Content items that emitted at least one {SPANS['sample']} span in the dashboard range."
             + dd(f"count of content.name values on the {SPANS['sample']} span metric."), "short", w=5),
        stat("Samples labelled content_name",
             f'count(count by ({G}) (last_over_time({M["rss"]}{{{G}!="", {N}!=""}}[$__range]))) or vector(0)',
             "Content items whose samples carry the content.name span attribute (set from CONTENT_NAME). Equals "
             "the tile on the left once every sampled app sets it." + dd("same count, content.name tag present."),
             "short", w=5),
        stat("Samples labelled workload",
             f'count(count by ({G}) (last_over_time({M["rss"]}{{{G}!="", {WL}!=""}}[$__range]))) or vector(0)',
             "Content items whose samples carry the workload span attribute (set from WORKLOAD)."
             + dd("same count, workload tag present."), "short", w=4),
        timeseries("Host memory used vs covered by native samples",
                   refs((native_rss_total, covered), (f"{nq.host_mem_used()} - {native_rss_total}", rest)),
                   "Host used memory (MemTotal - MemAvailable, page cache excluded) split into the sum of every "
                   "app's span-reported RSS and the rest: Connect server, OS, other host services, content "
                   "without samples. Ignores the variable filters."
                   + dd("system.mem.total - system.mem.usable against the sum of the sample RSS metric."),
                   "bytes", colours=split_colours, w=12, h=8),
        timeseries("Host CPU busy vs covered by native samples",
                   refs((native_cpu_total, covered), (f"{nq.host_busy_cores()} - {native_cpu_total}", rest)),
                   "Busy host cores (node_exporter, not idle / iowait / steal) split into the sum of every app's "
                   "span-reported CPU and the rest. A large rest while an app is busy means it burns CPU outside "
                   "its own process (children). Ignores the variable filters."
                   + dd("system.cpu.user + system.cpu.system (x cores) against the sum of the sample CPU metric."),
                   "short", colours=split_colours, w=12, h=8),
        coverage_table(),
        bargauge("Native samples in range per app", f"sum by ({N}) ({samples_per_app})",
                 f"{SPANS['sample']} samples per app in the range (one every 15 s per process)."
                 + dd(f"count of {SPANS['sample']} spans by content.name."), "short", w=24, h=9),
    ]


def layout() -> list:
    out, x, y, row_h, pid = [], 0, 0, 0, 1
    for p in panels_spec():
        w, h = p.pop("_w"), p.pop("_h")
        if x + w > 24 or p["type"] == "row":
            x, y, row_h = 0, y + row_h, 0
        p["id"] = pid
        pid += 1
        p["gridPos"] = {"h": h, "w": w, "x": x, "y": y}
        out.append(p)
        x += w
        row_h = max(row_h, h)
        if p["type"] == "row":
            x, y, row_h = 0, y + h, 0
    return out


def templating() -> list:
    def query_var(name: str, label: str, query: str, regex: str) -> dict:
        return {"name": name, "label": label, "type": "query", "datasource": PROM,
                "definition": query, "query": {"query": query, "refId": f"{name}-var", "qryType": 3},
                "refresh": 2, "sort": 1, "regex": regex, "hide": 0, "multi": True, "includeAll": True,
                "allValue": ".*", "current": {"selected": True, "text": ["All"], "value": ["$__all"]}, "options": []}

    cjob = f'label_values({M["job_completion"]}, job)'
    return [
        {"name": "prom", "label": "Prometheus", "type": "datasource", "query": "prometheus", "current": {},
         "hide": 0, "refresh": 1, "regex": "", "options": [], "includeAll": False, "multi": False},
        query_var(WL, "Workload (span attribute)", nq.var_workload_query(), nq.label_regex(WL)),
        query_var(N, "Content", nq.var_content_query(), nq.label_regex(N)),
        {"name": "connect_job", "label": "Connect metrics source (scrape job)", "type": "query", "datasource": PROM,
         "definition": cjob, "query": {"query": cjob, "refId": "connect_job-var", "qryType": 1},
         "refresh": 2, "sort": 1, "regex": "", "hide": 0, "multi": False, "includeAll": False, "current": {},
         "options": []},
        {"name": "job_window", "label": "Job rate window", "type": "custom", "query": "15m,30m,1h,3h",
         "current": {"selected": True, "text": "30m", "value": "30m"}, "hide": 0, "multi": False, "includeAll": False,
         "options": [{"selected": v == "30m", "text": v, "value": v} for v in ("15m", "30m", "1h", "3h")]},
    ]


def links() -> list:
    return [{"title": title, "type": "link", "url": f"/d/{uid}", "icon": "dashboard", "keepTime": True,
             "includeVars": False, "targetBlank": False, "tags": [], "asDropdown": False, "tooltip": tip}
            for title, uid, tip in (
                ("Connect capacity and health", CAPACITY_UID, "Absolute capacity / health view"),
                ("Connect relative resource usage", RELATIVE_UID,
                 "Per-app shares, native vs external exporter comparison"))]


def build() -> dict:
    return {
        "uid": DASHBOARD_UID,
        "title": DASHBOARD_TITLE,
        "description": "Per-app CPU / RAM and per-workload shares on one Posit Connect host from Connect's native "
                       "OpenTelemetry only (server OTLP metrics + content spans Connect forwards). Every panel "
                       "description names the Datadog equivalent.",
        "tags": DASHBOARD_TAGS,
        "timezone": "utc",
        "editable": True,
        "graphTooltip": 1,
        "refresh": "30s",
        "time": {"from": "now-1h", "to": "now"},
        "schemaVersion": 41,
        "version": 1,
        "templating": {"list": templating()},
        "annotations": {"list": [
            {"builtIn": 1, "datasource": {"type": "grafana", "uid": "-- Grafana --"}, "enable": True, "hide": True,
             "iconColor": "rgba(0, 211, 255, 1)", "name": "Annotations & Alerts", "type": "dashboard"}]},
        "panels": layout(),
        "links": links(),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("-o", "--output", default=str(pathlib.Path(__file__).with_name("connect-native-otel.json")))
    args = ap.parse_args()
    dash = build()
    pathlib.Path(args.output).write_text(json.dumps(dash, indent=2) + "\n")
    n = sum(1 for p in dash["panels"] if p["type"] not in ("row", "text"))
    print(f"wrote {args.output}: {n} query panels")


if __name__ == "__main__":
    main()
