# 09 The dev/test share of the host

- Model: `claude-opus-5-5` (requested `us.anthropic.claude-opus-5-5`, provider `bedrock`)
- Bundle window: 2026-12-09T18:36:45Z to 2026-12-09T19:03:46Z (`bundle/out/bundle.json`)
- Input: compact bundle view (series stats plus per-phase mean/max/n)
- Generated: 2026-12-09T19:38:19Z
- Stop reason: `end_turn`; tokens: input 393, output 9958, cache read 132239

> AI-generated analysis of lab telemetry. Check every figure against the named series.

---
# 09 The dev/test share of the host

## Answer

In this bundle, moving `sandbox-dev` off the host saves memory, not CPU.

- **Memory:** it frees about 0.27–0.30 GB of always-on RSS. After dev/test activity its RSS stayed at 1.69 GB through `cooldown`, about 1.4 GB above that baseline. Nearly all of the increase is its unbounded result cache, which grew from 0.11 to 1.51 GB and stayed resident.
- **CPU:** its use is negligible. The `devtest-overlap` mean is 0.085 cores, about 2% of the 4-vCPU host.
- **Processes:** it removes 2 of the 8 FastAPI worker processes.
- **Production during overlap:** no dev/test effect is measurable. Comparing `devtest-overlap` with `sessions-4`, which has the same production concurrency of 4 and no dev/test, span-side search p95 and telemetry-write p95 moved by at most about 3 ms. Client-side p95 moved by 0 to +9.6 ms. The `geo-svc` client p50 jumped from 23.9 to 88.4 ms, which tracks a lower cache-hit ratio (hypothesis, below). There were no rejections in either phase.
- **Memory-pressure incident:** moving it would not have prevented the incident. `sandbox-dev` was idle then (0.27 GB), and the pressure came from `/hog` and the external allocator.
- **What stays:** the duplicate unbounded-cache design goes with it to the new host. The much larger unbounded cache in production `search-svc` stays where it is.

Confidence: **high** for the measured values and the straight subtractions. **Medium-low** for the effect on production latency, because `sandbox-dev` load was light and the comparison is one phase against one phase.

## Evidence

