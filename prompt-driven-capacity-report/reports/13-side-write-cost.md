# 13 Cost of the per-request side write

- Model: `claude-opus-5-5` (requested `us.anthropic.claude-opus-5-5`, provider `bedrock`)
- Bundle window: 2026-12-09T18:36:45Z to 2026-12-09T19:03:46Z (`bundle/out/bundle.json`)
- Input: compact bundle view (series stats plus per-phase mean/max/n)
- Generated: 2026-12-09T19:39:02Z
- Stop reason: `end_turn`; tokens: input 360, output 11305, cache read 132239

> AI-generated analysis of lab telemetry. Check every figure against the named series.

---
# 13 Cost of the per-request side write

## Answer

The local SQLite write has a small but measurable cost in the request path. It does not have a measurable resource cost.

- **Steady state:** in calm phases (`sessions-1/2/4`, `devtest-overlap`) a write takes about 9 ms typical and about 20 ms at p95. That is roughly 15–23% of a search. Against a cache-hit request it is somewhere between about a third and most of the request; the histogram bucket (10–25 ms) cannot narrow it further.
- **Resources:** no CPU, RSS, worker-busy, in-flight or rejection effect can be separated from the search work itself. Every search writes exactly one row, so write volume and search volume move together and cannot be isolated with this data.
- **Tail latency:** in `sessions-8-concurrent-search` (search-svc, geo-svc) and `page-cache-peak` (all three apps), spanmetrics write p95 rose about 8–12× (153–238 ms) and was 61–67% of request p95. lookup-svc in `sessions-8` rose only to 38 ms (38%). The high write p95 shown for `memory-pressure-incident` (189–254 ms) is 5-minute look-back from the page-cache-peak spike: sampled writes in that phase averaged 8.4–9.0 ms and client p95 was 71–106 ms. This is material for latency.
- **Cause of the tail:** the tail does not track write volume. Phases with about twice as many writes (`sessions-4`, `devtest-overlap`, 140–149 requests/app against 66–77) showed no inflation. The page-cache-peak spike sits in the minute of the 8 GiB buffered host write, and memory pressure alone (MemAvailable about 5%) did not slow writes.

**Confidence: medium.** The calm-phase cost is consistent across three apps and many minutes. The attribution of the tail is a hypothesis with confounders, and outside s8 it rests on one event (the 18:52 minute). Write timing comes from bucketed histograms and truncated span samples.

## Evidence

