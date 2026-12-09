# 08 Cache cost and benefit

- Model: `claude-opus-5-5` (requested `us.anthropic.claude-opus-5-5`, provider `bedrock`)
- Bundle window: 2026-12-09T18:36:45Z to 2026-12-09T19:03:46Z (`bundle/out/bundle.json`)
- Input: compact bundle view (series stats plus per-phase mean/max/n)
- Generated: 2026-12-09T19:35:42Z
- Stop reason: `end_turn`; tokens: input 626, output 14687, cache write 132239

> AI-generated analysis of lab telemetry. Check every figure against the named series.

---
# 08 Cache cost and benefit

## Answer

- **Three in-process caches.** Three in-process application caches are observable through the `cache.size_bytes` span attribute.
  - `search-svc` and `sandbox-dev` grow without limit. Each cache miss adds about 8.4 MB of result.
  - `geo-svc` plateaus at exactly 838.9 MB (800 MiB, 100 entries) from `sessions-4` onward.
  - `lookup-svc` has no cache. It holds a flat ~3.4 GB, which appears to be the dataset resident in two processes.
- **Cost.** By cooldown, about 5.8 GB of the 16.5 GB host was resident, non-reclaimable cache memory:
  - `search-svc` 3.48 GB
  - `sandbox-dev` 1.51 GB
  - `geo-svc` 0.84 GB
- **Behavior under pressure.** During the memory-pressure incident none of these caches shrank. The OS page cache fell from 7.55 GB to 0.88 GB (phase means) with only small stalls and no OOM kills. Most of that drop happened before the incident, though:
  - the pre-existing page cache was displaced during `page-cache-peak` by the scenario's 8 GiB write;
  - the scenario's own file pages were freed when it deleted the file at phase end (18:54:46, before `/hog` started);
  - the incident itself reclaimed only a further ~0.25–0.5 GB (`Cached` 1-minute points 1.03 → 0.78 GB; scenario log 1,225 → 743 MiB).
- **Benefit.** A hit is about 4x faster than a miss (span p50 ~17.5 ms vs ~75 ms).
  - Hit rates top out near the load generator's structural ceiling of about 0.6.
  - `geo-svc`'s 0.84 GB LRU gets a hit rate (0.47–0.53) close to that of `search-svc`'s 3.5 GB unbounded cache (0.53–0.60). Once `geo-svc` is capped, the gap is 4–13 points.
  - So most of `search-svc`'s growth stores results that are never requested again.
- **Cache by design, not a leak.** `search-svc`'s growth matches its cumulative miss count almost exactly. Its RSS minus cache is:
  - 182–207 MB through `sessions-4`;
  - 190–192 MB in `devtest-overlap` and cooldown;
  - 250–318 MB in the burst and page-cache phases (transient);
  - 1.63 GB with `/hog` held.
- **No restart penalty measurable.** No restart happened in the window, so a cold-cache penalty cannot be measured directly.

**Confidence:**
- High for growth pattern, boundedness and page-cache reclaim.
- Medium for hit/miss latency, because it comes from bucketed span-metrics histograms.
- Low or not measurable for restart penalty.

## Evidence

