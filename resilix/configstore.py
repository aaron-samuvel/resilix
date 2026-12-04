"""Versioned service configuration with known-good tracking, so a bad config can be rolled back.

Every write gets a new version and is appended to history/<service>.jsonl. The control plane marks the
active version as known-good after the service has been healthy for a while. Rollback restores the
newest known-good version that differs from the current one.
"""

from __future__ import annotations

import json
import time

from .demo import topology as T


def _hist(service: str):
    d = T.data_dir() / "config" / "history"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{service}.jsonl"


def history(service: str) -> list[dict]:
    p = _hist(service)
    if not p.exists():
        return []
    return [json.loads(x) for x in p.read_text().splitlines() if x.strip()]


def current(service: str) -> dict | None:
    try:
        return json.loads(T.config_path(service).read_text())
    except (OSError, ValueError):
        return None


def write(service: str, config: dict, source: str, good: bool = False) -> int:
    cur = current(service)
    ver = (cur or {}).get("version", 0) + 1
    doc = {"version": ver, "config": config, "ts": time.time(), "source": source, "good": good}
    p = T.config_path(service)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc))
    tmp.replace(p)
    with _hist(service).open("a") as f:
        f.write(json.dumps(doc) + "\n")
    return ver


def mark_good(
    service: str, healthy_since: float | None = None, min_age_s: float = 0.0, loaded_version: int | None = None
) -> bool:
    """Mark the current version known-good. With healthy_since/min_age_s, only if the service has been healthy for
    min_age_s *under this version* (health that started before the version was written does not count), and,
    if loaded_version is given, only if the service actually runs this version."""
    cur = current(service)
    if not cur or cur.get("good"):
        return False
    if loaded_version is not None and loaded_version != cur["version"]:
        return False
    if healthy_since is not None and time.time() - max(healthy_since, cur["ts"]) < min_age_s:
        return False
    cur["good"] = True
    p = T.config_path(service)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(cur))
    tmp.replace(p)
    with _hist(service).open("a") as f:
        f.write(json.dumps({**cur, "marked_good_at": time.time()}) + "\n")
    return True


def last_change(service: str) -> dict | None:
    cur = current(service)
    return (
        None if not cur else {"version": cur["version"], "ts": cur["ts"], "source": cur["source"], "good": cur["good"]}
    )


def rollback_target(service: str) -> dict | None:
    cur = current(service) or {}
    good = [h for h in history(service) if h.get("good") and h["config"] != cur.get("config")]
    return good[-1] if good else None


def rollback(service: str) -> int | None:
    tgt = rollback_target(service)
    if not tgt:
        return None
    return write(service, tgt["config"], source=f"rollback to v{tgt['version']}", good=True)


def init_defaults(force: bool = False) -> None:
    for s in T.SERVICES:
        if force or current(s) is None:
            write(s, dict(T.DEFAULT_CONFIG), source="initial", good=True)
