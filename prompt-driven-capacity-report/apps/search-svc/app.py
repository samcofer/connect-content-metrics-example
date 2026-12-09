"""search-svc: UNBOUNDED in-process result cache -> RSS grows with distinct queries.

Deployed with min_processes=1, max_processes=1, max_conns_per_process=50.
Shared logic lives in labcommon.py (copied from apps/_shared/).
"""
from labcommon import UnboundedCache, build_app

app = build_app("search-svc", cache=UnboundedCache(), workload="production")
