# 01 Host review: one-page summary

- Model: `claude-opus-5-5` (requested `us.anthropic.claude-opus-5-5`, provider `bedrock`)
- Bundle window: 2026-12-09T18:36:45Z to 2026-12-09T19:03:46Z (`bundle/out/bundle.json`)
- Input: compact bundle view (series stats plus per-phase mean/max/n)
- Generated: 2026-12-09T19:39:26Z
- Stop reason: `end_turn`; tokens: input 504, output 10107, cache read 132239

> AI-generated analysis of lab telemetry. Check every figure against the named series.

---
# Host review: single-host Posit Connect lab, 2026-12-09 18:36:45–19:03:46 UTC

## 1. Answer

**Status: Amber.** Confidence: **medium**.

The host served about 2,800 production searches plus 214 dev/test searches with no OOM kills and no restarts. Job queues stayed near-empty (max 1 item, age 0) and latency recovered after each stress phase. Two things keep it out of Green:

- **Rejections under bursts.** `lookup-svc` rejected 76 of 399 requests (19%) during the 8-session burst phase. This is a configured per-process connection limit, not an exhausted host resource.
- **Non-reclaimable memory is ratcheting up.** Retained anonymous memory roughly doubled during the window and the page-cache buffer was consumed. After load stopped, `MemAvailable` was 5.2 GB against 10.7 GB at the 1-session phase. About 5.4 GB of that 5.5 GB drop matches in-process cache growth (`span_cache_size_bytes` sessions-1 → cooldown: search-svc +3.33, sandbox-dev +1.40, geo-svc +0.70 GB), which the kernel cannot reclaim, and the host has no swap.

It is not Red: memory stall time stayed under 1%, there were no OOM kills, and latency returned to baseline once the injected stress ended. Projected (see section 3): at 2x load, the `lookup-svc` connection limit and the unbounded `search-svc` cache become binding constraints.

## 2. Evidence

