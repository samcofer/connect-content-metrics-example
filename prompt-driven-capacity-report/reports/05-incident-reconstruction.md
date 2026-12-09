# 05 Incident window reconstruction

- Model: `claude-opus-5-5` (requested `us.anthropic.claude-opus-5-5`, provider `bedrock`)
- Bundle window: 2026-12-09T18:36:45Z to 2026-12-09T19:03:46Z (`bundle/out/bundle.json`)
- Input: compact bundle view (series stats plus per-phase mean/max/n)
- Generated: 2026-12-09T19:38:09Z
- Stop reason: `end_turn`; tokens: input 471, output 16363, cache read 132239

> AI-generated analysis of lab telemetry. Check every figure against the named series.

---
# 05 Incident diagnosis: 2026-12-09T18:54:45Z – 18:57:45Z (`memory-pressure-incident`)

## 1. Answer

Host memory was driven close to exhaustion by deliberate allocations, and the host absorbed it without user-visible damage. At the trough, `MemAvailable` reached 0.82 GB, about 5% of 16.55 GB (raw 15 s minimum; the lowest 1-minute mean is 0.88 GB at 18:56). The allocations were:

- `/hog` inside `search-svc` (about 1.4 GB) and `geo-svc` (about 0.9–1.0 GB);
- a standalone allocator outside Connect (unattributed memory up about 2.5 GB on average, about 3.7 GB at peak).

These sat on a high, non-reclaimable floor: `search-svc`'s unbounded cache (2.6–2.95 GB) and `lookup-svc`'s fixed dataset (3.4 GB across two `job_key`s of about 1.7 GB each). The kernel paid for it by reclaiming roughly 4.4 GB of page cache (phase means; about 5.9 GB between the 18:54 and 18:56 points). There was no swap (none is configured), no OOM kill, memory PSI stayed ≤ 0.09%, and there were no restarts, rejections or errors. Client-side p50/p95 latency during the window was at or below the preceding phase. The exception is a single slow `search-svc` request: its client max of 923 ms is the highest `search-svc` max of the run.

Apparent elevations in span-derived latency and rejection series inside the window are mostly 5-minute rate-window carry-over from the I/O-heavy `page-cache-peak` and burst phases, not incident effects.

**Where the problem sat:** host capacity pressure induced by deliberate allocations (two Connect apps plus one non-Connect process), amplified by a large resident baseline. It is not the side-write path and not network.

**Confidence:** high on mechanism and impact. High on 1-minute ordering, which the bundle's 1-minute points confirm (ramp 18:55, trough 18:56, recovery 18:57). Medium on anything finer, such as the exact time below 8%, because raw 15 s samples are not exported. This is a single occurrence (n = 1 incident).

## 2. Evidence

