# 15 What more load would do

- Model: `claude-opus-5-5` (requested `us.anthropic.claude-opus-5-5`, provider `bedrock`)
- Bundle window: 2026-12-09T18:36:45Z to 2026-12-09T19:03:46Z (`bundle/out/bundle.json`)
- Input: compact bundle view (series stats plus per-phase mean/max/n)
- Generated: 2026-12-09T19:38:16Z
- Stop reason: `end_turn`; tokens: input 441, output 15863, cache read 132239

> AI-generated analysis of lab telemetry. Check every figure against the named series.

---
# 15 What more load would do: 1.5x / 2x / 4x peak concurrency

## Answer

The first symptom is **`lookup-svc` rejections**, and they come from bursts, not from session count. In the bundle, each 12-request burst lost about 8 requests (12 minus the limit of 4), and steady sessions alone never caused a rejection (but sessions without bursts were only exercised up to 4 per service). Projected: at 1.5x, 2x and 4x with proportionally larger bursts, roughly 21–25% of `lookup-svc` requests would be rejected.

The first **host-level** failure is memory, driven by `search-svc`'s unbounded cache. Each cache miss adds about 8.4 MB that is never freed. Projected: after a `search-svc` restart (dev/test moved), the host can absorb only about 750–950 distinct queries before `MemAvailable` runs out; from the end-of-bundle state, with 3.48 GB already cached, far less remains (see the scenario table). Higher concurrency shortens the time to get there (roughly 10–12 / 7–9 / 3.5–4.5 minutes of sustained peak from a restart) but does not change the limit. With no swap configured, the outcome would be the OOM killer.

CPU stays well below 4 cores on average. At 4x it gets close to saturation during `nightly-batch` runs, and burst tail latency in the single-worker services grows to an estimated 2.5–3 s.

**Confidence:**
- **Medium** for the rejection and cache-growth mechanisms. The arithmetic reconciles closely with the counts.
- **Low** for the CPU and latency extrapolation, which rests on one burst phase of 3 one-minute points with synthetic queries.

## Evidence

