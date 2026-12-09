# 04 Memory high points

- Model: `claude-opus-5-5` (requested `us.anthropic.claude-opus-5-5`, provider `bedrock`)
- Bundle window: 2026-12-09T18:36:45Z to 2026-12-09T19:03:46Z (`bundle/out/bundle.json`)
- Input: compact bundle view (series stats plus per-phase mean/max/n)
- Generated: 2026-12-09T19:35:40Z
- Stop reason: `end_turn`; tokens: input 457, output 15026, cache write 132239

> AI-generated analysis of lab telemetry. Check every figure against the named series.

---
# 04 Memory high points

## Answer

The highest memory use in the window was during **`memory-pressure-incident`** (18:54:45–18:57:45).
- Used memory reached 15.67 GB of 16.55 GB.
- `MemAvailable` fell to 0.82 GB (about 5%).
- The main consumers were unattributed memory (up to 5.18 GB: a baseline of about 1.46 GB plus about 3.7 GB from the standalone allocator), `search-svc` (up to 4.60 GB, from its unbounded cache plus `/hog`) and `lookup-svc` (3.43 GB).

During that peak the page cache sat at its floor (about 0.8 GB), and there is no swap. Most of the page cache had already been freed at the phase boundary, when the `page-cache-peak` scenario deleted its file. The pressure itself reclaimed only the last ~0.25–0.5 GB. Even so, the peak caused no measurable harm: almost no pressure stall time, no OOM kills, no restarts, no rejections, and client-side latency stayed at baseline. It was a near-miss with very little margin, not an outage.

The peak that actually hurt service was the smaller **`page-cache-peak`** (used up to 11.44 GB).
- Page cache was reclaimed, major faults peaked, the disk was 73–94% busy, and a `nightly-batch` run (2.9 GB, about 2 cores) overlapped.
- Search p95 latency rose roughly 3.5x.
- The cause looks like I/O and CPU contention rather than a lack of memory.

Because `host_mem_used_bytes` is defined as MemTotal − MemAvailable, "highest used" and "lowest available" coincide by construction. The only measure that peaks elsewhere is the naive one (MemTotal − MemFree), and only by phase mean: it is highest in `sessions-8-concurrent-search` (MemFree mean 0.54 GB), which was harmless page cache. Its single lowest 1-minute point (MemFree 0.175 GB at 18:56) falls in `memory-pressure-incident`.

**Confidence: medium.** The diagnosis is consistent across sources, but it rests on n=3 one-minute points per phase, and the spanmetrics series lag.

## Evidence

