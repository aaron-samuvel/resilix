import json

import pytest

from resilix import configstore, playbook
from resilix.config import Settings
from resilix.store import Audit, Store


class FakeSup:
    def __init__(self):
        self.calls = []
        self._ports = {"payments": [7104]}

    def restart(self, s):
        self.calls.append(("restart", s))
        return {7104: True}

    def admin(self, s, path, body=None, method="POST", port=None):
        self.calls.append((path, s, body))
        return {7104: {"ok": True}}

    def ports(self, s):
        return list(self._ports.get(s, [7100]))

    def scale(self, s, d):
        self.calls.append(("scale", s, d))
        if d > 0:
            self._ports.setdefault(s, [7100]).append(7111)
        else:
            self._ports[s].pop()
        return self.ports(s)


def test_whitelist_rejects_unknown_things():
    with pytest.raises(playbook.ActionError):
        playbook.validate("exec", "payments", {"cmd": "rm -rf /"})
    with pytest.raises(playbook.ActionError):
        playbook.validate("restart", "database", {})
    with pytest.raises(playbook.ActionError):
        playbook.validate("circuit_break", "payments", {"dependency": "orders"})
    with pytest.raises(playbook.ActionError):
        playbook.validate("throttle", "gateway", {"rps": 0})
    assert playbook.validate("restart", "payments", {"extra": "ignored"}) == {}
    assert playbook.validate("circuit_break", "payments", {}) == {"dependency": "bank"}


def test_execute_and_undo():
    sup = FakeSup()
    o = playbook.execute(sup, "circuit_break", "payments", {"dependency": "bank"})
    assert o.ok and o.undo == ("close_breaker", {"dependency": "bank"})
    assert playbook.undo(sup, o)["undone"]
    assert sup.calls[-1] == ("/admin/breaker", "payments", {"dependency": "bank", "open": False})
    o = playbook.execute(sup, "scale", "payments")
    assert o.ok and o.detail["replicas"] == [7104, 7111]
    playbook.undo(sup, o)
    assert sup.ports("payments") == [7104]
    o = playbook.execute(sup, "restart", "payments")
    assert o.ok and o.undo is None and playbook.undo(sup, o)["undone"] is False


def test_config_rollback_and_undo(datadir):
    sup = FakeSup()
    configstore.init_defaults()
    good = configstore.current("orders")["config"]
    configstore.write("orders", {**good, "pool_size": 0}, source="deploy")
    o = playbook.execute(sup, "rollback_config", "orders")
    assert o.ok and configstore.current("orders")["config"] == good and configstore.current("orders")["good"]
    playbook.undo(sup, o)
    assert configstore.current("orders")["config"]["pool_size"] == 0
    assert [h["version"] for h in configstore.history("orders")] == [1, 2, 3, 4]


def test_rollback_without_good_version(datadir):
    configstore.write("orders", {"pool_size": 0, "timeout_ms": 1000}, source="deploy")
    o = playbook.execute(FakeSup(), "rollback_config", "orders")
    assert not o.ok and "no known-good" in o.detail["error"]


def test_store_migrations_and_incidents(tmp_path):
    s = Store(tmp_path / "x.db")
    assert s.schema_version() == 2
    s.save({"id": "inc-1", "opened_at": 1.0, "status": "open"})
    s.save({"id": "inc-1", "opened_at": 1.0, "status": "resolved"})
    s.save({"id": "inc-2", "opened_at": 2.0, "status": "open"})
    assert s.get("inc-1")["status"] == "resolved"
    assert [i["id"] for i in s.list()] == ["inc-2", "inc-1"]
    assert s.counts() == {"open": 1, "resolved": 1}
    s.log_action("inc-1", "payments", "restart", "verified")
    assert s.actions_since(0) == 1
    assert Store(tmp_path / "x.db").schema_version() == 2  # idempotent re-open


def test_audit_chain_detects_tampering(tmp_path):
    a = Audit(tmp_path / "audit.jsonl")
    for i in range(5):
        a.write("event", n=i)
    assert a.verify() == {"ok": True, "entries": 5, "head": a.prev}
    b = Audit(tmp_path / "audit.jsonl")  # continues the chain after a restart
    b.write("more")
    assert b.verify()["ok"] and b.verify()["entries"] == 6
    lines = (tmp_path / "audit.jsonl").read_text().splitlines()
    e = json.loads(lines[2])
    e["data"]["n"] = 99
    lines[2] = json.dumps(e)
    (tmp_path / "audit.jsonl").write_text("\n".join(lines) + "\n")
    v = Audit(tmp_path / "audit.jsonl").verify()
    assert v["ok"] is False and v["broken_at_seq"] == 3


@pytest.mark.parametrize(
    "env",
    [
        {"mode": "yolo"},
        {"diagnoser": "gpt"},
        {"llm_base_url": "ftp://x"},
        {"z_threshold": 0},
        {"verify_ticks": 0},
        {"api_keys": "short:admin"},
        {"api_keys": "longenoughkey:root"},
        {"port": 70000},
    ],
)
def test_settings_validation(env):
    with pytest.raises(ValueError):
        Settings(_env_file=None, **env)


def test_settings_keys():
    s = Settings(_env_file=None, api_keys="adminkey123:admin,viewkey123:viewer")
    assert s.keys() == {"adminkey123": "admin", "viewkey123": "viewer"}


def test_new_config_not_marked_good_by_health_from_before_it(datadir):
    import time as _t

    configstore.init_defaults()
    v = configstore.write("orders", {"pool_size": 0, "timeout_ms": 1000}, source="deploy")
    healthy_since = _t.time() - 600  # healthy for 10 min, but under the PREVIOUS version
    assert not configstore.mark_good("orders", healthy_since, 15.0, loaded_version=v)
    assert not configstore.current("orders")["good"]
    assert not configstore.mark_good("orders", None, 0.0, loaded_version=v - 1)  # service still runs the old version
    assert configstore.mark_good("orders", None, 0.0, loaded_version=v)
