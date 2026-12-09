# 02 Host health check

- Model: `claude-opus-5-5` (requested `us.anthropic.claude-opus-5-5`, provider `bedrock`)
- Bundle window: 2026-12-09T18:36:45Z to 2026-12-09T19:03:46Z (`bundle/out/bundle.json`)
- Input: compact bundle view (series stats plus per-phase mean/max/n)
- Generated: 2026-12-09T19:34:57Z
- Stop reason: `end_turn`; tokens: input 440, output 10281, cache write 132239

> AI-generated analysis of lab telemetry. Check every figure against the named series.

---
# 02 Host health check

## Answer

**At the end of the window the host is healthy, but it has noticeably less memory headroom than when the window started.** In cooldown, CPU utilization is 3.4%, the job queue is empty, memory stall time is 0 and CPU stall time is at its 0.4% baseline. `MemAvailable` is 5.2 GB (31%), down from 10.7 GB in `sessions-1`.

Across the window, the host was **busy at several points and failed to serve demand once**:

- **The failure:** `lookup-svc` rejected 76 of 399 requests (19%) in `sessions-8-concurrent-search`. This is a per-process connection limit being hit while host CPU was at about 12%, not the host running out of resources.
- **The busy points:**
  - The page-cache/disk scenario drove disk to 97% busy and raised latency.
  - The memory-pressure incident pushed `MemAvailable` down to 825 MB (5%). There were no OOM kills, stall time stayed low and no worker restarted.
- **The lasting concern:** memory is not returned after load. Anonymous memory and the RSS of `search-svc` and `sandbox-dev` (both with unbounded in-process caches) end the window far above their idle levels. The host has **no swap**.

**Confidence: medium.** The phase statistics are thin (n = 3 one-minute points per phase), and several span-derived series lag phase boundaries because they use a 5-minute rate window.

## Evidence

