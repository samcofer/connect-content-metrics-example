"""geo-svc: BOUNDED LRU cache capped by CACHE_MAX_BYTES (default 800 MB) ->
RSS plateaus once the cache is full.

Deployed with min_processes=1, max_processes=1, max_conns_per_process=50.
Shared logic lives in labcommon.py (copied from apps/_shared/).
"""
from labcommon import LRUCache, build_app

app = build_app("geo-svc", cache=LRUCache(), workload="production")
