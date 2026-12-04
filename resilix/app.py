"""Resilix control plane: supervises the demo services, runs the self-healing loop and serves the API,
Prometheus metrics and the dashboard.

    python -m resilix.app          (http://127.0.0.1:7100/dashboard)
"""

from __future__ import annotations

import asyncio
import hmac
import logging
import os
import secrets
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from pydantic import ValidationError

from . import __version__, configstore, playbook
from .chaos import FAULTS, Chaos, ChaosError
from .config import MODES, Settings, get_settings
from .engine import Engine
from .logging_setup import setup_logging
from .metrics import prometheus
from .store import Audit, Store
from .supervisor import Supervisor

log = logging.getLogger("resilix")
STATIC = Path(__file__).parent / "static"
LOCAL = {"127.0.0.1", "::1", "localhost", "testclient"}


class St:
    settings: Settings
    sup: Supervisor
    engine: Engine
    chaos: Chaos
    store: Store
    audit: Audit
    started = time.time()
    ready = False


S = St()


def export_env(s: Settings):
    """The demo services and the topology helpers read these from the environment."""
    os.environ["RESILIX_DATA_DIR"] = s.resilix_data_dir
    os.environ["RESILIX_DEMO_BASE_PORT"] = str(s.resilix_demo_base_port)


@asynccontextmanager
async def lifespan(app: FastAPI):
    s = get_settings()
    setup_logging(s.log_format, s.log_level)
    export_env(s)
    data = Path(s.resilix_data_dir)
    data.mkdir(parents=True, exist_ok=True)
    S.settings = s
    S.store = Store(data / "resilix.db")
    S.audit = Audit(data / "audit.jsonl")
    S.sup = Supervisor(token=s.service_token or secrets.token_hex(16), loadgen_rps=s.loadgen_rps)
    await asyncio.to_thread(S.sup.start_all)
    S.chaos = Chaos(S.sup)
    S.engine = Engine(s, S.sup, S.store, S.audit)
    S.engine.task = asyncio.create_task(S.engine.run())
    S.audit.write("control_plane_started", version=__version__, mode=s.mode, diagnoser=s.diagnoser)
    log.info("Resilix started", extra={"fields": {"mode": s.mode, "diagnoser": s.diagnoser, "port": s.port}})
    S.ready = True
    yield
    S.ready = False
    S.engine.stopping = True
    for t in (S.engine.handler, S.engine.task):
        if t and not t.done():
            t.cancel()
    await S.engine.collector.close()
    await asyncio.to_thread(S.sup.stop_all)
    S.audit.write("control_plane_stopped")
    log.info("Resilix stopped")


app = FastAPI(title="Resilix", version=__version__, lifespan=lifespan)


def _err(status: int, msg: str) -> JSONResponse:
    return JSONResponse({"error": msg}, status_code=status)


@app.middleware("http")
async def guard(request: Request, call_next):
    path = request.url.path
    if int(request.headers.get("content-length") or 0) > S.settings.max_body_bytes:
        return _err(413, f"body larger than MAX_BODY_BYTES={S.settings.max_body_bytes}")
    protected = path.startswith("/api") or path.startswith("/metrics")
    if protected:
        keys = S.settings.keys()
        write = request.method not in ("GET", "HEAD")
        if keys:
            auth = request.headers.get("authorization", "")
            key = (
                auth.removeprefix("Bearer ").strip()
                if auth.startswith("Bearer ")
                else request.headers.get("x-api-key", "")
            )
            role = next((r for k, r in keys.items() if key and hmac.compare_digest(k, key)), None)
            if role is None:
                return _err(401, "missing or invalid API key")
            if write and role != "admin":
                return _err(403, "this API key is read-only (viewer)")
            request.state.actor = f"key:{key[:4]}…({role})"
        else:
            if write and (request.client is None or request.client.host not in LOCAL):
                return _err(403, "writes are only allowed from localhost unless API_KEYS is set")
            request.state.actor = "localhost"
    return await call_next(request)


