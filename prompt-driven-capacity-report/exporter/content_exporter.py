#!/usr/bin/env python3
"""Per-content CPU/memory attribution exporter for Posit Connect (Prometheus format).

Every POLL_SECONDS it:

1. Calls Connect's process map (GET /__api__/metrics/procs, admin key; falls back to the
   documented GET /__api__/v1/system/processes on 404). That is the authoritative
   PID -> content map, and it includes renders (Jupyter / R Markdown / Quarto), not just
   long-running apps.
2. Walks each reported PID's /proc subtree (world-readable /proc/<pid>/stat): utime+stime
   jiffie deltas -> CPU cores, RSS pages -> bytes. The subtree is what captures the render
   kernel / child that Connect's own per-job number misses. Same technique as
   ../../content-monitor/collector.py, copied here so this file is self-contained.
3. Joins content tags (GET /__api__/v1/content/{guid}?include=tags + GET /__api__/v1/tags,
   cached) to fill a `workload` label from a "workload" tag category.
4. Serves the result on :9464/metrics.

Metrics (label set {content_guid, content_name, job_type, workload} unless noted):

    connect_content_rss_bytes            measured: sum of RSS over the PID subtree
    connect_content_cpu_cores            measured: CPU cores used by the subtree over the poll
    connect_content_processes            measured: OS processes in the subtree
    connect_content_reported_rss_bytes   Connect's own number (procs `ram`)
    connect_content_reported_cpu         Connect's own number (procs `cpu_current`, fraction of 1 CPU)
    connect_content_unattributed_rss_bytes   host-level, no labels:
                                         (MemTotal - MemAvailable) - sum(attributed RSS), floored at 0

Measured series exist only for processes that live on this host. Off-host / Kubernetes
processes (pid 0 / null, or another node's hostname) only get the reported_* series and are
counted in connect_content_exporter_skipped_processes{reason}.

Run:
    CONNECT_SERVER=http://127.0.0.1:3939 CONNECT_API_KEY=... python content_exporter.py
    python content_exporter.py --once      # two polls, print the exposition, exit
"""
from __future__ import annotations

import argparse
import logging
import os
import re
import socket
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Tuple

import requests
from prometheus_client import CollectorRegistry, generate_latest, start_http_server
from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily

log = logging.getLogger("connect-content-exporter")

CLK_TCK = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
PAGE_SIZE = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096

LABELS = ["content_guid", "content_name", "job_type", "workload"]

LEGACY_PROCS_PATH = "/__api__/metrics/procs"
V1_PROCS_PATH = "/__api__/v1/system/processes"


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() not in ("0", "false", "no", "off", "")


# --------------------------------------------------------------------------------------
# /proc accounting (copied from content-monitor/collector.py, plus starttime for PID reuse)
# --------------------------------------------------------------------------------------

def read_proc_table(proc_root: str = "/proc") -> Dict[int, dict]:
    """{pid: {ppid, jiffies, rss_bytes, comm, starttime}} for every readable process.

    /proc/<pid>/stat is world-readable, so this works across Connect's per-content
    run-as users without root (unless /proc is mounted hidepid=).
    """
    table: Dict[int, dict] = {}
    try:
        entries = os.listdir(proc_root)
    except OSError:
        return table
    for entry in entries:
        if not entry.isdigit():
            continue
        pid = int(entry)
        try:
            with open(f"{proc_root}/{pid}/stat", "r") as fh:
                data = fh.read()
        except (OSError, ValueError):
            continue  # exited between listdir and open
        try:
            rparen = data.rfind(")")           # comm (field 2) may contain spaces/parens
            after = data[rparen + 2:].split()  # after[0] is field 3 (state)
            comm = data[data.index("(") + 1:rparen]
            ppid = int(after[1])               # field 4
            utime = int(after[11])             # field 14
            stime = int(after[12])             # field 15
            starttime = int(after[19])         # field 22, clock ticks since boot
            rss_pages = int(after[21])         # field 24
        except (ValueError, IndexError):
            continue
        table[pid] = {
            "ppid": ppid,
            "jiffies": utime + stime,
            "rss_bytes": rss_pages * PAGE_SIZE,
            "comm": comm,
            "starttime": starttime,
        }
    return table


def children_index(table: Dict[int, dict]) -> Dict[int, List[int]]:
    kids: Dict[int, List[int]] = {}
    for pid, info in table.items():
        kids.setdefault(info["ppid"], []).append(pid)
    return kids