| Statement | Kind | Source series and statistic |
|---|---|---|
| Production requests: search-svc 952, geo-svc 948, lookup-svc 928 (all phases). sandbox-dev 214 | Measured | `load_summary` requests, summed over phases |
| Peak concurrency: 8 sessions per service plus bursts of 12 simultaneous searches every 20 s | Measured | `timeline` sessions-8-concurrent-search; `load_summary.settings` burst_size=12 |
| lookup-svc rejected 76/399 (19%) in sessions-8; every other service and phase had 0 rejected and 0 errors | Measured | `load_summary` sessions-8 lookup-svc `rejected`=76 |
| Connect's own rejection counter agrees: 76 cumulative, reason=capacity | Measured | `connect_requests_rejected_since_window_start[capacity,python-fastapi]` max = 76 (prometheus) |
| Connect shows rejections and 503s in page-cache-peak and memory-pressure. The since-start counter still climbs in the first page-cache-peak points (71.5 at 18:52, 76 at 18:53) and is flat at 76 after that, while the load generator saw 0 rejections in page-cache-peak. That fits reporting lag of the sessions-8 rejections plus 5m-window carry-over in page-cache-peak, and carry-over only in memory-pressure. These are not new rejections | Correlated | `connect_requests_rejected_increase` (5m window) phase means 43.1 / 72.5 / 11.0 vs `connect_requests_rejected_since_window_start` 1-min points; `connect_http_requests_per_s[503]`; `load_summary`; n=3 points/phase |
| `MemAvailable` minimum 0.82 GB (5.0%); memory-pressure phase mean 2.37 GB | Measured | `host_mem_available_bytes` min; `host_mem_available_ratio` min 0.0498 |
| No swap configured, 0 swap in/out, 0 OOM kills | Measured | `host_swap_total_bytes` = 0; `host_oom_kills_total` max = 0 |
| Memory stall stayed small: peak 0.74% of time, in page-cache-peak; memory-pressure mean 0.04% (1-min max 0.08%) | Measured | `host_mem_psi_stalled_ratio` max 0.0074; memory-pressure phase mean 0.00044, max 0.00083 |
| Page cache fell from 7.55 GB to 0.83 GB and did not refill. Anonymous memory rose from 5.2 GB to 10.7 GB | Measured | `host_mem_cached_bytes` idle-0 vs cooldown means; `host_mem_anon_bytes` sessions-1 vs cooldown means |
| Cooldown `MemAvailable` 5.20 GB (31%) vs 10.71 GB in sessions-1 | Measured | `host_mem_available_bytes` cooldown vs sessions-1 means |
| search-svc cache grew from 0.10 GB to 3.48 GB with no plateau, including at concurrency 4 in devtest-overlap | Measured | `span_cache_size_bytes[search-svc]` idle-0 → cooldown |
| geo-svc cache reached 0.839 GB (the 800 MiB cap) during sessions-4 and stayed flat for the 5 phases after | Measured | `span_cache_size_bytes[geo-svc]` max 838.9 MB; phase mean 0.8389 GB sessions-8 through cooldown |
| Hit ratio: search-svc 0.53–0.60, geo-svc 0.39–0.53, sandbox-dev 0.19–0.30 | Measured | `span_cache_hit_ratio[*]` phase means (sessions-2 onward) |
| Warm (cache-hit) p50 is about 17.5 ms vs cold (miss) p50 about 76 ms, roughly 4.3x faster. Approximate: both are `histogram_quantile` estimates that sit at near-constant values (17.5, 75.0) across apps and phases, a sign of bucket interpolation | Measured | `span_search_request_p50_ms_by_cache_hit` true vs false, sessions-2/4 (search-svc, geo-svc) |
| search-svc's cache is 2.1x geo-svc's in sessions-8 (1.79 vs 0.84 GB) for a hit ratio 0.04 higher (0.56 vs 0.53). The ratio is 3.4x for +0.08 in memory-pressure and 3.8x (3.22 vs 0.84 GB) for +0.13 (0.60 vs 0.47) in devtest-overlap | Correlated | `span_cache_size_bytes` vs `span_cache_hit_ratio` phase means, sessions-8 / memory-pressure / devtest-overlap (n=3 phases, descriptive only; 5m rate window) |
| search-svc's extra cache is mostly one-off "novel" queries. The popular set is 40 queries × 8 MB ≈ 320 MB, and about 40% of queries are novel (`novel_ratio` 0.4, `popular_pool` 40) | Inferred | `load_summary.settings`. Confirm with a per-key hit-count histogram |
| Client p95 rose from about 81–105 ms (sessions-4) to 232–676 ms (sessions-8), max 899 ms. It was back to 91–111 ms in devtest-overlap | Measured | `load_summary` p95_ms / max_ms |
| `telemetry.write` p95 rose from about 20 ms to 153–254 ms: search-svc and geo-svc in sessions-8, page-cache-peak and memory-pressure, and lookup-svc in the latter two (168–254 ms). lookup-svc in sessions-8 reached only 38 ms | Measured | `span_telemetry_write_p95_ms[*]` phase means |
| page-cache-peak did **not** raise `Cached` (mean 5.26 GB, below 7.37 GB in sessions-8). It caused disk saturation: busy 73%, iowait 0.90 cores, major faults up to 39/s, latency p95 323–355 ms. nightly-batch also ran for most of this phase (about 1.9 cores), so the disk and CPU shares of the latency rise cannot be separated | Measured | `host_mem_cached_bytes`, `host_disk_io_busy_ratio`, `host_cpu_cores_by_mode[iowait]`, `host_major_faults_per_s`, `load_summary`; `connect_jobs` nightly-batch 18:51:37–18:53:30, `content_cpu_cores[nightly-batch]` phase mean 1.86 |
| No restarts in the window: no job for an always-on app started or ended inside it. nightly-batch ran twice, exit 0 | Measured | `connect_jobs` start/end times |
| Job queue: `default` max 1 item, age 0. Worker pool busy max 1 of 8 | Measured | `connect_queue_items_size[default]`, `connect_queue_items_age_seconds`, `connect_worker_pool_busy` |
| Host CPU peaked at 0.92, but session phases ran at only 0.04–0.12. The peaks match nightly-batch at about 2.0 cores and the page-cache I/O scenario. CPU stall peaked at 2.7% | Measured | `host_cpu_utilization_ratio` max / phase means; `content_cpu_cores[nightly-batch]` ≈ 2.0; `host_cpu_psi_waiting_ratio` max 0.027 |
| nightly-batch measured RSS 2.89 GB vs Connect-reported 29.7 MB (about 97x undercount). Reported CPU is 0 vs about 2 cores measured | Measured | `content_rss_bytes[nightly-batch]` max vs `content_reported_rss_bytes`; `connect_jobs` |
| lookup-svc shows two concurrently running jobs, each about 1.7 GB, so exporter RSS is 3.4 GB. This suggests the 1.5 GB dataset is held twice despite `max_processes=1` | Measured / Inferred | `connect_jobs` (`lookup-svc #1` mean 1.69 GB, `lookup-svc #2` 1.73 GB); `content_rss_bytes[lookup-svc]` ≈ 3.42 GB; span RSS ≈ 1.71 GB. Confirm with a per-PID listing |

