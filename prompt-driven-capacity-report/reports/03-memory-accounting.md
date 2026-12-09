# 03 Where the 16 GB goes

- Model: `claude-opus-5-5` (requested `us.anthropic.claude-opus-5-5`, provider `bedrock`)
- Bundle window: 2026-12-09T18:36:45Z to 2026-12-09T19:03:46Z (`bundle/out/bundle.json`)
- Input: compact bundle view (series stats plus per-phase mean/max/n)
- Generated: 2026-12-09T19:35:40Z
- Stop reason: `end_turn`; tokens: input 582, output 14990, cache write 132239

> AI-generated analysis of lab telemetry. Check every figure against the named series.

---
# 03 Where the 16 GB goes

## Answer

The high "used" figure is a mix, and the mix changes over the window. `host_mem_used_bytes` is `MemTotal − MemAvailable`, so it already excludes reclaimable page cache: it is almost all anonymous memory (11.35 GB used against 10.72 GB `AnonPages` at last). Early on, about 7.5 GB of RAM held reclaimable OS page cache, which is productive use of idle memory and shows as the gap between `MemFree` and `MemAvailable`. That cache was reclaimed during `page-cache-peak`, under the scenario's 8 GiB write plus a 2.9 GB `nightly-batch` run. The test file's own cache was then freed when the script deleted the file at 18:54:46, and page cache never refilled. By cooldown that room is held by **anonymous, non-reclaimable application memory**, mainly two unbounded in-process caches (`search-svc` 3.48 GB, `sandbox-dev` 1.51 GB) and `lookup-svc`'s dataset loaded twice (3.42 GB).

Real pressure occurred once, in `memory-pressure-incident`:

- `MemAvailable` fell to 0.82 GB (5.0 %).
- Little page cache was left to evict. Most of the 7.05 GB present at 18:54:45 was freed by the file deletion (`MemFree` rose from 0.44 to 3.53 GB in the next 15 s sample). The allocator and `/hog` consumed that freed memory, and the kernel reclaimed only about 0.5 GB more cache (1.28 → 0.77 GB).
- Memory stall time stayed below 0.1 % at both 1-minute and 15 s resolution. Major faults were 4–5/s (1-minute; 7.2/s max at 15 s), and there were no OOM kills.
- No swap is configured, so there was no swap activity, and anonymous memory has no outlet other than the OOM killer.

The lasting concern is retention. After load stopped, 11.35 GB was still "used", almost all of it anonymous (10.72 GB), and `MemAvailable` was only 5.2 GB, compared with 10.7 GB at `sessions-1`.

**Confidence:** high for the categorization, medium for the per-app split (each app shows two processes), and low for the size of stalls during the incident (1-minute points over a roughly 2-minute event).

## Evidence

