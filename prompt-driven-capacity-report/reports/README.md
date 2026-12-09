# reports: generated capacity and health reports

The 15 reports below were generated with Claude from one evidence bundle exported from the lab
host after a full load run. Each answers one capacity question; the method is in
[INTEGRATION.md step 9](../INTEGRATION.md#9-reports-workstation).

- Bundle window: 2026-12-09T18:36:45Z to 2026-12-09T19:03:46Z (9 phases x 180 s; `bundle/out/bundle.json`, committed
  with the placeholder identifiers below)
- Model: `claude-opus-5-5` through Amazon Bedrock (`us.anthropic.claude-opus-5-5`), adaptive thinking, effort `medium`
- Every report finished with stop reason `end_turn`. Each header records the model, the bundle window, the input and the token usage.

**The lab and its data are synthetic.** The Connect server, Linux memory accounting and `/proc`
measurements are real. The five content items, the traffic, the page-cache peak and the
memory-pressure incident are designed and scripted (see [../README.md](../README.md#what-is-real-and-what-is-synthetic)).
No real users or customer workloads are involved. The reports are AI-generated analysis: check
every figure against the series it names.

## Index

| Report | Question | Headline answer |
| --- | --- | --- |
| [01](01-host-review-summary.md) | One-page review: status, findings, risks | Status: amber (medium confidence). About 2,800 production plus 214 dev/test searches, with no OOM kills or restarts. Two problems: `lookup-svc` burst rejections, and non-reclaimable memory that keeps growing. At 2x demand, that limit and the `search-svc` cache become binding. |
| [02](02-host-health.md) | Is the host keeping up with its load? | Healthy at the end of the window (CPU 3.4%, no stalls, empty queue), but `MemAvailable` fell from 10.7 GB (`sessions-1`) to 5.2 GB (`cooldown`). One service failure: `lookup-svc` rejected 76 of 399 requests (19%) during the burst phase. |
| [03](03-memory-accounting.md) | Where does the 16 GB go, and is any of it a real shortage? | A mix that shifts over the run. About 7.5 GB of reclaimable page cache early on is gone by cooldown (0.8 GB). It turned over during the page-cache scenario's 8 GiB write, then about 5.8 GB dropped at once when that script deleted its file. Over the run, non-reclaimable anonymous memory grew about 5.5 GB (the in-process caches), on top of a constant 3.4 GB `lookup-svc` baseline (two ~1.7 GB jobs, double the design). Real pressure only in the incident: `MemAvailable` 0.82 GB (5%), no OOM kills. |
| [04](04-memory-high-points.md) | What drove the memory high points, and did they hurt? | The highest peak (incident: used 15.67 of 16.55 GB) did no measurable harm. The peak that hurt service was `page-cache-peak` (client search p95 about 3.5x). The likely cause (inferred, confounded) is I/O and CPU contention with a `nightly-batch` run, not a memory shortage. |
| [05](05-incident-reconstruction.md) | Incident window, `memory-pressure-incident` (18:54:45Z-18:57:45Z) | Deliberate allocations (`/hog` in `search-svc` and `geo-svc`, plus an allocator outside Connect) on top of a high non-reclaimable floor drove `MemAvailable` to 0.82 GB. Page cache was not the cushion. The page-cache script deleted its file at the phase boundary (about 5.8 GB dropped), so the kernel reclaimed only about 0.25-0.5 GB more under the allocator. No OOM kills, no restarts, no rejections. Confidence high. |
| [06](06-content-attribution.md) | Which content item uses what? | Memory goes to `lookup-svc`'s fixed ~3.4 GB, `search-svc`'s cache (3.48 GB by cooldown; its RSS peaked at 4.7 GB in the incident, including the 1.5 GiB `/hog`) and page cache (7.5 GB early, 0.8 GB from the incident on). CPU is mostly idle. `nightly-batch` (~2 cores per run) is the largest CPU user, and Connect under-reports its memory about 97x. |
| [07](07-warm-service-footprint.md) | What do the warm services hold at rest? | At idle the three services hold 3.94 GB RSS (23.8% of host) and about 0.016 cores, mostly `lookup-svc`'s 3.40 GB. Retained caches raise the "idle" footprint to 8.13 GB at cooldown. The cold-start benefit is not measurable: there were no restarts. |
| [08](08-cache-cost-benefit.md) | What does each cache cost, and what does it save? | About 5.8 GB of non-reclaimable in-process cache by cooldown (`search-svc` 3.48 GB, `sandbox-dev` 1.51 GB, `geo-svc` capped at 0.84 GB). A hit is about 4x faster than a miss. `geo-svc`'s 0.84 GB LRU gets nearly the same hit rate (0.47-0.53) as `search-svc`'s 3.5 GB unbounded cache (0.53-0.60). |
| [09](09-dev-test-share.md) | What does the dev/test workload cost the host? | Memory, not CPU: about 1.7 GB RSS at cooldown, which is 0.3 GB at rest plus about 1.4 GB of retained cache growth (the app counts its cache at 1.51 GB). CPU is about 0.085 cores in `devtest-overlap`. Production latency shows no measurable change, and taking dev/test off the host would not have prevented the incident. |
| [10](10-session-scaling.md) | How does resource use scale with sessions? | Flat from 1 to 4 sessions (about 0.01 cores per session; the report's 0.012-0.014 slope also includes the burst phase). Memory follows distinct queries, not concurrency. The bend is at 8 sessions plus bursts: `lookup-svc` rejects 19%, and `search-svc`/`geo-svc` client p95 rises about 6x while host CPU is about 12%. |
| [11](11-search-bursts.md) | Do bursts of simultaneous searches cost anything? | Yes at the service level, not at the host level. p95 roughly triples server-side (about 6x client-side), and cache hits slow from 24 to 200 ms (contention inside the worker). `lookup-svc` rejects 76 of 399 requests. Host CPU stays at about 12%, with no memory pressure. |
| [12](12-noisy-neighbors.md) | Does one busy workload slow the others? | Weakly. The only clear effect is during `page-cache-peak`, where `nightly-batch` and the host disk scenario overlapped and production p95 rose 3.4-4.3x (confounded). The dev/test overlap cost about 1.2-1.4 GB of memory and had no measurable latency effect (production client p95 0-12% above `sessions-4`, n=1 phase). |
| [13](13-side-write-cost.md) | Does the per-request side write cost anything? | A small cost in the request path: about 9 ms typical and 20 ms p95, 15-23% of a search. No separable resource cost. Under bursts and I/O contention (`sessions-8`, `page-cache-peak`), write p95 rose about 7-12x (150-240 ms) and was about 60-67% of request p95 for `search-svc`/`geo-svc`, and for `lookup-svc` in `page-cache-peak`. The higher incident-phase values (up to 254 ms, 75%) are `[5m]` carry-over. |
| [14](14-margins-first-limit.md) | How much margin is left, and which limit binds first? | The tightest margin is `lookup-svc`'s 1 worker x 4 connections. The host was stable up to `sessions-4` and `devtest-overlap`. Next in line: `search-svc`'s retained cache memory, then queueing inside the worker under bursts. |
| [15](15-load-multipliers.md) | What would 1.5x / 2x / 4x load do? | Projected (observed at 1x: 19%). First symptom: `lookup-svc` burst rejections (about 21-25% at all three multiples). First host-level failure: memory, from `search-svc`'s unbounded cache. From a fresh start, about 750-950 distinct queries exhaust `MemAvailable` (about 10-12 / 7-9 / 3.5-4.5 min at sustained peak). From the end-of-window state it takes only about 3.5 / 2.6 / 1.3 min. Then the OOM killer runs (no swap). |

`img/` holds screenshots of dashboard rows 1-4. They are not part of the generated reports. Rows 5
and 6 are not included because their span-metric legends label series by content GUID.

## Reading caveats

- `requests_rejected_total` already stood at 39 from content tested before the five apps
  existed (39 at window start, 115 at window end). The reports use the window-relative series
  (76, which matches `load_summary`). Read the raw counter as `increase()` over the window.
- The span-metric series (`span_*` p95s and hit ratios) and
  `connect_requests_rejected_increase` use a `[5m]` rate window. That is longer than a
  3-minute phase, so each phase's points also contain the previous phase. Use `load_summary`
  for phase-exact latency and rejections. For example, the server-side p95 of 300-345 ms in
  `memory-pressure-incident` is carry-over: client p95 in that phase was 71-106 ms.
- `page-cache-peak` did not raise page cache. `Cached` fell from 7.6 to 4.3 GB during the
  scenario's 8 GiB write. The script then deleted its file at the phase boundary (about 5.8 GB
  dropped in one step), so `memory-pressure-incident` started with about 1.3 GB of page cache.
- `traces_span_metrics_*` still carries GUIDs of deleted earlier deploys. Use the bundle's
  `content` inventory to name series.
- Identifiers in the reports are placeholders. A content GUID is replaced by the app name
  (`span_cache_size_bytes[search-svc]`), GUIDs of deleted earlier deploys by `stale-1` to
  `stale-5`, and Connect job keys by `<app> #1` / `#2`. For the FastAPI apps, `#1` is the older,
  idle job of each pair and `#2` the job that served traffic; for `nightly-batch` they are the two
  runs in order.
- `nightly-batch` has no content spans. Its CPU and RAM come from the exporter's `/proc`
  attribution only.
- The host has no swap. n is 3 one-minute points per phase, so per-phase statistics are thin.
- The sample run predates two `deploy.py` changes. It used `idle_timeout=3000` on the FastAPI
  apps (the idle jobs in `connect_jobs` lived exactly 3000 s); `deploy.py` now sets 3600. It
  also ran before `deploy.py` stopped the worker a deploy leaves running, so the reports see two
  jobs per FastAPI app despite `max_processes=1`, and the ~3.4 GB `lookup-svc` baseline they
  cite is two ~1.7 GB jobs. That is a deploy artifact, not the design. A run with the current
  `deploy.py` shows one job per app and `lookup-svc` at about 1.7 GB.

## Regenerate

Export a bundle, copy it to the workstation and scrub it with `bundle/scrub_ids.py`
([INTEGRATION.md](../INTEGRATION.md) steps 8-9) before any prompt reads it. Then run your own
capacity prompts against `bundle/out/bundle.json` with the method in step 9, one Markdown file
per question in `reports/`, and fact-check every figure against the bundle. Before committing,
run the leak checks in INTEGRATION.md step 9 and look at every screenshot.

## Fact-check notes

Every headline figure was checked against `bundle/out/bundle.json` (series stats and per-phase
means of the 1-minute points), `load_summary`, `timeline`, `connect_jobs` and
`load/out/scenario-*.log`. Changes:

- **03:** page cache was not "displaced" by anonymous memory. `host_mem_cached_bytes` drops
  6.78 to 1.03 GB between the 18:54 and 18:55 points. That is `page_cache_peak.sh`'s cleanup
  `rm` at the phase boundary (its log: Cached 6432 to 1223 MiB at 18:54:46), confirmed at 15 s
  resolution in Prometheus (7.05 to 1.28 GB while `MemFree` rose 0.44 to 3.53 GB). The
  `lookup-svc` baseline was a constant 3.40-3.45 GB from `idle-0` on (`content_rss_bytes`), so
  it did not displace anything. "Doubled" is kept: `connect_jobs` shows two `lookup-svc` jobs
  with peaks of 1.69 and 1.76 GB. Anonymous growth: `host_mem_anon_bytes` 5.22 GB
  (`sessions-1`) to 10.72 GB (`cooldown`).
- **04:** report 04 labels the contention cause Inferred, and report 12 calls it confounded.
  The headline had stated it as fact.
- **05:** "kernel reclaimed about 4.4 GB" was phase-mean arithmetic (`Cached` 5.26 to 0.88 GB)
  that counted the scenario's file deletion as reclaim. During the allocator hold, `Cached`
  went 1.03 to 0.78 GB (1-minute points) or 1.28 to 0.77 GB (15 s).
- **06:** 4.7 GB is `search-svc`'s RSS peak (`content_rss_bytes` max 4.707 GB, incident phase,
  includes the 1.5 GiB `/hog`), not its cache. The cache peaked at 3.48 GB
  (`span_cache_size_bytes`). Removed "reclaimed" for the page-cache fall (see 03).
- **08:** added the hit-rate ranges behind "nearly the same" (`span_cache_hit_ratio` phase means
  under load; `load_summary` totals give 0.50 vs 0.58).
- **09:** report 09's own self-check retracts "up to 1.5-1.7 GB". `content_rss_bytes[sandbox-dev]`
  is 1.69 GB in total at cooldown: 0.28 GB baseline plus 1.41 GB of growth.
- **10:** the 0.0119-0.0141 cores/session slopes reproduce only as an OLS over levels 0, 1, 2,
  4 and 8, which includes the burst phase. Over 0-4 sessions, `content_cpu_cores` phase means
  give 0.009-0.011 per session (n=4 levels).
- **12:** "no latency effect" became "no measurable". `devtest-overlap` vs `sessions-4` client
  p95: search 105.4 vs 105.4 ms, geo 110.7 vs 103.5 ms, lookup 91.1 vs 81.5 ms.
- **13:** 254 ms, 75% and 55% are `memory-pressure-incident` values, not burst or I/O values.
  They are `[5m]` carry-over: `lookup-svc`'s client max in that phase was 88.4 ms, and sampled
  `tempo_telemetry_write_ms` means were 8.4-9.0 ms. `sessions-8` / `page-cache-peak` only:
  153-238 ms, 61-67% (`lookup-svc` in `sessions-8`: 38 ms, 38%).
- **15:** labeled as projected. The minute figures were the upper ends of report 15's
  fresh-start ranges. Added its end-of-window figures (3.5 / 2.6 / 1.3 min), because "750-950
  more" overstated the room left at the end of the window.
- **Verified unchanged:** 01, 02, 07, 11 and 14 numbers; the 76/399 rejections; and the
  2,828 production and 214 dev/test requests. Also no new `job_key` for any always-on app (no
  restarts), zero OOM kills and zero swap. The bundle cannot verify effort `medium`: report
  headers do not record it.