| Statement | Kind | Source series and statistic |
|---|---|---|
| Highest exercised concurrency is 8 sessions per production service, plus 12 simultaneous searches every 20 s | Measured | `timeline` `sessions-8-concurrent-search`; `load_summary.settings` burst_size=12, burst_interval=20 |
| `lookup-svc` lost 76 of 399 requests (19%) in sessions-8. No rejections occurred in any other phase, including sessions-4 (144 requests) and devtest-overlap (141) | Measured | `load_summary` lookup-svc `rejected`; `connect_requests_rejected_since_window_start` (window delta of `requests_rejected_total`, not the lifetime counter) max = 76. Its sessions-8 phase max is 54; it reaches 76 at the 18:53 point, inside the page-cache-peak window, then stays flat. `load_summary` shows 0 rejections in page-cache-peak, so the late rise is most likely export/scrape lag and all 76 belong to sessions-8 |
| 9 bursts × (12 − 4) = 72 ≈ 76 rejected. Rejections ≈ (burst size − limit) per burst | Correlated (one phase, arithmetic reconciliation) | same as above |
| About 0.2 requests/s per session per service. Sessions-8: 288 steady + 108 burst ≈ 396 vs 399 observed | Correlated (n=4 phases, ratio) | `load_summary` lookup-svc requests: 36 / 73 / 144 / 399 (sessions-1/2/4/8) |
| Peak observed in-flight requests: search-svc 12, geo-svc 8, lookup-svc 4 | Measured (sampled, `sample_truncated`) | `tempo_search_inflight[*]` stats.max |
| Per-service CPU scales roughly with request rate, about 55–60 ms CPU per request (range 45–60 ms across the three services at sessions-4/8; 39–95 ms at sessions-1/2, where idle CPU dominates). search-svc: 0.0165 → 0.026 → 0.050 → 0.119 cores | Correlated (n=4 phases, per-phase means, ratio to request rate) | `content_cpu_cores[search-svc / geo-svc / lookup-svc]` phase means, sessions-1..8 |
| `nightly-batch` uses about 2.0 cores and 2.885 GB RSS per run. Connect reports 29.7 MB and 0 CPU for it | Measured (2 runs in the window, 2 one-minute points per run) | `content_cpu_cores[nightly-batch]` idle-0 mean 2.001 (n=2); `content_rss_bytes[nightly-batch]` max; `connect_job_memory_bytes[nightly-batch]` |
| search-svc cache grows monotonically: 0.10 → 0.15 → 0.38 → 0.80 → 1.79 → … → 3.48 GB, with no eviction in cooldown | Measured | `span_cache_size_bytes[search-svc]` phase means |
| Cumulative search-svc misses in the run = 402 (952 requests, miss fraction 0.42), on top of 12 entries (0.10 GB) cached before the window. (3.48 − 0.10) GB / 402 ≈ 8.4 MB per miss, i.e. 8 MiB, matching `size_mb=8`. Cross-check: 415 entries × 8 MiB = 3.48 GB | Correlated (totals, n=1) | `load_summary` search-svc requests − cache_hits summed over phases; `span_cache_size_bytes[search-svc]` idle-0 and last; `tempo_resource_sample_cache_entries[search-svc]` max = 415 |
| Overall miss fraction about 0.4 (hit ratio 0.53–0.60 under load) | Measured | `span_cache_hit_ratio[search-svc]` phase means |
| geo-svc cache plateaus at 838.9 MB (the 800 MiB cap) from sessions-4 onward. RSS 1.0–1.35 GB under load | Measured | `span_cache_size_bytes[geo-svc]`; `content_rss_bytes[geo-svc]` |
| lookup-svc RSS is flat: 3.40 GB idle, 3.45 GB at sessions-8 | Measured | `content_rss_bytes[lookup-svc]` |
| Each app runs 2 processes despite `max_processes=1`. 8 FastAPI processes exist in total. The second lookup-svc job (about 1.69 GB, CPU ≈ 0.0015) appears idle, and its end time equals start + `idle_timeout` | Measured | `content_processes[*]`=2; `connect_process_count`=8; `connect_worker_pool_size`=8; `connect_jobs` |
| The second process is a pre-restart worker kept alive by `idle_timeout`. This means the "3.4 GB" lookup baseline is about 2 × 1.7 GB | Inferred. Confirm with worker lifecycle and redeploy events (`tempo_worker_lifecycle` is missing) | `connect_jobs` (peaks 1.76 GB and 1.69 GB); `tempo_resource_sample_rss_bytes[lookup-svc]` ≈ 1.7 GB. That series is a mean over both processes' samples (8 samples/min = 2 processes × 4), so it supports "two processes of about 1.7 GB" only together with `connect_jobs` |
| Unattributed memory baseline is about 1.4–1.5 GB | Measured | `content_unattributed_rss_bytes` phase means outside the incident |
| Reclaimable page cache shrank from 7.55 GB to about 0.83 GB and did not return. At cooldown, `MemAvailable` (5.2 GB) is mostly `MemFree` (4.47 GB) | Measured | `host_mem_cached_bytes`, `host_mem_inactive_file_bytes`, `host_mem_free_bytes`, `host_mem_available_bytes` (cooldown) |
| No swap is configured. No OOM kills occurred. Memory PSI stall max 0.0074; `MemAvailable` min 0.82 GB | Measured | `host_swap_total_bytes`=0; `host_oom_kills_total`=0; `host_mem_psi_stalled_ratio` max; `host_mem_available_bytes` min |
| Burst tail latency: client max about 0.9 s and p95 0.61–0.68 s for search-svc and geo-svc in sessions-8, vs p95 about 0.10 s at sessions-4 | Measured | `load_summary` max_ms / p95_ms |
| A single worker serializes burst CPU: 12 requests × about 60 ms ≈ 0.72 s, close to the 0.9 s max | Inferred. Confirm with a per-request queue/wait span or Python thread/GIL profile | above |
| sandbox-dev cache grew 0.11 → 1.51 GB in devtest-overlap (6 sessions, novel ratio 0.7, 167 misses) | Measured | `span_cache_size_bytes[sandbox-dev]`; `load_summary` sandbox-dev |

## Projection table

Every row below is a **Projected**; assumptions A1–A10 apply. Basis for all scenarios: the highest observed level is 8 sessions per service with 12-request bursts. The request rate is modeled as 0.2 requests/s per session plus burst requests (9 bursts per 180 s). CPU is about 0.06 core-seconds per request.

