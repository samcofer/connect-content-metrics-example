# 12 Noisy neighbors

- Model: `claude-opus-5-5` (requested `us.anthropic.claude-opus-5-5`, provider `bedrock`)
- Bundle window: 2026-12-09T18:36:45Z to 2026-12-09T19:03:46Z (`bundle/out/bundle.json`)
- Input: compact bundle view (series stats plus per-phase mean/max/n)
- Generated: 2026-12-09T19:37:50Z
- Stop reason: `end_turn`; tokens: input 386, output 13952, cache read 132239

> AI-generated analysis of lab telemetry. Check every figure against the named series.

---
# 12 Noisy neighbors

## Answer

Competition between the Connect apps themselves was weak in this window. The one clear cross-workload effect on service quality came during the `page-cache-peak` window, and it is confounded. In that window three things overlapped: the second `nightly-batch` run (≈2 cores, ≈2.9 GB), the host-level file write/re-read (disk ≈73 % busy, ≈0.9 cores iowait) and a growing `search-svc` cache. At the same concurrency as `sessions-2`, client p95 for all three production services rose 3.4–4.3×.

The dev/test overlap had no measurable latency or CPU effect on production. Its cost was memory: it used ≈1.2–1.4 GB of headroom that was not returned in cooldown.

The deepest host-memory squeeze was the `memory-pressure-incident` (MemAvailable min 0.82 GB). Even then, client latency stayed near baseline and nothing restarted or was OOM-killed.

`lookup-svc` rejections (76) came from its own 4-connection limit during the bursts, not from another app.

Confidence:
- **Medium** for "no meaningful competition between the always-on services".
- **Low** for attributing the `page-cache-peak` slowdown to `nightly-batch` rather than the disk scenario.

## Evidence

