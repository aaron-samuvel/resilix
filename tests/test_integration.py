"""End-to-end: the real control plane + four real demo services + load generator as local processes.
Each test injects a real fault and waits for the real healing loop (no mocks). ~10-25 s per test."""

import socket
import time

import pytest
from fastapi.testclient import TestClient


def free_base() -> int:
    for base in range(17300, 18900, 60):
        ok = True
        for off in (1, 2, 3, 4, 9, 11, 12):
            with socket.socket() as s:
                if s.connect_ex(("127.0.0.1", base + off)) == 0:
                    ok = False
                    break
        if ok:
            return base
    raise RuntimeError("no free port range")


@pytest.fixture
def plane(tmp_path, monkeypatch):
    def start(**env):
        base = free_base()
        defaults = {
            "RESILIX_DEMO_BASE_PORT": str(base),
            "RESILIX_DATA_DIR": str(tmp_path / "run"),
            "LOADGEN_RPS": "10",
            "WARMUP_TICKS": "5",
            "COOLDOWN_S": "0",
            "MODE": "auto",
            "DIAGNOSER": "rules",
            "API_KEYS": "",
            "LOG_FORMAT": "text",
        }
        for k, v in {**defaults, **env}.items():
            monkeypatch.setenv(k, v)
        from resilix.config import get_settings

        get_settings.cache_clear()
        from resilix.app import app

        c = TestClient(app)
        c.__enter__()
        clients.append(c)
        t = time.time()
        while not c.get("/health").json()["warmed_up"]:
            assert time.time() - t < 30
            time.sleep(0.5)
        time.sleep(2)
        return c

    clients = []
    yield start
    for c in clients:
        c.__exit__(None, None, None)
    from resilix.config import get_settings

    get_settings.cache_clear()


def wait_incident(c, t0, statuses, timeout=45):
    t = time.time()
    while time.time() - t < timeout:
        inc = [i for i in c.get("/api/incidents").json()["incidents"] if i["opened_at"] >= t0]
        if inc and inc[0]["status"] in statuses:
            return inc[0]
        time.sleep(0.5)
    raise AssertionError(f"no incident reached {statuses}: {inc[:1] if inc else None}")


def test_crash_is_detected_localised_and_healed(plane):
    c = plane()
    t0 = time.time()
    assert c.post("/api/chaos/inject", json={"fault": "crash", "service": "payments"}).status_code == 200
    inc = wait_incident(c, t0, ("resolved", "escalated"))
    assert inc["status"] == "resolved"
    assert inc["ranking"][0]["service"] == "payments"
    assert inc["actions"][0]["action"] == "restart" and inc["actions"][0]["verified"]
    assert c.get("/api/audit/verify").json()["ok"]
    prom = c.get("/metrics/prometheus").text
    assert 'resilix_actions_total{action="restart",outcome="verified"} 1' in prom
    assert "resilix_incident_duration_seconds_bucket" in prom


def test_bad_config_rolled_back(plane):
    c = plane()
    t0 = time.time()
    c.post("/api/chaos/inject", json={"fault": "bad_config", "service": "inventory"})
    inc = wait_incident(c, t0, ("resolved", "escalated"))
    assert inc["status"] == "resolved" and inc["actions"][0]["action"] == "rollback_config"
    cfg = c.get("/api/config/inventory").json()["current"]
    assert cfg["config"]["pool_size"] >= 1 and cfg["source"].startswith("rollback")


def test_dependency_down_restart_fails_then_circuit_break(plane):
    c = plane(VERIFY_FAIL_FAST_S="6")
    t0 = time.time()
    c.post("/api/chaos/inject", json={"fault": "dependency_down", "service": "payments"})
    inc = wait_incident(c, t0, ("resolved", "escalated"), timeout=60)
    assert [a["action"] for a in inc["actions"]] == ["restart", "circuit_break"]
    assert inc["actions"][0]["verified"] is False and inc["actions"][1]["verified"] is True


def test_approval_mode_waits_for_operator(plane):
    c = plane(MODE="approval")
    t0 = time.time()
    c.post("/api/chaos/inject", json={"fault": "error_burst", "service": "orders"})
    inc = wait_incident(c, t0, ("awaiting_approval",))
    time.sleep(2)
    assert c.get(f"/api/incidents/{inc['id']}").json()["actions"] == []  # nothing done without approval
    assert c.post(f"/api/incidents/{inc['id']}/approve").json() == {"approved": True}
    inc = wait_incident(c, t0, ("resolved", "escalated"))
    assert inc["status"] == "resolved" and inc["actions"][0]["action"] == "restart"
    events = [e["event"] for e in c.get("/api/audit").json()["entries"]]
    assert "approval_approve" in events


def test_dry_run_only_proposes(plane):
    c = plane(MODE="dry_run")
    t0 = time.time()
    c.post("/api/chaos/inject", json={"fault": "memory_leak", "service": "orders"})
    inc = wait_incident(c, t0, ("proposed",))
    assert inc["actions"] == [] and inc["diagnosis"]["candidates"][0]["action"] == "clear_cache"
    c.post("/api/chaos/clear")
    assert c.get(f"/api/incidents/{inc['id']}").json()["status"] == "closed"


def test_auth_roles_and_validation(plane):
    c = plane(API_KEYS="admin-key-123:admin,viewer-key-1:viewer")
    assert c.get("/api/status").status_code == 401
    v = {"Authorization": "Bearer viewer-key-1"}
    a = {"X-API-Key": "admin-key-123"}
    assert c.get("/api/status", headers=v).status_code == 200
    assert c.put("/api/mode", headers=v, json={"mode": "off"}).status_code == 403
    assert c.put("/api/mode", headers=a, json={"mode": "nope"}).status_code == 400
    assert c.put("/api/mode", headers=a, json={"mode": "dry_run"}).json() == {"mode": "dry_run"}
    r = c.post("/api/actions", headers=a, json={"action": "exec", "service": "orders", "params": {"cmd": "ls"}})
    assert r.status_code == 400 and "unknown action" in r.json()["error"]
    r = c.post("/api/actions", headers=a, json={"action": "scale", "service": "inventory"})
    assert r.json()["ok"] and len(r.json()["detail"]["replicas"]) == 2
    assert c.post("/api/chaos/inject", headers=a, json={"fault": "meteor", "service": "orders"}).status_code == 400
    big = "x" * 70000
    assert c.post("/api/chaos/inject", headers=a, content=big).status_code == 413
    assert c.get("/live").status_code == 200 and c.get("/ready").status_code == 200
