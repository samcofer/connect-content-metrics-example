# 10 How resource use scales with sessions

- Model: `claude-opus-5-5` (requested `us.anthropic.claude-opus-5-5`, provider `bedrock`)
- Bundle window: 2026-12-09T18:36:45Z to 2026-12-09T19:03:46Z (`bundle/out/bundle.json`)
- Input: compact bundle view (series stats plus per-phase mean/max/n)
- Generated: 2026-12-09T19:37:18Z
- Stop reason: `end_turn`; tokens: input 463, output 15504, cache read 132239

> AI-generated analysis of lab telemetry. Check every figure against the named series.

---
# 10 How resource use scales with sessions: `search-svc`, `geo-svc`, `lookup-svc`

## Answer

From 1 to 4 sessions, latency is almost flat for all three services and CPU stays small (at most 0.05 cores per app). CPU grows roughly linearly with request rate (about 0.012–0.014 cores per session, all apps, from a fixed base of about 0.004–0.008 cores). Client p95 stays near 100 ms (`search-svc`, `geo-svc`) and 71–82 ms (`lookup-svc`).

Memory does not scale with concurrency:
- **`lookup-svc`** is a fixed ~3.4 GB at every level.
- **`geo-svc`** cache climbs until its LRU cap (~839 MB) is reached during `sessions-4`, then flattens. RSS still rose 1.00 → 1.31 GB at s8, outside the cache.
- **`search-svc`** RSS keeps climbing. Its cache size tracks the cumulative number of cache misses × ~8 MB, so it grows with elapsed demand (distinct queries), not with the number of concurrent sessions.

The bend is at the 8-session + burst level, and it differs by app:
- **`lookup-svc`** rejected 76 of 399 requests (19%) at its 4-connection limit. Its median latency is unchanged, so the cause is the connection limit, not CPU or memory.
- **`search-svc` and `geo-svc`** had no rejections, but client p95 jumped about 6× (to 613 and 676 ms) while host CPU was about 12% and memory was clean. The likely cause is queueing inside each single worker during the 12-request bursts (hypothesis).

Confidence: **medium**. The direction is clear and internally consistent, but each level is one 3-minute phase. The 8-session level also mixes "8 sessions" with "bursts", so the two effects cannot be separated.

## Evidence

