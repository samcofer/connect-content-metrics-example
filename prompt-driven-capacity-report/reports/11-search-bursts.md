# 11 Bursts of simultaneous searches

- Model: `claude-opus-5-5` (requested `us.anthropic.claude-opus-5-5`, provider `bedrock`)
- Bundle window: 2026-12-09T18:36:45Z to 2026-12-09T19:03:46Z (`bundle/out/bundle.json`)
- Input: compact bundle view (series stats plus per-phase mean/max/n)
- Generated: 2026-12-09T19:36:48Z
- Stop reason: `end_turn`; tokens: input 368, output 9476, cache read 132239

> AI-generated analysis of lab telemetry. Check every figure against the named series.

---
# 11 Do simultaneous searches hurt?

## Answer

Yes, at the service level. Not at the host level.

- **Latency.** In `sessions-8-concurrent-search` (in-flight up to 12 on search-svc), p95 search latency on search-svc and geo-svc roughly tripled server-side (coarse: spanmetrics histogram buckets) and rose about 6x at the client (load generator, exact). The `telemetry.write` p95 rose about 8x (spanmetrics; Tempo means rose 4–5x).
- **Rejections.** lookup-svc rejected 76 of 399 requests (19%) once it reached its 4-connection cap.
- **Cache hits.** Cache-hit requests, which do almost no work, slowed from about 24 ms to about 200 ms p95. That points to contention inside the single worker process, not a host resource shortage (hypothesis).
- **Host.** CPU stayed at about 12% of 4 cores, with CPU pressure-stall near 1%. There was no memory pressure stall of note and no OOM kill (the host has no swap configured, so swap is not a signal here).
- **Memory.** search-svc RSS and cache grew materially. By design that cache grows with distinct queries, so the growth most likely follows throughput rather than concurrency as such (hypothesis; this run cannot separate the two).

**Confidence: medium.** The direction is clear and consistent across the load generator, Connect, and the content spans (seen through both spanmetrics and Tempo, which are two views of the same spans, not independent sources). But the "many in flight" case is one 3-minute phase in one run, and it is confounded with 2.7x higher throughput.

## Evidence

