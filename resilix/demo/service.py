"""One demo microservice (gateway, orders, inventory or payments), selected by SERVICE_NAME.

Business endpoints call the dependencies listed in topology.SERVICES and record trace spans.
Admin endpoints (X-Resilix-Token) let the Resilix control plane remediate and the chaos module
inject faults. Nothing here runs shell commands.

    SERVICE_NAME=orders PORT=7102 python -m resilix.demo.service
"""

from __future__ import annotations

import asyncio
import collections
import itertools
import json
import logging
import os
import random
import sys
import time
import uuid
from contextlib import asynccontextmanager

import httpx
import psutil
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from . import topology as T

NAME = os.getenv("SERVICE_NAME", "inventory")
PORT = int(os.getenv("PORT", str(T.primary_port(NAME) if NAME in T.SERVICES else 7103)))
TOKEN = os.getenv("RESILIX_SERVICE_TOKEN", "")
SPEC = T.SERVICES[NAME]
LEAK_CAP_MB = 600


class JsonFmt(logging.Formatter):
    def format(self, r):
        d = {"ts": round(r.created, 3), "level": r.levelname, "service": NAME, "port": PORT, "msg": r.getMessage()}
        d.update(getattr(r, "fields", {}))
        return json.dumps(d)


h = logging.StreamHandler(sys.stdout)
h.setFormatter(JsonFmt())
log = logging.getLogger("svc")
log.handlers[:] = [h]
log.setLevel(logging.INFO)
log.propagate = False


class State:
    def __init__(self):
        self.fault: dict = {}  # in-process faults: latency_ms, error_rate, leak_mb_per_req
        self.leak: list[bytearray] = []
        self.breakers: set[str] = set()  # open circuit breakers (dependency names)
        self.throttle_rps: float | None = None
        self.bucket = (0.0, time.time())
        self.cache: dict = {}
        self.spans: collections.deque = collections.deque(maxlen=4000)
        self.config: dict = dict(T.DEFAULT_CONFIG)
        self.config_version = 0
        self.config_mtime = 0.0
        self.config_error: str | None = None
        self.rr = itertools.count()
        self.started = time.time()
        self.requests = 0
        self.errors = 0
        self.client: httpx.AsyncClient | None = None


S = State()


def load_config(force: bool = False) -> None:
    p = T.config_path(NAME)
    try:
        m = p.stat().st_mtime
    except OSError:
        return
    if not force and m == S.config_mtime:
        return
    S.config_mtime = m
    try:
        doc = json.loads(p.read_text())
        cfg, ver = doc["config"], int(doc.get("version", 0))
        problems = []
        if not isinstance(cfg.get("pool_size"), int) or cfg["pool_size"] < 1:
            problems.append(f"pool_size must be >= 1 (got {cfg.get('pool_size')!r})")
        if not isinstance(cfg.get("timeout_ms"), int | float) or cfg["timeout_ms"] < 50:
            problems.append(f"timeout_ms must be >= 50 (got {cfg.get('timeout_ms')!r})")
        S.config, S.config_version = cfg, ver
        S.config_error = "; ".join(problems) or None
        log.info("config loaded", extra={"fields": {"config_version": ver, "valid": not problems}})
    except (OSError, ValueError, KeyError, TypeError) as ex:
        S.config_error = f"unreadable config: {ex}"
        log.error("config unreadable", extra={"fields": {"error": str(ex)}})


def external_down() -> bool:
    ext = SPEC["external"]
    if not ext:
        return False
    try:
        return bool(json.loads(T.chaos_path(NAME).read_text()).get("external_down"))
    except (OSError, ValueError):
        return False


@asynccontextmanager
async def lifespan(app):
    S.client = httpx.AsyncClient(timeout=5.0)
    load_config(force=True)
    log.info("service started", extra={"fields": {"pid": os.getpid()}})
    yield
    await S.client.aclose()
    log.info("service stopped")


app = FastAPI(title=f"demo-{NAME}", lifespan=lifespan)


def span(trace, parent, kind, op, start, status, error=None, peer=None, span_id=None):
    s = {
        "trace": trace,
        "span": span_id or uuid.uuid4().hex[:12],
        "parent": parent,
        "service": NAME,
        "port": PORT,
        "kind": kind,
        "op": op,
        "peer": peer,
        "start": start,
        "end": time.time(),
        "dur_ms": round((time.time() - start) * 1000, 2),
        "status": status,
        "error": error,
    }
    S.spans.append(s)
    return s


class CallError(Exception):
    pass


