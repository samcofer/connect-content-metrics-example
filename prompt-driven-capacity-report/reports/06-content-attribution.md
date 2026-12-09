# 06 Resource use by content item

- Model: `claude-opus-5-5` (requested `us.anthropic.claude-opus-5-5`, provider `bedrock`)
- Bundle window: 2026-12-09T18:36:45Z to 2026-12-09T19:03:46Z (`bundle/out/bundle.json`)
- Input: compact bundle view (series stats plus per-phase mean/max/n)
- Generated: 2026-12-09T19:35:56Z
- Stop reason: `end_turn`; tokens: input 425, output 16950, cache write 132239

> AI-generated analysis of lab telemetry. Check every figure against the named series.

---
# 06 Resource use by content item

## Answer

On memory, the host is used mostly by three things: `lookup-svc`'s fixed ~3.4 GB, `search-svc`'s unbounded cache, and OS page cache. `search-svc` grows from 0.29 GB to a 4.7 GB peak and keeps 3.7 GB at cooldown. The 4.7 GB peak includes the `/hog` allocation in `memory-pressure-incident`; the 3.7 GB retained at cooldown is mostly cache (3.48 GB). Page cache is ~7.5 GB early, is reclaimed down to ~0.8 GB under pressure, and does not recover within the window.

On CPU, the host is mostly idle. The production services each average about 0.03–0.04 cores and stay at or below 0.25 cores at peak. The only large CPU consumer is `nightly-batch` (~2 cores per run, 2 runs in the window). The `page-cache-peak` scenario outside Connect shows mostly as I/O wait (~0.9 cores). I/O wait is idle CPU time spent waiting on disk, not CPU work.

Every FastAPI app has **2 processes and 2 concurrent Connect jobs**, despite `max_processes=1`. For `lookup-svc` both processes hold the ~1.7 GB dataset, which doubles its fixed footprint.

For the four FastAPI apps, measured and Connect-reported RSS agree closely. CPU agrees at p95, but the reported medians (≤ 0.010 cores) are under half of the measured ones for the three production apps (0.022–0.026 cores), and the reported series has spikes (up to 0.61 cores) that the exporter does not see. For `nightly-batch`, Connect under-reports memory about 97× (29.7 MB vs 2.885 GB) and reports CPU as 0 instead of ~2 cores.

Attributed RSS plus unattributed memory reconciles with host used memory within ~1% in every phase. However, this match holds by construction and is not an independent check.

Confidence: **high** for memory attribution, **medium** for CPU attribution outside Connect, **low** for `nightly-batch` window averages (6 one-minute points, 15 raw 15 s samples).

## Evidence