| statement | kind | source series and statistic |
|---|---|---|
| `nightly-batch` ran twice: 18:36:27–18:38:18 (`idle-0`; it started 18 s before the window opened at 18:36:45) and 18:51:37–18:53:30 (last ~8 s of `sessions-8`, then ~1m45 of `page-cache-peak`). | Measured | `connect_jobs` start/end, job_keys `nightly-batch #1`, `nightly-batch #2` |
| The batch measured ≈2.0 cores and 2.885 GB. Connect reports 29.7 MB and 0 CPU (≈97× undercount on memory). | Measured | `content_cpu_cores[nightly-batch]` `idle-0` mean 2.001, `page-cache-peak` max 1.997. `content_rss_bytes[nightly-batch]` max 2.885 GB (exporter). `content_reported_rss_bytes[nightly-batch]` 29.67 MB. `connect_jobs` peak_memory 29.7 MB |
| Batch run 1 coincides with a ≈2.8 GB anon/used bump. It came out of MemFree. There was no page-cache reclaim and no CPU stall rise. | Measured | `host_mem_anon_bytes` `idle-0` max 7.98 GB vs `sessions-1` mean 5.22 GB. `host_mem_free_bytes` 3.09 → 0.27 GB (18:36 → 18:37). `host_mem_cached_bytes` `idle-0` 7.55 GB (flat). `host_cpu_psi_waiting_ratio` `idle-0` mean 0.0034 vs `sessions-1` 0.0040 |
| No cross-app latency effect is measurable in `idle-0`, because no searches ran there. The `idle-0` miss p50s (167 ms search, 166 ms geo, 181 ms sandbox, vs ≈75–76 ms in `sessions-2`/`sessions-4`) come from 5 m rate windows over requests made before the window opened. | Measured | `span_search_request_p50_ms_by_cache_hit[cache_hit=false]` `idle-0` means, query `rate(...[5m])`. `load_summary` `idle-0` has no requests. `span_search_request_per_s[sandbox-dev]` is 0 from 18:41, so all sandbox spans predate 18:36. `tempo_search_request_ms_count` `idle-0` is one point (18:39 bucket, 3 spans); those are `sessions-1` requests from 18:39:46 |
| During `page-cache-peak`, host CPU, CPU PSI, iowait, disk busy and major faults were all at window highs. | Measured | `host_cpu_utilization_ratio` max 0.87. `host_cpu_psi_waiting_ratio` max 0.0255. iowait mean 0.90 cores. `host_disk_io_busy_ratio` mean 0.73. `host_major_faults_per_s` mean 20.1, max 27.7 |
| Page cache was reclaimed in `page-cache-peak` while batch run 2 held memory, then refilled when it exited. Cached was 7.08 GB at 18:51 (`sessions-8` mean 7.37, max 7.58 at 18:49), 4.70 / 4.31 GB at 18:52 / 18:53 and 6.78 GB at 18:54 (phase mean 5.26 GB). The later fall to 0.88 GB (`memory-pressure-incident` mean) was the scenario deleting its file at 18:54:46, not reclaim. Nothing re-read files after that, so it stayed low (0.83 GB in cooldown). Memory stall time stayed ≤0.56 %. | Measured | `host_mem_cached_bytes` 1-min points and phase means. `host_mem_inactive_file_bytes` 7.23 → 4.85 → 0.78 GB (`sessions-8` → `page-cache-peak` → incident means). `host_mem_psi_stalled_ratio` max 0.0056 (1-min points; the raw 15 s window max is 0.0074). Scenario log `scenario-page-cache-peak.log`: after-cleanup Cached 1223 MiB, MemAvailable unchanged at 43 % |
| At concurrency 2, p95 was 3.4–4.3× worse in `page-cache-peak` than in `sessions-2`. | Correlated (2 phases, same concurrency, client-side) | `load_summary` p95: search 355 vs 98 ms, geo 327 vs 97 ms, lookup 323 vs 76 ms |
| `telemetry.write` (local SQLite) was about 6× slower on the `page-cache-peak` mean, all of it in one minute. Cache-*hit* searches slowed about 11× client-side. | Measured (1 minute for the write; Tempo spans are sampled) | `tempo_telemetry_write_ms` phase mean ≈60–63 ms: 152–161 ms at 18:52, 12–19 ms at 18:53–18:54. Compare ≈8–10 ms in `idle-0`, `memory-pressure-incident` and `devtest-overlap`, and 30–49 ms in `sessions-8`. Per-request load log (VM `requests.csv`, not in the bundle): hit p95 254 ms (search) and 265 ms (geo) vs 24 / 23 ms in `sessions-2`. `span_search_request_p95_ms_by_cache_hit[cache_hit=true]` search 287 vs 24 ms, but its 5 m window still includes the `sessions-8` bursts (`sessions-8` mean already 213 ms) |
| `devtest-overlap` versus `sessions-4` (both concurrency 4): production latency was essentially unchanged. | Correlated (2 phases) | `load_summary` p95: search 105.4 vs 105.4; geo 110.7 vs 103.5; lookup 91.1 vs 81.5 ms. Per-path p50: geo miss 75.7 vs 75.6, hit 16.7 vs 17.3 ms (`span_search_request_p50_ms_by_cache_hit`) |
| The geo p50 jump (23.9 → 88.4 ms) is a cache-hit-mix effect. Hit rate fell from 54 % to 45 %, which moves the median from the hit mode to the miss mode. | Correlated | `load_summary` cache_hits/requests 75/140 vs 66/146 |
| Production CPU was essentially unchanged with dev/test running (largest change: geo +0.008 cores), and host CPU rose only slightly. | Measured | `content_cpu_cores`: lookup 0.045 vs 0.045, search 0.052 vs 0.050, geo 0.052 vs 0.044. `host_cpu_utilization_ratio` 0.089 vs 0.064. CPU PSI 0.0057 vs 0.0046 |
| `sandbox-dev` grew from 0.28 GB to 1.48 GB in `devtest-overlap` and to 1.69 GB in cooldown, and kept it. | Measured | `content_rss_bytes[sandbox-dev]`, `span_cache_size_bytes[sandbox-dev]` max 1.26 → 1.51 GB |
| Across `sessions-1` → `sessions-8`, the MemAvailable decline tracked production RSS growth ≈1:1. The memory came out of MemFree, not page cache. | Correlated (4 phase means, monotonic in 4/4, descriptive) | Production RSS +2.82 GB (`content_rss_bytes_by_workload[production]` 4.05 → 6.87 GB). `host_mem_available_bytes` −2.66 GB (10.71 → 8.05). `host_mem_free_bytes` 3.02 → 0.54 GB. Cached 7.56 → 7.37 GB |
| Lowest headroom of the window was in `memory-pressure-incident`. | Measured | `host_mem_available_bytes` min 0.82 GB (ratio 0.050), mean 2.37 GB. `content_unattributed_rss_bytes` max 5.18 GB. search-svc RSS 4.47 GB, geo 2.07 GB |
| Client latency stayed near baseline during the memory squeeze. Span p95s look high only because their 5 m rate window carries over `page-cache-peak`. | Measured | `load_summary` memory-pressure p95: search 105.7, geo 99.4, lookup 70.9 ms. `tempo_telemetry_write_ms` mean ≈8.4–9 ms. Contrast `span_search_request_p95_ms` mean 304–345 ms, query `rate(...[5m])` |
| No in-process cache shrank under pressure. search-svc grew monotonically; geo sat at its cap. | Measured | `span_cache_size_bytes[search-svc]` 2.60 → 2.84 → 3.22 → 3.48 GB. `span_cache_size_bytes[geo-svc]` 838.9 MB from `sessions-4` on. `tempo_resource_sample_cache_entries[geo]` raw max 100 (100 × 8 MiB = 838.9 MB). The per-minute mean reads 50 because two processes per app emit samples and half the raw samples are 0 (median 0) |
| All rejections were from `lookup-svc` during `sessions-8` bursts. In-flight build-up appeared only in those bursts. | Measured | `load_summary` lookup rejected 76 (others 0). `connect_requests_rejected_since_window_start` reaches 76 (counter lag into `page-cache-peak`). `tempo_search_inflight` max: search 12, geo 8, lookup 4 |
| Host CPU was only 12 % during the bursts, so the rejections are an own-limit effect. | Correlated | `host_cpu_utilization_ratio` `sessions-8` mean 0.118 |
| No restarts, OOM kills or swap. | Measured | All always-on job_keys started 18:33:17–18:33:59, before the window. `host_oom_kills_increase` 0. SwapTotal 0. Current-GUID `job.completion` zero except nightly-batch success |
| The two batch runs took similar time despite run 2 overlapping heavy I/O. | Measured (n=2) | `connect_jobs` durations 111 s vs 113 s |
| `default` queue held 1 item only in `idle-0` and `page-cache-peak`, i.e. when the batch runs were scheduled; age 0. | Measured | `connect_queue_items_size[default]` max 1. `connect_queue_items_age_seconds` 0 |