| Statement | Kind | Source series and statistic |
|---|---|---|
| Host CPU per phase (mean): s1 4.2%, s2 4.8%, s4 6.4%, s8 11.8%. idle-0 is 31% because a `nightly-batch` run was active. | Measured | `host_cpu_utilization_ratio` phase means; `content_cpu_cores[nightly-batch]` idle-0 mean 2.0 cores (exporter) |
| Host used memory: s1 5.84 → s2 6.24 → s4 7.09 → s8 8.50 GB. MemAvailable: 10.71 → 10.32 → 9.46 → 8.05 GB. | Measured | `host_mem_used_bytes`, `host_mem_available_bytes` phase means (prometheus) |
| MemFree fell 3.02 → 0.54 GB from s1 to s8, while Cached stayed ~7.4–7.6 GB (Inactive_file ~7.2–7.4 GB). Major faults ≈ 0 and memory PSI ≤ 0.0001. Page cache was reclaimable and caused no pressure. | Measured | `host_mem_free_bytes`, `host_mem_cached_bytes`, `host_mem_inactive_file_bytes`, `host_major_faults_per_s`, `host_mem_psi_stalled_ratio` phase means |
| The s1→s8 drop in MemAvailable (2.66 GB) is close to the RSS growth of `search-svc` + `geo-svc` (2.76 GB). | Correlated | Difference of phase means, n = 2 levels, arithmetic only |
| `search-svc` cache max: 0.10 → 0.22 → 0.48 → 0.99 → 2.24 GB (idle → s8). | Measured | `span_cache_size_bytes[search-svc]` phase max (prometheus) |
| Cumulative `search-svc` misses through s1 / s2 / s4 / s8 were 17 / 51 / 116 / 280, × 8 MiB ≈ 0.14 / 0.43 / 0.97 / 2.35 GB. The cache already held 0.10 GB at idle-0 (before any window traffic), so in-window growth (phase max − 0.10) was 0.12 / 0.38 / 0.89 / 2.14 GB: 82–91% of the prediction at every level. Phase max is a 1-minute mean, so it understates the end-of-phase value. Cache size follows cumulative distinct queries. | Correlated | `load_summary` (requests − cache_hits) summed over phases vs `span_cache_size_bytes[search-svc]` phase max minus idle-0; n = 4 levels, arithmetic |
| `geo-svc` cache reaches 838.9 MB in s4 and stays there. Cumulative misses through s4 (128 × 8 MiB) exceed the cap. | Measured / Correlated | `span_cache_size_bytes[geo-svc]` s4 max, s8 mean = 838.9 MB; `load_summary` |
| `lookup-svc` RSS is 3.40–3.45 GB at every level (+45 MB, +1.3%). Its cache is 0. | Measured | `content_rss_bytes[lookup-svc]` phase means (exporter); `span_cache_size_bytes[lookup-svc]` = 0 |
| Each app runs **2** processes / 2 live Connect jobs, not 1. `lookup-svc` has both jobs at ~1.7 GB, so its host footprint is ~3.4 GB. The exporter value matches Connect's reported RSS. | Measured | `content_processes` = 2 at all levels; `connect_process_count[run_fastapi_app]` = 8; `connect_jobs` shows two overlapping job_keys per app (e.g. lookup `lookup-svc #2` mean 1.727 GB and `lookup-svc #1` mean 1.689 GB); `content.resource.sample` arrives at 8 spans/min (2× the 15 s cadence) |
| Per-app CPU slope over 5 levels (OLS of phase mean vs sessions): `search-svc` 0.0141, `geo-svc` 0.0141, `lookup-svc` 0.0119 cores/session. Intercepts ≈ −0.002 (`geo-svc`) to 0.003 cores. | Correlated | `content_cpu_cores[*]` phase means, n = 5 levels, least squares |
| For `search-svc`, a fit on levels 0–4 predicts 0.091 cores at 8 sessions; 0.119 was observed. The bursts add load above the linear trend: s8 had 401 requests against ~296 expected from 8 sessions at the s1–s4 rate of ~37 per session, and 9 bursts × 12 = 108. | Correlated | Same series, n = 4 (fit), 1 (check); `load_summary` requests; arithmetic |
| `lookup-svc` rejected 76 of 399 requests in s8 and 0 elsewhere. Connect's counter also reaches 76, but only in later phases because of reporting lag. | Measured | `load_summary.sessions-8-concurrent-search.lookup-svc.rejected` = 76; `connect_requests_rejected_since_window_start` (all `python-fastapi` content, not per app) s8 max 54, page-cache-peak max 76, flat at 76 to the end of the window |
| 9 bursts (180 s / 20 s) × (12 − 4 allowed) = 72 expected excess connections, against 76 rejected. | Correlated | Burst settings in `load_summary.settings` and timeline notes; arithmetic, single phase |
| Client p95 at s8: `search-svc` 612.6, `geo-svc` 676.2, `lookup-svc` 231.6 ms (s4: 105.4 / 103.5 / 81.5). p50 for `lookup-svc` is unchanged (64.2 → 67.1 ms). | Measured | `load_summary` p50_ms / p95_ms |
| Server span p95 at s8 (TraceQL): `search-svc` 323, `geo-svc` 328, `lookup-svc` 257 ms (s4: 115 / 116 / 82). | Measured | `tempo_search_request_ms_traceql[p=0.95]` phase means (tempo) |
| Cache-hit p95 rose 24 → 213 ms (`search-svc`) and 24 → 171 ms (`geo-svc`) at s8, while cache-hit p50 stayed 17–19 ms. Hits skip the search compute, so the tail is consistent with waiting behind other work (see the hypothesis row). | Measured | `span_search_request_p95_ms_by_cache_hit[cache_hit=true]` and `span_search_request_p50_ms_by_cache_hit[cache_hit=true]` phase means |
| `search.inflight` at s8: mean ≈ 2.0 (`search-svc`, `geo-svc`) and 1.25 (`lookup-svc`). Window max 12 / 8 / 4. `lookup-svc` never exceeds its limit of 4. | Measured | `tempo_search_inflight[*]` s8 mean, stats.max (tempo, sample truncated) |
| CPU PSI waiting at s8 was 0.0107, against ~0.004 at s1–s4. There was no host CPU saturation. | Measured | `host_cpu_psi_waiting_ratio` phase means |
| `telemetry.write` p95 rose ~20 → 177 ms (`search-svc`), 153 ms (`geo-svc`) and 38 ms (`lookup-svc`) at s8. | Measured | `span_telemetry_write_p95_ms[*]` phase means |
| The `search-svc` / `geo-svc` latency bend is caused by in-worker queueing: one Python worker serving bursts of 12 simultaneous requests, plus SQLite write contention. | Inferred | Confirm with per-request queue-wait spans or sub-second CPU sampling per worker, and SQLite lock-wait timing. Refute if per-request CPU time itself grew. |

