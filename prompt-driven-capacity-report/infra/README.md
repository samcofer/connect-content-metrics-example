# infra: Connect + observability stack

Builds the single-host lab on a fresh Ubuntu 24.04 host. **Every script here runs on the lab
host only**, as a sudo-capable user, from the repo copy (`~/capacity-report/infra`).

| File | What it does |
| --- | --- |
| `10-connect.sh` | Installs Connect 2026.11.1 and Python 3.12.11 (Posit .debs), activates `/tmp/PCT.lic`, writes `rstudio-connect.gcfg` to `/etc/rstudio-connect/` (Address = the host's private IP), restarts Connect, installs uv to `/usr/local/bin` if missing, creates the rsconnect-python venv `/opt/connect-tools`, and bootstraps the first admin API key into `~/.connect_api_key` (0600) |
| `rstudio-connect.gcfg` | Password auth, Python only, `MetricsCollectionEnabled`, `[Metrics] PrometheusListen = 127.0.0.1:3232`, `[OpenTelemetry] Enabled` with `ServiceNamespace = capacity-lab`, and `[OTLPEndpoint "lab"]` to `http://127.0.0.1:4318` |
| `20-observability.sh` | Installs Docker (`docker.io`, `docker-compose-v2`) if missing, copies `obs/` to `/opt/capacity-lab/obs`, generates the Grafana admin password into `/opt/capacity-lab/obs/.env` (root, 0600), validates the collector config and starts the stack |
| `obs/compose.yaml` | Compose project `capacity-lab`, all host networking: otelcol 0.166.0 (4317/4318), Prometheus v3.16.0 (9090, OTLP + remote-write receivers, 7 d retention), node_exporter v1.13.1 (127.0.0.1:9100), Tempo 2.10.10 (3200, local-blocks for TraceQL metrics), Loki 3.7.11 (3100), Grafana 12.4.17 (3000, anonymous Viewer) |
| `obs/otelcol.yaml` | OTLP in, then traces to Tempo, metrics to Prometheus, logs to Loki. `span_metrics` and `signal_to_metrics` derive `traces_span_metrics_*`, `content_memory_rss_bytes`, `content_cpu_*_seconds`, `cache_size_bytes`, `cache_requests_total` and `search_duration_milliseconds_*`, labeled `content_guid`, plus `content_name` and `workload` when the span carries them (the lab apps set both; see [apps/README.md](../apps/README.md#per-app-telemetry)) |
| `obs/prometheus.yml` | Scrape jobs `prometheus`, `node`, `connect` (:3232), `tempo` and `connect-content-exporter` (:9464, 5 s) |
| `obs/grafana/provisioning/` | Datasources with fixed UIDs `prometheus`, `tempo` and `loki`; a file provider that loads `/opt/capacity-lab/obs/grafana/dashboards/*.json` into the folder "Capacity Lab" every 10 s |
| `30-enable-content-otel.sh [GUID ...]` | PATCHes `otel_enabled=true` on the given content (default: all). Not needed for the five apps, because `deploy.py` sets it |
| `40-verify.sh` | Read-only end-to-end check: service health, Connect OTLP series, span-derived series, node_exporter series, Tempo `content.resource.sample` traces, Loki streams |

## Deploy

From the workstation, copy the folder and a Connect license file (see INTEGRATION.md step 1):

```bash
rsync -a --exclude __pycache__ --exclude .venv --exclude 'out/' --exclude 'rsconnect-python/' \
  --exclude reports/ prompt-driven-capacity-report/ <host>:capacity-report/
scp <license>.lic <host>:/tmp/PCT.lic
```

On the host:

```bash
bash ~/capacity-report/infra/10-connect.sh
bash ~/capacity-report/infra/20-observability.sh
```

Both scripts are re-runnable. They keep an existing bootstrap secret, API key file and Grafana
`.env`, but `10-connect.sh` rewrites the gcfg without a backup.

## Verify

```bash
curl -s -o /dev/null -w 'connect %{http_code}\n' http://127.0.0.1:3939/__ping__       # 200
export CONNECT_SERVER=http://127.0.0.1:3939 CONNECT_API_KEY="$(cat ~/.connect_api_key)"
api() { printf 'header = "Authorization: Key %s"\n' "$CONNECT_API_KEY" | curl -sS -K - "$@"; }   # key on stdin, not argv
api "$CONNECT_SERVER/__api__/v1/user" | jq -c '{username, user_role}'   # administrator
api "$CONNECT_SERVER/__api__/v1/server_settings/python" \
  | jq -c '[.installations[].version]'                                                 # includes 3.12.11
(cd /opt/capacity-lab/obs && sudo docker compose ps --format '{{.Service}} {{.State}}')  # 6 x running
for u in http://127.0.0.1:9090/-/ready http://127.0.0.1:3200/ready http://127.0.0.1:3100/ready \
         http://127.0.0.1:9100/metrics http://127.0.0.1:3000/api/health; do
  printf '%-40s %s\n' "$u" "$(curl -s -o /dev/null -w '%{http_code}' "$u")"           # all 200
done
```

After content is deployed and has served traffic, run `bash ~/capacity-report/infra/40-verify.sh`.
It prints series counts. Every count should be non-zero, except `requests_rejected_total` before
the first rejection. The swap series exist with value 0 on a host with no swap, so they count as
1. On the lab with the five apps running, the span-derived series counted 3-122, and Tempo
returned 100 `content.resource.sample` traces in the last hour (100 is the search limit).

From the workstation, `http://<host>:3000` (Grafana, anonymous Viewer) and `http://<host>:3939`
(Connect) must load. The Grafana admin password is in `/opt/capacity-lab/obs/.env` on the host.

## Rollback

`api` is the helper from Verify.

| Undo | Command (host) | Check |
| --- | --- | --- |
| `20-observability.sh` | [TEARDOWN.md step 6](../TEARDOWN.md#6-stop-the-observability-stack-and-remove-optcapacity-lab) (`docker compose down -v --rmi all`, `rm -rf /opt/capacity-lab`) | no `capacity-lab*` containers or volumes, no lab ports listening |
| `10-connect.sh` | [TEARDOWN.md step 7](../TEARDOWN.md#7-uninstall-connect-and-the-lab-files-only-when-keeping-the-host) (purge Connect + Python, remove data, config, logs, `/opt/connect-tools`, the key file) | packages purged, `:3939` closed |
| `30-enable-content-otel.sh` | `api -f -X PATCH -H 'Content-Type: application/json' -d '{"otel_enabled": false}' "$CONNECT_SERVER/__api__/v1/content/<guid>"` | `otel_enabled: false` in the response |
| A config edit under `obs/` | Re-copy the file, then `cd /opt/capacity-lab/obs && sudo docker compose up -d --force-recreate <service>` | `docker compose ps`, plus the health URLs above |

None of these were run on the lab. They are documented from the scripts and the Posit Connect
purge procedure.

## Teardown

[TEARDOWN.md](../TEARDOWN.md) steps 6-8. Remove the content, the exporter and the dashboard
first (steps 1-5), or destroy the host and skip everything else.
