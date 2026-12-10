# Prompt-driven capacity report lab

A synthetic, single-host Posit Connect lab that produces the telemetry a capacity and health
review needs, and exports it as an evidence bundle that Claude turns into written reports. The
folder contains:

- **The lab**: Posit Connect 2026.11.1 on one Ubuntu 24.04 host (4 vCPU, 16 GB) running five
  stand-in content items with deliberately different memory behavior, plus a load generator
  with scripted incidents. Two optional burners with a flat, known load (`resource-burner`,
  `workload: analytics`, and [`fastapi-load-app`](../examples/fastapi-load-app/README.md),
  `workload: load-test`) check the per-content attribution end to end.
- **An open-source stand-in for a commercial APM**: OpenTelemetry Collector, Prometheus,
  Tempo, Loki and Grafana on the same host. Every panel is mapped to its Datadog equivalent in
  [dashboards/datadog-mapping.md](dashboards/datadog-mapping.md).
- **A per-content attribution exporter** that measures CPU and RSS per content item from
  `/proc`, renders included.
- **An evidence-bundle exporter** that writes one run window of lab telemetry to `bundle.json`,
  with the source and query behind every series.
- **Sample reports**: [reports/](reports/README.md) holds 15 capacity and health reports from one
  full lab run, generated with Claude from the bundle.
  [INTEGRATION.md step 9](INTEGRATION.md#9-reports-workstation) describes the method.

Runbooks: [INTEGRATION.md](INTEGRATION.md) (deploy from zero, in the order that ran on the lab)
and [TEARDOWN.md](TEARDOWN.md) (ordered removal, plus a single-step rollback table).

## Architecture

```
 Lab host (Ubuntu 24.04, 4 vCPU / 16 GB, no swap)
 ----------------------------------------------------------------------------------------------
  load/loadgen.py ---HTTP--> Posit Connect :3939
  load/scenarios/*.sh          |  search-svc  geo-svc  lookup-svc  sandbox-dev   (FastAPI, apps/)
   (page cache, memory         |  nightly-batch                    (Jupyter, scheduled every 15 min)
    pressure)                  |  optional: resource-burner        (FastAPI, apps/, workload analytics)
  keep-burn loop ---/burn----> |  optional: fastapi-load-app       (FastAPI, ../examples/, workload load-test)
                               |
                               |-- OTLP/HTTP traces+metrics+logs --> otelcol :4318
                               |                                      |-> Tempo :3200 (traces, TraceQL metrics)
                               |                                      |-> Prometheus :9090 (OTLP receiver,
                               |                                      |     + span_metrics / signal_to_metrics)
                               |                                      '-> Loki :3100 (logs)
                               |-- Prometheus listener :3232 -------> Prometheus  job="connect"
                               '-- /__api__ process map --> exporter :9464 --> Prometheus  job="connect-content-exporter"
  node_exporter :9100 -------------------------------------------------> Prometheus  job="node"
  Grafana :3000  <-- Prometheus, Tempo, Loki     (dashboards/connect-capacity.json + connect-relative-usage.json,
                                                   folder "Capacity Lab", linked to each other)
  bundle/export_bundle.py <-- Prometheus + Tempo + Connect REST API --> bundle/out/bundle.json
 ----------------------------------------------------------------------------------------------
 Workstation
  compact view of bundle.json + your capacity prompts --> Claude --> reports/NN-<slug>.md
```

## Components

| Path | What it is | Runs on |
| --- | --- | --- |
| [infra/](infra/README.md) | Connect install + gcfg (`10`), the Docker Compose observability stack (`20`), per-content OTel switch (`30`), end-to-end check (`40`) | lab host |
| [exporter/](exporter/README.md) | `connect-content-exporter`: per-content CPU, RSS and process count from `/proc`, joined to Connect's process map and `workload` tags, on `:9464` | lab host (systemd) |
| [apps/](apps/README.md) | The five stand-in content items, the opt-in `resource-burner`, and `deploy.py` (deploy, settings, tags, schedule, stale-job reap, delete; `--only` for one app) | Connect |
| [../examples/fastapi-load-app/](../examples/fastapi-load-app/README.md) | The second burner (`workload: load-test`): about 1.3 GB and 1 core, kept busy by a keep-burn loop | Connect (loop: lab host) |
| [dashboards/](dashboards/README.md) | Grafana dashboard generators and JSON (`connect-capacity`, absolute capacity and health; `connect-relative-usage`, each app's and workload's share of host memory and CPU), query checker, phase annotations, Datadog mapping | lab host (Grafana) |
| [load/](load/README.md) | Phased load generator and the two incident scenarios | lab host |
| [bundle/](bundle/README.md) | Evidence-bundle exporter (`bundle.json` + CSVs) driven by `metrics.yaml` | lab host |
| [reports/](reports/README.md) | 15 sample capacity and health reports from one lab run, with fact-check notes and dashboard screenshots | workstation |

## Quick start: re-deploy from zero

Full commands, checks and expected output are in [INTEGRATION.md](INTEGRATION.md). In short:

1. **Provision** an Ubuntu 24.04 host with 4 vCPU, 16 GB RAM, no swap and at least 40 GB of disk.
   Allow inbound 3939 and 3000 from your workstation. You need a Posit Connect license file.
2. **Copy** this folder to `~/capacity-report` on the host, and the license to `/tmp/PCT.lic`.
3. **Infra**: `infra/10-connect.sh`, then `infra/20-observability.sh`. Export `CONNECT_SERVER`
   and `CONNECT_API_KEY`.
4. **Exporter**: confirm the scrape job is in `prometheus.yml`, install the systemd service,
   and check for `up=1`.
5. **Apps**: create `/srv/capacity-lab-telemetry`, then run `apps/deploy.py --env
   TELEMETRY_DB=...`. Check the settings, tags and schedule, then run `infra/40-verify.sh`.
6. **Dashboards**: copy `dashboards/connect-capacity.json` and
   `dashboards/connect-relative-usage.json` into the provisioned dashboards directory, then run
   `dashboards/check_queries.py` against each.
   - Optional, step 6a: deploy the two burners. Use `apps/deploy.py --only resource-burner`,
     and the `fastapi-load-app` README with its keep-burn loop. They add about 3 GB and
     2 cores, and the sample reports were run without them, so add them after step 9 to keep
     the run comparable.
7. **Load**: write `~/targets.json`, run the smoke test, then the detached 9-phase run with
   `--run-scenarios` (27 min). Push the phase annotations.
8. **Bundle**: run `bundle/export_bundle.py` over the run window.
9. **Reports**: copy the bundle back and run `bundle/scrub_ids.py` on it, then run your own
   capacity prompts against `bundle/out/bundle.json`. Run the
   [INTEGRATION.md step 9](INTEGRATION.md#9-reports-workstation) leak checks before committing.

`infra/30-enable-content-otel.sh` is only needed for content that `deploy.py` did not create.
`deploy.py` already sets `otel_enabled`.

## What is real and what is synthetic

| Real (measured on a live Connect server) | Synthetic (built for the lab) |
| --- | --- |
| Posit Connect 2026.11.1 and its server telemetry: OTel metrics and spans, the Prometheus listener, the REST API process map and job metrics | The five content items: stand-ins with designed behavior (unbounded cache, bounded LRU cache, fixed 1.5 GB dataset, a dev/test copy, a scheduled notebook), plus the two optional burners (fixed memory, steady 1-core CPU) |
| Linux memory accounting (MemAvailable, page cache, PSI, OOM kills) via node_exporter | The traffic: scripted phases, session counts, think times and a query vocabulary |
| Per-process CPU and RSS from `/proc`, measured by the exporter and by the content itself (`content.resource.sample` spans) | The incidents: the page-cache peak and the memory-pressure incident are induced by `load/scenarios/*.sh` |
| Connect's HTTP 503 rejections when a process is over `max_conns_per_process` | The per-request side write: a local SQLite file (`TELEMETRY_DB`) |
| | The APM: Grafana, Prometheus, Tempo and Loki stand in for a commercial APM (see `dashboards/datadog-mapping.md`) |

## Caveats

- **`is_public` and `[OpenTelemetry] PublicTracesOnly` are undocumented, internal Connect
  behavior.** With `PublicTracesOnly` at its default (true), Connect forwards a content span
  to the `[OTLPEndpoint]` only if it carries `is_public=true`. `apps/_shared/labcommon.py` sets
  it on every custom span. The filtering was verified on 2026.10.0 (see `../otel-content-export`),
  and forwarding with the flag works on the 2026.11.1 lab. Either may change without notice.
- **Every content item needs `otel_enabled=true`** (default false), or it emits no spans even
  with `[OpenTelemetry] Enabled = true`. `deploy.py` sets it, and `infra/30-enable-content-otel.sh`
  sets it for other content.
- **Connect gives renders the OTel environment but no OTel SDK.** On 2026.11.1 only apps get
  Connect's injected SDK, so rendered content emits no content spans on its own.
  `nightly-batch` ships `opentelemetry-sdk` in its `requirements.txt`, and labcommon configures
  it from the environment Connect sets, so its spans still go through Connect's collector and
  out of the `[OTLPEndpoint]` (verified on a throwaway copy). Other rendered content does not
  self-report; the exporter's `/proc` subtree covers it.
- **Rejections**: requests over `max_conns_per_process` (4 on `lookup-svc`) return HTTP 503.
  Connect's `requests_rejected_total` exists only after the first rejection, and its counter
  carries over from earlier activity. Until it exists, `load/out/requests.csv` and the bundle's
  `load_summary` hold the evidence. For a run, use `increase()` over the run window.
- **Connect metrics double-count unless you filter by `job`.** The same series arrive twice:
  over OTLP (`job="capacity-lab/posit-connect"`, `service_name="posit-connect"`) and from the
  `:3232` scrape (`job="connect"`). The dashboard's `connect_job` variable and the bundle's
  `--connect-selector` (default `service_name="posit-connect"`) each pick one copy.
- The exporter uses Connect's internal `GET /__api__/metrics/procs` and falls back to the
  documented `GET /__api__/v1/system/processes` (2026.11.0+).
- **Content name and `workload` on spans come from the content, not from Connect.** Connect
  stamps content spans with `content.guid` and `job.key` only. The lab apps add
  `content.name` and `workload` span attributes from the `CONTENT_NAME` and `WORKLOAD`
  content environment variables, which `apps/deploy.py` sets, and the collector turns them
  into `content_name` and `workload` labels. Rename or retag an item and those labels keep
  the old values until the variables are updated.
- Deleted content stays visible in the span history for the Prometheus retention (7 days), as
  GUID-labeled series.
- **Stale deploy-time worker (observed in the lab, not documented behavior).** On 2026.11.1 a
  deploy left the worker it had started running next to the live process until `idle_timeout`,
  which doubled the item's RSS and CPU. `apps/deploy.py` keeps only the newest running app job
  after each FastAPI deploy. For content deployed another way, kill its running jobs after the
  deploy (see the `fastapi-load-app` README, Deploy step 5).
- **Public repo**: `bundle/out/` and `load/out/` are committed only after `bundle/scrub_ids.py`
  has replaced their content GUIDs and job keys with labels; `load/out/requests.csv` stays
  git-ignored. Prometheus promotes `host.name` to a `host_name` label that carries the host's
  name, so pass that name to the scrubber's `--forbid`. Before committing, run the checks in
  INTEGRATION.md step 9 and look at every screenshot.

This is an example and reference lab, not a supported Posit product.
