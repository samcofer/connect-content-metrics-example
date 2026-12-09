"""lookup-svc: no cache, but loads a static in-memory dataset at startup
(LOOKUP_DATASET_MB, default 1536 = ~1.5 GB) -> large fixed RSS baseline.

Deployed with max_conns_per_process=4 so concurrent load triggers Connect's
requests.rejected (capacity) behavior.
Shared logic lives in labcommon.py (copied from apps/_shared/).
"""
import os

from labcommon import NoCache, build_app, build_dataset

DATASET = build_dataset(int(os.environ.get("LOOKUP_DATASET_MB", "1536")))

app = build_app("lookup-svc", cache=NoCache(), dataset=DATASET, workload="production")