| Statement | Kind | Source series and statistic |
|---|---|---|
| In-flight builds up only in sessions-8. Mean/max are 2.04/12 for search-svc, 2.01/8 for geo-svc and 1.25/4 for lookup-svc. Every other phase with spans has mean ≈1.0. | Measured | `tempo_search_inflight[...]` phase_stats (tempo, sample_truncated). The max is the raw run max (`stats.max`) 12 / 8 / 4; the largest 1-minute mean in sessions-8 is 2.39 / 2.08 / 1.28. |
| Host CPU utilization was 0.118 in sessions-8, vs 0.064 in sessions-4, 0.089 in devtest-overlap and 0.042 in cooldown. | Measured | `host_cpu_utilization_ratio` phase mean (prometheus) |
| CPU pressure-stall waiting was 0.0107 in sessions-8 vs 0.0046 in sessions-4. | Measured | `host_cpu_psi_waiting_ratio` phase mean |
| No memory stress in sessions-8. | Measured | `node_memory_MemAvailable_bytes` mean 8.05 GB; Cached 7.37 GB; memory PSI 8.6e-05; major faults 0.015/s; `host_oom_kills_increase` 0. `host_swap_total_bytes` is 0 (no swap configured), so "no swap use" carries no information. |
| search-svc CPU was 0.119 cores in sessions-8 vs 0.050 in sessions-4 (2.4x), while requests rose 401 vs 149 (2.7x). Per-request CPU is roughly flat. | Correlated (ratio of 2 phases, n=3 min each) | `content_cpu_cores[search-svc]` phase mean (exporter); `load_summary` requests |
| search-svc RSS was 2.11 GB mean (2.54 GB max) in sessions-8 vs 1.01 GB in sessions-4. Cache size was 1.79 GB vs 0.80 GB. | Measured | `content_rss_bytes[search-svc]`; `span_cache_size_bytes[search-svc]` phase mean |
| geo-svc cache was pinned at 838.9 MB (the cap). lookup-svc RSS changed by about +38 MB. | Measured | `span_cache_size_bytes[geo-svc]`; `content_rss_bytes[lookup-svc]` |
| lookup-svc rejected 76 of 399 requests in sessions-8. search-svc and geo-svc rejected 0. | Measured | `load_summary` sessions-8 |
| All 76 rejections happened during sessions-8. The Connect counter's 1-minute means climb 13.5 → 36 → 54 through sessions-8, reach 71.5 at 18:52 and stay at 76 from 18:53. Its final 76 matches the load generator's 76 exactly. The 18:52 rise is reporting lag, not new rejections: the load generator logged none after sessions-8. The non-zero 5-minute `increase` in page-cache-peak and memory-pressure-incident is window lag. | Measured | `connect_requests_rejected_since_window_start` (counter minus its value at window start, so the earlier lifetime rejections are excluded); `load_summary` shows rejected=0 in all other phases |
| Connect returned HTTP 503 at 0.144/s in sessions-8. That figure is a 5-minute `rate()` averaged over the phase, so it is diluted by the quiet preceding minutes. 76 rejections in 180 s is about 0.42/s, and the 503 rate stays non-zero (0.24/s) into page-cache-peak, which had no rejections. | Measured | `connect_http_requests_per_s[503]` phase mean (`rate(...[5m])`) |
| Worker pool busy was 0.58 mean (0.75 max of 1-minute means; the raw window max is 1.0) in sessions-8, vs 0 in sessions-1/2/4. It also reached 0.75 at 18:57, in memory-pressure-incident. Process count stayed at 8 and no restarts occurred. | Measured | `connect_worker_pool_busy[python-fastapi]`; `connect_process_count`; `connect_jobs` (no new job_key during window) |
| search-svc client p95 was 612.6 ms vs 105.4 ms, and p50 was 92.0 vs 22.7 ms. The cache-hit share was similar (59% vs 56%), so the shift is not explained by fewer cache hits. | Measured | `load_summary` sessions-8 vs sessions-4 |
| Server-side p95 rose to 279 ms (search-svc) and 262 ms (geo-svc) from about 96 ms, but lookup-svc only went from 97.5 to 101.8 ms. | Measured | `span_search_duration_p95_ms[...]` phase mean (spanmetrics, 5-minute window, so it smooths). These are `histogram_quantile` interpolations over buckets with bounds at 50 / 100 / 250 / 500 ms. The sessions-4 values sit in the 50–100 ms bucket and the sessions-8 values in the 250–500 ms bucket. A flat 97.5 ms (lookup-svc) means essentially every observation was in 50–100 ms. |
| Cache-hit p95 went from 24.2 to 212.9 ms (search-svc) and from 24.2 to 171.3 ms (geo-svc). | Measured | `span_search_request_p95_ms_by_cache_hit[cache_hit=true,...]`. The constant 24.2 ms is bucket interpolation (10 + 0.95 × 15): essentially every cache hit fell in the 10–25 ms bucket. |
| `telemetry.write` p95 went from 20.6 to 177.2 ms (search-svc), 18.7 to 153.0 ms (geo-svc) and 22.3 to 38.5 ms (lookup-svc). | Measured | `span_telemetry_write_p95_ms[...]` sessions-4 vs sessions-8 mean |
| Disk was not the bottleneck in sessions-8. | Measured | `host_disk_io_busy_ratio` 0.037; iowait 0.034 cores |
| The slowdown is serialization inside each single worker (event loop or GIL, and SQLite write locking), not host saturation. **To confirm:** per-request wait-vs-work timing, event-loop lag, SQLite lock-wait spans, and a repeat run with `max_processes>1`. | Inferred | Inferred from cache-hit slowdown plus low host CPU and disk |
| sandbox-dev was idle in sessions-8 (0.0038 cores, 0 span rate). | Measured | `content_cpu_cores[sandbox-dev]`; `span_search_request_per_s[sandbox-dev]` |
| nightly-batch overlapped only the last ~8 s of sessions-8: the run started 18:51:37 and the phase ended 18:51:45. That is one 1-minute point (0.43 cores, 89 MB). | Measured | `connect_jobs` `nightly-batch #2`; `content_cpu_cores[nightly-batch]` sessions-8 n=1 |

## Bucket table

**Buckets:**
- **0 in flight:** cooldown (no traffic, clean). idle-0 is shown for contrast but is contaminated by a nightly-batch run.
- **≈1 in flight:** devtest-overlap (in-flight mean 1.04–1.05; production load 4 sessions/svc, sandbox-dev busy). sessions-4 is the low-concurrency reference; it has no Tempo in-flight spans.
- **Many in flight:** sessions-8-concurrent-search.

Values are phase means of 1-minute points unless noted. "s-svc" = search-svc.