| Estimate | 1.5x | 2x | 4x | Basis |
|---|---|---|---|---|
| Peak concurrent sessions per production service | 12 | 16 | 32 | Multiplier × 8 |
| Burst size (simultaneous /search per service) | 18 | 24 | 48 | Assumes bursts scale with concurrency (A3) |
| Steady-state mean in-flight per service | ≈0.15–0.25 | ≈0.2–0.3 | ≈0.4–0.6 | Little's law: 0.2 req/s × N × about 0.06–0.1 s service time |
| **lookup-svc** connection demand vs limit 4 | Bursts of 18 → about 14 rejected per burst | 24 → about 20 per burst | 48 → about 44 per burst | Rejections ≈ B − 4 per burst (fits 76 observed) |
| lookup-svc rejection share | ≈126 / 594 ≈ **21%** | ≈180 / 792 ≈ **23%** | ≈396 / 1584 ≈ **25%** | Per 180 s at peak. Without bursts, about 0% (no rejections seen with sessions only) |
| **search-svc / geo-svc** demand vs limit 50 | 18 + steady < 50: no rejections | 24 < 50: no rejections | 48 + steady ≈ 49–50: **at the limit; sporadic rejections possible** | Burst size vs `max_conns_per_process` |
| CPU per production service (average at peak) | ≈0.20 cores | ≈0.26 cores | ≈0.53 cores | Requests/s × 0.06 s |
| Host CPU, production + system (+ sandbox) | ≈0.8–0.9 cores (≈21%) | ≈1.0 cores (≈25%) | ≈1.8–1.9 cores (≈46%) | Sum of the above + about 0.15 system/monitoring (cooldown) + about 0.1 sandbox |
| Host CPU during a `nightly-batch` run | ≈2.8–2.9 / 4 (≈72%) | ≈3.0 / 4 (≈75%) | ≈3.8–3.9 / 4 (**≈95%, CPU PSI likely**) | + 2.0 cores (exporter) |
| Burst tail latency (max / p95, search-svc and geo-svc) | ≈1.1 s / ≈0.9–1.0 s | ≈1.4 s / ≈1.2 s | ≈2.9 s / ≈2.5 s | B × about 60 ms serialized in one worker. Low confidence |
| lookup-svc RSS | 1.7 GB per worker (3.4 GB while a stale worker lingers) | same | same | Flat across phases |
| geo-svc RSS | ≈1.1–1.4 GB | ≈1.2–1.5 GB | ≈1.4–1.8 GB | Cap 0.84 GB + about 0.2 GB base + transient results (about B × 8 MB) |
| search-svc cache growth rate at sustained peak | ≈3.3 req/s × 0.4 × 8.4 MB ≈ **11 MB/s (≈40 GB/h)** | ≈4.4 req/s → **15 MB/s (≈53 GB/h)** | ≈8.8 req/s → **30 MB/s (≈107 GB/h)** | Misses × 8.4 MB, never evicted |
| Distinct-query budget before `MemAvailable` ≈ 0 | ≈750–950 new cached results (≈6.3–8 GB) | same | same | 16.55 GB (`host_mem_total_bytes`) minus fixed, dev/test moved (A8): unattributed 1.5, lookup 1.75 (+1.7 stale), geo 1.4, search base 0.2, batch 2.9, about 0.8 kernel reserve |
| Time to exhaust that budget at sustained peak (fresh start) | ≈10–12 min | ≈7–9 min | ≈3.5–4.5 min | Budget ÷ growth rate. Starting from the end-of-bundle state (`host_mem_available_bytes` last 5.2 GB, minus 2.9 GB for the next batch run ≈ 2.3 GB, about 275 queries), about 3.5 / 2.6 / 1.3 min. Keeping the same 0.8 GB reserve used for the fresh-start budget leaves about 1.5 GB, i.e. about 2.3 / 1.7 / 0.9 min |
| Cache duplication with sandbox-dev (if still on host) | +1.5 GB already held; grows about 7.8 MB/s while its 6 sessions run | same | same | Key overlap with search-svc is **not measurable** |
| Reclaimable memory | Little remains once anonymous memory grows. After the incident, `Cached` stayed at about 0.83 GB | same | same | Page cache yields to anonymous growth; nothing reclaims the app cache |
| Overall risk | Rejections: certain under bursts. Latency: moderate. Memory: OOM within tens of minutes of sustained load without a cap | Same, faster | Rejections on lookup-svc, possibly search/geo; CPU contention during batch; OOM within minutes | |

## Assumptions

- **A1. Load shape.** Per-session demand stays at the synthetic 0.2 requests/s with 2–8 s think time. Request rate scales linearly with sessions, but concurrency per worker does **not**: steady in-flight stays below 1 because of think time.
  - All sessions are not simultaneous. Only bursts create simultaneity.