| Statement | Kind | Source series and statistic |
|---|---|---|
| `MemAvailable` fell from a before-mean of 5.91 GB to 2.37 GB (max 4.28 GB); window min 0.825 GB (ratio 0.0498), a raw 15 s sample | Measured | `host_mem_available_bytes` phase means; `host_mem_available_ratio` min (prometheus) |
| The trough is inside the incident phase. The 1-minute points are 18:54 7.32 GB, 18:55 1.95 GB (11.8%), 18:56 0.88 GB (5.3%), 18:57 4.28 GB (25.9%) and 18:58 6.83 GB. No point in any other phase is below 5.1 GB | Measured | `host_mem_available_bytes`, `host_mem_available_ratio` 1-minute points |
| Used memory during: mean 14.18 GB, max 15.67 GB | Measured | `host_mem_used_bytes` (prometheus) |
| Page cache reclaimed: `Cached` 5.26 → 0.88 GB; `Inactive_file` 4.85 → 0.78 GB; `SReclaimable` 260 → 202 MB (means, before → during) | Measured | `host_mem_cached_bytes`, `host_mem_inactive_file_bytes`, `host_mem_sreclaimable_bytes` |
| Anonymous memory 10.04 → 13.55 GB mean, max 15.05 GB | Measured | `host_mem_anon_bytes` |
| No swap configured; no swap I/O | Measured | `host_swap_total_bytes` = 0; `host_swap_in/out_pages_per_s` = 0 |
| OOM kills = 0 in every phase | Measured | `host_oom_kills_total`, `host_oom_kills_increase` |
| Memory PSI during: stalled mean 0.044%, max 0.083%. This is lower than before (mean 0.30%, max 0.56%) | Measured | `host_mem_psi_stalled_ratio` |
| Major faults during: mean 4.2/s, max 5.5/s (before: mean 20.1/s) | Measured | `host_major_faults_per_s` |
| `search-svc` RSS 2.85 → 4.47 GB (max 4.60) while its in-process cache moved only 2.60 → 2.84 GB. Non-cache RSS rose from about 0.25 to about 1.63 GB | Measured + Correlated (subtraction of phase means) | `content_rss_bytes[search-svc]` (exporter); `span_cache_size_bytes[search-svc]` |
| `geo-svc` RSS 1.17 → 2.07 GB (max 2.18); cache flat at 838.9 MB (at its LRU cap) | Measured | `content_rss_bytes[geo-svc]`; `span_cache_size_bytes[geo-svc]` |
| Unattributed RSS 1.47 → 3.95 GB mean, max 5.18 GB; back to 1.49 GB after | Measured | `content_unattributed_rss_bytes` (exporter) |
| The RSS rises in `search-svc` and `geo-svc` (excess over cache growth) are the `/hog` allocations; the unattributed rise is the standalone allocator | Inferred | Consistent with the timeline notes and with release afterwards. Confirm with per-PID RSS for the allocator and `/hog` request spans/logs |
| `lookup-svc` flat at about 3.42 GB (2 processes); `sandbox-dev` flat at about 268 MB | Measured | `content_rss_bytes` for both; `content_processes` = 2 |
| `nightly-batch` not running in the window (run 18:51:37–18:53:30, ended 75 s before start); exporter peak 2.885 GB vs Connect-reported 29.7 MB | Measured | `connect_jobs`; `content_rss_bytes[nightly-batch]`; `content_reported_rss_bytes[nightly-batch]` |
| No restarts: process counts constant (8 Connect FastAPI processes; 2 per app); all always-on `job_key`s started at about 18:33, before the window | Measured | `connect_process_count`, `content_processes`, `connect_jobs` |
| Zero rejections and zero errors during, per client; Connect cumulative rejections flat at 76 (all from the `sessions-8` burst; equals the 76 client-side `lookup-svc` rejections in that phase) | Measured | `load_summary.memory-pressure-incident`; `connect_requests_rejected_since_window_start` |
| `requests_rejected increase[5m]` (mean 11) and the 503 rate (mean 0.037/s) inside the window are trailing-window carry-over, not new rejections | Correlated (n = 3 one-minute points; comparison of the cumulative and `[5m]` series) | The cumulative series is flat at 76 while the 5m-window series decays: increase 27.5 → 5.6 → 0, 503 rate 0.092 → 0.019 → 0/s |
| Client latency during: `search-svc` p95 105.7 ms (max 923), `geo-svc` p95 99.4 ms, `lookup-svc` p95 70.9 ms. Before: p95 323–355 ms | Measured | `load_summary` |
| Spanmetrics p95 during (`search-svc` 345 ms, `lookup-svc` 338 ms) conflicts with client p95 and TraceQL p95 (`search-svc` 0.109 s, `lookup-svc` 0.065 s), so the spanmetrics values are 5m-window lag | Correlated | `span_search_request_p95_ms` vs `load_summary` vs `tempo_search_request_ms_traceql[p=0.95]` |
| `telemetry.write` raw span mean during: 8.4–9.0 ms (before: 60–63 ms, max 161 ms). Spanmetrics p95 during (189–254 ms) is lagged from before | Measured (tempo, truncated sample) + Correlated | `tempo_telemetry_write_ms`; `span_telemetry_write_p95_ms` |
| CPU during: utilization mean 9.3% (max 17.6%), iowait mean 0.14 cores (max 0.39), CPU PSI waiting 0.45% (baseline about 0.4%) | Measured | `host_cpu_utilization_ratio`, `host_cpu_cores_by_mode[iowait]`, `host_cpu_psi_waiting_ratio` |
| Disk during: read mean 19 MB/s (max 56.5), write 0.33 MB/s, busiest-device busy mean 14% (max 40%) | Measured | `host_disk_read_bytes_per_s`, `host_disk_written_bytes_per_s`, `host_disk_io_busy_ratio` |
| Network negligible: rx about 12 B/s, tx about 17 B/s (non-loopback) | Measured | `host_net_rx/tx_bytes_per_s` |
| After the incident, available memory (6.18 GB) is mostly truly free (`MemFree` 5.49 GB), with only 0.81 GB page cache | Measured | `host_mem_free_bytes`, `host_mem_cached_bytes` (`devtest-overlap`) |