def subtree(root: int, kids: Dict[int, List[int]]) -> List[int]:
    out, stack, seen = [], [root], set()
    while stack:
        pid = stack.pop()
        if pid in seen:
            continue
        seen.add(pid)
        out.append(pid)
        stack.extend(kids.get(pid, []))
    return out


def read_meminfo(path: str = "/proc/meminfo") -> Dict[str, int]:
    """/proc/meminfo as {key: bytes}."""
    out: Dict[str, int] = {}
    try:
        with open(path) as fh:
            for line in fh:
                key, _, rest = line.partition(":")
                parts = rest.split()
                if not parts:
                    continue
                try:
                    val = int(parts[0])
                except ValueError:
                    continue
                if len(parts) > 1 and parts[1].lower() == "kb":
                    val *= 1024
                out[key.strip()] = val
    except OSError:
        pass
    return out


def boot_clock() -> float:
    """Seconds since boot, on the same clock as /proc/<pid>/stat starttime."""
    try:
        return time.clock_gettime(time.CLOCK_BOOTTIME)
    except (AttributeError, OSError):
        with open("/proc/uptime") as fh:
            return float(fh.read().split()[0])


class CpuTracker:
    """Per-PID CPU rate from utime+stime deltas between polls.

    Keyed by (pid, starttime) so a recycled PID is never diffed against a dead process.
    A process that started after the previous poll is credited with all its jiffies (so a
    render's short-lived kernel/child is not reported as 0 on its first poll).
    """

    BIRTH_TOLERANCE_S = 1.0

    def __init__(self) -> None:
        self._prev: Dict[int, Tuple[int, int]] = {}  # pid -> (starttime, jiffies)
        self._prev_t: Optional[float] = None

    @property
    def primed(self) -> bool:
        return self._prev_t is not None

    def update(self, table: Dict[int, dict], now: float) -> Dict[int, float]:
        cores: Dict[int, float] = {}
        prev_t = self._prev_t
        dt = (now - prev_t) if prev_t is not None else 0.0
        for pid, info in table.items():
            if prev_t is None or dt <= 0:
                cores[pid] = 0.0
                continue
            prev = self._prev.get(pid)
            if prev is not None and prev[0] == info["starttime"]:
                dj = info["jiffies"] - prev[1]
            elif info["starttime"] / CLK_TCK >= prev_t - self.BIRTH_TOLERANCE_S:
                # New (or recycled) PID born around/after the last poll: credit all its jiffies.
                # (starttime is truncated to clock ticks, and the previous /proc scan
                # itself takes time, hence the tolerance.)
                dj = info["jiffies"]
            else:
                dj = 0  # existed before but unseen last poll; no baseline
            cores[pid] = max(0.0, (dj / CLK_TCK) / dt)
        self._prev = {pid: (info["starttime"], info["jiffies"]) for pid, info in table.items()}
        self._prev_t = now
        return cores


# --------------------------------------------------------------------------------------
# Connect API
# --------------------------------------------------------------------------------------

@dataclass
class ProcRow:
    """One Connect-reported content process, normalized across both endpoint shapes."""
    guid: Optional[str]
    name: Optional[str]
    job_type: str
    job_key: Optional[str]
    pid: Optional[int]
    hostname: Optional[str]
    cpu_current: Optional[float]
    ram: Optional[int]


def _to_int(v) -> Optional[int]:
    try:
        return int(v) if v is not None and v != "" else None
    except (TypeError, ValueError):
        return None


def _to_float(v) -> Optional[float]:
    try:
        return float(v) if v is not None and v != "" else None
    except (TypeError, ValueError):
        return None


def normalize_proc_row(row: dict) -> ProcRow:
    """Accept either /__api__/metrics/procs (app_* fields, pid int, 0 when off-host) or
    /__api__/v1/system/processes (content_* fields, pid string or null)."""
    pid = _to_int(row.get("pid"))
    if pid is not None and pid <= 0:
        pid = None
    return ProcRow(
        guid=row.get("app_guid") or row.get("content_guid") or None,
        name=row.get("app_name") or row.get("content_name") or None,
        job_type=str(row.get("type") or "unknown"),
        job_key=row.get("job_key"),
        pid=pid,
        hostname=row.get("hostname") or None,
        cpu_current=_to_float(row.get("cpu_current")),
        ram=_to_int(row.get("ram")),
    )