| statement | kind | source series and statistic |
|---|---|---|
| `sandbox-dev` RSS was about 0.27–0.30 GB in every phase before overlap. It was 0.978 GB mean and 1.482 GB max in `devtest-overlap`, and 1.692 GB in `cooldown`. | Measured | `content_rss_bytes[content_name=sandbox-dev]` phase mean/max (exporter) |
| Connect's own numbers agree for `sandbox-dev` to within about 15%: 0.960 GB reported RSS, 1.111 GB job memory mean in overlap. | Measured | `content_reported_rss_bytes[sandbox-dev]`, `connect_job_memory_bytes[sandbox-dev]` (exporter, connect-api) |
| `sandbox-dev` CPU was about 0.004 cores outside overlap. In overlap it was 0.0845 cores mean and 0.0915 max. | Measured | `content_cpu_cores[sandbox-dev]` (exporter) |
| The `sandbox-dev` cache held 109 MB until overlap. It reached 751 MB mean and 1.258 GB max in overlap, and 1.510 GB in `cooldown`. | Measured | `span_cache_size_bytes[content_guid=sandbox-dev]` (prometheus, span-derived) |
| Cache entries peaked at 180. At 8 MB per result that is about 1.44 GB, consistent with the 1.51 GB cache size. | Measured | `tempo_resource_sample_cache_entries[sandbox-dev]` max (tempo), `settings.size_mb` |
| `sandbox-dev` has 2 processes in every phase. Connect runs 8 `run_fastapi_app` processes and a pool size of 8. | Measured | `content_processes[sandbox-dev]` (exporter); `connect_process_count[run_fastapi_app]`, `connect_worker_pool_size` (prometheus) |
| Host used memory in overlap was 10.37 GB mean and 11.11 GB max. MemAvailable was 6.18 GB mean (ratio 0.374). | Measured | `host_mem_used_bytes`, `host_mem_available_bytes`, `host_mem_available_ratio` (prometheus) |
| Host CPU in overlap was 0.0894 mean utilization, or 0.358 cores busy. | Measured | `host_cpu_utilization_ratio` × `host_cpu_count` (prometheus) |
| There was no memory stall in overlap and swap is not configured. Major faults were 1.53/s, down from 4.22/s in the incident and 20.1/s in `page-cache-peak`. | Measured | `host_mem_psi_stalled_ratio` = 0, `host_swap_total_bytes` = 0, `host_major_faults_per_s` phase means (prometheus) |
| The overlap major faults are residue of the preceding incident (re-faulting evicted file pages), not dev/test activity. | Inferred | Same series. Confirm with a run where overlap does not follow the incident. |
| Span-side production latency is essentially the same in `sessions-4` and `devtest-overlap`. Client p95 rose by 0 to 9.6 ms. Full figures are in the comparison table below. | Correlated (2 phases, about 140–150 requests per service per phase, direct comparison, no significance test) | `load_summary`; `span_search_request_p95_ms`, `span_telemetry_write_p95_ms` phase means |
| There were zero rejections in `sessions-4` and in overlap. Connect counted 76 capacity rejections in the window. The load generator counts exactly 76, all on `lookup-svc` in `sessions-8-concurrent-search`, and 0 in every other phase. | Measured | `connect_requests_rejected_since_window_start[rejection_type=python-fastapi]` (an increase since window start, not the lifetime counter): 0 through 18:48, then 13.5 / 36 / 54 in the `sessions-8` minutes, 71.5 at 18:52 and a 76 plateau from 18:53. `load_summary.rejected` gives the per-app and per-phase split; the Connect series is per application type, not per app. |
| The Connect series lags the clients by about one minute, so its 76 plateau first appears in a `page-cache-peak` minute. Every rejection happened inside `sessions-8`. | Measured | The per-request load log `load/out/requests.csv` (outside the bundle) has 76 rejected requests, all `lookup-svc`, from 18:48:51 to 18:51:36. Its cumulative count by minute is 10 / 34 / 58 / 76; Connect's points are 13.5 / 36 / 54 / 71.5 / 76 one minute later. |
| The `geo-svc` p50 jump from 23.9 to 88.4 ms is a cache-hit-mix effect, not interference from dev/test. | Inferred | `load_summary` hits: 75/140 = 54% in `sessions-4` against 66/146 = 45% in overlap; miss p50 is about 75 ms and hit p50 about 17 ms (`span_search_request_p50_ms_by_cache_hit`) |
| During the incident, MemAvailable was 2.37 GB mean. `sandbox-dev` held only 0.268 GB then. | Measured | `host_mem_available_bytes`, `content_rss_bytes[sandbox-dev]` for `memory-pressure-incident` |

## Measured footprint (sandbox-dev)

Shares are of host used memory (MemTotal − MemAvailable) and of busy CPU cores. Phase means are used unless stated otherwise.

| phase | RSS mean (max) | cache size mean | CPU cores mean | share of used memory | share of busy CPU | processes |
|---|---|---|---|---|---|---|
| idle-0 | 0.297 GB | 109 MB | 0.0048 | 4.1% (of 7.19 GB) | 0.4% (of 1.24 cores; `nightly-batch` was running) | 2 |
| sessions-1 / 2 / 4 | 0.279 GB | 109 MB | about 0.004 | 4.8% / 4.5% / 3.9% | 2.5% / 2.0% / 1.6% | 2 |
| sessions-8-concurrent-search | 0.279 GB | 109 MB | 0.0038 | 3.3% | 0.8% | 2 |
| page-cache-peak | 0.279 GB | 109 MB | 0.0038 | 2.6% | 0.2% | 2 |
| memory-pressure-incident | 0.268 GB | 109 MB | 0.0047 | 1.9% (of 14.18 GB) | 1.3% | 2 |
| **devtest-overlap** | **0.978 GB (1.482)** | **751 MB (max 1.258 GB)** | **0.0845 (max 0.0915)** | **9.4% mean; about 13% using max/max** | **23.6% of 0.358 cores; 2.1% of host capacity** | 2 |
| cooldown | 1.692 GB (retained) | 1.510 GB | 0.0043 | 14.9% (of 11.35 GB) | 2.6% | 2 |