## Who affects whom

Rows are aggressors; columns are victims. "–" means no measurable effect in the bundle.

| Aggressor ↓ / victim → | search-svc | geo-svc | lookup-svc | sandbox-dev | nightly-batch | host headroom |
|---|---|---|---|---|---|---|
| **search-svc** (unbounded cache, 0.29 → 3.67 GB) | – (self) | – : geo p95 ≈97 ms in `sessions-2`/`sessions-4` while search RSS grew (`span_search_request_p95_ms`) | – : flat 97.5 ms bucket | – | Not testable: one overlap, confounded by disk I/O | Largest driver of the `sessions-1`→`sessions-8` MemAvailable decline: +1.77 of the +2.82 GB production RSS growth, which tracked MemAvailable ≈1:1. It did not visibly force page-cache reclaim. The `page-cache-peak` dip tracks batch run 2 (search-svc grew only +0.36 GB over 18:51–18:53), the later drop was a file deletion, and MemFree was 4.5 GB in cooldown |
| **geo-svc** (capped, ≈1.0–1.3 GB) | – | – (self) | – | – | – | Fixed ≈0.84 GB cache. Plus ≈0.9 GB `/hog` in the incident (2.07 GB mean) |
| **lookup-svc** (fixed 3.4 GB measured) | – | – | Self: 76 rejections and p95 232 ms in bursts (`load_summary`) | – | – | 3.40–3.45 GB constant (`content_rss_bytes[lookup-svc]`). This is ≈2× the 1.7 GB in-process figure (`tempo_resource_sample_rss_bytes`) because two processes are counted per app (see Gaps) |
| **sandbox-dev** (`devtest-overlap`) | – : p95 105.4 vs 105.4 ms, CPU 0.052 vs 0.050 | – : miss p50 75.7 vs 75.6 ms. Apparent p50 jump is hit-mix | Small: p95 91.1 vs 81.5 ms (+12 %, client-side, ~140 requests). Within noise | – (self) | No batch run in this phase | −1.2 to −1.4 GB, retained (sandbox RSS 1.69 GB in cooldown). MemAvailable 6.18 GB mean in `devtest-overlap` |
| **nightly-batch** run 1 (`idle-0`) | Not measurable: no searches ran in `idle-0`. The 167 ms miss p50 is 5 m carry-over from pre-window requests | Not measurable (same; 166 ms) | – : 97.5 ms bucket | Not measurable: the 181 ms comes from spans before 18:36, before the run started | – | +≈2.8 GB anon, out of MemFree (3.09 → 0.27 GB); Cached flat; host CPU max 0.49; CPU PSI not raised |
| **nightly-batch** run 2 + disk scenario + search cache (`page-cache-peak`) | p95 355 vs 98 ms at concurrency 2; client hit p95 254 vs 24 ms; telemetry.write ≈63 ms mean (one slow minute) | p95 327 vs 97 ms; telemetry.write ≈60 ms | p95 323 vs 76 ms; telemetry.write ≈61 ms | Idle in this phase | Not slowed: 113 s vs 111 s | Cached 7.08 → 4.31 GB (18:51 → 18:53), refilled to 6.78 GB after the batch exited (5.26 GB mean); major faults 20/s; mem PSI ≤0.56 %; CPU PSI 2.6 % max; disk busy 0.73 |
| **Standalone allocator + `/hog`** (`memory-pressure-incident`, outside or inside Connect) | Client p95 105.7 ms (≈baseline) | Client p95 99.4 ms | Client p95 70.9 ms | Idle | No run | MemAvailable min 0.82 GB; Cached 0.88 GB, already dropped by the page-cache scenario's file deletion at 18:54:46 (not reclaim); major faults 4.2/s; mem PSI ≤0.083 %; no OOM |
| **Burst load on all three** (`sessions-8`) | p95 613 ms, in-flight max 12 | p95 676 ms, in-flight max 8 | 76 rejections | – | Run 2 started ~8 s before phase end | Host CPU 12 %; CPU PSI 1.1 %. Latency is per-process queueing, not host contention (Inferred) |