class ConnectClient:
    def __init__(self, server: str, api_key: str, verify: bool = True,
                 timeout: float = 10.0, procs_endpoint: str = "auto") -> None:
        self.server = server.rstrip("/")
        self.verify = verify
        self.timeout = timeout
        self.mode = procs_endpoint
        self.session = requests.Session()
        self.session.headers["Authorization"] = f"Key {api_key}"
        self.procs_path = V1_PROCS_PATH if procs_endpoint == "v1" else LEGACY_PROCS_PATH

    def get_json(self, path: str, params: Optional[dict] = None):
        resp = self.session.get(f"{self.server}{path}", params=params,
                                timeout=self.timeout, verify=self.verify)
        resp.raise_for_status()
        return resp.json()

    def fetch_procs(self) -> List[ProcRow]:
        try:
            data = self.get_json(self.procs_path)
        except requests.HTTPError as e:
            status = e.response.status_code if e.response is not None else None
            if self.mode == "auto" and status == 404 and self.procs_path == LEGACY_PROCS_PATH:
                log.warning("%s returned 404; switching to %s", LEGACY_PROCS_PATH, V1_PROCS_PATH)
                self.procs_path = V1_PROCS_PATH
                data = self.get_json(self.procs_path)
            else:
                raise
        rows = data if isinstance(data, list) else (data or {}).get("results", [])
        return [normalize_proc_row(r) for r in rows if isinstance(r, dict)]


TAG_PREFIX_RE = re.compile(r"^\s*workload\s*[:=]\s*(.+?)\s*$", re.IGNORECASE)


def derive_workload(content_tags: Iterable[dict], tag_index: Dict[str, dict],
                    category: str = "workload") -> Optional[str]:
    """Workload from Connect tags.

    Preferred: a tag whose parent (category) is named `category` (case-insensitive), e.g.
    category "workload" > tag "dev-test" -> "dev-test". Also accepts a flat tag literally
    named "workload: dev-test".
    """
    cat = category.strip().lower()
    flat: Optional[str] = None
    for tag in content_tags or []:
        name = str(tag.get("name") or "")
        parent = tag_index.get(str(tag.get("parent_id"))) if tag.get("parent_id") else None
        if parent is not None and str(parent.get("name") or "").strip().lower() == cat:
            return name.strip()
        m = TAG_PREFIX_RE.match(name)
        if m and flat is None and cat == "workload":
            flat = m.group(1)
    return flat


@dataclass
class _MetaEntry:
    name: Optional[str]
    workload: Optional[str]
    expires: float


class ContentMetaCache:
    """content guid -> (title, workload), cached; the tag index is cached too."""

    def __init__(self, client: ConnectClient, ttl: float = 300.0, error_ttl: float = 30.0,
                 category: str = "workload") -> None:
        self.client = client
        self.ttl = ttl
        self.error_ttl = error_ttl
        self.category = category
        self._entries: Dict[str, _MetaEntry] = {}
        self._tag_index: Dict[str, dict] = {}
        self._tag_index_expires = 0.0

    def _tags(self) -> Dict[str, dict]:
        now = time.monotonic()
        if now >= self._tag_index_expires:
            try:
                tags = self.client.get_json("/__api__/v1/tags")
                self._tag_index = {str(t.get("id")): t for t in tags if isinstance(t, dict)}
                self._tag_index_expires = now + self.ttl
            except (requests.RequestException, ValueError) as e:
                log.warning("tag index fetch failed: %s", e)
                self._tag_index_expires = now + self.error_ttl
        return self._tag_index

    def lookup(self, guid: str) -> Tuple[Optional[str], Optional[str]]:
        now = time.monotonic()
        hit = self._entries.get(guid)
        if hit is not None and now < hit.expires:
            return hit.name, hit.workload
        try:
            content = self.client.get_json(f"/__api__/v1/content/{guid}", params={"include": "tags"})
            tags = content.get("tags")
            if tags is None:  # older servers: separate tags API
                tags = self.client.get_json(f"/__api__/v1/content/{guid}/tags")
            name = content.get("title") or content.get("name")
            index = self._tags()
            # make sure every parent referenced by this content's tags is resolvable
            if any(t.get("parent_id") and str(t["parent_id"]) not in index for t in tags):
                self._tag_index_expires = 0.0
                index = self._tags()
            workload = derive_workload(tags, index, self.category)
            self._entries[guid] = _MetaEntry(name, workload, now + self.ttl)
        except (requests.RequestException, ValueError, AttributeError) as e:
            log.debug("content lookup failed for %s: %s", guid, e)
            self._entries[guid] = _MetaEntry(None, None, now + self.error_ttl)
        hit = self._entries[guid]
        return hit.name, hit.workload


# --------------------------------------------------------------------------------------
# Poll + attribution
# --------------------------------------------------------------------------------------

