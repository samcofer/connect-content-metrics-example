# fastapi-load-app

A FastAPI app that produces a large, steady per-content resource signal for Connect
per-content metrics and for the attribution exporter:

- **Memory:** about 1.2 GB resident, allocated at import and held for the life of the worker.
- **CPU:** `GET /burn?seconds=N` runs dense matrix multiplies for `N` seconds. With
  `OPENBLAS_NUM_THREADS=1` and `OMP_NUM_THREADS=1` in the content environment (Deploy step 2)
  that is about 1 core. Without them, numpy's bundled OpenBLAS spreads the work across every
  vCPU on the host (3.9 of 4 cores on the lab).
- **Native telemetry:** every 15 s a `content.resource.sample` span with its RSS and CPU
  seconds, `is_public=true`, plus `content.name` and `workload` from `CONTENT_NAME` /
  `WORKLOAD` in the content environment (Deploy step 2). Connect forwards it to its
  `[OTLPEndpoint]` once Traces are on for the item. This is the technique in
  [otel-content-export](../../otel-content-export/README.md). `labcommon.py` here is a copy of
  [`prompt-driven-capacity-report/apps/_shared/labcommon.py`](../../prompt-driven-capacity-report/apps/_shared/labcommon.py);
  after editing that file, run `python3 prompt-driven-capacity-report/apps/sync_shared.py`
  from the repo root to refresh this copy. The BLAS threads run in the app process, so the
  span's CPU seconds include them.
- `GET /` returns `{"status":"ok","held_gb":1.2,"otel_available":true,"span_identity":{...}}`.
  `otel_available` is false until Traces are on; `span_identity` shows the `content.name` and
  `workload` the spans carry.