Traffic in overlap was 214 requests with 47 hits (22%), p50 92 ms and p95 155.5 ms (`load_summary`). That fits the configured novel-query ratio of 0.7.

The most important line is `cooldown`. The memory cost does not end when dev/test activity ends. The unbounded cache keeps it resident until the worker restarts, and `min_processes=1` means no restart within the window.

## Host without sandbox-dev

| quantity | measured | without sandbox-dev | method |
|---|---|---|---|
| Used memory, overlap mean | 10.37 GB | about 9.39 GB | **subtraction** (−0.978 GB) |
| Used memory, overlap max | 11.11 GB | about 9.6 GB | **subtraction**, approximate (maxima may not coincide) |
| MemAvailable, overlap mean | 6.18 GB (37.4%) | about 7.16 GB (43%) | **subtraction** |
| MemAvailable, cooldown | 5.20 GB (31.4%) | about 6.89 GB (41.7%) | **subtraction** (+1.692 GB) |
| MemAvailable, other phases | for example 10.71 GB in `sessions-1` | +0.27–0.30 GB | **subtraction** |
| Incident MemAvailable | 2.37 GB mean, 0.825 GB window min | about 2.64 GB mean, about 1.09 GB (6.6%) min | **subtraction**; the incident still happens |
| Window peak used memory | 15.73 GB | about 15.46 GB | **subtraction** (−0.27 GB at incident time) |
| Busy CPU, overlap | 0.358 cores | about 0.27 cores (utilization about 0.068) | **subtraction** |
| Peak CPU utilization (`host_cpu_utilization_ratio` window max 0.917 at 18:53:00, in `page-cache-peak` while the second `nightly-batch` run was still active; the `idle-0` peak is 0.486) | 0.917 | unchanged (sandbox-dev at about 0.004 cores then) | **subtraction** |
| FastAPI processes and worker pool | 8 | 6 | **subtraction** |
| Page cache / cache pressure | Cached 0.81 GB, MemFree 5.49 GB, PSI 0 in overlap | no measurable change | **modeled** |
| Production latency during overlap | see next section | no measurable change | **modeled** from the phase comparison |

Notes on the modeled rows:

- **Page cache.** `sandbox-dev`'s cache is anonymous memory inside the worker, not OS page cache, so removing it does not "free page cache". Page cache was low in overlap (0.81 GB) because the incident had evicted it, not because dev/test crowded it out. With 5.49 GB still free, the kernel was not constrained. Extra headroom only matters under future pressure, as more room before page cache must be reclaimed. Sizing that would need a repeat of the incident with dev/test busy at the same time.
- **Production latency.** With no CPU or memory pressure to remove, there is no mechanism by which latency would improve at this dev/test intensity.

## Impact on production

The clean comparison is `sessions-4` (4 sessions per service, no dev/test) against `devtest-overlap` (4 sessions per service plus 6 `sandbox-dev` sessions). Neither phase contains a `nightly-batch` run: the jobs ran 18:36–18:38 and 18:51–18:53.

| service | sessions-4 p50 / p95 / max (ms) | devtest-overlap p50 / p95 / max (ms) | rejected | span p95 (`span_search_request_p95_ms`) | telemetry.write p95 |
|---|---|---|---|---|---|
| search-svc | 22.7 / 105.4 / 162.5 | 23.4 / 105.4 / 170.4 | 0 → 0 | 95.8 → 98.4 | 20.6 → 20.8 |
| geo-svc | 23.9 / 103.5 / 170.5 | 88.4 / 110.7 / 153.4 | 0 → 0 | 96.2 → 96.7 | 18.7 → 21.5 |
| lookup-svc | 64.2 / 81.5 / 107.5 | 64.6 / 91.1 / 108.2 | 0 → 0 | 97.5 → 97.5 | 22.3 → 22.6 |