@dataclass
class Group:
    rss_bytes: int = 0
    cpu_cores: float = 0.0
    processes: int = 0
    measured: bool = False
    reported_rss: int = 0
    reported_cpu: float = 0.0
    has_reported_rss: bool = False
    has_reported_cpu: bool = False
    workers: int = 0


@dataclass
class Snapshot:
    groups: Dict[Tuple[str, str, str, str], Group] = field(default_factory=dict)
    unattributed_rss: Optional[int] = None
    host_used: Optional[int] = None
    skipped: Dict[str, int] = field(default_factory=dict)
    up: int = 0
    timestamp: float = 0.0
    primed: bool = False


def _short_host(h: Optional[str]) -> str:
    return (h or "").split(".")[0].lower()


class Exporter:
    def __init__(self, client: ConnectClient, meta: ContentMetaCache,
                 workload_default: str = "untagged", hostname_check: bool = True,
                 local_hostname: Optional[str] = None, proc_root: str = "/proc",
                 meminfo_path: str = "/proc/meminfo") -> None:
        self.client = client
        self.meta = meta
        self.workload_default = workload_default
        self.hostname_check = hostname_check
        self.local_host = _short_host(local_hostname or socket.gethostname())
        self.proc_root = proc_root
        self.meminfo_path = meminfo_path
        self.cpu = CpuTracker()
        self.poll_errors = 0
        self._lock = threading.Lock()
        self._snapshot = Snapshot()

    @property
    def snapshot(self) -> Snapshot:
        with self._lock:
            return self._snapshot

    def poll(self) -> Snapshot:
        snap = Snapshot(timestamp=time.time())
        try:
            rows = self.client.fetch_procs()
            snap.up = 1
        except (requests.RequestException, ValueError) as e:
            log.warning("Connect process map unavailable: %s", e)
            self.poll_errors += 1
            rows = []

        table = read_proc_table(self.proc_root)
        kids = children_index(table)
        primed = self.cpu.primed
        cores = self.cpu.update(table, boot_clock())
        snap.primed = primed
        claimed: set = set()
        skipped = {"offhost_no_pid": 0, "other_host": 0, "pid_not_found": 0}

        for row in rows:
            guid = row.guid or "system"
            name, workload = (None, None)
            if row.guid:
                name, workload = self.meta.lookup(row.guid)
            key = (guid, row.name or name or "(unknown)", row.job_type,
                   workload or self.workload_default)
            g = snap.groups.setdefault(key, Group())
            g.workers += 1
            if row.ram is not None:
                g.reported_rss += row.ram
                g.has_reported_rss = True
            if row.cpu_current is not None:
                g.reported_cpu += row.cpu_current
                g.has_reported_cpu = True

            if row.pid is None:
                skipped["offhost_no_pid"] += 1
                continue
            if self.hostname_check and row.hostname and _short_host(row.hostname) != self.local_host:
                skipped["other_host"] += 1
                continue
            if row.pid not in table:
                skipped["pid_not_found"] += 1
                continue
            tree = [p for p in subtree(row.pid, kids) if p not in claimed]
            claimed.update(tree)
            g.measured = True
            g.processes += len(tree)
            g.rss_bytes += sum(table[p]["rss_bytes"] for p in tree if p in table)
            g.cpu_cores += sum(cores.get(p, 0.0) for p in tree)

        attributed = sum(g.rss_bytes for g in snap.groups.values() if g.measured)
        mem = read_meminfo(self.meminfo_path)
        if "MemTotal" in mem and "MemAvailable" in mem:
            snap.host_used = mem["MemTotal"] - mem["MemAvailable"]
            snap.unattributed_rss = max(0, snap.host_used - attributed)
        snap.skipped = skipped
        with self._lock:
            self._snapshot = snap
        return snap

    # prometheus_client custom collector protocol
    def describe(self):
        return []

    def collect(self):
        snap = self.snapshot
        fams = {
            "rss": GaugeMetricFamily("connect_content_rss_bytes",
                                     "Measured RSS of the content's /proc subtree (bytes)", labels=LABELS),
            "cpu": GaugeMetricFamily("connect_content_cpu_cores",
                                     "Measured CPU of the content's /proc subtree over the last poll (cores)",
                                     labels=LABELS),
            "procs": GaugeMetricFamily("connect_content_processes",
                                       "OS processes in the content's /proc subtree", labels=LABELS),
            "rrss": GaugeMetricFamily("connect_content_reported_rss_bytes",
                                      "Connect-reported RAM for the content's processes (bytes)", labels=LABELS),
            "rcpu": GaugeMetricFamily("connect_content_reported_cpu",
                                      "Connect-reported cpu_current for the content's processes (fraction of one CPU)",
                                      labels=LABELS),
            "workers": GaugeMetricFamily("connect_content_workers",
                                         "Connect-reported processes (rows in the process map) for the content",
                                         labels=LABELS),
        }
        for key, g in sorted(snap.groups.items()):
            labels = list(key)
            fams["workers"].add_metric(labels, g.workers)
            if g.measured:
                fams["rss"].add_metric(labels, g.rss_bytes)
                fams["procs"].add_metric(labels, g.processes)
                if snap.primed:
                    fams["cpu"].add_metric(labels, round(g.cpu_cores, 4))
            if g.has_reported_rss:
                fams["rrss"].add_metric(labels, g.reported_rss)
            if g.has_reported_cpu:
                fams["rcpu"].add_metric(labels, g.reported_cpu)
        yield from fams.values()

        unattr = GaugeMetricFamily("connect_content_unattributed_rss_bytes",
                                   "Host used memory (MemTotal - MemAvailable) minus attributed content RSS, floored at 0")
        used = GaugeMetricFamily("connect_content_host_used_bytes",
                                 "Host used memory, MemTotal - MemAvailable (bytes)")
        if snap.unattributed_rss is not None:
            unattr.add_metric([], snap.unattributed_rss)
            used.add_metric([], snap.host_used)
        yield unattr
        yield used

        up = GaugeMetricFamily("connect_content_exporter_up",
                               "1 if the last Connect process-map call succeeded")
        up.add_metric([], snap.up)
        yield up
        ts = GaugeMetricFamily("connect_content_exporter_last_poll_timestamp_seconds",
                               "Unix time of the last completed poll")
        ts.add_metric([], snap.timestamp)
        yield ts
        sk = GaugeMetricFamily("connect_content_exporter_skipped_processes",
                               "Connect-reported processes not measured on this host, by reason",
                               labels=["reason"])
        for reason, n in sorted(snap.skipped.items()):
            sk.add_metric([reason], n)
        yield sk
        err = CounterMetricFamily("connect_content_exporter_poll_errors",
                                  "Connect process-map calls that failed")
        err.add_metric([], self.poll_errors)
        yield err