| Statement | Kind | Source series and statistic |
|---|---|---|
| Each FastAPI app runs 2 processes throughout the window | Measured | `connect_content_processes` = 2 for all apps in every phase (exporter); `connect_process_count[run_fastapi_app]` = 8 (prometheus) |
| Two concurrent jobs per app. `lookup-svc`'s two jobs average 1.727 GB and 1.689 GB; the second job of each other app is ~78 MB | Measured | `connect_jobs`: `lookup-svc #2` and `lookup-svc #1` (lookup-svc); `search-svc #1` mean 77.8 MB (search-svc) |
| `lookup-svc` exporter RSS (~3.4 GB) is about twice the in-process RSS (~1.71 GB) | Measured | `connect_content_rss_bytes[lookup-svc]` median 3.417 GB vs `span_content_rss_bytes[lookup-svc]` median 1.734 GB |
| `search-svc` RSS climbs every phase through `memory-pressure-incident`, dips after the `/hog` release, and is retained at cooldown | Measured | `connect_content_rss_bytes[search-svc]` phase means 0.285 → 4.472 (mpi) → 3.413 (devtest-overlap) → 3.671 GB (cooldown) |
| `search-svc` RSS tracks its in-process cache | Correlated | `span_cache_size_bytes[search-svc]` phase means vs `connect_content_rss_bytes[search-svc]` phase means, n=9 phases, Pearson r = 0.96 (0.999 excluding mpi). RSS minus cache is 0.18–0.32 GB in the other 8 phases and 1.63 GB in mpi (the `/hog`). Cache = 3.48 GB of 3.67 GB RSS at cooldown |
| `geo-svc` cache plateaus at its cap | Measured | `span_cache_size_bytes[geo-svc]` reaches 838.9 MB (= 800 MiB) in sessions-4 (phase max; mean 787 MB) and stays at exactly 838.9 MB from sessions-8 onward |
| `nightly-batch` uses ~2.9 GB and ~2 cores per run; Connect reports 29.7 MB and 0 CPU | Measured | `connect_content_rss_bytes` max 2.885 GB; `connect_content_cpu_cores` max 2.004; `connect_content_reported_rss_bytes` max 29.70 MB; `connect_content_reported_cpu` max 0 |
| Page cache was already ~7.55 GB at idle, fell during `page-cache-peak`, and was evicted in the incident | Measured | `node_memory_Cached_bytes` phase means 7.549 → 5.261 (pcp) → 0.882 (mpi) → 0.835 GB (cooldown) |
| The cache drop happened without swap or OOM, and with small stalls | Measured | `SwapTotal` = 0 (no swap configured, so "no swap" holds by configuration); `oom_kill` increase = 0; memory PSI stalled max 0.0074 (pcp); major faults max 38.98/s |
| The standalone allocator shows only in unattributed memory | Measured | `connect_content_unattributed_rss_bytes` mpi mean 3.952 GB, max 5.182 GB vs ~1.45 GB baseline |
| The unattributed baseline (OS + Connect + monitoring) is ~1.4–1.5 GB | Measured | same series, median 1.487 GB; cooldown 1.524 GB |
| In each app, one of the two jobs starts 4–5 s before the job that carries the load. That job shows ≤ 0.010 peak CPU and flat memory, and ends (status 2, exit 0) exactly `idle_timeout` after it started | Measured | `connect_jobs`: `lookup-svc #1`, `search-svc #1`, `geo-svc #1`, `sandbox-dev #1` start 18:33 and end 19:23, after the window. Content inventory `idle_timeout` setting |
| The second process per app is an idle duplicate worker that served no traffic and was reaped by `idle_timeout` after the run. Confirm with `ps` / Connect job logs; refute if Connect routed any request to it | Inferred | Row above; `tempo_resource_sample_rss_bytes[search-svc]` 1-min means ≈ half of `span_content_rss_bytes[search-svc]` (cooldown 1.836 vs 3.595 GB), which fits samples averaged across a loaded and an idle (~72 MB) worker |

## Attribution table: whole window (18:36:45–19:03:46, 27 min)

Notes on how the numbers were derived:
- **Means** are equal-weight averages of the 9 phase means (n = 3 one-minute points each); p95 and peak come from the series `stats`. `nightly-batch` is the exception: its time-averages count it as 0 when it is not running and weight partial minutes by presence (see Fact-check notes).
- **Host denominators** are 16.55 GB RAM (`host_mem_total_bytes`) and 4 cores (`host_cpu_count`).
- **Host CPU mean** = `host_cpu_utilization_ratio` × 4 ≈ 0.62 cores. This includes I/O wait (~0.13 cores) and steal (~0.03 cores).

| Category | CPU mean (cores) | CPU p95 (cores) | RSS mean | RSS peak | Reclaimable | Processes | Connections (Connect sample p95 / max; span `search.inflight` max, from a truncated span sample, so a lower bound) | Share: RAM mean / CPU mean |
|---|---|---|---|---|---|---|---|---|
| search-svc | 0.037 | 0.104 | 2.08 GB | 4.71 GB | none (app cache is anonymous) | 2 | 0.5 / 2.33; 12 | 12.6% / 0.9% |
| geo-svc | 0.035 | 0.086 | 0.99 GB | 2.21 GB | none | 2 | 0.33 / 1.83; 8 | 6.0% / 0.9% |
| lookup-svc | 0.032 | 0.104 | 3.42 GB | 3.45 GB | none (static dataset, ×2 processes) | 2 | 0.17 / 0.33; **4** (= limit) | 20.6% / 0.8% |
| sandbox-dev (dev-test) | 0.013 | 0.088 | 0.51 GB | 1.69 GB | none | 2 | 0.17 / 0.5; 2 | 3.1% / 0.3% |
| nightly-batch | ~0.23 (time-avg) / ~2.0 while running | 2.004 | ~0.32 GB (time-avg) / ~2.9 GB (median) while running | 2.885 GB | none | 2–3 | n/a | 1.9% / ~6% (low confidence, n=6 one-minute points) |
| Other Connect content (`otel-smoke`, old-GUID copies) | 0 | 0 | 0 | 0 | — | no exporter series | — | 0% |
| Unattributed (OS, Connect, monitoring, scenario processes) | ~0.27 (residual; ≈0.13 of it iowait, 0.03 steal) | not derivable | 1.75 GB | 5.20 GB | — | not measured | — | 10.5% / ~7% |
| OS page cache (`Cached`) + buffers | — | — | 5.04 GB + 0.11 GB | 7.59 GB | yes (reclaimed in mpi) | — | — | 30.5% |
| Reclaimable slab (`SReclaimable`) | — | — | 0.29 GB | 0.36 GB | yes | — | — | 1.8% |