In [`prompt-driven-capacity-report/`](../../prompt-driven-capacity-report/README.md) this is
the second burner, tagged `workload: load-test`, next to the lab's own `resource-burner`
(`workload: analytics`). See
[INTEGRATION.md step 6a](../../prompt-driven-capacity-report/INTEGRATION.md#6a-optional-the-two-burners-host).

Size the host for it: each running process needs about 1.3 GB of RAM. Keep
`max_processes=1` unless you want a multiple of that.

All commands below use these variables and the `api` helper:

```bash
export CONNECT_SERVER=https://connect.example.com    # no trailing slash
export CONNECT_API_KEY=...                           # publisher or admin key
api() { printf 'header = "Authorization: Key %s"\n' "$CONNECT_API_KEY" | curl -K - -H 'Content-Type: application/json' "$@"; }
```

`api` passes the key to `curl` as a config on stdin, written by the shell's builtin `printf`,
so it never appears in any process's argv.

## Deploy

1. Publish the app. Run this from this directory. `rsconnect-python` writes an
   `rsconnect-python/` metadata directory here that records the server URL and the content
   GUID, so do not commit it.

   ```bash
   uv run --python 3.12 --with rsconnect-python \
     rsconnect deploy fastapi --new --title fastapi-load-app --entrypoint app:app .
   GUID=<content GUID printed by the deploy>
   ```

2. Set the runtime, telemetry and environment settings. `CONTENT_NAME` (the content name
   Connect gave the item) and `WORKLOAD` (its tag value, step 3) become the `content.name`
   and `workload` attributes on its spans:

   ```bash
   api -fsS -X PATCH \
     -d '{"min_processes":1,"max_processes":1,"idle_timeout":3600,"otel_enabled":true,"metrics_collection_enabled":true}' \
     "$CONNECT_SERVER/__api__/v1/content/$GUID"
   NAME=$(api -fsS "$CONNECT_SERVER/__api__/v1/content/$GUID" | jq -r .name)
   api -fsS -X PATCH -d "$(jq -nc --arg n "$NAME" '[{name:"OPENBLAS_NUM_THREADS",value:"1"},
       {name:"OMP_NUM_THREADS",value:"1"},{name:"CONTENT_NAME",value:$n},{name:"WORKLOAD",value:"load-test"}]')" \
     "$CONNECT_SERVER/__api__/v1/content/$GUID/environment"
   ```

3. Tag the content `workload: load-test`. The exporter reads the `workload` tag category.
   Look up the existing category and create only the child tag:

   ```bash
   CAT=$(api -fsS "$CONNECT_SERVER/__api__/v1/tags" \
     | jq -r '.[] | select(.name=="workload" and .parent_id==null) | .id')
   TAG=$(api -fsS "$CONNECT_SERVER/__api__/v1/tags" \
     | jq -r --arg c "$CAT" '.[] | select(.name=="load-test" and .parent_id==$c) | .id')
   [ -n "$TAG" ] || TAG=$(api -fsS -X POST \
     -d "{\"name\":\"load-test\",\"parent_id\":\"$CAT\"}" "$CONNECT_SERVER/__api__/v1/tags" | jq -r .id)
   api -fsS -X POST -d "{\"tag_id\":\"$TAG\"}" "$CONNECT_SERVER/__api__/v1/content/$GUID/tags"
   ```

4. Optional: give another user ownership so the content appears in their dashboard:

   ```bash
   api -fsS -X POST \
     -d '{"principal_guid":"<user-guid>","principal_type":"user","role":"owner"}' \
     "$CONNECT_SERVER/__api__/v1/content/$GUID/permissions"
   ```

5. Restart the running process so it picks up the environment variables. The deploy
   started it before they existed. Kill the active jobs and `min_processes=1` starts a
   fresh one (about 1 s later on the lab). This also stops the deploy-time worker that was
   observed in the lab (Connect 2026.11.1) running next to the live one until
   `idle_timeout`, which doubles the RSS and CPU for this item:

   ```bash
   for j in $(api -fsS "$CONNECT_SERVER/__api__/v1/content/$GUID/jobs" \
       | jq -r '.[] | select(.status==0 and (.tag|startswith("run_"))) | .key'); do
     api -fsS -X DELETE "$CONNECT_SERVER/__api__/v1/content/$GUID/jobs/$j"
   done
   ```

6. Keep it burning: one `GET /burn?seconds=50` every 60 s (50 s of burn, then a 10 s pause).
   The key goes to `curl` as a config on stdin (`-K -`), written by the shell's builtin
   `printf`, so it never appears in any process's argv. The loop records its own PID (the
   process-group leader) in `~/keepburn.pid`. `$!` is not that PID in an interactive shell,
   where `setsid` forks.

   ```bash
   export GUID
   setsid nohup bash -c 'echo $$ > "$HOME/keepburn.pid"; trap "exit 0" TERM INT
     while :; do
       printf "%s " "$(date -u +%FT%TZ)" >> "$HOME/keepburn.log"
       printf "header = \"Authorization: Key %s\"\n" "$CONNECT_API_KEY" |
         curl -sS -m 70 -o /dev/null -w "%{http_code} %{time_total}s\n" -K - \
           "$CONNECT_SERVER/content/$GUID/burn?seconds=50" >> "$HOME/keepburn.log" 2>&1
       sleep 10 & wait $!
     done' >/dev/null 2>&1 </dev/null &
   sleep 1; cat ~/keepburn.pid
   ```

   Run the loop on any host that reaches Connect. On the capacity lab it ran on the Connect
   host, with `CONNECT_SERVER=http://127.0.0.1:3939`.

## Verify