def build_from_env() -> Exporter:
    server = os.environ.get("CONNECT_SERVER", "http://127.0.0.1:3939")
    key = os.environ.get("CONNECT_API_KEY", "")
    if not key:
        log.error("CONNECT_API_KEY is not set (an administrator API key is required)")
    client = ConnectClient(
        server, key,
        verify=_env_bool("CONNECT_VERIFY", True),
        timeout=float(os.environ.get("CONNECT_TIMEOUT", "10")),
        procs_endpoint=os.environ.get("PROCS_ENDPOINT", "auto").lower(),
    )
    meta = ContentMetaCache(
        client,
        ttl=float(os.environ.get("CONTENT_CACHE_SECONDS", "300")),
        category=os.environ.get("WORKLOAD_TAG_CATEGORY", "workload"),
    )
    return Exporter(
        client, meta,
        workload_default=os.environ.get("WORKLOAD_DEFAULT", "untagged"),
        hostname_check=_env_bool("HOSTNAME_CHECK", True),
        local_hostname=os.environ.get("CONNECT_NODE_HOSTNAME") or None,
    )


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--addr", default=os.environ.get("EXPORTER_ADDR", "127.0.0.1"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("EXPORTER_PORT", "9464")))
    ap.add_argument("--interval", type=float, default=float(os.environ.get("POLL_SECONDS", "5")))
    ap.add_argument("--once", action="store_true",
                    help="poll twice (one interval apart), print the exposition text, exit")
    args = ap.parse_args(argv)
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO").upper(),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    exporter = build_from_env()
    registry = CollectorRegistry()
    registry.register(exporter)

    if args.once:
        exporter.poll()
        time.sleep(args.interval)
        exporter.poll()
        sys.stdout.write(generate_latest(registry).decode())
        return 0

    start_http_server(args.port, addr=args.addr, registry=registry)
    log.info("serving on %s:%d/metrics; server=%s; interval=%.1fs",
             args.addr, args.port, exporter.client.server, args.interval)
    while True:
        started = time.monotonic()
        try:
            snap = exporter.poll()
            log.debug("poll: %d groups, skipped=%s, up=%d", len(snap.groups), snap.skipped, snap.up)
        except Exception:  # noqa: BLE001 - never let one bad poll kill the exporter
            exporter.poll_errors += 1
            log.exception("poll failed")
        time.sleep(max(0.5, args.interval - (time.monotonic() - started)))


if __name__ == "__main__":
    raise SystemExit(main())