## 3. Lead-up, window and recovery

Periods:
- **Before:** `page-cache-peak`, 18:51:45–18:54:45.
- **During:** `memory-pressure-incident`, 18:54:45–18:57:45.
- **After:** `devtest-overlap`, 18:57:45–19:00:45.

Values are phase means (max in parentheses) from the bundle's 1-minute points, n = 3 per phase.

| Dimension | Before | During | After |
|---|---|---|---|
| **`search-svc`** | 70 req, p95 355 ms; RSS 2.85 GB; cache 2.60 GB / about 310 entries* | 77 req, p95 106 ms (max 923); RSS 4.47 GB (4.60); cache 2.84 GB / about 340 entries* | 146 req, p95 105 ms; RSS 3.41 GB; cache 3.22 GB / about 385 entries* (still growing) |
| **`geo-svc`** | 74 req, p95 327 ms; RSS 1.17 GB; cache 839 MB (capped) | 76 req, p95 99 ms; RSS 2.07 GB (2.18); cache 839 MB | 146 req, p95 111 ms; RSS 1.13 GB; cache 839 MB |
| **`lookup-svc`** | 69 req, p95 323 ms; RSS 3.43 GB | 66 req, p95 71 ms; RSS 3.42 GB | 141 req, p95 91 ms; RSS 3.42 GB |
| **`sandbox-dev`** | Idle; 279 MB | Idle (load gen sent nothing); 268 MB | 214 req, p95 156 ms; RSS 0.98 GB (1.48), cache to 1.26 GB |
| **`nightly-batch`** | Ran 18:51:37–18:53:30. Exporter about 2.9 GB, about 2 cores; Connect reports 29.7 MB / 0 CPU | Not running | Not running (next run is outside the window) |
| **Sessions / in-flight / rejections** | Concurrency 2; in-flight about 1; 0 rejected (client) | Concurrency 2; in-flight about 1.0; worker pool busy max 0.75; 0 rejected, 0 errors | Concurrency 4 + 6 `sandbox-dev`; in-flight about 1.04; 0 rejected |
| **Processes / restarts** | 8 FastAPI processes, 2 per app; no new `job_key` | Same; no new `job_key` | Same |
| **CPU / CPU PSI** | 59% (87%), iowait 0.90 cores, load1 2.4, PSI 1.8% | 9.3% (17.6%), iowait 0.14 (0.39), load1 0.68, PSI 0.45% | 8.9%, iowait 0.02, PSI 0.57% |
| **Used / available** | 10.64 / 5.91 GB | 14.18 (15.67) / 2.37 (min 0.82) GB | 10.37 / 6.18 GB |
| **`MemFree` / `Cached` / `Inactive_file`** | 0.68 / 5.26 / 4.85 GB | 1.61 / 0.88 / 0.78 GB | 5.49 / 0.81 / 0.72 GB |
| **Anon / unattributed** | 10.04 / 1.47 GB | 13.55 (15.05) / 3.95 (5.18) GB | 9.75 / 1.49 GB |
| **Swap / paging / memory PSI** | No swap; majflt 20/s; PSI 0.30% | No swap; majflt 4.2/s; PSI 0.04% (max 0.08%) | No swap; majflt 1.5/s; PSI 0 |
| **`telemetry.write`** (raw span mean, tempo) | 60–63 ms (max 152–161) | 8.4–9.0 ms | 10.0–12.2 ms |
| **Disk** | Read 55 MB/s, write 48 MB/s, busy 73% (94%) | Read 19 MB/s (56.5), write 0.33 MB/s, busy 14% (40%) | Read 0.1 MB/s, busy 2.5% |
| **Network** | About 264 B/s rx | About 12 B/s rx | About 85 B/s rx |
| **Errors / OOM** | 0 client errors; 0 OOM | 0 client errors, 0 HTTP 500, 0 OOM, no exit-137 completions | 0 / 0 |