| Statement | Kind | Source series and statistic |
|---|---|---|
| Used memory: last 11.35 GB, median 8.61 GB, p95 15.57 GB, max 15.73 GB (min 5.72 GB) | Measured | `host_mem_used_bytes` stats (prometheus) |
| `MemAvailable`: last 5.20 GB, median 7.94 GB, p95 10.82 GB, max 10.83 GB, min 0.825 GB (ratio min 0.0498) | Measured | `host_mem_available_bytes`, `host_mem_available_ratio` stats |
| `MemTotal` = 16.55 GB | Measured | `host_mem_total_bytes` |
| `AnonPages` median 7.98 GB, max 15.11 GB, last 10.72 GB | Measured | `host_mem_anon_bytes` stats |
| Page cache was about 7.55 GB from `idle-0` through `sessions-4`, almost all inactive file pages (7.38 GB) | Measured | `host_mem_cached_bytes`, `host_mem_inactive_file_bytes` phase means |
| Page cache was reclaimable: in `sessions-8` `MemFree` averaged 0.54 GB while `MemAvailable` averaged 8.05 GB | Measured | `host_mem_free_bytes`, `host_mem_available_bytes` phase means |
| Page cache fell and was not refilled: `Cached` 0.88 GB mean in `memory-pressure-incident`, 0.84 GB at last | Measured | `host_mem_cached_bytes` phase mean, last |
| Most of the drop at the incident start was file deletion, not reclaim. `Cached` fell 7.05 → 1.28 GB between 18:54:45 and 18:55:00 while `MemFree` rose 0.44 → 3.53 GB. The page-cache-peak script removed its 8 GiB file at 18:54:46. Reclaim under the allocator then took about 0.5 GB more (0.77 GB at 18:56:45) | Measured | raw 15 s `node_memory_Cached_bytes`, `node_memory_MemFree_bytes` (lab Prometheus, not in the bundle); `load/out/scenario-page-cache-peak.log` |
| Swap total is 0; `pswpin` and `pswpout` are 0 throughout | Measured | `host_swap_total_bytes`, `host_swap_in_pages_per_s`, `host_swap_out_pages_per_s` |
| OOM kills = 0 in every phase; all Connect jobs in the window exited 0 or are still running | Measured | `host_oom_kills_total`, `host_oom_kills_increase`, `connect_jobs` |
| Memory PSI "stalled" max 0.74 %, p95 0.24 %. The max is a 15 s sample at 18:52:30, in `page-cache-peak` | Measured | `host_mem_psi_stalled_ratio` stats; raw 15 s query (lab Prometheus) |
| PSI was highest in `page-cache-peak` (mean 0.30 %, max 0.56 %), not in `memory-pressure-incident` (mean 0.044 %, max 0.083 %) | Measured | `host_mem_psi_stalled_ratio` phase stats |
| Major faults: `page-cache-peak` mean 20/s (max 27.7); `memory-pressure-incident` mean 4.2/s (max 5.5; 7.2/s at 15 s); window max 39/s (15 s sample at 18:53:30, `page-cache-peak`) | Measured | `host_major_faults_per_s` phase stats; raw 15 s query (lab Prometheus) |
| `search-svc` RSS tracks its cache about 1:1. RSS minus cache is about 0.18–0.32 GB in every phase except the incident (about 1.63 GB, the `/hog` allocation) | Correlated (n = 9 phase means, difference of means) | `content_rss_bytes[search-svc]` minus `span_cache_size_bytes[search-svc]` |
| `search-svc` cache reached 3.48 GB, about 415 entries × 8.4 MB, and is retained at cooldown | Measured | `span_cache_size_bytes[search-svc]` last/max; `tempo_resource_sample_cache_entries` max 415 |
| `geo-svc` cache plateaus at 0.839 GB (800 MiB cap) from `sessions-4` onward; RSS returned to 1.04 GB after `/hog` | Measured | `span_cache_size_bytes[geo-svc]`, `content_rss_bytes[geo-svc]` |
| `lookup-svc` exporter RSS (about 3.42 GB) is twice its own span RSS (about 1.73 GB). Two Connect jobs each hold about 1.7 GB | Measured | `content_rss_bytes[lookup-svc]`, `span_content_rss_bytes[lookup-svc]`, `connect_jobs` (`lookup-svc #2` mean 1.727 GB, `lookup-svc #1` mean 1.689 GB) |
| Every FastAPI app (the three always-on services and `sandbox-dev`) has 2 processes (8 FastAPI processes in total), despite `max_processes=1` | Measured | `content_processes[*]` = 2, `connect_process_count[run_fastapi_app]` = 8, `connect_worker_pool_size` = 8 |
| `nightly-batch` peak RSS is 2.885 GB (exporter) against 29.7 MB reported by Connect | Measured | `content_rss_bytes[nightly-batch]` max; `content_reported_rss_bytes[nightly-batch]` max; `connect_jobs` |
| Unattributed memory: median 1.49 GB, max 5.20 GB in the incident (about +3.7 GB, consistent with the standalone allocator) | Measured / Inferred | `content_unattributed_rss_bytes` |
| Incident p95 latency did not degrade. Client p95 was 105.7 / 99.4 / 70.9 ms (search / geo / lookup) against 105.4 / 103.5 / 81.5 ms in `sessions-4`, and `search-svc` TraceQL p95 averaged 108.5 ms (115.4 ms in `sessions-4`). The degraded p95s are in `sessions-8` and `page-cache-peak` (client 232–676 ms). The span p95 of 345 ms (incident mean) uses a 5-minute rate window and carries those earlier tails | Measured | `load_summary`; `tempo_search_request_ms_traceql[search-svc,p=0.95]` phase means; `span_search_request_p95_ms[search-svc]` (query `rate(…[5m])`) |
| The incident's only slow requests, one per service (`search-svc` 923 ms, a cache hit; `geo-svc` 290.5 ms), were stalled by the `/hog` calls on the same workers, not by low `MemAvailable`. Both came at 18:54:46, during the `/hog` calls (the `search-svc` one returned in 1.06 s) and before the allocator started. After 18:54:47 no request exceeded 110 ms. n = 1 per service, so per-request spans around `/hog` are needed to confirm | Inferred | `load/out/requests.csv` timestamps (lab host copy, not in the bundle); `load/out/scenario-memory-pressure-incident.log` |

