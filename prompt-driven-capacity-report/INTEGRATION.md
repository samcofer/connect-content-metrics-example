# Integration runbook: lab host

The re-deploy runbook. It takes a fresh Ubuntu 24.04 host to a running lab (Posit Connect
2026.11.1, the observability stack, the attribution exporter, five apps, two dashboards and,
optionally, two burners), then runs the load, exports the evidence bundle and generates the
reports. To remove everything, use [TEARDOWN.md](TEARDOWN.md).

| Where | What |
| --- | --- |
| **Lab host** | infra scripts, exporter, app deploy, dashboard, load generator + scenario scripts, bundle export |
| **Workstation** (repo checkout with Claude credentials) | provisioning, copying files in and out, running your capacity prompts |

`infra/*.sh`, `exporter/uninstall.sh` and `load/scenarios/*.sh` run **only on the lab host**. The
scenario scripts and `uninstall.sh` refuse to run under WSL or without `/opt/rstudio-connect`
(exit 97).

Placeholders: `<host>` is the lab host's SSH target, for example `ubuntu@<address>`. On the host,
every URL is loopback (`127.0.0.1`).

## What has been run end to end

| Step | Status on the lab (2026-12-09, Connect 2026.11.1) |
| --- | --- |
| 0-2 Host, copy, infra | Run. The host was built with `infra/10-connect.sh` and `infra/20-observability.sh`. |
| 3 Scrape job | Run in this order. Add and remove both tested, and the inode was kept. |
| 4 Exporter | Run. Uninstall (twice) and reinstall tested. |
| 5 Apps | Run. `--delete` (twice) and redeploy tested. |
| 6 Dashboards | Run. Remove and reinstall tested for both. `connect-capacity` queries: 53 OK / 3 EMPTY / 0 ERROR before load, 55 OK / 1 EMPTY / 0 ERROR during it. `connect-relative-usage` (added after step 9): 21 OK / 0 EMPTY / 0 ERROR. |
| 6a Burners | Run after step 9, so the sample run and reports include neither. `resource-burner`: deploy with `--only`, `--delete --only`, and redeploy tested. `fastapi-load-app`: delete and redeploy tested; keep-burn stop (twice) and start tested. |
| 6b Native OTel cutover | Run on a rebuilt lab (2026-12-10, after a full step 7 run): collector config applied, the six `deploy.py` items and `fastapi-load-app` redeployed in place (same GUIDs). `native_coverage.py`: every running item native with `content_name` and `workload` labels, `nightly-batch` native through its renders, the only gap a static item, 0 bypass findings. Native and exporter readings agreed per app (RSS within 1 MiB, CPU within 0.05 cores). Collector apply, re-run and rollback, and the app cutover, re-run and rollback, were tested on throwaway items; rollback of the live items was not run. |
| 7 Load | Smoke test and the full run with `--run-scenarios` started as written. The stop procedure is documented but not tested. The 9 phase annotations were pushed; their `--delete` is documented but not run. |
| 8 Bundle, 9 Reports | Run. One bundle over the full 9-phase run; the 15 reports in `reports/` were generated from it (`claude-opus-5-5` at effort `medium`, Amazon Bedrock). The run predates the stale-job reap and `idle_timeout=3600` in `deploy.py` ([reports/README.md](reports/README.md#reading-caveats)). |
| TEARDOWN | Step 8 (destroy the host) ran on 2026-12-11, after the dashboard screenshots in `dashboards/img/` and the `native_coverage.py` check in [../PER-CONTENT-OPTIONS.md](../PER-CONTENT-OPTIONS.md). Steps 0-7 were not run first, because destroying the host removes everything they remove; the single-step rollbacks are tested as listed in TEARDOWN.md. |

Time budget: steps 3-6 take about 15 min (the app deploy is about 5 of that). The load takes
27 min at the default `--phase-seconds 180`, or 18 min at 120. The bundle takes about 2 min.
The 15 sample reports took a few minutes at effort `medium`, eight requests at a time.

## 0. Provision the host (workstation)

- Ubuntu 24.04, **4 vCPU, 16 GB RAM**, no swap, at least 40 GB root disk. After deploy, about
  9 GB is used, and the page-cache scenario needs about 11 GB free on `/var/tmp`. The sample
  reports assume exactly this shape. If you change it, give your prompts the new shape.
- A sudo-capable SSH user. Outbound HTTPS to `cdn.posit.co`, `astral.sh`, PyPI and Docker Hub.
  Connect installs OTel packages into the content environments from PyPI.
- Inbound from your workstation only: 3939 (Connect) and 3000 (Grafana). 9090 (Prometheus) and
  3200 (Tempo) are optional.
- A Posit Connect license file.

## 1. Copy the folder and the license to the host (workstation)

```bash
rsync -a --exclude __pycache__ --exclude .venv --exclude 'out/' --exclude 'rsconnect-python/' \
  --exclude reports/ prompt-driven-capacity-report/ <host>:capacity-report/
scp <license>.lic <host>:/tmp/PCT.lic
```

To re-sync after a repo edit, run the same `rsync`. The `out/` exclude keeps the host's
`apps/out/deployed.json` (the delete list) and `load/out/`.

## 2. Connect + observability stack (host)

```bash
bash ~/capacity-report/infra/10-connect.sh        # Connect, Python 3.12.11, gcfg, uv, admin key -> ~/.connect_api_key
bash ~/capacity-report/infra/20-observability.sh  # Docker + compose stack in /opt/capacity-lab/obs
```

Details and rollback: [infra/README.md](infra/README.md). Check, then export the two variables
and define `api`, which passes the key to `curl` as a config on stdin, never on argv. Steps 3-9
use them, so repeat those three lines in every new shell:

```bash
curl -s -o /dev/null -w 'connect %{http_code}\n' http://127.0.0.1:3939/__ping__      # 200
curl -s http://127.0.0.1:9090/-/ready; echo; curl -s http://127.0.0.1:3200/ready; echo
test -s ~/.connect_api_key && command -v uv && free -g | head -2
export CONNECT_SERVER=http://127.0.0.1:3939
export CONNECT_API_KEY="$(cat ~/.connect_api_key)"          # never echo it
api() { printf 'header = "Authorization: Key %s"\n' "$CONNECT_API_KEY" | curl -sS -K - "$@"; }
api "$CONNECT_SERVER/__api__/v1/server_settings/python" \
  | jq -c '[.installations[].version]'                     # must include 3.12.x (bundles ask for ~=3.12.0)
```

The gcfg sets `[OpenTelemetry] Enabled`, `[Applications] MetricsCollectionEnabled`, the
`[OTLPEndpoint]` to the local collector on `127.0.0.1:4318`, and `[Metrics] PrometheusListen`
on `127.0.0.1:3232`.

If you deployed any smoke-test content while checking the infra, delete it now
(`DELETE /__api__/v1/content/{guid}`). Then the content inventory, the dashboard and the bundle
show only the five apps.

## 3. Prometheus scrape job for the exporter (host)

The repo copy of `infra/obs/prometheus.yml` already has the `connect-content-exporter` job, so a
stack built by step 2 has it too. Check:

```bash
grep -n 'job_name: connect-content-exporter' /opt/capacity-lab/obs/prometheus.yml
```

If it is missing (a stack built from an older copy), append it **in place**. Prometheus
bind-mounts this single file, and `tee -a` keeps the inode. An editor or `sed -i` replaces the
file, and the container keeps reading the old copy until `docker compose restart prometheus`.

```bash
tail -4 /opt/capacity-lab/obs/prometheus.yml            # scrape_configs must be the last block
stat -c %i /opt/capacity-lab/obs/prometheus.yml         # note the inode
sudo tee -a /opt/capacity-lab/obs/prometheus.yml >/dev/null <<'EOF'

  # Per-content attribution exporter (prompt-driven-capacity-report/exporter)
  - job_name: connect-content-exporter
    scrape_interval: 5s
    static_configs:
      - targets: ["127.0.0.1:9464"]
EOF
stat -c %i /opt/capacity-lab/obs/prometheus.yml         # same inode
(cd /opt/capacity-lab/obs && sudo docker compose exec -T prometheus promtool check config /etc/prometheus/prometheus.yml)
curl -s -X POST http://127.0.0.1:9090/-/reload
```

The target shows `up=0` until step 4 starts the exporter. The job name is cosmetic for the
queries, which match on metric names, but without the job the dashboard's attribution row is
empty and the bundle lists all seven `connect_content_*` series under `missing`.

## 4. Attribution exporter (host)

```bash
cd ~/capacity-report/exporter
id -u connect-exporter >/dev/null 2>&1 || \
  sudo useradd --system --no-create-home --shell /usr/sbin/nologin connect-exporter
sudo install -d -m 0755 /opt/connect-content-exporter
sudo install -m 0644 content_exporter.py requirements.txt README.md /opt/connect-content-exporter/
# Pin the interpreter: a uv-managed Python under /root is hidden by the unit's ProtectHome=yes.
sudo uv venv --python /opt/python/3.12.11/bin/python3 /opt/connect-content-exporter/.venv
sudo uv pip install --python /opt/connect-content-exporter/.venv/bin/python \
  -r /opt/connect-content-exporter/requirements.txt

# Env file: create it empty with root-only permissions, then write it. The key goes through stdin.
sudo install -d -m 0700 -o root -g root /etc/connect-content-exporter
sudo install -m 0600 -o root -g root /dev/null /etc/connect-content-exporter/exporter.env
{ grep -vE '^(CONNECT_SERVER|CONNECT_API_KEY)=' exporter.env.example
  printf 'CONNECT_SERVER=%s\nCONNECT_API_KEY=%s\nHOSTNAME_CHECK=true\nCONTENT_CACHE_SECONDS=30\n' \
    "$CONNECT_SERVER" "$CONNECT_API_KEY"
} | sudo tee /etc/connect-content-exporter/exporter.env >/dev/null

sudo install -m 0644 connect-content-exporter.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now connect-content-exporter
sudo systemctl restart connect-content-exporter    # so a re-run picks up a changed env file
```

- systemd reads `EnvironmentFile=` as root before it drops to `connect-exporter`, so root:root
  0600 works. The `root:connect-exporter 0640` noted in the unit file works too.
- `HOSTNAME_CHECK=true` (the default) is fine on a single host. The lab showed 0 skipped
  processes, so `CONNECT_NODE_HOSTNAME` is not needed. The 30 s cache picks up tag changes
  quickly.

Check:

```bash
systemctl is-active connect-content-exporter                                      # active
curl -s 127.0.0.1:9464/metrics | grep -E '^connect_content_(exporter_up|exporter_skipped_processes|unattributed)'
#   exporter_up 1; skipped_processes 0 for offhost_no_pid, other_host and pid_not_found
sleep 10; curl -s --data-urlencode 'query=up{job="connect-content-exporter"}' \
  http://127.0.0.1:9090/api/v1/query | jq -c '.data.result[].value'               # [.., "1"]
```

## 5. Deploy the five apps + the nightly-batch schedule (host)

```bash
# Shared side-write file: one SQLite file every app writes to (report 13).
sudo install -d -m 0750 -o rstudio-connect -g rstudio-connect /srv/capacity-lab-telemetry
cd ~/capacity-report/apps
uv run --python /opt/python/3.12.11/bin/python3 deploy.py \
  --env TELEMETRY_DB=/srv/capacity-lab-telemetry/telemetry.sqlite
```

- Do **not** pass `--title-prefix`. The dashboard and the reports refer to the apps by their bare
  content names (`search-svc`, `geo-svc`, `lookup-svc`, `sandbox-dev`, `nightly-batch`).
- Without `TELEMETRY_DB`, each process writes to its own private `$TMPDIR` (Connect's sandbox),
  so there is no shared file. The directory must belong to the content run-as user
  (`rstudio-connect` by default).
- Per app, `deploy.py` sets `min_processes=1`, `max_processes=1`, `idle_timeout=3600`,
  `max_conns_per_process` 50/50/4/50, plus `otel_enabled` and `metrics_collection_enabled`. It
  sets the content environment `CONTENT_NAME` (the content name) and `WORKLOAD` (the tag
  value), which the apps put on every span as `content.name` and `workload`
  ([apps/README.md](apps/README.md#per-app-telemetry)). It
  creates the tag category `workload` with children `production` and `dev-test` and tags each
  item. It schedules `nightly-batch` every 15 min and writes `out/deployed.json`. It is
  idempotent; re-run with `--apps <name>` (or `--only <name>`) to redeploy one app. Without
  either it deploys these five and never the opt-in `resource-burner` (step 6a).
- After each FastAPI deploy, `deploy.py` keeps only the newest running app job and prints
  `stopped stale job <key>` for each one it stops. This was observed in the lab, not
  documented Connect behavior: on 2026.11.1 the worker started during the deploy stayed up
  next to the live process until `idle_timeout`, which doubled the item's RSS and CPU. See
  [apps/README.md](apps/README.md#deploy).
- Expect about 5 min. `nightly-batch` renders once at deploy time, and `lookup-svc` builds its
  1.5 GB dataset at start-up.

Check settings and tags against the API (stdlib only):

```bash
cd ~/capacity-report/apps
python3 - <<'EOF'
import json, os, urllib.request, urllib.error
S = os.environ["CONNECT_SERVER"].rstrip("/") + "/__api__/"; K = os.environ["CONNECT_API_KEY"]
def get(p):
    r = urllib.request.Request(S + p, headers={"Authorization": f"Key {K}"})
    try:
        with urllib.request.urlopen(r, timeout=30) as f: return f.status, json.load(f)
    except urllib.error.HTTPError as e: return e.code, None
keys = ("otel_enabled", "metrics_collection_enabled", "min_processes", "max_processes",
        "idle_timeout", "max_conns_per_process")
for i in json.load(open("out/deployed.json"))["items"]:
    if i.get("deleted"): continue
    code, c = get(f"v1/content/{i['guid']}")
    if code != 200: print(i["app"], "GET", code); continue
    _, tags = get(f"v1/content/{i['guid']}/tags")
    print(i["app"], [c[k] for k in keys], sorted(t["name"] for t in tags or []))
    if i["app"] == "nightly-batch":   # unversioned internal endpoints
        _, v = get(f"applications/{i['guid']}/variants")
        _, s = get(f"variants/{v[0]['id']}/schedules") if v else (0, [])
        print("  schedules:", [(x["type"], json.loads(x["schedule"]), x["activate"]) for x in s or []])
EOF
#   FastAPI apps: [True, True, 1, 1, 3600, 50|50|4|50]; tags production (sandbox-dev: dev-test)
#   nightly-batch: otel and metrics True; schedules: [('minute', {'N': 15}, True)]
G=$(python3 -c 'import json;print([i["guid"] for i in json.load(open("out/deployed.json"))["items"] if i["app"]=="search-svc" and not i.get("deleted")][0])')
api "$CONNECT_SERVER/content/$G/healthz"; echo           # otel_available:true
api -o /dev/null -w 'search %{http_code}\n' "$CONNECT_SERVER/content/$G/search?q=a&size_mb=8"
```

After about 1 minute, confirm the telemetry path end to end:

```bash
curl -s 127.0.0.1:9464/metrics | grep -E '^connect_content_(rss_bytes|exporter_skipped_processes)'
#   one rss_bytes series per running app with workload="production"/"dev-test";
#   skipped_processes{reason="pid_not_found"} 0 (if not 0, the exporter cannot see the content PIDs)
bash ~/capacity-report/infra/40-verify.sh    # span-derived series + Tempo content.resource.sample traces
sudo ls -l /srv/capacity-lab-telemetry       # telemetry.sqlite (+ -wal/-shm while apps write)
```

## 6. Dashboards (host)

Two dashboards. Each one's uid is also its file name:

```bash
for d in connect-capacity connect-relative-usage; do
  install -m 0644 ~/capacity-report/dashboards/$d.json /opt/capacity-lab/obs/grafana/dashboards/
  for i in $(seq 30); do
    c=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:3000/api/dashboards/uid/$d)
    [ "$c" = 200 ] && break; sleep 2
  done; echo "$d HTTP $c"                                                               # 200 after ~10 s
done
python3 ~/capacity-report/dashboards/check_queries.py --prom http://127.0.0.1:9090      # expect 0 ERROR
python3 ~/capacity-report/dashboards/check_queries.py --prom http://127.0.0.1:9090 \
  --dashboard ~/capacity-report/dashboards/connect-relative-usage.json                 # expect 0 ERROR
```

- `connect-relative-usage` ("Connect relative resource usage", `/d/connect-relative-usage`,
  same folder) shows each content item's and each `workload` tag's share of host memory and
  CPU, ranked, plus a per-app table of current, average and peak usage against host size. It
  reads only the exporter's `connect_content_*` series and node_exporter. Each app and each
  `workload` tag keeps one fixed colour in every panel (unlisted content is grey), and the table
  has one row per app, labelled with its current tag. Its variables are
  `prom`, `workload` and `content_name`. Each dashboard links to the other from its top bar
  and keeps the time range. On the lab its queries gave 21 OK / 0 EMPTY / 0 ERROR, both
  before and after `resource-burner` was added. The generator is
  `dashboards/build_relative_dashboard.py`.
- `connect-capacity` appears in the Grafana folder **Capacity Lab** at `/d/connect-capacity`.
  The `prom` and `tempo` variables select the provisioned datasources. `connect_job` defaults to
  `capacity-lab/posit-connect` (the OTLP copy, first alphabetically). Leave it on one source
  so totals are not doubled.
- `connect-capacity` on the lab before load: 53 OK, 3 EMPTY, 0 ERROR. The EMPTY ones were the jobs-cancelled panel
  (nothing cancelled), cache hit ratio and search duration p95. The last two use `rate()` over
  2 min. During the load run (`sessions-8-concurrent-search`) both filled in: 55 OK, 1 EMPTY
  (jobs cancelled), 0 ERROR.
- `check_queries.py` covers Prometheus targets only. Check the two Tempo panels (TraceQL
  metrics and search) by opening the dashboard.

Rollback for one dashboard: `rm -f /opt/capacity-lab/obs/grafana/dashboards/<uid>.json`. Its
`/api/dashboards/uid/<uid>` returns 404 within about 10 s; the `install` line above brings it
back. Tested on the lab for both.

## 6a. Optional: the two burners (host)

Two content items with a flat, known load, used to check per-content attribution and the
relative-usage dashboard:

| Item | Source | Tag `workload` | Load | Managed by |
| --- | --- | --- | --- | --- |
| `resource-burner` | [apps/resource-burner/](apps/resource-burner/README.md) | analytics | about 1.7 GB RSS, 1 core (`BURN_MB`, `BURN_CORES`) | `deploy.py --only resource-burner` |
| `fastapi-load-app` | [examples/fastapi-load-app/](../examples/fastapi-load-app/README.md) | load-test | about 1.3 GB RSS, 1 core while the keep-burn loop runs | its README (rsconnect-python + REST API) |

Together they take about 3 GB of RAM and 2 of the 4 vCPUs, and they were deployed after the
step 7-9 run. The sample reports therefore include neither. For a load run comparable to the
sample reports, deploy them after step 9, or remove them first
([TEARDOWN.md step 0](TEARDOWN.md#0-remove-the-optional-burners)). Even then, a run with the
current `deploy.py` shows one job per app and `lookup-svc` at about 1.7 GB, not the sample's two
jobs and 3.4 GB ([reports/README.md](reports/README.md#reading-caveats)).

### Deploy

1. `resource-burner`, on the host:

   ```bash
   cd ~/capacity-report/apps
   uv run --python /opt/python/3.12.11/bin/python3 deploy.py --only resource-burner
   ```

   Only this item is deployed and tagged, and the five apps are left alone. The stale-job reap
   from step 5 runs for it.

2. `fastapi-load-app`: run Deploy steps 1-6 of
   [examples/fastapi-load-app/README.md](../examples/fastapi-load-app/README.md#deploy). The
   step 1 rsync does not copy `examples/`, so publish it from a repo checkout that reaches
   Connect (on the lab: the workstation). In outline:
   - `rsconnect deploy fastapi --new --title fastapi-load-app` from that directory. Its
     `rsconnect-python/` metadata is git-ignored.
   - PATCH `min_processes=1`, `max_processes=1`, `idle_timeout=3600`, `otel_enabled` and
     `metrics_collection_enabled`. Set the content environment to `OPENBLAS_NUM_THREADS=1` and
     `OMP_NUM_THREADS=1`. Without them numpy's OpenBLAS burned 3.9 of the 4 vCPUs. Also set
     `CONTENT_NAME` (its content name) and `WORKLOAD=load-test`, which its
     `content.resource.sample` spans carry as `content.name` and `workload`.
   - Tag it `load-test` under the existing `workload` category. Only the child tag is
     created, never the category.
   - Kill its running app jobs so `min_processes=1` starts one process with the thread
     variables. `deploy.py` does not manage this item, so this kill also does the stale-job
     reap.
   - Start the keep-burn loop on the host (`CONNECT_SERVER=http://127.0.0.1:3939`): one
     `GET /burn?seconds=50` every 60 s. The key goes to curl as a config on stdin (`-K -`),
     never on argv. The loop's PID goes to `~/keepburn.pid` and its log to `~/keepburn.log`.

### Verify

```bash
curl -s 127.0.0.1:9464/metrics | grep -E '^connect_content_(rss_bytes|cpu_cores)\{.*content_name="(resource-burner|fastapi-load-app)"'
#   resource-burner  workload="analytics": rss about 1.7e9, cpu about 1.0
#   fastapi-load-app workload="load-test": rss about 1.3e9, cpu about 1.0 (or about 0 in the 10 s pause)
curl -s --data-urlencode 'query=max_over_time(connect_content_cpu_cores{content_name="fastapi-load-app",workload="load-test"}[1m])' \
  http://127.0.0.1:9090/api/v1/query | jq -r '.data.result[].value[1]'                   # about 1.0
tail -2 ~/keepburn.log                                                                   # "200 50.0s"
ps -eo args | grep -cFf <(printf '%s\n' "$CONNECT_API_KEY")                              # 0: key in no argv
python3 ~/capacity-report/dashboards/check_queries.py --prom http://127.0.0.1:9090 \
  --dashboard ~/capacity-report/dashboards/connect-relative-usage.json                  # 0 ERROR
```

On `/d/connect-relative-usage`, both items are slices in the by-app panels, and `analytics` and
`load-test` are separate slices in the by-workload panels. A CPU reading near the vCPU count for
`fastapi-load-app` means the thread variables never reached its process: redo its Deploy step 5.
More checks: [apps/README.md](apps/README.md#verify-resource-burner) and the example's
[Verify](../examples/fastapi-load-app/README.md#verify) section.

### Rollback

- Keep-burn loop only (the content stays and its CPU drops to about 0; its 1.3 GB stays):
  `[ -s ~/keepburn.pid ] && kill -TERM -- -"$(cat ~/keepburn.pid)"; rm -f ~/keepburn.pid`.
  Start it again with the example's Deploy step 6.
- `fastapi-load-app`: the example's [Rollback](../examples/fastapi-load-app/README.md#rollback)
  stops the loop, deletes the content and deletes the `load-test` tag when nothing else carries it.
- `resource-burner`: `deploy.py --delete --only resource-burner`. It deletes the item and, when
  no content still carries it, the `analytics` tag. To drop only its load, call
  `/burn?cores=0&mb=0`.

### Teardown

[TEARDOWN.md step 0](TEARDOWN.md#0-remove-the-optional-burners), before the rest of the
teardown. Redeploys get new GUIDs; the old ones stay as GUID-labeled span series for the
Prometheus retention.

## 6b. Native OTel cutover (host)

Converts a running lab, built from an older copy of this folder, in place, so that every app's
CPU and RAM reaches Prometheus by the native path only:

```
content process --OTLP--> Connect's own collector --[OTLPEndpoint]--> lab collector --> Prometheus
 (spans with is_public=true,   (drops other spans,                       (span -> series with
  content.name, workload)       strips is_public)                         content_name, workload)
```

plus Connect's own server metrics. Nothing depends on the exporter's `connect_content_*` series
or on content that sends OTLP to the lab collector directly. A lab built from scratch with
steps 2-6a of this copy is already native; run the cutover only to convert an older lab.
GUIDs do not change, so `~/targets.json`, the keep-burn loop and the dashboards keep working.

`infra/50-native-otel.sh` runs four steps:

| Step | What it does |
| --- | --- |
| `a` collector | Validates `infra/obs/otelcol.yaml` with the running collector's image, backs up the live `/opt/capacity-lab/obs/otelcol.yaml`, writes the new file in place (same inode), then runs `docker compose up -d --force-recreate otelcol` and checks that OTLP/HTTP answers on `:4318` and that the container reads the new file. If the collector does not come up healthy, it writes the backup back and exits 1. |
| `b` apps | For each app in `apps/out/deployed.json` (the five, plus `resource-burner` if recorded), FastAPI apps first and `nightly-batch` last, runs `deploy.py --apps <app>` with the recorded title prefix. That sets `CONTENT_NAME` and `WORKLOAD`, deploys the current bundle to the same GUID and reaps the stale worker. `nightly-batch` gets `--no-schedule` while it has a schedule, and the step then checks that the count did not change. Items with `TELEMETRY_DB` recorded keep it. |
| `c` load app | Redeploys `fastapi-load-app` in place (`rsconnect deploy fastapi --guid`) from `~/fastapi-load-app`, sets `CONTENT_NAME=<its name>`, `WORKLOAD=<its workload tag>` and both `*_NUM_THREADS=1`, re-asserts its runtime settings, checks that `GET /` reports `otel_available` and the right `span_identity`, and makes sure the keep-burn loop runs and gets a 200. |
| `d` verify | `infra/native_coverage.py --wait 300` (see Verify). |

Guards, before every redeploy, one item at a time:

- `MemAvailable` (from `/proc/meminfo`) must be at least `MIN_AVAIL_MB` (2560). For
  `nightly-batch` the bar is that plus `BATCH_EXTRA_MB` (2560), because its redeploy renders it.
- `nightly-batch` must not be rendering (no running job), and a notebook being redeployed must not
  be rendering either.
- The script polls every 10 s (`GUARD_POLL`) and gives up after 300 s (`GUARD_TIMEOUT`) with exit 3
  and a message naming the item. Nothing was changed for that item, so re-run the same command:
  finished items are skipped.
- After each FastAPI redeploy it waits until exactly one app process runs and that process started
  after the deploy. It stops older processes and waits for them to exit before it moves on.
- Before calling `deploy.py`, it checks that `deploy.py`'s own lookup (content name = title prefix
  plus app, owned by the key's user) returns exactly the GUID in `deployed.json`. It refuses
  otherwise, because `deploy.py` picks its target by name, not by GUID. Afterwards it checks that
  `deployed.json` still maps the app to that GUID.

Idempotent: an item whose active bundle already holds the repo's files and whose content
environment has `CONTENT_NAME` and `WORKLOAD` is skipped, as is an identical collector file.
`--force` redoes them. The first run records the pre-cutover state in `~/native-otel-state`:
`otelcol.yaml.pre-native`, a timestamped backup per apply, and `pre-native.tsv` (each item's
pre-cutover bundle id and whether it already had `CONTENT_NAME`). Keep that directory until you no
longer need the rollback.

### Run

From the workstation, re-sync this folder (step 1 `rsync`) and the load app's source, keeping
the host's `rsconnect-python/` metadata:

```bash
rsync -a --exclude __pycache__ --exclude 'rsconnect-python/' \
  ../examples/fastapi-load-app/ <host>:fastapi-load-app/
```

On the host:

```bash
bash ~/capacity-report/infra/50-native-otel.sh --dry-run        # plan: collector diff, items to redeploy, target checks
mkdir -p -m 700 ~/native-otel-state
setsid nohup bash ~/capacity-report/infra/50-native-otel.sh \
  > ~/native-otel-state/cutover.log 2>&1 < /dev/null &          # about 5 min on the lab; survives an SSH drop
tail -f ~/native-otel-state/cutover.log
```

- `--steps a,b,c,d` picks steps, and `--only <app>[,<app>]` limits step `b`.
- `NATIVE_EXCLUDE='<regex>'` (or `NATIVE_INCLUDE`) scopes the step `d` verifier by content name,
  for example to leave out content that another procedure converts.
- The other knobs are listed in the script header (`--help`).
- Each redeploy restarts that app, so in-memory caches start empty, and a `/burn` call of the
  keep-burn loop that is in flight during the `fastapi-load-app` restart fails once.

### Verify

`infra/native_coverage.py` (stdlib only, read-only) checks every content item that has a running
process:

```bash
python3 ~/capacity-report/infra/native_coverage.py                       # exit 0 pass, 1 gaps, 2 error
python3 ~/capacity-report/infra/native_coverage.py --compare-exporter    # + exporter values, labelled EXTERNAL
```

- **Native series.** `content_memory_rss_bytes` and `content_cpu_{user,system}_seconds` from the
  running job (matched on `job_key`), seen within `--window` (3 min), with `content_name` equal to
  the Connect name and `workload` equal to the item's `workload` tag. At least one Connect-native
  per-content series must exist within 24 h: `job_completion_total` or `job_duration_seconds_count`,
  or server spanmetrics under `service_name="posit-connect"`.
- **Rendered content** is judged by the series of its renders within `--render-lookback` (1 h). It
  shows `NATIVE (last render)` when they carry both labels, and `EXPECTED GAP` when it has no
  content spans at all. Static content has no process and is always an expected gap.
- **Bypass checks:**
  - Spans in Tempo that still carry `is_public`. Connect deletes the attribute before it forwards
    a span, so such a span reached the collector some other way.
  - Series under a `posit-connect-content-*` service name without `content_guid`. Connect drops
    content metrics before the `[OTLPEndpoint]`, and span-derived series always carry
    `content_guid`.
  - A running process whose OTLP endpoint is `:4317`/`:4318` instead of Connect's own collector.
    This reads `/proc/<pid>/environ` with `sudo -n`, keeps only the OTLP endpoint, `CONTENT_NAME`
    and `WORKLOAD`, and prints only host:port.
  - `OTEL_EXPORTER_OTLP_*` set in an item's content environment.
- Output names content items only. GUIDs (`--show-guids`), job keys and the API key are never
  printed.

Expected result after the cutover: every running app `NATIVE` with `name lbl ok` and `wl lbl ok`,
the static site an `EXPECTED GAP`, all four bypass checks `ok`, and `SUMMARY: ... -> PASS`. On the
lab (2026-12-10, Connect 2026.11.1) the cutover took about 5 min. The step `d` verifier passed on
its first try, and `--compare-exporter` gave this, 5 min later:

```
content                    mode            workload tag procs  rss MiB    cpu name lbl wl lbl   connect-native  verdict
fastapi-load-app           python-fastapi  load-test      1/1     1262   0.79       ok     ok   jobs=4 spans=9  NATIVE
geo-svc                    python-fastapi  production     1/1      499   0.00       ok     ok   jobs=4 spans=8  NATIVE
lookup-svc                 python-fastapi  production     1/1     1628   0.00       ok     ok   jobs=4 spans=8  NATIVE
resource-burner            python-fastapi  analytics      1/1     1618   1.03       ok     ok   jobs=4 spans=8  NATIVE
sandbox-dev                python-fastapi  dev-test       1/1       75   0.01       ok     ok   jobs=4 spans=8  NATIVE
search-svc                 python-fastapi  production     1/1      403   0.00       ok     ok   jobs=4 spans=8  NATIVE
NOT RUNNING
nightly-batch              jupyter-static  production    jobs=2 spans=10  NATIVE (last render): native series from 2 render(s) in the last 1h
prompt-driven_capacity_rep static          -              jobs=0 spans=0  EXPECTED GAP: static: no process to measure
BYPASS CHECKS: traces 0, metrics 0, process env 0, content env 0 (all ok)
EXTERNAL COMPARISON (exporter, not native): rss within 1 MiB for every app; cpu fastapi-load-app 0.79 vs 0.83, resource-burner 1.03 vs 1.00
```

After the cutover each app ran one process, `nightly-batch` still had exactly one schedule, and
the keep-burn loop kept answering `200` every 60 s.

### Rollback

```bash
bash ~/capacity-report/infra/50-native-otel.sh --rollback                   # c, b, a: everything
bash ~/capacity-report/infra/50-native-otel.sh --rollback --steps a         # collector only
bash ~/capacity-report/infra/50-native-otel.sh --rollback --steps b --only geo-svc
```

- `a`: writes `otelcol.yaml.pre-native` back in place and recreates `otelcol`.
- `b`, `c`: re-deploy each item's recorded pre-cutover bundle
  (`POST /__api__/v1/content/{guid}/deploy`). They remove `CONTENT_NAME` and `WORKLOAD` (a PATCH
  with `"value": null`) unless the item had them before, and reap to one process. For the load
  app they also check the keep-burn loop.
- The rollback uses the same guards and skips items already back on their recorded bundle.
- `deploy.py`'s `out/deployed.json` keeps the newer `env_names`, which is cosmetic.

Check: `native_coverage.py` reports `content_name`/`workload label missing` again for the rolled-back
apps (the old `labcommon` sets neither), and `GET /__api__/v1/content/{guid}` shows the recorded
`bundle_id`.

## 7. Load run with scenarios (host)

Write the targets file **outside** the repo copy and run a smoke test:

```bash
cd ~/capacity-report
python3 - <<'EOF'
import json, os
items = json.load(open("apps/out/deployed.json"))["items"]
base = os.environ["CONNECT_SERVER"].rstrip("/")
load = ("search-svc", "geo-svc", "lookup-svc", "sandbox-dev")   # not nightly-batch or resource-burner (no /search)
t = {i["app"]: f"{base}/content/{i['guid']}/" for i in items
     if i["app"] in load and not i.get("deleted")}
assert sorted(t) == ["geo-svc", "lookup-svc", "sandbox-dev", "search-svc"], t
p = os.path.expanduser("~/targets.json")
json.dump(t, open(p, "w"), indent=1)
print(p, sorted(t))
EOF
cd ~/capacity-report/load
rm -rf /tmp/load-smoke
uv run --with httpx python loadgen.py --targets ~/targets.json --phase-seconds 10 \
  --phases sessions-1,devtest-overlap --out /tmp/load-smoke           # ~20 s smoke test
cut -d, -f3,9 /tmp/load-smoke/requests.csv | sort | uniq -c             # status 200 for all 4 svcs (sandbox-dev only runs in devtest-overlap)
```

The real run. `setsid nohup` keeps it alive if the SSH session drops; a hang-up would otherwise
kill it before the scenario cleanup runs. Start from an empty `load/out`, because scenario logs
are appended.

```bash
cd ~/capacity-report/load
pgrep -af '[l]oadgen.py --targets' && echo "ALREADY RUNNING: do not start a second run"
rm -rf ~/capacity-report/load/out
setsid nohup uv run --with httpx python loadgen.py --targets ~/targets.json \
  --phase-seconds 180 --run-scenarios > ~/loadgen.log 2>&1 < /dev/null &
tail -f ~/loadgen.log          # Ctrl-C stops the tail, not the run
```

Check progress from any shell. It is finished when it shows `phases=9 ended=9 running=False
summary=True`:

```bash
python3 - <<'EOF'
import json, os, subprocess
o = os.path.expanduser("~/capacity-report/load/out")
ph = json.load(open(f"{o}/timeline.json"))["phases"]
run = subprocess.run(["pgrep", "-f", "[l]oadgen.py --targets"], capture_output=True).returncode == 0
print(f"phases={len(ph)} ended={sum(1 for p in ph if p.get('end'))} last={ph[-1]['name']} "
      f"running={run} summary={os.path.exists(o + '/summary.json')}")
EOF
```

To stop early, see [TEARDOWN.md step 1](TEARDOWN.md#1-stop-the-load-and-clean-up-the-scenarios).
`pkill -TERM -f '[l]oadgen.py --targets'` is the graceful stop: it closes the phase, SIGTERMs the
scenario and writes the outputs.

- Phases: `idle-0`, `sessions-1`, `sessions-2`, `sessions-4`, `sessions-8-concurrent-search`,
  `page-cache-peak`, `memory-pressure-incident`, `devtest-overlap`, `cooldown`. Use
  `--phase-seconds 120` (18 min) if time is short.
- `page_cache_peak.sh` needs about 11 GB free on `/var/tmp` for the 8 GiB file. It shrinks the file
  when space is short and skips below 1 GiB.
- `memory_pressure.sh` calls `/hog` on search-svc (1500 MiB) and geo-svc (1000 MiB), then runs an
  allocator outside Connect (`oom_score_adj=1000`) down to MemAvailable of about 6%, and
  releases.
- Outputs in `load/out/`: `timeline.json` (contract), `requests.csv`, `stats.csv`,
  `summary.json`, `scenario-*.log`. Over-limit requests to `lookup-svc` come back as HTTP 503
  (`rejected=true`).

After the run, draw the phases on the dashboard (toggle **Load phases**):

```bash
GRAFANA_USER=admin \
GRAFANA_PASSWORD="$(sudo sed -n 's/^GF_SECURITY_ADMIN_PASSWORD=//p' /opt/capacity-lab/obs/.env)" \
  python3 ~/capacity-report/dashboards/push_phase_annotations.py --grafana http://127.0.0.1:3000 --replace
python3 ~/capacity-report/dashboards/check_queries.py --prom http://127.0.0.1:9090     # re-check under load
```

## 8. Export the evidence bundle (host)

```bash
cd ~/capacity-report/bundle
uv run --with httpx,pandas,pyyaml export_bundle.py \
  --prom http://127.0.0.1:9090 --tempo http://127.0.0.1:3200 --connect "$CONNECT_SERVER" \
  --timeline ../load/out/timeline.json --out out
```

- Expect exit code 0 and `"contract_errors": []` in the stdout summary. Output is `out/bundle.json`
  plus `out/csv/*.csv`.
- The window is the first phase start to the last completed phase end. `../load/out/summary.json`
  is embedded as `load_summary`, which holds the client-side 503 counts and latency per phase.
- Read `missing` in bundle.json. Expected entries: `db.sql.latency` (absent on 2026.11.1), and
  `requests.rejected` if no rejection happened. If many `connect_*` entries say the selector
  matched nothing, re-run with `--connect-selector 'job="connect"'`.
- If the `span_*` or `content_*` span-derived entries are missing, check the collector's
  `metrics/derived` pipeline. The Tempo entries are an independent second path for the same
  spans.

## 9. Reports (workstation)

```bash
cd prompt-driven-capacity-report
rsync -a <host>:capacity-report/bundle/out/ bundle/out/
rsync -a <host>:capacity-report/load/out/ load/out/          # optional, for the record
python3 bundle/scrub_ids.py --bundle bundle/out --load load/out --forbid "$(ssh <host> hostname)"
```

The last line replaces content GUIDs and job keys with labels before anything reads the bundle
(see [bundle/README.md](bundle/README.md#scrub-workstation)).

Run your own capacity prompts against `bundle/out/bundle.json`. The sample reports in `reports/`
were generated with Claude, with this method:

- **Model**: `claude-opus-5-5` on Amazon Bedrock, adaptive thinking, effort `medium`. One request
  per report.
- **Input**: a compact view of the bundle, not the raw file (with the system prompt, about 132k
  input tokens). It keeps `window`, `timeline`, `missing`, `content`, `connect_jobs` and
  `load_summary`. Per series it keeps `id`, `metric`, `source`, `labels`, `unit`, `query`, the
  window `stats`, and the mean, max and n of the 1-minute points in each phase (a point at `t`
  belongs to a phase when `start <= t < end`). The sample run sent no raw points.
- **Answer rules**: every figure cites the source series `id` (or metric plus labels) behind it,
  and every report ends with an Evidence table.
- **Fact-check**: a second pass checked every figure against the bundle, `load/out/` and, for
  sub-phase timing, the lab's Prometheus, and corrected every report. Each report ends with its
  own fact-check notes; [reports/README.md](reports/README.md#fact-check-notes) lists the
  corrections to the headline answers.

**Before committing (public repo).** The scrubbed `bundle/out/` and `load/out/` are committed
with `reports/`; only `load/out/requests.csv` stays git-ignored. A report can quote any label,
GUID or job key from the bundle it was written from. Each command below must print nothing:

```bash
H=$(ssh <host> hostname)                  # the lab host's own name (it need not embed an IP)
X=(--exclude-dir=__pycache__ --exclude=requests.csv)
grep -rnoE '\b([0-9]{1,3}\.){3}[0-9]{1,3}\b|\bip-[0-9]+-[0-9]+-[0-9]+-[0-9]+\b|\bi-[0-9a-f]{8,17}\b|[A-Za-z0-9.-]+\.(compute|ec2)\.internal\b' \
  "${X[@]}" --exclude='*.png' . | grep -vE ':(127\.0\.0\.1|0\.0\.0\.0)$' | sort -u
grep -rnF "$H" "${X[@]}" .                                                  # includes PNG bytes
grep -rnoE '[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}' "${X[@]}" --exclude='*.png' . \
  | grep -v ':00000000-0000-0000-0000-'                                   # content GUIDs
grep -rnoP '(?<![0-9A-Za-z])(?=[0-9A-Za-z]*[a-z])(?=[0-9A-Za-z]*[A-Z])(?=[0-9A-Za-z]*[0-9])[0-9A-Za-z]{16}(?![0-9A-Za-z])' \
  "${X[@]}" --exclude='*.png' .                                           # Connect job keys
grep -rnoiE '\bvol-?[0-9a-f]{8,17}\b|\bami-[0-9a-f]{8,17}\b|\b([0-9a-f]{2}:){5}[0-9a-f]{2}\b' \
  "${X[@]}" --exclude='*.png' .                                           # EBS serial, AMI ID, MAC
grep -rlFf <(ssh <host> cat .connect_api_key) "${X[@]}" .                 # admin API key, file names only
```

`grep` cannot read text drawn into a screenshot. Open every file in `reports/img/` and
`dashboards/img/` and check the panel legends, the variable bar and the URL bar for host names,
IPs and GUIDs. The span-metric panels (dashboard rows 5 and 6) label series by content GUID, so
their screenshots are not checked in. In report text, use the app name in place of a GUID and a
short label in place of a job key (see `reports/README.md`).

## 10. Teardown

[TEARDOWN.md](TEARDOWN.md) is the ordered, verified teardown. It also has a table for rolling
back a single step.

## Known limits to state in the demo

- **Connect does not instrument renders.** On 2026.11.1 a Jupyter render job gets the same
  content OTel environment as an app (`OTEL_EXPORTER_OTLP_ENDPOINT` pointing at Connect's
  embedded collector, `OTEL_SERVICE_NAME`, `OTEL_RESOURCE_ATTRIBUTES` with `content.guid` and
  `job.key`), but no OTel SDK: only the app entry point puts Connect's SDK on `PYTHONPATH`, the
  render entry point does not. A render that ships nothing therefore emits no content spans,
  which is what `nightly-batch` did until it shipped `opentelemetry-sdk` and
  `opentelemetry-exporter-otlp-proto-http` in its `requirements.txt`. labcommon now configures
  that SDK from Connect's environment, so the render's spans go to Connect's embedded collector
  and Connect forwards the `is_public` ones like an app's. Verified on a throwaway copy: the
  render reported `otel_mode='bundle-sdk'`, and its `content.resource.sample` and
  `telemetry.write` spans reached Tempo with Connect's resource attributes plus `content.name`
  and `workload`. Its span series exist only while a render runs (about 90 s every 15 min).
  Other rendered content (Quarto, R Markdown, a notebook without the SDK) still emits nothing,
  and the render's `nbconvert` parent is outside the kernel's process subtree, so the exporter's
  `/proc` subtree stays the complete view of a render.
- `requests_rejected_total` exists only after the first rejection. Until then, `load_summary` and
  `load/out/requests.csv` hold the 503 evidence. Once the series exists, its counter carries
  over from earlier activity: on the lab, `rejection_reason="capacity"` already stood at 39 from
  content tested before the five apps were deployed. Read rejections for a run as `increase()`
  over the run window, not as the raw value.
- Connect puts `content.guid` and `job.key` on content spans, never the content name or a tag.
  The lab apps add `content.name` and `workload` as span attributes from `CONTENT_NAME` /
  `WORKLOAD`, which `deploy.py` (and the `fastapi-load-app` README) set in each item's content
  environment, so the span-derived series carry `content_name` and `workload` labels. They are
  only as current as those variables: a renamed or retagged item keeps the old values until
  the variables are updated. Content that does not set them has neither label, and the
  bundle's `content` inventory or a join to `connect_content_processes` has to supply its name.
- Span-derived CPU and memory (`content_cpu_*_seconds`, `content_memory_rss_bytes`) are measured
  by the content process itself over its process subtree (itself plus live descendants, and
  reaped children through `cutime`/`cstime`), like the exporter's `/proc` subtree. They exist
  only while the content runs and has Traces on, and a process that is not under the
  labcommon process (for example a render's `nbconvert` parent of the kernel) is not counted.
- Observed in the lab, not documented: on 2026.11.1 a deploy left the worker it started during
  the deploy running next to the live process until `idle_timeout`, so for up to an hour the
  item's RSS and CPU read double. `deploy.py` stops the older job after every FastAPI deploy.
  Content deployed another way (`fastapi-load-app`, step 6a) needs its running jobs killed by
  hand after the deploy.
- Deleted content stays in the span history. `traces_span_metrics_*` keeps the GUIDs of deleted
  items for the Prometheus retention (7 days), and span panels covering that time show them as
  GUID-labeled series. A redeploy creates new GUIDs.
- The lab run was the first live test of the exporter's `/proc` attribution against real Connect
  processes and of TraceQL metrics (`local-blocks`). Both fail soft: series go to `missing`, and
  panels show empty rather than errors.
