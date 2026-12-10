"""Interactive FastAPI content for Connect per-content CPU/memory metrics testing.

The worker process holds a ~1.2 GB resident array for its lifetime (so memory
samples are large and steady) and exposes /burn to drive CPU. The matmul runs on
numpy's BLAS threads: /burn holds about 1 core only when the content environment
sets OPENBLAS_NUM_THREADS=1 and OMP_NUM_THREADS=1. Without them, numpy's bundled
OpenBLAS spreads the work across every vCPU on the host.
connect-session monitors this uvicorn worker directly, so the per-job metrics
reflect real resource usage.

It also reports its own CPU and memory natively: labcommon.py (a copy of
prompt-driven-capacity-report/apps/_shared/labcommon.py, kept in sync by that
folder's apps/sync_shared.py) emits a content.resource.sample span every 15 s with
is_public=True, content.name and workload (from CONTENT_NAME / WORKLOAD in the
content environment), which Connect forwards to its [OTLPEndpoint] when Traces are
enabled for the item. The BLAS threads run in this process, so the span's CPU
seconds include them. See ../../otel-content-export/README.md for the technique.
"""
import time

import numpy as np
from fastapi import FastAPI

from labcommon import IDENTITY, OTEL, start_resource_sampler

app = FastAPI()

# Module-level: allocated once per worker, held for the worker's lifetime.
# ~1.2 GB resident (touched so pages are actually resident, not lazy).
_HOLD = np.ones(int(1.2e9 // 8), dtype=np.float64)
_HOLD += 1.0

# The held array goes in the sample's cache.* fields, as resource-burner does.
start_resource_sampler(lambda: (1, int(_HOLD.nbytes)))


@app.get("/")
def root():
    return {"status": "ok", "held_gb": round(_HOLD.nbytes / 1e9, 2),
            "otel_available": OTEL, "span_identity": IDENTITY}


@app.get("/burn")
def burn(seconds: int = 20):
    """Run dense matmul for `seconds`: one core with OPENBLAS_NUM_THREADS=1, else every vCPU."""
    end = time.time() + seconds
    x = np.random.rand(1200, 1200)
    iters = 0
    while time.time() < end:
        x = x @ x
        x = x / (np.linalg.norm(x) + 1e-12)
        iters += 1
    return {"iters": iters, "seconds": seconds, "held_gb": round(_HOLD.nbytes / 1e9, 2)}
