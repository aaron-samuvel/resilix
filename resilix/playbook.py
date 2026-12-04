"""The SAFE remediation playbook. Only these actions exist; each validates its parameters against the
known topology and calls the supervisor / service admin API. There is no shell or arbitrary command path.
Reversible actions return an undo step that the engine runs automatically when verification fails."""

from __future__ import annotations

from dataclasses import dataclass, field

from . import configstore
from .demo import topology as T
from .supervisor import Supervisor

ACTIONS: dict[str, dict] = {
    "restart": {
        "reversible": False,
        "desc": "restart the service's processes: fixes crashed or hung processes and corrupted in-memory state",
    },
    "rollback_config": {
        "reversible": True,
        "desc": "restore the newest known-good config version: fixes a bad config change/deploy",
    },
    "scale": {"reversible": True, "desc": "add one replica (max 3): helps overload of a single instance"},
    "circuit_break": {
        "reversible": True,
        "desc": "open the circuit breaker towards one dependency (degraded fallback): isolates a failing dependency",
        "params": "dependency",
    },
    "clear_cache": {
        "reversible": False,
        "desc": "drop the service's in-memory cache: fixes cache bloat / memory leaks",
    },
    "throttle": {
        "reversible": True,
        "desc": "rate-limit incoming requests (token bucket): protects an overloaded service",
        "params": "rps",
    },
}


class ActionError(ValueError):
    pass


@dataclass
class Outcome:
    action: str
    service: str
    params: dict
    ok: bool
    detail: dict = field(default_factory=dict)
    undo: tuple | None = None  # (action-like name, params) executed by undo()


def allowed_dependencies(service: str) -> list[str]:
    sp = T.SERVICES[service]
    return sp["deps"] + ([sp["external"]] if sp["external"] else [])


def validate(action: str, service: str, params: dict | None) -> dict:
    if action not in ACTIONS:
        raise ActionError(f"unknown action {action!r}; allowed: {sorted(ACTIONS)}")
    if service not in T.SERVICES:
        raise ActionError(f"unknown service {service!r}")
    params = dict(params or {})
    if action == "circuit_break":
        deps = allowed_dependencies(service)
        dep = params.get("dependency") or (T.SERVICES[service]["external"] or (deps[0] if deps else None))
        if dep not in deps:
            raise ActionError(f"{service} has no dependency {dep!r} (allowed: {deps})")
        params = {"dependency": dep}
    elif action == "throttle":
        rps = float(params.get("rps", 5))
        if not 0.5 <= rps <= 1000:
            raise ActionError("throttle rps must be within 0.5..1000")
        params = {"rps": rps}
    else:
        params = {}
    return params


def execute(sup: Supervisor, action: str, service: str, params: dict | None = None) -> Outcome:
    p = validate(action, service, params)
    if action == "restart":
        res = sup.restart(service)
        return Outcome(action, service, p, all(res.values()), {"restarted": res})
    if action == "rollback_config":
        cur = configstore.current(service) or {}
        ver = configstore.rollback(service)
        if ver is None:
            return Outcome(action, service, p, False, {"error": "no known-good version to roll back to"})
        sup.admin(service, "/admin/reload")
        return Outcome(
            action,
            service,
            p,
            True,
            {"from_version": cur.get("version"), "to_version": ver},
            undo=("restore_config", {"config": cur.get("config"), "version": cur.get("version")}),
        )
    if action == "scale":
        before = sup.ports(service)
        ports = sup.scale(service, +1)
        ok = len(ports) > len(before)
        return Outcome(action, service, p, ok, {"replicas": ports}, undo=("scale_down", {}) if ok else None)
    if action == "circuit_break":
        res = sup.admin(service, "/admin/breaker", {"dependency": p["dependency"], "open": True})
        ok = all("error" not in r for r in res.values())
        return Outcome(action, service, p, ok, {"result": res}, undo=("close_breaker", p))
    if action == "clear_cache":
        res = sup.admin(service, "/admin/cache/clear")
        return Outcome(action, service, p, all("error" not in r for r in res.values()), {"result": res})
    if action == "throttle":
        res = sup.admin(service, "/admin/throttle", {"rps": p["rps"]})
        return Outcome(
            action, service, p, all("error" not in r for r in res.values()), {"result": res}, undo=("unthrottle", {})
        )
    raise ActionError(action)  # unreachable


def undo(sup: Supervisor, o: Outcome) -> dict:
    if not o.undo:
        return {"undone": False, "reason": "not reversible"}
    kind, p = o.undo
    if kind == "restore_config":
        configstore.write(o.service, p["config"], source=f"undo rollback (restore v{p['version']})")
        sup.admin(o.service, "/admin/reload")
    elif kind == "scale_down":
        sup.scale(o.service, -1)
    elif kind == "close_breaker":
        sup.admin(o.service, "/admin/breaker", {"dependency": p["dependency"], "open": False})
    elif kind == "unthrottle":
        sup.admin(o.service, "/admin/throttle", {"rps": None})
    return {"undone": True, "step": kind}


def catalogue(service: str | None = None) -> list[dict]:
    out = []
    for name, a in ACTIONS.items():
        d = {"action": name, "description": a["desc"], "reversible": a["reversible"]}
        if service and name == "circuit_break":
            d["dependencies"] = allowed_dependencies(service)
        out.append(d)
    return out
