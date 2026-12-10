# apps: the stand-in content items

The five core apps, which `deploy.py` deploys by default, plus one opt-in app:

| App | Type | Behavior (by design) | `max_conns_per_process` | Tag `workload` |
| --- | --- | --- | --- | --- |
| `search-svc` | FastAPI | Unbounded in-process result cache: RSS grows with distinct queries | 50 | production |
| `geo-svc` | FastAPI | LRU cache capped by `CACHE_MAX_BYTES` (default 800 MB): RSS plateaus | 50 | production |
| `lookup-svc` | FastAPI | No cache; ~1.5 GB static dataset at start-up (`LOOKUP_DATASET_MB`) | 4 (so load causes 503s) | production |
| `sandbox-dev` | FastAPI | Same as search-svc, tagged as dev/test | 50 | dev-test |
| `nightly-batch` | Jupyter notebook | Scheduled render every 15 min | n/a | production |
| `resource-burner` (opt-in) | FastAPI | Flat load: holds `BURN_MB` (default 1536) resident and burns `BURN_CORES` (default 1.0) in child workers; retune live with `/burn?cores=&mb=` | 10 | analytics |

All six import `_shared/labcommon.py`. It provides the SQLite side-write writer
(`TELEMETRY_DB`), and, for the four core FastAPI apps, the `/healthz`, `/search`, `/stats` and
`/hog` endpoints (`resource-burner` defines its own `/healthz`, `/stats` and `/burn`). `deploy.py`
runs `sync_shared.py`, which copies the module into each app directory, because Connect bundles
are per directory. `python3 sync_shared.py --check` exits 1 if a copy is stale.

### Per-app telemetry

labcommon implements the technique in
[otel-content-export](../../otel-content-export/README.md): custom spans with `is_public=true`,
which Connect forwards to its `[OTLPEndpoint]`, including the 15 s `content.resource.sample`
span with that README's attribute names (`content.memory.rss_bytes`,
`content.cpu.user_seconds`, `content.cpu.system_seconds`, `content.process.num_threads`;
the lab adds `content.process.count`, `cache.size_bytes` and `cache.entries`). On top of that,
every lab span carries:

| Span attribute | From (content environment) | Set by `deploy.py` to |
| --- | --- | --- |
| `content.name` | `CONTENT_NAME` | the Connect content name (the app key, without `--title-prefix`) |
| `workload` | `WORKLOAD` | the app's `workload` value in `APPS` (the same value as its tag) |

Connect injects `CONNECT_CONTENT_GUID` and `CONNECT_CONTENT_JOB_KEY` into every content
process, but nothing with the content name or its tags, and the span resource attributes it
sets (`content.guid`, `job.key`, `content.id`) carry neither. A variable that is unset is left
off the spans. `/healthz` shows what a process got as `span_identity`. The collector
(`infra/obs/otelcol.yaml`) turns both into the Prometheus labels `content_name` and `workload`
on every span-derived series (`content_memory_rss_bytes`, `content_cpu_user_seconds`,
`content_cpu_system_seconds`, `cache_size_bytes`, `cache_requests_total`,
`search_duration_milliseconds_*`, `traces_span_metrics_*`).