| Statement | Kind | Source series and statistic |
| --- | --- | --- |
| Write volume tracks search volume one-to-one in every phase. | Measured | `span_telemetry_write_per_s[*]` equals `span_search_request_per_s[*]` per app (e.g. search-svc `sessions-8` mean 1.194/s both) (prometheus spanmetrics) |
| Typical write ≈ 9 ms. | Measured | `tempo_telemetry_write_ms` window median: lookup 8.94, search 9.03, geo 9.02, sandbox-dev 8.87 ms (tempo, sampled, `sample_truncated`) |
| Write p95 is about 19–23 ms in calm phases. | Measured | `span_telemetry_write_p95_ms[*]` phase means for s1/s2/s4/devtest (prometheus) |
| Write p95 is 153–238 ms in s8 (search-svc, geo) and page-cache-peak (all apps); lookup-svc in s8 reached only 38 ms. | Measured | Same series, phase means (s8 / page-cache-peak / memory-pressure-incident): search-svc 177 / 238 / 189 ms; geo 153 / 221 / 190 ms; lookup 38 / 168 / 254 ms. The page-cache-peak points also carry s8 traffic in their `[5m]` window. |
| The memory-pressure-incident write p95 (189–254 ms) is look-back, not slow writes in that phase. | Measured | `tempo_telemetry_write_ms` phase means 8.4–9.0 ms (lookup 8.99, search 8.43, geo 8.45), from 21–31 spans/min, close to the phase's 66–77 requests per 180 s (`load_summary`), so the sample is not missing a slow minority. `load_summary` client p95 lookup 70.9, geo 99.4, search 105.7 ms. `span_telemetry_write_p95_ms` drops to ~22–23 ms at 18:58, the first point whose 5-minute window excludes the 18:52 minute. |
| Write duration does not scale with write volume. | Correlated | Compared across 7 loaded phases × 3 apps, phase means. The two high-volume calm phases (~145 req/app, `load_summary`) give 19–23 ms p95. The low-volume (~70 req/app) `page-cache-peak` gives 168–238 ms. Method: eyeball rank comparison, n = 7 phases, no fitted statistic. |
| Write inflation coincides with the page-cache-peak buffered write. | Correlated | n = 1 event, minute resolution. Phase means: `host_disk_io_busy_ratio` 0.73 (max 0.94), `host_cpu_cores_by_mode[iowait]` 0.90 cores; calm phases disk busy ≤ 0.026. Per minute, the `tempo_telemetry_write_ms` spike is at 18:52 (152 / 161 / 152 ms lookup / search / geo), when `host_disk_written_bytes_per_s` was 70.7 MB/s and disk busy 0.53. The 8 GiB buffered write ran 18:51:46–18:52:52 (`load/out/scenario-page-cache-peak.log`). The busiest disk minute (18:53: busy 0.94, 73.7 MB/s written plus 57 MB/s read) had sampled writes of 16–19 ms. nightly-batch also started at 18:51:37. In memory-pressure-incident (disk busy max 0.395, `host_major_faults_per_s` mean 4.2, `host_mem_available_ratio` down to 0.053) writes were not inflated. |
| s8 write inflation happened without heavy disk load. | Measured | `host_disk_io_busy_ratio` s8 mean 0.037. `tempo_search_inflight` window max 12 (search-svc), 8 (geo), 4 (lookup); per-phase raw maxima are not in the bundle, but only s8 had more than 4 sessions or bursts. |
| s8 inflation comes from contention on SQLite write locks or fsync during 12-wide bursts. | Inferred | Fits: lookup (capped at 4 connections) inflated least (38 ms p95). Confirm with span events for lock or busy-timeout waits, or a per-request queue-wait attribute. |
| page-cache-peak is confounded with nightly-batch. | Measured | Job `nightly-batch #2` ran 18:51:37–18:53:30. `content_cpu_cores[nightly-batch]` page-cache-peak mean 1.86 cores. |
| Write is a large share of a cache-hit request (≈ half at the bucket midpoint; bucket-limited). | Correlated | Cache-hit p50 17.5 ms (`span_search_request_p50_ms_by_cache_hit[cache_hit=true]`, search and geo) against write median ~9 ms. 17.5 ms is the interpolated midpoint of the 10–25 ms spanmetrics bucket, so the real share could be anywhere from about 36% to 90%. Assumes the write is nested in `search.request`; the bundle cannot show this. |
| Cache-hit p95 rose from 24 ms to 287 ms (search-svc) in page-cache-peak. | Measured | `span_search_request_p95_ms_by_cache_hit[cache_hit=true,…8211…]` phase means (s8 was already 213 ms, and the `[5m]` window carries s8 into page-cache-peak). A hit does no compute, so this is consistent with the write being in-path (inference). |
| No write-related RSS growth. | Measured | lookup-svc (no cache) `content_rss_bytes` phase means 3.399 GB (s1) → 3.448 GB (s8) → 3.418 GB (devtest/cooldown). The ~48 MB (1.4%) delta sits under high request load; writes are not separable from requests. |
| CPU per request is roughly constant as volume changes. | Correlated | `content_cpu_cores` × 180 s ÷ `load_summary` requests (search-svc): s4 0.0495 → 0.060; devtest 0.0523 → 0.064; s8 0.119 → 0.053 core-s/request. n = 3 phases. This includes search compute; the write share cannot be isolated. |
| Rejections occurred only in s8, only on lookup-svc, and match its connection limit. | Measured | `connect_requests_rejected_since_window_start` (counter increase since window start, not the lifetime total) rose from 0 to 54 over the s8 points, reached 76 at the 18:53 point (reporting lag after s8 ended at 18:51:45) and stayed flat after. The Connect series is per `rejection_type=python-fastapi`, not per app. `load_summary` lookup s8: rejected 76, errors 76. All other phases and apps: 0. |
| Writes are not the cause of the rejections. | Inferred | Bursts of 12 simultaneous requests exceed the limit of 4 whatever the request duration. lookup's write p95 in s8 (38 ms) was the lowest of the three apps. |
| Slow writes did not build queues outside bursts. | Measured | `tempo_search_inflight` page-cache-peak mean 1.00–1.03. `connect_worker_pool_busy` max 0.75 in s8 and memory-pressure-incident, 0.25 in page-cache-peak. |