## Heaviest overlap

Two different "worsts" appear in the data, depending on what is measured.

**1. Worst for the services: the `page-cache-peak` window (18:51:45–18:54:45).**

The overlapping load was:
- the `nightly-batch` run (≈2 cores, 2.9 GB, about the first 1m45 of the phase);
- the host-level file write and re-read: disk busy mean 0.73, max 0.94; iowait mean 0.90 cores, max 1.17;
- the `search-svc` cache at 2.6–2.7 GB;
- 2 sessions per production service.

Host signals peaked together. Values are maxima of the 1-minute points. The window-wide raw 15 s maxima (`stats.max`) are higher: host CPU 0.92, CPU PSI 0.027, major faults 39/s, memory PSI 0.0074.

| Signal | Value in this window |
|---|---|
| Host CPU | max 0.87 (≈3.5 of 4 cores). The ratio is 1 − idle, so this includes 1.17 cores of iowait; user CPU was 2.06 cores (`host_cpu_cores_by_mode`, 18:53) |
| CPU PSI waiting | max 0.0255 (highest in window) |
| Major faults | max 27.7/s |
| Memory PSI stalled | max 0.0056 |
| MemAvailable | mean 5.9 GB. Anon rose 2.2 GB (`sessions-8` mean 7.86 → 10.04 GB) and page cache was reclaimed to supply it: Cached 7.08 GB at 18:51, 4.31 GB at 18:53 while the batch held 2.9 GB, then 6.78 GB at 18:54 after it exited (5.26 GB mean) |