The "other content" GUIDs are `otel-smoke` plus old-GUID copies of `sandbox-dev`, `lookup-svc`, `nightly-batch`, `search-svc` and `geo-svc`. The old GUIDs appear only as stale `job_completions` / `job_duration` or span-metric values in idle-0 to sessions-4. `otel-smoke` appears only as a `job_completions` series that is 0 throughout. They are not in the content inventory and have no exporter RSS series. If they consumed anything, it would sit inside the flat ~1.5 GB of unattributed memory.

## Attribution table: top 2 peak phases

The two phases are chosen as follows:
- `memory-pressure-incident` has the highest used memory: mean 14.18 GB, max 15.67 GB, and `MemAvailable` min 0.82 GB (5%).
- `page-cache-peak` has the highest CPU (mean 2.37 cores, max 3.48 cores) and the second-highest maximum used memory (11.44 GB).

All figures are phase mean (max).

| Category | memory-pressure-incident: CPU | RSS | RAM share | page-cache-peak: CPU | RSS | RAM share |
|---|---|---|---|---|---|---|
| search-svc | 0.027 (0.029) | 4.47 (4.60) GB | 27.0% | 0.021 (0.028) | 2.85 (2.90) GB | 17.2% |
| geo-svc | 0.024 (0.029) | 2.07 (2.18) GB | 12.5% | 0.029 (0.030) | 1.17 (1.20) GB | 7.1% |
| lookup-svc | 0.022 (0.027) | 3.42 (3.43) GB | 20.7% | 0.020 (0.025) | 3.43 (3.43) GB | 20.7% |
| sandbox-dev | 0.005 | 0.27 GB | 1.6% | 0.004 | 0.28 GB | 1.7% |
| nightly-batch | not running | 0 | 0% | 1.86 (2.00) while running (~1.07 phase-avg) | 2.54 (2.89) GB while running, n=2; ~1.45 GB phase-avg | 15.3% while running; 8.8% phase-avg |
| Unattributed | ≈0.30 incl. 0.14 iowait | 3.95 (5.18) GB | 23.9% | ≈1.2 incl. 0.90 iowait (residual) | 1.47 (1.48) GB | 8.9% |
| Page cache (`Cached`) | — | 0.88 (1.03) GB | 5.3% | — | 5.26 (6.78) GB | 31.8% |
| SReclaimable | — | 0.20 GB | 1.2% | — | 0.26 GB | 1.6% |
| Host total | 0.37 cores (9.3%), max 0.70 | used 14.18 GB, avail 2.37 GB | 85.7% used | 2.37 cores (59%), max 3.48 | used 10.64 GB, avail 5.91 GB | 64.3% used |

Additional observations on these phases:
- **Processes** stayed at 2 per FastAPI app in both phases; `nightly-batch` ran 2–3 processes.
- **Connections** sampled by Connect in mpi were ≤ 0.17 for every app.
- **`page-cache-peak` is confounded.** Its CPU peak is mostly the second `nightly-batch` run (job `nightly-batch #2`, 18:51:37–18:53:30) plus disk I/O from the scenario (`host_disk_io_busy_ratio` mean 0.73). At the 18:53 peak minute, host CPU is 3.48 cores, of which `nightly-batch` is 2.00 and iowait is 1.17.
- **`page-cache-peak` only partly did what its name says.** Cached *fell* from ~7.58 GB (sessions-8) to 4.31 GB at 18:53 while the second `nightly-batch` run (~2.9 GB) was resident. Free memory was already ~0.35 GB, so the batch's allocation came out of page cache. Cached then rose to 6.78 GB (the phase max) at 18:54, after the run ended. The phase mean (5.26 GB) is therefore below the earlier level, and the "Cached rises" intent is visible only in the last minute. `MemAvailable` stayed ≥ 5.1 GB (1-min means) throughout the phase (`host_mem_cached_bytes`, `host_mem_free_bytes`, `host_mem_available_bytes` 1-min points).
- **Demand peak.** For reference, `sessions-8-concurrent-search` was the demand peak (76 rejections, all on `lookup-svc` per `load_summary`). Connect's own counter, read as the in-window increase rather than the lifetime total, agrees: `connect_requests_rejected_since_window_start` last = 76. It is labeled only by runtime type (`python-fastapi`), so the per-app split comes from `load_summary` alone, and its 1-min points keep rising after the phase ends (54 at 18:51, 71.5 at 18:52, 76 at 18:53). That is likely export lag, because `load_summary` records 0 rejections in `page-cache-peak`. Even at this peak, the four FastAPI apps together used only ~0.34 cores mean.

