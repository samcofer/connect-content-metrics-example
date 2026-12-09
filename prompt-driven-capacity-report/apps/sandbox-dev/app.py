"""sandbox-dev: same behavior as search-svc (unbounded cache), tagged as a
dev/test workload (Connect tag "workload: dev-test").

Shared logic lives in labcommon.py (copied from apps/_shared/).
"""
from labcommon import UnboundedCache, build_app

app = build_app("sandbox-dev", cache=UnboundedCache(), workload="dev-test")