Service impact was the largest in the window:
- Client p95 was 323–355 ms on all three services, against 76–98 ms in `sessions-2`.
- The slowdown was confined to about 18:51:45–18:53:00, per the per-request load log (VM `requests.csv`, not in the bundle). Per-minute client p95 was 341–362 ms in that span, 104–139 ms at 18:53 and 74–104 ms at 18:54. Tempo per-minute means agree (search.request 193–217 ms at 18:52, 25–67 ms at 18:53–18:54).
- SQLite `telemetry.write` averaged ≈60 ms on the phase mean (Tempo), almost all from 18:52 (152–161 ms). Compare 12–19 ms at 18:53–18:54, ≈8–10 ms in `idle-0`, `memory-pressure-incident` and `devtest-overlap`, and 30–49 ms in `sessions-8`.
- No rejections were new: the counter reaching 76 here is lag from the `sessions-8` bursts, and `load_summary` shows 0 rejected in this phase. The per-request log puts all 76 at 18:48:51–18:51:36.

**2. Worst for host memory: `memory-pressure-incident`.**

- MemAvailable reached 0.82 GB (5.0 %), with unattributed RSS at 5.18 GB (phase max) plus search-svc at 4.47 GB and geo-svc at 2.07 GB (phase means).
- Despite this, stall time stayed ≤0.08 %, there were no OOM kills, and client p95 was ≈100 ms.
- So it was the riskiest state, but not the most harmful one for latency.

**Within Connect content only**, the heaviest mix is `nightly-batch` running while `search-svc`'s cache is large. That is ≈2.9 GB and ≈2 cores of batch on top of 3.4 GB `lookup-svc` and 2–3 GB `search-svc`. It was observed only once, and confounded.

## Same time vs shown cause

- **Demonstrated (by construction plus telemetry):**
  - Production RSS growth reduced MemAvailable. This is a direct accounting relationship: anon pages rose, MemFree fell by the same amount, and page cache was flat.
  - `lookup-svc` rejections are caused by its `max_conns_per_process=4`. In-flight hit exactly 4, rejections occurred only during bursts, and host CPU was only 12 %.
- **Correlated in time, cause not isolated:**
  - The `page-cache-peak` latency rise coincides with batch run 2, disk I/O, page-cache reclaim and a large search cache, all inside the same 3 one-minute points.
  - The clues point at the file-write side of the disk scenario rather than at batch CPU, but this is a hypothesis (one occurrence):
    - The SQLite write was 6× slower on the phase mean, all of it in the minute of 18:52.
    - Even cache-hit searches slowed: client hit p95 254 / 265 ms vs 24 / 23 ms in `sessions-2` (≈11×, per-request log). This is consistent with a synchronous `telemetry.write` inside each request. The spanmetrics 12× also carries `sessions-8` bursts in its 5 m window.
    - Batch run 1 produced no iowait and no CPU stall.
    - Timing (per-request log, scenario log): the slow period 18:51:45–18:53:00 matches the 8 GiB buffered write (18:51:46–18:52:52). That write overlapped the batch ramp-up, with MemFree ≈0.35–0.6 GB and the window's highest memory-stall point (0.56 % at 18:52). Latency was largely back by 18:53 and at baseline by 18:54. Over 18:53–18:54 the batch still ran to 18:53:30 and the disk was still busy with re-reads (read 57–105 MB/s, busy 0.72–0.94). So write-back plus reclaim fits better than disk busy or batch CPU alone. The batch's memory demand during the write cannot be excluded.
  - **To confirm:** parent/child span breakdown of `search.request` versus `telemetry.write`, and per-process I/O wait or disk-latency series. A batch run with no disk scenario under load would also separate the two.