| Statement | Kind | Source series and statistic |
|---|---|---|
| `search-svc` cache grows every phase and never falls: 100.7 MB (idle-0) → 154.5 → 377.5 → 799 → 1,791 → 2,598 → 2,842 → 3,221 → 3,481 MB (cooldown) | Measured | `span_cache_size_bytes[search-svc]` phase means (prometheus) |
| `search-svc` RSS: 285 MB (idle-0) → 1,006 MB (s4) → 2,109 MB (s8) → 4,472 MB (memory-pressure) → 3,671 MB (cooldown); window max 4.71 GB | Measured | `content_rss_bytes[search-svc]` phase means / max (exporter) |
| `search-svc` RSS minus cache is 182–207 MB from idle-0 to sessions-4, 318 / 250 MB in s8-burst / page-cache-peak, and 192 / 190 MB in devtest-overlap / cooldown. During the incident it is 1.63 GB, about 1.44 GB above the ~185 MB baseline. That fits the 1,500 MiB `/hog` held for 160 s (scenario log), and it is gone by devtest-overlap | Correlated (difference of two series per phase, n = 9 phases) | `content_rss_bytes` minus `span_cache_size_bytes`, phase means; `load/out/scenario-memory-pressure-incident.log` (not in bundle) |
| Cumulative `search-svc` misses (requests − cache_hits) = 17 + 34 + 65 + 164 + 28 + 35 + 59 = 402. Plus about 12 entries at idle-0 (100.7 MB / 8.39 MB) this gives ≈414 entries, vs 3,481 MB / 8.39 MB ≈ 415 entries at cooldown | Correlated (accounting identity, 7 phases) | `load_summary` per phase; `span_cache_size_bytes` last; `tempo_resource_sample_cache_entries` max/last = 415 |
| `sandbox-dev` cache was flat at 109.1 MB until devtest-overlap, then reached 1,510 MB (≈180 entries). That is +167 entries vs 214 − 47 = 167 misses in that phase | Measured + Correlated | `span_cache_size_bytes[sandbox-dev]`; `load_summary.devtest-overlap.sandbox-dev` |
| `sandbox-dev` RSS 279 MB → 1,692 MB (cooldown) | Measured | `content_rss_bytes[sandbox-dev]` phase means |
| `geo-svc` cache plateaus at 838.9 MB from sessions-4 (max) through cooldown, including the memory-pressure incident | Measured | `span_cache_size_bytes[geo-svc]` phase max/mean |
| `geo-svc` entries cap at 100. Phase means show 50 and max shows 100, consistent with averaging over two processes (see Gaps) | Measured (with caveat) | `tempo_resource_sample_cache_entries[geo]` max = 100, phase mean = 50 |
| `lookup-svc` cache = 0. RSS is flat at 3.40–3.45 GB; Connect shows two jobs of about 1.69 GB and 1.73 GB mean memory | Measured | `span_cache_size_bytes[lookup-svc]` = 0; `content_rss_bytes[lookup-svc]`; `connect_jobs` `lookup-svc #1` / `lookup-svc #2` |
| Hit p50 ≈ 16.2–17.6 ms vs miss p50 ≈ 75.6–77.2 ms (`search-svc`, `geo-svc`, sessions-2/4, devtest, cooldown). Hit p95 ≈ 24 ms vs miss p95 ≈ 99–154 ms. Cooldown had no traffic, so its values are the 5-minute rate window trailing devtest-overlap | Measured | `span_search_request_p50_ms_by_cache_hit` / `…p95_ms_by_cache_hit` phase means |
| `lookup-svc` (no cache) miss p50 = 75 ms, p95 = 97.5 ms, the same as other apps' misses | Measured | same series, `cache_hit=false`, `lookup-svc` |
| Client-side p50: `search-svc` 22.7–25.5 ms vs `lookup-svc` 63.7–64.9 ms (sessions-1 to s4, devtest) | Measured | `load_summary` p50_ms |
| Hit ratio, `search-svc`: 0.525 (s4), 0.564 (s8), 0.600 (memory-pressure / devtest); load-gen 84/149 = 0.56, 237/401 = 0.59, 87/146 = 0.60 | Measured | `span_cache_hit_ratio[search-svc]` phase means; `load_summary` |
| Hit ratio, `geo-svc`: 0.395 (s2), 0.491 (s4), 0.526 (s8), 0.466 (devtest); load-gen 209/398 = 0.53 (s8) | Measured | `span_cache_hit_ratio[geo-svc]`; `load_summary` |
| Hit ratio, `sandbox-dev`: 0.30 from `cache.requests` (the spanmetrics variant gives 0.32) vs 0.22 from load-gen (47/214) in devtest-overlap. The span series has only n = 3 one-minute points in the phase, and its in-phase max is 0.51. The sample is too thin, so prefer the load-gen count | Measured | `span_cache_hit_ratio[sandbox-dev]`, `span_cache_hit_ratio_spanmetrics[sandbox-dev]`; `load_summary` |
| Hit ceiling ≈ 0.6 because 40% of queries are novel (`novel_ratio` 0.4, `popular_pool` 40) | Inferred | `load_summary.settings`. Confirm with per-key hit counts from `/stats` |
| Page cache fell from 7.55 GB (idle-0 to s4) to 5.26 GB (page-cache-peak mean) to 0.88 GB (memory-pressure) | Measured | `host_mem_cached_bytes` phase means |
| The step from 6.78 GB (18:54 point) to 1.03 GB (18:55) is mostly the page-cache-peak scenario deleting its 8 GiB file at 18:54:46: `Cached` went from 6,432 MiB to 1,223 MiB before `/hog` began. The incident itself took `Cached` only from 1,225 MiB to 743 MiB (scenario log), or 1.03 → 0.78 GB in 1-minute points | Measured (scenario logs + bundle points) | `load/out/scenario-page-cache-peak.log`, `load/out/scenario-memory-pressure-incident.log` (not in bundle; cleanup does `rm -f` of the file); `host_mem_cached_bytes` points |
| `Inactive_file` fell from 7.41 GB to 0.78 GB over the same span | Measured | `host_mem_inactive_file_bytes` phase means |
| The reclaim came with low stall: memory PSI stalled mean 0.30% / max 0.56% (page-cache-peak, 1-minute points; raw 15 s window max 0.74%) and 0.044% / 0.083% (memory-pressure); no swap configured; 0 OOM kills; major faults ≤ 38.98/s | Measured | `host_mem_psi_stalled_ratio`, `host_swap_total_bytes` = 0, `host_oom_kills_increase` = 0, `host_major_faults_per_s` max |
| `MemAvailable` min = 0.82 GB (5.0%) during the incident; in-process caches did not shrink in that phase | Measured | `host_mem_available_bytes` min; `span_cache_size_bytes` (search 2,598 → 2,842 MB; geo constant) |
| `AnonPages`: 5.22 GB (sessions-1) → 10.72 GB (cooldown); `MemAvailable` 10.7 GB → 5.2 GB. The ≈5.5 GB rise ≈ cache growth (search +3.3, sandbox +1.4, geo +0.7 GB) | Correlated (difference, 2 phases) | `host_mem_anon_bytes`, `host_mem_available_bytes`, cache series |
| No always-on app restarted in the window: active jobs started 18:33, before the window start at 18:36:45, and no new `job_key` appears | Measured | `connect_jobs` |
| Under host contention, hit p95 inflates from 24 ms to 171–287 ms alongside `telemetry.write` p95 of 153–238 ms (`search-svc`, `geo-svc`, s8-burst to memory-pressure phase means). The hit advantage is partly masked. The inflation runs from 18:49 to 18:56 in 1-minute points and is back to 24 ms by 18:58. These series are 5-minute rate windows, so the memory-pressure phase mean (~186–230 ms) largely carries over from page-cache-peak. Client-side, `search-svc` / `geo-svc` p95 in memory-pressure is 105.7 / 99.4 ms (same as sessions-4), vs 612.6 / 676.2 ms (s8-burst) and 355.2 / 327.1 ms (page-cache-peak) | Measured + Inferred (the write sits inside the request path) | `span_search_request_p95_ms_by_cache_hit[cache_hit=true]`, `span_telemetry_write_p95_ms` (query `rate(...[5m])`); `load_summary` p95_ms |

