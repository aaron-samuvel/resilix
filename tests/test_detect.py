import random

from conftest import snap

from resilix.detect import EWMA, ServiceDetector


def warm(d, n=12, **kw):
    rnd = random.Random(1)
    for _ in range(n):
        assert d.update(snap(p95_ms=40 + rnd.uniform(-3, 3), rss_mb=58 + rnd.uniform(-0.5, 0.5), **kw)) == {}


def test_no_alarm_on_normal_noise():
    d = ServiceDetector()
    warm(d, 40)


def test_error_rate_needs_consecutive_ticks():
    d = ServiceDetector(consecutive=2)
    warm(d)
    assert "error_rate" not in d.update(snap(error_rate=0.5))
    assert "error_rate" in d.update(snap(error_rate=0.5))


def test_small_error_rate_below_floor_is_ignored():
    d = ServiceDetector()
    warm(d)
    for _ in range(5):
        assert "error_rate" not in d.update(snap(error_rate=0.05))


def test_latency_anomaly_and_baseline_not_dragged():
    d = ServiceDetector()
    warm(d)
    for _ in range(3):
        out = d.update(snap(p95_ms=700))
    assert "p95_ms" in out
    assert d.stats["p95_ms"].mean < 50  # anomalous values are not learnt


def test_probe_down_after_two_failures():
    d = ServiceDetector()
    warm(d)
    assert "probe_down" not in d.update(snap(probe_ok=False, instances_up=0, rss_mb=None))
    assert "probe_down" in d.update(snap(probe_ok=False, instances_up=0, rss_mb=None))


def test_rss_growth_detected_before_absolute_threshold():
    d = ServiceDetector()
    warm(d)
    out = {}
    for i in range(1, 6):
        out = d.update(snap(rss_mb=58 + 12 * i))
    assert "rss_growth" in out


def test_learn_false_freezes_baseline():
    d = ServiceDetector()
    warm(d)
    m = d.stats["p95_ms"].mean
    for _ in range(10):
        d.update(snap(p95_ms=90), learn=False)
    assert d.stats["p95_ms"].mean == m


def test_winsorised_ewma_limits_slow_drift():
    e = EWMA()
    for _ in range(20):
        e.update(50.0 + random.Random(2).uniform(-1, 1), std_floor=10)
    for _ in range(5):
        e.update(400.0, std_floor=10)
    assert e.mean < 150  # a raw EWMA would be ~ 250


def test_new_log_template_signal():
    d = ServiceDetector()
    warm(d)
    out = d.update(snap(new_error_templates=["boom <*>"], log_error_rate=2.0))
    assert out["new_log_template"]["value"] == ["boom <*>"]