## 3. One-page review

**Status: Amber.** The host is reliable today. Burst rejections on `lookup-svc` and an unbounded, non-reclaimable `search-svc` cache are the limits getting close.

**Findings**

1. **Load served.** Production volume was about 2,830 searches across three services, peaking at 8 sessions per service plus 12-way bursts. sandbox-dev added 214 searches from 6 sessions, and nightly-batch ran twice (about 112 s each) (`load_summary`, `connect_jobs`).

2. **Rejections.** `lookup-svc` rejected 19% of requests (76/399) in the burst phase, and Connect's counter confirms 76 with reason=capacity. This is the `max_conns_per_process=4` × `max_processes=1` ceiling; the host was lightly loaded at the time (`host_cpu_utilization_ratio` sessions-8 mean 0.12). No other service rejected or errored (`load_summary`; `connect_requests_rejected_since_window_start`).

3. **Memory headroom is shrinking and is not reclaimable.**
   - `MemAvailable` fell from 10.71 GB (sessions-1) to 5.20 GB (cooldown).
   - Page cache went from 7.55 GB to 0.83 GB; anonymous memory from 5.2 GB to 10.7 GB.
   - The reclaimable buffer is spent. The growth is application-cache anonymous memory: the search-svc, sandbox-dev and geo-svc caches total 5.83 GB of the 11.35 GB used at cooldown, with no swap behind it (`host_mem_*`, `span_cache_size_bytes`).

4. **The injected incident was absorbed.** `MemAvailable` bottomed at 0.82 GB (5%) with 0 OOM kills, 0 swap and memory stall of at most 0.08% in that phase (mean 0.04%). lookup-svc p95 stayed at 71 ms; search-svc max was 923 ms (`host_mem_psi_stalled_ratio`, `load_summary`).

5. **Caches.**
   - search-svc's cache grew without bound, 0.10 GB to 3.48 GB, to about 415 entries.
   - geo-svc stopped at its 0.84 GB cap with comparable hit rates (about 0.53 vs 0.56 in sessions-8).
   - The cache benefit is real: hits are about 4x faster (17.5 ms vs 76 ms p50, histogram estimates). The memory beyond geo-svc's cap buys a modest gain: search-svc's hit-ratio lead grew from 0.04 (2.1x the cache, sessions-8) to 0.13 (3.8x, devtest-overlap). This is a relationship across n=3 phases.
   - sandbox-dev duplicates search-svc's behavior at a 0.19–0.30 hit rate while holding 1.5 GB (`span_cache_*`).

6. **Who used the memory at cooldown** (11.35 GB used; the parts sum to host used by construction, since unattributed = used − attributed):

   | Consumer | Memory | Share |
   |---|---|---|
   | search-svc | 3.67 GB | 32% |
   | lookup-svc | 3.42 GB | 30% |
   | sandbox-dev | 1.69 GB | 15% |
   | geo-svc | 1.04 GB | 9% |
   | unattributed | 1.52 GB | 13% |

   nightly-batch adds a transient 2.9 GB while it runs (`content_rss_bytes`, `content_unattributed_rss_bytes`).

7. **CPU is not a constraint for interactive load.** In the busiest interactive phase (sessions-8) the whole host averaged about 0.47 cores (11.8% of 4; 1-min max 0.51), and the three services' measured CPU summed to about 0.34 cores. nightly-batch is the dominant CPU consumer at about 2.0 cores per run. Connect reports nightly-batch as about 30 MB and 0 CPU, which badly undercounts it (`host_cpu_utilization_ratio`, `content_cpu_cores`).