| Statement | Kind | Source series and statistic |
|---|---|---|
| Lowest available memory in the window is 0.825 GB (ratio 0.0498), in `memory-pressure-incident`. Phase mean is 2.37 GB. | Measured | `host_mem_available_bytes` min = 824.6 MB; `host_mem_available_ratio` min 0.0498; phase mean 2.372 GB (prometheus) |
| Highest used memory is 15.73 GB (window max) and 15.67 GB (phase max), phase mean 14.18 GB. | Measured | `host_mem_used_bytes` max / `memory-pressure-incident` max and mean |
| In `memory-pressure-incident`, page cache was near its floor: Cached mean 0.88 GB (window min 0.77 GB), Inactive_file 0.78 GB, SReclaimable 0.20 GB. | Measured | `host_mem_cached_bytes`, `host_mem_inactive_file_bytes`, `host_mem_sreclaimable_bytes` phase means |
| Most of that page cache was freed by file deletion, not reclaimed under pressure. Cached fell from 6.78 GB (18:54 point) to 1.03 GB (18:55 point) at the `page-cache-peak` → `memory-pressure-incident` boundary. That is when `page_cache_peak.sh` was sent SIGTERM and its cleanup removed the 8 GiB file (Cached 1223 MiB at 18:54:46, before the allocator started). The pressure then took Cached from 1225 MiB (1.28 GB, after `/hog`) to 743 MiB (0.78 GB, after release). | Measured | `host_mem_cached_bytes` 1-minute points; `timeline` notes (SIGTERM, rc=143); `load/out/scenario-page-cache-peak.log` and `scenario-memory-pressure-incident.log` (not in `bundle.json`) |
| No swap is configured, so swap-in and swap-out are zero throughout. | Measured | `host_swap_total_bytes` = 0; `host_swap_in_pages_per_s`, `host_swap_out_pages_per_s` = 0 |
| There were no OOM kills in any phase. | Measured | `host_oom_kills_total`, `host_oom_kills_increase` = 0 |
| No always-on app restarted. Every always-on job started at 18:33, before the window, and no new `job_key` appeared. | Measured | `connect_jobs` start times |
| Memory PSI was small. In `memory-pressure-incident` stalled max was 0.083%. In `page-cache-peak` it was max 0.56%, mean 0.30%. | Measured | `host_mem_psi_stalled_ratio` phase max and mean |
| Major faults: `page-cache-peak` mean 20.1/s (max 27.7/s); `memory-pressure-incident` mean 4.2/s; about 0 in the session phases. | Measured | `host_major_faults_per_s` phase stats |
| At the pressure peak, contributors were: unattributed max 5.18 GB (mean 3.95), `search-svc` max 4.60 GB (mean 4.47), `lookup-svc` 3.43 GB, `geo-svc` max 2.175 GB (mean 2.07), `sandbox-dev` 0.27 GB. | Measured | `content_unattributed_rss_bytes`; `content_rss_bytes[...]` per app, phase max and mean (exporter) |
| The phase-mean contributors (4.47 + 3.95 + 3.42 + 2.07 + 0.27 GB) sum to 14.18 GB, matching phase-mean used memory. This holds by construction (unattributed = host used − attributed RSS), so it is a consistency check, not independent confirmation. The unattributed rise (about 1.46 → 5.18 GB, +3.7 GB) matches the allocator's own "holding 3456 MiB" (3.62 GB). | Measured (arithmetic) | Same series; `load/out/scenario-memory-pressure-incident.log` |
| Client latency during `memory-pressure-incident` stayed at baseline: p95 105.7 / 99.4 / 70.9 ms for search / geo / lookup, with 0 rejected and 0 errors. | Measured | `load_summary.memory-pressure-incident` |
| TraceQL p95 during `memory-pressure-incident` was also normal: lookup 0.065 s, search 0.109 s, geo 0.119 s. | Measured | `tempo_search_request_ms_traceql[p=0.95]` phase means |
| The spanmetrics p95 values of about 300–345 ms in `memory-pressure-incident` (lookup 338, search 345, geo 304 ms phase means) are carry-over from `page-cache-peak` through the `[5m]` rate window. | Inferred | `span_search_request_p95_ms` uses `rate(...[5m])`. Confirm by recomputing with `[1m]` or reading raw spans for 18:55–18:57. |
| In `page-cache-peak`, Cached fell from 7.58 GB (`sessions-8` max) to a mean of 5.26 GB while anon rose from a mean of 7.86 GB to 10.04 GB. Page cache was reclaimed as application memory grew. Most of the anon rise is the `nightly-batch` run (exporter RSS phase mean 2.54 GB, versus one 0.09 GB point in `sessions-8`). Cached dipped to 4.31 GB (18:53 point) while the batch ran, then refilled to 6.78 GB (18:54 point) after it exited, while anon fell to 8.62 GB. | Measured | `host_mem_cached_bytes`, `host_mem_anon_bytes` phase means and 1-minute points; `content_rss_bytes[nightly-batch]` |
| The phase intent ("Cached rises while MemAvailable stays high") was **not** what happened. Cached fell, and MemAvailable fell from a mean of 8.05 GB to 5.9 GB. | Measured | Same series plus `host_mem_available_bytes` |
| Disk was busy in `page-cache-peak`: busy ratio mean 0.73 (max 0.94), iowait 0.90 cores, CPU PSI waiting 1.76% (the window's highest), load1 max 3.18. | Measured | `host_disk_io_busy_ratio`, `host_cpu_cores_by_mode[mode=iowait]`, `host_cpu_psi_waiting_ratio`, `host_load1` |
| `nightly-batch` overlapped `page-cache-peak`: job 18:51:37–18:53:30, exporter RSS max 2.885 GB, CPU about 2.0 cores. Connect reports only 29.7 MB and 0 CPU (about 97x under-count). | Measured | `connect_jobs`; `content_rss_bytes` and `content_cpu_cores[nightly-batch]`; `content_reported_rss_bytes[nightly-batch]` |
| `page-cache-peak` latency rose: client p95 355 / 327 / 323 ms (search / geo / lookup), versus 105 / 104 / 82 ms in `sessions-4`. This happened at only 2 sessions per service. | Measured | `load_summary` |
| Cache hits also slowed in `page-cache-peak`: `search-svc` hit p95 mean 287 ms versus 24 ms. The SQLite telemetry write p95 was 238 ms versus about 20 ms. These spanmetrics use the same `[5m]` rate window, so the `page-cache-peak` values also carry `sessions-8` burst latency, and `sessions-8` already read 213 ms (hit p95) and 177 ms (write p95). The magnitudes are therefore overstated. | Measured (lag-contaminated) | `span_search_request_p95_ms_by_cache_hit[true, search-svc]`; `span_telemetry_write_p95_ms[search-svc]` phase means |
| Lag-free evidence that hits slowed: `search-svc` client p50 was 89.7 ms in `page-cache-peak` with 42/70 cache hits (60%). In `sessions-2` it was 24.5 ms (38/72 hits) and in `memory-pressure-incident` 24.1 ms (42/77 hits), at the same 2 sessions. With more than half the requests being hits, a p50 near 90 ms means hits themselves were slow. Per-minute Tempo `telemetry.write` spans (sample-truncated) show a mean of 63 ms (max 161) in `page-cache-peak`, against about 8–10 ms in `memory-pressure-incident` / `devtest-overlap`. | Correlated (inference across phases, n=3 phases) | `load_summary` `search-svc` p50 and `cache_hits`; `tempo_telemetry_write_ms[search-svc]` phase mean / max |
| The `page-cache-peak` slowdown came from disk and CPU contention (scenario file I/O plus `nightly-batch`), with SQLite write stalls, not from memory shortage. | Inferred | Confirm with per-device await or queue depth, and `telemetry.write` spans correlated with disk busy at 15 s resolution. Refute if writes were slow while the disk was idle. |
| `search-svc`'s cache grew in every loaded phase and was never evicted: 1.79 → 2.60 → 2.84 → 3.22 → 3.48 GB (`sessions-8` → cooldown). | Measured | `span_cache_size_bytes[search-svc]` phase means |
| `geo-svc`'s cache plateaued at 838.9 MB (the 800 MiB cap) from `sessions-4` on. | Measured | `span_cache_size_bytes[geo-svc]` |
| `sandbox-dev`'s cache grew from 0.109 GB to 1.51 GB in `devtest-overlap` and was retained through cooldown. | Measured | `span_cache_size_bytes[sandbox-dev]` |
| `lookup-svc`'s 3.4 GB is two Connect jobs (two processes) of about 1.7 GB each. Each app shows 2 jobs (`process_count` = 8; `content_processes` = 2). | Measured | `connect_jobs` (`lookup-svc #1` peak 1.694 GB; `lookup-svc #2` peak 1.759 GB); `tempo_resource_sample_rss_bytes[lookup]` ≈ 1.7 GB |
| The 76 rejections all belong to the `sessions-8` burst on `lookup-svc` (connection limit), not to memory. The window-delta counter reads 54 at the last `sessions-8` point and reaches 76 by 18:53, inside `page-cache-peak`. It is a counter delta with no rate window, so this is export/scrape delay plus 1-minute averaging. The `increase(...[5m])` series stays non-zero into `memory-pressure-incident` (mean 11.0, max 27.5) purely through its 5-minute window. No rejections happened there. | Correlated / Inferred | `load_summary` `lookup-svc` rejected 76 in `sessions-8` and 0 elsewhere; `connect_requests_rejected_since_window_start` max 76 (1-minute points); `connect_requests_rejected_increase` phase stats |
| Used memory and client latency are only weakly associated across the 7 loaded phases (Spearman ρ ≈ 0.25 for `search-svc`; 0.29 geo, 0.21 lookup). The highest-used phase had baseline latency. With n=7 this is too small a sample to read as anything stronger than "no clear association". | Correlated | Phase mean of `host_mem_used_bytes` against `load_summary` p95 per service (n=7 phases, rank correlation, ties averaged) |
| By phase mean, naive "used" (MemTotal − MemFree) peaks in `sessions-8`, when MemFree was a mean of 0.54 GB (about 16.0 GB "used"). MemAvailable was a mean of 8.05 GB, so this is page cache, not consumption. The lowest single 1-minute MemFree point (0.175 GB, 18:56) is in `memory-pressure-incident`. | Measured | `host_mem_free_bytes` phase means and 1-minute points, `host_mem_available_bytes`, `host_mem_cached_bytes` (7.37 GB) in `sessions-8` |

## High-point table

Phase windows are from `timeline`. Statistics are per-phase from the 1-minute points (n=3). "Min available" is the lowest 1-minute point, computed from the bundle points; P1 uses the raw 15 s window minimum.

| Peak | Time / phase | Peak used | Min available | Top 3 contributors (bytes) | PSI stall | Major faults | Swap | Low avail | Page cache reclaimed | Rejections / in-flight | Higher search latency | Restart / OOM | Single-process growth |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| **P1** | 18:54:45–18:57:45, `memory-pressure-incident` | 15.67 GB phase max (14.18 mean) | **0.825 GB (5.0%)**, the window min | unattributed (standalone allocator) 5.18 GB max; `search-svc` 4.60 GB max; `lookup-svc` 3.43 GB | trace only (0.083% max) | yes, low (mean 4.2/s, max 5.5/s) | no (none configured) | **yes** | partly: Cached about 0.88 GB mean, at its floor. Most of it was freed by the `page-cache-peak` file deletion at 18:54:46; the pressure reclaimed about 0.25–0.5 GB more | no (0 rejected; pool busy ≤ 0.75) | no at the client (p95 106 / 99 / 71 ms) | no | yes: `search-svc` (cache 2.84 GB plus `/hog`); `geo-svc` `/hog` (+0.9 GB) |
| **P2** | 18:51:45–18:54:45, `page-cache-peak` | 11.44 GB max (10.64 mean) | 5.11 GB (31%) at the 18:53 point (phase mean 5.9) | `lookup-svc` 3.43 GB; `search-svc` 2.90 GB max; `nightly-batch` 2.885 GB (exporter) | yes, small (0.56% max, 0.30% mean) | **yes** (mean 20.1/s, max 27.7/s) | no | no | **yes**: Cached 7.58 → 5.26 GB mean while anon rose 7.86 → 10.04 GB | no new (load gen 0; Connect counter lag) | **yes** (client p95 323–355 ms, about 3.5x) | no | yes: `search-svc` cache 1.79 → 2.60 GB |
| **P3** | 18:57:45–19:03:46, `devtest-overlap` and `cooldown` (retained plateau) | 11.35 GB in cooldown; 11.11 GB max in devtest | 5.20 GB (31%) in cooldown | `search-svc` 3.67 GB; `lookup-svc` 3.42 GB; `sandbox-dev` 1.69 GB | no (about 0) | minimal (mean 0.7–1.5/s) | no | no | no: Cached stays about 0.81–0.83 GB and does not refill | no | no (devtest client p95 91–155 ms) | no | **yes**: `sandbox-dev` 0.28 → 1.69 GB; `search-svc` cache 3.48 GB retained |
| P4 (naive "used" only) | 18:48:45–18:51:45, `sessions-8-concurrent-search` | 8.99 GB max by MemTotal − MemAvailable; about 16.0 GB by MemTotal − MemFree | 7.56 GB (MemAvailable mean 8.05 GB) | `lookup-svc` 3.45 GB; `search-svc` 2.54 GB max; unattributed 1.48 GB max (`geo-svc` 1.35 GB max is 4th) | no (0.013%) | no (0.02/s) | no | no | slight (7.58 → 7.37 GB mean) | **yes**: 76 rejected on `lookup-svc` (connection cap of 4); in-flight max 12 on `search-svc` (raw window max of the sample-truncated Tempo series, consistent with the 12-wide bursts) | yes (p95 612 / 676 / 232 ms), from bursts | no | yes: `search-svc` |
| (minor) | 18:36:45–18:39:45, `idle-0` | 8.61 GB max | 7.94 GB at the 18:37 point, during the `nightly-batch` run (mean 9.36 GB) | `lookup-svc` 3.40 GB; `nightly-batch` 2.885 GB; unattributed 1.53 GB | no | no | no | no | no | no | not measurable (3 spans/min) | no | no |

## Did it hurt?

- **P1, `memory-pressure-incident`: no measured harm, but a near-miss with almost no headroom.**
  - **Measured:** client p95 stayed at baseline, with 0 rejections or errors, 0 OOM kills and no job restarts. Memory PSI was negligible.
  - **Why it was close to the limit:**
    - Margin to zero was about 0.82 GB at the lowest raw 15 s sample (0.88 GB as a 1-minute mean). The allocator's own log bottoms at 786 MiB (about 0.82 GB), so the sampled trough is close to the true one.
    - Reclaimable page cache was already down to about 0.8 GB.
    - There is no swap, so anonymous memory (application caches, `/hog`, the allocator) had nowhere to go.
  - **Inferred:** if `nightly-batch` (about 2.9 GB of anonymous memory) had overlapped this phase, the kernel would have had to OOM-kill something. Its run ended at 18:53:30, about 75 s before the phase began. Confirm by deliberately scheduling a render inside the pressure window and watching `node_vmstat_oom_kill` and `job_completion{exit_code=137}`.
  - The memory inside `search-svc` (cache 2.84 GB plus `/hog`) is resident anonymous memory and is not reclaimable by the kernel.

- **P2, `page-cache-peak`: harmful to latency, but not because memory ran out.**
  - **Measured:** p95 latency rose about 3.5x at only 2 sessions per service. Cache hits and SQLite telemetry writes slowed too. The spanmetrics figures (hits about 24 → 287 ms, writes about 20 → 238 ms) are inflated by `[5m]` carry-over from `sessions-8`. The lag-free client p50 (89.7 ms with 60% hits) and the Tempo `telemetry.write` spans (mean 63 ms) confirm the direction.
  - This coincided with disk saturation (busy up to 0.94), iowait of 0.9 cores, the window's highest CPU PSI, major faults of about 20/s, and a 2-core `nightly-batch` render.
  - **Measured:** page cache gave way to growing anonymous memory, mostly the 2.9 GB `nightly-batch` run. **Inferred:** the dropped pages were refaulted from a saturated disk, which would explain the major faults. The faults could equally be the notebook's own start-up reads, and the bundle has no `workingset_refault_file` to tell the two apart. That would make this the only phase where cache eviction had a visible cost.
  - **Inferred:** the harm came from I/O and CPU contention. Note that the phase did not behave as intended: Cached fell rather than rose.

- **P3, `devtest-overlap` / `cooldown` plateau: harmless at the time, but it is a ratchet.**
  - **Measured:** there was no pressure and latency was normal.
  - Used memory settled at 11.35 GB after load stopped, against 5.84 GB in `sessions-1`.
  - The +5.5 GB retained since `sessions-1` is in-process application memory. `search-svc` RSS grew 3.34 GB (unbounded cache at 3.48 GB), `sandbox-dev` grew 1.41 GB (unbounded cache at 1.51 GB) and `geo-svc` grew 0.73 GB (cache capped at 0.84 GB). `lookup-svc` (+0.02 GB) and unattributed memory (≈0) did not grow.
  - `lookup-svc`'s two ~1.7 GB processes were present from 18:33, so they are part of the floor in every phase, not of the ratchet.
  - None of the retained memory is reclaimable by the kernel, so each later peak starts from a higher floor.

- **P4, `sessions-8-concurrent-search`: the memory side is harmless; the service harm is not memory.**
  - Low MemFree here is page cache: MemAvailable was a mean of 8.05 GB, with no stalls and no faults.
  - The 76 rejections and the latency spike come from `lookup-svc`'s 4-connection cap and the synchronized bursts.

- **`idle-0`: harmless.** `nightly-batch` used about 2.9 GB and 2 cores, and MemAvailable stayed at or above 7.94 GB (lowest 1-minute point; phase mean 9.36 GB).

## Gaps and next telemetry

- **Resolution.** There are only 3 one-minute points per phase, and each point is the mean of four 15 s samples. Window min/max `stats` come from the raw 15 s samples. The 0.825 GB `MemAvailable` minimum matches the allocator's own lowest reading (786 MiB), so the pressure trough is well captured. Shorter dips elsewhere can still be averaged away; for example, the page-cache scenario logged MemAvailable 4255 MiB (4.46 GB) at 18:52:52, against a lowest 1-minute point of 5.11 GB. The per-phase minimums in the peak table were computed from the bundle points, not from the prompt's summary. The window min MemFree (158 MB, raw sample) cannot be assigned to a phase from 1-minute means; the lowest 1-minute MemFree is in `memory-pressure-incident`. Needed: export the 15 s points (the scrapes already run at 15 s) and per-phase min statistics.
- **Reclaim mechanics.** The bundle lacks `node_vmstat_pgscan_direct`, `pgsteal_*` and `workingset_refault_file`. These would distinguish kswapd from direct reclaim and test the `page-cache-peak` refault hypothesis. PSI "full" is present: `host_mem_psi_stalled_ratio` is the rate of `node_pressure_memory_stalled_seconds_total`, the "no process could make progress" counter. The kernel's avg10/avg60 averages are not exported by node_exporter, but the counter rate covers them.
- **Spanmetrics lag.** `[5m]` rate windows smear `sessions-8` latency into `page-cache-peak`, and `page-cache-peak` latency into `memory-pressure-incident`. Recompute with `[1m]` or use raw Tempo spans. The Tempo search and telemetry-write series here are `sample_truncated`; the TraceQL-metrics series are not.
- **Disk attribution.** There is no per-device await or queue depth, and no per-process I/O. These are needed to confirm SQLite write stalls as the latency mechanism in `page-cache-peak`.
- **The doubled always-on jobs.** Each app has two jobs, and `lookup-svc`'s second one holds about 1.7 GB despite `max_processes=1`. The finished job of each pair has an `end_time` of about 19:23. That is after the window end (19:03:46) but before the bundle export (19:30:43), and exactly `idle_timeout` after its 18:33 start. This is not a data error: one worker per app exited after the window, consistent with an idle-timeout exit. Why two workers ran at all under `max_processes=1` is still open. Confirm with Connect process listings and `/proc` PIDs per job. `tempo_worker_lifecycle` spans are missing.
- **OOM risk test.** No swap is configured, so swap cannot act as a safety valve; it reads zero by construction. Headroom is only testable by repeating `memory-pressure-incident` with a `nightly-batch` render overlapping it, plus capturing cgroup `memory.events` (oom, oom_kill, high) per content process.
- **Unattributed memory.** This is derived as host used minus attributed RSS. A direct per-process RSS for the standalone allocator and the monitoring stack would confirm that the 3.7 GB rise is the allocator.

## Fact-check notes

Checked against `bundle/out/bundle.json` (the per-phase stats were recomputed from the 1-minute points the same way the compact bundle view does), `load/out/summary.json`, `load/out/timeline.json` and the two `load/out/scenario-*.log` files. About 95 figures and metric names were checked. Most matched, including host memory, PSI, faults, swap, OOM, disk, per-app RSS and CPU, cache sizes, jobs, rejections, TraceQL p95 and client latency. Changes:

1. **Answer, page cache "drained" by the pressure peak: wrong attribution.** Cached fell from 6.78 to 1.03 GB at the 18:54:45 boundary, when the `page-cache-peak` cleanup deleted its 8 GiB file (`load/scenarios/page_cache_peak.sh` runs `rm -f`). The pressure reclaimed only the last ~0.25–0.5 GB. Added an evidence row and corrected the P1 "page cache reclaimed" cell.
2. **Answer, naive used measure.** It peaks in `sessions-8` only by phase mean; the lowest 1-minute MemFree (0.175 GB) is in `memory-pressure-incident`. Qualified the Answer and the evidence row.
3. **Answer, allocator size.** The 5.18 GB unattributed figure is about 1.46 GB baseline plus about 3.7 GB allocator, not all allocator. The evidence row now notes that the contributor sum matches used memory by construction, and that the allocator's logged 3456 MiB corroborates the rise.
4. **Peak table, "Min available".** The summary the author saw had no per-phase minimums, so this column now uses the lowest 1-minute point: P2 5.11 GB (was "≤ 5.9 GB"), P4 7.56 GB (was the mean), `idle-0` 7.94 GB (was "about 9.4 GB mean").
5. **Peak table, P4 top 3.** Unattributed (1.48 GB max) outranks `geo-svc` (1.35 GB).
6. **`page-cache-peak` latency.** The cache-hit (287 ms) and telemetry-write (238 ms) spanmetrics share the `[5m]` lag the author applied only to `memory-pressure-incident`; `sessions-8` already read 213 / 177 ms. Marked them lag-contaminated and added lag-free corroboration: client p50 89.7 ms with 60% hits, and Tempo `telemetry.write` mean 63 ms. The refault mechanism is now labeled Inferred (no `workingset_refault_file`).
7. **P3 ratchet: wrong attribution.** The "second ~1.7 GB `lookup-svc` process" was present from 18:33 and is not retained growth. The +5.5 GB since `sessions-1` is `search-svc` +3.34, `sandbox-dev` +1.41 and `geo-svc` +0.73 GB.
8. **P1 margin.** 0.82 GB is the raw 15 s minimum, not a 1-minute sample (the 1-minute minimum is 0.88 GB). The allocator log (786 MiB) agrees, so "the true trough may be lower" was overstated. Resolution gap reworded: scrapes are already 15 s; the bundle downsamples them.
9. **Rejections.** The `since_window_start` series has no rate window, so its rise into `page-cache-peak` is export/scrape delay. Noted that the `increase[5m]` series is non-zero in `memory-pressure-incident` (max 27.5) only through its window.
10. **Spearman ρ.** Recomputed as 0.25 for `search-svc` (0.29 geo, 0.21 lookup), not 0.26, with the n=7 small-sample caveat. Spanmetrics range in `memory-pressure-incident` corrected to 300–345 ms (search 345).
11. **Gaps.** PSI "full" is not missing: `host_mem_psi_stalled_ratio` is the full counter (its node_exporter HELP text reads "no process could make progress"). The 19:23 job `end_time` values are not a data oddity: they come after the window, before the 19:30:43 export, and exactly `idle_timeout` after each start.

Unchanged but worth knowing:
- The `nightly-batch` gap (exporter 2.885 GB against Connect-reported 29.7 MB, about 97x) checks out.
- The "near-miss" verdict for `memory-pressure-incident` is supported.
- The OOM counterfactual remains a hypothesis.
