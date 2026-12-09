# load: phased load generator and incident scenarios

| File | What it is |
| --- | --- |
| `loadgen.py` | Drives the four FastAPI apps through 9 fixed phases and records what happened: `idle-0`, `sessions-1`, `sessions-2`, `sessions-4`, `sessions-8-concurrent-search`, `page-cache-peak`, `memory-pressure-incident`, `devtest-overlap`, `cooldown`. Each session loops `GET /search` and then thinks for 2-8 s, with a mix of popular (cache-hit) and novel (cache-miss) queries. `sandbox-dev` only gets traffic in `devtest-overlap` |
| `scenarios/page_cache_peak.sh` | Writes and re-reads an 8 GiB file in `/var/tmp`, so page cache climbs while MemAvailable stays high. The file is deleted on exit |
| `scenarios/memory_pressure.sh` | `/hog` on search-svc (1500 MiB) and geo-svc (1000 MiB), then a standalone allocator (`oom_score_adj=1000`) down to MemAvailable of about 6%, a hold, and a release |
| `stub_svc.py` | Offline stand-in for the apps, for testing `loadgen.py` without Connect |

**Lab host only.** The scenario scripts refuse to run under WSL or without `/opt/rstudio-connect`
(exit 97). `loadgen.py` runs them only with `--run-scenarios`, as subprocesses on the host it
runs on.

Outputs in `--out` (default `load/out/`): `timeline.json` (the contract the bundle exporter
and the phase annotations read), `requests.csv`, `stats.csv`, `summary.json` and `scenario-<phase>.log`.
The committed `load/out/` is the run the reports describe, scrubbed with `../bundle/scrub_ids.py`
(labels are app names, `stale-N` and `<app> #k`; see
[../bundle/README.md](../bundle/README.md#scrub-workstation)). `requests.csv` is not committed.

## Deploy (run)

On the lab host, after the apps are deployed (`apps/out/deployed.json` exists):

```bash
export CONNECT_SERVER=http://127.0.0.1:3939 CONNECT_API_KEY="$(cat ~/.connect_api_key)"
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

# Smoke test, about 20 s: expect status 200 for all 4 services.
cd ~/capacity-report/load
rm -rf /tmp/load-smoke
uv run --with httpx python loadgen.py --targets ~/targets.json --phase-seconds 10 \
  --phases sessions-1,devtest-overlap --out /tmp/load-smoke
cut -d, -f3,9 /tmp/load-smoke/requests.csv | sort | uniq -c

# Full run, detached so an SSH drop can't kill it before the scenario cleanup.
pgrep -af '[l]oadgen.py --targets' && echo "ALREADY RUNNING: do not start a second run"
rm -rf ~/capacity-report/load/out
setsid nohup uv run --with httpx python loadgen.py --targets ~/targets.json \
  --phase-seconds 180 --run-scenarios > ~/loadgen.log 2>&1 < /dev/null &
```

The targets file lives outside the repo copy, so content GUIDs never land in a folder that gets
synced or committed. `--phase-seconds 180` takes 27 min; 120 takes 18. Requests carry
`Authorization: Key $CONNECT_API_KEY`.

Offline test without Connect, from `load/`, on any machine. Without `--run-scenarios` no
scenario runs. The stub returns 503 above `MAX_INFLIGHT`, like Connect does. Services missing
from `--targets` are skipped.

```bash
MAX_INFLIGHT=4 uv run --with fastapi --with uvicorn uvicorn stub_svc:app --port 18103 &
sleep 5
uv run --with httpx python loadgen.py --targets '{"lookup-svc": "http://127.0.0.1:18103/"}' \
  --phase-seconds 5 --phases sessions-8-concurrent-search --out /tmp/load-stub
pkill -f '[u]vicorn stub_svc:app'; rm -rf /tmp/load-stub
```

## Verify

```bash
tail -n 20 ~/loadgen.log
python3 - <<'EOF'
import json, os, subprocess
o = os.path.expanduser("~/capacity-report/load/out")
ph = json.load(open(f"{o}/timeline.json"))["phases"]
run = subprocess.run(["pgrep", "-f", "[l]oadgen.py --targets"], capture_output=True).returncode == 0
print(f"phases={len(ph)} ended={sum(1 for p in ph if p.get('end'))} last={ph[-1]['name']} "
      f"running={run} summary={os.path.exists(o + '/summary.json')}")
EOF
#   finished: phases=9 ended=9 running=False summary=True
ls ~/capacity-report/load/out/          # timeline.json requests.csv stats.csv summary.json scenario-*.log
grep -h -E 'after-cleanup|released|done' ~/capacity-report/load/out/scenario-*.log   # each scenario cleaned up
```

On the lab, every service answered `GET /stats` with 200 during `idle-0`. Over-limit requests to
`lookup-svc` come back as HTTP 503 (`rejected=true` in `requests.csv`).

## Rollback (stop a run)

Documented, not run on the lab. A graceful stop closes the current phase, SIGTERMs the scenario
(whose EXIT trap deletes the page-cache file and kills the allocator) and writes all outputs.
The rest cleans up after a hard kill.

```bash
pkill -TERM -f '[l]oadgen.py --targets' && sleep 15
pkill -KILL -f '[l]oadgen.py --targets'
pkill -TERM -f '[l]oad/scenarios/(page_cache_peak|memory_pressure)\.sh'; sleep 3
pkill -KILL -f '[l]oad/scenarios/(page_cache_peak|memory_pressure)\.sh'
pkill -TERM -f '^python3 - [0-9.]+ [0-9.]+ [0-9.]+$'   # memory_pressure allocator, orphaned if its script was KILLed
rm -f /var/tmp/page-cache-peak.*
```

Check:

```bash
pgrep -af '[l]oadgen.py|[l]oad/scenarios/|^python3 - [0-9.]+ [0-9.]+ [0-9.]+$' || echo "no load processes left"
ls /var/tmp/page-cache-peak.* 2>/dev/null || echo "no page-cache file left"
grep MemAvailable /proc/meminfo
```

`/hog` memory is held inside the content processes on a timer (at most about 160 s), and is
released on schedule even if the client is gone. To free it at once, restart the content item.

## Teardown

[TEARDOWN.md step 1](../TEARDOWN.md#1-stop-the-load-and-clean-up-the-scenarios), then
`rm -rf /tmp/load-smoke ~/targets.json ~/loadgen.log` and, once you have copied it off,
`~/capacity-report/load/out`. On the workstation, `load/out/` is committed only after the
[scrub](../bundle/README.md#scrub-workstation), because it can carry host names and content GUIDs.
`requests.csv` stays git-ignored.