8. **Latency degrades under bursts and I/O contention, then recovers.**
   - Client p95 reached 613–676 ms in the burst phase and about 323–355 ms during the disk-saturation phase (73% busy).
   - The SQLite `telemetry.write` p95 rose about 8–12x, from about 20 ms to 153–254 ms (phase means; lookup-svc reached only 38 ms in sessions-8).
   - nightly-batch (about 2 cores) overlapped most of the disk-saturation phase, so disk and CPU effects are confounded there.
   - Latency returned to about 100 ms afterwards (`load_summary`, `span_telemetry_write_p95_ms`, `host_disk_io_busy_ratio`).

**Comparison with an earlier window:** not measurable. The bundle contains only this window.

**At 2x load (2x the highest concurrency, with `sandbox-dev` assumed moved off the host). All statements are projections; assumptions are stated.**

- **lookup-svc rejections.** Assumes the same burst shape. Bursts of about 24 against a limit of 4 would raise the rejection share well above 19%. Raising `max_processes` would mean each extra process holds the dataset again (about 1.7 GB each). Confidence: medium.
- **search-svc memory runway.** Assumes growth stays linear in search count.
  - The window added about 3.4 GB over about 950 searches, roughly 3.5 MB per search.
  - Moving sandbox-dev frees about 1.7 GB, giving about 6.9 GB available.
  - Reserving about 2.9 GB for the overlapping nightly-batch run leaves about 4 GB.
  - That is roughly 1,100 further searches before available memory nears zero. At 2x demand that runway is consumed about twice as fast.
  - Confidence: low, because the window is short and the per-search growth comes from synthetic `novel_ratio`.
- **CPU.** Interactive CPU would be about 1 core, plus 2 cores during batch runs, so about 3 of 4 cores at the overlap. This is tight but not saturated. Confidence: low; it assumes linear scaling.

**Risks**

- **Unbounded search-svc cache, no swap.** The next failure mode is an OOM kill. The likely victim is search-svc, the largest single process (3.67 GB at cooldown), followed by a cold cache. lookup-svc's 3.42 GB is split across two ~1.7 GB jobs (`connect_jobs`). This is a hypothesis; per-PID RSS / `oom_score` would confirm it.
- **lookup-svc single-process connection ceiling.** Rejections grow with burstiness, not with average load.
- **nightly-batch is invisible to Connect.** It needs about 2.9 GB and 2 cores; if it coincides with a memory spike it can push the host over.
- **Possible double-loaded lookup dataset.** About 1.7 GB may be wasted if two lookup-svc processes each hold it.
- **Disk-bound side activity.** In page-cache-peak, local disk I/O (73% busy) coincided with client p95 about 3x higher (323–355 ms) and telemetry writes about 10x higher. Backups or large file copies could do the same. nightly-batch ran in the same phase, so the disk-only share is not measurable with this data.

**Gaps that most reduce confidence**

- No earlier window to compare with, so trends cannot be stated.
- Only 3 one-minute points per phase, and 5-minute rate windows smear phase boundaries (for example the rejection and 503 carry-over).
- No per-content rejection label. Attribution of rejections to lookup-svc relies on the load generator.
- No per-PID breakdown to confirm the two-process lookup-svc / two-jobs-per-app observation.
- Worker startup and lifecycle spans are missing, and the Connect DB SQL latency metric is missing.
- No nightly-batch spans, and Tempo samples are truncated.

## 4. Gaps and next telemetry

- **A longer, repeated window** (days, with the same phases) to allow comparison with an earlier window and real cache growth per day. Distinct-query cardinality from production users would replace the synthetic `novel_ratio`.
- **Per-content rejection and queue metrics**, either a content_guid label on `requests_rejected_total` or a Connect per-app active-connections gauge. This would measure how close each app is to `max_conns_per_process`.
- **Per-PID or per-cgroup RSS** (and cgroup `memory.pressure` per content) to settle whether lookup-svc runs two dataset-holding processes, and to see which process would be the OOM victim.
- **Cache key-level hit counts** for search-svc to quantify how much of the 3.48 GB is never re-hit. This is the evidence needed to size a cap like geo-svc's.
- **The missing signals:** `db.sql.latency`, `worker.process.startup` and `worker.lifecycle` spans for cold-start cost and restart detection, plus nightly-batch instrumentation or reliance on the exporter only.
- **A swap or zram decision, plus `oom_score_adj` / memory limits per app**, so the next pressure event degrades predictably instead of ending in an OOM kill.