## Memory table

- "Typical" is the window median and "peak" is the window max, unless stated otherwise. Shares are of 16.55 GB.
- Application caches are **subsets** of their service's RSS; do not add them twice.
- RSS includes any shared or file-backed pages, so per-process sums could overcount (no PSS available).

| Category | Typical | Peak | Last | Share (typ / peak) | Reclaimable? | Source |
|---|---|---|---|---|---|---|
| `search-svc` RSS | 2.13 GB | 4.71 GB (incident, with `/hog`) | 3.67 GB | 12.8 % / 28.4 % | No (anonymous) | `content_rss_bytes[search-svc]` |
| └ in-process cache | 1.75 GB | 3.48 GB | 3.48 GB | 10.5 % / 21.0 % | No; unbounded and retained | `span_cache_size_bytes[search-svc]` |
| `geo-svc` RSS | 1.04 GB | 2.21 GB (incident) | 1.04 GB | 6.3 % / 13.4 % | No | `content_rss_bytes[geo-svc]` |
| └ in-process cache | 0.839 GB (plateau) | 0.839 GB | 0.839 GB | 5.1 % | No; bounded | `span_cache_size_bytes[geo-svc]` |
| `lookup-svc` RSS (2 processes) | 3.42 GB | 3.45 GB | 3.42 GB | 20.6 % / 20.8 % | No (fixed dataset × 2) | `content_rss_bytes[lookup-svc]` |
| └ in-process cache | 0 | 0 | 0 | 0 | n/a | `span_cache_size_bytes[lookup-svc]` |
| `sandbox-dev` RSS (dev/test) | 0.279 GB | 1.69 GB | 1.69 GB | 1.7 % / 10.2 % | No | `content_rss_bytes[sandbox-dev]` |
| └ in-process cache | 0.109 GB | 1.51 GB | 1.51 GB | 0.7 % / 9.1 % | No; unbounded and retained | `span_cache_size_bytes[sandbox-dev]` |
| `nightly-batch` (exporter, during runs only) | 0 between runs | 2.885 GB | 2.885 GB (last sampled point) | 0 / 17.4 % | Freed at exit; anonymous while running | `content_rss_bytes[nightly-batch]` (n = 6 points) |
| `nightly-batch` as reported by Connect | n/a | 29.7 MB | n/a | 0.2 % | n/a; undercounts by about 2.86 GB | `content_reported_rss_bytes`, `connect_jobs` |
| Other Connect content | Not measured. GUIDs absent from the inventory are deleted earlier deploys. Four of them (`stale-1`, `stale-2`, `stale-3`, `stale-4`) show 0.12–1.71 GB span RSS at 18:36–18:38 only, then disappear; these are stale span-derived series, not memory held in the window, since unattributed memory stays flat. `stale-5` (old `nightly-batch`) and `otel-smoke` appear only in `connect_job_*` series and have no RSS series | n/a | n/a | n/a | n/a | `span_content_rss_bytes[…]` (2–3 points each); `connect_job_completions[…]` |
| Connect server itself | Not separately measured; included in unattributed | n/a | n/a | n/a | Mostly no | none |
| Unattributed (OS, monitoring, Connect, kernel; plus the allocator in the incident) | 1.49 GB | 5.20 GB | 1.52 GB | 9.0 % / 31.4 % | Mostly no | `content_unattributed_rss_bytes` |
| OS page cache `Cached` | 7.54 GB | 7.59 GB | 0.839 GB | 45.6 % / 45.9 % | Yes; reclaimed in practice in `page-cache-peak`. The later fall to 0.77 GB was mostly the test file being deleted, plus about 0.5 GB reclaimed in the incident | `host_mem_cached_bytes` |
| └ `Inactive_file` | 7.37 GB | 7.43 GB | 0.744 GB | 44.6 % | Yes (cheapest to drop) | `host_mem_inactive_file_bytes` |
| └ `Active_file` | 0.291 GB | 0.598 GB | 0.133 GB | 1.8 % / 3.6 % | Yes, but refault cost if dropped | `host_mem_active_file_bytes` |
| `Buffers` | 0.150 GB | 0.157 GB | 0.065 GB | 0.9 % | Yes | `host_mem_buffers_bytes` |
| `SReclaimable` slab | 0.348 GB | 0.365 GB | 0.197 GB | 2.1 % | Yes | `host_mem_sreclaimable_bytes` |
| `SUnreclaim` slab | 0.115 GB | 0.118 GB | 0.107 GB | 0.7 % | No | `host_mem_sunreclaim_bytes` |
| `Shmem` | 3.39 MB | 3.40 MB | 3.39 MB | ~0 % | No (not swappable without swap) | `host_mem_shmem_bytes` |
| **Non-reclaimable total (`AnonPages`)** | 7.98 GB | 15.11 GB | 10.72 GB | 48.2 % / 91.3 % | **No** (no swap) | `host_mem_anon_bytes` |
| `MemFree` | 2.55 GB | 6.44 GB (min 0.158 GB) | 4.47 GB | 15.4 % | n/a | `host_mem_free_bytes` |
| Swap in use / swap-in / swap-out | 0 / 0 / 0 | 0 | 0 | 0 % | n/a (swap not configured) | `host_swap_*` |