The CPU, RSS and thread figures are totals over the content's process subtree: the process
running labcommon plus every live descendant, found by walking the ppid links in
`/proc/*/stat` (the exporter's technique). CPU adds each member's own and reaped-children
time (`utime`+`cutime`, `stime`+`cstime`), so a child that exits stays counted and nothing
counts twice. For a single-process app the values equal otel-content-export's `/proc/self`
reading. `content.process.count` is the subtree size, so `resource-burner`'s CPU workers
(child processes) count toward its span CPU. A descendant reparented out of the subtree (an
orphan) drops out, as it does for the exporter.

A second burner, [`fastapi-load-app`](../../examples/fastapi-load-app/README.md) (`workload:
load-test`), lives outside this folder and is not managed by `deploy.py`. It carries its own
copy of labcommon, which `sync_shared.py` keeps in sync in a repo checkout. See
[INTEGRATION.md step 6a](../INTEGRATION.md#6a-optional-the-two-burners-host).

## Deploy

On the lab host (any host that can reach Connect works), with an administrator key:

```bash
export CONNECT_SERVER='<connect-url>' CONNECT_API_KEY='<admin-key>'  # lab: http://127.0.0.1:3939 and "$(cat ~/.connect_api_key)"
api() { printf 'header = "Authorization: Key %s"\n' "$CONNECT_API_KEY" | curl -sS -K - "$@"; }   # key on stdin, not argv; used below
sudo install -d -m 0750 -o rstudio-connect -g rstudio-connect /srv/capacity-lab-telemetry
cd ~/capacity-report/apps
uv run --python /opt/python/3.12.11/bin/python3 deploy.py \
  --env TELEMETRY_DB=/srv/capacity-lab-telemetry/telemetry.sqlite
```

- Per app, `deploy.py` creates the item (or reuses it, by name), then PATCHes
  `otel_enabled`, `metrics_collection_enabled` and, for the FastAPI apps, `min_processes=1`,
  `max_processes=1`, `idle_timeout=3600` and `max_conns_per_process`. It does this **before**
  the first bundle, so the first process starts with traces on. It then deploys with
  rsconnect-python (`--guid`), re-asserts the settings, and tags the item under the `workload`
  category (`production` / `dev-test` / `analytics`), creating the category and child tag if
  needed. For `nightly-batch` it creates the 15-minute schedule (posit-sdk experimental
  schedule API). It records everything in `out/deployed.json`.
- **Stale deploy-time worker.** After each FastAPI deploy, `deploy.py` keeps only the newest
  running app job (`reap_stale_jobs`; every app here runs `max_processes=1`). It waits up to
  20 s for a second job, then stops the older ones and prints `stopped stale job <key>`. The
  reason is something observed in the lab, not documented Connect behavior: on Connect
  2026.11.1 the worker started during the deploy (served under `/content/<guid>/_bundleN`)
  stayed up next to the live process until `idle_timeout`, so the item's RSS and CPU read
  double for up to an hour after a deploy.
- Every app gets `CONTENT_NAME` and `WORKLOAD` through the content environment API, before the
  bundle deploy, so every process the deploy starts has them. On 2026.11.1 Connect also
  restarts an item's processes itself when an environment PATCH adds, changes or removes a
  variable; a re-run with unchanged values restarts nothing.
- `--env KEY=VAL` (repeatable) is set on every app through the content environment API, so the
  value stays off argv. `--app-env APP:KEY=VAL` sets it for one app. Both can override
  `CONTENT_NAME` and `WORKLOAD`.
- Without `TELEMETRY_DB`, each process writes to its own private `$TMPDIR` (Connect's sandbox).
  The shared directory must belong to the content run-as user (`rstudio-connect` by default).
- Do **not** pass `--title-prefix` for the lab. The dashboard and the reports use the bare names.
- Idempotent. Re-run with `--apps <name> ...` or `--only <name>[,<name>]` (the same thing,
  comma-separated) to act on some apps. Without either, a deploy acts on the five core apps and
  never touches `resource-burner`, while `--delete` deletes everything in `out/deployed.json`,
  `resource-burner` included. Takes about 5 min for all five.

## Verify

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
api "$CONNECT_SERVER/content/$G/healthz"; echo       # "otel_available": true, "span_identity": {"content.name": "search-svc", "workload": "production"}
api -o /dev/null -w 'search %{http_code}\n' "$CONNECT_SERVER/content/$G/search?q=a&size_mb=8"   # 200
sudo ls -l /srv/capacity-lab-telemetry                                                         # telemetry.sqlite
```

After about a minute, `bash ~/capacity-report/infra/40-verify.sh` should show the span-derived
series (`content_memory_rss_bytes`, `cache_size_bytes`, ...) for the four FastAPI apps.
`nightly-batch` has them only while it renders (about 90 s every 15 min): Connect injects no
OTel SDK into renders, so the bundle ships one (`requirements.txt`) and labcommon configures it
from the OTel environment Connect does set, which sends the spans through Connect's own
collector. Its rendered output prints `otel_mode='bundle-sdk'` when that worked. The exporter's
`connect_content_rss_bytes` should carry the right `workload` label for every running app.

## Rollback

All five (tested on the lab: every GUID returned 404, the schedule and the `workload` tag tree
were gone, a second `--delete` was a no-op, and the redeploy was verified with the checks above):

```bash
cd ~/capacity-report/apps
uv run --python /opt/python/3.12.11/bin/python3 deploy.py --delete
sudo rm -rf /srv/capacity-lab-telemetry
```

One app (tested on the lab with `--only resource-burner`; for the core apps, documented). The
`workload` category stays while any app is left. A partial delete also deletes a `workload`
child tag that no content carries any more, when `deploy.py` created it or no other app in
`deploy.py` uses that value (for example `dev-test` after deleting `sandbox-dev`). The
redeploy creates it again:

```bash
uv run --python /opt/python/3.12.11/bin/python3 deploy.py --delete --apps sandbox-dev
uv run --python /opt/python/3.12.11/bin/python3 deploy.py --apps sandbox-dev \
  --env TELEMETRY_DB=/srv/capacity-lab-telemetry/telemetry.sqlite      # redeploy: new GUID
```

`--delete` reads `out/deployed.json`. Keep that file until the delete has run. A full delete
marks items `deleted` rather than dropping them, so the file stays a record of what existed.
A partial delete drops the deleted items' records while other items remain. A redeploy
creates new GUIDs, so rebuild `~/targets.json` (INTEGRATION.md step 7) afterwards.

Check:

```bash
python3 - <<'EOF'
import json, os, urllib.request, urllib.error
S = os.environ["CONNECT_SERVER"].rstrip("/") + "/__api__/"; K = os.environ["CONNECT_API_KEY"]
def code(p):
    try: return urllib.request.urlopen(urllib.request.Request(S + p, headers={"Authorization": f"Key {K}"}), timeout=30).status
    except urllib.error.HTTPError as e: return e.code
for i in json.load(open("out/deployed.json"))["items"]:
    print(i["app"], i["guid"][:8], "->", code(f"v1/content/{i['guid']}"))      # 404 for deleted items
EOF
```

## resource-burner (opt-in)

A sixth app with a flat, known profile, for checking per-content attribution end to end.
Endpoints, knobs and more PromQL: [resource-burner/README.md](resource-burner/README.md). It
adds about 1.7 GB of RSS and 1 core to the host.

### Deploy resource-burner

```bash
cd ~/capacity-report/apps
uv run --python /opt/python/3.12.11/bin/python3 deploy.py --only resource-burner
```

The five core apps are not touched. The item gets the FastAPI runtime settings with
`max_conns_per_process=10`, `otel_enabled`, `metrics_collection_enabled`, the tag
`workload: analytics` (the child tag is created if missing), and a record in
`out/deployed.json`. The stale-job reap above runs for it too. On the lab it ran without
`TELEMETRY_DB`, so its side-write goes to its private `$TMPDIR`. Add
`--env TELEMETRY_DB=/srv/capacity-lab-telemetry/telemetry.sqlite` to share the file; with
`--only`, `--env` applies to the named app only.

Retune the load live, without a redeploy. Either parameter can be left out (`cores` 0..nproc,
`mb` 0..32768; out of range returns 400):

```bash
G=$(python3 -c 'import json;print([i["guid"] for i in json.load(open("out/deployed.json"))["items"] if i["app"]=="resource-burner" and not i.get("deleted")][0])')
api "$CONNECT_SERVER/content/$G/burn?cores=0.5&mb=512"; echo
api "$CONNECT_SERVER/content/$G/burn?cores=1&mb=1536"; echo   # back to the defaults
```

### Verify resource-burner

```bash
api "$CONNECT_SERVER/content/$G/stats"; echo
#   "burn_mb":1536, "burn_cores":1.0, "cpu_workers":1, rss_bytes about 1.69e9
curl -s 127.0.0.1:9464/metrics | grep -E '^connect_content_(rss_bytes|cpu_cores)\{.*content_name="resource-burner"'
#   workload="analytics"; rss_bytes about 1.7e9, cpu_cores about 1.0 (allow 30 s for the exporter cache)
api "$CONNECT_SERVER/__api__/v1/content/$G/jobs" \
  | jq '[.[] | select(.status==0 and (.tag|startswith("run_")))] | length'         # 1 (the reap worked)
```

On the relative-usage dashboard (`/d/connect-relative-usage`) it shows as its own slice in
the by-app panels and as `analytics` in the by-workload panels.

### Rollback resource-burner

Tested on the lab: the GUID returned 404, the `analytics` tag was gone, the five apps and
their tags were untouched, and the redeploy passed the checks above with a new GUID.

```bash
uv run --python /opt/python/3.12.11/bin/python3 deploy.py --delete --only resource-burner
```

To drop the load but keep the item, call `/burn?cores=0&mb=0` instead.

### Teardown resource-burner

[TEARDOWN.md step 0](../TEARDOWN.md#0-remove-the-optional-burners) runs the rollback command
before the full delete. A full `deploy.py --delete` also deletes it.

## Teardown

[TEARDOWN.md step 3](../TEARDOWN.md#3-delete-the-apps): `deploy.py --delete`, then remove the
telemetry directory. Do it before removing the repo copy. Remove the two burners first
([TEARDOWN.md step 0](../TEARDOWN.md#0-remove-the-optional-burners)): the full delete removes
the `workload` category, and with it the `load-test` tag that `fastapi-load-app` still carries.
`out/` and each app's `rsconnect-python/` are git-ignored, and `--delete` removes the
`rsconnect-python/` directories.