| Statement | Kind | Source series and statistic |
| --- | --- | --- |
| CPU utilization is low except in two phases: `idle-0` mean 0.31 (max 0.49) and `page-cache-peak` mean 0.59 (max 0.87). All other phases are ≤ 0.13 mean. | Measured | `host_cpu_utilization_ratio` phase_stats (prometheus) |
| `nightly-batch` used about 2.0 cores and 2.885 GB in `idle-0` and `page-cache-peak`. | Measured | `content_cpu_cores[nightly-batch]` max 2.004; `content_rss_bytes[nightly-batch]` max 2.885 GB (exporter) |
| Connect reports `nightly-batch` at 29.7 MB and 0 CPU, which undercounts it by about 100x. | Measured | `content_reported_rss_bytes[nightly-batch]` max 29.7 MB; `connect_jobs` peak_memory_bytes 29.7 MB, peak_cpu_fraction 0 |
| Peak `node_load1` is 3.27 (p95 2.6) against 4 vCPU, in `page-cache-peak` (phase mean 2.44). | Measured | `host_load1` stats and phase_stats |
| CPU pressure stall time is low: at most 2.7% of time waiting, with a phase mean of 1.8% in `page-cache-peak`. | Measured | `host_cpu_psi_waiting_ratio` max 0.0274 |
| `iowait` reaches 1.45 cores at peak (0.90 mean) in `page-cache-peak`. | Measured | `host_cpu_cores_by_mode[mode=iowait]` |
| `MemAvailable` falls from 10.71 GB (`sessions-1`) to 8.05 GB (`sessions-8`), reaches a minimum of 0.825 GB (ratio 0.0498) in `memory-pressure-incident`, and ends at 5.2 GB. | Measured | `host_mem_available_bytes`, `host_mem_available_ratio` (prometheus) |
| Swap total is 0, swap in/out is 0 and the OOM kill counter is 0 throughout. | Measured | `host_swap_total_bytes`, `host_swap_in/out_pages_per_s`, `host_oom_kills_total`, `host_oom_kills_increase` |
| Memory stall time is at most 0.74% (in `page-cache-peak`) and 0.08% at most in `memory-pressure-incident`. | Measured | `host_mem_psi_stalled_ratio` max 0.00736 |
| Major faults are at most 39/s; phase means are 20/s in `page-cache-peak` and 4.2/s in `memory-pressure-incident`. | Measured | `host_major_faults_per_s` |
| Page cache (`Cached`) was already 7.55 GB at `idle-0`. In `page-cache-peak` it dipped to 4.31 GB (18:53) and refilled to 6.78 GB (18:54), a 5.26 GB phase mean. It never rose above its pre-phase 7.58 GB. From `memory-pressure-incident` onward it is about 0.8–0.9 GB. | Measured | `host_mem_cached_bytes` points and phase_stats, `host_mem_inactive_file_bytes` |
| Anonymous memory goes from 5.22 GB (`sessions-1`) to 15.05 GB at peak (incident) and is still 10.72 GB in cooldown. | Measured | `host_mem_anon_bytes` |
| `search-svc` RSS runs 0.29 → 0.34 → 0.57 → 1.0 → 2.1 → 2.85 → 4.47 (with `/hog`) → 3.41 → 3.67 GB. It rises in every phase except the `/hog` release after the incident. Its cache entry count rises in every phase (6 → 208, phase means). | Correlated (RSS rises in 7 of 8 phase-to-phase steps, the exception being the `/hog` release; cache entries rise in 8 of 8; compared by eye on phase means; n = 9 phases) | `content_rss_bytes[search-svc]` phase means (exporter); `tempo_resource_sample_cache_entries[search-svc]` phase means |
| `sandbox-dev` goes from 0.28 GB to 1.69 GB after `devtest-overlap` and does not release it. | Measured | `content_rss_bytes[sandbox-dev]` (exporter) |
| `geo-svc`'s cache plateaus at 839 MB from `sessions-4` onward. Its RSS returns to 1.04 GB after the `/hog` allocation. | Measured | `span_cache_size_bytes[geo-svc]`; `content_rss_bytes[geo-svc]` |
| Unattributed memory is about 1.4–1.5 GB baseline and reaches 5.2 GB during the incident (the standalone allocator). | Measured | `content_unattributed_rss_bytes` |
| Disk is at most 97% busy, with reads at most 131 MB/s, in `page-cache-peak`. It is 14% busy (mean) in the incident and ≤ 4% elsewhere. | Measured | `host_disk_io_busy_ratio`, `host_disk_read_bytes_per_s` |
| Network excluding loopback is at most about 1.2 KB/s. | Measured | `host_net_rx/tx_bytes_per_s` |
| The `run_fastapi_app` process count is 8 throughout, and the exporter shows 2 processes per app throughout. | Measured | `connect_process_count[process_tag=run_fastapi_app]`; `content_processes[*]` |
| No new `job_key` starts within the window for any always-on app. The four running job keys started between 18:33:21 and 18:33:59, before the window. `connect_jobs` also lists a second, older job key per always-on app (started 18:33:17–18:33:55, ended 19:23, after the window). Each app therefore had two live jobs for the whole window. That matches the 8 `run_fastapi_app` processes and the exporter's 2 processes per app, against `max_processes=1`. | Measured | `connect_jobs` start/end; `connect_process_count`; `content_processes[*]` |
| The older job of each pair is idle. Its mean CPU is at most 0.18% of a core. Its peak memory is 82–84 MB for `search-svc`, `geo-svc` and `sandbox-dev`, and 1.69 GB for `lookup-svc` (its own copy of the dataset). Each one ended exactly `idle_timeout` after it started. Together they hold about 1.9 GB (sum of Connect's per-job mean memory). | Measured (Connect-reported per-job figures) | `connect_jobs` `mean_cpu_fraction`, `peak_memory_bytes`, `mean_memory_bytes`, start / end |
| The older jobs are workers left over from deploy-time setup. Connect no longer routes to them and keeps them alive until `idle_timeout`. | Inferred. Confirm from Connect's job history or process list around 18:33, or by checking whether a redeploy again leaves two jobs per app. | `connect_jobs` as above |
| The worker pool has at most 1 of 8 busy (utilization 0.125). The default queue holds at most 1 item with age 0. Connect's in-flight HTTP gauge is 0 throughout. | Measured | `connect_worker_pool_busy`, `connect_worker_pool_utilization`, `connect_queue_items_*`, `connect_http_inflight_requests` |
| There are 76 capacity rejections in the window, all of type `python-fastapi`. | Measured | `connect_requests_rejected_since_window_start` last = 76 |
| `lookup-svc` had 76 rejected and 76 errors out of 399 requests in `sessions-8`. These are the same 76 requests (`ok` = 323 = 399 − 76). All other services and phases show 0 rejected and 0 errors. | Measured | `load_summary` |
| The client p95 latency of `geo-svc` was 676 ms and of `search-svc` 613 ms in `sessions-8`. In `page-cache-peak` it was 323–355 ms. In the other phases it was about 70–155 ms. | Measured | `load_summary` p95_ms |
| The elevated span p95 in `memory-pressure-incident` is largely carry-over from `page-cache-peak`. Raw spans and the client view show near-baseline latency in that phase. | Inferred (spanmetrics uses `rate(...[5m])`). Confirm by recomputing with a 1-minute window. | `span_search_request_p95_ms[lookup-svc]` incident mean 338 ms vs `tempo_search_request_ms_traceql[lookup-svc,p=0.95]` incident mean 65 ms vs `load_summary` `lookup-svc` p95 70.9 ms |
| `telemetry.write` p95 reaches about 240 ms in `page-cache-peak`, against roughly 20 ms baseline. It was already 153–215 ms in `sessions-8` (phase mean to max, `search-svc` and `geo-svc`), when the disk was at most 4% busy. Raw Tempo spans show the same shape: per-minute means of 30–49 ms in `sessions-8` and 60–63 ms in `page-cache-peak`, against 9–12 ms elsewhere. | Measured | `span_telemetry_write_p95_ms[*]` phase_stats; `tempo_telemetry_write_ms[*]` phase means (sample truncated) |
| Disk contention from the scenario file I/O slowed the SQLite telemetry writes and the search requests. | Inferred, partly supported. The highest raw `telemetry.write` values (phase max 152–161 ms) fall in `page-cache-peak`. But the rise starts in `sessions-8`, with the disk at most 4% busy, so burst concurrency also slows the writes. Would be confirmed by per-device await and queue depth (`node_disk_io_time_weighted_seconds_total`) aligned with span timestamps. | iowait, disk busy and telemetry.write series as above |

## Resource-by-resource status

| Resource | Status | Figure (source) |
| --- | --- | --- |
| CPU | **OK, with brief busy peaks** | Utilization median 6.7% and p95 70%. The peak of 0.92 occurred in `page-cache-peak`, where load1 reached 3.27 of 4. CPU stall time was at most 2.7% (`host_cpu_utilization_ratio`, `host_load1`, `host_cpu_psi_waiting_ratio`). |
| Memory | **Watch: headroom is shrinking and there is no swap** | `MemAvailable` minimum 0.825 GB (5%) in the incident; ends at 5.2 GB (31%) against 10.7 GB at start. 0 OOM kills. Memory stall time at most 0.74% (`host_mem_available_bytes`, `host_oom_kills_total`, `host_mem_psi_stalled_ratio`). |
| Disk | **OK, with one scenario-driven peak** | At most 97% busy and at most 131 MB/s read, in `page-cache-peak` only; ≤ 4% busy elsewhere (`host_disk_io_busy_ratio`). |
| Network | **Not a factor** | At most about 1.2 KB/s excluding loopback (`host_net_rx_bytes_per_s`). Application traffic most likely travels over loopback, so this series cannot measure it. |
| Connect workers | **OK, except for one connection cap** | 8 processes constant (2 per app against `max_processes=1`; the older job of each pair is idle, see `connect_jobs`), at most 1 of 8 pool workers busy, queue at most 1 item with age 0. However, 76 capacity rejections occurred (`connect_process_count`, `connect_worker_pool_busy`, `connect_requests_rejected_since_window_start`). |
| Application latency | **Degraded in two phases, recovered** | Client p95 was 613–676 ms (`search-svc`, `geo-svc`) in `sessions-8` and about 323–355 ms in `page-cache-peak`. It is about 100 ms elsewhere, and span p95 is about 98 ms in cooldown (`load_summary`, `span_search_request_p95_ms`). |

## Spikes and trends

- **CPU, about 2 cores in `idle-0`: spike.** The `nightly-batch` run (job `nightly-batch #1`, 18:36:27–18:38:18) accounts for it. CPU drops to about 4% in `sessions-1`.
- **CPU, disk and iowait in `page-cache-peak`: spike.** This combines the scenario file I/O with the second `nightly-batch` run (`nightly-batch #2`, 18:51:37–18:53:30). The two overlapping is coincidence. Disk busy falls to 14% (mean) in the next phase and to ≤ 3% (mean) from `devtest-overlap` on.
- **Latency in `sessions-8-concurrent-search`: spike tied to the bursts.**
  - `search.inflight` reaches 12 on `search-svc` (Tempo, sample truncated).
  - The uncached span p50 stays near 75–85 ms. Inferred: the p95 rise is queueing during the bursts of 12 simultaneous requests, not slower compute. Per-request queue time would confirm it.
  - Client p95 latency is back to 71–106 ms in `memory-pressure-incident`. `page-cache-peak`, in between, has its own rise (below).
- **Latency in `page-cache-peak`: spike.** The two latency series disagree on whether `memory-pressure-incident` was also affected:
  - The span-metrics p95 series stay high into `memory-pressure-incident`.
  - The client and TraceQL views show recovery in that phase.
  - Treat the carry-over as a rate-window artifact (Inferred, above).
- **Memory low point in `memory-pressure-incident`: spike, recovered without a kill.**
  - `MemAvailable` reached 5% and unattributed memory 5.2 GB (the standalone allocator).
  - `search-svc` (4.6 GB) and `geo-svc` (2.2 GB) were holding the `/hog` allocations.
  - `Cached` was about 0.9 GB (phase mean). The bundle does not show why it fell about 5 GB at the phase boundary. The run's scenario log does: the page-cache scenario removed its file at 18:54:46 (`Cached` = 1223 MiB after cleanup, `load/out/scenario-page-cache-peak.log`), so the drop was not reclaim under pressure. Almost all used memory was therefore anonymous (13.55 of 14.18 GB, phase means), which cannot be reclaimed without swap.
  - Stall time stayed under 0.1% and major faults at 4/s.
- **The page-cache phase did not show what it was designed to show.** At 1-minute resolution `Cached` never rose above its pre-phase 7.58 GB. It dipped to 4.31 GB during the write and refilled to 6.78 GB on the re-read (5.26 GB phase mean), while anonymous memory grew by about 2.2 GB (`search-svc` growth plus `nightly-batch`). Inferred: page cache was evicted to make room for anonymous memory, with only mild stalls (0.74% maximum). Per-file cache residency over time would confirm it.
- **Memory growth: a trend, still rising.**
  - Used memory (`host_mem_used_bytes`) rises 5.84 → 6.24 → 7.09 → 8.50 GB across the session phases. It is 11.35 GB in cooldown, with no load.
  - The main drivers are the RSS of `search-svc` (3.67 GB retained, from 0.29 GB at idle) and `sandbox-dev` (1.69 GB retained, from 0.30 GB). Both are in-process caches: resident anonymous memory that the kernel cannot reclaim. `geo-svc` adds about 0.7 GB (0.32 → 1.04 GB), at its bounded cache cap.
  - Cooldown does not release them. This is the one trend that does not recover.

## Reliability events

| Event | Count | Phase | Source |
| --- | --- | --- | --- |
| Capacity rejections (HTTP 503) on `lookup-svc` | 76 of 399 requests (19%) | `sessions-8-concurrent-search` | `load_summary` (`lookup-svc` rejected = 76; errors = 76 are the same requests); `connect_requests_rejected_since_window_start` = 76 |
| Rejections or errors on other services | 0 | all | `load_summary` |
| HTTP 500 from Connect | 0 in the window | none (the non-zero rate at window start is from before it) | `connect_http_requests_per_s[500]` is a 5-minute rate. It peaks at the first in-window sample (0.017/s, about 5 requests over the preceding 5 minutes) and falls to 0 by 18:39, so those requests finished before the window opened at 18:36:45. |
| Restarts of always-on apps | 0 | n/a | `connect_jobs` shows no new `job_key` in the window; process counts constant |
| OOM kills | 0 | all, including the incident | `host_oom_kills_total`, `host_oom_kills_increase` |
| `nightly-batch` runs | 2, both exit 0 | `idle-0`, `page-cache-peak` | `connect_jobs` |

Notes on the rejection and job data:

- **Rejection timing:** the cumulative Connect rejection counter reaches 54 within `sessions-8` and 76 by `page-cache-peak`. The load generator attributes all 76 to `sessions-8`. Inferred: the later increments are export and phase-boundary timing, not new rejections. The 503-rate series also stays non-zero into later phases for the same reason (5-minute window).
- **Cause of the rejections:** they coincide with `lookup-svc`'s `max_conns_per_process=4` and `max_processes=1` being exceeded by the bursts of 12. Host CPU was at a 12% mean and memory stall time near 0, so a resource shortage did not cause them.
- **Exit-137 series:** the `job_completions[..., job_exit_code=137, failure]` series belongs to an older GUID that is not in the inventory (`stale-5`) and is 0 throughout the window.

## Bottom line

**The host is busy at times, but it did not run out of resources for its load.**

**Busy:**
- Two `nightly-batch` runs each used about 2 of 4 cores.
- The disk scenario drove disk to 97% busy and raised p95 latency to about 350 ms.
- The memory incident took `MemAvailable` to 5%.

All of these recovered without OOM kills, swapping (none is configured), worker restarts or significant stall time.

**Not serving its load:**
- The only failure was 19% rejections on `lookup-svc` during the burst phase.
- At that moment the host had idle CPU and about 8 GB available. This is a configured concurrency ceiling (one process, 4 connections), not host exhaustion.

**The structural risk is memory, not CPU.**
- Unbounded in-process caches (`search-svc`, `sandbox-dev`) hold memory that the kernel cannot reclaim.
- That memory is retained after load, and there is no swap.
- **Projected.** It assumes the retained caches stay resident and the next event is the same size as this one. This incident took `MemAvailable` from 7.3 GB (18:54 point) to 0.82 GB, about 6.5 GB.
  - The next event would start from about 5.2 GB available instead of 10.7 GB. An event of that size would exhaust it, so an OOM kill becomes more likely.
  - Once the four idle older workers have exited (about 1.9 GB, `connect_jobs`, ended 19:23), it would start from about 7.1 GB and leave only about 0.6 GB.

Forecasting that risk is outside this report.

## Gaps and next telemetry

- **Phase resolution is thin.** Each phase has n = 3 one-minute points, and there is a single occurrence of each scenario. The low points and peaks are single readings; 15-second scrapes would resolve the 2-minute incident.
- **Span latency series use a 5-minute window.** This blurs the phase boundaries. Recompute with `[1m]`, or use the client-side `load_summary` per phase. Tempo search series are `sample_truncated` and show 0 spans in `sessions-1` through `sessions-4`, so the Tempo per-minute counts are not usable for those phases.
- **The in-flight HTTP gauge is 0 throughout.** Most likely it does not cover proxied content traffic. A per-content connection gauge, or the `job metrics connections` series at a higher sample rate, is needed to see how close each worker gets to `max_conns_per_process`.
- **Worker lifecycle and startup spans are missing.** Restarts are inferred only from `connect_jobs` and the process counts. Two oddities in that data:
  - The four ended `connect_jobs` entries are the older, idle job of each always-on app. Their end times (19:23) fall after the window because the bundle was exported at 19:30. Each is exactly `idle_timeout` after that job's start. The bundle cannot say why Connect ran two workers per app with `max_processes=1` (Inferred above).
  - The `lookup-svc` exporter RSS (3.42 GB, 2 processes) is double its span-reported RSS (1.71 GB). This is not a double count. `connect_jobs` has two live `lookup-svc` jobs with mean memory 1.73 GB and 1.69 GB (sum 3.42 GB). `content.resource.sample` arrives at 8 spans per minute (two processes at 15 s), each between 1.68 and 1.76 GB. Each process holds its own copy of the ~1.5 GB dataset. PSS from `/proc/<pid>/smaps_rollup` would still show whether any pages are shared.
- **Connect DB latency is missing.** `db.sql.latency` is listed in `missing`, so Connect's own database health cannot be assessed.
- **Disk latency is not measured.** Add per-device await and weighted I/O time to confirm the hypothesis that disk contention slowed `telemetry.write`.
- **No swap or OOM-killer configuration data.** The bundle has no OOM score data, so it cannot say which process would have been killed first had the incident gone further.

## Fact-check notes

I checked every figure against `bundle.json` (stats, plus phase_stats recomputed the way the compact bundle view does it), `load_summary`, `timeline.json` and the scenario logs. For timing questions I also checked the lab's raw Prometheus counters, which are outside the bundle. Changes:

- **HTTP 500 count was wrong.** The report said "about 1, in `idle-0`". There were 0 in the window. The series is a 5-minute rate that falls from its window-start peak to 0 by 18:39. The raw counter (PATCH requests) last moved at 18:34:15 and stays flat to 19:03:45.
- **`search-svc` RSS is not monotonic.** It falls once (4.47 → 3.41 GB) when `/hog` is released. The Correlated row now says 7 of 8 steps for RSS and 8 of 8 for cache entries.
- **`Cached` did rise within `page-cache-peak`.** It went from 4.31 GB to 6.78 GB, though never above its pre-phase 7.58 GB. "Evicted to make room for anonymous memory" is now labeled Inferred.
- **The page-cache drop at the incident boundary was misattributed.** The report credited it to the kernel giving up cache. It coincides with the scenario removing its file (scenario log). "Remaining headroom was anonymous" now reads "used memory was anonymous".
- **The `lookup-svc` "double count" hypothesis is refuted by the bundle.** There are two live `lookup-svc` jobs, each with about 1.7 GB.
  - Added rows: 8 processes = 2 per app against `max_processes=1`, the idle older jobs (about 1.9 GB), and why they end after the window.
  - Live check outside the bundle: at 19:24–19:25 the process count went 8 → 4, `lookup-svc` RSS 3.42 → 1.73 GB, and `MemAvailable` rose by about 1.9 GB.
- **telemetry.write.** Added that its p95 was already 153–215 ms in `sessions-8`, with the disk at most 4% busy, plus the raw Tempo means. The disk-contention hypothesis is now "partly supported".
- **Labels.**
  - Queueing and rejection-timing explanations are now Inferred. The raw rejection counter moves only once a minute, with the last +18 step at 18:52:15, which supports the timing explanation.
  - The OOM-risk statement is now a Projected with its assumptions, adjusted for the idle older workers.
- **Minor.**
  - The 76 `lookup-svc` errors are the same 76 rejected requests.
  - Cooldown CPU stall time is at its 0.4% baseline, not none.
  - Disk is ≤ 3% from `devtest-overlap` on.
  - Client p95 had recovered by `memory-pressure-incident`.
  - Added `geo-svc`'s +0.7 GB to the used-memory growth.
  - Confidence "medium-high" → "medium" (the allowed levels are high, medium and low).

Verified unchanged:

- CPU, load, PSI, iowait, MemAvailable / ratio, anon, used, swap and OOM, major faults, disk and network figures. The raw maxima are all inside `page-cache-peak`.
- The `nightly-batch` exporter-vs-Connect gap (2.885 GB / 2.0 cores vs 29.7 MB / 0).
- Rejections are read window-relative: 76 = `load_summary` = the raw counter going 39 → 115.
- Span latency carry-over figures (338 vs 65 vs 70.9 ms), the `geo-svc` 839 MB plateau, worker pool, queue and in-flight figures, and the job keys and times.

Cached RAM is not treated as unavailable, and the thin samples are stated.
