# 14 Margins and the limit that binds first

- Model: `claude-opus-5-5` (requested `us.anthropic.claude-opus-5-5`, provider `bedrock`)
- Bundle window: 2026-12-09T18:36:45Z to 2026-12-09T19:03:46Z (`bundle/out/bundle.json`)
- Input: compact bundle view (series stats plus per-phase mean/max/n)
- Generated: 2026-12-09T19:38:00Z
- Stop reason: `end_turn`; tokens: input 388, output 12952, cache read 132239

> AI-generated analysis of lab telemetry. Check every figure against the named series.

---
# 14 Margins and the limit that binds first

## Answer

The tightest margin today is **`lookup-svc`'s connection limit**. Its single worker took at most 4 simultaneous searches, and the 12-wide bursts in `sessions-8-concurrent-search` produced **76 rejections out of 399 requests (19%)**. No other app rejected anything.

Hardware headroom looks different by resource:
- **CPU** has room for interactive load: about 0.38 cores used at the highest session level. The real CPU consumer is the scheduled `nightly-batch`, at about 2 cores per run.
- **Memory** is the structural risk. Swap is zero and the `search-svc` cache is unbounded. `MemAvailable` fell from 10.7 GB (`sessions-1` mean) to 5.2 GB at the end, tracking a 5.5 GB rise in AnonPages, mostly `search-svc` (+3.3 GB) and `sandbox-dev` (+1.4 GB) RSS. The 7.5 GB OS page cache was evicted during `page-cache-peak` and the incident and was not rebuilt (Cached 0.84 GB at the end), so the 5.2 GB still available is mostly MemFree (4.47 GB) rather than reclaimable cache.

The **highest demand at which the host stayed stable** was `sessions-4`, and also `devtest-overlap` (4 production sessions plus 6 `sandbox-dev` sessions): no rejections, client p95 ≤ 156 ms (production ≤ 111 ms), no memory stalls. As demand grows:
- The first constraint is the `lookup-svc` 1-worker × 4-connection configuration.
- Second is `search-svc`'s retained cache memory, which depends on time and the number of distinct queries rather than on concurrency.
- Third is in-worker queueing in `search-svc` and `geo-svc` under simultaneous bursts.

**Confidence: medium-high** on the first constraint. **Medium** on memory timing (one run, 3 points per phase).

## Evidence