Client figures are from `load_summary`. Span and telemetry-write figures are phase means in ms (prometheus).

Host CPU pressure-stall (PSI) waiting went from 0.0046 to 0.0057 (`host_cpu_psi_waiting_ratio`), and the busiest disk's busy ratio from 0.017 to 0.026 (`host_disk_io_busy_ratio`, max over devices). Both are phase means and both are trivial.

What the table shows:

- **Correlated (n = 1 phase each, about 140–150 requests per service, no test):** span p95 and telemetry-write p95 moved by 0–3 ms. Client tails moved more. Client p95 changed by 0, +7.2 and +9.6 ms, and client max by +7.9, −17.1 and +0.7 ms (search / geo / lookup). The span p95 series cannot resolve changes of that size. In these phases all three fall inside the 50–100 ms histogram bucket, and `lookup-svc` is pinned at exactly 97.5 ms, the linear interpolation 50 + 0.95 × 50 for that bucket.
- **Inferred:** the `geo-svc` p50 change comes from the hit ratio falling from 54% to 45%. That flips p50 from the hit mode (span-side about 17 ms; client 23.9 ms) to the miss mode (span-side about 75 ms; client 88.4 ms). To confirm, compare per-request latency split by `cache.hit` across the two phases. The phase means already show hit and miss latencies unchanged (hit p50 17.3 → 16.7 ms, miss p50 75.6 → 75.7 ms).
- **Confounds:** overlap directly follows the memory-pressure incident, with major faults of 1.53/s and a cold page cache, and the production caches were in a different warm state. The comparison therefore slightly favors `sessions-4`. Even so, no dev/test effect shows.
- **Rejections:** all rejections in the window (76) came from `lookup-svc` during the burst phase (`load_summary`), consistent with its connection limit of 4. Moving dev/test does not touch that.

## What would not go away

- **Unbounded result cache.** `sandbox-dev` is a copy of `search-svc` behavior, with a dict cache of about 8 MB results that is never evicted. On the new host it will grow the same way: 1.51 GB after one 3-minute busy phase, retained afterwards. The design flaw moves; it is not fixed.
- **Production `search-svc` cache stays.** It ended the window at 3.48 GB (`span_cache_size_bytes[search-svc]`), with RSS at 3.67 GB in `cooldown`. That is the dominant growth item on the production host and is about twice what the move frees.
- **Cache contents.** How much the two caches overlap by query key is **not measurable** here; there is no key-level telemetry. With a dev novel ratio of 0.7 and a dev hit ratio of 0.18–0.30 (`tempo_search_request_ms_cache_hit_ratio` and `span_cache_hit_ratio` overlap means for `sandbox-dev`; 0.22 in `load_summary`), most dev entries are probably distinct queries, but that is a hypothesis.
- **Fixed per-process baseline.** About 0.28 GB across two processes stays on whichever host runs `sandbox-dev`. The same is true of any per-app runtime or package footprint.
- **Static dataset.** No dev copy of `lookup-svc` exists in the bundle, so duplication of its roughly 1.5 GB static dataset is not shown. It would occur only if dev/test also hosts such an app.
- **Telemetry store.** Each host would hold its own SQLite telemetry store. Whether they share a file today is unknown.

**Projected.** Assumptions: production demand grows 2× (to 16 sessions per service) and `search-svc` cache growth continues to track distinct queries. Under those, the 0.3–1.7 GB the move frees is consumed by `search-svc` growth within a comparable busy period. `search-svc` RSS grew from 1.0 GB to 2.1 GB mean between `sessions-4` and `sessions-8` (`content_rss_bytes[search-svc]`; its cache, `span_cache_size_bytes[search-svc]`, grew from 0.80 to 1.79 GB). So the move buys headroom but does not change the production memory trajectory.

`nightly-batch` is tagged production and the bundle gives no indication it is dev/test, so it is out of scope here.

## Gaps and next telemetry