## Reading the numbers

**Spare-RAM caching (`idle-0` to `sessions-8`).**
- Measured: about 7.5 GB of `Cached` was present from the first minute, almost all of it `Inactive_file`.
- Measured: `MemAvailable` phase means stayed between 8.0 and 10.7 GB (1-minute points 7.6–10.8 GB) while `MemFree` fell to a 0.54 GB mean in `sessions-8`.
- This cache predates the window; its origin is unknown. It cost little to drop. `sessions-8` trimmed about 0.5 GB of it (7.58 → 7.08 GB) with PSI ≤ 0.014 %. Most of it was reclaimed in `page-cache-peak`, where PSI peaked at 0.74 % (15 s). Neither step caused swap activity or an OOM kill.
- It should not be counted as unavailable.

**`page-cache-peak` did not behave as intended.**
- Measured: `Cached` never rose above its pre-phase level. It fell from 7.08 GB (18:51, the last `sessions-8` point) to 4.31 GB (18:53), then recovered to 6.78 GB at the phase's last point (18:54) once the batch run had exited (phase mean 5.26 GB). At 15 s it bottomed near 4.0 GB at 18:52:45, after the 8 GiB write, and was back at 7.05 GB by 18:54:30 after the re-reads. `MemAvailable` fell to a mean of 5.9 GB.
- Measured: in the same phase the second `nightly-batch` run (18:51:37–18:53:30, 2.9 GB) and continued `search-svc` growth (2.85 GB mean) were competing for memory.
- Measured: this phase has the highest memory stall of any phase (max 0.56 % at 1 minute, 0.74 % at 15 s at 18:52:30, during the write) and the most major faults (20/s mean, 39/s at 15 s at 18:53:30, during the re-reads). It also has heavy disk activity (busy mean 73 %, max 94 %; about 48 MB/s written on average).
- Inferred: page-cache churn plus writeback caused refaults of hot file pages. Confirming this needs `workingset_refault`, `Dirty`/`Writeback` and `pgscan_direct`.
- Stall magnitude is still small, under 1 % of wall time.

