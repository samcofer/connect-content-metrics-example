# dashboards: Grafana capacity and health view

| File | What it is |
| --- | --- |
| `connect-capacity.json` | Grafana 12 dashboard, uid `connect-capacity`, title "Connect capacity and health (telemetry lab)". Rows: 1 Memory truth (host), 2 Attribution, 3 Capacity signals (Connect server), 4 Jobs, 5 Cache internals (from content spans), 6 Concurrency / load phases. Variables: `prom`, `tempo`, `node`, `connect_job`, `content_name`, `job_window`. Annotation query **Load phases** (tag `load-phase`) |
| `build_dashboard.py` | Generates the JSON. Every metric, label and span name lives in its `METRICS` / `LABELS` / `SPANS` maps, so a rename is a one-line change. Imports the app and workload colours from `build_relative_dashboard.py`, so keep the two files together. Stdlib only |
| `connect-relative-usage.json` | Grafana 12 dashboard, uid `connect-relative-usage`, title "Connect relative resource usage": each app's and each `workload` tag's share of host memory and CPU (donuts, 100% stacked series, rankings) and a per-app table with one row per app, labelled with its current tag. Variables: `prom`, `workload`, `content_name`. Screenshot (last 15 min, burners and nightly-batch running): [img/connect-relative-usage.png](img/connect-relative-usage.png) |
| `build_relative_dashboard.py` | Generates it. `APP_COLOURS` / `WORKLOAD_COLOURS` pin each app and tag to one colour in every panel of both dashboards; content not listed there is grey. Stdlib only |
| `check_queries.py` | Runs every Prometheus target in the JSON as an instant query: OK / EMPTY / ERROR. Exit 1 on any ERROR. Stdlib only |
| `push_phase_annotations.py` | Posts one region annotation per load phase from `load/out/timeline.json`, tagged `load-phase` plus the phase name. `--replace` and `--delete` remove existing ones |
| `datadog-mapping.md` | Every panel mapped to its Datadog metric or Agent setting |

## Deploy

The lab's Grafana file provider loads any JSON in `/opt/capacity-lab/obs/grafana/dashboards/`
(owned by the SSH user) into the folder **Capacity Lab** every 10 s. On the lab host:

```bash
install -m 0644 ~/capacity-report/dashboards/connect-capacity.json /opt/capacity-lab/obs/grafana/dashboards/
```

To regenerate it after a name change: `python3 build_dashboard.py` (writes
`connect-capacity.json`; `-o` for another path), then install it again. On the lab the
regenerated file was byte-identical to the committed one.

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
```

- Browse to `http://<host>:3000/d/connect-capacity`.
- `connect_job` defaults to `capacity-lab/posit-connect`, the OTLP copy and the first value
  alphabetically. Keep it on one value. The `:3232` scrape (`job="connect"`) carries the same
  series, and selecting both doubles every Connect total.
- On the lab with the apps up and before load: 53 OK, 3 EMPTY, 0 ERROR. The EMPTY ones were
  jobs cancelled (nothing cancelled), cache hit ratio and search duration p95. The last two use
  `rate()` over 2 min and need steady traffic. During the load run: 55 OK, 1 EMPTY (jobs
  cancelled), 0 ERROR.
- `check_queries.py` skips the two Tempo panels (TraceQL metrics and trace search). Check those
  by opening the dashboard. On the lab both returned data through Grafana's `/api/ds/query`.

## Rollback

Remove the file and Grafana drops the dashboard within about 10 s. Install it again to bring it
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
