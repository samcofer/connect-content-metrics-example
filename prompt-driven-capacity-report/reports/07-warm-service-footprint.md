# 07 What the warm services hold at rest

- Model: `claude-opus-5-5` (requested `us.anthropic.claude-opus-5-5`, provider `bedrock`)
- Bundle window: 2026-12-09T18:36:45Z to 2026-12-09T19:03:46Z (`bundle/out/bundle.json`)
- Input: compact bundle view (series stats plus per-phase mean/max/n)
- Generated: 2026-12-09T19:35:22Z
- Stop reason: `end_turn`; tokens: input 446, output 12747, cache write 132239

> AI-generated analysis of lab telemetry. Check every figure against the named series.

---
# 07 What the warm services hold at rest

## Answer

At `idle-0` the three always-on services hold **3.94 GB of RSS, 23.8 % of the 16.55 GB host**, and use about **0.016 CPU cores**, which is negligible on 4 vCPU. Almost all of that memory is `lookup-svc`, at 3.40 GB. That figure is not one warm worker. The bundle shows **two Connect processes per app**, and both `lookup-svc` processes hold the ~1.7 GB dataset.

Under `sessions-*` load the CPU increment is small, about +0.04 cores at 4 sessions. The memory increment for `search-svc` and `geo-svc` is almost entirely in-process cache, and it is **retained after load stops**. At the start of `cooldown` the same "idle" services hold **8.13 GB (49 % of host)**, which is about 1.56 × the remaining `MemAvailable`.

What warmth buys in cold-start time is **not measurable in this bundle**: no restart and no startup span occurred in the window. The one measurable benefit is cache retention: a `search-svc` hit takes ~17.5 ms against ~76 ms for a miss.

Confidence:
- **High** for the RSS and CPU figures.
- **Medium** for the per-process decomposition, which relies on cross-matching `connect_jobs` and spans.
- **None** for cold-start cost.

## Evidence

| Statement | Kind | Source series and statistic |
|---|---|---|
| Each app has 2 processes throughout the window. Connect counts 8 FastAPI processes (4 apps × 2). | Measured | `connect_content_processes` = 2 in every phase (exporter); `connect_process_count[run_fastapi_app]` = 8; `connect_worker_pool_size` = 8 (prometheus) |
| Two jobs per app, started within ~5 s of each other at 18:33, before the window start (18:36:45). One job per app (the earlier-started one) ends exactly `idle_timeout` after start (status 2), at 19:23, after the window end (19:03:46), so both processes ran for the whole window. | Measured | `connect_jobs`: e.g. lookup `lookup-svc #1` 18:33:41 → 19:23:41 and `lookup-svc #2` 18:33:46 → running; search `search-svc #1` 18:33:17 → 19:23:18 |
| Both `lookup-svc` processes hold the dataset; the second process for search/geo is small. | Measured | `connect_jobs` mean memory: lookup 1.727 GB and 1.689 GB; search second job 77.8 MB; geo second job 78.2 MB |
| The exporter's RSS is the sum of the two processes. | Correlated (arithmetic check, 3 apps, idle-0) | lookup: span 1.709 GB + job 1.689 GB = 3.398 GB vs exporter 3.403 GB. search: 207 + 78 = 285 MB vs 285 MB. geo: 170 + 78 = 248 MB vs 251 MB |
| Idle CPU per app is 0.0035–0.009 cores. | Measured | `connect_content_cpu_cores` idle-0 / cooldown means (exporter) |
| `search-svc` cache grew from 12 to 415 entries (≈100.7 MB → 3.481 GB). | Measured (415); 12 is derived | `span_cache_size_bytes[8211…]` idle-0 100.7 MB, cooldown 3.481 GB; `tempo_resource_sample_cache_entries[8211…]` last = 415. 12 = 100.7 MB / 8.39 MB. The Tempo idle-0 mean is 6 because both processes emit samples (8 spans/min) and the second one reports 0 entries |
| Cache growth equals the count of misses × 8.39 MB. | Correlated (window totals, n = 1 window) | `load_summary` search-svc: 952 requests − 550 hits = 402 misses, against +403 cache entries |
| Main-worker RSS minus cache stays ~80–155 MB in every phase except `memory-pressure-incident` (~1,530 MB, the `/hog` allocation), so the `search-svc` "load increment" is cache, not per-request working memory. | Correlated (differences of phase means, n = 9 phases × 3 points) | `span_content_rss_bytes[8211…]` minus `span_cache_size_bytes[8211…]` phase means |
| `geo-svc` cache plateaus at 838.9 MB (100 entries, the 800 MiB cap) from `sessions-4` onward. | Measured | `span_cache_size_bytes[e31e…]` sessions-4 max through cooldown = 838.9 MB |
| `MemAvailable`: idle-0 mean 9.36 GB, sessions-1 mean 10.71 GB, cooldown 5.20 GB. | Measured | `host_mem_available_bytes` phase means (prometheus) |
| No cold start in the window: no new `job_key`, and no startup or lifecycle spans. | Measured | `connect_jobs` start times; `missing`: `tempo_worker_startup_ms`, `tempo_worker_lifecycle` |
| Cache hit vs miss latency for `search-svc`: p50 17.4 ms vs 76.0 ms. | Measured | `span_search_request_p50_ms_by_cache_hit[8211…]`, sessions-2 means |
| The duplicate process is a stale worker left from a pre-window restart or redeploy, kept alive until `idle_timeout` expired. | Inferred | Fits a job lifetime equal to `idle_timeout`. Measured in `connect_jobs`: both jobs of each pair started at 18:33, 4–5 s apart. The one that exited is the earlier-started job, `idle_timeout` after its own start, with mean CPU 0.0015–0.0018. That fits a worker that never served a connection better than one left over from an older generation. Confirm or refute from the Connect server log and job logs for 18:33. |