## Cache table

| Cache | Owner | Policy | Growth pattern | Peak size | Hit rate | Hit vs miss latency | Judgment |
|---|---|---|---|---|---|---|---|
| Result dict | `search-svc` | Unbounded, never evicted | Monotonic every phase; +8.39 MB per miss; flat within cooldown only because traffic stopped (never fell) | 3.48 GB cache / 4.71 GB RSS max (with `/hog`) / 3.67 GB RSS at cooldown | 0.53–0.60 | Hit p50 ~17.5 ms, miss ~77 ms; client p50 ~23 ms | **Open-ended** (pays off per hit, but most bytes are never-reused novel results) |
| Result dict | `sandbox-dev` (dev-test) | Unbounded, same code as `search-svc` | Flat at 109 MB while idle; +1.4 GB in one 3-minute phase | 1.51 GB cache / 1.69 GB RSS | 0.22–0.30 (novel ratio 0.7) | Hit p50 ~17.5 ms, miss ~78.7 ms | **Open-ended**, lowest value per byte |
| LRU | `geo-svc` | Bounded by `CACHE_MAX_BYTES` = 800 MiB (100 entries) | Rises s1–s4, then flat at 838.9 MB | 838.9 MB cache / 2.21 GB RSS max (with `/hog`) / 1.04 GB at cooldown | 0.47–0.53 | Hit p50 ~17.5 ms, miss ~75.7 ms | **Capped but large**; nearly the same benefit as `search-svc` at a quarter of the bytes |
| None (static dataset) | `lookup-svc` | Fixed load at start-up | Flat, 3.40–3.45 GB (≈1.7 GB in each of two processes) | 3.45 GB RSS | n/a (all misses) | Every request ~75 ms p50 | Fixed baseline, not a cache. The apparent duplicate resident copy needs explaining |
| OS page cache | Kernel (host-wide) | Reclaimable | 7.55 GB at start. Displaced by the page-cache-peak 8 GiB write, then mostly freed when that scenario deleted its file at 18:54:46. ≈0.83 GB after the incident | 7.59 GB (`Cached` max) | Not measurable | Not measurable | **Pays for itself**: displaced/reclaimed with ≤0.56% stall (1-minute points; raw max 0.74%) and no OOM |