## Write timing

**Window statistics per app**

| App | Sampled spans (tempo): median / p95 / max | Spanmetrics p95 series: median / p95 / max of the raw 15 s samples |
| --- | --- | --- |
| lookup-svc | 8.9 / 82.5 / 639.5 ms | 22.9 / 251 / 368 ms |
| search-svc | 9.0 / 205.6 / 454.9 ms | 22.0 / 240 / 249 ms |
| geo-svc | 9.0 / 185.8 / 633 ms | 21.3 / 228 / 243 ms |
| sandbox-dev | 8.9 / 35.7 / 86.4 ms | 32.0 / 152.5 / 152.5 ms (the 152.5 is look-back from before its devtest traffic, in idle-0/sessions-1; devtest-overlap max 30.6) |

The Tempo sample is truncated (2000 traces). It starts at 18:49, apart from three spans per production app at 18:39 and one geo-svc span at 18:40. About half of it (50–53%) falls in s8. Its window p95 and max therefore over-represent the stressed phases.

**Per-phase write share of request time**

Each cell is `write / request = share`. Two pairings are used:
- **p95 pair:** `span_telemetry_write_p95_ms` against `span_search_request_p95_ms`, phase means. Two p95s describe different requests, so this ratio is indicative only.
- **Mean pair:** `tempo_telemetry_write_ms` against `tempo_search_request_ms`, phase means of sampled spans. There were no sampled spans in s1, s2 and s4, apart from one geo-svc span in s1.
- **Look-back:** every spanmetrics series is `rate(...[5m])` and each phase is 3 minutes, so each phase mean also carries 2–5 minutes of the phases before it. The s8 row is diluted by sessions-4. The page-cache-peak row mixes in s8. The memory-pressure-incident p95 row (†) is mostly the 18:52 page-cache-peak spike.

| Phase (requests/app, load_summary) | lookup-svc | search-svc | geo-svc |
| --- | --- | --- | --- |
| sessions-1 (~36), p95 | 20.3 / 97.5 = 21% | 21.1 / 112 = 19% | 20.3 / 87 = 23% |
| sessions-2 (~75), p95 | 20.9 / 97.5 = 21% | 18.7 / 96.4 = 19% | 19.4 / 97.1 = 20% |
| sessions-4 (~145), p95 | 22.3 / 97.5 = 23% | 20.6 / 95.8 = 21% | 18.7 / 96.2 = 19% |
| s8-burst (~400), p95 | 38.5 / 100.3 = 38% | 177 / 276 = 64% | 153 / 249 = 61% |
| s8-burst, mean | 30.3 / 78.8 = 38% | 48.9 / 88.8 = 55% | 43.3 / 92.1 = 47% |
| page-cache-peak (~70), p95 | 168 / 249 = 67% | 238 / 391 = 61% | 221 / 354 = 62% |
| page-cache-peak, mean | 61.0 / 108.5 = 56% | 63.3 / 101 = 63% | 59.9 / 101 = 59% |
| mem-pressure (~70), p95 † | 254 / 338 = 75% | 189 / 345 = 55% | 190 / 304 = 63% |
| mem-pressure, mean | 9.0 / 55.4 = 16% | 8.4 / 44.5 = 19% | 8.4 / 53.0 = 16% |
| devtest-overlap (~146), p95 | 22.6 / 97.5 = 23% | 20.8 / 98.4 = 21% | 21.5 / 96.7 = 22% |
| devtest-overlap, mean | 10.1 / 56.8 = 18% | 10.1 / 43.4 = 23% | 10.0 / 52.4 = 19% |