- **A2. Peak, not continuous.** Scenario concurrency is a peak. The "time to exhaust" figures assume that peak is sustained, which is a worst case.
  - Because the search-svc cache is never evicted, what really matters is **cumulative distinct queries since the last restart**, not the peak.
- **A3. Bursts scale with concurrency** (18 / 24 / 48). If burst size stays at 12, lookup-svc rejections stay at about 8 per burst, and search/geo never approach 50.
- **A4. Fixed miss fraction.** The miss fraction stays at about 0.4 (novel_ratio 0.4 plus a 40-query popular pool), and results are 8 MB each.
  - Real query distributions are unknown. A higher repeat rate would slow cache growth.
  - **Cache growth is linear in distinct queries.**
- **A5. CPU per request.** CPU per request stays constant at about 60 ms, the ratio of exporter `content_cpu_cores` to `load_summary` request rate at sessions-4/8. This is not a latency mix: span p50 latency is about 75 ms for misses and 17.5 ms for hits (`span_search_request_p50_ms_by_cache_hit`), which at the observed ~0.58 hit ratio would average only about 42 ms, so 60 ms is the conservative input. CPU is treated as linear in request rate, which is a sub-linear risk only if the hit ratio rises.
- **A6. One worker per service.** Each service keeps one active worker. Burst work inside that worker is serialized, which is the latency hypothesis.
- **A7. Batch schedule unchanged.** `nightly-batch` keeps its schedule (every 15 min in the lab) at 2 cores and 2.9 GB for about 90 s (the context figure; `connect_jobs` records 111–113 s per run). Exporter figures are used, not Connect-reported ones.
- **A8. Dev/test placement.** The estimates show dev/test both on and off the host. The 2x reference case assumes it moves, which removes about 1.5–1.7 GB plus its own growth slope.
- **A9. Fixed baselines.**
  - lookup-svc is about 1.7 GB per process.
  - The duplicate idle worker seen here (+1.7 GB) is treated as a transient left over after a restart, present for up to `idle_timeout` after each redeploy.
- **A10. Memory reserve.** Unattributed memory stays at about 1.5 GB, and about 0.8 GB is reserved for kernel and page-cache working set. No swap.

## First failure at each multiple, and what pushes it out

| Scenario | Breaks first | Then | Change that moves the point |
|---|---|---|---|
| 1.5x | **lookup-svc rejections**: about 14 per burst. This already happens at 1x with 12-request bursts | search-svc memory, if sustained (about 10–12 min of peak, or about 800 distinct queries); burst tail about 1 s | lookup-svc: raise `max_conns_per_process` from 4 to at least the expected burst (about 20). Per-request CPU is small (0.10 cores at sessions-8), so queueing in-process costs latency rather than errors. Alternatively, `max_processes=2`, but each process costs about 1.7 GB unless the dataset is shared (unknown). **Cap the search-svc cache** (LRU like geo-svc, e.g. 0.8–1.5 GB) |
| 2x | Same order: lookup-svc rejections about 23% of requests | Memory exhaustion about 7–9 min sustained, or 750–950 distinct queries; p95 about 1.2 s | As above. Moving sandbox-dev returns about 1.7 GB and removes a second unbounded growth slope. Avoid redeploys at peak, or shorten `idle_timeout`, so a stale 1.7 GB lookup worker is not resident |
| 4x | lookup-svc rejections about 25%, plus **search/geo bursts at the 50-connection limit** | CPU about 95% during batch runs (CPU PSI); burst tail about 2.5–3 s; OOM within minutes if the cache is uncapped | `max_processes=2–3` for search-svc and geo-svc to parallelize bursts. Do this **only after** capping the search-svc cache, because each process holds its own cache (2 × cap). Raise their connection limit above 50 or rely on more processes. Move `nightly-batch` off production peaks or onto the dev host. Consider a memory limit/alerting on the search-svc worker so it fails alone rather than via the host OOM killer |

**Additional notes:**
- Raising process counts on uncapped search-svc would multiply memory growth, not relieve it.
- The only change that removes the memory failure in every scenario is bounding the cache.

## Gaps and next telemetry