## Level table

**Field definitions**
- **CPU**: `connect_content_cpu_cores` phase mean, in cores (exporter).
- **RSS**: `connect_content_rss_bytes` phase mean, in GB, summed over the app's 2 processes (exporter).
- **Cache**: `span_cache_size_bytes` (max across the app's processes); phase mean, with phase max in brackets, in GB.
- **Latency**: client p50/p95 from `load_summary`; server p95 from TraceQL (tempo).
- **Rejections**: from `load_summary`.

**Host**

| Level | Host CPU | Host used / avail (GB) |
|---|---|---|
| idle-0 (0)¹ | 31%¹ | 7.19 / 9.36¹ |
| s1 (1) | 4.2% | 5.84 / 10.71 |
| s2 (2) | 4.8% | 6.24 / 10.32 |
| s4 (4) | 6.4% | 7.09 / 9.46 |
| s8 + bursts (8) | 11.8% | 8.50 / 8.05 |

**`search-svc`**

| Level | CPU | RSS / cache (GB) | p50 / p95 client · p95 server (ms) | Rejected |
|---|---|---|---|---|
| idle-0 (0) | 0.008 | 0.29 / 0.10 | no traffic | – |
| s1 (1) | 0.017 | 0.34 / 0.15 (0.22) | 25 / 107 · 95 | 0 |
| s2 (2) | 0.026 | 0.57 / 0.38 (0.48) | 25 / 98 · 121 | 0 |
| s4 (4) | 0.050 | 1.01 / 0.80 (0.99) | 23 / 105 · 115 | 0 |
| s8 + bursts (8) | 0.119 | 2.11 / 1.79 (2.24) | **92 / 613 · 323** | 0 |

**`geo-svc`**

| Level | CPU | RSS / cache (GB) | p50 / p95 client · p95 server (ms) | Rejected |
|---|---|---|---|---|
| idle-0 (0) | 0.005 | 0.25 / 0.08 | no traffic | – |
| s1 (1) | 0.019 | 0.32 / 0.14 (0.22) | 92 / 102 · 95 | 0 |
| s2 (2) | 0.017 | 0.62 / 0.45 (0.55) | 90 / 97 · 122 | 0 |
| s4 (4) | 0.044 | 1.00 / 0.79 (**0.84 cap**) | 24 / 104 · 116 | 0 |
| s8 + bursts (8) | 0.118 | 1.31 / 0.84 | **93 / 676 · 328** | 0 |

**`lookup-svc`** (no cache)

| Level | CPU | RSS (GB) | p50 / p95 client · p95 server (ms) | Rejected |
|---|---|---|---|---|
| idle-0 (0) | 0.004 | 3.40 | no traffic | – |
| s1 (1) | 0.017 | 3.40 | 65 / 71 · 67 | 0 |
| s2 (2) | 0.027 | 3.40 | 64 / 76 · 66 | 0 |
| s4 (4) | 0.045 | 3.41 | 64 / 82 · 82 | 0 |
| s8 + bursts (8) | 0.101 | 3.45 | 67 / **232 · 257** | **76 / 399 (19%)** |

¹ idle-0 host numbers include one `nightly-batch` run: 2.0 cores and 2.89 GB (`content_cpu_cores` / `content_rss_bytes[nightly-batch]`, exporter). They are not a clean always-on baseline. A second `nightly-batch` run started at 18:51:37, 8 s before s8 ended, so one 1-minute point (0.43 cores, 89 MB) falls in the s8 phase stats. The host CPU point for that minute (12.3%) is not above the previous minute (12.7%), so the s8 host figures are essentially unaffected.

**Process count and in-flight requests**

| Level | Processes per app | Connect `worker_pool_busy` (mean / max) | `search.inflight` s/g/l (mean; window max) | Connect job connections s/g/l (max) |
|---|---|---|---|---|
| idle-0 | 2 / 2 / 2 | 0 / 0 | n/a | 0 / 0 / 0 |
| s1 | 2 / 2 / 2 | 0 / 0 | not measurable² | 0 / 0 / 0 |
| s2 | 2 / 2 / 2 | 0 / 0 | not measurable² | 0 / 0 / 0.17 |
| s4 | 2 / 2 / 2 | 0 / 0 | not measurable² | 0.17 / 0 / 0 |
| s8 | 2 / 2 / 2 | 0.58 / 0.75 | 2.0 / 2.0 / 1.25; 12 / 8 / 4 | 2.3 / 1.8 / 0.33 |

² In the Tempo sample, span counts for s1–s4 are 0, apart from a single `geo-svc` span in s1 (`sample_truncated: true`), so `search.inflight` is not available for those levels. `connect_http_inflight_requests` is 0 at every level and is not informative.

## Base cost vs per-session cost

Five levels have per-app data, so simple slopes are fitted (n = 5, OLS on phase means). Host-level fits exclude idle-0 because of the `nightly-batch` contamination, leaving n = 4.

**`lookup-svc`**
- **Fixed:** ≈ 3.40 GB RSS on the host (2 workers × ~1.7 GB RSS each, holding the ~1.5 GB dataset; the per-worker average is ~1.70 GB per `tempo_resource_sample_rss_bytes`). One of the two is an idle duplicate (see Gaps).
- **Increment:** memory +45 MB over the whole range, effectively zero. CPU 0.0119 cores/session, intercept ≈ 0.003.
- **What drives it:** nothing about memory is concurrency-driven. The binding resource is connection slots, not RAM or CPU.

**`geo-svc`**
- **Fixed:** ≈ 0.25 GB at idle, of which ~0.08 GB is cache.
- **Increment:** CPU 0.0141 cores/session. RSS grows +0.07, +0.31 and +0.37 GB at s1, s2 and s4 until the cache hits its cap in s4, then +0.31 GB more at s8 with the cache flat.
- **What drives it:** RSS is driven by cumulative misses, bounded at 839 MB of cache. The non-cache RSS rose ~0.18 → ~0.47 GB. One plausible explanation is transient 8 MB result buffers in flight during bursts and allocator fragmentation (hypothesis; it needs a per-worker heap breakdown).

**`search-svc`**
- **Fixed:** ≈ 0.29 GB at idle (0.10 GB cache).
- **Increment:** CPU 0.0141 cores/session. A formal RSS-vs-sessions slope is ~236 MB/session (n = 5), but **this slope is not meaningful**: RSS growth is mostly cache, and cache growth tracks cumulative misses × 8 MiB (82–91% of that prediction at each of n = 4 levels, after subtracting the 0.10 GB cached before the window). It would keep rising at constant concurrency as long as new queries arrive.

**Host**
- Used memory rose ~0.38 GB/session (OLS on s1–s8 phase means, n = 4; the s1→s8 endpoint slope is the same). Almost all of that is the two cache-holding apps.
- Unattributed memory stays at ~1.4–1.5 GB (`content_unattributed_rss_bytes`), so it is fixed.

**CPU per request** (Correlated, phase-mean CPU ÷ `load_summary` requests/180 s): gross figures range 0.04–0.10 core-seconds across apps and levels and fall as load rises, because the idle base is spread over more requests. For example, `search-svc` s1 used 0.0165 cores for 0.21 req/s (0.080 core-s), and s8 used 0.119 cores for 2.2 req/s (0.053 core-s). After subtracting the idle-0 base, all three apps sit at ~0.044–0.052 core-s per request at s4 and s8 (s1–s2 are noisier, 0.03–0.07). CPU demand therefore scales with request rate. The 1-minute host CPU never exceeded ~13% from s1 to s8 (idle-0 reached 49% from `nightly-batch`).

## Where it bends

**`lookup-svc` bends first, at s8, through the connection limit.**
- Rejections went from 0 to 76 (19%).
- Measured `search.inflight` window max was exactly 4 (truncated Tempo sample), the `max_conns_per_process` value.
- Median latency is unchanged (64 → 67 ms). The higher p95 reflects bursts that saturated the 4 slots.
- CPU (0.10 cores) and memory (+1%) did not move meaningfully.
- The rejection count matches burst arithmetic (≈ 72 expected).

**`search-svc` and `geo-svc` bend at s8 through latency, not rejections.**
- p95 rose ~6× client-side and ~3× server-side.
- Cache hits also slowed from 24 to about 200 ms.
- CPU is not the cause at host level: 12% utilization, PSI ≈ 1%.
- Memory is not the cause: 8 GB available, no major faults or stalls, no swap.
- The connection limit is not the cause: 50 slots, against an observed max inflight of 12 and 8.
- Most likely cause (hypothesis): queueing inside the single serving worker when 12 requests arrive at once, plus SQLite write contention (`telemetry.write` p95 ~20 → 177 ms). One-minute CPU averages would hide short per-burst saturation of one core.

**Nothing bends between s1 and s4.** Latency and rejections are flat, so the knee lies somewhere between 4 sessions and "8 sessions + 12-request bursts". Because s8 changes two things at once, the data cannot say whether 8 steady sessions without bursts would bend.

## How much to trust it

Each level is one 180 s phase, giving three 1-minute points per series, from a single run with one seed.

- **Request counts are small.** Per app per level they are 35–37 (s1), 72–79 (s2), 140–149 (s4) and ~400 (s8). A p95 from 35 requests is effectively the second-highest value.
- **The s8 behavior rests on 9 bursts.** That is enough to show the effect, not to estimate a stable tail.
- **The level means are confounded with time.** Cache growth is cumulative, and the run order (0 → 1 → 2 → 4 → 8) is never repeated or reversed.
- **idle-0 is contaminated** by the `nightly-batch` run.
- **Server p95 values are coarse.** The TraceQL quantiles sit on or near exact power-of-two durations (67.1, 134.2 and 536.9 ms appear repeatedly as phase maxima), so they are interpolated within wide buckets. That is why server p95 at s2 (121–122 ms) is above client p95 (97–98 ms), which a server span inside the client request cannot really be. Read them as direction, not as precise values.
- **The 5-minute rate windows lag phase boundaries.** For example, rejections and 503 rates appear in later phases, and some idle-0 span quantiles reflect traffic from before the window.
- **What this means for the conclusions:**
  - The fitted slopes (n = 5 or 4 levels, one point at a different regime) are indicative only.
  - The qualitative findings have medium-to-high confidence: `lookup-svc` memory is fixed, `geo-svc` plateaus, `search-svc` grows with distinct queries, and `lookup-svc` hits its connection limit first.
  - The exact knee location and the per-session increments have low confidence.

## Gaps and next telemetry

- **Duplicate workers.** Every app shows 2 processes and 2 live jobs, despite `max_processes=1`. `connect_jobs` narrows it (Measured): in each pair, the job started 4–5 s earlier at 18:33 had a peak CPU fraction of 0.01 (against 0.25–0.61 for its twin), a mean memory of only ~78 MB for `search-svc` and `geo-svc` (1.69 GB for `lookup-svc`, the dataset loaded at start-up), and ended exactly `idle_timeout` after it started. So requests were not split between the two: one worker served everything and the other sat idle until `idle_timeout`. About half of `lookup-svc`'s 3.4 GB "fixed" footprint was therefore this idle duplicate. Why Connect started two workers is not in the bundle. Lifecycle spans (`tempo_worker_lifecycle`, `worker.process.startup`) are missing. Next: Connect per-process connection counts, and the worker start/stop audit log.
- **Concurrency without bursts.** Run an 8-session phase without bursts, plus repeated or randomized levels (for example 6 and 8 steady), to locate the knee and separate sessions from bursts.
- **Per-burst resolution.** Collect sub-second or 5 s per-worker CPU, and a `queue_wait` span attribute or server time-in-queue, to test the in-worker queueing hypothesis. Add SQLite lock-wait timing for `telemetry.write`.
- **`search.inflight` for s1–s4.** The Tempo sample was truncated. Use un-sampled spanmetrics or a Prometheus gauge of in-flight requests per content GUID.
- **Connect's own measurements.** Connect's in-flight gauge (`connect_http_inflight_requests`) is always 0, and `connect_db_sql_latency_p95_ms` is missing. These would confirm that Connect's proxy was not itself the source of delay.
- **Cache measured against distinct queries.** Collect `cache.entries` per process; the current tempo average across 2 processes halves it. Count distinct queries per phase from the load generator, so cache size can be expressed per distinct query rather than inferred from misses.
- **Longer phases.** Use 10–15 minutes per level, several runs, and a clean idle baseline with no batch job scheduled, so that p95 rests on hundreds of requests per level.

## Fact-check notes

All figures were rechecked against `bundle/out/bundle.json` phase stats (1-minute points, `start <= t < end`), `load_summary`, `connect_jobs` and the timeline. Host CPU and memory, per-app CPU and RSS, cache, client and server latency, inflight, rejection, worker-pool and job-connection values in the tables were correct. Changes:

- **Answer:** "CPU ... almost flat" from s1 to s4 replaced. Per-app CPU roughly tripled (0.017 → 0.045–0.050 cores) but stayed small. `lookup-svc` client p95 range corrected from 70–80 to 71–82 ms.
- **Answer, `geo-svc`:** it is the cache that flattens at the cap, not RSS. RSS rose 1.00 → 1.31 GB at s8 (`content_rss_bytes`).
- **Cache vs misses:** the original compared cumulative misses with the absolute cache size and claimed a "match within ~5%, n = 4". But 0.10 GB (12 entries × 8 MiB) was already cached at idle-0, and only s4/s8 were shown. Recomputed for all 4 levels: in-window growth is 82–91% of misses × 8 MiB. The relationship holds, but not to within 5%.
- **CPU intercepts:** `geo-svc`'s OLS intercept is −0.002, not within "0.001–0.003".
- **Host used-memory slope:** 0.38 GB/session (OLS n = 4 and endpoint), not ~0.35.
- **CPU per request:** "roughly constant at ~0.05–0.08" was too narrow. Gross values span 0.04–0.10 core-s and fall with load. After subtracting the idle base, they are ~0.044–0.052 at s4/s8. The "never exceeded ~13%" claim now excludes idle-0 (48.6% max).
- **Cache-hit row:** the inference "so they were waiting behind other work" was labeled Measured. It is now stated as consistent with the hypothesis, with the hit p50 (17–19 ms) added as the observed part.
- **s8 CPU fit row:** added the request-count arithmetic behind "bursts add load" (401 vs ~296 requests; 9 × 12 = 108 burst requests).
- **Rejections:** noted that `connect_requests_rejected_since_window_start` aggregates all `python-fastapi` content. The report already reads it as an increase since window start, not as a lifetime count.
- **Footnote 1:** added the second `nightly-batch` run (job start 18:51:37), whose first minute falls in the s8 phase stats. It has no visible effect on s8 host CPU.
- **Footnote 2:** `geo-svc` has one sampled span in s1, so the count is not 0 for every app.
- **Sample size:** added the caveat that the TraceQL p95 values are bucket-interpolated (they sit on 67.1 / 134.2 / 536.9 ms), which explains server p95 > client p95 at s2.
- **Gaps, duplicate workers:** the bundle does answer part of the question. `connect_jobs` shows one job per app idle (peak CPU 0.01) that exited `idle_timeout` after start, so requests were not split. The fixed-baseline text for `lookup-svc` now points to this, and the loose "1.7 GB dataset" wording is now per-worker RSS.
- Not changed, but read with care: the 72-vs-76 burst arithmetic ignores slots that steady sessions held during bursts, and the 4-connection window max for `lookup-svc` comes from a truncated Tempo sample.