async def call(dep: str, path: str, request: Request, method: str = "GET"):
    """Call a dependency service, with a client span. Breaker open -> skip (caller uses a fallback)."""
    if dep in S.breakers:
        return None
    ports = T.read_registry().get(dep) or [T.primary_port(dep)]
    port = ports[next(S.rr) % len(ports)]
    trace, parent = request.state.trace, request.state.span
    sid = uuid.uuid4().hex[:12]
    t0 = time.time()
    try:
        r = await S.client.request(
            method,
            f"http://127.0.0.1:{port}{path}",
            headers={"x-trace-id": trace, "x-parent-span": sid},
            timeout=S.config.get("timeout_ms", 2000) / 1000,
        )
    except httpx.HTTPError as ex:
        err = f"{type(ex).__name__} calling {dep}:{port}"
        span(trace, parent, "client", path, t0, 599, err, peer=dep, span_id=sid)
        raise CallError(err) from None
    cerr = None if r.status_code < 500 else f"{dep} {r.status_code}"
    span(trace, parent, "client", path, t0, r.status_code, cerr, dep, sid)
    if r.status_code >= 500:
        raise CallError(f"{dep} returned {r.status_code}")
    return r.json()


def admin_ok(request: Request) -> bool:
    return not TOKEN or request.headers.get("x-resilix-token") == TOKEN


@app.middleware("http")
async def tracing(request: Request, call_next):
    path = request.url.path
    if path.startswith(("/admin", "/health", "/spans", "/metrics")):
        if path.startswith("/admin") and not admin_ok(request):
            return JSONResponse({"error": "bad token"}, status_code=403)
        return await call_next(request)
    t0 = time.time()
    request.state.trace = request.headers.get("x-trace-id") or uuid.uuid4().hex[:16]
    request.state.parent = request.headers.get("x-parent-span")
    request.state.span = uuid.uuid4().hex[:12]
    S.requests += 1
    load_config()
    err, status = None, 200
    try:
        if S.throttle_rps:
            tokens, last = S.bucket
            tokens = min(S.throttle_rps, tokens + (t0 - last) * S.throttle_rps)
            if tokens < 1:
                S.bucket = (tokens, t0)
                status = 429
                return JSONResponse({"error": "throttled"}, status_code=429)
            S.bucket = (tokens - 1, t0)
        if S.config_error:
            raise RuntimeError(f"config error: {S.config_error}")
        f = S.fault
        if f.get("leak_mb_per_req"):
            if sum(len(b) for b in S.leak) < LEAK_CAP_MB * 2**20:
                S.leak.append(bytearray(int(f["leak_mb_per_req"] * 2**20)))
            leaked = sum(len(b) for b in S.leak) / 2**20
            await asyncio.sleep(leaked * 0.0015)  # GC / swap pressure grows with the leak
        if f.get("latency_ms"):
            await asyncio.sleep(f["latency_ms"] / 1000 * random.uniform(0.8, 1.2))
        if f.get("error_rate") and random.random() < f["error_rate"]:
            raise RuntimeError("unhandled exception: corrupted in-memory state (NoneType has no attribute 'items')")
        resp = await call_next(request)
        status = resp.status_code
        return resp
    except Exception as ex:  # noqa: BLE001 - every failure becomes a 5xx + error log + error span
        status, err = 500, str(ex)
        S.errors += 1
        log.error(err, extra={"fields": {"path": path, "trace": request.state.trace}})
        return JSONResponse({"error": err, "service": NAME}, status_code=500)
    finally:
        span(request.state.trace, request.state.parent, "server", path, t0, status, err, None, request.state.span)


async def external(op: str):
    """The simulated external dependency (database or bank)."""
    ext = SPEC["external"]
    if not ext:
        return {"ok": True}
    if ext in S.breakers:
        return {"ok": True, "degraded": f"{ext} circuit open: request queued for later"}
    if external_down():
        await asyncio.sleep(0.15)
        raise RuntimeError(f"upstream dependency '{ext}' unreachable: connection refused ({op})")
    await asyncio.sleep(random.uniform(0.004, 0.012))
    return {"ok": True}


# ----------------------------- business endpoints -----------------------------
@app.get("/browse")
async def browse(request: Request):  # gateway
    stock = await call("inventory", "/stock", request)
    if stock is None:
        return {"stock": S.cache.get("stock", {}), "degraded": "inventory circuit open: cached stock"}
    S.cache["stock"] = stock
    return {"stock": stock}


