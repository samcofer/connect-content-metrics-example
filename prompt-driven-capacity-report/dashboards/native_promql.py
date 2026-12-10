"""PromQL for the native per-app view, shared by all three dashboard builders.

"Native" = Posit Connect's own OpenTelemetry signals only, no external exporter:

- Connect server metrics over OTLP (job_completion_total, job_duration_seconds_*, content_count, ...);
  ContentNameEnrichmentEnabled puts content_name on the ones that carry content_guid.
- Metrics the lab collector derives from spans: Connect's server spans (spanmetrics) and the content's
  own spans that Connect forwards to the external OTLP endpoint (is_public=true), in particular the
  content.resource.sample span every 15 s (signal_to_metrics -> content_memory_rss_bytes,
  content_cpu_{user,system}_seconds, one series per content process = job_key).

Label contract for span-derived series (span attribute -> Prometheus label):
  content.guid -> content_guid   resource attribute on content processes, copied onto spans by the collector
  content.name -> content_name   span attribute, set by the content from CONTENT_NAME
  workload     -> workload       span attribute, set by the content from WORKLOAD
  job.key      -> job_key        one content process

named() keeps every panel readable while content_name / workload are missing on the spans:
name and workload come from the newest content.resource.sample series that has content_name;
else the name comes from Connect's job metrics (workload "untagged"); else the guid is the name.

Stdlib only, no side effects. Imported by build_native_dashboard.py, build_dashboard.py and
build_relative_dashboard.py.
"""
from __future__ import annotations

G, N, WL = "content_guid", "content_name", "workload"
SPAN, CJOB_LABEL = "span_name", "job"
UNTAGGED = "untagged"  # same value the exporter uses for content without a workload tag

METRICS = {
    # content.resource.sample span -> otelcol signal_to_metrics (gauges, one series per job_key)
    "rss": "content_memory_rss_bytes",           # content.memory.rss (By)
    "cpu_user": "content_cpu_user_seconds",      # content.cpu.user (s): cumulative process seconds
    "cpu_system": "content_cpu_system_seconds",  # content.cpu.system (s)
    "cache_size": "cache_size_bytes",            # cache.size (By)
    # spanmetrics over Connect's server spans and the forwarded content spans
    "span_calls": "traces_span_metrics_calls_total",
    "span_duration_bucket": "traces_span_metrics_duration_milliseconds_bucket",
    # Connect server metrics (OTLP)
    "job_completion": "job_completion_total",
    "job_duration_bucket": "job_duration_seconds_bucket",
    "content_count": "content_count",
    # node_exporter (host size)
    "mem_total": "node_memory_MemTotal_bytes",
    "mem_available": "node_memory_MemAvailable_bytes",
    "cpu_seconds": "node_cpu_seconds_total",
}
SPANS = {
    "sample": "content.resource.sample",
    "telemetry_write": "telemetry.write",
    "startup": "worker.process.startup",
    "conn_await": "worker.connection.await",
}
# service_name on Connect's own spans (observed on Connect 2026.11.1; content spans carry their own).
CONNECT_SERVICE = "posit-connect"
NODE_JOB = 'job="node"'
# OTLP-pushed series get no staleness markers, so a stopped process would linger for the 5 min
# lookback. last_over_time over 4 sample intervals drops it after a minute.
SAMPLE_WINDOW = "1m"

M = METRICS
CJOB = f'{CJOB_LABEL}=~"$connect_job"'
# Content-emitted operation spans (requests): not Connect's own spans, not the sampler / side write.
CONTENT_OP_SPANS = (f'{G}!="", service_name!="{CONNECT_SERVICE}", '
                    f'{SPAN}!~"{SPANS["sample"]}|{SPANS["telemetry_write"]}"')


def connect_names() -> str:
    """content_guid -> content_name from Connect's own job metrics (one series per guid)."""
    return f'topk by ({G}) (1, group by ({G}, {N}) ({M["job_completion"]}{{{G}!="", {N}!=""}}))'


def meta() -> str:
    """content_guid -> (content_name, workload), value 1, at most one series per guid.

    Span labels win (newest labelled sample series, so a re-tag takes over at once); Connect's
    job metrics fill the name for content without labelled samples. workload "" -> untagged.
    """
    spans = (f'group by ({G}, {N}, {WL}) (topk by ({G}) (1, '
             f'max by ({G}, {N}, {WL}) (timestamp({M["rss"]}{{{G}!="", {N}!=""}}))))')
    return f'label_replace({spans} or on ({G}) {connect_names()}, "{WL}", "{UNTAGGED}", "{WL}", "")'