## Size over time (phase by phase)

All values are MB, phase means: cache from `span_cache_size_bytes`, RSS from exporter `connect_content_rss_bytes`.

| Phase | search cache | search RSS | RSS − cache | geo cache | geo RSS | RSS − cache | sandbox cache | sandbox RSS |
|---|---|---|---|---|---|---|---|---|
| idle-0 | 101 | 285 | 184 | 76 | 251 | 176 | 109 | 297 |
| sessions-1 | 155 | 336 | 182 | 140 | 318 | 178 | 109 | 280 |
| sessions-2 | 378 | 567 | 190 | 445 | 625 | 180 | 109 | 279 |
| sessions-4 | 799 | 1,006 | 207 | 787 | 996 | 209 | 109 | 279 |
| s8-burst | 1,791 | 2,109 | 318 | 839 | 1,305 | 466 | 109 | 279 |
| page-cache-peak | 2,598 | 2,848 | 250 | 839 | 1,173 | 334 | 109 | 279 |
| memory-pressure | 2,842 | 4,472 | 1,630 (`/hog`) | 839 | 2,068 | 1,229 (`/hog`) | 109 | 268 |
| devtest-overlap | 3,221 | 3,413 | 192 | 839 | 1,132 | 293 | 751 | 978 |
| cooldown | 3,481 | 3,671 | 190 | 839 | 1,044 | 205 | 1,510 | 1,692 |

What the table shows:
- **search-svc** has not stabilized. It grew at every phase in which it served misses, including the incident.
- **geo-svc** stabilized at the cap. Its transient non-cache overhead (466 MB in the burst phase) returned to about 205 MB.
- **Non-cache footprint.** The RSS figures include a second ~72–80 MB process per app (`content_processes` = 2). The per-worker non-cache footprint is therefore about 110 MB.

## The same data in two processes

- **What is observed.** `search-svc` and `sandbox-dev` run the same unbounded result cache in separate processes, totalling 3.48 + 1.51 ≈ 5.0 GB at cooldown.
  - Neither can serve the other's entries.
  - Whether the key sets overlap (for example the 40-query popular pool) is **not measurable**: no per-key data is in the bundle.
- **Inferred: lookup dataset loaded twice.** `lookup-svc`'s ~1.7 GB dataset appears to be resident twice.
  - Both lookup jobs report about 1.7 GB, against a single ~78 MB second job for the other apps. The exporter sum is 3.4 GB.
  - This conflicts with `max_processes=1` and is listed under Gaps.