**Shortage (`memory-pressure-incident`).**
- Measured: `AnonPages` rose to 15.05 GB (phase max) and `MemAvailable` reached 0.82 GB. Page cache was already down to 1.28 GB at 18:55:00, because the test file was deleted at 18:54:46, and it was squeezed to 0.77 GB (15 s min, 18:56:45).
- Measured: unattributed memory rose about 3.7 GB (the outside allocator). `search-svc` and `geo-svc` added about 1.4 GB and 1.0 GB of `/hog` memory.
- Measured: this demand was absorbed mainly by the memory the file deletion had just freed (`MemFree` 3.53 GB at 18:55:00, then 0.17 GB at 18:55:15), plus about 0.5 GB of file-page reclaim. PSI reached only 0.083 % (1-minute; 0.098 % at 15 s), major faults 5.5/s (7.2/s at 15 s), and there were no OOM kills.
- Measured: request p95 did not degrade. Client p95 was 105.7 / 99.4 / 70.9 ms for search / geo / lookup, against 105.4 / 103.5 / 81.5 ms in `sessions-4`, and medians were unchanged (`search-svc` p50 24 ms). The span p95 of about 345 ms is a 5-minute-window carry-over from `sessions-8` and `page-cache-peak`. The only outliers are one client max per service (`search-svc` 923 ms, `geo-svc` 290.5 ms), both at 18:54:46, during the `/hog` calls and before `MemAvailable` fell (see Evidence).
- Measured: there were no rejections in this phase (`load_summary` rejected = 0). The `connect_requests_rejected_increase` value in this phase is lag from the 76 `lookup-svc` rejections in `sessions-8`; the window-start counter stays flat at 76.
- This was genuine near-exhaustion. The host was one allocation away from the OOM killer, with no swap buffer. The 1-minute resolution may hide short stall spikes, though the 15 s samples peak at only 0.098 %. Sub-15 s spikes remain unmeasured.

**Application demand is the structural issue.**
- Measured: `search-svc` and `sandbox-dev` caches never shrink. At cooldown they hold 3.48 + 1.51 = 4.99 GB of anonymous memory.
- Measured: `lookup-svc` holds 3.42 GB because two processes each loaded the dataset.
- Measured: at cooldown, attributed RSS is 8.13 GB production and 1.69 GB dev/test (`content_rss_bytes_by_workload` last), against 10.72 GB `AnonPages`.
- Measured: `geo-svc` behaves as designed. Its cache plateaued at 839 MB and its `/hog` memory was released.

**Projected.** Assumptions: the next `nightly-batch` run (about 2.9 GB, due around 19:06 on the 15-minute cadence) starts from the cooldown state, and no in-process cache entries are released.
- `MemAvailable` would fall from 5.2 GB to about 2.3 GB.
- Any further novel-query growth in `search-svc` (about 8 MB per distinct query) eats into that margin linearly.
- Little reclaimable cushion is left: `Cached` is 0.84 GB at last, so most of the 5.2 GB of `MemAvailable` is `MemFree` (4.47 GB).

## Attributed vs host total

- **Host identity (holds by construction).** Unattributed is defined as used minus attributed, so the sum always matches.
  - At last: 8.133 GB (production) + 1.692 GB (dev-test) + 1.524 GB (unattributed) = 11.349 GB against 11.35 GB used.
  - Incident maxima: 10.19 + 0.273 + 5.18 = 15.64 GB against 15.67 GB.
  - This check cannot reveal error.
- **Against `AnonPages`.** Anonymous memory exceeds attributed content RSS by a steady amount, which sits in unattributed processes (monitoring stack, Connect, system):
  - `sessions-1`: 5.22 GB against 4.33 GB attributed, a gap of about 0.88 GB.
  - Last: 10.72 GB against 9.83 GB, a gap of about 0.90 GB.
  - In the incident the gap grows to about 4.6 GB, consistent with the allocator.