| Metric | 0: cooldown | 0: idle-0 (nightly-batch running) | ≈1: devtest-overlap | low ref: sessions-4 | many: sessions-8 |
|---|---|---|---|---|---|
| n minutes | 3 | 3 | 3 | 3 | 3 |
| n search spans, s / geo / lookup (Tempo, truncated sample) | none | 0 (see caveat) | ≈134 / 135 / 130 | 0 retrieved | ≈330 / 326 / 272 |
| In-flight mean / max, s-svc | n/a | n/a | 1.05 / ≥2 (1-min mean peak 1.07; raw max not in bundle) | n/a | 2.04 / 12 (raw run max) |
| Host CPU utilization | 0.042 | 0.310 | 0.089 | 0.064 | 0.118 |
| CPU pressure-stall waiting | 0.0043 | 0.0034 | 0.0057 | 0.0046 | 0.0107 |
| MemAvailable (GB) | 5.20 | 9.36 | 6.18 | 9.46 | 8.05 |
| Memory pressure-stall | ~0 | 0 | 0 | 0 | 8.6e-05 |
| CPU cores, s / geo / lookup | .009 / .008 / .004 | .008 / .005 / .004 | .052 / .052 / .045 | .050 / .044 / .045 | .119 / .118 / .101 |
| s-svc RSS (GB) / cache (GB) | 3.67 / 3.48 | 0.29 / 0.10 | 3.41 / 3.22 | 1.01 / 0.80 | 2.11 / 1.79 |
| Pool busy mean / max | 0 / 0 | 0 / 0 | 0.08 / 0.25 | 0 / 0 | 0.58 / 0.75 |
| Rejected requests (load gen, lookup-svc) | 0 | 0 | 0 | 0 | 76 / 399 |
| Client p95 ms, s / geo / lookup | none | none | 105 / 111 / 91 | 105 / 104 / 82 | 613 / 676 / 232 |
| `search.duration` p95 ms, s / geo / lookup (spanmetrics) | lagged | 235 / 234 / 98 | 97 / 97 / 98 | 96 / 96 / 98 | 279 / 262 / 102 |
| Cache-hit p95 ms, s / geo | lagged | 24 / 24 | 24 / 24 | 24 / 24 | 213 / 171 |
| `telemetry.write` p95 ms, s / geo / lookup | lagged | 25 / 10 / 21 | 21 / 22 / 23 | 21 / 19 / 22 | 177 / 153 / 38 |
| `telemetry.write` raw mean ms, s / geo / lookup (Tempo) | none | none (see caveat) | 10 / 10 / 10 | none | 49 / 43 / 30 |

**Caveats on the table:**
- **Cooldown span values.** Spanmetrics values in cooldown come from 5-minute rate windows spilling over from devtest-overlap. They are not real cooldown activity.
- **idle-0 span values.** idle-0 had no traffic (`load_summary` idle-0 is empty).
  - Its spanmetrics values (235 ms and so on) come from 5-minute windows that reach back before the bundle window, so they are not interpretable.
  - The 3 spans per app that `phase_stats` places in idle-0 sit in the 18:39 bucket, which covers 18:39:00–18:40:00. idle-0 ended at 18:39:45, so these are sessions-1 requests from its first 15 s.
  - idle-0 therefore has no Tempo span, in-flight or `telemetry.write` values of its own.

## Effect per metric