- **Inferred: page cache duplicates nothing.** It is shared and reclaimable.

## Under memory pressure

**Measured:**
- `MemAvailable` fell to 0.82 GB (5%).
- `search-svc`'s cache kept growing (+244 MB phase-mean to phase-mean), and `geo-svc`'s held at 838.9 MB. Neither returned memory; only the `/hog` allocations were released afterwards.
- File pages fell instead: `Cached` went from 5.26 GB to 0.88 GB and `Inactive_file` from 4.85 GB to 0.78 GB (page-cache-peak → memory-pressure phase means).
  - Most of that is not reclaim under the incident. The page-cache-peak scenario deleted its 8 GiB file at 18:54:46, which took `Cached` from 6,432 MiB to 1,223 MiB before `/hog` started (scenario log).
  - Kernel reclaim during the incident took `Cached` only from 1,225 MiB to 743 MiB (scenario log), or 1.03 → 0.78 GB in 1-minute points.
- This came with small PSI stall, modest major faults (mean 4.2/s), no swap (none configured) and no OOM kills.

**Correlated:** the in-process caches are part of the ≈5.5 GB anonymous-memory floor that remains after load stops. Cooldown `MemAvailable` is 5.2 GB vs 10.7 GB in sessions-1.

**Observation on phase intent:** the page-cache-peak phase did not raise `Cached`; it was already at 7.55 GB from the start of the window and fell. That phase actually showed heavy disk I/O (busy 73%, iowait 0.9 cores) and higher latency. The scenario log shows why `Cached` did not rise: the 8 GiB write displaced the existing page cache rather than adding to it (`Cached` 6,497 → 3,878 MiB after the write, 6,432 MiB after re-reads).

## Hit ratio and hit vs miss latency

- **Per-request saving.** A hit saves about 58 ms at p50 and about 75 ms at p95 per request in uncontended phases.
  - The values 17.5 / 24.25 / 75 / 97.5 ms look like histogram-bucket interpolation, so treat them as about ±20%.
  - Tempo TraceQL for `search-svc` gives p50 15–25 ms in uncontended phases, which is consistent.
- **Diminishing returns (Inferred).** With 60% of queries drawn from a 40-query popular pool, about 40 × 8.4 MB ≈ 336 MB would capture almost the entire achievable hit rate.
  - `geo-svc`'s 100-entry LRU loses about 4–13 points of hit rate relative to `search-svc`'s up-to-415 entries, once `geo-svc` is capped. The gap is 3.8 / 5.7 / 8.3 / 13.4 points in s8-burst / page-cache-peak / memory-pressure / devtest-overlap (`span_cache_hit_ratio` phase means).
  - So the ~2.6 GB `search-svc` holds beyond `geo-svc`'s 0.84 GB buys roughly 0.04–0.13 hit ratio, about 2–8 ms of mean latency at 58 ms per miss.
  - The `geo-svc` data weakens the 336 MB estimate: its cap is 2.5x the popular pool and it still trails `search-svc`.
  - To confirm, export per-key hit counts from `/stats`.
- **Cold-cache penalty after restart: not measurable.**
  - There was no new `job_key` for any always-on app in the window.
  - `tempo_worker_startup_ms` and `tempo_worker_lifecycle` are missing.
  - Idle-0 miss p50 (~167 ms) and sessions-1 miss p50 (85 ms `search-svc`, 108 ms `geo-svc`) cannot be used. They are rate[5m] windows overlapping pre-window traffic, and `nightly-batch` was using about 2 cores during idle-0.
- **Projected of a restart's cost.** Assumptions: the same query mix; the popular pool is re-filled after about 40 misses; each miss costs about 58 ms extra.
  - A `search-svc` restart would add roughly 40 × 58 ms ≈ 2.3 s of total extra latency, spread over the first few minutes.
  - In exchange it would free about 3.1 GB net: the 3.48 GB cache, less the ~0.34 GB popular pool it re-fills.
  - At this workload, the cold penalty is small relative to the retention cost.