## Idle vs loaded table

RSS and CPU are from the exporter (`connect_content_rss_bytes`, `connect_content_cpu_cores`) as phase means, with n = 3 one-minute points per phase. Loaded figures are `sessions-1 / sessions-2 / sessions-4`, with `sessions-8-concurrent-search` in brackets. The increment column is `sessions-4` minus `idle-0`. Share is against MemTotal = 16.55 GB.

| App | Idle RSS: idle-0 → cooldown start | Idle CPU cores: idle-0 / cooldown | Loaded RSS | Loaded CPU cores | Increment (s4 − idle-0) | Share of host held at idle: idle-0 / cooldown |
|---|---|---|---|---|---|---|
| search-svc | 285 MB → **3,671 MB** | 0.0075 / 0.0090 | 336 / 567 / 1,006 (2,109) MB | 0.017 / 0.026 / 0.050 (0.119) | +721 MB, +0.042 cores | 1.7 % / **22.2 %** |
| geo-svc | 251 MB → 1,044 MB | 0.0045 / 0.0083 | 318 / 625 / 996 (1,305) MB | 0.019 / 0.017 / 0.044 (0.118) | +744 MB, +0.039 cores | 1.5 % / 6.3 % |
| lookup-svc | 3,403 MB → 3,418 MB | 0.0035 / 0.0043 | 3,399 / 3,400 / 3,410 (3,448) MB | 0.017 / 0.027 / 0.045 (0.101) | +7 MB, +0.042 cores | **20.6 %** / 20.7 % |
| **Total** | **3,939 MB → 8,133 MB** | 0.016 / 0.022 | | | | **23.8 % / 49.1 %** |

### Decomposition of idle RSS

Sources:
- Main worker: `span_content_rss_bytes` (prometheus).
- Cache: `span_cache_size_bytes`.
- Second process: `connect_jobs` mean memory.

| App | Main worker idle-0 | of which cache | Residual process floor | Second process | Main worker cooldown (cache) |
|---|---|---|---|---|---|
| search-svc | 207 MB | 101 MB (≈12 entries, pre-window) | ~106 MB | ~78 MB | 3,595 MB (3,481 MB cache) |
| geo-svc | 170 MB | 76 MB (≈9 entries) | ~95 MB | ~78 MB | 986 MB (839 MB cache) |
| lookup-svc | 1,709 MB | 0 | ~1,709 MB (dataset) | **~1,689 MB (dataset again)** | 1,735 MB (0) |

Points to note:

- **Measured:** even `idle-0` is not a clean baseline. Each cache already held entries from activity before the window.
- **Measured:** CPU under sessions rises with load, roughly 0.017 → 0.045 cores from 1 to 4 sessions. This is the real per-load cost and it disappears when load stops.
- **Measured:** memory does not disappear when load stops, except for the `/hog` allocations, which were released (geo 2.07 GB → 1.04 GB).

## Total cost of staying warm

**Measured, at `idle-0`:**
- **3.94 GB = 23.8 % of MemTotal.**
- That is **42 % of the idle-0 `MemAvailable` mean** (9.36 GB) and 37 % of the sessions-1 `MemAvailable` mean (10.71 GB). The idle-0 denominator is depressed by a `nightly-batch` run of 2.9 GB in the same phase (`connect_content_rss_bytes[nightly-batch]` idle-0).
- Retained cache is only ~0.18 GB of this.
- The duplicate second processes account for **~1.85 GB** (78 + 78 + 1,689 MB). That is about **11 % of the host**, and it is the largest single avoidable item.
- If each app had one process and an empty cache, the warm floor would be about 106 + 95 + 1,709 MB ≈ **1.9 GB (11.5 %)**. This is a derived figure, not a measured one.

