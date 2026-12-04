"""Steady synthetic user traffic against the gateway (browse + checkout) with a /stats endpoint.

The evaluator uses /stats as ground truth for user-facing health; Resilix itself never reads it.

    LOADGEN_RPS=8 python -m resilix.demo.loadgen
"""

from __future__ import annotations

import asyncio
import collections
import os
import random
import time
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI

from . import topology as T

RPS = float(os.getenv("LOADGEN_RPS", "8"))
PORT = int(os.getenv("PORT", str(T.base_port() + 9)))
EVENTS: collections.deque = collections.deque(maxlen=20000)  # (t, ok, degraded, ms)


async def one(c: httpx.AsyncClient):
    gw = T.read_registry().get("gateway") or [T.primary_port("gateway")]
    port = random.choice(gw)
    t = time.time()
    try:
        if random.random() < 0.5:
            r = await c.get(f"http://127.0.0.1:{port}/browse", timeout=3)
        else:
            r = await c.post(f"http://127.0.0.1:{port}/checkout", timeout=3)
        ok = r.status_code < 400
        deg = ok and "degraded" in r.text
    except httpx.HTTPError:
        ok, deg = False, False
    EVENTS.append((t, ok, deg, (time.time() - t) * 1000))


async def loop():
    async with httpx.AsyncClient() as c:
        while True:
            asyncio.create_task(one(c))
            await asyncio.sleep(random.expovariate(RPS) if RPS > 0 else 1)


@asynccontextmanager
async def lifespan(app):
    task = asyncio.create_task(loop())
    yield
    task.cancel()


app = FastAPI(title="demo-loadgen", lifespan=lifespan)


@app.get("/stats")
async def stats(window: float = 5.0, since: float | None = None, until: float | None = None):
    now = time.time()
    if since is not None:  # exact accounting for an interval (used by the evaluator)
        ev = [e for e in EVENTS if since <= e[0] < (until or now - 3)]
        return {
            "requests": len(ev),
            "failed": sum(1 for e in ev if not e[1]),
            "degraded": sum(1 for e in ev if e[2]),
        }
    # requests started in [now-window-3, now-3): all of them had time to finish (client timeout 3 s)
    ev = [e for e in EVENTS if now - window - 3 <= e[0] < now - 3]
    n = len(ev)
    lat = sorted(e[3] for e in ev)
    return {
        "window_s": window,
        "requests": n,
        "success_rate": round(sum(e[1] for e in ev) / n, 4) if n else None,
        "degraded_rate": round(sum(e[2] for e in ev) / n, 4) if n else None,
        "p95_ms": round(lat[int(0.95 * (n - 1))], 1) if n else None,
        "total": len(EVENTS),
    }


@app.get("/health")
async def health():
    return {"status": "ok", "rps": RPS}


def main():
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=PORT, log_config=None, access_log=False)


if __name__ == "__main__":
    main()