\* Entry counts are cache bytes ÷ the 8 MiB result size (`span_cache_size_bytes`; `size_mb` = 8 in `load_summary.settings`). The tempo `cache.entries` phase means (156 / 171 / 195) are half of this, because each app has two `job_key`s and the second one reports an empty cache. The run's maximum of 415 entries matches exactly 3.48 GB ÷ 8 MiB. The same averaging halves `tempo_resource_sample_rss_bytes` relative to the exporter. In-flight is the `search.inflight` span attribute (`tempo_search_inflight`, truncated sample). `connect_http_inflight_requests` is 0 for the whole run, bursts included, so it cannot be used here.

Observations on the before period:
- Phase-mean `Cached` (5.26 GB) is **below** the roughly 7.55 GB of earlier phases. The 1-minute points show it dipped to 4.31 GB at 18:53, while `nightly-batch` held 2.9 GB. It refilled to 6.78 GB at 18:54 after the batch exited. So the phase's intent ("Cached rises while `MemAvailable` stays high") shows only in the last minute.
- The before-phase means for used memory (10.64 GB), anon (10.04 GB) and `MemAvailable` (5.91 GB) include `nightly-batch`'s 2.2–2.9 GB in the 18:52 and 18:53 points. The last pre-incident minute (the 18:54 point: used 9.23 GB, `MemAvailable` 7.32 GB) is the cleaner baseline. Measured against it, the incident added about 6.4 GB of used memory by the 18:56 trough.
- This phase was disk-bound (I/O busy up to 94%), and the raw `telemetry.write` mean peaked at 151–161 ms in the 18:52 minute. *Inferred:* the disk load caused the slow side writes and the 300+ ms p95 latencies. Host CPU (87% at 18:53, with `nightly-batch` on about 2 cores) and CPU PSI (2.6%) peaked in the same minutes, so the bundle cannot separate disk from CPU contention (n = 1 phase). Per-request disk-wait or run-queue attribution would settle it.

## 4. Minute-by-minute account

`bundle.json` carries 1-minute points: each is the mean of 15 s samples, labeled by the start of its minute. The compact view given to the model left them out, so they were added at fact-check. The phase's three points are 18:55, 18:56 and 18:57. The first 15 s of the phase fall in the 18:54 point, and the 18:57 point runs 14 s past the phase end.

- **18:51:37–18:53:30** (Measured, `connect_jobs`): `nightly-batch` runs (exporter 2.885 GB, about 2 cores) during `page-cache-peak`'s heavy file I/O. It exits before the incident and frees its about 2.9 GB (exporter peak).
- **18:54:45** (Measured, timeline notes): the `page_cache_peak.sh` script is SIGTERMed and `memory_pressure.sh` starts.
- **18:55 point (18:55:00–18:55:59), ramp:**
  - `/hog` memory is resident in `search-svc` (RSS 4.51 GB) and `geo-svc` (2.18 GB, its 1-minute peak). The standalone allocator is active (unattributed 4.24 GB).
  - `MemAvailable` is 1.95 GB (11.8%). This minute averages samples from before and after the allocator reached its target.
  - The kernel drops page cache: `Cached` falls from 6.78 GB (18:54) to 1.03 GB.
  - The residual disk read (56.5 MB/s), I/O busy (39.5%) and iowait (0.39 cores) maxima are all in this minute (Measured). Whether they are the tail of the previous scenario or refaults is still a Inferred.
  - Memory PSI peaks here, at only 0.083% stalled, and major faults peak at 5.5/s.