| statement | kind | source series and statistic |
| --- | --- | --- |
| `lookup-svc` rejected 76 of 399 requests in `sessions-8-concurrent-search`; 0 in every other phase; `search-svc`/`geo-svc` rejected 0 everywhere | Measured | `load_summary` `rejected` per phase |
| Connect counted 76 capacity rejections (python-fastapi). Some of them appear in `page-cache-peak` only because of reporting lag. The cumulative series reads 54 at the last `sessions-8` point and reaches 76 only at 18:53. The `increase` series also spreads them over its 5 m window. The load generator shows 0 rejects in `page-cache-peak` | Measured | `connect_requests_rejected_since_window_start[capacity]` max 76 (s8 phase max 54); `..._increase` phase means 43.1 (s8), 72.5 (pcp) |
| Max in-flight per worker: `lookup-svc` 4 (= limit), `search-svc` 12, `geo-svc` 8. The Tempo sample is truncated | Measured | `tempo_search_inflight[...]` stats max |
| Host CPU (1−idle) p95 0.70, max 0.917 (≈3.67 of 4 cores). The peak falls in `page-cache-peak` (18:53, overlapping `nightly-batch`) and includes iowait of 1.17 cores (1-minute max; the 15 s max is 1.446) | Measured | `host_cpu_utilization_ratio` p95/max; `host_cpu_cores_by_mode[iowait]` pcp phase max 1.17, window max 1.446 |
| Interactive CPU is small: user+system ≈ 0.38 cores in `sessions-8` (mean) | Measured | `host_cpu_cores_by_mode[user]` 0.337 + `[system]` 0.045 |
| `nightly-batch` uses ≈2.0 cores and 2.885 GB per run; Connect reports 29.7 MB and 0 CPU | Measured | `content_cpu_cores[nightly-batch]` max 2.004; `content_rss_bytes[nightly-batch]` max 2.885 GB vs `content_reported_rss_bytes` 29.7 MB |
| CPU pressure stall is low everywhere (max 2.7% waiting) | Measured | `host_cpu_psi_waiting_ratio` max 0.0274 |
| MemAvailable min 0.82 GB (5.0%) during the induced incident; AnonPages max 15.11 GB of 16.55 GB | Measured | `host_mem_available_bytes` min; `host_mem_available_ratio` min 0.0498; `host_mem_anon_bytes` max |
| No swap configured, 0 swap-in/out, 0 OOM kills | Measured | `host_swap_total_bytes` = 0; `host_swap_*_pages_per_s` = 0; `host_oom_kills_total` = 0 |
| Page cache fell 7.55 GB → 0.88 GB and was reclaimed with low stall (memory PSI max 0.74%); major faults peaked at 39/s | Measured | `host_mem_cached_bytes` idle mean vs incident mean; `host_mem_psi_stalled_ratio` max 0.0074; `host_major_faults_per_s` max 38.98 |
| End of window: MemAvailable 5.2 GB, with almost no reclaimable cache left (Cached 0.84 GB, MemFree 4.47 GB) | Measured | `host_mem_available_bytes`, `host_mem_cached_bytes`, `host_mem_free_bytes` cooldown |
| `search-svc` RSS rises monotonically: 0.34 / 0.57 / 1.01 / 2.11 GB across sessions-1/2/4/8, and 3.67 GB is retained at cooldown | Correlated (n=4 phase means, monotonic; driven by cumulative distinct queries, not concurrency alone) | `content_rss_bytes[search-svc]` phase means |
| `geo-svc` cache plateaus at 838.9 MB (100 entries of 8.39 MB) from `sessions-4` onward | Measured | `span_cache_size_bytes[geo-svc]` max; `tempo_resource_sample_cache_entries[geo-svc]` max 100 (its 1-minute phase means read 50 because they average spans from both `geo-svc` processes) |
| Two jobs (processes) per app ran through the window. `lookup-svc` holds ≈1.7 GB in each (3.42 GB total) | Measured | `connect_jobs` (`lookup-svc #1` mean 1.689 GB, `lookup-svc #2` 1.727 GB); `content_processes` = 2; `connect_process_count` = 8 |
| Latency under bursts: client p95 rose from 82–105 ms to 613 ms (`search-svc`), 676 ms (`geo-svc`) and 232 ms (`lookup-svc`) | Measured | `load_summary` p95 `sessions-4` vs `sessions-8-concurrent-search` |
| In `page-cache-peak`: disk busy averaged 73% (1-minute max 94%, 15 s max 97%), client p95 was 323–355 ms for all apps, and `telemetry.write` p95 was 168–238 ms vs ≈20 ms baseline | Measured | `host_disk_io_busy_ratio` pcp mean/max, window max; `load_summary`; `span_telemetry_write_p95_ms` pcp phase means |
| Burst latency comes from in-process queueing inside the single worker. Disk is not the cause: io busy was only 4% in `sessions-8` | Inferred. Confirm with per-request queue-wait spans or the `search.inflight` vs duration distribution | `host_disk_io_busy_ratio` s8 max 0.041; `tempo_search_inflight` |
| The duplicate `lookup-svc` process is a leftover pre-redeploy job, not intended scaling | Inferred. Supporting evidence: `lookup-svc #1` peaked at 0.01 CPU (vs 0.25 for `lookup-svc #2`), so it served no traffic, and it ended at 19:23:41, exactly `idle_timeout` after it started. Confirm with Connect job and audit logs; `worker.lifecycle` spans are missing | `connect_jobs` start 18:33:41 / 18:33:46, `peak_cpu_fraction`, `end_time` |

## Margin table