- **sandbox-dev:** in devtest-overlap the p95 pair is 28.2 / 162 = 17% and the mean pair is 12.2 / 76.1 = 16%.
- **Excluded phases:** idle-0 and cooldown are left out. Their spanmetrics values come from `rate[5m]` look-back over earlier traffic, not from traffic in those phases.
- **Bucket artefacts:** lookup's flat 97.5 ms request p95 is an interpolation inside the 50–100 ms histogram bucket, not a measured value. Its client p50 is about 64 ms (`load_summary`).
- **Memory pressure did not slow writes:** in memory-pressure-incident the sampled write means stayed at 8.4–9.0 ms, and the sample covers about all of that phase's requests. Client p95 was 71–106 ms, the same as the calm phases (`load_summary`). The 189–254 ms spanmetrics p95 (†) is `[5m]` look-back from the 18:52 spike: it falls to about 22 ms at 18:58, once that minute leaves the window.

## Verdict

**Resources (CPU, RSS, process utilization, in-flight): not measurable.** There is one write per search: the rates are identical, and the lab design puts one row in each write (`telemetry.rows` is not in the bundle). So write cost is perfectly collinear with search cost.
- CPU per request stays at about 0.053–0.064 core-s across volumes.
- lookup-svc RSS, the cleanest control because it has no cache, moves by under 1.5%.
- Worker-pool busy rises only in s8 and memory-pressure-incident (max 0.75), with max 0.25 elsewhere. For the production apps, `tempo_search_inflight` phase means rise above about 1.05 only in s8 (1.25–2.04). `connect_http_inflight_requests` is 0 throughout.

None of this lets the write component be pulled out of the search component.

**Rejections and errors: negligible, none attributable.**
- All 76 rejections and errors are lookup-svc in s8, as designed by its `max_conns_per_process=4`.
- The phase with high write latency outside the bursts (page-cache-peak) produced no rejection or error, and neither did memory-pressure-incident (`load_summary`).

**Request latency, steady state: small in absolute terms, a material share.**
- About 9 ms typical, about 20 ms p95.
- Roughly 15–23% of a search request.
- Against a cache-hit request it could be anywhere from about a third to most of it, if the write is nested in the request span. The cache-hit p50 is only known to fall in the 10–25 ms bucket.

For the cache-backed apps, the telemetry write may be the largest single cost of serving a cache hit (hypothesis). Bucket resolution keeps the bundle from confirming this.

**Request latency, tail under contention: material.**
- In page-cache-peak the write made up 61–67% of request p95 on all three apps. In s8 it made up 61–64% on search-svc and geo-svc, and 38% on lookup-svc.
- Client p95 in page-cache-peak was 323–355 ms, against 76–105 ms in sessions-2 and sessions-4 (`load_summary`). Memory-pressure-incident client p95 was 71–106 ms, the same as the calm phases.

The writes are not a problem because their volume rose with demand. Higher-volume calm phases showed no inflation. The problem is that a synchronous persistence step in the request path inherits host I/O contention. Here that was one event: the minute of the 8 GiB buffered host write. Memory pressure without heavy disk writes did not slow the writes.

## What the lab cannot show

The stand-in is local SQLite with no network round trip. A real write to a remote store would add costs this lab cannot show:
- network latency;
- TLS and connection setup;
- connection-pool waits when bursts exceed the pool size;
- queueing on the remote store;
- retries and timeouts.

The local fsync and lock behavior seen here would also not carry over directly.

A production-equivalent measurement would need:
1. **A span around the real write**, child of `search.request`, carrying:
   - `db.client.connection.wait_time` (pool wait), kept separate from execute time;
   - network and server time where the driver exposes them;
   - rows and bytes per write or batch;
   - retry count and error or timeout status;
   - whether the write is synchronous in the request path or buffered asynchronously, with buffer depth and drop counts if buffered.
2. **Pool metrics** (OTel `db.client.connection.count` by state, `pending_requests`, `wait_time` histograms) per content item.
3. **An A/B or flag** to disable or async the write for a period. This is the only way to measure its CPU and RSS cost given the collinearity above.

## Gaps and next telemetry