- **Not measurable:**
  - No searches ran during batch run 1. The apps' own hit/miss counters (load `stats.csv`) did not move from 18:36:45 to 18:39:31, and `load_summary` has no `idle-0` requests.
  - The `idle-0` miss p50s (167 / 166 / 181 ms) come from 5 m rate windows over requests made before the window opened, shortly after the services started (18:33). Warm-up, not the batch, is the likely explanation. `sandbox-dev` shows the same 181 ms although its span rate is 0 from 18:41, so all its spans predate 18:36, before the batch started at 18:36:27.
  - CPU PSI did not rise, which argues against CPU contention.
- **Absence of effect:** dev/test overlap showed no latency or CPU harm. That is only as strong as one 3-minute phase (~140 requests per service, n=3 points), and the memory state differed from `sessions-4` because the incident had just ended.

## Gaps and next telemetry

- **Phase resolution.**
  - Each phase has only n=3 one-minute points, and spanmetrics p95s use `rate(...[5m])`. That smears the `sessions-8` bursts into `page-cache-peak` and `page-cache-peak` into `memory-pressure-incident`, which is why span p95 and client p95 disagree there. It also carries pre-window requests into `idle-0`.
  - Histogram buckets are coarse; 97.5 ms recurs as a bucket-interpolation value.
  - **Fix:** 15–30 s points, a `[1m]` window, and raw per-span latency (Tempo results were `sample_truncated`).
- **Confounded batch experiment.** Only 2 runs: one with no load, one stacked on the disk scenario. Running `nightly-batch` alone at steady concurrency 4 would isolate it, as would several runs (the 15-minute cadence over a longer window).
- **Disk attribution.** There are no per-process I/O series and no device latency (`node_disk_read/write_time_seconds_total`). Add both, plus `node_pressure_io_*`.
- **Request decomposition.** Confirm whether `telemetry.write` is synchronous inside `search.request` (span parent IDs).
- **Process count anomaly.**
  - Each always-on app has two Connect jobs and `connect_process_count` = 8, despite `max_processes=1`.
  - `lookup-svc` therefore measures 3.4 GB rather than the 1.7 GB in-process figure.
  - The "ended" jobs carry end times of 19:23, after the window end (19:03:46).
  - **Fix:** verify with Connect job/process listings what the second process is.
- **Stale content.** Several series carry GUIDs not in the inventory (`stale-1`, `stale-2`, `stale-3`, `stale-4`, `stale-5`). These look like earlier deployments and were ignored.
- **Missing signals.** Worker lifecycle and cold-start spans are absent (`tempo_worker_lifecycle`, `tempo_worker_startup_ms`). "No restarts" therefore rests on `connect_jobs` alone.

## Fact-check notes