- **18:56 point, trough:**
  - `MemAvailable` 1-minute mean is 0.88 GB (5.3%). The window's raw 15 s minimum is 0.825 GB (4.98%).
  - Anon peaks at 15.05 GB, used memory at 15.67 GB, unattributed at 5.18 GB and `search-svc` RSS at 4.60 GB. `geo-svc` RSS is 2.17 GB, flat from 18:55.
  - Memory PSI is 0.039% and major faults 3.0/s. There is no swap and no OOM.
- **About 18:56:58** (Measured note: script exited rc=0 after 133 s): the standalone allocator is released. Unattributed memory is 2.44 GB in the 18:57 point and 1.51 GB at 18:58.
  - The `/hog` memory is released later. `search-svc` and `geo-svc` RSS are still 4.31 and 1.86 GB in the 18:57 point, and back to 3.25 and 1.13 GB at 18:58 (Measured).
- **18:57 point (to 18:57:59), partial recovery:**
  - `MemFree` peaks at 3.62 GB and `MemAvailable` reaches 4.28 GB (25.9%).
- **After 18:57:45:**
  - `MemAvailable` settles around 6.2 GB, but almost all of it is free memory, not page cache.
  - `search-svc` keeps its cache (3.2 GB, still growing). `geo-svc` and unattributed memory return to their prior levels. `sandbox-dev` grows to about 1.5 GB.
- **Only partly confirmable:** the note says "below ~8% for ~2 min". Only one 1-minute point (18:56, 5.3%) is below 8%. 18:55 averages 11.8%, a mix of pre- and post-allocation samples, and 18:57 is 25.9%. That is consistent with roughly one to two minutes below 8%. Raw 15 s samples would be needed to fix the duration.

## 5. Candidate causes

1. **Standalone allocator outside Connect.** This is the largest single increment.
   - *For:* unattributed memory rose from 1.47 to 3.95 GB mean (5.18 GB max) and returned to 1.49 GB after.
   - *Against / caveat:* unattributed is a residual (host used minus attributed). It cannot name the process, and it also absorbs kernel and other non-Connect memory. Per-PID evidence is absent.
2. **Deliberate `/hog` allocations in `search-svc` (about 1.4 GB) and `geo-svc` (about 0.9–1.0 GB).**
   - *For:* RSS jumped while cache sizes barely moved (`search-svc` +0.24 GB cache vs +1.62 GB RSS; `geo-svc` cache flat at its cap). Both returned to cache-plus-baseline afterwards.
   - *Against:* there are no `/hog` request spans or logs in the bundle, so attribution rests on the RSS-minus-cache arithmetic and the scenario notes.
3. **High non-reclaimable baseline from `search-svc`'s unbounded cache and `lookup-svc`'s fixed dataset.**
   - *For:* 2.6–2.95 GB of `search-svc` cache plus 3.42 GB of `lookup-svc` RSS is about 6.3 GB of anonymous memory that cannot be reclaimed. About half of `lookup-svc`'s 3.42 GB is a second `job_key` (about 1.7 GB peak, near-zero CPU; see Gaps). Against this floor, the injected allocation took the host to 5% available. It was about 4.8 GB on phase means, and about 6.3 GB at the 18:56 trough against the 18:54 point: unattributed +3.72 GB, `search-svc` non-cache RSS +1.56 GB, `geo-svc` +1.00 GB (Correlated: subtraction of 1-minute points).
   - *For:* `search-svc`'s cache kept growing after the incident (3.48 GB at the end of cooldown).
   - *Against:* neither changed materially during the window. They set the floor but did not trigger the event.
