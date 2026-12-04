"""The demo system: four small FastAPI services. Calls flow gateway -> orders -> (inventory, payments)."""

from __future__ import annotations

import json
import os
from pathlib import Path

# service -> internal dependencies (other services) and an external dependency (simulated)
SERVICES: dict[str, dict] = {
    "gateway": {"deps": ["orders", "inventory"], "external": None, "offset": 1},
    "orders": {"deps": ["inventory", "payments"], "external": "db", "offset": 2},
    "inventory": {"deps": [], "external": "db", "offset": 3},
    "payments": {"deps": [], "external": "bank", "offset": 4},
}
DEFAULT_CONFIG = {"pool_size": 4, "timeout_ms": 2000, "cache_ttl_s": 30, "feature_flags": {"fast_checkout": True}}


def base_port() -> int:
    return int(os.getenv("RESILIX_DEMO_BASE_PORT", "7100"))


def data_dir() -> Path:
    d = Path(os.getenv("RESILIX_DATA_DIR", "data/run"))
    d.mkdir(parents=True, exist_ok=True)
    return d


def primary_port(service: str) -> int:
    return base_port() + SERVICES[service]["offset"]


def registry_path() -> Path:
    return data_dir() / "registry.json"


def read_registry() -> dict[str, list[int]]:
    try:
        return json.loads(registry_path().read_text())
    except (OSError, ValueError):
        return {s: [primary_port(s)] for s in SERVICES}


def write_registry(reg: dict[str, list[int]]) -> None:
    p = registry_path()
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(reg))
    tmp.replace(p)


def chaos_path(service: str) -> Path:
    d = data_dir() / "chaos"
    d.mkdir(exist_ok=True)
    return d / f"{service}.json"


def config_path(service: str) -> Path:
    d = data_dir() / "config"
    d.mkdir(exist_ok=True)
    return d / f"{service}.json"


def log_path(service: str, port: int) -> Path:
    d = data_dir() / "logs"
    d.mkdir(exist_ok=True)
    return d / f"{service}-{port}.log"