@app.post("/checkout")
async def checkout(request: Request):  # gateway
    r = await call("orders", "/order", request, "POST")
    if r is None:
        return {"status": "accepted", "degraded": "orders circuit open: order queued"}
    return r


@app.post("/order")
async def order(request: Request):  # orders
    await external("insert order")
    inv = await call("inventory", "/reserve", request, "POST")
    pay = await call("payments", "/charge", request, "POST")
    return {"status": "ok", "order": uuid.uuid4().hex[:8], "reserved": inv, "payment": pay}


@app.get("/stock")
async def stock():  # inventory
    await external("select stock")
    return {"widget": 42, "gadget": 7}


@app.post("/reserve")
async def reserve():  # inventory
    await external("update stock")
    return {"reserved": True}


@app.post("/charge")
async def charge():  # payments
    r = await external("authorize card")
    return {"charged": True, **({"degraded": r["degraded"]} if r.get("degraded") else {})}


# ----------------------------- observability -----------------------------
@app.get("/health")
async def health():
    return {
        "status": "ok",
        "service": NAME,
        "port": PORT,
        "pid": os.getpid(),
        "uptime_s": round(time.time() - S.started, 1),
        "rss_mb": round(psutil.Process().memory_info().rss / 2**20, 1),
        "config_version": S.config_version,
        "config_error": S.config_error,
    }


@app.get("/metrics")
async def metrics():
    return {
        "service": NAME,
        "port": PORT,
        "requests": S.requests,
        "errors": S.errors,
        "rss_mb": round(psutil.Process().memory_info().rss / 2**20, 1),
        "leaked_mb": round(sum(len(b) for b in S.leak) / 2**20, 1),
        "breakers": sorted(S.breakers),
        "throttle_rps": S.throttle_rps,
        "fault": S.fault,
        "config_version": S.config_version,
    }


@app.get("/spans")
async def spans(since: float = 0.0, limit: int = 2000):
    out = [s for s in S.spans if s["end"] > since]
    return {"spans": out[-limit:]}


# ----------------------------- admin (remediation + chaos) -----------------------------
@app.post("/admin/fault")
async def set_fault(request: Request):
    b = await request.json()
    t = b.get("type")
    if t == "latency":
        S.fault["latency_ms"] = float(b.get("ms", 600))
    elif t == "error":
        S.fault["error_rate"] = float(b.get("rate", 0.6))
    elif t == "leak":
        S.fault["leak_mb_per_req"] = float(b.get("mb_per_req", 2))
    else:
        return JSONResponse({"error": "type must be latency | error | leak"}, status_code=400)
    log.warning("fault injected", extra={"fields": {"fault": t}})
    return {"fault": S.fault}


@app.delete("/admin/fault")
async def clear_fault():
    S.fault = {}
    S.leak.clear()
    return {"fault": {}}


@app.post("/admin/crash")
async def crash():
    log.error("fatal: process crashing (injected)")
    asyncio.get_running_loop().call_later(0.05, os._exit, 3)
    return {"crashing": True}


@app.post("/admin/breaker")
async def breaker(request: Request):
    b = await request.json()
    dep, open_ = b.get("dependency"), bool(b.get("open", True))
    if dep not in SPEC["deps"] + ([SPEC["external"]] if SPEC["external"] else []):
        return JSONResponse({"error": f"{NAME} has no dependency {dep!r}"}, status_code=400)
    (S.breakers.add if open_ else S.breakers.discard)(dep)
    log.warning("circuit breaker " + ("opened" if open_ else "closed"), extra={"fields": {"dependency": dep}})
    return {"breakers": sorted(S.breakers)}


@app.post("/admin/throttle")
async def throttle(request: Request):
    b = await request.json()
    rps = b.get("rps")
    S.throttle_rps = float(rps) if rps else None
    S.bucket = (S.throttle_rps or 0.0, time.time())
    return {"throttle_rps": S.throttle_rps}


@app.post("/admin/cache/clear")
async def cache_clear():
    freed = round(sum(len(b) for b in S.leak) / 2**20, 1)
    S.leak.clear()
    S.cache.clear()
    S.fault.pop("leak_mb_per_req", None)  # the leak lived in the cache layer
    import gc

    gc.collect()
    log.warning("cache cleared", extra={"fields": {"freed_mb": freed}})
    return {"cleared": True, "freed_mb": freed}


@app.post("/admin/reload")
async def reload():
    load_config(force=True)
    return {"config_version": S.config_version, "config_error": S.config_error}


def main():
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=PORT, log_config=None, access_log=False)


if __name__ == "__main__":
    main()