I checked every figure against `bundle.json`, using per-phase mean/max over the 1-minute points with the same method as the compact bundle view. I also checked against the load `summary.json` and `timeline.json` (both identical to the bundle's copies). Timing questions were checked against the load generator's per-request log (`requests.csv`), its app-stats log (`stats.csv`) and the scenario logs, none of which are in the bundle.

These reproduce:
- the `connect_jobs` timings (111 s / 113 s, job starts 18:33:17–18:33:59, 19:23 end times) and the 8-process count;
- the exporter vs Connect batch figures (2.885 GB vs 29.67 MB, ≈97×; 2.0 cores vs 0);
- every `load_summary` p95, ratio (3.4–4.3×), hit rate (54 % → 45 %) and request count;
- the host CPU, PSI, iowait, disk-busy and major-fault phase figures;
- the `sessions-1`→`sessions-8` MemAvailable and production-RSS arithmetic;
- the incident minimum (0.82 GB, 5.0 %), the cache-size series, in-flight maxima and the rejection count of 76.

Changes:

- **Batch run 1 memory bump:** ≈2.6 GB → ≈2.8 GB (7.98 − 5.22 GB, `host_mem_anon_bytes`). Added that it came out of MemFree (3.09 → 0.27 GB), unlike run 2. Added that the run started 18 s before the window.
- **`idle-0` latency (Evidence, matrix, correlation section):** "elevated on very few spans" and the three "Possible" cells were unsupported. No searches ran in `idle-0`: `load_summary` is empty there, and the apps' hit/miss counters are flat from 18:36:45 to 18:39:31. The 167 / 166 / 181 ms values come from 5 m rate windows over pre-window requests. The "3 spans" are `sessions-1` requests from 18:39:46. `sandbox-dev`'s span rate is 0 from 18:41, so its 181 ms predates the batch run. The cells now read "Not measurable".
- **Page cache:** "7.58 GB at the start of `page-cache-peak` (the `sessions-8` level)" was wrong. 7.58 GB is the `sessions-8` max at 18:49; Cached was 7.08 GB at 18:51 and 4.70 / 4.31 / 6.78 GB at 18:52 / 18:53 / 18:54. The dip tracks batch run 2 (its RSS was 2.19 / 2.89 GB at 18:52 / 18:53) and refilled once it exited.
- **Page-cache drop to ≈0.9 GB:** this was not reclaim under memory pressure. The page-cache scenario deleted its file at 18:54:46 (scenario log: Cached 6432 → 1223 MiB with MemAvailable unchanged at 43–44 %). The search-svc "probably forced page-cache reclaim" hypothesis in the matrix was replaced, because it conflicts with this and with MemFree of 4.5 GB in cooldown.
- **`telemetry.write`:** "≈9 ms in other phases" was wrong for `sessions-8` (30–49 ms means). The `page-cache-peak` ≈60 ms mean comes from a single minute (18:52: 152–161 ms; 12–19 ms after). Tempo spans are sample-truncated.
- **Cache-hit 12×:** the spanmetrics hit p95 in `page-cache-peak` (287 ms) uses a 5 m window that still includes the `sessions-8` bursts, so it is not attributable to that phase alone. The per-request log confirms ≈11× client-side within the phase (254 / 265 vs 24 / 23 ms), and the report now cites that.
- **Disk-vs-batch hypothesis:** added per-request timing. The slowdown was confined to about 18:51:45–18:53:00, the buffered-write phase, and was gone while re-reads kept the disk busy. "Disk I/O" was narrowed to write-back plus reclaim, and it stays a hypothesis.
- **Host CPU 0.87:** the ratio is 1 − idle, so it includes 1.17 cores of iowait; user CPU was 2.06 cores. Noted that the phase maxima are 1-minute means and that the raw 15 s maxima are higher.
- **geo cache entries "50":** this is a per-minute mean over two processes per app. The raw max is 100 entries (100 × 8 MiB = 838.9 MB, matching `span_cache_size_bytes`).
- **Minor:** "production CPU unchanged" became "essentially unchanged (geo +0.008 cores)". The incident bullet now labels unattributed RSS as a phase max and the app RSS figures as means. `host_mem_inactive_file_bytes` now starts from the `sessions-8` mean (7.23 GB).
- **Already correct:** rejections are read from `connect_requests_rejected_since_window_start` (an increase over the window, not the lifetime `requests_rejected_total`), and the per-request log puts all 76 in `sessions-8`. Page cache is never treated as unavailable. Small samples (n=2 batch runs, n=3 points per phase, one overlap) are called out.
