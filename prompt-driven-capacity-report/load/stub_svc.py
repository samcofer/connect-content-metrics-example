"""Tiny offline stand-in for the lab services, used only to test loadgen.py.

Implements the contract endpoints (/healthz, /search, /stats, /hog) without
real CPU or memory work (/hog allocates nothing). MAX_INFLIGHT emulates
Connect rejecting requests over max_conns_per_process with HTTP 503.

    MAX_INFLIGHT=4 uv run --with fastapi --with uvicorn uvicorn stub_svc:app --port 18103
"""
import asyncio
import os
import random

from fastapi import FastAPI
from fastapi.responses import JSONResponse

MAX_INFLIGHT = int(os.environ.get("MAX_INFLIGHT", "50"))
CACHE = os.environ.get("STUB_CACHE", "unbounded")  # unbounded | none

app = FastAPI()
cache: dict[str, int] = {}
state = {"hits": 0, "misses": 0, "inflight": 0}


@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.get("/search")
async def search(q: str, size_mb: int = 8):
    if state["inflight"] >= MAX_INFLIGHT:
        return JSONResponse({"error": "over capacity"}, status_code=503)
    state["inflight"] += 1
    try:
        hit = CACHE != "none" and q in cache
        await asyncio.sleep(0.01 if hit else random.uniform(0.05, 0.3))
        if hit:
            state["hits"] += 1
        else:
            state["misses"] += 1
            if CACHE != "none":
                cache[q] = size_mb * 1024 * 1024
        return {"q": q, "cache_hit": hit, "result_bytes": size_mb * 1024 * 1024}
    finally:
        state["inflight"] -= 1


@app.get("/stats")
def stats():
    return {"cache_entries": len(cache), "cache_bytes": sum(cache.values()),
            "hits": state["hits"], "misses": state["misses"],
            "inflight_searches": state["inflight"], "rss_bytes": 0}


@app.get("/hog")
async def hog(mb: int = 0, seconds: int = 0):
    await asyncio.sleep(min(seconds, 2))
    return {"held_mb": 0, "seconds": seconds}
