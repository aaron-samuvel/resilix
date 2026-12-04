from conftest import snap

from resilix.localize import rank

BASE = {s: {"p95_ms": 40.0} for s in ("gateway", "orders", "inventory", "payments")}


def healthy():
    return {s: snap() for s in BASE}


def test_crashed_leaf_blamed_through_callers():
    s = healthy()
    s["payments"] = snap(probe_ok=False, instances_up=0, requests=0, p95_ms=None, excl_p95_ms=None)
    s["orders"] = snap(
        error_rate=0.5, self_error_rate=0.0, peer_calls={"payments": 10}, peer_conn_errors={"payments": 10}
    )
    s["gateway"] = snap(error_rate=0.3)
    r = rank(s, {"payments": {"probe_down": {}}, "orders": {"error_rate": {}}}, BASE)
    assert r[0]["service"] == "payments"
    assert any("cannot connect" in e for e in r[0]["evidence"])


def test_self_originated_errors_beat_propagated():
    s = healthy()
    s["inventory"] = snap(error_rate=0.6, self_error_rate=0.6, log_error_rate=3)
    s["orders"] = snap(error_rate=0.6, self_error_rate=0.0)
    s["gateway"] = snap(error_rate=0.6, self_error_rate=0.0)
    r = rank(s, {k: {"error_rate": {}} for k in ("inventory", "orders", "gateway")}, BASE)
    assert [x["service"] for x in r][:1] == ["inventory"]


def test_exclusive_latency_points_at_slow_leaf():
    s = healthy()
    s["inventory"] = snap(p95_ms=700, excl_p95_ms=690)
    s["orders"] = snap(p95_ms=720, excl_p95_ms=15)
    s["gateway"] = snap(p95_ms=740, excl_p95_ms=12)
    r = rank(s, {k: {"p95_ms": {}} for k in ("inventory", "orders", "gateway")}, BASE)
    assert r[0]["service"] == "inventory"
    assert r[1]["score"] < 1


def test_memory_growth():
    s = healthy()
    r = rank(s, {"orders": {"rss_growth": {"value": 9}}}, BASE)
    assert r[0]["service"] == "orders"