```bash
api -fsS "$CONNECT_SERVER/content/$GUID/"      # "held_gb":1.2, "otel_available":true, "span_identity":{"content.name":"fastapi-load-app","workload":"load-test"}
api -fsS "$CONNECT_SERVER/__api__/v1/content/$GUID" \
  | jq '{min_processes,max_processes,idle_timeout,otel_enabled,metrics_collection_enabled}'
api -fsS "$CONNECT_SERVER/__api__/v1/content/$GUID/tags" | jq -r '.[].name'   # load-test
api -fsS "$CONNECT_SERVER/__api__/v1/content/$GUID/environment"              # both *_NUM_THREADS, CONTENT_NAME, WORKLOAD
api -fsS "$CONNECT_SERVER/__api__/v1/content/$GUID/jobs" \
  | jq '[.[] | select(.status==0 and (.tag|startswith("run_")))] | length'              # 1
tail -3 ~/keepburn.log                                     # "200 50.0s" lines, about 60 s apart
pgrep -af 'burn[?]seconds='                                # one bash -c loop (plus its curl mid-request)
ps -eo args | grep -cFf <(printf '%s\n' "$CONNECT_API_KEY")   # 0: the key is in no process's argv
```

In Prometheus, while the load loop runs:

| Query | Expected |
|---|---|
| `connect_content_rss_bytes{content_name="fastapi-load-app",workload="load-test"}` | about 1.3e9 |
| `max_over_time(connect_content_cpu_cores{content_name="fastapi-load-app",workload="load-test"}[1m])` | about 1.0 |
| `sum by (content_name, workload) (connect_content_cpu_cores)` | `fastapi-load-app` listed under `load-test`, next to other content |
| `content_memory_rss_bytes{content_name="fastapi-load-app",workload="load-test"}` | about 1.3e9, from its own spans (needs the `content_name` / `workload` collector config in `prompt-driven-capacity-report/infra/obs/otelcol.yaml`) |
| `max_over_time(deriv(content_cpu_user_seconds{content_name="fastapi-load-app"}[2m])[5m:])` | about 1.0, from its own spans |

An instant `connect_content_cpu_cores` sample near 0 means it was taken during the 10 s
pause, so use the `max_over_time` query instead. A CPU value close to the host's vCPU count
means the `*_NUM_THREADS` variables never reached the process. Redo step 5.

Watch host memory (`MemAvailable` in `/proc/meminfo`, or `node_memory_MemAvailable_bytes`).
Stopping the load loop frees CPU but not memory. Only deleting the content or killing its job
releases the 1.2 GB.

## Rollback

Stop the load and remove the content and its tag. The `workload` category and its other
child tags stay.

```bash
[ -s ~/keepburn.pid ] && kill -TERM -- -"$(cat ~/keepburn.pid)"; rm -f ~/keepburn.pid
pgrep -af 'burn[?]seconds=' || echo "keep-burn stopped"
api -sS -o /dev/null -w '%{http_code}\n' -X DELETE "$CONNECT_SERVER/__api__/v1/content/$GUID"   # 204
api -sS -o /dev/null -w '%{http_code}\n' "$CONNECT_SERVER/__api__/v1/content/$GUID"             # 404
# delete the load-test tag only if nothing else uses it
[ "$(api -fsS "$CONNECT_SERVER/__api__/v1/tags/$TAG/content" | jq length)" = 0 ] \
  && api -fsS -X DELETE "$CONNECT_SERVER/__api__/v1/tags/$TAG"
```

To stop only the CPU load and keep the content, run just the first two lines. The kill takes
the whole process group, so an in-flight request's `curl` stops too. Connect finishes that
`/burn` on its own within 50 s. To restore, repeat Deploy steps 1 to 6. The redeploy gets a
new GUID.

## Teardown

Run the Rollback steps, then `rm -f ~/keepburn.log` and delete the local `rsconnect-python/`
metadata directory in this folder (git-ignored). The exporter drops the series within its
cache window (`CONTENT_CACHE_SECONDS`: 300 s by default, 30 s in the capacity lab) plus one
scrape interval. In the capacity lab this is
[TEARDOWN.md step 0](../../prompt-driven-capacity-report/TEARDOWN.md#0-remove-the-optional-burners),
which runs before the lab's own teardown.