@app.exception_handler(Exception)
async def unhandled(request: Request, exc: Exception):
    log.exception("unhandled error", extra={"fields": {"path": request.url.path}})
    return _err(500, "internal error (see server logs)")


# ------------------------------------------------------------------ probes
@app.get("/live")
async def live():
    return {"status": "alive"}


@app.get("/ready")
async def ready():
    if not S.ready or S.engine.tick_no == 0:
        return JSONResponse({"status": "starting_or_stopping"}, status_code=503)
    return {"status": "ready"}


@app.get("/health")
async def health():
    e = S.engine
    down = [s for s, x in e.snaps.items() if not x["probe_ok"]]
    return {
        "status": "ok",
        "version": __version__,
        "mode": e.mode,
        "diagnoser": S.settings.diagnoser,
        "llm_model": S.settings.llm_model if S.settings.diagnoser != "rules" else None,
        "ticks": e.tick_no,
        "warmed_up": e.tick_no > S.settings.warmup_ticks,
        "services": {s: ("up" if s not in down else "down") for s in e.snaps},
        "active_incident": e.active["id"] if e.active else None,
        "store_schema_version": S.store.schema_version(),
        "auth": "api_keys" if S.settings.keys() else "localhost-writes",
        "chaos_enabled": S.settings.enable_chaos,
    }


# ------------------------------------------------------------------ read API
@app.get("/api/status")
async def status():
    e = S.engine
    return {
        "mode": e.mode,
        "diagnoser": S.settings.diagnoser,
        "tick": e.tick_no,
        "active_incident": e.active,
        "services": {
            s: {
                **{
                    k: x[k]
                    for k in (
                        "probe_ok",
                        "instances",
                        "instances_up",
                        "rps",
                        "error_rate",
                        "p95_ms",
                        "rss_mb",
                        "config_version",
                    )
                },
                "anomalies": e.anoms.get(s, {}),
            }
            for s, x in e.snaps.items()
        },
        "graph": e.collector.graph(),
        "chaos_active": S.chaos.active,
    }


@app.get("/api/services")
async def services():
    return {"processes": S.sup.status(), "signals": S.engine.snaps, "baselines": S.engine.detector.baselines()}


@app.get("/api/graph")
async def graph():
    return {"edges": S.engine.collector.graph()}


@app.get("/api/incidents")
async def incidents(limit: int = 50, status: str | None = None):
    return {"incidents": S.store.list(max(1, min(limit, 500)), status), "counts": S.store.counts()}


@app.get("/api/incidents/{iid}")
async def incident(iid: str):
    inc = S.store.get(iid)
    return inc if inc else _err(404, "no such incident")


@app.get("/api/playbook")
async def get_playbook():
    return {
        "actions": playbook.catalogue(),
        "dependencies": {s: playbook.allowed_dependencies(s) for s in S.sup.instances},
    }


@app.get("/api/config/{service}")
async def get_config(service: str):
    if service not in S.sup.instances:
        return _err(404, "no such service")
    return {"current": configstore.current(service), "history": configstore.history(service)[-20:]}


@app.get("/api/audit")
async def audit(limit: int = 100):
    return {"entries": S.audit.tail(max(1, min(limit, 1000)))}


@app.get("/api/audit/verify")
async def audit_verify():
    return S.audit.verify()


@app.get("/api/mode")
async def get_mode():
    return {"mode": S.engine.mode, "modes": MODES}


@app.get("/api/chaos")
async def get_chaos():
    return {"enabled": S.settings.enable_chaos, "faults": FAULTS, "active": S.chaos.active}


# ------------------------------------------------------------------ write API
async def _json(request: Request) -> dict | None:
    try:
        b = await request.json()
        return b if isinstance(b, dict) else None
    except ValueError:
        return None


@app.put("/api/mode")
async def set_mode(request: Request):
    b = await _json(request)
    if not b or b.get("mode") not in MODES:
        return _err(400, f"body must be {{'mode': one of {MODES}}}")
    old, S.engine.mode = S.engine.mode, b["mode"]
    S.audit.write("mode_changed", actor=request.state.actor, old=old, new=b["mode"])
    return {"mode": S.engine.mode}