**Measured, at `cooldown` start (no traffic):**
- **8.13 GB = 49.1 % of MemTotal**, against `MemAvailable` = 5.20 GB. The idle services hold **1.56 ×** the remaining headroom.
- Retained application cache is **4.32 GB** (search 3.48 GB + geo 0.84 GB), which is 26 % of host and 53 % of the warm footprint.
- This cache is anonymous memory inside the workers, so the kernel cannot reclaim it (rule 5).
- `sandbox-dev` adds another 1.69 GB on the same host. It is not production, but its cost is shared.

**CPU:** about 0.02 cores in total, about 0.5 % of 4 vCPU. Keeping workers warm costs memory, not CPU.

## The payoff

**Measured:** no cold start happened in the window.
- All eight FastAPI jobs started between 18:33:17 and 18:33:59, before the window opened.
- No new `job_key` appeared for any always-on app.
- `worker.process.startup` and `worker.lifecycle` spans returned 0 traces (`missing`).
- `connect_job_duration_p95_seconds` exists only for `nightly-batch` and for GUIDs of deleted earlier deploys, not for the three always-on apps. It sits at 288 s (282–288 s for one stale GUID). That value is `histogram_quantile` interpolating 95 % of the way through the 60–300 s bucket, not a measured duration, and it says nothing about startup.
- First-request latency after a new `job.key`, and the `lookup-svc` dataset load time, are therefore **not measurable with this data**.

**Inferred (weak):**
- A cold `lookup-svc` start must materialize ~1.7 GB of RSS.
- If that is read from disk at roughly the highest read rate seen in the window (`host_disk_read_bytes_per_s` max ≈ 131 MB/s, during the page-cache scenario), the load would take on the order of 10–15 s.
- We do not know whether the dataset is read or generated, so treat this only as a reason to measure.

**Measured, measurable benefit of staying warm: cache retention.**
- `search-svc` hit p50 is 17.4 ms against 76.0 ms for a miss (sessions-2). geo-svc is similar: 17.5 ms vs 75.7 ms.
- Hit ratio (`span_cache_hit_ratio` phase means): `search-svc` ~0.53–0.60 from `sessions-2` onward (0.70 in `sessions-1`); `geo-svc` ~0.39–0.53.
- **Projected** (assumes a restart empties the cache, and the hit/miss p50 gap and hit ratio stay as observed): a restart would add ~58 ms (76 − 17.5) to the ~40–60 % of requests that are currently hits, until the cache refills. For `search-svc`, the same retention is what drives unbounded growth.

**How to measure cold start:**
1. Restart each worker 10 or more times, or use a copy with `min_processes=0` and a short `idle_timeout`.
2. Record job start (`connect_jobs`), the first successful `/search` at the client (load generator), and the server first-request span.
3. Add an explicit `worker.process.startup` span with child spans for import and dataset load in `lookup-svc`.
4. Repeat with the dataset file both in and out of the page cache, because the pressure phase evicted page cache. `host_mem_cached_bytes` was ~7.5 GB through `sessions-4` and 6.8 GB at 18:54, then ~0.8 GB from 18:56 to the end of the window. Cooldown did not refill it.

## `search-svc`'s resting footprint depends on when you look

**Measured:** `search-svc` idle RSS was 285 MB at `idle-0` and 3,671 MB at `cooldown`. Both phases had no traffic; the difference is ×12.9 over ~25 minutes. Each miss adds one 8.39 MB entry that is never evicted (Correlated above).

By contrast:
- `geo-svc` baseline plateaus at about 0.84 GB of cache plus ~0.15–0.25 GB of process.
- `lookup-svc` is flat at its dataset size.

**Projected.** Assumptions:
- Miss rate stays at the `sessions-4` level: 65 misses in 180 s ≈ 3 MB/s.
- Result size stays 8 MB and the novel-query mix is unchanged.
- No restarts, no other growth, and `MemAvailable` starts from the cooldown value of 5.2 GB.

Under these assumptions `search-svc` would consume the remaining headroom in **~30 min** (28.6 min), and in **~15 min at 2× the `sessions-4` miss rate**. The `sessions-8-concurrent-search` phase already showed 164 misses in 180 s (`load_summary`: 401 requests − 237 hits), ≈7.6 MB/s, which gives ~11 min. The context's planning assumption (2× the highest concurrency exercised) would be shorter again. This rests on a single 180 s phase per rate. Under that same projection, a "baseline" for `search-svc` only means something if it comes with the worker's age and the number of distinct queries it has served.