## Fact-check notes

Checked against `bundle/out/bundle.json` (series stats and per-phase means of the 1-min points, `start <= t < end`), `load_summary` (identical to `load/out/summary.json`), `connect_jobs` and `timeline`. Changes:

- **Answer:** "Queues stayed empty" became "near-empty (max 1 item, age 0)" (`connect_queue_items_size[default]` max 1, during both nightly-batch runs). "Almost all of the remainder is in-process cache" overstated it: caches are 5.83 of 11.35 GB used at cooldown. The sentence now says the *drop* in `MemAvailable` (5.5 GB) matches cache growth (5.4 GB). The 2x statement is now labeled as a forecast.
- **Rejection carry-over row:** the since-start counter is still rising in the 18:52–18:53 points, which fall inside page-cache-peak (71.5 → 76). "The cumulative count stops at 76" holds only from 18:53. load_summary shows 0 page-cache-peak rejections, so the row now names reporting lag as well as 5m-window carry-over.
- **Memory stall:** the memory-pressure "0.08%" was the phase max (0.00083), but the row cited the phase mean (0.00044 = 0.04%). Both are now given (evidence row and finding 4).
- **geo-svc plateau:** the cap was reached during sessions-4 and stayed flat for 5 phases, not 6.
- **search-svc vs geo-svc cache efficiency:** "4x the cache for +0.04 hit ratio" mixed phases. +0.04 is sessions-8, where the size ratio is 2.1x. At 3.8x (devtest-overlap) the gap is +0.13. Finding 5's "buys little extra hit rate" became "a modest gain".
- **Warm/cold p50:** added that 17.5 / 75.0 ms are histogram-quantile estimates (near-constant across apps and phases), so the 4.3x ratio is approximate.
- **Client p95 sessions-4:** 81–106 corrected to 81–105 ms (max is 105.4).
- **telemetry.write p95:** "153–254 ms in sessions-8, page-cache-peak and memory-pressure" left out lookup-svc in sessions-8 (38.5 ms). The range is now qualified per service, and finding 8's "to about 250 ms" now reads 153–254 ms.
- **page-cache-peak attribution:** nightly-batch (job 18:51:37–18:53:30, ~1.9 cores) overlapped most of this phase, so disk vs CPU effects on latency are confounded. Added to the evidence row, finding 8 and the disk risk. The disk risk's "about 3x, including telemetry writes" was wrong for telemetry writes (~10x).
- **CPU finding 7:** "at most about 0.47 cores" was the sessions-8 *mean* of whole-host utilization (0.1177 × 4). It is now labeled as such, with the 1-min max (0.51 cores) and the exporter service sum (~0.34 cores).
- **OOM-victim risk:** lookup-svc is not one large process (two ~1.7 GB jobs). It is now labeled as a hypothesis.
- **Attribution table:** the numbers are correct. Added that the parts sum to used memory by construction.

Verified unchanged: request totals (952 / 948 / 928, sandbox-dev 214), 76/399 rejections, `MemAvailable` min 0.82 GB / ratio 0.0498, cooldown 5.20 GB (31%) vs sessions-1 10.71 GB, page cache 7.55 → 0.83 GB, anon 5.2 → 10.7 GB, search-svc cache 0.10 → 3.48 GB (415 entries), hit-ratio ranges, the cooldown attribution (3.67 / 3.42 / 1.69 / 1.04 / 1.52 GB), nightly-batch 2.89 GB vs 29.7 MB (97x) and 0 reported CPU vs ~2 cores, CPU max 0.92 / PSI 2.7%, worker pool max 1 of 8, 0 swap / 0 OOM, no restarts in the window, and the forecast arithmetic (3.5 MB/search, ~1,100 searches of runway). Rejections are read from `connect_requests_rejected_since_window_start`, not from the lifetime `requests_rejected_total` count. Cached RAM is not treated as unavailable: the status rests on `MemAvailable`, PSI, swap and OOM.
