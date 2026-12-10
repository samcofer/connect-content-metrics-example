"""resource-burner: holds a fixed block of resident memory and burns a steady CPU share.

A known, flat resource profile for checking attribution end to end: the exporter should
report about BURN_MB of RSS and BURN_CORES of CPU for this content item, under the
"workload: analytics" tag.

Deployed with min_processes=1, max_processes=1, max_conns_per_process=10, so one
process holds the load for as long as the item is deployed.

Environment knobs:
  BURN_MB     resident memory held by the app process (default 1536)
  BURN_CORES  CPU cores burned by child worker processes (default 1.0; fractions are
              duty-cycled, e.g. 1.5 -> two workers at 75%)
Plus the labcommon knobs (RESOURCE_SAMPLE_SECONDS, CONTENT_NAME, WORKLOAD). labcommon's
content.resource.sample totals the app process and its live descendants, so the CPU
workers count toward the span's CPU seconds, as they do in the exporter.

Endpoints: GET /healthz, GET /stats, GET /burn?cores=&mb= (retune live; either is optional).
"""
from __future__ import annotations

import atexit
import math
import os
import subprocess
import sys
import threading
from typing import Optional

from fastapi import FastAPI, HTTPException

from labcommon import (IDENTITY, OTEL, OTEL_MODE, build_dataset, lab_span, self_resource,
                       start_resource_sampler)

SERVICE = "resource-burner"
MAX_MB = 32768
MAX_CORES = float(os.cpu_count() or 1)
PERIOD_S = 0.1

# Child worker: busy-loop for duty*PERIOD, sleep the rest; exits as soon as its parent
# goes away (reparented), so a killed app process never leaves burners behind.
# Run with -I so the child does not pick up injected PYTHONPATH/sitecustomize hooks.
_WORKER = """
import os, sys, time
duty, parent, period = float(sys.argv[1]), int(sys.argv[2]), float(sys.argv[3])
busy = duty * period
while os.getppid() == parent:
    end = time.perf_counter() + busy
    while time.perf_counter() < end:
        pass
    if period > busy:
        time.sleep(period - busy)
"""


class Burner:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.chunks: list = []
        self.workers: list = []
        self.mb = 0
        self.cores = 0.0

    def held_bytes(self) -> int:
        return sum(len(c) for c in self.chunks)

    def set_memory(self, mb: int) -> None:
        self.chunks = []  # free first so peak RSS is max(old, new), not old + new
        self.chunks = build_dataset(mb) if mb > 0 else []
        self.mb = mb

    def set_cpu(self, cores: float) -> None:
        for p in self.workers:
            p.terminate()
        for p in self.workers:
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()
        self.workers = []
        n = math.ceil(cores) if cores > 0 else 0
        duty = cores / n if n else 0.0
        for _ in range(n):
            self.workers.append(subprocess.Popen(
                [sys.executable, "-I", "-c", _WORKER, f"{duty:.4f}", str(os.getpid()), str(PERIOD_S)],
                stdin=subprocess.DEVNULL, close_fds=True))
        self.cores = cores

    def retune(self, cores: Optional[float] = None, mb: Optional[int] = None) -> None:
        with self.lock:
            if mb is not None and mb != self.mb:
                self.set_memory(mb)
            if cores is not None and (cores != self.cores or any(p.poll() is not None for p in self.workers)):
                self.set_cpu(cores)

    def stop(self) -> None:
        for p in self.workers:
            p.terminate()

    def snapshot(self) -> dict:
        with self.lock:
            alive = [p.pid for p in self.workers if p.poll() is None]
            return {"rss_bytes": self_resource()["rss_bytes"], "burn_mb": self.mb,
                    "burn_cores": self.cores, "held_bytes": self.held_bytes(),
                    "cpu_workers": len(alive), "cpu_worker_pids": alive}


burner = Burner()
burner.retune(cores=float(os.environ.get("BURN_CORES", "1.0")),
              mb=int(os.environ.get("BURN_MB", "1536")))
atexit.register(burner.stop)
start_resource_sampler(lambda: (len(burner.chunks), burner.held_bytes()))

app = FastAPI(title=f"{SERVICE} (capacity-report stand-in)")


def info() -> dict:
    return {"service": SERVICE, "workload": "analytics", "otel_available": OTEL, "otel_mode": OTEL_MODE,
            "otel_service_name": os.environ.get("OTEL_SERVICE_NAME"), "span_identity": IDENTITY}


@app.get("/")
def root():
    return {**info(), "endpoints": ["/healthz", "/stats", "/burn?cores=&mb="]}


@app.get("/healthz")
def healthz():
    return {"status": "ok", **info()}


@app.get("/stats")
def stats():
    return {**burner.snapshot(), "service": SERVICE}


@app.get("/burn")
def burn(cores: Optional[float] = None, mb: Optional[int] = None):
    if cores is not None and not 0 <= cores <= MAX_CORES:
        raise HTTPException(400, f"cores must be 0..{MAX_CORES:g}")
    if mb is not None and not 0 <= mb <= MAX_MB:
        raise HTTPException(400, f"mb must be 0..{MAX_MB}")
    with lab_span("burner.retune", {"burner.cores": float(cores if cores is not None else burner.cores),
                                    "burner.mb": int(mb if mb is not None else burner.mb)}):
        burner.retune(cores=cores, mb=mb)
    return {**burner.snapshot(), "service": SERVICE}
