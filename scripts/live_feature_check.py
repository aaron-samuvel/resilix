"""Exercise every documented Resilix feature against REAL processes: a real control plane supervising the
real demo services, real injected faults, the real healing loop and (optionally) a real local LLM via Ollama.
It starts its own instances on spare ports and never touches anything else. It writes
results/live_feature_check.json.

    python scripts/live_feature_check.py [--base 7600] [--llm http://127.0.0.1:11434]
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "results"
CHECKS: list[dict] = []
ADMIN, VIEWER = "live-admin-key-1234", "live-viewer-key-123"


def check(name, ok, detail=""):
    CHECKS.append({"feature": name, "ok": bool(ok), "detail": str(detail)[:300]})
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""), flush=True)
    return ok


class Plane:
    def __init__(self, base: int, data: Path, env: dict, keys: bool = True):
        self.base, self.data, self.keys = base, data, keys
        self.url = f"http://127.0.0.1:{base}"
        self.log = data.parent / f"plane-{base}-{int(time.time())}.log"
        e = {
            **os.environ,
            "PORT": str(base),
            "RESILIX_DEMO_BASE_PORT": str(base),
            "RESILIX_DATA_DIR": str(data),
            "LOG_FORMAT": "json",
            "WARMUP_TICKS": "6",
            "LOADGEN_RPS": "10",
            "API_KEYS": f"{ADMIN}:admin,{VIEWER}:viewer" if keys else "",
            **env,
        }
        self.f = open(self.log, "w")  # noqa: SIM115
        self.p = subprocess.Popen([sys.executable, "-m", "resilix.app"], cwd=ROOT, env=e, stdout=self.f, stderr=self.f)
        self.c = httpx.Client(base_url=self.url, timeout=60, headers={"X-API-Key": ADMIN} if keys else {})
        t = time.time()
        while time.time() - t < 60:
            try:
                if self.c.get("/ready").status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            if self.p.poll() is not None:
                raise SystemExit(f"control plane exited early, see {self.log}")
            time.sleep(0.5)
        while not self.c.get("/health").json()["warmed_up"]:
            time.sleep(0.5)
        self.steady()

    def steady(self, timeout=40):
        t = time.time()
        while time.time() - t < timeout:
            st = self.c.get("/api/status").json()
            if not st["active_incident"] and all(not s["anomalies"] and s["probe_ok"] for s in st["services"].values()):
                time.sleep(2)
                return True
            time.sleep(1)
        return False

    def incident(self, t0, statuses, timeout=75):
        t, inc = time.time(), None
        while time.time() - t < timeout:
            incs = [
                i for i in self.c.get("/api/incidents", params={"limit": 5}).json()["incidents"] if i["opened_at"] >= t0
            ]
            if incs:
                inc = incs[-1]
                if inc["status"] in statuses:
                    return inc
            time.sleep(0.5)
        return inc or {"status": "none", "actions": [], "ranking": [{"service": "-"}], "timeline": []}

    def fault(self, fault, svc, statuses=("resolved", "escalated", "rejected"), timeout=75):
        self.steady()
        t0 = time.time()
        r = self.c.post("/api/chaos/inject", json={"fault": fault, "service": svc})
        assert r.status_code == 200, r.text
        return self.incident(t0, statuses, timeout)

    def clear(self):
        self.c.post("/api/chaos/clear")
        self.steady()

    def stop(self, sig=signal.SIGTERM):
        if self.p.poll() is None:
            self.p.send_signal(sig)
            self.p.wait(40)
        self.f.close()
        return self.p.returncode


def acts(inc):
    return " > ".join(f"{a['action']}({a['service']}){'✓' if a.get('verified') else '✗'}" for a in inc["actions"])


def healed(inc, action, svc):
    a = inc["actions"]
    return inc["status"] == "resolved" and bool(a) and a[-1]["action"] == action and a[-1]["service"] == svc


def ports_free(base):
    import socket

    for off in (1, 2, 3, 4, 9):
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", base + off)) == 0:
                return False
    return True


def run_cli(plane, *args, key=ADMIN):
    env = {**os.environ, "RESILIX_URL": plane.url, "RESILIX_API_KEY": key}
    return subprocess.run(
        [sys.executable, "-m", "resilix.cli", *args], cwd=ROOT, env=env, capture_output=True, text=True
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", type=int, default=7600)
    ap.add_argument("--llm", default="http://127.0.0.1:11434")
    a = ap.parse_args()
    tmp = Path(tempfile.mkdtemp(prefix="resilix_live_"))
    t_start = time.time()

    # ---- config validation
    r = subprocess.run(
        [sys.executable, "-m", "resilix.app"],
        cwd=ROOT,
        env={**os.environ, "MODE": "yolo", "RESILIX_DATA_DIR": str(tmp / "bad")},
        capture_output=True,
        text=True,
        timeout=30,
    )
    check(
        "invalid config refuses to start (exit 2, clear message)",
        r.returncode == 2 and "mode" in r.stderr.lower(),
        r.returncode,
    )

    # ---- plane A: auth, hybrid LLM, cooldown 60 s
    P = Plane(a.base, tmp / "a", {"DIAGNOSER": "hybrid", "LLM_BASE_URL": a.llm, "COOLDOWN_S": "60"})
    c = P.c
    check("probes /live /ready /health", all(c.get(p).status_code == 200 for p in ("/live", "/ready", "/health")))
    raw = httpx.get(P.url + "/api/status")
    check("auth: no key -> 401", raw.status_code == 401)
    check(
        "auth: wrong key -> 401",
        httpx.get(P.url + "/api/status", headers={"X-API-Key": "nope-nope-nope"}).status_code == 401,
    )
    v = {"Authorization": f"Bearer {VIEWER}"}
    check("auth: viewer can read (Bearer)", httpx.get(P.url + "/api/incidents", headers=v).status_code == 200)
    r = httpx.put(P.url + "/api/mode", headers=v, json={"mode": "off"})
    check("auth: viewer cannot write -> 403", r.status_code == 403, r.json())
    r = httpx.post(P.url + "/api/chaos/inject", headers={"X-API-Key": ADMIN}, content="x" * 70000)
    check("request body limit -> 413", r.status_code == 413)
    check("bad JSON -> 400", c.post("/api/chaos/inject", content="{nope").status_code == 400)
    st = c.get("/api/status").json()
    edges = {(e["from"], e["to"]) for e in st["graph"]}
    want = {("gateway", "orders"), ("gateway", "inventory"), ("orders", "inventory"), ("orders", "payments")}
    check("dependency graph discovered from traces", want <= edges, sorted(edges))
    d = c.get("/dashboard").text
    check("dashboard served", "Service map" in d and "/api/status" in d)
    check(
        "playbook lists only whitelisted actions",
        sorted(x["action"] for x in c.get("/api/playbook").json()["actions"])
        == sorted(["restart", "rollback_config", "scale", "circuit_break", "clear_cache", "throttle"]),
    )

    for fault, svc, action in [
        ("crash", "payments", "restart"),
        ("bad_config", "inventory", "rollback_config"),
        ("memory_leak", "orders", "clear_cache"),
        ("error_burst", "gateway", "restart"),
        ("latency", "orders", "restart"),
        ("dependency_down", "payments", "circuit_break"),
    ]:
        inc = P.fault(fault, svc)
        top = inc["ranking"][0]["service"]
        diag = (inc.get("diagnosis") or {}).get("diagnoser", "-")
        check(
            f"auto-heal {fault} on {svc}: detected, localised, {action} verified",
            healed(inc, action, svc) and top == svc,
            f"{inc['status']} top={top} {acts(inc)} diag={diag} mttr={inc.get('duration_s')}",
        )
        P.clear()
    mj = c.get("/metrics").json()
    llm_used = mj["incidents"].get("llm_ok", 0)
    check(
        "hybrid: LLM consulted for ambiguous signatures, skipped for known ones",
        llm_used >= 1 and mj["incidents"].get("llm_skipped", 0) >= 1,
        {k: v for k, v in mj["incidents"].items() if k.startswith("llm")},
    )

    # cooldown + undo + escalation: restart inventory, then latency on inventory with restart still cooling down
    inc = P.fault("crash", "inventory")
    check("auto-heal crash on inventory", healed(inc, "restart", "inventory"), acts(inc))
    P.clear()
    inc = P.fault("latency", "inventory", timeout=90)
    ev = [e["event"] for e in inc["timeline"]]
    skipped = [e for e in inc["timeline"] if e["event"] == "skipped" and e.get("reason") == "cooldown"]
    check("cooldown: restart(inventory) skipped while cooling down", bool(skipped), ev)
    undone = [x for x in inc["actions"] if x.get("undo")]
    check(
        "failed reversible action is undone, next candidate tried / escalated",
        bool(undone) and not undone[0]["verified"],
        f"{inc['status']} {acts(inc)}",
    )
    P.clear()

    # modes
    c.put("/api/mode", json={"mode": "dry_run"})
    inc = P.fault("memory_leak", "inventory", statuses=("proposed",))
    check(
        "dry_run: plan proposed, nothing executed", inc["status"] == "proposed" and inc["actions"] == [], inc["status"]
    )
    P.clear()
    check("chaos clear closes the open incident", c.get(f"/api/incidents/{inc['id']}").json()["status"] == "closed")
    c.put("/api/mode", json={"mode": "approval"})
    inc = P.fault("crash", "gateway", statuses=("awaiting_approval",))
    time.sleep(2)
    nothing = c.get(f"/api/incidents/{inc['id']}").json()["actions"] == []
    r = run_cli(P, "reject", inc["id"])
    inc2 = P.incident(inc["opened_at"], ("rejected",), 15)
    check(
        "approval: waits, CLI reject -> rejected, no action taken",
        nothing and r.returncode == 0 and inc2["status"] == "rejected" and inc2["actions"] == [],
    )
    P.clear()
    inc = P.fault("bad_config", "orders", statuses=("awaiting_approval",))
    r = c.post(f"/api/incidents/{inc['id']}/approve")
    inc = P.incident(inc["opened_at"], ("resolved", "escalated"))
    check(
        "approval: approve -> remediated", r.status_code == 200 and healed(inc, "rollback_config", "orders"), acts(inc)
    )
    check("approve on non-waiting incident -> 409", c.post(f"/api/incidents/{inc['id']}/approve").status_code == 409)
    P.clear()
    c.put("/api/mode", json={"mode": "off"})
    P.steady()
    t0 = time.time()
    c.post("/api/chaos/inject", json={"fault": "crash", "service": "orders"})
    time.sleep(15)
    incs = [i for i in c.get("/api/incidents").json()["incidents"] if i["opened_at"] >= t0]
    st = c.get("/api/status").json()
    check(
        "mode off: detected but no action, service stays down",
        incs and incs[0]["actions"] == [] and not st["services"]["orders"]["probe_ok"],
    )
    P.clear()
    c.put("/api/mode", json={"mode": "auto"})

    # manual actions + validation
    r = c.post("/api/actions", json={"action": "scale", "service": "inventory"}).json()
    time.sleep(3)
    check(
        "manual scale -> 2 instances",
        r["ok"] and c.get("/api/status").json()["services"]["inventory"]["instances"] == 2,
        r,
    )
    r = c.post("/api/actions", json={"action": "throttle", "service": "gateway", "params": {"rps": 50}})
    check("manual throttle", r.status_code == 200 and r.json()["ok"])
    r = c.post(
        "/api/actions", json={"action": "circuit_break", "service": "inventory", "params": {"dependency": "payments"}}
    )
    check("circuit_break on a service it does not call rejected", r.status_code == 400, r.json())
    r = c.post("/api/actions", json={"action": "exec", "service": "orders", "params": {"cmd": "rm -rf /"}})
    check("arbitrary action rejected (whitelist)", r.status_code == 400, r.json())
    r = c.post("/api/actions", json={"action": "restart", "service": "database"})
    check("unknown service rejected", r.status_code == 400)
    P.clear()
    check("chaos clear restores replicas", c.get("/api/status").json()["services"]["inventory"]["instances"] == 1)

    # CLI
    r = run_cli(P, "status")
    check("CLI status", r.returncode == 0 and "payments" in r.stdout and "mode=auto" in r.stdout, r.stdout[:120])
    r = run_cli(P, "incidents", "--limit", "3")
    check("CLI incidents", r.returncode == 0 and "inc-" in r.stdout)
    r = run_cli(P, "mode", "approval", key=VIEWER)
    check("CLI respects viewer role (exit 1)", r.returncode == 1 and "read-only" in r.stdout)
    r = run_cli(P, "inject", "latency", "inventory")
    r2 = run_cli(P, "clear")
    check("CLI inject + clear", r.returncode == 0 and r2.returncode == 0)
    P.steady()
    r = run_cli(P, "audit", "--verify")
    check("CLI audit --verify", r.returncode == 0 and '"ok": true' in r.stdout)

    # audit + metrics
    au = c.get("/api/audit/verify").json()
    check("audit chain verifies", au["ok"] and au["entries"] > 30, au)
    evs = {e["event"] for e in c.get("/api/audit", params={"limit": 500}).json()["entries"]}
    need = {
        "chaos_injected",
        "incident_opened",
        "diagnosis",
        "action_verified",
        "mode_changed",
        "manual_action",
        "approval_reject",
    }
    check("audit records chaos, diagnosis, actions, approvals, mode changes", need <= evs, sorted(need - evs))
    prom = c.get("/metrics/prometheus").text
    check(
        "Prometheus metrics",
        all(
            m in prom
            for m in (
                "resilix_incidents_total",
                "resilix_actions_total",
                "resilix_incident_duration_seconds_bucket",
                "resilix_service_up",
            )
        ),
    )

    # graceful shutdown with an in-flight action
    res = {}

    def inflight():
        try:
            res["r"] = c.post("/api/actions", json={"action": "restart", "service": "orders"}).status_code
        except httpx.HTTPError as ex:
            res["r"] = repr(ex)

    th = threading.Thread(target=inflight)
    th.start()
    time.sleep(0.3)
    code = P.stop()
    th.join()
    logs = P.log.read_text().splitlines()
    js = [json.loads(x) for x in logs if x.startswith("{")]
    check(
        "graceful shutdown: in-flight request completes, exit clean",
        res.get("r") == 200 and code in (0, -15),
        (res, code),
    )
    time.sleep(1)
    check("graceful shutdown: all child services stopped", ports_free(a.base))
    check("structured JSON logs", len(js) > 10 and any(j.get("msg") == "Resilix stopped" for j in js), len(js))

    # ---- plane B: LLM unreachable -> rules fallback, budget, persistence, chaos disabled
    B = Plane(
        a.base + 100,
        tmp / "b",
        {"DIAGNOSER": "llm", "LLM_BASE_URL": "http://127.0.0.1:9", "MAX_ACTIONS_PER_HOUR": "3", "COOLDOWN_S": "0"},
        keys=False,
    )
    inc = B.fault("error_burst", "payments")
    check(
        "LLM unreachable -> rules fallback still heals",
        healed(inc, "restart", "payments") and "fallback" in inc["diagnosis"]["diagnoser"],
        inc["diagnosis"]["diagnoser"],
    )
    B.clear()
    codes = [
        B.c.post("/api/actions", json={"action": "clear_cache", "service": "orders"}).status_code for _ in range(4)
    ]
    check("hourly action budget enforced (429)", codes[-1] == 429, codes)
    check("no API keys: localhost writes allowed", codes[0] == 200)
    n = len(B.c.get("/api/incidents").json()["incidents"])
    B.stop()
    B2 = Plane(a.base + 100, tmp / "b", {"ENABLE_CHAOS": "false"}, keys=False)
    check("incidents persist across restart (SQLite)", len(B2.c.get("/api/incidents").json()["incidents"]) == n, n)
    check("audit chain continues across restart", B2.c.get("/api/audit/verify").json()["ok"])
    check(
        "ENABLE_CHAOS=false -> chaos endpoints 403",
        B2.c.post("/api/chaos/inject", json={"fault": "crash", "service": "orders"}).status_code == 403,
    )
    B2.stop()

    ok = sum(x["ok"] for x in CHECKS)
    print(f"\n{ok}/{len(CHECKS)} checks passed in {time.time() - t_start:.0f}s")
    RESULTS.mkdir(exist_ok=True)
    (RESULTS / "live_feature_check.json").write_text(
        json.dumps(
            {"passed": ok, "total": len(CHECKS), "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "checks": CHECKS}, indent=2
        )
    )
    sys.exit(0 if ok == len(CHECKS) else 1)


if __name__ == "__main__":
    main()