## Growth by design or a leak?

**Which app shows unbounded growth:** `search-svc`. `sandbox-dev` shows the same behavior whenever it is used.

**Evidence that this is an unbounded cache by design, not a leak:**
1. **Growth equals misses × result size.** Cumulative misses (402) plus the 12 starting entries ≈ 415 entries ≈ 3,481 MB. `sandbox-dev`'s +167 entries equals its 167 misses. A leak would grow with requests or time, including hits and idle periods; this does not.
2. **Non-cache RSS returns to baseline.** `search-svc` RSS minus `cache.size_bytes` is 184 MB at idle and 190 MB at cooldown, after 952 requests and 402 misses. It was transiently 250–318 MB in the burst and page-cache phases. The `/hog` excess (RSS minus cache 1.63 GB, ~1.44 GB above baseline) was fully returned.
3. **Growth stops with misses.**
   - `sandbox-dev` was flat at 109 MB for seven phases (idle-0 to memory-pressure) with no traffic.
   - `search-svc` added nothing in cooldown beyond trailing devtest misses: 3,383 MB max in devtest vs 3,481 MB.
4. **The same code with a cap plateaus.** `geo-svc` flatlines at exactly 800 MiB.

**Why it is still a capacity risk (Projected).** Assumptions: the generator's 40% novel-query ratio holds; there are 8.39 MB per novel result; no eviction; cooldown `MemAvailable` of 5.2 GB is the remaining headroom.
- At the sessions-4 miss rate (65 per 180 s ≈ 3 MB/s), the headroom is consumed in about 30 minutes.
- At 2x the sessions-8 rate (≈1.8 misses/s ≈ 15 MB/s), it is consumed in about 6 minutes.
- Real query distinctness is unknown, so this is an upper-bound illustration, not a prediction.
- Moving `sandbox-dev` off-host removes its 1.51 GB cache, the result of one 3-minute `devtest-overlap` phase with 6 sessions. That cache never shrinks and grows with every further novel dev query. The move does not change `search-svc`'s trajectory.

## Gaps and next telemetry

- **Two processes per app.** `content_processes` = 2 and `connect_process_count` = 8. For `lookup-svc`, both jobs hold about 1.7 GB.
  - This inflates exporter RSS and halves the Tempo phase means: `cache.entries` 207.5 vs 415, and `tempo_resource_sample_rss_bytes` is averaged with a ~72 MB process.
  - Needed: a per-PID breakdown in the exporter, and a Connect job-list check of why a second worker exists despite `max_processes=1`. The second job's `end_time` falls after the window end.
- **No restart in the window.** A cold-cache penalty needs a deliberate restart, plus `worker.process.startup` / `worker.lifecycle` spans (currently missing) and the first N `search.request` spans after the new `job.key`.
- **Bucketed latency histograms.** Exact hit/miss latencies need raw `search.duration_ms` per span split by `cache.hit`. Current Tempo samples are truncated and `lookup-svc` has no hit spans.
- **No per-key `/stats`.** Per-key hit counts are needed to prove the diminishing-returns hypothesis, and cross-app key overlap is needed for the duplication question.
- **Page-cache origin.** The 7.55 GB present at window start is unexplained. The scenario log explains why page-cache-peak did not raise it: the 8 GiB write displaced it. Needed: per-file or cgroup page-cache attribution (e.g. `memory.stat` `file` per cgroup). Scenario start/cleanup events should also go into the bundle, so a file deletion is not mistaken for reclaim.
- **Span metrics use 5-minute rate windows.** All `span_*` latency and hit-ratio series are `rate(...[5m])`, which is longer than a 3-minute phase.
  - Each phase mean therefore blends in about 2 minutes of the preceding phase.
  - Cooldown values come entirely from devtest-overlap traffic.
  - For per-phase attribution, use the client-side `load_summary` or recompute with `rate(...[1m])`.