4. **Preceding I/O and batch activity (`page-cache-peak` scenario, `nightly-batch`).**
   - *For:* elevated disk and iowait maxima and majflt 5.5/s, all in the first incident minute (the 18:55 point).
   - *Against:* `nightly-batch` had exited 75 s earlier. Page cache was reclaimed cleanly (PSI was lower during the incident than before it), so it was a cushion, not a cause.
5. **Side-write path (`telemetry.write`).**
   - *For:* spanmetrics p95 of 189–254 ms in the window.
   - *Against:* raw spans show a mean of 8.4–9.0 ms, normal. The spanmetrics figure is a 5m-window echo of the disk-bound before phase. Per-minute raw means were 7.0–7.6 ms (18:55), 9.2–9.6 ms (18:56) and 8.9–9.8 ms (18:57), so write latency was not elevated in any incident minute (`tempo_telemetry_write_ms` 1-minute points, truncated sample).
6. **Another Connect workload (`sandbox-dev`) or network.**
   - *Against:* `sandbox-dev` was idle and flat at 268 MB, with zero spanmetrics rate. All 18 Tempo spans attributed to this phase are in the 18:57 point. That bucket runs to 18:57:59, past the 18:57:45 start of `devtest-overlap` (Measured, `tempo_search_request_ms_count` points). Network was tens of bytes per second.

## 6. Where the problem sat

- **Primary: host capacity pressure caused by deliberate allocations.** The allocations are split between a non-Connect process on the same host (largest share) and two Connect apps' `/hog` endpoints. These are transient and released; they are not organic application growth.
- **Structural amplifier: single-application behavior.** `search-svc`'s unbounded in-process cache is resident anonymous memory that the kernel cannot reclaim. It reduces the headroom any future spike will have, and it did not shrink after the incident.
- **Not implicated:** the side-write path, network, `sandbox-dev`, `nightly-batch`.
- **Outcome:** the host stayed reliable. The kernel reclaimed page cache without measurable stalls, there was no swap (none exists, so there was also no swap safety valve), no OOM, no rejections and no p95 latency regression (one slow `search-svc` request at 923 ms). The safety margin at the trough was about 0.8 GB, and after the incident the reclaimable page-cache cushion is largely gone (0.81 GB).

## 7. Gaps and next telemetry

- **Sub-minute points.** `bundle.json` has 1-minute points, but the compact prompt view sends only per-phase mean/max (n = 3) unless raw points are requested. Raw 15 s samples are not exported (only their window stats). Raw 15 s series for `MemAvailable`, `Cached`, PSI, majflt and per-content RSS would fix the sub-minute ordering and the duration below 8%.
- **Allocator attribution.** Per-PID RSS (process-exporter or exporter coverage of non-Connect processes) would turn factor 1 from a residual into an observation.
- **`/hog` evidence.** Request spans or access logs for `/hog`, including allocation size and time, would confirm factor 2. The same data, aligned with that request's timestamp, would test whether `search-svc`'s 923 ms client max is an event-loop stall during the allocation (Inferred).
- **Refault vs residual I/O.** `node_vmstat_workingset_refault_file` and per-process read bytes would distinguish refaults from the previous script's residual I/O during minute 1.
- **Lagged derived series.** The spanmetrics and rejection series use `[5m]` windows. Shorter windows (`[1m]`) or raw-span histograms are needed for incident-scale analysis. Tempo series are `sample_truncated`, so the 8–9 ms write mean is indicative only.
- **Data inconsistencies to resolve:**
  - Each always-on app has two `job_key`s started about 4 s apart at about 18:33. One is still running (no end time). The other has near-zero CPU (peak 0.01) and ended at about 19:23, `idle_timeout` after it started. That end time is after the window end (19:03:46) but before the bundle export (19:30:43, `meta.generated_at`), so it is not a future timestamp. Two jobs per app contradicts the one-worker design (`max_processes=1`), and it matches `content_processes` = 2.
  - For three apps the second job is about 80 MB. For `lookup-svc` both jobs hold about 1.7 GB (`connect_jobs` peaks 1.759 and 1.694 GB), because each loads the dataset.
  - Neither affects the incident conclusion, but the baseline accounting depends on them.