def named(expr: str) -> str:
    """Attach content_name + workload to a per-content_guid expression (expr must not carry them)."""
    return (f'({expr}) * on ({G}) group_left ({N}, {WL}) {meta()}'
            f' or on ({G}) label_replace(label_replace(({expr}), "{N}", "$1", "{G}", "(.+)"),'
            f' "{WL}", "{UNTAGGED}", "", "")')


def select(expr: str, workload: bool = True, content: bool = True) -> str:
    """Filter a computed expression by $workload / $content_name (regex, like =~).

    named() synthesises labels, so a selector can't filter them. label_replace() sets a marker label
    where the regex matches, `and` keeps the marked series, a last label_replace() drops the marker.
    """
    keys = ([("keep_wl", WL, "$workload")] if workload else []) + \
           ([("keep_cn", N, "$content_name")] if content else [])
    if not keys:
        return expr
    tagged, want = expr, "vector(1)"
    for key, label, var in keys:
        tagged = f'label_replace({tagged}, "{key}", "1", "{label}", "{var}")'
        want = f'label_replace({want}, "{key}", "1", "", "")'
    out = f'{tagged} and on ({", ".join(k for k, _, _ in keys)}) {want}'
    for key, _, _ in keys:
        out = f'label_replace({out}, "{key}", "", "", "")'
    return out


# ---------------------------------------------------------------------------
# Per-content_guid building blocks (sum over the content's processes)
# ---------------------------------------------------------------------------
def rss_by_guid() -> str:
    return f'sum by ({G}) (last_over_time({M["rss"]}{{{G}!=""}}[{SAMPLE_WINDOW}]))'


def cpu_by_guid() -> str:
    """CPU cores: deriv() of the cumulative CPU seconds per process (rate() would flag a non-counter)."""
    return (f'sum by ({G}) (deriv({M["cpu_user"]}{{{G}!=""}}[$__rate_interval]))'
            f' + sum by ({G}) (deriv({M["cpu_system"]}{{{G}!=""}}[$__rate_interval]))')


def processes_by_guid() -> str:
    return f'count by ({G}) (last_over_time({M["rss"]}{{{G}!=""}}[{SAMPLE_WINDOW}]))'


BASE = {"rss": rss_by_guid, "cpu": cpu_by_guid, "processes": processes_by_guid}


def app(kind: str, workload: bool = True, content: bool = True) -> str:
    """Per-guid series of `kind` with content_name / workload attached and the variables applied."""
    return select(named(BASE[kind]()), workload, content)


def by(kind: str, *labels: str, workload: bool = True, content: bool = True) -> str:
    return f'sum by ({", ".join(labels)}) ({app(kind, workload, content)})'


def total(kind: str) -> str:
    """Unfiltered total over all content (0 when nothing reports)."""
    return f'(sum({BASE[kind]()}) or vector(0))'


def host_mem_total() -> str:
    return f'sum({M["mem_total"]}{{{NODE_JOB}}})'


def host_mem_used() -> str:
    return f'({host_mem_total()} - sum({M["mem_available"]}{{{NODE_JOB}}}))'


def host_cores() -> str:
    return f'count(count by (cpu) ({M["cpu_seconds"]}{{{NODE_JOB}}}))'


def host_busy_cores() -> str:
    return f'sum(rate({M["cpu_seconds"]}{{{NODE_JOB}, mode!~"idle|iowait|steal"}}[$__rate_interval]))'


def universe() -> str:
    """Every content_guid seen natively: samples in range, Connect job metrics, content spans."""
    return (f'group by ({G}) (last_over_time({M["rss"]}{{{G}!=""}}[$__range]))'
            f' or group by ({G}) ({M["job_completion"]}{{{G}!=""}})'
            f' or group by ({G}) ({M["span_calls"]}{{{CONTENT_OP_SPANS}}})')


def var_workload_query() -> str:
    """query_result() for the workload variable (includes the synthesised "untagged")."""
    return f'query_result(group by ({WL}) ({named(universe())}))'


def var_content_query(workload: bool = True) -> str:
    """query_result() for the content_name variable, chained on $workload."""
    return f'query_result(group by ({N}) ({select(named(universe()), workload=workload, content=False)}))'


def label_regex(label: str) -> str:
    return f'/{label}="([^"]+)"/'
