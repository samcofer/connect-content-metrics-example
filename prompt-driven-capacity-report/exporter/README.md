# Content attribution exporter

`content_exporter.py` is a small Prometheus exporter that answers the question Connect's
built-in metrics can't: **which content item is using how much CPU and memory on this host
right now, including renders.** It is the always-on, Prometheus-shaped version of
[`../../content-monitor/collector.py`](../../content-monitor/collector.py) (same `/proc`
technique, copied so this file is self-contained).

Every `POLL_SECONDS` (default 5) it:

1. Calls Connect's process map with an **administrator** API key:
   `GET /__api__/metrics/procs` (internal, unversioned). If that returns 404 it switches to
   the documented replacement added in Connect 2026.11.0, `GET /__api__/v1/system/processes`.
   Both were verified live on Connect 2026.11.1, and the exporter normalizes either shape.
2. Walks each reported PID's process **subtree** using world-readable `/proc/<pid>/stat`:
   `utime+stime` jiffie deltas between polls give CPU cores, and RSS pages give bytes. The
   subtree is what catches a render's kernel/child process, which Connect's own number
   misses. PIDs are tracked by `(pid, starttime)`, so a recycled PID is never diffed against
   a dead process, and a child born since the last poll is credited with all of its CPU.
3. Joins content metadata (`GET /__api__/v1/content/{guid}?include=tags` plus
   `GET /__api__/v1/tags` to resolve tag parents, cached for `CONTENT_CACHE_SECONDS`) to
   fill the `workload` label. The label comes from the child tag under a tag category named
   `workload` (for example `workload > production`, `workload > dev-test`). A flat tag literally
   named `workload: dev-test` also works.
4. Serves the latest snapshot on `:9464/metrics`.

## Metrics

Label set `{content_guid, content_name, job_type, workload}` unless noted. `job_type` is
Connect's job tag (for example `run_fastapi_app`, `run_python_api`, or a render type).

| Metric | Meaning |
| --- | --- |
| `connect_content_rss_bytes` | Measured: sum of RSS over the content's `/proc` subtree |
| `connect_content_cpu_cores` | Measured: CPU cores used by the subtree over the last poll interval |
| `connect_content_processes` | Measured: OS processes in the subtree |
| `connect_content_reported_rss_bytes` | Connect's own number (process map `ram`) |
| `connect_content_reported_cpu` | Connect's own number (process map `cpu_current`, fraction of one CPU) |
| `connect_content_unattributed_rss_bytes` | Host level, no labels: `(MemTotal - MemAvailable) - sum(connect_content_rss_bytes)`, floored at 0 |
| `connect_content_workers` | Extra: Connect-reported processes for the content (rows in the process map) |
| `connect_content_host_used_bytes` | Extra: `MemTotal - MemAvailable`, so the unattributed figure can be audited |
| `connect_content_exporter_up` | Extra: 1 if the last process-map call succeeded |
| `connect_content_exporter_skipped_processes{reason}` | Extra: reported processes not measured here: `offhost_no_pid`, `other_host`, `pid_not_found` |
| `connect_content_exporter_last_poll_timestamp_seconds`, `connect_content_exporter_poll_errors_total` | Extra: exporter health |

Read the measured and reported series side by side. For interactive content they should
roughly agree. For renders, the measured value is the real one.

Caveats:

