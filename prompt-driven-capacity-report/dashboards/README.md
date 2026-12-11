# dashboards: Grafana capacity and health view

| File | What it is |
| --- | --- |
| `connect-capacity.json` | Grafana 12 dashboard, uid `connect-capacity`, title "Connect capacity and health (telemetry lab)". Rows: 1 Memory truth (host), 2 Attribution (native: content spans via Connect), 3 Capacity signals (Connect server), 4 Jobs, 5 Cache internals (from content spans), 6 Concurrency / load phases, 7 External exporter (comparison, not Connect-native). Variables: `prom`, `tempo`, `node`, `connect_job`, `content_name`, `job_window`. Annotation query **Load phases** (tag `load-phase`) |
| `build_dashboard.py` | Generates the JSON. Every metric, label and span name lives in its `METRICS` / `LABELS` / `SPANS` maps, so a rename is a one-line change. Imports the app and workload colours and the comparison panel from `build_relative_dashboard.py` and the native PromQL from `native_promql.py`, so keep the files together. Stdlib only |
| `connect-relative-usage.json` | Grafana 12 dashboard, uid `connect-relative-usage`, title "Connect relative resource usage": each app's and each `workload` tag's share of host memory and CPU (donuts, 100% stacked series, rankings) and a per-app table with one row per app, labelled with its current tag, all from native content spans. Below them: **Native vs external exporter (comparison)** (per-app RSS and CPU, native solid against exporter dashed, plus a native / exporter ratio table) and **External exporter (comparison)** (the exporter's donuts, per-app table and attributed / unattributed totals). Variables: `prom`, `workload`, `content_name` (native and exporter names in one list). Screenshot (exporter version, before the native rows; last 15 min, burners and nightly-batch running): [img/connect-relative-usage.png](img/connect-relative-usage.png) |
| `build_relative_dashboard.py` | Generates it. `APP_COLOURS` / `WORKLOAD_COLOURS` pin each app and tag to one colour in every panel of all three dashboards; content not listed there is grey. Also holds the native per-app table and the comparison panels the other builders import. Stdlib only |
| `connect-native-otel.json` | Grafana 12 dashboard, uid `connect-native-otel`, title "Connect native OTel per-app usage", folder **Capacity Lab**. Native only, no exporter series. Rows: per-app memory and CPU, share by app and by workload (donuts and 100% stacked series), per-app detail (now / avg / peak, % of host memory and CPU), Connect-native jobs and requests (job completions by status / exit code, job duration p95, content request rate and latency, Connect worker start / connect p95), coverage (which content has native resource samples against what Connect knows, host used and busy CPU covered by native samples). Variables: `prom`, `workload`, `content_name`, `connect_job`, `job_window` |
| `build_native_dashboard.py` | Generates it. Stdlib only |
| `native_promql.py` | The native PromQL shared by all three builders: metric and span names, the label contract, the name / workload fallback (`named()`) and the variable filter for computed labels (`select()`). Stdlib only |
| `check_queries.py` | Runs every Prometheus target in the JSON as an instant query: OK / EMPTY / ERROR. Exit 1 on any ERROR. Stdlib only |
| `push_phase_annotations.py` | Posts one region annotation per load phase from `load/out/timeline.json`, tagged `load-phase` plus the phase name. `--replace` and `--delete` remove existing ones |
| `datadog-mapping.md` | Every panel mapped to its Datadog metric or Agent setting |

## Native vs external exporter

| | Native (Connect OpenTelemetry) | External exporter (comparison) |
| --- | --- | --- |
| Source | Connect server metrics over OTLP (`job.completion`, `job.duration`, `content.count`, carrying `content.name`), and metrics the collector derives from spans: Connect's server spans and the `content.resource.sample` span every content process emits every 15 s, which Connect forwards because it carries `is_public=true` | `connect_content_*` from the attribution exporter on `:9464` (`job="connect-content-exporter"`) |
| Per-app RSS / CPU | The process subtree of the process running the sampler (it and its live descendants, [apps/README.md](../apps/README.md)), reported on the span (`content_memory_rss_bytes`, `content_cpu_{user,system}_seconds`; cores = `deriv()` of the cumulative seconds) | The process subtree Connect maps to the content, read from `/proc` |
| Sees | Every process that runs the sampler and its child processes, labelled by the content itself | Every process Connect supervises, including child processes |
| Misses | Content that emits no sample spans (rendered documents between runs, content without the sampler), and a descendant reparented out of the subtree. The **Coverage** row lists them. With the subtree sampler the two sources agreed per app on the lab (2026-12-10): RSS within 1 MiB, CPU within 0.05 cores, child-process CPU included. Before it, resource-burner's spans carried 0.4% of the exporter's CPU | Processes Connect does not map to the content; and it is one more agent to run on the host |
| Name and workload | Span attributes `content.name` / `workload` (labels `content_name` / `workload`). While a sample lacks them, `named()` takes the name from Connect's job metrics (workload `untagged`), else shows the GUID | Connect API |

The labels are a contract with the apps (they set the span attributes from `CONTENT_NAME` /
`WORKLOAD` in the content environment) and the collector (`signal_to_metrics` attributes and
`span_metrics` dimensions in `../infra/obs/otelcol.yaml`). Panels that depend on them:
everything grouped or filtered by `workload` (degrades to one `untagged` slice), and the
**Coverage** label tiles and columns (EMPTY until the labels arrive). Panels grouped by
`content_name` keep working through the fallback.

## Deploy

The lab's Grafana file provider loads any JSON in `/opt/capacity-lab/obs/grafana/dashboards/`
(owned by the SSH user) into the folder **Capacity Lab** every 10 s. On the lab host:

```bash
install -m 0644 ~/capacity-report/dashboards/connect-{capacity,relative-usage,native-otel}.json \
  /opt/capacity-lab/obs/grafana/dashboards/
```

To regenerate after a name change: `python3 build_dashboard.py`, `python3 build_relative_dashboard.py`,
`python3 build_native_dashboard.py` (each writes its JSON next to it; `-o` for another path), then
install again. On the lab the regenerated file was byte-identical to the committed one.

Phase annotations, after a load run (needs the Grafana admin password):

```bash
GRAFANA_USER=admin \
GRAFANA_PASSWORD="$(sudo sed -n 's/^GF_SECURITY_ADMIN_PASSWORD=//p' /opt/capacity-lab/obs/.env)" \
  python3 ~/capacity-report/dashboards/push_phase_annotations.py --grafana http://127.0.0.1:3000 --replace
```

`GRAFANA_TOKEN` (a service-account token) works instead of user and password.

## Verify

```bash
for i in $(seq 30); do
  c=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:3000/api/dashboards/uid/connect-capacity)
  [ "$c" = 200 ] && break; sleep 2
done; echo "dashboard HTTP $c"                                                         # 200 (anonymous Viewer is enough)
python3 ~/capacity-report/dashboards/check_queries.py --prom http://127.0.0.1:9090     # 0 ERROR
for d in connect-relative-usage connect-native-otel; do
  python3 ~/capacity-report/dashboards/check_queries.py --prom http://127.0.0.1:9090 \
    --dashboard ~/capacity-report/dashboards/$d.json | tail -1                          # 0 ERROR
done
```

- Browse to `http://<host>:3000/d/connect-capacity`.
- `connect_job` defaults to `capacity-lab/posit-connect`, the OTLP copy and the first value
  alphabetically. Keep it on one value. The `:3232` scrape (`job="connect"`) carries the same
  series, and selecting both doubles every Connect total.
- On the lab with the apps up and before load: 53 OK, 3 EMPTY, 0 ERROR. The EMPTY ones were
  jobs cancelled (nothing cancelled), cache hit ratio and search duration p95. The last two use
  `rate()` over 2 min and need steady traffic. During the load run: 55 OK, 1 EMPTY (jobs
  cancelled), 0 ERROR.
- With the native rows (2026-12-10, apps up, no load, before the apps set `content.name` /
  `workload`): `connect-capacity` 63 OK, 2 EMPTY (cache hit ratio, search duration p95), 0 ERROR;
  `connect-relative-usage` 44 OK, 0 EMPTY, 0 ERROR; `connect-native-otel` 44 OK, 1 EMPTY (the
  coverage column "sample processes with workload"), 0 ERROR. With `--workload production` the
  native workload-filtered panels are EMPTY until the `workload` label exists; 0 ERROR either way.
- `connect-native-otel` was installed on its own on the lab: `GET /api/dashboards/uid/connect-native-otel`
  returned 200 to an anonymous Viewer after about 8 s, and in a browser every panel rendered and the
  `query_result()` variables listed the content names.
- `check_queries.py` skips the two Tempo panels (TraceQL metrics and trace search). Check those
  by opening the dashboard. On the lab both returned data through Grafana's `/api/ds/query`.

## Rollback

Remove the file and Grafana drops the dashboard within about 10 s (same for
`connect-relative-usage.json` and `connect-native-otel.json`). Install it again to bring it
back. Both directions were tested on the lab: 404 after about 8 s, a second remove was a no-op,
and the reinstall returned 200 after about 8 s.

```bash
rm -f /opt/capacity-lab/obs/grafana/dashboards/connect-capacity.json
for i in $(seq 30); do
  c=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:3000/api/dashboards/uid/connect-capacity)
  [ "$c" = 404 ] && break; sleep 2
done; echo "dashboard HTTP $c"                                                         # 404
```

Annotations (the push ran on the lab; this `--delete` is documented, not yet run):

```bash
GRAFANA_USER=admin \
GRAFANA_PASSWORD="$(sudo sed -n 's/^GF_SECURITY_ADMIN_PASSWORD=//p' /opt/capacity-lab/obs/.env)" \
  python3 ~/capacity-report/dashboards/push_phase_annotations.py --grafana http://127.0.0.1:3000 --delete
```

## Teardown

[TEARDOWN.md step 2](../TEARDOWN.md#2-remove-the-dashboard-and-the-phase-annotations). The
Grafana database (annotations, folder, preferences) goes with `docker compose down -v` in
TEARDOWN.md step 6.