| Metric | Effect | Comment |
|---|---|---|
| Host CPU / CPU pressure | **Small** | Rose from about 6% to 12% utilization; pressure-stall about 1%. Far from limits. nightly-batch alone used more (idle-0 at 31%). |
| Host memory / reclaim / OOM | **Small, no pressure** | Change from sessions-4 to sessions-8: `MemAvailable` fell from 9.46 to 8.05 GB, matching AnonPages rising from 6.47 to 7.86 GB (`host_mem_anon_bytes`), mostly search-svc / geo-svc RSS growth. MemFree fell to 0.54 GB while Cached held about 7.4 GB and stayed counted as available. Memory PSI was 8.6e-05 with no OOM kills; no swap is configured. |
| Per-app CPU | **Small** | Scales roughly linearly with requests (2.4x CPU for 2.7x requests). No super-linear cost from concurrency is visible. |
| RSS / cache growth | **Material for search-svc**, but **not separable from throughput** | Correlated (one contrast, n=1): the search-svc cache grew about 1.26 GB across sessions-8 (0.99 → 2.24 GB) vs about 0.51 GB across sessions-4, about 2.5x for 2.7x the requests. That fits the design, where the unbounded cache grows with distinct queries (hypothesis). geo-svc is capped; lookup-svc is flat. |
| Process utilization | **Small–moderate** | Pool busy peaked at 0.75 as a 1-minute mean (raw window max 1.0), but there was no scaling headroom (`max_processes=1`) and no restarts. |
| Connections / rejections | **Material for lookup-svc** (19% rejected); **none** for search-svc and geo-svc | Rejection is the designed limit (`max_conns_per_process=4`) being hit. |
| `search.duration_ms` | **Material** for search-svc and geo-svc (p95 about 3x server-side, about 6x client-side) | **Small server-side for lookup-svc.** Its spanmetrics p95 stays inside the 50–100 ms histogram bucket (97.5 → 101.8), so it cannot resolve the change. Tempo `search.duration_ms` means were 78.8 ms in sessions-8 vs 56.8 ms in devtest-overlap (`tempo_search_request_ms[lookup-svc]`, truncated sample). Excess requests are rejected rather than queued in-process (hypothesis, consistent with the design). Its client p95 still rose to 232 ms. |
| `telemetry.write.duration_ms` | **Material** for search-svc and geo-svc (p95 about 8x, mean about 4–5x); **small** for lookup-svc (about 1.7x) | It is a local SQLite write with disk at 4% busy, so this is contention, not I/O capacity (hypothesis). |
| In-flight build-up | **Material** | Up to 12 concurrent requests in one search-svc worker; lookup-svc reached its cap of 4 (raw max; phase mean 1.25). |
| Other workloads | **Negligible confound** | sandbox-dev was idle. nightly-batch touched only the final ~8 s. |

**Comparator: concurrency is not the only cause of slowdown.** page-cache-peak (2 sessions per service, in-flight ≈1, disk 73% busy, 0 rejections) also showed latency inflation:
- **Client p95** was 355 / 327 / 323 ms for search / geo / lookup (`load_summary`). For lookup-svc that is above its sessions-8 figure of 232 ms.
- **Tempo means:** `search.duration_ms` 101 / 101 / 108.5 ms and `telemetry.write` 63 / 60 / 61 ms, vs about 43–57 and 10 ms in devtest-overlap.

The spanmetrics p95s for this phase (search-svc `search.duration` 391 ms, `telemetry.write` 238 ms) should not be used here. Their 5-minute windows reach back into sessions-8. For example, the spanmetrics request rate for search-svc is 1.53/s, while the load generator sent 70 requests in 180 s (about 0.39/s). Latency in these services is sensitive to host I/O contention as well as to concurrency (Correlated: one contrast).

## How far it generalizes

- **One occurrence.** The "many" case is a single 3-minute phase (n=3 one-minute points, about 270–330 retrieved spans per app) in one run.
  - Any "relationship" here is effectively one contrast, not a fitted trend.
  - No correlation coefficient is meaningful.
- **Confounding.** sessions-8 raised sessions (8 vs 4), added bursts of 12, and raised throughput 2.7x all at once. The data cannot separate the effect of simultaneity from the effect of volume.
- **Resolution.** One-minute points and 5-minute spanmetrics windows average bursts with the quiet time between them. The per-burst peak effect is likely larger than shown.
  - Tempo samples are truncated.
  - Tempo returned almost no spans for sessions-1/2/4 (at most 4 per app, all in the first ~75 s of sessions-1). So the clean "exactly one in flight" bucket has to borrow devtest-overlap, where sandbox-dev was also running.
  - **Histogram resolution.** Spanmetrics p95s are `histogram_quantile` interpolations over buckets with bounds at 10 / 25 / 50 / 100 / 250 / 500 ms. The "about 3x" server-side and "about 8x" `telemetry.write` ratios are therefore coarse. The true sessions-4 p95 can be anywhere inside its bucket. The load generator's client-side p95s are exact.
  - **Phase boundaries.** Phases start and end at :45, but 1-minute points cover [t, t+60 s). The 18:51 point counted in sessions-8 therefore includes the first 15 s of page-cache-peak, when the disk load had just started. Prometheus samples stop at :45, but Tempo spans run to :59.
- **Generalization.** The results apply to this configuration only:
  - one worker per app (`max_processes=1`);
  - an 8 MB result size;
  - a local SQLite write with no network latency;
  - a 4 vCPU host.
  
  They should not be extended to multi-process settings, writes to a remote store, or the 2x demand assumption beyond saying the direction is adverse.
  
  **Projected** (assumes the same configuration, the same burst pattern and roughly 2x the sessions-8 demand): lookup-svc rejections will grow, and search-svc / geo-svc tail latency will rise further. Magnitude is not estimable from one phase.