- **Possible contamination from a prior deployment.** Stale series for guids not in inventory (stale-1, stale-2, stale-3, stale-4) appear only in idle-0 and were ignored.
- **Short sample.** Each phase has n = 3 one-minute points. Growth rates per phase rest on a single 3-minute run.

## Fact-check notes

I checked every figure against `bundle.json`, using per-phase mean/max from the 1-minute points with the same method as the compact bundle view. I also checked the load `summary.json`, the `timeline.json` and the scenario logs in `load/out/` (identical to the lab VM copies; the run completed all 9 phases). These all reproduce:
- the cache-size and RSS phase tables and every RSS − cache cell;
- the 8.39 MB entry size;
- 402 cumulative `search-svc` misses + 12 ≈ 415 entries, and the 167 `sandbox-dev` misses = +167 entries;
- the `geo-svc` 838.9 MB / 100-entry cap;
- the `lookup-svc` two-job split;
- the hit/miss p50/p95 buckets, the hit ratios and the load-gen fractions;
- `MemAvailable` min 0.82 GB (5.0%), the `AnonPages` / `MemAvailable` deltas, the PSI / major-fault / OOM / swap figures;
- disk busy and iowait;
- the TraceQL p50 range;
- both capacity forecasts (≈29 min, ≈6 min).

Changes:
- **Page-cache attribution (main correction).** The report credited the drop of 7.55 → 0.88 GB to kernel reclaim during the memory-pressure incident. The scenario logs and `page_cache_peak.sh` show otherwise:
  - the pre-existing cache was displaced by the page-cache-peak 8 GiB write;
  - most of the remainder vanished when that script `rm`'d its file at 18:54:46, before `/hog` (`Cached` 6,432 → 1,223 MiB);
  - the incident reclaimed only ~0.25–0.5 GB.

  I corrected this in the Answer, Evidence (new row), the per-cache table and Behavior under memory pressure, and updated the Gaps item.
- **Contention attribution.** The span series are `rate(...[5m])`, so the memory-pressure hit p95 (~186–230 ms) is largely carry-over from page-cache-peak. Client-side p95 in that phase was 105.7 / 99.4 ms. I also corrected the ranges:
  - hit p95 186–287 → 171–287 ms;
  - `telemetry.write` 189–254 → 153–238 ms. The old range mixed in `lookup-svc` (254 ms) inconsistently.

  I added a Gaps item for the 5-minute windows.
- **RSS minus cache.** "Stays flat at about 185–190 MB" overstated it: the s8-burst and page-cache-peak values are 318 and 250 MB. The `/hog` excess is 1.63 GB RSS − cache, or ~1.44 GB above baseline. "415 requests' worth of work" → 952 requests / 402 misses.
- **Numbers.**
  - Hit p50 17.2–17.5 → 16.2–17.6 ms.
  - `lookup-svc` client p50 63.7–67.1 → 63.7–64.9 ms (67.1 is s8-burst, outside the stated phases).
  - Sessions-1 miss p50 is 85 / 108 ms, not ~167 ms (that is idle-0 only).
  - PSI raw max is 0.74% (0.56% is the 1-minute max).
  - `sandbox-dev` idle phases: five → seven.
- **`sandbox-dev` hit ratio.** 0.30 is the `cache.requests` series, not spanmetrics (0.32). I flagged n = 3 as too thin.
- **Diminishing returns.** The `geo-svc` gap is 4–13 points after the cap, not 5–10. "Last ~3 GB buys 0.05 / 3 ms" → ~2.6 GB buys 0.04–0.13 / 2–8 ms. I noted that `geo-svc`'s data weakens the 336 MB estimate.
- **Projections.** Restart frees ~3.1 GB net, not 3.3. "1.5 GB per test session" → 1.51 GB after one 3-minute, 6-session phase, still growing. The `search-svc` "still rising at cooldown" → flat in cooldown because traffic stopped.
- **Not applicable.** The report makes no `requests_rejected_total` claims, and it never treats page cache as unavailable: headroom is `MemAvailable`. The stale-GUID note holds (rate series for those GUIDs are zero; gauges appear only in idle-0).