| resource | p95 demand | peak demand | limit | margin at peak | source |
| --- | --- | --- | --- | --- | --- |
| CPU (1−idle, includes iowait/steal) | 0.70 (≈2.8 cores) | 0.917 (≈3.67 cores), `page-cache-peak` + `nightly-batch` | 4 cores | ≈0.33 cores. Excluding iowait, ≈1.8 cores (user+system peak ≈2.2) | `host_cpu_utilization_ratio`; `host_cpu_cores_by_mode` |
| CPU, interactive only | — | ≈0.38 cores (`sessions-8` mean) | 4 cores | ≈3.6 cores (≈1.6 while `nightly-batch` runs) | `host_cpu_cores_by_mode[user/system]` |
| Memory, unreclaimable (AnonPages) | 14.94 GB | 15.11 GB (incident) | 16.55 GB | 1.44 GB (8.7%) | `host_mem_anon_bytes`, `host_mem_total_bytes` |
| Memory, organic (excludes incident phase) | — | 10.84 GB anon (`page-cache-peak`) | 16.55 GB | ≈5.7 GB | `host_mem_anon_bytes` phase max |
| MemAvailable | — | min 0.82 GB | — | 5.0% left at trough; 31% (5.2 GB) at end | `host_mem_available_bytes` / `_ratio` |
| Swap | 0 | 0 | 0 configured | **no buffer**; overflow goes straight to OOM | `host_swap_total_bytes` |
| Disk I/O busy | 0.91 | 0.97 | 1.0 | ≈3% (scenario outside Connect) | `host_disk_io_busy_ratio` |
| `lookup-svc` connections | — | 4 in flight; 12 offered per burst | 4 (`max_conns_per_process`) × 1 process | **0; exceeded (19% rejected)** | `tempo_search_inflight`; `load_summary` |
| `search-svc` connections | — | 12 | 50 | 38 | `tempo_search_inflight` (truncated sample) |
| `geo-svc` connections | — | 8 | 50 | 42 | same |
| Worker processes | 8 | 8 | `max_processes=1` per app (2 jobs per app observed) | none: no app can add a worker | `connect_process_count`; `content_processes` |
| Latency (client p95) | ≈100 ms (sessions-1..4) | 676 ms (`geo-svc`, s8); max 923 ms (`search-svc`, incident) | no SLO given | not measurable without an SLO | `load_summary` |
| Errors | 0 | 76 (all `lookup-svc` rejections) | — | — | `load_summary` |

## Tightest margin today and highest clean load

**Tightest margin: `lookup-svc` connections.** The margin is zero at peak: 4 of 4 in flight, and about 8 of every 12-wide burst rejected. The load generator's per-request log (`load/out/requests.csv` on the lab host) shows exactly 9 bursts, with 8–10 rejects each. 75 of the 76 rejects were burst requests and 1 was a session request.

**The tightest hardware margin is memory.** The 1.44 GB remaining in the incident was induced by `/hog` allocations in `search-svc` and `geo-svc` plus a standalone allocator. The allocator shows up as unattributed RSS rising from about 1.5 GB to 5.2 GB. With no swap, that margin cannot be stretched.

**Highest clean load:** `sessions-4`, and `devtest-overlap` (4 per production service plus 6 `sandbox-dev` sessions). Both had:
- 0 rejections and 0 errors;
- production client p95 ≤ 111 ms;
- memory PSI 0, major faults 0–1.8/s.

`sessions-8-concurrent-search` was **not** stable: it had rejections and a 6× increase in p95. Steady 8 sessions *without* bursts was never tested, so stability between 4 and 8 sessions is unknown.

## Which limit binds first as load rises

