# Per-content CPU and memory from Posit Connect: the two paths

A summary of the two ways to get CPU and memory **per content item** out of Posit Connect and into
an APM such as Datadog, with their maintenance and granularity trade-offs. Everything here ran on
the lab in this repository (Posit Connect 2026.11.1 unless noted).

## What Connect gives you natively today

Connect 2026.11 does **not** export per-content CPU or memory over OpenTelemetry. What it has:

| Source | Per content? | CPU / memory? | Notes |
| --- | --- | --- | --- |
| Per-job metrics, REST (`Applications.MetricsCollectionEnabled` or per-item `metrics_collection_enabled`; `GET /__api__/v1/content/{guid}/jobs/{key}/metrics`) | Yes | Yes | Pull only, not OTel. Accurate for interactive content. Renders are measured at the render supervisor, so they undercount badly ([reprex-static-render/](reprex-static-render/): self-measured 3.99 cores / 1546 MB, Connect recorded 0 / 27 MB). Not recorded for off-host execution. |
| Server OpenTelemetry (`job.completion`, `job.duration`, `content.count`) | Yes (`content.guid`, `content.name`) | No | Job outcomes and durations only. |
| Content-origin OTel **metrics** | n/a | n/a | Dropped by Connect's embedded collector: a content item can emit them, but they never reach the `[OTLPEndpoint]` (verified on 2026.10.0, [otel-content-export/evidence/connect-collector-pipeline.md](otel-content-export/evidence/connect-collector-pipeline.md)). |

The APM's own host and process data doesn't fill the gap. Datadog Live Processes groups processes
by command by default, and every Python content process has the same command name, so many
content items show up as a few shared processes with no content name.

## The two paths at a glance

| | Path 1: OS-level process monitor (administrator) | Path 2: application-side OpenTelemetry (content) |
| --- | --- | --- |
| How it works | A service on each Connect node reads Connect's process list (`GET /__api__/v1/system/processes`, documented from 2026.11.0), walks each PID's `/proc` subtree, labels the totals with the content name and `workload` tag, and exposes them for the local agent to scrape (OpenMetrics) | Each content item opens a `content.resource.sample` span every 15 s carrying its own CPU, RSS and process count, plus `content.name` and `workload`. The span sets `is_public=true`, so Connect forwards it through its own collector to the `[OTLPEndpoint]`. The APM turns span attributes into metrics (Datadog: APM > Generate Metrics) |
| Who maintains it | The Connect administrators: one service, its Python environment and an administrator API key on every Connect node | Every content owner: a helper module in each bundle and two environment variables per item. The administrators turn on OTel server-wide and per item |
| Content changes | None | Yes, in every item you want measured |
| Covers | Everything Connect runs on that node, **including renders** (the subtree catches the kernel or child process doing the work) and content you don't own | Instrumented content that is running. Python apps get Connect's injected SDK. A rendered Jupyter notebook works only if its bundle ships the OTel SDK. Other renders (Quarto, R Markdown) and uninstrumented content are not covered |
| Misses | Processes on other nodes (run one per node); off-host / Kubernetes execution (the process list has no local PID) | Content without the helper. A process that leaves the app's subtree. R needs `otelsdk` (not verified in the lab) |
| Granularity | Per content item and job type, every poll (default 5 s). CPU and RSS only. RSS counts shared pages in every process | Per content item and per process, at the app's chosen interval (15 s here). Can also carry values only the app knows: cache size, hit rate, timings of its own operations |
| Names and tags | From the Connect API, so a rename or retag shows up on the next metadata refresh (5 min) | From the content's `CONTENT_NAME` / `WORKLOAD` variables. A rename keeps the old label until the variables are updated |
| Relies on | A documented API (or the internal `/__api__/metrics/procs` before 2026.11.0) and world-readable `/proc` | **Undocumented Connect behavior**: the `is_public` span attribute and `[OpenTelemetry] PublicTracesOnly` decide what Connect forwards. Fine for a pilot; confirm with Posit before relying on it |
| APM cost | Custom metrics per content item and metric | Span ingestion, plus custom metrics generated from the spans |
| Code here | [prompt-driven-capacity-report/exporter/](prompt-driven-capacity-report/exporter/README.md) (systemd service), [content-monitor/](content-monitor/README.md) (same technique as a Connect app) | [otel-content-export/](otel-content-export/README.md) (the technique), [apps/_shared/labcommon.py](prompt-driven-capacity-report/apps/_shared/labcommon.py) (the helper), [infra/50-native-otel.sh](prompt-driven-capacity-report/infra/50-native-otel.sh) and [infra/native_coverage.py](prompt-driven-capacity-report/infra/native_coverage.py) (rollout and coverage check) |

## What the lab showed

Both paths ran side by side on one host (4 vCPU, 16 GB) with seven content items: four FastAPI
services, a scheduled Jupyter notebook, and two burners with a known load.

- **They agree.** Per app, the two sources matched within 1 MiB of RSS and 0.05 cores of CPU,
  child-process CPU included (2026-12-10, after the helper moved from `/proc/self` to the
  process subtree; before that, an app that burns CPU in child processes reported 0.4% of it).
- **Coverage, 2026-12-11:** `native_coverage.py` found every running item (21 of 21: the six
  long-running items above plus 15 small report-viewer apps built on the same helper) reporting natively with name and
  workload labels, the scheduled notebook
  reporting through its renders, and no content telemetry bypassing Connect's collector. The only
  gap was a static site, which has no process to measure.
- **Path 1 is the one that sees renders it was not told about.** In the 2026-12-09 run, Connect's
  own per-job number for a notebook render read 29.7 MB and 0 CPU, against 2.885 GB and about 2
  cores measured over the subtree ([reports/03-memory-accounting.md](prompt-driven-capacity-report/reports/03-memory-accounting.md)).

![Native per-app memory and CPU, by app and by workload](prompt-driven-capacity-report/dashboards/img/connect-native-otel.png)

*Path 2 only: per-app RSS and CPU from the content's own spans, forwarded by Connect (last 3 h,
2026-12-11).*

![Native vs exporter per app](prompt-driven-capacity-report/dashboards/img/native-vs-exporter.png)

*Both paths on the same apps: solid = path 2 (spans), dashed = path 1 (exporter). The CPU ratio
column is noisy for idle apps (near-zero over near-zero).*

## Choosing

- **Path 1** when you need everything on the node measured now, renders included, without
  touching content, and the team can run and patch a small service on each Connect node.
- **Path 2** when content owners can adopt a shared helper, you want application-level values
  next to CPU and memory, and you accept the undocumented forwarding gate.
- **Both** when you want path 2's application view and path 1 as the backstop for content that
  isn't instrumented. That is how the lab ran.

Either way, turn on `[OpenTelemetry] Enabled`, an `[OTLPEndpoint]` pointing at the node-local
agent, and `otel_enabled=true` on each item (default false) to get Connect's own job metrics and
spans. Panel-by-panel Datadog equivalents are in
[dashboards/datadog-mapping.md](prompt-driven-capacity-report/dashboards/datadog-mapping.md).

## Limits of this evidence

- One host, local execution. Multi-node and off-host execution were not tested.
- An OpenTelemetry Collector, Prometheus, Tempo and Grafana stood in for the Datadog Agent and
  backend. The Datadog side was not run end to end.
- The lab host was torn down on 2026-12-11. [INTEGRATION.md](prompt-driven-capacity-report/INTEGRATION.md)
  rebuilds it from zero.

Example and reference code, not a supported Posit product.
