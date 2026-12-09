"""Shared telemetry + service logic for the capacity-report stand-in apps.

Canonical copy: apps/_shared/labcommon.py. Connect bundles are per directory, so
every app directory carries an identical copy. After editing this file run
`python apps/sync_shared.py` (deploy.py also syncs before every deploy).

Telemetry follows the otel-content-export pattern: custom spans from the
"lab.content" tracer, every span carrying is_public=True so Connect forwards it
to the external OTLP endpoint. The opentelemetry import is guarded: Connect
injects the SDK only when Traces are enabled for the content item, and the app
must still run without it.

Environment knobs:
  TELEMETRY_DB                SQLite file for the per-request side write (default $TMPDIR/telemetry.sqlite)
  TELEMETRY_EXTRA_LATENCY_MS  artificial delay added inside each telemetry write (default 0)
  RESOURCE_SAMPLE_SECONDS     content.resource.sample interval (default 15)
  SEARCH_CPU_MS               CPU burned per cache miss (default 40)
  CACHE_MAX_BYTES             LRU cap (geo-svc, default 800 MB)
  LOOKUP_DATASET_MB           static dataset size (lookup-svc, default 1536)
"""
from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import os
import random
import sqlite3
import tempfile
import threading
import time
from collections import OrderedDict
from typing import Callable, Iterator, Optional, Tuple

try:  # Connect injects the SDK when Traces are enabled; the API alone is a no-op.
    from opentelemetry import trace
    from opentelemetry.trace import SpanKind

    _tracer = trace.get_tracer("lab.content")
    OTEL = True
except Exception:  # noqa: BLE001 - telemetry simply off
    trace = None
    SpanKind = None
    _tracer = None
    OTEL = False

MIB = 1024 * 1024
CLK_TCK = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100


# ---------------------------------------------------------------- spans


class _NullSpan:
    def set_attribute(self, *_a, **_k):
        return None


@contextlib.contextmanager
def lab_span(name: str, attrs: Optional[dict] = None) -> Iterator[object]:
    """Custom span with is_public=True (opts into Connect's external pipeline)."""
    if _tracer is None:
        yield _NullSpan()
        return
    with _tracer.start_as_current_span(name, kind=SpanKind.INTERNAL) as span:
        span.set_attribute("is_public", True)
        for key, value in (attrs or {}).items():
            span.set_attribute(key, value)
        yield span


def flush_spans(timeout_ms: int = 10000) -> None:
    """Best-effort flush (used by the batch notebook before the kernel exits)."""
    if trace is None:
        return
    provider = trace.get_tracer_provider()
    flush = getattr(provider, "force_flush", None)
    if callable(flush):
        try:
            flush(timeout_ms)
        except Exception:  # noqa: BLE001
            pass


# ---------------------------------------------------------------- /proc


def self_resource() -> dict:
    """This process's CPU seconds, RSS bytes and thread count from /proc/self."""
    out = {"cpu_user_seconds": 0.0, "cpu_system_seconds": 0.0, "rss_bytes": 0, "num_threads": 0}
    try:
        with open("/proc/self/stat") as fh:
            data = fh.read()
        after = data[data.rfind(")") + 2:].split()
        out["cpu_user_seconds"] = int(after[11]) / CLK_TCK
        out["cpu_system_seconds"] = int(after[12]) / CLK_TCK
        out["num_threads"] = int(after[17])
    except (OSError, ValueError, IndexError):
        pass
    try:
        with open("/proc/self/status") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    out["rss_bytes"] = int(line.split()[1]) * 1024
                    break
    except OSError:
        pass
    return out


_sampler_started = False
_sampler_lock = threading.Lock()


def start_resource_sampler(cache_stats: Callable[[], Tuple[int, int]],
                           interval: Optional[float] = None) -> None:
    """Emit a content.resource.sample span every `interval` seconds (default 15)."""
    global _sampler_started
    with _sampler_lock:
        if _sampler_started:
            return
        _sampler_started = True
    every = interval if interval is not None else float(os.environ.get("RESOURCE_SAMPLE_SECONDS", "15"))

    def _loop() -> None:
        while True:
            emit_resource_sample(cache_stats)
            time.sleep(every)

    threading.Thread(target=_loop, name="lab-resource-sampler", daemon=True).start()


def emit_resource_sample(cache_stats: Callable[[], Tuple[int, int]]) -> dict:
    res = self_resource()
    entries, size = cache_stats()
    with lab_span("content.resource.sample", {
        "content.memory.rss_bytes": int(res["rss_bytes"]),
        "content.cpu.user_seconds": float(res["cpu_user_seconds"]),
        "content.cpu.system_seconds": float(res["cpu_system_seconds"]),
        "content.process.num_threads": int(res["num_threads"]),
        "cache.size_bytes": int(size),
        "cache.entries": int(entries),
    }):
        pass
    return res


# ---------------------------------------------------------------- caches


class NoCache:
    policy = "none"
    max_bytes = 0

    def get(self, _key):
        return None

    def put(self, _key, _value) -> None:
        return None

    def stats(self) -> Tuple[int, int]:
        return 0, 0