- **Exporter against the app's own spans (two processes per app).**
  - `lookup-svc`: 3.42 GB (exporter) against 1.735 GB (span), a difference of about 1.68 GB, which is a second full copy.
  - `search-svc`: 3.671 GB against 3.599 GB, about 72 MB (an idle second process).
  - `sandbox-dev`: 1.692 GB against 1.619 GB, about 73 MB.
  - For `search-svc`, `geo-svc` and `sandbox-dev`, the `tempo_resource_sample_rss_bytes` phase means are roughly half of the spanmetric values because they average both `job.key`s (busy and idle). Their min of 72 MB is the idle process. `lookup-svc` is the exception: both of its processes hold about 1.7 GB, so its Tempo mean (1.71 GB) matches the span value.
- **`nightly-batch`.** Connect reports 29.7 MB against 2.885 GB measured, a 2.86 GB undercount (about 97×). Use the exporter figure.
- **Data quality.** The second job of each app has `status` 2 with `end_time` around 19:23. That is after the window ended (19:03:46) but before the bundle was exported (19:30:43), so within the window this job was still running. Each such job ended exactly `idle_timeout` after it started. That fits an idle second worker being reaped by `idle_timeout` (hypothesis), but why it was started remains unclear.
- **Timing.** One of the 28 points (18:36, a single 15 s sample at window start) falls outside the phase boundaries; its PSI and major-fault values are 0. The window maxima for PSI (0.74 %) and major faults (39/s) exceed every phase max because window stats use raw 15 s samples while phase stats use 1-minute means. Both maxima fall in `page-cache-peak` (18:52:30 and 18:53:30).
- **`idle-0` is not a clean baseline.** It overlaps `nightly-batch` run `nightly-batch #1` (18:36:27–18:38:18). `sessions-1` (5.84 GB used) is the better always-on baseline.

## Gaps and next telemetry

- **Why there are two processes per app.** The `worker.lifecycle` and `worker.process.startup` spans are missing. Add a Connect process listing or the job-status API, and the reason for the duplicate `lookup-svc` dataset load. This is the largest avoidable memory item (about 1.7 GB).
- **Shared-page overcount.** Per-process PSS (`/proc/*/smaps_rollup`) or per-content cgroup `memory.stat` (anon vs file) would rule out double-counted shared pages. It would also settle whether `lookup-svc`'s dataset is anonymous or file-backed and therefore reclaimable.
- **Pressure resolution.** Use 10–15 s scrapes, or PSI `some`/`full` avg10 values. The incident lasted about 2 minutes but has only n = 3 one-minute points, so stall magnitude is low-confidence. The exporter already queries 15 s samples (`raw_step_seconds` 15) and drops them in the 1-minute downsample. Keeping raw points for the memory and PSI series would close most of this gap.
- **Reclaim mechanics.** `node_vmstat_workingset_refault_*`, `pgscan_direct`/`pgsteal_*` vs kswapd, and `Dirty`/`Writeback` are needed to test the `page-cache-peak` stall hypothesis.
- **Unattributed split.** Per-process RSS for the Connect server and monitoring stack (for example process-exporter) would split the 1.5 GB of unattributed memory.
- **Earlier history.** The GUIDs absent from the inventory are deleted earlier deploys whose span-derived series persist into the window start; filter them out by inventory. The origin of the 7.5 GB of page cache present at window start is still unknown.
- **Swap.** No swap is configured, so swap-in/out of zero tells you nothing about pressure. Decide whether a small swap or zram buffer is wanted before relying on OOM-free behavior.

## Fact-check notes

Checked against `bundle/out/bundle.json`: window stats, plus per-phase mean/max recomputed from the 1-minute points with `start <= t < end` as in the compact bundle view. Also checked against `load_summary` (identical to `load/out/summary.json`), `timeline`, `connect_jobs` and `missing`. Where the 1-minute points could not settle a claim, I used the lab Prometheus raw 15 s series, `load/out/scenario-*.log` and the per-request `load/out/requests.csv` on the lab host. None of these are in the bundle.