## Exporter vs Connect's own numbers

| App | RSS measured vs reported | CPU measured vs reported | Gap and explanation |
|---|---|---|---|
| search-svc | median 2.125 vs 2.058 GB; max 4.707 vs 4.707 | median 0.022 vs 0.010; p95 0.104 vs 0.100; max 0.248 vs 0.260 | Within ~3% on RSS. The reported CPU is coarse (min 0, steps of ~0.0025) and often reads 0. |
| geo-svc | median 1.044 vs 1.045; max 2.214 vs 2.222 | median 0.024 vs 0.010; p95 0.086 vs 0.100; max 0.208 vs **0.610** | RSS matches. The reported CPU spike of 0.61 (also `connect_jobs` `peak_cpu_fraction` 0.6103) has no measured counterpart. It is likely a short-interval sampling artefact; the bundle cannot confirm this. |
| lookup-svc | median 3.417 vs 3.417; max 3.449 vs 3.450 | median 0.026 vs 0.010; p95 0.104 vs 0.110 | Match. Both sources sum the two ~1.7 GB processes. |
| sandbox-dev | median 0.279 vs 0.279; max 1.692 vs 1.692 | median 0.004 vs 0; max 0.114 vs 0.310 | RSS matches; reported CPU spike as for geo-svc. |
| **nightly-batch** | max **2.885 GB vs 29.70 MB** (~97×) | max **2.004 vs 0** | Expected large gap. Connect measures only the render supervisor, while the exporter sums the 3-process subtree. The Connect API job metrics (`connect_job_memory_bytes` 29.67 MB, `cpu_fraction` 0) and `connect_jobs` (`peak_memory_bytes` 29.7 MB) agree with the Connect series, so Connect undercounts consistently. **Use the exporter numbers.** |

## Does it add up?

The check is attributed RSS (`content_rss_bytes_by_workload` production + dev-test) plus `connect_content_unattributed_rss_bytes`, compared with `host_mem_used_bytes`. All values are phase means.

| Phase | Production | Dev-test | Unattributed | Sum | Host used | Difference |
|---|---|---|---|---|---|---|
| idle-0 | 5.382 | 0.297 | 1.498 | 7.177 | 7.187 | −0.01 |
| sessions-1 | 4.054 | 0.280 | 1.521 | 5.855 | 5.840 | +0.02 |
| sessions-2 | 4.592 | 0.279 | 1.376 | 6.247 | 6.235 | +0.01 |
| sessions-4 | 5.411 | 0.279 | 1.433 | 7.123 | 7.091 | +0.03 |
| sessions-8 | 6.869 | 0.279 | 1.449 | 8.597 | 8.502 | +0.10 |
| page-cache-peak | 8.900 | 0.279 | 1.465 | 10.644 | 10.640 | 0.00 |
| mem-pressure | 9.961 | 0.268 | 3.952 | 14.181 | 14.180 | 0.00 |
| devtest-overlap | 7.963 | 0.978 | 1.492 | 10.433 | 10.370 | +0.06 |
| cooldown | 8.133 | 1.692 | 1.524 | 11.349 | 11.350 | 0.00 |

- **The sums match within ≤ 0.1 GB (≤ 1.1%).** The residuals most likely come from 1-minute sample misalignment. This check needs the `by_workload` sum, which counts `nightly-batch` as 0 in the 15 s samples where it is absent. With the per-app `nightly-batch` points instead, idle-0 would over-count by ~0.5 GB, because those points average only the samples where the job existed. Because "unattributed" is defined as host used minus attributed, this agreement is arithmetic, not independent validation.
- **Independent cross-check (Measured).** At cooldown, `AnonPages` is 10.72 GB against 9.83 GB of attributed RSS. Used minus anon is 0.63 GB, which is plausible for slab, page tables and kernel memory, and does not suggest gross double counting. RSS can still overcount shared pages across the 2 processes per app; PSS would settle this.
- **Page cache is outside "used".** It sits in `MemAvailable` together with free memory. For example, at idle-0 Free 1.69 + Cached 7.55 + SReclaimable 0.35 + Buffers 0.15 = 9.74 GB, against `MemAvailable` of 9.36 GB.

## Gaps and next telemetry