class UnboundedCache:
    """Plain dict, never evicts: memory grows with every distinct query, by design."""

    policy = "unbounded"
    max_bytes = 0

    def __init__(self) -> None:
        self._data: dict = {}
        self._bytes = 0
        self._lock = threading.Lock()

    def get(self, key):
        with self._lock:
            return self._data.get(key)

    def put(self, key, value: bytes) -> None:
        with self._lock:
            old = self._data.get(key)
            if old is not None:
                self._bytes -= len(old)
            self._data[key] = value
            self._bytes += len(value)

    def stats(self) -> Tuple[int, int]:
        with self._lock:
            return len(self._data), self._bytes


class LRUCache:
    """Byte-bounded LRU: memory plateaus at roughly max_bytes."""

    policy = "lru"

    def __init__(self, max_bytes: Optional[int] = None) -> None:
        self.max_bytes = int(max_bytes if max_bytes is not None
                             else os.environ.get("CACHE_MAX_BYTES", str(800 * MIB)))
        self._data: "OrderedDict[str, bytes]" = OrderedDict()
        self._bytes = 0
        self._lock = threading.Lock()

    def get(self, key):
        with self._lock:
            value = self._data.get(key)
            if value is not None:
                self._data.move_to_end(key)
            return value

    def put(self, key, value: bytes) -> None:
        if len(value) > self.max_bytes:
            return  # never cache something bigger than the whole budget
        with self._lock:
            old = self._data.pop(key, None)
            if old is not None:
                self._bytes -= len(old)
            self._data[key] = value
            self._bytes += len(value)
            while self._bytes > self.max_bytes and self._data:
                _, evicted = self._data.popitem(last=False)
                self._bytes -= len(evicted)

    def stats(self) -> Tuple[int, int]:
        with self._lock:
            return len(self._data), self._bytes


# ---------------------------------------------------------------- telemetry writer


def telemetry_db_path() -> str:
    return os.environ.get("TELEMETRY_DB") or os.path.join(
        os.environ.get("TMPDIR") or tempfile.gettempdir(), "telemetry.sqlite")


class TelemetryWriter:
    """Append rows to a SQLite file: the synchronous side write in each request."""

    _DDL = ("CREATE TABLE IF NOT EXISTS events (ts TEXT, source TEXT, kind TEXT, "
            "query TEXT, duration_ms REAL, result_bytes INTEGER, cache_hit INTEGER)")

    def __init__(self, source: str, path: Optional[str] = None) -> None:
        self.source = source
        self.path = path or telemetry_db_path()
        self.extra_latency = float(os.environ.get("TELEMETRY_EXTRA_LATENCY_MS", "0")) / 1000.0
        self.errors = 0
        self._ready = False

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=30)
        if not self._ready:
            os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
            try:
                conn.execute("PRAGMA journal_mode=WAL")
            except sqlite3.DatabaseError:
                pass  # e.g. network filesystems; default journal is fine
            conn.execute(self._DDL)
            self._ready = True
        return conn

    def write(self, rows: list) -> float:
        """rows: [(kind, query, duration_ms, result_bytes, cache_hit), ...]. Returns ms."""
        now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds")
        with lab_span("telemetry.write") as span:
            t0 = time.perf_counter()
            try:
                conn = self._connect()
                try:
                    conn.executemany(
                        "INSERT INTO events VALUES (?,?,?,?,?,?,?)",
                        [(now, self.source, *r) for r in rows])
                    if self.extra_latency:
                        time.sleep(self.extra_latency)
                    conn.commit()
                finally:
                    conn.close()
            except (sqlite3.Error, OSError) as exc:
                self.errors += 1
                span.set_attribute("telemetry.write.error", str(exc)[:200])
            ms = (time.perf_counter() - t0) * 1000.0
            span.set_attribute("telemetry.write.duration_ms", float(ms))
            span.set_attribute("telemetry.rows", int(len(rows)))
        return ms


# ---------------------------------------------------------------- work helpers


def burn_cpu(ms: float) -> int:
    """Hold the GIL and burn ~ms of CPU (small-buffer hashing never releases it)."""
    deadline = time.perf_counter() + ms / 1000.0
    h = hashlib.sha256(b"seed")
    n = 0
    while time.perf_counter() < deadline:
        for _ in range(200):
            h = hashlib.sha256(h.digest())
        n += 200
    return n


def build_dataset(mb: int, chunk_mb: int = 64) -> list:
    """A fixed, fully-resident in-memory dataset (list of chunks)."""
    chunks, left = [], mb
    i = 0
    while left > 0:
        size = min(chunk_mb, left)
        chunks.append(bytes([(i * 37) % 251 + 1]) * (size * MIB))  # memset -> resident pages
        left -= size
        i += 1
    return chunks