- **One burst phase only** (3 one-minute points). The rejection and latency relationship has n=1 for the burst condition. Run burst steps at 6, 12, 18, 24 and 48 to fit rejections and latency against burst size properly.
- **No per-request queue/wait time** inside workers. A wait-vs-service span attribute, or Connect proxy queueing, would confirm or refute the serialization hypothesis.
- **Connection counts are poorly sampled.**
  - `connect_job_connections` phase means are at most 0.78 (search-svc, sessions-8), and the highest one-minute point is 2.33, against 12 simultaneous requests per burst.
  - Tempo in-flight data is `sample_truncated`.
  - A per-content Connect active-connections gauge at 1–5 s resolution is needed to test the search/geo approach to the 50-connection limit at 4x.
- **Duplicate workers.** The cause of 2 processes per app is unexplained. `tempo_worker_lifecycle` and `tempo_worker_startup_ms` are missing; worker start/stop events would settle whether the 1.7 GB lookup duplicate recurs on every redeploy.
- **Real query cardinality is unknown.** The distinct-query budget depends on it. Production logs of distinct queries per hour, and result-size distribution, would convert the "750–950 queries" budget into hours.
- **search-svc / sandbox-dev overlap.** Cache-key overlap is not instrumented, so duplication is unmeasurable. Emitting a hashed key set or overlap count would close this.
- **Stale content GUIDs.** Several GUIDs (stale-1, stale-2, stale-3, stale-4, and stale-5 for an earlier `nightly-batch`) belong to an earlier deployment and are absent from the content inventory. Their span gauges (`span_cache_size_bytes`, `span_content_rss_bytes`) appear only in idle-0. Their Connect `connect_job_completions` and `connect_job_duration_p95_seconds` series stay non-zero until about 18:47 (sessions-4) as their 15-minute `increase`/`rate` windows age out. They were ignored, but they show that the series include a prior run.
- **Window length.** The window is about 27 minutes. Long-run behavior (fragmentation, GC, cache-eviction effects) is not measurable here.

## Fact-check notes

Checked against `bundle/out/bundle.json` (series stats and per-phase means recomputed from the 1-minute points), `load/out/summary.json` and `load/out/timeline.json`. Most figures matched. Changes:

- **search-svc misses: 408 corrected to 402.** `load_summary` requests − cache_hits summed over phases gives 402 of 952 requests (miss fraction 0.42). The 8.4 MB-per-miss figure was right, but only after subtracting the 0.10 GB (12 entries) cached before the window. 3.48 GB / 408 gives 8.5 MB, not 8.4. Added the `tempo_resource_sample_cache_entries` max (415 × 8 MiB = 3.48 GB) as a cross-check.
- **Rejection timing.** "Flat after sessions-8" was imprecise. `connect_requests_rejected_since_window_start` peaks at 54 inside the sessions-8 window and reaches 76 at the 18:53 point (page-cache-peak). `load_summary` shows 0 rejections in that phase, so all 76 are still attributed to sessions-8, with the late rise flagged as likely export lag. Also stated that the series is a window delta, not the lifetime counter.
- **A5 CPU decomposition.** The 75 ms / 17 ms figures are span p50 *latencies* by `cache_hit`, not CPU. Mixed at the observed hit ratio they give about 42 ms, not 60 ms. The 60 ms input is kept, but its actual source is now named: the CPU ÷ request-rate ratio.
- **Answer.** The "750–950 more distinct queries" budget applies from a `search-svc` restart, not from the end state, so this is now stated. The time-to-exhaust figures now give the table's ranges (10–12 / 7–9 / 3.5–4.5 min) instead of only the upper ends. Projections are labeled, and the answer notes that sessions without bursts were only tested up to 4 per service.
- **End-of-bundle exhaustion.** The 3.5 / 2.6 / 1.3 min figures reserve no kernel margin, while the fresh-start budget reserves 0.8 GB. Both versions are now shown (with the reserve: about 2.3 / 1.7 / 0.9 min).
- **Stale GUIDs.** "Appear only in idle-0" holds for the span gauges, but not for the Connect job series. Those stay non-zero until about 18:47 because of their 15-minute windows. Added stale-5 (an earlier `nightly-batch`) to the list.
- **Precision and labels.**
  - `connect_job_connections`: "means below 2.5" replaced with the actual figures (phase means ≤ 0.78, max point 2.33).
  - Per-request CPU range added.
  - n=2 points added for the `nightly-batch` figures.
  - `connect_jobs` batch duration (111–113 s) added next to the context's ~90 s.
  - The `tempo_resource_sample_rss_bytes` lookup figure is now flagged as a mean over both processes.
  - The scenario table is labeled as Projected.