- **Measured series exist only for processes on this host.** Off-host or Kubernetes
  execution reports `pid` 0 or null (or another node's hostname). Those rows get the
  `reported_*` and `workers` series only, and are counted in `skipped_processes`.
- RSS double-counts pages shared between processes (for example forked workers), so the
  attributed sum can slightly overstate memory. `unattributed` is floored at 0 for that reason.
- `MemAvailable` counts reclaimable page cache as available, so a page-cache spike shows
  up in node_exporter's cache series, not in `unattributed`.
- `cpu_cores` is omitted on the first poll after start (no baseline yet).
- `/__api__/metrics/procs` is internal. Pin `PROCS_ENDPOINT=v1` on 2026.11+ if you want
  only the documented API.

## Configuration (environment)

| Variable | Default | |
| --- | --- | --- |
| `CONNECT_SERVER` | `http://127.0.0.1:3939` | Connect base URL (local listener) |
| `CONNECT_API_KEY` | (required) | Administrator API key |
| `CONNECT_VERIFY` | `true` | TLS verification |
| `POLL_SECONDS` | `5` | Poll interval |
| `EXPORTER_ADDR` / `EXPORTER_PORT` | `127.0.0.1` / `9464` | Listen address |
| `PROCS_ENDPOINT` | `auto` | `auto`, `legacy` (`/__api__/metrics/procs`) or `v1` (`/__api__/v1/system/processes`) |
| `WORKLOAD_TAG_CATEGORY` | `workload` | Tag category whose child tag becomes `workload` |
| `WORKLOAD_DEFAULT` | `untagged` | `workload` when no such tag exists |
| `CONTENT_CACHE_SECONDS` | `300` | Content and tag metadata cache TTL |
| `HOSTNAME_CHECK` / `CONNECT_NODE_HOSTNAME` | `true` / local hostname | Skip `/proc` walks for rows reported by a different node |
| `LOG_LEVEL` | `INFO` | |

## Run it ad hoc

```bash
uv venv .venv && uv pip install --python .venv/bin/python -r requirements.txt
CONNECT_SERVER=http://localhost:3939 CONNECT_API_KEY=... .venv/bin/python content_exporter.py
curl -s localhost:9464/metrics | grep ^connect_content
# or one-shot: two polls one interval apart, print the exposition, exit
CONNECT_API_KEY=... .venv/bin/python content_exporter.py --once
```

## Deploy (systemd service)

The service runs as a dedicated unprivileged user. It needs no root and no membership in
Connect's groups, because `/proc/<pid>/stat` and `/proc/meminfo` are world-readable. That
stops being true if `/proc` is mounted with `hidepid=`, or if you add `ProtectProc=invisible`
or `ProcSubset=pid` to the unit.

On the Connect host, from this directory, with `CONNECT_SERVER` and an administrator
`CONNECT_API_KEY` exported (on the lab: `http://127.0.0.1:3939` and `~/.connect_api_key`):

```bash
id -u connect-exporter >/dev/null 2>&1 || \
  sudo useradd --system --no-create-home --shell /usr/sbin/nologin connect-exporter
sudo install -d -m 0755 /opt/connect-content-exporter
sudo install -m 0644 content_exporter.py requirements.txt README.md /opt/connect-content-exporter/
# Pin a system interpreter: a uv-managed Python lives under /root, which ProtectHome=yes hides
# from the service (it would fail to start). The lab used /opt/python/3.12.11/bin/python3;
# /usr/bin/python3 works too.
sudo uv venv --python /opt/python/3.12.11/bin/python3 /opt/connect-content-exporter/.venv
sudo uv pip install --python /opt/connect-content-exporter/.venv/bin/python \
  -r /opt/connect-content-exporter/requirements.txt

# Env file, root-only. The key goes through stdin, never argv.
sudo install -d -m 0700 -o root -g root /etc/connect-content-exporter
sudo install -m 0600 -o root -g root /dev/null /etc/connect-content-exporter/exporter.env
{ grep -vE '^(CONNECT_SERVER|CONNECT_API_KEY)=' exporter.env.example
  printf 'CONNECT_SERVER=%s\nCONNECT_API_KEY=%s\nHOSTNAME_CHECK=true\nCONTENT_CACHE_SECONDS=30\n' \
    "$CONNECT_SERVER" "$CONNECT_API_KEY"
} | sudo tee /etc/connect-content-exporter/exporter.env >/dev/null

sudo install -m 0644 connect-content-exporter.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now connect-content-exporter
sudo systemctl restart connect-content-exporter    # so a re-run picks up a changed env file
```

- systemd reads `EnvironmentFile=` as root before it drops privileges, so root:root 0600 (used
  on the lab) works. The `root:connect-exporter 0640` noted in the unit file and
  `exporter.env.example` works too.
- `CONTENT_CACHE_SECONDS=30` makes tag changes show up in the `workload` label within 30 s
  (default 300). `HOSTNAME_CHECK=true` is the default and is fine on a single host.

Prometheus scrape job (same host). The lab's `../infra/obs/prometheus.yml` already contains it.
To add it to a running lab stack, see INTEGRATION.md step 3 (append in place):

```yaml
- job_name: connect-content-exporter
  scrape_interval: 5s
  static_configs:
    - targets: ["127.0.0.1:9464"]
```

## Verify

```bash
systemctl is-active connect-content-exporter                                  # active
sudo stat -c '%U:%G %a' /etc/connect-content-exporter/exporter.env            # root:root 600
curl -s 127.0.0.1:9464/metrics | grep -E '^connect_content_(exporter_up|exporter_skipped_processes|unattributed)'
#   connect_content_exporter_up 1
#   connect_content_exporter_skipped_processes{reason="..."} 0 for offhost_no_pid, other_host, pid_not_found
curl -s 127.0.0.1:9464/metrics | grep '^connect_content_rss_bytes'            # one series per running content item
curl -s --data-urlencode 'query=up{job="connect-content-exporter"}' \
  http://127.0.0.1:9090/api/v1/query | jq -c '.data.result[].value'           # [.., "1"]
```

If `skipped_processes{reason="pid_not_found"}` is above 0, the service cannot see the content
PIDs (`hidepid=` or a hardening option). If `other_host` is above 0 on a single host, set
`CONNECT_NODE_HOSTNAME` to the name Connect reports.

## Rollback

Uninstall, then reinstall with the Deploy block above. Both were tested on the lab: the
uninstall ran twice and returned rc 0 with `uninstalled` both times, and the reinstall came
back with `up=1`.

```bash
bash uninstall.sh     # or: bash ~/capacity-report/exporter/uninstall.sh
```

`uninstall.sh` stops and disables the unit, then removes the unit file,
`/opt/connect-content-exporter` (with `.venv`), `/etc/connect-content-exporter` and the
`connect-exporter` user and group. It reports anything left, and exits non-zero if something
is. It refuses to run under WSL or on a host without `/opt/rstudio-connect` (exit 97; set
`LAB_VM=1` to override on a non-Connect test host). It does not touch the Prometheus scrape job.

Check:

```bash
systemctl cat connect-content-exporter.service >/dev/null 2>&1 && echo "unit still present" || echo "unit gone"
curl -s -o /dev/null -m 2 -w 'port 9464: %{http_code}\n' http://127.0.0.1:9464/metrics   # 000
id connect-exporter 2>&1 | tail -1                                                       # no such user
```

## Teardown

Run `uninstall.sh` as above, then remove the scrape job
([TEARDOWN.md](../TEARDOWN.md) steps 4 and 5). Between the two steps the target reports
`up=0`. Removing the job drops the target, and Prometheus marks its `connect_content_*` series
stale. The history stays until the retention expires.

## Tests

```bash
uv run --no-project --with-requirements requirements.txt --with pytest pytest -q tests
```

The `/proc` tests read live processes on the test machine. They spawn their own children
(CPU burn, memory hold, a nested `sh`) and check the subtree walk, the CPU deltas (about 1.0
core for a busy child, including a child born after the baseline poll) and the RSS
accounting. The join tests feed both process-map shapes, including off-host `pid` 0 or
null, PIDs not on the host, and rows from another node, and check that the exporter skips
them rather than crashing.
