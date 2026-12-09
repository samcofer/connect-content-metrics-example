# bundle: evidence-bundle exporter

`export_bundle.py` exports one time window of lab telemetry into `out/bundle.json`, plus one CSV
per series under `out/csv/`. The reports are written from that bundle. Every series records its
source and the exact query behind it, so a report can cite the metric behind each claim.

| Source | What it pulls |
| --- | --- |
| Prometheus | The entries in `metrics.yaml`: query_range at a 15 s step, downsampled to 1 min. Names resolve through `candidates` (first hit wins). Connect series use `connect_selector` (default `service_name="posit-connect"`, the OTLP copy) and fall back to `connect_selector_fallback` if that returns nothing |
| Tempo | TraceQL search plus TraceQL metrics (needs `local-blocks`; skip with `--no-tempo-metrics`) |
| Connect REST API | Content inventory (names, tags) and per-job metrics. Needs `CONNECT_API_KEY` in the environment; without it this part is skipped and noted |
| Load generator | `timeline.json` sets the window (first phase start to last completed phase end). `summary.json` next to it is embedded as `load_summary` |

Entries that don't resolve or return no samples go under `missing` instead of failing the export.

## Deploy (export)

On the lab host after a load run, with `CONNECT_SERVER` and `CONNECT_API_KEY` exported:

```bash
cd ~/capacity-report/bundle
uv run --with httpx,pandas,pyyaml export_bundle.py \
  --prom http://127.0.0.1:9090 --tempo http://127.0.0.1:3200 --connect "$CONNECT_SERVER" \
  --timeline ../load/out/timeline.json --out out
```

Other windows: `--start/--end` (RFC3339 or epoch) or `--last 30m`. Override a `metrics.yaml`
default with `--set KEY=VALUE`, for example `--set win=3m`.

Then copy it to the workstation (INTEGRATION.md step 9) and [scrub it](#scrub-workstation):

```bash
rsync -a <host>:capacity-report/bundle/out/ bundle/out/
```

## Verify

- Exit code 0 and `"contract_errors": []` in the stdout summary (exit 1 on contract errors,
  2 if the window's end is not after its start).
- `missing` in `bundle.json`. Expected: `db.sql.latency` (absent on 2026.11.1), and
  `requests.rejected` if no rejection happened. Many `connect_*` entries saying the selector
  matched nothing means the OTLP copy is missing; re-run with `--connect-selector 'job="connect"'`.
- Missing `span_*` or `content_*` span-derived entries means the collector's `metrics/derived`
  pipeline is broken. The Tempo entries are a second, independent path to the same spans.
- Seven `connect_content_*` entries under `missing` means the exporter's scrape job is missing
  (INTEGRATION.md step 3).

```bash
python3 - <<'EOF'
import json
b = json.load(open("out/bundle.json"))
print("window:", b["window"], "series:", len(b["series"]))
for m in b["missing"]:
    print("missing:", m["metric"], "-", m["reason"])
EOF
```

## Scrub (workstation)

The committed `out/` and `../load/out/` are the export of the run the reports describe, with every
content GUID and job key replaced by the labels the reports use. A GUID in the content inventory
became the app name (`search-svc`). GUIDs of deleted earlier deploys became `stale-1` to `stale-5`,
and a deleted item with a name of its own kept it (`otel-smoke`). Job keys became `<app> #1` / `#2`
in start order. The CSV files were renamed to match. The one series for the synthetic test GUID
was dropped and is listed under `missing`. No value changed.

`scrub_ids.py` (standard library only) builds that mapping from a bundle's own inventory and
applies it in place. Run it on every new export right after the rsync, before the prompts run and
before `git add`:

```bash
python3 bundle/scrub_ids.py --bundle bundle/out --load load/out --forbid "$(ssh <host> hostname)"
```

- Expect exit 0 and `"leaks": []`. Exit 1 lists what is left: a GUID, a job key, an IPv4 address,
  an EC2 host name or instance id, or a `--forbid` string. Host names are not rewritten, so pass
  the lab host's name with `--forbid`.
- `--dry-run` prints the mapping and writes nothing. `--map-out FILE` saves it. The file holds the
  raw identifiers, so keep it outside the repo. A second run changes nothing.
- Scrub before the prompts run, so reports written from the bundle cannot quote a GUID or job
  key. The checks in INTEGRATION.md step 9 then grep the whole tree for GUID and job-key shapes.
- The labels follow the data. A new export can number `stale-N` and `#k` differently from the
  committed reports.

## Rollback

The export only writes files: `rm -rf ~/capacity-report/bundle/out`, then export again. Nothing
on the lab host changes.

## Teardown

`rm -rf ~/capacity-report/bundle/out` on the host. It also goes with the repo copy (TEARDOWN.md
step 7) or with the host. On the workstation, `bundle/out/` is committed only after
`scrub_ids.py`: a raw export carries the run's content GUIDs and job keys, and Prometheus promotes
`host.name` to a `host_name` label. Also run the scrub in INTEGRATION.md step 9 over `reports/`.