## Gaps and next telemetry

- **Cold start is entirely unobserved.** Needed: a controlled restart test, `worker.process.startup` spans, a dataset-load child span in `lookup-svc`, and first-request latency per new `job_key` from the load generator.
- **Duplicate workers.** The cause of the second process per app is unknown. Check the Connect server log at 18:33 and the job details (launch reason, PIDs). Re-run with a single process per app to get a clean per-worker baseline.
- **`idle-0` is contaminated.** It has a pre-loaded cache of 101 and 76 MB and an overlapping `nightly-batch` run. Needed: an idle phase right after a fresh deploy with no batch run.
- **Thin samples.** Each phase has only 3 one-minute points and there is one run. The Tempo `search.request` and `telemetry.write` samples are truncated at 2,000 traces; the `content.resource.sample` series used here are not. Within-phase spread is large, e.g. `search-svc` `sessions-4` exporter RSS has a mean of 1,006 MB and a max of 1,200 MB. Repeat runs are needed before quoting increments with any stated precision.
- **Cache eviction and age.** Record `cache.entries` and process age on every resource sample to model `search-svc` growth against distinct queries over a longer window.

## Fact-check notes

I checked every figure against `bundle.json`, using per-phase mean/max over the 1-minute points with the same method as the compact bundle view, and against the load `summary.json` and `timeline.json` (identical to the bundle's copies). These all reproduce:
- the baseline table (RSS, CPU, totals, shares of the 16.55 GB MemTotal);
- the idle-RSS decomposition and the exporter = span + second-job arithmetic;
- the `connect_jobs` pairs, start times and `idle_timeout`-long lifetimes;
- the 8-process and 8-worker counts;
- the `MemAvailable` ratios (42 %, 37 %, 1.56×);
- the cache sizes, the 8.39 MB entry size, 952 − 550 = 402 misses against +403 entries;
- the hit/miss p50s, the ~13 s dataset-read estimate and the 28.6 min forecast.

Changes:

- **`geo-svc` increment:** +745 MB → +744 MB (995.6 − 251.4 MB, `content_rss_bytes[geo-svc]`).
- **Main-worker RSS minus cache (Evidence):** "~80–120 MB in every phase" was wrong. The phase-mean differences for `search-svc` are 80–153 MB, except `memory-pressure-incident` at ~1,533 MB (`/hog`). The conclusion that the load increment is cache still holds.
- **Job start range:** the last FastAPI job started at 18:33:59 (`sandbox-dev`), not 18:33:55.
- **`connect_job_duration_p95_seconds`:** "flat 288 s for every item … a histogram bucket bound" was imprecise. These series cover only `nightly-batch` and stale GUIDs, none of the always-on apps. One series ranges 282–288 s. 288 s is interpolation inside the 60–300 s bucket, not a bound. The bucket bounds were checked against the lab Prometheus `le` label values, which are not in the bundle.
- **Hit ratio:** "~0.53–0.60" fits only `search-svc` from `sessions-2` on. `geo-svc` is 0.39–0.53. The restart "+58 ms" bullet is a projection and is now labeled Projected with its assumptions.
- **Cache entries:** the "12 entries" start value is derived (100.7 MB / 8.39 MB). The Tempo idle-0 mean is 6 because both processes per app emit resource samples. The new-job end times (19:23) fall after the window end, which is now stated.
- **Projected:** "2× demand" is now stated as 2× the `sessions-4` miss rate. The observed `sessions-8` miss rate (164 / 180 s ≈ 7.6 MB/s → ~11 min) was added from `load_summary`.
- **Page cache:** "`Cached` 7.5 GB → 0.8 GB" in the pressure phase is now stated precisely (`host_mem_cached_bytes` 6.8 GB at 18:54 → ~0.8 GB from 18:56).
- **Disk read:** the 131 MB/s peak is a raw 15 s sample (the bundle's 1-minute max is 105 MB/s). It sits at 18:54:00, inside `page-cache-peak` (checked against the 15 s Prometheus series), so the attribution stands.
- **Thin samples:** the unsupported "±10–20 %" precision was replaced with an observed within-phase spread. "Tempo samples are truncated" applies to `search.request` / `telemetry.write` (2,000-trace cap), not to the `content.resource.sample` series this report uses.
- Not applicable: the report makes no `requests_rejected_total` claims. It does not treat page cache as unavailable; headroom is always `MemAvailable`.