@app.post("/api/incidents/{iid}/approve")
async def approve(iid: str, request: Request):
    ok = S.engine.decide(iid, "approve", request.state.actor)
    return {"approved": True} if ok else _err(409, "incident is not awaiting approval")


@app.post("/api/incidents/{iid}/reject")
async def reject(iid: str, request: Request):
    ok = S.engine.decide(iid, "reject", request.state.actor)
    return {"rejected": True} if ok else _err(409, "incident is not awaiting approval")


@app.post("/api/actions")
async def manual_action(request: Request):
    """Operator-triggered playbook action (same whitelist, audited, counts against the hourly budget)."""
    b = await _json(request)
    if not b:
        return _err(400, "body must be JSON {action, service, params?}")
    if S.store.actions_since(time.time() - 3600) >= S.settings.max_actions_per_hour:
        return _err(429, "hourly action budget exhausted")
    try:
        out = await asyncio.to_thread(playbook.execute, S.sup, b.get("action"), b.get("service"), b.get("params"))
    except playbook.ActionError as ex:
        return _err(400, str(ex))
    S.store.log_action(None, out.service, out.action, "manual_ok" if out.ok else "manual_failed")
    S.audit.write(
        "manual_action", actor=request.state.actor, action=out.action, service=out.service, params=out.params, ok=out.ok
    )
    return {"action": out.action, "service": out.service, "params": out.params, "ok": out.ok, "detail": out.detail}


@app.post("/api/chaos/inject")
async def chaos_inject(request: Request):
    if not S.settings.enable_chaos:
        return _err(403, "chaos endpoints are disabled (ENABLE_CHAOS=false)")
    b = await _json(request)
    if not b:
        return _err(400, "body must be JSON {fault, service, params?}")
    try:
        f = await asyncio.to_thread(S.chaos.inject, b.get("fault"), b.get("service"), b.get("params"))
    except ChaosError as ex:
        return _err(400, str(ex))
    S.audit.write("chaos_injected", actor=request.state.actor, fault=f["fault"], service=f["service"])
    return f


@app.post("/api/chaos/clear")
async def chaos_clear(request: Request):
    if not S.settings.enable_chaos:
        return _err(403, "chaos endpoints are disabled (ENABLE_CHAOS=false)")
    res = await asyncio.to_thread(S.chaos.clear)
    S.engine.close_active("faults cleared by operator (chaos clear)")
    S.audit.write("chaos_cleared", actor=request.state.actor, steps=len(res["steps"]))
    return res


# ------------------------------------------------------------------ metrics + dashboard
@app.get("/metrics")
async def metrics_json():
    e = S.engine
    return {
        "ticks": e.tick_no,
        "incidents": dict(e.counters),
        "actions": {f"{a}:{o}": v for (a, o), v in e.action_counts.items()},
        "llm": e.llm.calls if e.llm else None,
        "incident_durations_s": e.durations[-50:],
        "actions_last_hour": S.store.actions_since(time.time() - 3600),
        "uptime_s": round(time.time() - S.started, 1),
    }


@app.get("/metrics/prometheus")
async def metrics_prom():
    return PlainTextResponse(prometheus(S.engine, time.time() - S.started), media_type="text/plain; version=0.0.4")


@app.get("/dashboard", response_class=HTMLResponse)
async def dashboard():
    return HTMLResponse((STATIC / "dashboard.html").read_text(encoding="utf-8"))


@app.get("/")
async def root():
    return {"name": "Resilix", "version": __version__, "dashboard": "/dashboard", "docs": "/docs"}


def main():
    import uvicorn

    try:
        s = get_settings()
    except ValidationError as ex:
        print(f"Resilix configuration error:\n{ex}", file=sys.stderr)
        raise SystemExit(2) from None
    setup_logging(s.log_format, s.log_level)
    uvicorn.run(
        "resilix.app:app", host=s.host, port=s.port, log_config=None, access_log=False, timeout_graceful_shutdown=15
    )


if __name__ == "__main__":
    main()
