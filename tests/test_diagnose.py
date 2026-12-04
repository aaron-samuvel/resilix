import asyncio
import json

import httpx
from conftest import snap

from resilix import configstore
from resilix.diagnose import CLASS_ACTIONS, LLMDiagnoser, RuleDiagnoser, evidence, prompt
from resilix.localize import rank

SVCS = ("gateway", "orders", "inventory", "payments")


def ev_for(target, anoms, **kw):
    s = {x: snap() for x in SVCS}
    s[target] = snap(**kw)
    r = rank(s, {target: anoms}, {x: {"p95_ms": 40.0} for x in SVCS})
    return evidence(s, {target: anoms}, r, {x: {"p95_ms": 40.0, "rss_mb": 58.0} for x in SVCS})


def acts(ev):
    return [c["action"] for c in RuleDiagnoser().candidates(ev)]


def test_rules_by_signature(datadir):
    configstore.init_defaults()
    for s in SVCS:
        configstore.mark_good(s)
    assert acts(ev_for("payments", {"probe_down": {}}, probe_ok=False, instances_up=0))[0] == "restart"
    assert acts(ev_for("orders", {"rss_growth": {}}))[0] == "clear_cache"
    a = acts(ev_for("payments", {"error_rate": {}}, error_rate=0.6, self_error_rate=0.6))
    assert a[:2] == ["restart", "circuit_break"]
    assert acts(ev_for("inventory", {"p95_ms": {}}, p95_ms=700, excl_p95_ms=690))[:2] == ["restart", "scale"]


def test_rules_rollback_after_unverified_config_change(datadir):
    configstore.init_defaults()
    configstore.write("inventory", {"pool_size": 0, "timeout_ms": 2000}, source="deploy")
    ev = ev_for("inventory", {"error_rate": {}}, error_rate=0.9, self_error_rate=0.9)
    assert acts(ev)[0] == "rollback_config"
    assert RuleDiagnoser.confident(ev)


def fake_llm(answer: dict | str, status=200):
    def handler(req: httpx.Request):
        body = json.loads(req.content)
        assert body["format"] == "json" and body["messages"][0]["role"] == "system"
        content = answer if isinstance(answer, str) else json.dumps(answer)
        return httpx.Response(status, json={"message": {"content": content}})

    return httpx.MockTransport(handler)


def test_llm_class_maps_to_playbook(datadir):
    configstore.init_defaults()
    ev = ev_for("payments", {"error_rate": {}}, error_rate=0.6, self_error_rate=0.6, error_templates={"bank down": 9})
    d = LLMDiagnoser(
        "http://llm", "m", transport=fake_llm({"fault_class": "dependency_unreachable", "dependency": "bank"})
    )
    out = asyncio.run(d.diagnose(ev))
    assert out["diagnoser"] == "llm" and out["fault_class"] == "dependency_unreachable"
    assert out["candidates"][0] == {
        "service": "payments",
        "action": "circuit_break",
        "params": {"dependency": "bank"},
        "why": "llm: dependency_unreachable",
    }
    assert "restart" in [c["action"] for c in out["candidates"]]  # rules appended as fallbacks


def test_llm_invalid_answer_falls_back_to_rules(datadir):
    configstore.init_defaults()
    ev = ev_for("payments", {"error_rate": {}}, error_rate=0.6, self_error_rate=0.6)
    for bad in ({"fault_class": "rm -rf /"}, "not json", {"action": "restart"}):
        d = LLMDiagnoser("http://llm", "m", transport=fake_llm(bad))
        out = asyncio.run(d.diagnose(ev))
        assert out["diagnoser"].endswith("rules fallback") and out["candidates"][0]["action"] == "restart"
        assert d.calls["invalid"] == 1


def test_llm_unreachable_falls_back(datadir):
    configstore.init_defaults()
    ev = ev_for("orders", {"error_rate": {}}, error_rate=0.6, self_error_rate=0.6)
    d = LLMDiagnoser("http://llm", "m", transport=fake_llm({}, status=500))
    out = asyncio.run(d.diagnose(ev))
    assert "fallback" in out["diagnoser"] and d.calls["error"] == 1


def test_hybrid_skips_llm_for_known_signature(datadir):
    configstore.init_defaults()
    called = []

    def handler(req):
        called.append(1)
        return httpx.Response(200, json={"message": {"content": "{}"}})

    d = LLMDiagnoser("http://llm", "m", hybrid=True, transport=httpx.MockTransport(handler))
    out = asyncio.run(d.diagnose(ev_for("payments", {"probe_down": {}}, probe_ok=False, instances_up=0)))
    assert not called and out["candidates"][0]["action"] == "restart" and out["diagnoser"].startswith("hybrid")


def test_prompt_mentions_evidence_and_no_ground_truth(datadir):
    configstore.init_defaults()
    p = prompt(ev_for("orders", {"rss_growth": {}}, rss_mb=200))
    assert "Memory: ANOMALOUS" in p and "orders" in p and "chaos" not in p.lower()
    assert set(CLASS_ACTIONS) == {
        "process_down",
        "bad_config",
        "memory_leak",
        "dependency_unreachable",
        "corrupted_state",
        "slow_process",
    }