- **Duplicate workers.** Each app has 2 processes and 2 open jobs. The idle job of each app has an `end_time` of 19:23, after the window end (19:03:46) but before the bundle export, so it is a real later exit, not a data-quality flag. Each of those exits comes exactly `idle_timeout` after the job started. To resolve this, collect per-PID RSS, PSS and start time from `/proc`, plus Connect job logs, and determine whether the second process serves traffic.
- **Unattributed breakdown.** The unattributed category cannot be split into OS, Connect server and monitoring stack. Process-exporter or cgroup (systemd slice) memory and CPU series would close this. Unattributed CPU here is only a residual of host minus content, and it mixes in iowait and steal.
- **`nightly-batch` sampling.** Only 6 one-minute points cover 2 runs, so window means and p95 are weak. Those points also average only the samples in which the job existed, so they overstate partial minutes. Collection is already at 15 s (15 raw samples in the window); the bundle's 1-min downsampling loses that detail. Exporting the raw 15 s samples, or a per-content series that is time-weighted like the `by_workload` sum, would fix this.
- **Connect rejections by app.** `connect_requests_rejected_*` carries only `rejection_type`, not content, so the per-app split relies on `load_summary`. A per-content rejection label would close this.
- **Connections.** The Connect connection series is a sparse sample that misses bursts: `lookup-svc` max 0.33 while spans show `search.inflight` of 4. The span figure itself comes from a truncated Tempo sample (2000-trace limit), so it is a lower bound. A per-app active-connection gauge from Connect, scraped at ≤ 5 s, is needed.
- **Window means.** The whole-window means here are averages of phase means, not raw-point means. The raw 1-minute series would give exact means and per-category CPU p95 for the unattributed residual.

## Fact-check notes

I checked every figure against `bundle/out/bundle.json`: series `stats`, per-phase mean/max/n recomputed from the 1-minute points, `connect_jobs`, the content inventory and `load_summary`. `load/out/summary.json` and `timeline.json` are identical to the bundle copies. Most figures matched within rounding: the per-app CPU/RSS means, p95s and peaks, the host memory breakdown, the Connect-reported comparison and the reconciliation sums. These are the changes:

- **`nightly-batch` time-averages were overstated.** The figures were ~0.31 cores and ~0.41 GB (2.5% / 7.7%). The per-app 1-min points average only the 15 s samples in which the job existed, so a minute holding one 15 s sample counts as a full minute at ~2.9 GB. The RSS time-average now comes from `content_rss_bytes_by_workload[workload=production]` minus the three FastAPI production series: ~0.32 GB (1.9%). The CPU time-average now weights each minute by sample presence: ~0.23 cores (~6%). In `page-cache-peak` the phase-average changes from ~1.24 to ~1.07 cores, and I added an RSS phase-average of ~1.45 GB (8.8%). The unattributed CPU residual changes from ~0.20 to ~0.27 cores in the whole window, and from ≈1.06 to ≈1.2 cores in `page-cache-peak`.
- **Duplicate-worker end times.** The 19:23 `end_time` values had been called a data-quality flag because they fall "after the bundle was generated (19:03:46)". 19:03:46 is the window end; the bundle was exported later. The four idle jobs each end exactly `idle_timeout` after they started. I added that observation and refined the hypothesis to match it.
- **`page-cache-peak` Cached.** The old text said the phase "did not do what its name says". Cached dropped to 4.31 GB while `nightly-batch` was resident, then rose to 6.78 GB at 18:54 after the run ended. The text now says the phase is confounded rather than failed.
- **Wording and attribution.** I made five wording fixes:
  - The `search-svc` 4.7 GB peak includes `/hog`.
  - RSS "climbs every phase" now says "through `memory-pressure-incident`", because it dips in `devtest-overlap`.
  - The `geo-svc` cache reaches its cap *during* sessions-4 and is flat from sessions-8.
  - I/O wait is idle time, not a CPU consumer.
  - "Measured and Connect-reported agree closely" now applies to RSS only. CPU medians differ by more than 2×.
- **Added from the bundle.** I made five additions, all taken from the bundle:
  - Pearson r for `search-svc` cache vs RSS (0.96 over 9 phases), in place of "visual co-movement".
  - Connect's in-window rejection counter (`connect_requests_rejected_since_window_start` = 76, not the lifetime `requests_rejected_total`) as corroboration of `load_summary`.
  - The note that `tempo_search_inflight` is `sample_truncated`, so its maxima are lower bounds.
  - The note that "no swap" holds by configuration (`SwapTotal` = 0).
  - A rejections-by-app telemetry gap.