- **`telemetry.rows` is not in the bundle as a series.** Batch size and database growth cannot be assessed. Export rows per write and the SQLite file size per app.
- **No parent/child linkage in the bundle.** Write share is a ratio of aggregates. Per-trace `telemetry.write.duration / search.request.duration` would give a true per-request share.
- **Resolution is coarse.**
  - Spanmetrics histograms are bucketed: values like 97.5, 24.25, 20.5 and 17.5 ms are interpolations.
  - Spanmetrics series use a `[5m]` rate window over 3-minute phases, so per-phase p95s mix in the phases before them. This shows most clearly in memory-pressure-incident.
  - Tempo samples are truncated, with none for sessions-1, -2 and -4 apart from one geo-svc span.
  - Phases are only three 1-minute points each (n = 3), so per-phase medians are not available. The tail result rests on a single event (the 18:52 minute).
  - Finer histogram buckets in the 5–50 ms range, a 1-minute or phase-aligned rate window and an untruncated span export would fix this.
- **Mechanism is unconfirmed.** There are no lock-wait or busy-timeout events, no per-device write latency (`node_disk_write_time_seconds_total`), and no fsync timing. Add span events for SQLite `SQLITE_BUSY` and lock waits, plus disk latency series.
- **page-cache-peak is confounded.** It overlaps nightly-batch (≈2 cores, 2.9 GB). Repeating that phase without the batch would separate disk-I/O effects from CPU contention.
- **Write cost cannot be isolated.** CPU and RSS need a writes-off control run at identical load.

## Fact-check notes

Checked against `bundle/out/bundle.json`, with phase means recomputed the way the compact bundle view computes `phase_stats`, plus `load/out/summary.json`, `load/out/timeline.json` and the scenario logs. All per-phase share cells, the window-statistics table and the CPU-per-request, RSS and host-disk figures match the bundle. Changes made:

1. **memory-pressure-incident was wrongly counted as a write-tail phase.** Its 189–254 ms `span_telemetry_write_p95_ms` values are `rate[5m]` look-back from the 18:52 page-cache-peak spike. Evidence: sampled writes in the phase average 8.4–9.0 ms over a near-complete sample, client p95 is 71–106 ms, and the series drops to about 22 ms at 18:58. Corrected the Answer, Evidence, Write cost and Effect sections. Replaced the "Memory pressure only hit the tail" bullet, which the data contradicts.
2. **The client p95 of "323–355 ms in the same phases" applied to page-cache-peak only.** Memory-pressure-incident client p95 was 70.9–105.7 ms. The calm comparison range is 76–105 ms, not 75–107 ms.
3. **The tail range "150–254 ms, 55–75%, in s8, page-cache-peak and memory-pressure-incident" was wrong.** It is 153–238 ms and 61–67% across s8 (search-svc, geo-svc) and page-cache-peak. lookup-svc in s8 was 38 ms and 38%.
4. **"Three to four times more writes" became "about twice".** That is 140–149 against 66–77 requests/app in `load_summary`.
5. **Narrowed the disk-contention relationship to n = 1 at minute resolution.** The spike is in the 18:52 minute, when the 8 GiB buffered write and the nightly-batch start both happened. The busiest disk minute, 18:53, was near-normal.
6. **The cache-hit share has to stay hedged.** 17.5 ms is the midpoint of the 10–25 ms bucket (`infra/obs/otelcol.yaml` buckets 5/10/25/50/100 ms). The "largest cost of a cache hit" claim is now marked as a hypothesis.
7. **Smaller fixes:**
   - The lookup RSS delta is ~48 MB, not ~45 MB.
   - 97.5 ms is an interpolation inside a bucket, not a bucket edge.
   - The spanmetrics window stats are over raw 15 s samples.
   - The sandbox-dev 152.5 ms value is pre-traffic look-back.
   - Added the Tempo sample-coverage caveat. One geo-svc span exists in s1.
   - The rejection counter reaches 76 at the 18:53 point (reporting lag); it is the in-window increase, and is per `rejection_type`, not per app.
   - In-flight max values are window maxima.
   - "Cache-miss request" became "search request", because the pairings use all requests.
8. **Outside the bundle, not used in the report text:** the app source (`apps/_shared/labcommon.py`) runs `writer.write()` inside the `search.request` span, before `search.duration_ms` is taken. The nesting assumption holds in the code, but the bundle still cannot show it per request.