These reproduce: every Evidence and Memory-map figure for used, `MemAvailable`, `AnonPages`, `Cached`, file pages, slab, `Shmem`, `MemFree`, swap and OOM, and all shares of 16.55 GB. Also the per-app RSS, cache, process and job figures, the 8.39 MB entry size, the 29.7 MB vs 2.885 GB `nightly-batch` gap, the AnonPages-minus-attributed gaps (0.88 / 0.90 / 4.6 GB) and the forecast arithmetic. Rejections are read correctly as an increase. The raw `requests_rejected_total` was 39 at window start and 115 after `sessions-8`. The +76 in `connect_requests_rejected_since_window_start` matches `load_summary`'s 76 `lookup-svc` rejections. Changes:

- **Answer, "used":** `host_mem_used_bytes` is `MemTotal − MemAvailable`, so the 7.5 GB page cache was never part of "used". This is now stated. The sentence that the cache was "displaced by" the two unbounded caches and a "doubled" `lookup-svc` baseline was causally wrong. `sandbox-dev`'s cache only grew in `devtest-overlap`, after the page cache was already gone, and `lookup-svc` was flat at 3.42 GB from the start. It now says the cache was reclaimed in `page-cache-peak` and that the anonymous memory holds the room at cooldown.
- **Incident mechanism:** "the kernel coped by evicting page cache" / "absorbed this by reclaiming file pages" was not supported. In raw 15 s samples, `Cached` fell 7.05 → 1.28 GB between 18:54:45 and 18:55:00 while `MemFree` *rose* 0.44 → 3.53 GB. The page-cache-peak script deleted its 8 GiB file at 18:54:46 (scenario log), so this was a deletion, not reclaim. Reclaim under the allocator took only about 0.5 GB more (to 0.77 GB at 18:56:45). The Answer, the Evidence rows, the Memory-map `Cached` row and the Interpretation are updated.
- **Incident latency:** "request latency tails degraded" was wrong. Client p95 in the incident (105.7 / 99.4 / 70.9 ms) matches `sessions-4`, and so does TraceQL p95 (108.5 ms). The cited span p95 of 340–345 ms is `histogram_quantile` over `rate(…[5m])`, carrying over the `sessions-8` / `page-cache-peak` tails. The 923 ms and 290.5 ms maxima are single requests at 18:54:46, during the `/hog` calls and before `MemAvailable` dropped (`requests.csv`). The disk-I/O hypothesis is replaced by a `/hog`-blocking hypothesis with n = 1 stated.
- **Timing bullet:** "the window maxima occurred at the unassigned point" was wrong. That point's PSI and major faults are 0. The maxima (0.74 % at 18:52:30, 39/s at 18:53:30) are raw 15 s samples inside `page-cache-peak`, averaged down in the 1-minute means. The Evidence rows now say so.
- **page-cache-peak:** "starting point 6.78 GB" was wrong. 6.78 GB is the phase's last and highest point (18:54); the phase started from 7.08 GB (18:51). The trajectory is now given. "Busy 73–94 %" was mean–max, not a range of points, and is now labeled that way.
- **Data quality:** 19:03:46 is the window end, not the bundle generation time (`meta.generated_at` 19:30:43). Added that the second jobs ended exactly `idle_timeout` after start.
- **Other Connect content:** `stale-5` and `otel-smoke` have no span-RSS series; they appear only in `connect_job_*`. The remaining four are stale series from deleted earlier deploys. `connect_job_completions` for old `nightly-batch` with exit code 137 is 0 throughout the window, so "all jobs exited 0" stands.
- **Smaller fixes:** the incident sum is 15.64, not 15.65 GB. The "half" Tempo RSS mean does not apply to `lookup-svc`. "8.1 GB of anonymous memory is production" now reads as attributed RSS against `AnonPages`. `MemAvailable` "8.0–10.8 GB" now separates phase means from points. The forecast's "no cache is evicted" became "no in-process cache entries are released", and "no reclaimable cushion" became "little" (0.84 GB `Cached`; the headroom is mostly `MemFree`). The process-count row names `sandbox-dev`. Added 15 s values for incident PSI (0.098 %) and major faults (7.2/s).
- **Projected, out-of-window check:** I did not change the forecast. For reference, the next `nightly-batch` run started about 19:06:16 and peaked at 2.88 GB exporter RSS. `MemAvailable` bottomed at 2.59 GB at 19:08:01, against the forecast of about 2.3 GB (lab Prometheus, after the bundle window).