- **No swap.** No swap is configured, so pressure behavior beyond about 5% available, with a near-OOM risk, was not exercised. An OOM-score and cgroup memory-limit inventory would show which process the kernel would kill first.

## Fact-check notes

The report was checked against `bundle/out/bundle.json`, including its 1-minute points, `load/out/summary.json` and `load/out/timeline.json`. Both load files are identical to the bundle's copies. Every phase mean/max matches the bundle after rounding. That covers host memory, CPU, disk and network series, PSI, faults, swap and OOM. It also covers exporter RSS and unattributed memory, cache sizes, spanmetrics, TraceQL and raw Tempo series, `load_summary` requests and latency, `connect_jobs` times, and the timeline windows. Rejections are read as `since_window_start` and `[5m]` increase, not as a lifetime count. Page cache is not treated as unavailable.

Changes:

- **Minute ordering.** The report said 1-minute points are not in the bundle. They are, but the compact prompt view omits them. The n = 3 arithmetic was replaced with the actual points, which settle the "not determinable" ordering: ramp 18:55 (1.95 GB), trough 18:56 (0.88 GB), recovery 18:57 (4.28 GB). The 0.825 GB minimum is labeled as a raw 15 s sample, and the confidence line was updated.
- **Peak placement.** The memory-PSI peak (0.083%), the major-fault peak (5.5/s) and `geo-svc`'s RSS peak were moved from the trough minute to the 18:55 minute. The trough minute had 0.039% and 3.0/s. The residual disk, iowait and busy maxima are confirmed in 18:55 (now Measured).
- **Release timing.** 18:56:58 is the standalone allocator's release only. `/hog` memory was still resident in the 18:57 point and gone by 18:58.
- **`search-svc` cache entries.** Changed 156 / 171 / 195 to about 310 / 340 / 385. The tempo `cache.entries` mean averages in a second, empty-cache `job_key`, which halves it.
- **`job_key` "inconsistency".** Only one of each app's two jobs has an end time. 19:03:46 is the window end, not the bundle export time (19:30:43). The ended jobs ran exactly `idle_timeout`.
- **Injected allocation.** "About 5 GB" became 4.8 GB on phase means and 6.3 GB at the trough. The note on `nightly-batch` inflating the before-means was added, and its freed memory was changed from 2.5 GB to 2.9 GB (exporter peak).
- **Latency.** "At or below the preceding phase" is now limited to p50/p95. `search-svc`'s 923 ms client max is the highest of the run.
- **`telemetry.write`.** The per-minute raw means show no elevation in any incident minute. The report had said the bundle could not tell.
- **`sandbox-dev` spans.** The 18 spans are confirmed in the 18:57 boundary bucket.
- **Labeling.** The before-period claim that disk load caused the slow writes and latency is relabeled as a Inferred, with the confound that CPU (87%) and `nightly-batch` peaked in the same minutes. n and method were added to the carry-over Correlated row. The in-flight source is named, with a note that `connect_http_inflight_requests` is 0 throughout.
- **External corroboration (not in the bundle).** The load generator's scenario log records the following:
  - `/hog` holds of 1500 MiB on `search-svc` and 1000 MiB on `geo-svc`, for 160 s;
  - an allocator holding 3456 MiB, with `MemAvailable` at 5.0–6.5%, until 18:56:58.

  This matches the RSS deltas (+1.56, +1.00 and +3.72 GB at the trough). The Inferred labels stay, because the bundle has no per-PID or `/hog` span evidence.