def make_result(q: str, size_mb: int, dataset: Optional[list] = None) -> bytes:
    """Allocate a ~size_mb result. With a dataset, slice it (a 'lookup'); else generate."""
    n = max(0, int(size_mb)) * MIB
    seed = int.from_bytes(hashlib.blake2b(q.encode(), digest_size=8).digest(), "big")
    if dataset:
        rng = random.Random(seed)
        parts, have = [], 0
        while have < n:
            chunk = dataset[rng.randrange(len(dataset))]
            take = min(n - have, len(chunk), 4 * MIB)
            off = rng.randrange(0, len(chunk) - take + 1)
            parts.append(chunk[off:off + take])
            have += take
        return b"".join(parts)
    return random.Random(seed).randbytes(n)


# ---------------------------------------------------------------- FastAPI service


def build_app(service: str, cache, dataset: Optional[list] = None,
              workload: str = "production"):
    """FastAPI app with /healthz /search /stats /hog per the shared contract."""
    from fastapi import FastAPI, HTTPException

    app = FastAPI(title=f"{service} (capacity-report stand-in)")
    writer = TelemetryWriter(source=service)
    cpu_ms = float(os.environ.get("SEARCH_CPU_MS", "40"))
    dataset_bytes = sum(len(c) for c in dataset) if dataset else 0
    lock = threading.Lock()
    counters = {"hits": 0, "misses": 0, "inflight": 0}
    hogs: list = []

    start_resource_sampler(cache.stats)

    def info() -> dict:
        return {"service": service, "workload": workload, "cache_policy": cache.policy,
                "otel_available": OTEL, "otel_service_name": os.environ.get("OTEL_SERVICE_NAME")}

    @app.get("/")
    def root():
        return {**info(), "endpoints": ["/healthz", "/search?q=&size_mb=8", "/stats",
                                        "/hog?mb=&seconds="]}

    @app.get("/healthz")
    def healthz():
        return {"status": "ok", **info()}

    @app.get("/search")
    def search(q: str, size_mb: int = 8):
        if size_mb < 0 or size_mb > 1024:
            raise HTTPException(400, "size_mb must be 0..1024")
        with lock:
            counters["inflight"] += 1
            inflight = counters["inflight"]
        try:
            with lab_span("search.request") as span:
                t0 = time.perf_counter()
                key = f"{q}\x00{size_mb}"
                result = cache.get(key)
                hit = result is not None
                if not hit:
                    burn_cpu(cpu_ms)
                    result = make_result(q, size_mb, dataset)
                    cache.put(key, result)
                digest = hashlib.blake2b(result[:MIB], digest_size=8).hexdigest()
                with lock:
                    counters["hits" if hit else "misses"] += 1
                write_ms = writer.write(
                    [("search", q, (time.perf_counter() - t0) * 1000.0, len(result), int(hit))])
                duration_ms = (time.perf_counter() - t0) * 1000.0
                _, cache_bytes = cache.stats()
                span.set_attribute("search.duration_ms", float(duration_ms))
                span.set_attribute("cache.hit", bool(hit))
                span.set_attribute("cache.size_bytes", int(cache_bytes))
                span.set_attribute("result.bytes", int(len(result)))
                span.set_attribute("search.inflight", int(inflight))
                return {"service": service, "q": q, "cache_hit": hit, "result_bytes": len(result),
                        "digest": digest, "duration_ms": round(duration_ms, 2),
                        "telemetry_write_ms": round(write_ms, 2), "inflight": inflight}
        finally:
            with lock:
                counters["inflight"] -= 1

    @app.get("/stats")
    def stats():
        entries, size = cache.stats()
        with lock:
            snap = dict(counters)
            hog_bytes = sum(len(h) for h in hogs)
        return {"cache_entries": entries, "cache_bytes": size, "hits": snap["hits"],
                "misses": snap["misses"], "inflight_searches": snap["inflight"],
                "rss_bytes": self_resource()["rss_bytes"],
                # extras (not part of the minimal contract)
                "service": service, "cache_policy": cache.policy,
                "cache_max_bytes": cache.max_bytes, "dataset_bytes": dataset_bytes,
                "hog_bytes": hog_bytes, "telemetry_db": writer.path,
                "telemetry_write_errors": writer.errors}

    @app.get("/hog")
    def hog(mb: int = 512, seconds: int = 60):
        """Allocate mb and hold it for `seconds` (returns immediately)."""
        if mb < 1 or mb > 32768 or seconds < 1 or seconds > 3600:
            raise HTTPException(400, "mb must be 1..32768 and seconds 1..3600")
        block = b"\x5a" * (mb * MIB)  # memset -> resident
        with lock:
            hogs.append(block)

        def _release() -> None:
            with lock:
                for i, h in enumerate(hogs):
                    if h is block:
                        del hogs[i]
                        break

        timer = threading.Timer(seconds, _release)
        timer.daemon = True
        timer.start()
        release_at = dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=seconds)
        return {"service": service, "held_mb": mb, "seconds": seconds,
                "release_at": release_at.isoformat(timespec="seconds"),
                "rss_bytes": self_resource()["rss_bytes"]}

    return app