- **Data anomalies to resolve:**
  - Each FastAPI app has 2 processes and 2 `connect_jobs` entries, despite `max_processes=1`. One of the two `sandbox-dev` jobs is listed with an end time of 19:23:55, after the window ends. That is exactly its start plus `idle_timeout`, and every FastAPI app has one such job, with a mean memory of about 78 MB on the three apps other than `lookup-svc`.
  - The tempo `content.resource.sample` series for `sandbox-dev` appears to average both processes: the `cooldown` mean of 846 MB is about (1619 + 72) / 2. This document uses the exporter numbers instead.
- **Stale series:** stale GUIDs (`stale-1` for sandbox-dev and others) appear only early in the window. They look like a prior deployment and were ignored.
- **One light overlap phase:** a single 3-minute overlap at 6 dev sessions cannot show interference under heavier dev/test. Needed:
  - repeated `sessions-4` and overlap phases (several each) for a real statistical test;
  - an overlap run at `sessions-8` with bursts;
  - an overlap run during `memory-pressure-incident`, to see whether dev cache growth tips the host into OOM or stalls.
- **Duplication:** emit hashed query keys, or a cache-key overlap metric, to measure how much `sandbox-dev` and `search-svc` cache the same results.
- **Page-cache effect:** measuring it would need a run where the page cache refills during overlap, with `Inactive_file` / `Active_file` refault rates (`node_vmstat_workingset_refault*`) collected.
- **Retention:** the duration of retention (1.69 GB here) is unknown. Worker restart and lifecycle spans (`tempo_worker_lifecycle`, missing) or a longer window would show when `sandbox-dev` memory is actually released.

## Fact-check notes

I checked every figure against `bundle.json`, using per-phase mean/max over the 1-minute points with the same method as the compact bundle view, and against the load `summary.json` and `timeline.json`. The sandbox-dev phase table, the shares of host memory and CPU, the counterfactual subtractions, the client and span comparison table, the cache size and entry counts, the process and pool counts and the `nightly-batch` timings all reproduce. Changes:

- **Answer, memory:** "frees up to about 1.5–1.7 GB more" was wrong. 1.69 GB is the total `cooldown` RSS (`content_rss_bytes[sandbox-dev]`), not the extra. The increase over the 0.28 GB baseline is about 1.41 GB, and the cache grew 0.109 → 1.510 GB (`span_cache_size_bytes[sandbox-dev]`).
- **Answer and the "What the table shows" bullet, latency:** "latency moved by at most a few ms" and "tails moved by 0–3 ms, the exception is `lookup-svc`" were wrong for client-side figures. `geo-svc` client p95 also rose (+7.2 ms) and its p50 rose by 64.5 ms. The bullets now separate span-side figures (0–3 ms) from client-side ones, per `load_summary`.
- **`lookup-svc` span p95:** "sits on a histogram bucket bound" was imprecise. 97.5 ms is the interpolated value inside the 50–100 ms bucket. The bucket bounds (5/10/25/50/100/250 ms …) were checked against the lab Prometheus `le` label values, which are not in the bundle.
- **Peak CPU attribution:** the window max of 0.917 is at 18:53:00, in `page-cache-peak` (checked against the 15 s Prometheus series; the bundle's 1-minute points peak at 0.8705 at 18:53). It is not in `idle-0`, whose peak is 0.486.
- **Rejection timing:** "76 from that phase on" was inaccurate. Connect's increase-since-start series shows 54 by the last `sessions-8` minute and reaches 76 at 18:53, in `page-cache-peak`. The per-request load log puts all 76 inside `sessions-8` (18:48:51–18:51:36), so the series lags by about one minute. The per-app split comes from `load_summary`; the Connect series is per application type.
- **Labeling:** "major faults are residue of the incident" was tagged Measured and is now a separate Inferred row. Series names were added for the CPU PSI and disk figures, the dev hit-ratio range and the `search-svc` growth figure in the forecast.
- **Additions:** Connect-vs-exporter "agree" is qualified to "within about 15%" (1.111 vs 0.978 GB). The pre-overlap RSS range is now 0.27–0.30 GB (the incident mean was 0.268). The job-end anomaly note now states that the late end time equals start + `idle_timeout` and that every FastAPI app has one such job.