- **Repeated runs needed:**
  - at least 5 repeats of the concurrent phase with different seeds;
  - a dose-response sweep of burst size (1, 2, 4, 8, 12, 16) at fixed total request rate, to separate concurrency from throughput;
  - the same sweep with `max_processes` set to 2–3, to test the in-worker serialization hypothesis;
  - runs with nightly-batch deliberately overlapping and deliberately absent.

## Gaps and next telemetry

- **Per-span in-flight data.** Untruncated Tempo export of `search.inflight` per span would allow bucketing by actual in-flight count (0 / 1 / 2–4 / 5+) rather than by phase.
- **Low-concurrency spans.** Spans for sessions-1/2/4 are missing.
- **Wait vs work.** Split request time into wait and work inside the worker: event-loop lag or queue-wait spans, plus SQLite lock-wait time on `telemetry.write`. This would confirm or refute the contention hypothesis.
- **Rejections by content.** The Connect rejection counter has no content label. Attributing the 76 rejections to lookup-svc relies on the load generator.
- **Proxy queue time.** Connect proxy queue and connection timing per content would explain lookup-svc's client p95 of 232 ms against a server p95 of about 100 ms.
- **Resolution.** Sub-minute scraping (15 s) with 1-minute spanmetrics windows would resolve burst peaks.
- **Histogram buckets.** Finer `traces_span_metrics` / `search_duration` buckets between 10 and 500 ms (for example 15, 20, 30, 40, 75, 150, 200, 300 ms) would turn the bucket-bound p95s into usable figures.

## Fact-check notes

Every figure was re-derived from `bundle/out/bundle.json` by recomputing `phase_stats` the way the compact bundle view does, and from the load generator's `summary.json` and `timeline.json` (identical to the bundle copies). Request timestamps came from the load generator's `requests.csv`, and the histogram bucket bounds from Prometheus. Most numbers matched. Changes:

- **idle-0 Tempo values reattributed.** idle-0 had no traffic. Its 3 / 3 / 3 spans, in-flight 1 / 1 and `telemetry.write` 10 / 10 / 9 ms came from the 18:39 bucket, which holds the first sessions-1 requests (18:39:46 onward). Those cells were changed to none / n/a. The idle-0 spanmetrics caveat was corrected: the values come from pre-window rate windows, not from "about 3 spans".
- **page-cache-peak comparator.** The spanmetrics p95s it cited (391 / 238 ms) were carried over from sessions-8 by the 5-minute window. They were replaced with load-generator client p95s and Tempo means; the conclusion stands.
- **Rejection counter.** "Flat at 76 from page-cache-peak onward" was wrong. The counter is 71.5 at 18:52 and reaches 76 at 18:53. The load generator's last rejection was at 18:51:37, so the rise is reporting lag. The 76 matches the load generator exactly. The note also says why the window-start delta is used: it excludes earlier lifetime rejections.
- **503 rate.** Noted that 0.144/s is a 5-minute `rate()` phase mean. It understates the in-phase rate of about 0.42/s and stays non-zero into page-cache-peak.
- **Pool busy.** 0.75 is the maximum of 1-minute means, not "0.75 of a worker"; the raw window max is 1.0. The same 0.75 peak also appears in memory-pressure-incident.
- **Host memory effect.** Changed from "not measurable" to "small, no pressure": MemAvailable fell 1.41 GB, matching AnonPages rising 1.39 GB. Also noted that the host has no swap, so "swap 0" is not evidence.
- **lookup-svc server-side latency.** Changed from "not measurable" to "small". The spanmetrics p95 is stuck in one histogram bucket, while Tempo means rose from 56.8 to 78.8 ms.
- **Histogram artifacts.** Flagged that the constant 24.2 ms (cache hits) and 97.5 ms (lookup-svc) values are bucket interpolations (10–25 ms and 50–100 ms buckets), so the server-side ratios are coarse.
- **In-flight cells.** The devtest-overlap max "~1" was unsupported; its 1-minute mean peaks at 1.07, so at least one span had 2 or more in flight. The sessions-8 "12" is labeled as the raw run max.
- **Labels.** Labeled the cache-growth and in-worker-contention statements as hypotheses. Labeled the 2x-demand statement as a Projected with its assumptions. Dropped "independent sources", because spanmetrics and Tempo are views of the same spans. Changed "lookup-svc sat at its cap" to "reached" (phase mean 1.25). Changed "about 330 spans per app" to 270–330.
- **Phase boundaries and buckets.** Added caveats for the :45 phase boundaries against [t, t+60 s) buckets, and for the histogram bucket resolution.
