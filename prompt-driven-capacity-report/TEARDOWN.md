# Teardown

Ordered teardown of everything [INTEGRATION.md](INTEGRATION.md) creates. Every step ends with
a check. Run steps 0-7 **on the lab host**, in order. Steps 0-5 are safe to re-run. Steps 6 and
7 fail harmlessly once their target is gone.

- Destroying the host (step 8) removes everything steps 0-7 remove, because it all lives on the
  host. Run 0-7 when you keep the host, or to clear the lab off it before a redeploy.
- To roll back one step and redeploy it, see [Roll back a single step](#roll-back-a-single-step).

Do steps 0 and 3 **before** removing `~/capacity-report`. `apps/out/deployed.json` there is the
delete list.

Set the two variables in every new shell on the host:

```bash
export CONNECT_SERVER=http://127.0.0.1:3939
export CONNECT_API_KEY="$(cat ~/.connect_api_key)"          # never echo it
```

## 0. Remove the optional burners

For the two burners from [INTEGRATION.md step 6a](INTEGRATION.md#6a-optional-the-two-burners-host).
If one was never deployed, its part is a no-op. Keep this order:

1. The keep-burn loop goes first, so it never calls an item that has been deleted.
2. `fastapi-load-app` goes before step 3. It is not in `out/deployed.json`, so step 3 would
   not delete it. Step 3 does delete the `workload` category, and Connect deletes a tag's
   child tags with it, so `load-test` would disappear from under the item.
3. `resource-burner` goes with `--only`, so step 3 deletes only the five apps, as tested.

The calls below pass the key to `curl` as a config on stdin, never on argv:

```bash
api() { printf 'header = "Authorization: Key %s"\n' "$CONNECT_API_KEY" | curl -sS -K - "$@"; }
```

### 0a. Stop the keep-burn loop

```bash
[ -s ~/keepburn.pid ] && kill -TERM -- -"$(cat ~/keepburn.pid)"; rm -f ~/keepburn.pid ~/keepburn.log
```

The kill takes the loop's whole process group. A `/burn` request already in flight finishes on
the Connect side within 50 s.

Check:

```bash
sleep 1; pgrep -af 'burn[?]seconds=' || echo "no keep-burn loop left"
```

### 0b. Delete fastapi-load-app and its load-test tag

```bash
GUID=$(api -f "$CONNECT_SERVER/__api__/v1/content?name=fastapi-load-app" | jq -r '.[0].guid // empty')   # or the GUID from its deploy
[ -n "$GUID" ] && api -o /dev/null -w 'DELETE content %{http_code}\n' -X DELETE "$CONNECT_SERVER/__api__/v1/content/$GUID"   # 204
TAG=$(api -f "$CONNECT_SERVER/__api__/v1/tags" \
  | jq -r '(map(select(.name=="workload" and .parent_id==null)) | .[0].id) as $c | .[] | select(.name=="load-test" and .parent_id==$c) | .id')
[ -n "$TAG" ] && [ "$(api -f "$CONNECT_SERVER/__api__/v1/tags/$TAG/content" | jq length)" = 0 ] \
  && api -o /dev/null -w 'DELETE tag %{http_code}\n' -X DELETE "$CONNECT_SERVER/__api__/v1/tags/$TAG"   # 204
```

The tag is deleted only when no content carries it. The `workload` category and its other child
tags stay. On the machine you published from, also delete `examples/fastapi-load-app/rsconnect-python/`.

Check:

```bash
[ -n "$GUID" ] && api -o /dev/null -w 'GET content %{http_code}\n' "$CONNECT_SERVER/__api__/v1/content/$GUID"   # 404
api -f "$CONNECT_SERVER/__api__/v1/tags" | jq -r '[.[].name] | join(",")'                            # no load-test
```

### 0c. Delete resource-burner

```bash
cd ~/capacity-report/apps
uv run --python /opt/python/3.12.11/bin/python3 deploy.py --delete --only resource-burner
```

The output shows `deleted resource-burner <guid>` and `deleted tag analytics (<id>)`. The item's
record leaves `out/deployed.json`, and the five apps and their tags stay.

Check:

```bash
cd ~/capacity-report/apps
python3 -c 'import json;print(sorted(i["app"] for i in json.load(open("out/deployed.json"))["items"]))'   # the five apps only
api -f "$CONNECT_SERVER/__api__/v1/tags" | jq -r '[.[].name] | join(",")'          # workload,dev-test,production (any order)
sleep 30; curl -s 127.0.0.1:9464/metrics | grep -cE 'content_name="(resource-burner|fastapi-load-app)"'   # 0
```

## 1. Stop the load and clean up the scenarios

```bash
pkill -TERM -f '[l]oadgen.py --targets' && sleep 15   # graceful: closes the phase, SIGTERMs the scenario, writes outputs
pkill -KILL -f '[l]oadgen.py --targets'
pkill -TERM -f '[l]oad/scenarios/(page_cache_peak|memory_pressure)\.sh'; sleep 3
pkill -KILL -f '[l]oad/scenarios/(page_cache_peak|memory_pressure)\.sh'
pkill -TERM -f '^python3 - [0-9.]+ [0-9.]+ [0-9.]+$'  # memory_pressure allocator, orphaned if its script was KILLed
rm -f /var/tmp/page-cache-peak.*
rm -rf /tmp/load-smoke ~/targets.json ~/loadgen.log
```

Check:

```bash
pgrep -af '[l]oadgen.py|[l]oad/scenarios/|^python3 - [0-9.]+ [0-9.]+ [0-9.]+$' || echo "no load processes left"
ls /var/tmp/page-cache-peak.* 2>/dev/null || echo "no page-cache file left"
grep MemAvailable /proc/meminfo     # back to normal within ~3 min (each /hog block frees itself on a timer)
```

`load/out/` stays. Copy it off first if you want it, then delete it in step 7, or with the host.

## 2. Remove the dashboard and the phase annotations

```bash
GRAFANA_USER=admin \
GRAFANA_PASSWORD="$(sudo sed -n 's/^GF_SECURITY_ADMIN_PASSWORD=//p' /opt/capacity-lab/obs/.env)" \
  python3 ~/capacity-report/dashboards/push_phase_annotations.py --grafana http://127.0.0.1:3000 --delete
rm -f /opt/capacity-lab/obs/grafana/dashboards/connect-capacity.json \
      /opt/capacity-lab/obs/grafana/dashboards/connect-relative-usage.json
```

Check (Grafana drops a file-provisioned dashboard within about 10 s):

```bash
for d in connect-capacity connect-relative-usage; do
  for i in $(seq 30); do
    c=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:3000/api/dashboards/uid/$d)
    [ "$c" = 404 ] && break; sleep 2
  done; echo "$d HTTP $c"                                            # 404
done
```

## 3. Delete the apps

`deploy.py --delete` deletes every item in `out/deployed.json`. That also removes the
nightly-batch schedule. Once every item is gone, it removes the `workload` tag tree it created.
Items that are already gone (404) are skipped.

```bash
cd ~/capacity-report/apps
uv run --python /opt/python/3.12.11/bin/python3 deploy.py --delete
sudo rm -rf /srv/capacity-lab-telemetry       # shared TELEMETRY_DB directory
```

Check:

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
for i in json.load(open("out/deployed.json"))["items"]:
    print(i["app"], "GET ->", get(f"v1/content/{i['guid']}")[0])        # 404
_, tags = get("v1/tags")
print("workload tag category present:", any(t["name"] == "workload" and not t.get("parent_id") for t in tags))  # False
EOF
test ! -e /srv/capacity-lab-telemetry && echo "telemetry dir gone"
curl -s 127.0.0.1:9464/metrics | grep -c '^connect_content_rss_bytes'  # 0 (after the 30 s exporter cache)
```

## 4. Uninstall the attribution exporter

```bash
bash ~/capacity-report/exporter/uninstall.sh   # prints "uninstalled: connect-content-exporter"
```

It stops and disables the unit, then removes the unit file, `/opt/connect-content-exporter`
(with `.venv`), `/etc/connect-content-exporter` (the env file with the API key) and the
`connect-exporter` user and group. It refuses to run under WSL or without `/opt/rstudio-connect`
(exit 97).

Check:

```bash
systemctl cat connect-content-exporter.service >/dev/null 2>&1 && echo "unit still present" || echo "unit gone"
curl -s -o /dev/null -m 2 -w 'port 9464: %{http_code}\n' http://127.0.0.1:9464/metrics   # 000
id connect-exporter 2>&1 | tail -1                                                       # no such user
ls -d /opt/connect-content-exporter /etc/connect-content-exporter 2>&1                   # No such file or directory (x2)
```

## 5. Remove the Prometheus scrape job

Skip this if step 6 follows: `compose down -v` removes the config with the stack. If you keep
the stack, edit the file **in place**. Prometheus bind-mounts this single file, so a new inode
(from an editor or `sed -i`) is invisible to the container until it restarts.

```bash
F=/opt/capacity-lab/obs/prometheus.yml
stat -c %i "$F"                                # note the inode
sudo cp -p "$F" ~/prometheus.yml.bak
sudo python3 - "$F" <<'EOF'
import re, sys
p = sys.argv[1]; s = open(p).read()
new = re.sub(r"\n?(?:  # Per-content attribution exporter.*\n)?  - job_name: connect-content-exporter\n(?:    .*(?:\n|$))*", "", s)
if new != s:
    open(p, "w").write(new)   # truncate + write in place: same inode, so the bind mount sees it
print("removed" if new != s else "not present")
EOF
stat -c %i "$F"                                # same inode
(cd /opt/capacity-lab/obs && sudo docker compose exec -T prometheus promtool check config /etc/prometheus/prometheus.yml)
curl -s -X POST http://127.0.0.1:9090/-/reload
```

Check:

```bash
sleep 3; curl -s http://127.0.0.1:9090/api/v1/targets | jq -c '[.data.activeTargets[].labels.job] | unique'
#   ["connect","node","prometheus","tempo"]   (before: the same plus "connect-content-exporter")
```

## 6. Stop the observability stack and remove /opt/capacity-lab

`-v` deletes the four named volumes (Prometheus, Tempo, Loki and Grafana data, including any
annotations), and `--rmi all` deletes the six images.

```bash
cd /opt/capacity-lab/obs && sudo docker compose down -v --rmi all
cd ~ && sudo rm -rf /opt/capacity-lab
```

Check:

```bash
sudo docker ps -a --format '{{.Names}}' | grep '^capacity-lab' || echo "no lab containers"
sudo docker volume ls -q | grep '^capacity-lab_' || echo "no lab volumes"
ss -ltnH | awk '{print $4}' | grep -E ':(3000|3100|3200|4317|4318|4417|4418|9090|9097|9098|9100)$' || echo "no lab ports listening"
test ! -e /opt/capacity-lab && echo "/opt/capacity-lab gone"
```

Connect keeps trying to export to `127.0.0.1:4318` and logs export errors until step 7, or until
you remove the `[OTLPEndpoint "lab"]` section from its gcfg and restart it.

Docker itself stays installed. If `infra/20-observability.sh` installed it (it skips the
install when Docker is already present), remove it with
`sudo apt-get purge -y docker.io docker-compose-v2 && sudo rm -rf /var/lib/docker /var/lib/containerd`.

## 7. Uninstall Connect and the lab files (only when keeping the host)

This follows Posit's "Purging Posit Connect" procedure, plus what `infra/10-connect.sh` added. The
license was activated from a file, so deleting the `.lic` file releases it. For a license
**key**, run `sudo /opt/rstudio-connect/bin/license-manager deactivate` first.

```bash
sudo systemctl stop rstudio-connect
sudo rm -f /var/lib/rstudio-connect/*.lic
sudo apt-get purge -y rstudio-connect python-3.12.11
sudo rm -rf /var/log/rstudio/rstudio-connect /var/lib/rstudio-connect /etc/rstudio-connect
sudo rm -rf /opt/connect-tools                 # rsconnect-python tool venv
rm -f ~/.connect_api_key ~/prometheus.yml.bak
rm -rf ~/capacity-report                       # the repo copy, incl. apps/out, load/out, bundle/out
```

`10-connect.sh` installs uv to `/usr/local/bin` only when it is missing. If it did, also run
`sudo rm -f /usr/local/bin/uv /usr/local/bin/uvx; sudo rm -rf /root/.cache/uv; rm -rf ~/.cache/uv`.

Check:

```bash
dpkg -l rstudio-connect python-3.12.11 2>/dev/null | grep -E '^(ii|rc)' || echo "packages purged"
ls -d /opt/rstudio-connect /var/lib/rstudio-connect /etc/rstudio-connect /opt/python/3.12.11 \
      /opt/connect-tools ~/capacity-report ~/.connect_api_key 2>&1 | grep -v 'No such file' || echo "no lab paths left"
curl -s -o /dev/null -m 2 -w 'connect %{http_code}\n' http://127.0.0.1:3939/__ping__     # 000
id rstudio-connect 2>&1 | tail -1    # if the purge left the service user: sudo userdel rstudio-connect
```

## 8. Destroy the host

Destroy the VM with your provisioning tool. Then remove anything that lives outside the host:
DNS records, firewall or security-group rules for ports 3939 and 3000, and the stored copies of
the Connect admin API key and the Grafana admin password in your secret store.

Check: the provisioning tool lists the VM as destroyed, and SSH to `<host>` fails.

On the workstation, `bundle/out/`, `load/out/` and `reports/` stay. Scrub the first two with
`bundle/scrub_ids.py` ([bundle/README.md](bundle/README.md#scrub-workstation)), and run the checks in
[INTEGRATION.md step 9](INTEGRATION.md#9-reports-workstation) before
committing them, or delete them.

## Roll back a single step

"Tested" means the undo, its check and the redo were run on the lab (2026-12-09, Connect
2026.11.1). "Documented" means the commands were written from the code and not run. `api` is
the helper from step 0.

| INTEGRATION step | Undo | Check | Redo | Tested |
| --- | --- | --- | --- | --- |
| 1 Copy folder | `rm -rf ~/capacity-report` (delete the apps first, or keep `apps/out/deployed.json`) | `test ! -e ~/capacity-report` | INTEGRATION step 1 `rsync` | Tested |
| 2 Observability stack | TEARDOWN step 6 | TEARDOWN step 6 check | `bash ~/capacity-report/infra/20-observability.sh`, then steps 3 and 6 | Documented |
| 2 Connect | TEARDOWN step 7 (after steps 1-6) | TEARDOWN step 7 check | `bash ~/capacity-report/infra/10-connect.sh` (stage `/tmp/PCT.lic` first) | Documented |
| 2 `30-enable-content-otel.sh` | `api -f -X PATCH -H 'Content-Type: application/json' -d '{"otel_enabled": false}' "$CONNECT_SERVER/__api__/v1/content/<guid>"` | `GET /__api__/v1/content/<guid>` shows `otel_enabled: false` | `bash ~/capacity-report/infra/30-enable-content-otel.sh <guid>` | Documented |
| 3 Scrape job | TEARDOWN step 5 | TEARDOWN step 5 check, same inode | INTEGRATION step 3 `tee -a` block | Tested (add, add, remove, remove, add; repeats are no-ops) |
| 4 Exporter | `bash ~/capacity-report/exporter/uninstall.sh` | TEARDOWN step 4 check | INTEGRATION step 4 | Tested (uninstall twice, reinstall) |
| 5 Apps, all | TEARDOWN step 3 | TEARDOWN step 3 check | INTEGRATION step 5 (creates new GUIDs) | Tested (delete twice, redeploy) |
| 5 Apps, one | `deploy.py --delete --apps <name>` (keeps the `workload` category; deletes a child tag no content carries any more) | `GET /__api__/v1/content/<guid>` returns 404 | `deploy.py --apps <name> --env TELEMETRY_DB=/srv/capacity-lab-telemetry/telemetry.sqlite`, then rebuild `~/targets.json` | Tested with `--only resource-burner`; documented for the core apps |
| 6 Dashboard, capacity | `rm -f /opt/capacity-lab/obs/grafana/dashboards/connect-capacity.json` | `/api/dashboards/uid/connect-capacity` returns 404 in ~10 s | INTEGRATION step 6 `install` | Tested |
| 6 Dashboard, relative usage | `rm -f /opt/capacity-lab/obs/grafana/dashboards/connect-relative-usage.json` | `/api/dashboards/uid/connect-relative-usage` returns 404 in ~10 s | INTEGRATION step 6 `install` | Tested |
| 6a Keep-burn loop | TEARDOWN step 0a | TEARDOWN step 0a check | `fastapi-load-app` README Deploy step 6 | Tested (stop twice, then start) |
| 6a `fastapi-load-app` | TEARDOWN steps 0a and 0b | TEARDOWN step 0b check | `fastapi-load-app` README Deploy steps 1-6 (new GUID) | Tested (delete, second delete a no-op, redeploy) |
| 6a `resource-burner` | TEARDOWN step 0c | TEARDOWN step 0c check | `deploy.py --only resource-burner` (new GUID) | Tested (delete, redeploy) |
| 6b Native OTel cutover | `bash ~/capacity-report/infra/50-native-otel.sh --rollback [--steps c,b,a] [--only <app>]` (see [Undo the native OTel cutover](#undo-the-native-otel-cutover-integration-6b)) | `--rollback` reports each item back on its pre-cutover bundle; `native_coverage.py` shows `content_name`/`workload label missing` again | `bash ~/capacity-report/infra/50-native-otel.sh` (same GUIDs) | Collector apply, re-apply and rollback, and the auto-restore of a config that fails at runtime: tested on a throwaway collector. App cutover, re-run and rollback: tested on a throwaway app. The cutover ran on the lab; the rollback was not run on the lab items |
| 7 Load run | TEARDOWN step 1 | TEARDOWN step 1 check | INTEGRATION step 7 | Documented |
| 7 Annotations | `push_phase_annotations.py --grafana http://127.0.0.1:3000 --delete` | no `load-phase` annotations on the dashboard | `push_phase_annotations.py ... --replace` | Documented |
| 8 Bundle | `rm -rf ~/capacity-report/bundle/out` | `test ! -e ~/capacity-report/bundle/out` | INTEGRATION step 8 | Documented |
| 9 Reports | `rm -rf reports/` (workstation) | `test ! -e reports` | INTEGRATION step 9 | Documented |

The 6a rows were tested on the lab with helper scripts that make the same REST calls. The
keep-burn start and stop commands as written here were checked separately, against a stub HTTP
server: the header arrived, the key was in no process's argv, and the group kill left no
process behind.

After an app redeploy, the span history still carries the old GUIDs for the Prometheus retention
(7 days). See the known limits in INTEGRATION.md.

### Undo the native OTel cutover (INTEGRATION 6b)

The rollback reads `~/native-otel-state`, which the cutover's first run wrote. It re-deploys
each item's pre-cutover bundle to the same GUID, removes `CONTENT_NAME` and `WORKLOAD` from
items that did not have them before, and writes the pre-cutover `otelcol.yaml` back in place.
It recreates the collector last. It uses the cutover's guards: one item at a time,
`MemAvailable` at least 2560 MiB, and no `nightly-batch` render running.

```bash
bash ~/capacity-report/infra/50-native-otel.sh --rollback --dry-run    # what it would undo
bash ~/capacity-report/infra/50-native-otel.sh --rollback              # steps c, b, a
```

Check:

```bash
python3 ~/capacity-report/infra/native_coverage.py | tail -15    # content_name / workload label missing on the apps again
cmp /opt/capacity-lab/obs/otelcol.yaml ~/native-otel-state/otelcol.yaml.pre-native && echo "collector config restored"
```

The full teardown (steps 0-8) needs no rollback first. After it, or when you no longer want the
rollback, run `rm -rf ~/native-otel-state`.
