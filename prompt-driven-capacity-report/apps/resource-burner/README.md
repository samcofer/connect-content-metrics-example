# resource-burner

A FastAPI app with a flat, known resource profile. It holds `BURN_MB` of resident memory
(default 1536) in the app process and burns `BURN_CORES` of CPU (default 1.0) in child
worker processes. Use it to check per-content attribution end to end: the exporter should
report about 1.7 GB RSS and 1.0 core for this item under `workload="analytics"`.

It is not one of the five default apps. `deploy.py` only touches it when you name it with
`--only` (or `--apps`).

| Setting | Value |
|---|---|
| Tag | `workload: analytics` (the child tag is created under `workload` if it doesn't exist) |
| Runtime | `min_processes=1`, `max_processes=1`, `idle_timeout=3600`, `max_conns_per_process=10` |
| Telemetry | `otel_enabled=true`, `metrics_collection_enabled=true`; `content.resource.sample` spans every `RESOURCE_SAMPLE_SECONDS` (default 15), `is_public=true`, with `content.name` and `workload` from `CONTENT_NAME` / `WORKLOAD` (set by `deploy.py`) |

CPU workers are `python -I -c` children of the app process. They busy-loop for
`duty x 100 ms` and sleep for the rest of each period, so `BURN_CORES=1.5` runs two
workers at 75%. A worker exits within 100 ms of its parent going away. The exporter walks
the process tree, and so does labcommon's `content.resource.sample` (its CPU, RSS and
`content.process.count` cover the app process plus its workers), so the workers count
toward this content item in both.

## Endpoints

| Path | Returns |
|---|---|
| `GET /healthz` | `{"status": "ok", ...}` |
| `GET /stats` | `rss_bytes`, `burn_mb`, `burn_cores`, `held_bytes`, `cpu_workers`, `cpu_worker_pids` |
| `GET /burn?cores=&mb=` | Retunes the load live; either parameter can be left out (`cores` 0..nproc, `mb` 0..32768) |

## Deploy

```bash
export CONNECT_SERVER=https://connect.example.com CONNECT_API_KEY=...   # admin key
api() { printf 'header = "Authorization: Key %s"\n' "$CONNECT_API_KEY" | curl -sS -K - "$@"; }   # key on stdin, not argv
uv run apps/deploy.py --only resource-burner
```

The output includes the GUID, which is also recorded in `apps/out/deployed.json`. To give
another user collaborator access:

```bash
api -X POST -H 'Content-Type: application/json' \
  "$CONNECT_SERVER/__api__/v1/content/<content-guid>/permissions" \
  -d '{"principal_guid": "<user-guid>", "principal_type": "user", "role": "owner"}'
```

Observed in the lab on Connect 2026.11.1 (not documented behavior): a deploy left the
bundle-validation worker (`/_bundleN`) running next to the live process until `idle_timeout`,
which doubled the RSS and CPU for that item. `deploy.py` stops every running app job except
the newest one after each FastAPI deploy.

## Verify

```bash
api "$CONNECT_SERVER/content/<content-guid>/stats"
```

In Prometheus:

```promql
connect_content_rss_bytes{content_name="resource-burner", workload="analytics"}   # ~1.6-1.7e9 (exporter)
connect_content_cpu_cores{content_name="resource-burner", workload="analytics"}   # ~1.0 (exporter)
max(content_memory_rss_bytes{content_name="resource-burner", workload="analytics"})   # ~1.6-1.7e9 (spans)
sum(deriv(content_cpu_user_seconds{content_name="resource-burner"}[2m])
  + deriv(content_cpu_system_seconds{content_name="resource-burner"}[2m]))            # ~1.0 (spans)
```

The span series get the `content_name` and `workload` labels from the collector config in
`infra/obs/otelcol.yaml`.

The exporter caches tags for `CONTENT_CACHE_SECONDS` (30 s in the lab, 300 s by default) and
spans arrive on the sample interval, so in the lab give it about a minute after a deploy.

## Rollback

To go back to the five-app lab, delete just this item:

```bash
uv run apps/deploy.py --delete --only resource-burner
```

This deletes the content item (its GUID then returns 404) and removes its record from
`out/deployed.json`. It also deletes the `analytics` child tag when no content still
carries it. The other apps and their tags stay as they are. Redeploying with
`--only resource-burner` creates a new GUID, so grant collaborator access again.

To drop the load without deleting anything, call `GET /burn?cores=0&mb=0`.

## Teardown

`uv run apps/deploy.py --delete --only resource-burner` removes everything this app
added. A full `uv run apps/deploy.py --delete` also deletes it, along with every other
item recorded in `out/deployed.json`.
