#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["httpx>=0.27"]
# ///
"""Phased load generator for the prompt-driven capacity report lab.

Drives the stand-in Connect content (search-svc, geo-svc, lookup-svc, sandbox-dev)
through a fixed sequence of phases and records what happened, so the report can
line telemetry up against a known timeline.

    CONNECT_API_KEY=... uv run --with httpx loadgen.py \\
        --targets targets.json --phase-seconds 180 [--run-scenarios]

--targets is a JSON object (inline, or a path to a file) mapping a service name to
its Connect content URL, e.g. {"search-svc": "https://connect.example/content/<guid>/"}.
Requests carry "Authorization: Key $CONNECT_API_KEY" when that variable is set.

Outputs (in --out, default ./out next to this script):
  requests.csv   one row per request: phase, svc, latency, status, rejection flag
  stats.csv      periodic GET /stats from every target (cache and RSS ground truth)
  timeline.json  {"phases": [{"name","start","end","concurrency","scenario","notes"}]}
  summary.json   per-phase, per-service request counts and latency percentiles
  scenario-<phase>.log  output of the VM-side scenario scripts (--run-scenarios)

"concurrency" in the timeline is the number of concurrent sessions per PRODUCTION
service (search-svc, geo-svc, lookup-svc). Each session loops: GET /search, then
think for 2-8 s. Queries mix a popular pool (cache hits) with novel queries
(cache misses, and growth for the unbounded search-svc cache).

Scenario scripts (scenarios/*.sh) are meant for the lab VM only. They run only
when --run-scenarios is given, as a subprocess on the host running loadgen.
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import datetime as dt
import json
import os
import random
import shlex
import signal
import statistics
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import httpx

HERE = Path(__file__).resolve().parent
PRODUCTION = ("search-svc", "geo-svc", "lookup-svc")
DEVTEST = ("sandbox-dev",)
REJECT_STATUSES = (503, 429)

VOCAB = (
    "revenue", "forecast", "region", "account", "churn", "inventory", "latency",
    "quarterly", "segment", "pipeline", "claims", "survey", "weather", "traffic",
    "energy", "retail", "shipping", "pricing", "returns", "staffing", "budget",
    "supplier", "capacity", "outage", "usage", "billing", "audit", "margin",
)


@dataclass(frozen=True)
class Phase:
    name: str
    sessions: int  # concurrent sessions per production svc
    scenario: str  # short label for the timeline
    notes: str
    devtest_sessions: int = 0
    bursts: bool = False
    script: str | None = None


PHASES = (
    Phase("idle-0", 0, "baseline", "No traffic; always-on workers idle (baseline)."),
    Phase("sessions-1", 1, "interactive-sessions", "1 search session per production svc."),
    Phase("sessions-2", 2, "interactive-sessions", "2 search sessions per production svc."),
    Phase("sessions-4", 4, "interactive-sessions", "4 search sessions per production svc."),
    Phase("sessions-8-concurrent-search", 8, "burst-search",
          "8 sessions per production svc plus bursts of simultaneous searches "
          "(bursts exceed lookup-svc max_conns_per_process=4 -> rejections).",
          bursts=True),
    Phase("page-cache-peak", 2, "page-cache-peak",
          "Large file written and re-read on the host: Cached rises while "
          "MemAvailable stays high (reclaimable, not pressure).",
          script="page_cache_peak.sh"),
    Phase("memory-pressure-incident", 2, "memory-pressure",
          "/hog on search-svc and geo-svc plus a standalone allocator drive "
          "MemAvailable below ~8% for ~2 min.",
          script="memory_pressure.sh"),
    Phase("devtest-overlap", 4, "devtest-overlap",
          "4 sessions per production svc while sandbox-dev (workload: dev-test) "
          "runs its own sessions with a high novel-query ratio.",
          devtest_sessions=6),
    Phase("cooldown", 0, "cooldown", "No traffic; watch what memory is released and what is retained."),
)
PHASE_NAMES = [p.name for p in PHASES]

REQ_FIELDS = [
    "ts", "phase", "svc", "session", "kind", "query", "novel", "size_mb",
    "status", "rejected", "latency_ms", "resp_bytes", "cache_hit", "error",
]
STATS_FIELDS = [
    "ts", "phase", "svc", "status", "cache_entries", "cache_bytes", "hits",
    "misses", "inflight_searches", "rss_bytes", "error",
]


def utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def rfc3339(t: dt.datetime, ms: bool = False) -> str:
    return t.isoformat(timespec="milliseconds" if ms else "seconds").replace("+00:00", "Z")


def log(msg: str) -> None:
    print(f"{rfc3339(utcnow())} {msg}", flush=True)


def load_targets(spec: str) -> dict[str, str]:
    text = Path(spec).read_text() if not spec.lstrip().startswith("{") else spec
    data = json.loads(text)
    if not isinstance(data, dict) or not data:
        raise SystemExit("--targets must be a non-empty JSON object {svc: url}")
    return {str(k): str(v).rstrip("/") for k, v in data.items()}


class Queries:
    """Popular queries (Zipf-weighted, repeat -> cache hits) plus novel ones (misses)."""

    def __init__(self, rng: random.Random, pool: int):
        self.rng = rng
        self.popular = [f"{rng.choice(VOCAB)} {rng.choice(VOCAB)} {i:03d}" for i in range(pool)]
        self.weights = [1.0 / (i + 1) for i in range(pool)]
        self.counter = 0

    def pick(self, novel_ratio: float) -> tuple[str, bool]:
        if self.rng.random() < novel_ratio:
            self.counter += 1
            words = " ".join(self.rng.choice(VOCAB) for _ in range(3))
            return f"{words} n{self.counter}-{self.rng.randrange(16**6):06x}", True
        return self.rng.choices(self.popular, weights=self.weights, k=1)[0], False


class Run:
    def __init__(self, args: argparse.Namespace, targets: dict[str, str]):
        self.args = args
        self.targets = targets
        self.out: Path = args.out
        self.out.mkdir(parents=True, exist_ok=True)
        self.rng = random.Random(args.seed)
        self.queries = {svc: Queries(random.Random(f"{args.seed}-{svc}"), args.popular_pool)
                        for svc in targets}
        headers = {"User-Agent": "capacity-lab-loadgen/1"}
        key = os.environ.get("CONNECT_API_KEY", "")
        if key:
            headers["Authorization"] = f"Key {key}"
        self.client = httpx.AsyncClient(
            headers=headers,
            timeout=httpx.Timeout(args.timeout, connect=10.0),
            verify=not args.insecure,
            limits=httpx.Limits(max_connections=512, max_keepalive_connections=128),
            follow_redirects=False,
        )
        self._req_fh = open(self.out / "requests.csv", "w", newline="")
        self.req_csv = csv.DictWriter(self._req_fh, fieldnames=REQ_FIELDS)
        self.req_csv.writeheader()
        self._stats_fh = open(self.out / "stats.csv", "w", newline="")
        self.stats_csv = csv.DictWriter(self._stats_fh, fieldnames=STATS_FIELDS)
        self.stats_csv.writeheader()
        self.timeline: list[dict] = []
        self.results: list[tuple[str, str, int, bool, float, str]] = []
        self.current_phase = "startup"
        self.abort = asyncio.Event()
        self.scenario_procs: set[asyncio.subprocess.Process] = set()

    # ---------------------------------------------------------------- recording
    def write_timeline(self) -> None:
        tmp = self.out / "timeline.json.tmp"
        tmp.write_text(json.dumps({"phases": self.timeline}, indent=2) + "\n")
        tmp.replace(self.out / "timeline.json")

    def record(self, row: dict) -> None:
        self.req_csv.writerow(row)
        self._req_fh.flush()
        self.results.append((row["phase"], row["svc"], row["status"], row["rejected"] == "true",
                             row["latency_ms"], row["cache_hit"]))

    # ---------------------------------------------------------------- requests
    async def search(self, svc: str, phase: str, session: str, kind: str, novel_ratio: float) -> None:
        q, novel = self.queries[svc].pick(novel_ratio)
        ts = utcnow()
        t0 = time.perf_counter()
        status, nbytes, err, hit = 0, 0, "", ""
        try:
            r = await self.client.get(f"{self.targets[svc]}/search",
                                      params={"q": q, "size_mb": self.args.size_mb})
            status, nbytes = r.status_code, len(r.content)
            if status == 200 and nbytes < 1_000_000:
                try:
                    body = r.json()
                    if isinstance(body, dict):
                        v = body.get("cache_hit", body.get("hit", ""))
                        hit = "" if v == "" else str(bool(v)).lower()
                except ValueError:
                    pass
            elif status >= 400:
                err = r.text[:160].replace("\n", " ")
        except httpx.HTTPError as e:
            err = f"{type(e).__name__}: {e}"[:200]
        self.record({
            "ts": rfc3339(ts, ms=True), "phase": phase, "svc": svc, "session": session,
            "kind": kind, "query": q, "novel": str(novel).lower(), "size_mb": self.args.size_mb,
            "status": status, "rejected": str(status in REJECT_STATUSES).lower(),
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            "resp_bytes": nbytes, "cache_hit": hit, "error": err,
        })

    async def _think(self, stop: asyncio.Event, seconds: float) -> None:
        try:
            await asyncio.wait_for(stop.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass

    async def session(self, svc: str, phase: str, sid: str, stop: asyncio.Event, novel_ratio: float) -> None:
        a = self.args
        await self._think(stop, self.rng.uniform(0, min(2.0, a.think_max)))  # stagger session starts
        while not stop.is_set():
            await self.search(svc, phase, sid, "session", novel_ratio)
            await self._think(stop, self.rng.uniform(a.think_min, a.think_max))

    async def bursts(self, svcs: list[str], phase: str, stop: asyncio.Event, interval: float) -> None:
        n = 0
        await self._think(stop, min(interval / 2, 5.0))
        while not stop.is_set():
            n += 1
            log(f"[{phase}] burst {n}: {self.args.burst_size} simultaneous searches x {len(svcs)} svcs")
            await asyncio.gather(*(
                self.search(svc, phase, f"burst{n}", "burst", self.args.novel_ratio)
                for svc in svcs for _ in range(self.args.burst_size)
            ))
            await self._think(stop, interval)

    async def stats_poller(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            await asyncio.gather(*(self._stats_one(svc) for svc in self.targets))
            await self._think(stop, self.args.stats_interval)

    async def _stats_one(self, svc: str) -> None:
        row = {k: "" for k in STATS_FIELDS}
        row.update(ts=rfc3339(utcnow(), ms=True), phase=self.current_phase, svc=svc)
        try:
            r = await self.client.get(f"{self.targets[svc]}/stats")
            row["status"] = r.status_code
            if r.status_code == 200:
                body = r.json()
                for k in STATS_FIELDS[4:-1]:
                    row[k] = body.get(k, "")
            else:
                row["error"] = r.text[:120].replace("\n", " ")
        except (httpx.HTTPError, ValueError) as e:
            row["status"] = 0
            row["error"] = f"{type(e).__name__}: {e}"[:160]
        self.stats_csv.writerow(row)
        self._stats_fh.flush()

    # ---------------------------------------------------------------- scenarios
    async def run_scenario(self, phase: Phase, entry: dict, deadline: float) -> None:
        loop = asyncio.get_running_loop()
        script = (self.args.scenario_dir / phase.script).resolve()
        cmd = [part.replace("{script}", str(script)) for part in shlex.split(self.args.scenario_cmd)]
        env = dict(os.environ)
        env.update(LOAD_PHASE=phase.name, PHASE_SECONDS=str(int(self.args.phase_seconds)),
                   LOAD_OUT_DIR=str(self.out))
        for svc, url in self.targets.items():
            env[f"TARGET_{svc.upper().replace('-', '_')}_URL"] = url
        t0 = time.monotonic()
        with open(self.out / f"scenario-{phase.name}.log", "ab") as fh:
            proc = await asyncio.create_subprocess_exec(
                *cmd, stdout=fh, stderr=asyncio.subprocess.STDOUT, env=env,
                stdin=asyncio.subprocess.DEVNULL, start_new_session=True)
            self.scenario_procs.add(proc)
            log(f"[{phase.name}] scenario started: {phase.script} (pid {proc.pid})")
            try:
                rc = await asyncio.wait_for(proc.wait(), timeout=max(1.0, deadline - loop.time()))
                how = f"exited rc={rc}"
            except asyncio.TimeoutError:
                rc = await self.stop_proc(proc)
                how = f"still running at phase end; sent SIGTERM (rc={rc})"
            finally:
                self.scenario_procs.discard(proc)
        msg = f"Scenario {phase.script} {how} after {time.monotonic() - t0:.0f}s."
        log(f"[{phase.name}] {msg}")
        entry["notes"] = f"{entry['notes']} {msg}"
        self.write_timeline()

    @staticmethod
    async def stop_proc(proc: asyncio.subprocess.Process) -> int | None:
        for sig, wait in ((signal.SIGTERM, 30.0), (signal.SIGKILL, 5.0)):
            if proc.returncode is not None:
                break
            try:
                os.killpg(proc.pid, sig)
            except ProcessLookupError:
                break
            try:
                await asyncio.wait_for(proc.wait(), timeout=wait)
            except asyncio.TimeoutError:
                continue
        return proc.returncode

    # ---------------------------------------------------------------- main loop
    async def main(self, phases: list[Phase]) -> int:
        a = self.args
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, self.abort.set)
        prod = [s for s in PRODUCTION if s in self.targets]
        dev = [s for s in DEVTEST if s in self.targets]
        missing = [s for s in PRODUCTION + DEVTEST if s not in self.targets]
        if missing:
            log(f"WARNING: no target for {', '.join(missing)}; those services are skipped")
        log(f"targets: {', '.join(self.targets)}; phases: {len(phases)} x {a.phase_seconds:g}s; "
            f"scenarios {'ENABLED' if a.run_scenarios else 'disabled'}")

        stats_stop = asyncio.Event()
        stats_task = asyncio.create_task(self.stats_poller(stats_stop))
        draining: list[asyncio.Task] = []
        scenario_tasks: list[asyncio.Task] = []
        burst_interval = min(a.burst_interval, max(1.0, a.phase_seconds / 3))
        boundary = utcnow()
        aborted = False

        for ph in phases:
            self.current_phase = ph.name
            deadline = loop.time() + a.phase_seconds
            notes = ph.notes
            if ph.bursts:
                notes += f" Burst: {a.burst_size} simultaneous /search per production svc every {burst_interval:g}s."
            if ph.devtest_sessions and dev:
                notes += f" sandbox-dev sessions: {ph.devtest_sessions} (novel ratio {a.devtest_novel_ratio:g})."
            if ph.script and not a.run_scenarios:
                notes += f" Scenario {ph.script} NOT run (--run-scenarios not set)."
            entry = {"name": ph.name, "start": rfc3339(boundary), "end": None,
                     "concurrency": ph.sessions, "scenario": ph.scenario, "notes": notes}
            self.timeline.append(entry)
            self.write_timeline()
            log(f"[{ph.name}] start: {ph.sessions} sessions x {len(prod)} production svcs")

            stop = asyncio.Event()
            tasks = [asyncio.create_task(self.session(svc, ph.name, f"{svc}#{i}", stop, a.novel_ratio))
                     for svc in prod for i in range(ph.sessions)]
            tasks += [asyncio.create_task(self.session(svc, ph.name, f"{svc}#{i}", stop, a.devtest_novel_ratio))
                      for svc in dev for i in range(ph.devtest_sessions)]
            if ph.bursts and prod:
                tasks.append(asyncio.create_task(self.bursts(prod, ph.name, stop, burst_interval)))
            if ph.script and a.run_scenarios:
                scenario_tasks.append(asyncio.create_task(self.run_scenario(ph, entry, deadline)))

            try:
                await asyncio.wait_for(self.abort.wait(), timeout=max(0.0, deadline - loop.time()))
                aborted = True
            except asyncio.TimeoutError:
                pass
            stop.set()
            boundary = utcnow()
            entry["end"] = rfc3339(boundary)
            if aborted:
                entry["notes"] += " ABORTED (signal) before the planned phase end."
            draining.extend(tasks)
            self.write_timeline()
            self.log_phase(ph.name)
            if aborted:
                break

        # Let in-flight requests finish (they stay labeled with the phase that started them).
        if draining:
            done, pending = await asyncio.wait(draining, timeout=a.timeout + 5)
            for t in pending:
                t.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
        for proc in list(self.scenario_procs):
            await self.stop_proc(proc)
        if scenario_tasks:
            await asyncio.gather(*scenario_tasks, return_exceptions=True)
        stats_stop.set()
        await stats_task
        await self.client.aclose()
        self._req_fh.close()
        self._stats_fh.close()
        self.write_timeline()
        self.write_summary(phases)
        log(f"done: {len(self.results)} requests -> {self.out}")
        return 130 if aborted else 0

    def phase_stats(self, phase: str) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for svc in self.targets:
            rows = [r for r in self.results if r[0] == phase and r[1] == svc]
            if not rows:
                continue
            ok = [r[4] for r in rows if r[2] == 200]
            lat = sorted(r[4] for r in rows)
            out[svc] = {
                "requests": len(rows),
                "ok": len(ok),
                "rejected": sum(1 for r in rows if r[3]),
                "errors": sum(1 for r in rows if r[2] != 200),
                "cache_hits": sum(1 for r in rows if r[5] == "true"),
                "p50_ms": round(statistics.median(lat), 1),
                "p95_ms": round(lat[min(len(lat) - 1, int(0.95 * len(lat)))], 1),
                "max_ms": lat[-1],
            }
        return out

    def log_phase(self, phase: str) -> None:
        for svc, s in self.phase_stats(phase).items():
            log(f"[{phase}] {svc}: n={s['requests']} ok={s['ok']} rejected={s['rejected']} "
                f"errors={s['errors']} p50={s['p50_ms']}ms p95={s['p95_ms']}ms")

    def write_summary(self, phases: list[Phase]) -> None:
        a = self.args
        summary = {
            "generated": rfc3339(utcnow()),
            "phase_seconds": a.phase_seconds,
            "targets": sorted(self.targets),
            "settings": {k: getattr(a, k) for k in (
                "think_min", "think_max", "novel_ratio", "devtest_novel_ratio", "size_mb",
                "burst_size", "burst_interval", "popular_pool", "seed", "run_scenarios")},
            "phases": {p.name: self.phase_stats(p.name) for p in phases
                       if any(e["name"] == p.name for e in self.timeline)},
        }
        (self.out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    p.add_argument("--targets", required=True, help="JSON object {svc: content URL}, inline or a file path")
    p.add_argument("--phase-seconds", type=float, default=180.0)
    p.add_argument("--phases", default=",".join(PHASE_NAMES),
                   help="comma-separated subset of phases (kept in contract order)")
    p.add_argument("--out", type=Path, default=HERE / "out")
    p.add_argument("--think-min", type=float, default=2.0)
    p.add_argument("--think-max", type=float, default=8.0)
    p.add_argument("--novel-ratio", type=float, default=0.4, help="share of novel (cache-miss) queries")
    p.add_argument("--devtest-novel-ratio", type=float, default=0.7)
    p.add_argument("--popular-pool", type=int, default=40, help="distinct repeated queries per svc")
    p.add_argument("--size-mb", type=int, default=8, help="size_mb sent to /search")
    p.add_argument("--burst-size", type=int, default=12, help="simultaneous searches per svc per burst")
    p.add_argument("--burst-interval", type=float, default=20.0)
    p.add_argument("--stats-interval", type=float, default=15.0)
    p.add_argument("--timeout", type=float, default=60.0, help="per-request timeout (s)")
    p.add_argument("--insecure", action="store_true", help="skip TLS verification")
    p.add_argument("--seed", type=int, default=20261209)
    p.add_argument("--run-scenarios", action="store_true",
                   help="run scenarios/*.sh on THIS host during their phases (lab VM only)")
    p.add_argument("--scenario-dir", type=Path, default=HERE / "scenarios")
    p.add_argument("--scenario-cmd", default="bash {script}",
                   help="command used to run a scenario script; {script} is replaced by its path")
    a = p.parse_args(argv)
    wanted = [s.strip() for s in a.phases.split(",") if s.strip()]
    unknown = sorted(set(wanted) - set(PHASE_NAMES))
    if unknown:
        p.error(f"unknown phase(s): {', '.join(unknown)}")
    a.phase_list = [ph for ph in PHASES if ph.name in wanted]
    if a.think_min < 0 or a.think_max < a.think_min:
        p.error("need 0 <= --think-min <= --think-max")
    return a


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    run = Run(args, load_targets(args.targets))
    return asyncio.run(run.main(args.phase_list))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