1. **`lookup-svc` (1 worker × 4 connections), a configuration limit.** It is already hit.
   - **Projected.** Assumptions: same burst pattern, 2× burst width (24 simultaneous), service time unchanged at ≈65 ms. Under these, about 20 of 24 requests per burst would be rejected.
   - **Projected** (Little's law, mean think time 5 s): under steady think-time load (2–8 s think, ≈65 ms service), even 16 sessions gives a mean of about 0.2 concurrent requests, so rejections stay rare. **Simultaneity, not session count, is the trigger.** This is observed too: 75 of the 76 `sessions-8` rejects were burst requests.
   - Raising `max_processes` would cost about 1.7 GB per extra worker, because each worker loads the dataset. The duplicate process observed shows that cost directly.
2. **`search-svc` unbounded cache, which removes memory over time.**
   - **Projected.** Assumptions: the `sessions-8` growth rate (≈1.25 GB in 3 min, cache 0.99 → 2.24 GB) scales linearly with request rate, and the novel-query ratio stays at 0.4.
   - At 2× demand that is ≈0.8 GB/min. If dev/test moves off the host, about 6.9 GB is available (5.2 GB plus `sandbox-dev`'s 1.69 GB).
   - That margin would be gone in roughly 8–9 minutes of 2× traffic. With no swap, the likely outcome is an OOM kill of the largest process.
   - This is a time-to-exhaustion risk, not a concurrency ceiling. The linear assumption is weak because the popular pool saturates.
3. **Single-worker queueing in `search-svc` and `geo-svc`.**
   - 12-wide bursts already push p95 above 600 ms, while the connection margin (38–42) is still far away.
   - **Projected** (assumes p95 grows linearly with burst width): at 24-wide bursts, p95 would be about 1.2 s (`search-svc`) to 1.35 s (`geo-svc`).
4. **CPU and disk.** Not first constraints for interactive load.
   - A `nightly-batch` run (2 cores, 2.9 GB, 111–113 s per run in `connect_jobs`) and the host I/O spike overlapped in `page-cache-peak`. That is the only latency degradation outside the bursts (client p95 323–355 ms), and this run cannot separate the two effects.

## Caches and margin (per app)

| app | effect on speed / CPU | effect on memory | net |
| --- | --- | --- | --- |
| `search-svc` | Hit p50 17.5 ms vs miss ≈77 ms (`span_search_request_p50_ms_by_cache_hit` medians); hit ratio ≈0.53–0.60. CPU saving is small: worker ≤0.16 cores (1-minute phase max; 15 s max 0.25, `content_cpu_cores`) | Resident, unbounded, not reclaimable: cache 3.48 GB and RSS 3.67 GB retained at cooldown (`span_cache_size_bytes`, `content_rss_bytes`) | **Removes headroom**: the latency gain is outweighed by memory that grows with no limit |
| `geo-svc` | Same hit/miss speed-up (17.5 vs ≈77 ms); hit ratio ≈0.39–0.53 | Bounded at 838.9 MB. RSS returned to ≈1.04 GB after the `/hog` release | **Adds headroom**: faster responses for a fixed, known cost |
| `lookup-svc` | No cache (hit ratio 0); client p50 64–67 ms in every phase except `page-cache-peak` (77.5 ms) (`load_summary`) | Fixed ≈1.7 GB per process; two processes observed = 3.42 GB duplicated | Neither. Fixed baseline, plus a likely duplication waste of ≈1.7 GB to investigate |
| `sandbox-dev` | Low hit ratio (≈0.18–0.30, novel ratio 0.7), so little benefit | Unbounded: cache 1.51 GB and RSS 1.69 GB retained | **Removes headroom on the production host**. Moving it off the host returns ≈1.7 GB |
| OS page cache (host) | Served re-reads; refaults appeared after it was dropped (major faults up to 39/s) | ≈6.7 GB of the 7.55 GB evicted (idle mean to incident mean) with low stall (PSI ≤0.74%) and no OOM | Productive use of idle RAM, not a constraint. The cushion was not rebuilt by the end of the window (Cached 0.84 GB) |

## Gaps and next telemetry

- **Thin sample.** One run, about 3 one-minute points per phase, Tempo search samples truncated, and only two `nightly-batch` runs. Concurrency levels between 4 and 8, and above 8, were not exercised.
- **Unexplained duplicate jobs.** There are 2 jobs per always-on app (all started 18:33; one of each pair ended at 19:23, after the window, and the other was still running), and the `worker.lifecycle` and `worker.process.startup` spans are missing. Resolving this needs process start times or a process list per content, plus Connect job logs. It changes the `lookup-svc` memory baseline by about 1.7 GB.
- **Rejection timing.** The `requests_rejected_total` `increase` series uses a 5 m window, and the cumulative since-window-start series also lags: it reaches 76 about a minute after the burst phase ended. A 15 s scrape with `increase[1m]`, or per-request 503 spans, would locate rejections exactly.
- **No latency SLO.** Latency margin cannot be stated without one.
- **Scenario did not behave as intended.** `page-cache-peak` did not raise Cached (it fell from 7.57 to 5.26 GB) and saturated the disk. The scenario log (`load/out/scenario-page-cache-peak.log`) shows why. The 8 GiB buffered write displaced the existing cache, the re-reads only refilled it to about 6.4 GiB, and the cleanup deleted the file, leaving Cached at 1.2 GiB. Its latency effect is confounded with the overlapping `nightly-batch` run at 18:51:37.
- **To state a maximum sustainable concurrency with confidence:**
  - a **step test** on `lookup-svc` with simultaneous requests at 3, 4, 5, 6 and 8 to find the rejection onset; then the same for `search-svc` and `geo-svc` up to 50;
  - steady sessions at 6, 8, 12 and 16 **without bursts**, kept separate from burst tests;
  - **≥3 repeated trials** per level, each long enough (≥10–15 min) to separate the trend from noise;
  - a **multi-hour soak** at 8 and at 16 sessions to measure the `search-svc` cache growth curve and time to OOM;
  - runs with `nightly-batch` deliberately overlapped versus excluded;
  - 10–15 s PSI and disk-latency sampling (`node_disk_*_time`), and in-worker queue-wait timing.

## Fact-check notes

I checked every figure against `bundle.json`, using the same per-phase mean/max over 1-minute points as the compact bundle view, and against the load `summary.json` and `timeline.json`. Window `stats` come from the raw 15 s samples. I placed window peaks in time with the lab Prometheus 15 s series, which is not in the bundle. The per-burst reject counts come from the load generator's `requests.csv`. The following reproduce:
- the rejection counts (76 of 399, 19%; `since_window_start` 76; `increase` means 43.1 / 72.5);
- CPU (p95 0.70, max 0.917, user+system 0.38 cores in `sessions-8`);
- memory (MemAvailable min 0.82 GB / 5.0%, AnonPages p95 14.94 / max 15.11 GB, Cached 7.55 → 0.88 GB, end-of-window 5.2 / 0.84 / 4.47 GB);
- swap / OOM all 0;
- `search-svc` RSS and cache, `geo-svc` 838.9 MB, `sandbox-dev` 1.51 / 1.69 GB, `nightly-batch` 2.004 cores / 2.885 GB vs 29.7 MB reported;
- in-flight maxima 4 / 12 / 8, the `connect_jobs` pairs, 8 processes, and the forecast arithmetic.

Changes:

- **Answer, memory:** "Usable memory fell … and the 7.5 GB page-cache cushion was spent" mixed up two things. `MemAvailable` fell from 10.7 GB to 5.2 GB because AnonPages grew by 5.5 GB. The page cache was evicted by the scenarios and not rebuilt, and the remaining headroom is MemFree. Both are now stated separately.
- **Answer, stable demand:** p95 "≤ 155 ms" → ≤ 156 ms (`sandbox-dev` 155.5 ms); production ≤ 111 ms added.
- **`geo-svc` cache entries:** 50 → **100**. `tempo_resource_sample_cache_entries` max is 100, which matches 838.9 MB / 8.39 MB per entry and the load generator's `/stats` readings. The 50 is a 1-minute mean over spans from both processes.
- **Rejection lag:** the lag is not only the 5 m `increase` window. The cumulative since-window-start series was 54 at the last `sessions-8` point and reached 76 only at 18:53. Fixed in the Evidence row and in Gaps, which had called the counter itself "smoothed".
- **CPU peak:** the 0.917 peak is at 18:53:00 and the iowait 1.446 peak at 18:52:45, both in `page-cache-peak` during the second `nightly-batch` run, so the attribution holds. The 1.17 vs 1.446 iowait figures are now labeled as the 1-minute and 15 s maxima.
- **Disk:** "≈73–94% busy" is not a range of readings. It is the phase mean (73%) and the 1-minute max (94%). The 1-minute points run 53–94%.
- **Burst latency baseline:** "≈100 ms" → 82–105 ms (`lookup-svc` `sessions-4` p95 was 81.5 ms).
- **Incident cause:** the incident was induced by `/hog` in `search-svc` and `geo-svc` plus the standalone allocator, not by the allocator alone.
- **Tightest margin:** the "≈9 bursts, ≈8 rejected per burst" estimate is confirmed by `requests.csv`: 9 bursts, 8–10 rejects each, and 75 of 76 rejects were burst requests.
- **Labels:** the steady-load Little's-law estimate is now labeled Projected, and so is the 24-wide-burst p95 projection (which had been labeled Inferred). The projection is now ≈1.2–1.35 s.
- **`nightly-batch` and latency:** run length "about 90 s" → 111–113 s (`connect_jobs`). "Are the events that degraded latency" was softened to "overlapped in `page-cache-peak`, effects not separable", which matches this report's own Gaps note.
- **Caching table:**
  - miss p50 ≈76 → ≈77 ms;
  - the `search-svc` CPU "≤0.16 cores" is a 1-minute max (the 15 s max is 0.25);
  - `lookup-svc` p50 is not flat in `page-cache-peak` (77.5 ms);
  - OS page cache "7.5 GB reclaimed" → ≈6.7 GB evicted.
- **Duplicate jobs:** added observed support from `connect_jobs`. `lookup-svc #1` peaked at 0.01 CPU and lived exactly `idle_timeout`. One job of each pair was still running, so not every job has an end time.
- **Not changed, flagged:** "Confidence: medium-high" is not one of the allowed levels (high / medium / low). I left the author's judgment as is.
