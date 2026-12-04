import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


import pytest  # noqa: E402


@pytest.fixture
def datadir(tmp_path, monkeypatch):
    monkeypatch.setenv("RESILIX_DATA_DIR", str(tmp_path / "run"))
    return tmp_path / "run"


def snap(**kw):
    """A healthy per-service signal snapshot; override fields with kwargs."""
    base = {
        "instances": 1,
        "instances_up": 1,
        "probe_ok": True,
        "rss_mb": 58.0,
        "config_version": 1,
        "requests": 30,
        "rps": 7.5,
        "error_rate": 0.0,
        "self_error_rate": 0.0,
        "p95_ms": 40.0,
        "excl_p95_ms": 10.0,
        "peer_calls": {},
        "peer_errors": {},
        "peer_conn_errors": {},
        "log_error_rate": 0.0,
        "error_templates": {},
        "new_error_templates": [],
    }
    base.update(kw)
    return base


os.environ.setdefault("LOG_FORMAT", "text")
