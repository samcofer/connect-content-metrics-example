"""Tests for content_exporter.py.

The /proc tests are read-only against live processes on the machine running the tests:
they spawn their own child processes (sleep / CPU burn / memory hold) and check that the
subtree walk, CPU-delta and RSS accounting see them. The Connect-shape tests use
synthetic fixtures that mirror the documented response fields of both process endpoints.

    uv run --with-requirements requirements.txt --with pytest pytest -q tests
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import content_exporter as ce  # noqa: E402

PY = sys.executable

BURN = "import time\nt=time.time()\nwhile time.time()-t<30: pass\n"
HOLD = ("import sys,time\nb=bytearray(int(sys.argv[1])*1048576)\n"
        "for i in range(0,len(b),4096): b[i]=1\nprint('ready',flush=True)\ntime.sleep(30)\n")


@pytest.fixture
def procs():
    started = []

    def spawn(*args, **kw):
        p = subprocess.Popen(list(args), stdout=subprocess.PIPE, text=True, **kw)
        started.append(p)
        return p

    yield spawn
    for p in started:
        p.kill()
        p.wait()


# ------------------------------------------------------------------ /proc (live, read-only)

def test_proc_table_sees_self():
    table = ce.read_proc_table()
    me = table[os.getpid()]
    assert me["ppid"] == os.getppid()
    assert me["rss_bytes"] > 1_000_000
    assert me["jiffies"] >= 0 and me["starttime"] > 0


def test_subtree_includes_children_and_grandchildren(procs):
    child = procs("sh", "-c", "sleep 30 & sleep 30 & wait")
    time.sleep(0.5)
    table = ce.read_proc_table()
    tree = ce.subtree(os.getpid(), ce.children_index(table))
    assert child.pid in tree
    grandkids = [p for p, i in table.items() if i["ppid"] == child.pid]
    assert len(grandkids) == 2 and all(g in tree for g in grandkids)
    # subtree rooted at the child excludes this test process
    assert os.getpid() not in ce.subtree(child.pid, ce.children_index(table))


def test_cpu_delta_of_a_busy_child_is_about_one_core(procs):
    child = procs(PY, "-c", BURN)
    tracker = ce.CpuTracker()
    time.sleep(0.3)
    tracker.update(ce.read_proc_table(), ce.boot_clock())
    time.sleep(2.0)
    cores = tracker.update(ce.read_proc_table(), ce.boot_clock())
    assert 0.6 <= cores[child.pid] <= 1.2, cores[child.pid]


def test_new_process_after_previous_poll_is_credited(procs):
    tracker = ce.CpuTracker()
    tracker.update(ce.read_proc_table(), ce.boot_clock())
    child = procs(PY, "-c", BURN)  # born after the baseline poll
    time.sleep(1.5)
    cores = tracker.update(ce.read_proc_table(), ce.boot_clock())
    assert cores[child.pid] > 0.4, cores[child.pid]


def test_subtree_rss_counts_child_allocation(procs):
    child = procs(PY, "-c", HOLD, "200")
    assert child.stdout.readline().strip() == "ready"
    table = ce.read_proc_table()
    rss = sum(table[p]["rss_bytes"] for p in ce.subtree(os.getpid(), ce.children_index(table)))
    assert table[child.pid]["rss_bytes"] >= 200 * 1048576
    assert rss >= table[os.getpid()]["rss_bytes"] + 200 * 1048576


def test_meminfo_parses_bytes():
    mem = ce.read_meminfo()
    assert mem["MemTotal"] > mem["MemAvailable"] > 0
    assert mem["MemTotal"] > 100 * 1048576  # kB were converted to bytes


# ------------------------------------------------------------------ Connect shapes

LEGACY_ROW = {  # /__api__/metrics/procs (internal), off-host -> pid 0
    "app_id": "12", "app_guid": "00000000-0000-0000-0000-000000000001", "app_name": "demo-a",
    "app_url": "https://connect.example.com/content/x/", "app_run_as": "rstudio-connect",
    "type": "run_python_api", "cpu_current": 0, "ram": 81920, "hostname": "node-a",
    "job_key": "jobkeyA", "image": "img", "start_time": "2026-01-01T00:00:00Z",
    "heartbeat": "2026-01-01T00:00:05Z", "pid": 0,
}
V1_ROW = {  # /__api__/v1/system/processes (documented, 2026.11+), off-host -> pid null
    "content_guid": "00000000-0000-0000-0000-000000000002", "content_name": "demo-b",
    "content_url": "https://connect.example.com/content/y/", "run_as": "rstudio-connect",
    "type": "run_fastapi_app", "pid": None, "hostname": "node-a", "job_key": "jobkeyB",
    "image": None, "start_time": "2026-01-01T00:00:00Z", "heartbeat": None,
    "cpu_current": None, "ram": None,
}


def test_normalize_both_endpoint_shapes():
    a = ce.normalize_proc_row(LEGACY_ROW)
    assert (a.guid, a.name, a.job_type, a.pid, a.ram, a.cpu_current) == (
        LEGACY_ROW["app_guid"], "demo-a", "run_python_api", None, 81920, 0.0)
    b = ce.normalize_proc_row(V1_ROW)
    assert (b.guid, b.name, b.job_type, b.pid, b.ram, b.cpu_current) == (
        V1_ROW["content_guid"], "demo-b", "run_fastapi_app", None, None, None)
    c = ce.normalize_proc_row({**V1_ROW, "pid": "20253"})
    assert c.pid == 20253


TAG_INDEX = {
    "1": {"id": "1", "name": "workload", "parent_id": None},
    "2": {"id": "2", "name": "production", "parent_id": "1"},
    "3": {"id": "3", "name": "dev-test", "parent_id": "1"},
    "4": {"id": "4", "name": "Finance", "parent_id": None},
    "5": {"id": "5", "name": "Reports", "parent_id": "4"},
}


def test_derive_workload():
    assert ce.derive_workload([TAG_INDEX["5"], TAG_INDEX["3"]], TAG_INDEX) == "dev-test"
    assert ce.derive_workload([TAG_INDEX["2"]], TAG_INDEX) == "production"
    assert ce.derive_workload([TAG_INDEX["5"]], TAG_INDEX) is None
    assert ce.derive_workload([], TAG_INDEX) is None
    flat = [{"id": "9", "name": "workload: dev-test", "parent_id": None}]
    assert ce.derive_workload(flat, TAG_INDEX) == "dev-test"
    assert ce.derive_workload([TAG_INDEX["5"]], TAG_INDEX, category="finance") == "Reports"


class FakeClient:
    server = "http://fake"

    def __init__(self, rows):
        self.rows = rows

    def fetch_procs(self):
        return [ce.normalize_proc_row(r) for r in self.rows]


class FakeMeta:
    def lookup(self, guid):
        return ({"g-self": ("self-title", "production"),
                 "g-kid": ("kid-title", "dev-test")}.get(guid, (None, None)))


def _row(guid, name, pid, typ="run_fastapi_app", host=None, ram=1000, cpu=0.1):
    return {"app_guid": guid, "app_name": name, "type": typ, "pid": pid, "ram": ram,
            "cpu_current": cpu, "hostname": host, "job_key": "k"}


def test_poll_joins_local_pids_and_tolerates_missing(procs):
    child = procs(PY, "-c", HOLD, "64")
    assert child.stdout.readline().strip() == "ready"
    rows = [
        _row("g-kid", "kid", child.pid),
        _row("g-gone", "gone", 2 ** 22 + 12345),    # pid not on this host
        _row("g-k8s", "k8s", 0),                     # off-host, pid 0
        {**V1_ROW, "content_guid": "g-v1"},          # off-host, pid null
        _row("g-remote", "remote", os.getpid(), host="some-other-node"),
    ]
    exp = ce.Exporter(FakeClient(rows), FakeMeta(), local_hostname="this-node")
    exp.poll()
    time.sleep(1.0)
    snap = exp.poll()
    assert snap.up == 1 and snap.primed
    assert snap.skipped == {"offhost_no_pid": 2, "other_host": 1, "pid_not_found": 1}
    kid = snap.groups[("g-kid", "kid", "run_fastapi_app", "dev-test")]
    assert kid.measured and kid.processes == 1 and kid.rss_bytes >= 64 * 1048576
    gone = snap.groups[("g-gone", "gone", "run_fastapi_app", "untagged")]
    assert not gone.measured and gone.reported_rss == 1000
    assert snap.unattributed_rss is not None and snap.host_used > 0

    from prometheus_client import CollectorRegistry, generate_latest
    reg = CollectorRegistry()
    reg.register(exp)
    text = generate_latest(reg).decode()
    for name in ("connect_content_rss_bytes", "connect_content_cpu_cores",
                 "connect_content_processes", "connect_content_reported_rss_bytes",
                 "connect_content_reported_cpu", "connect_content_unattributed_rss_bytes"):
        assert f"\n{name}" in text or text.startswith(name), name
    assert ('connect_content_rss_bytes{content_guid="g-kid",content_name="kid",'
            'job_type="run_fastapi_app",workload="dev-test"}') in text
    # off-host rows get reported_* series only
    assert 'connect_content_rss_bytes{content_guid="g-k8s"' not in text
    assert 'connect_content_reported_rss_bytes{content_guid="g-k8s"' in text


def test_api_failure_does_not_crash():
    class Boom(FakeClient):
        def fetch_procs(self):
            raise ce.requests.ConnectionError("down")

    exp = ce.Exporter(Boom([]), FakeMeta(), local_hostname="x")
    snap = exp.poll()
    assert snap.up == 0 and exp.poll_errors == 1 and snap.groups == {}
    assert snap.unattributed_rss == snap.host_used  # nothing attributed
