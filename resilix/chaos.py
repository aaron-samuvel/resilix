"""Fault injection for evaluation and game days. Six fault types, each on a chosen service:

  crash            the process exits                                    (fix: restart)
  latency          +600 ms per request in the process                   (fix: restart)
  error_burst      60 % of requests raise (corrupted in-memory state)   (fix: restart)
  memory_leak      ~4 MB leaked per request, latency grows with it      (fix: clear cache / restart)
  dependency_down  the service's external dependency refuses calls      (fix: circuit break; restart does NOT help)
  bad_config       a config version with pool_size=0 is rolled out      (fix: config rollback; restart does NOT help)

The ground truth lives here only; detection, localisation and diagnosis never read it.
"""

from __future__ import annotations

import json
import time

from . import configstore
from .demo import topology as T
from .supervisor import Supervisor

FAULTS = {
    "crash": {"services": list(T.SERVICES)},
    "latency": {"services": list(T.SERVICES)},
    "error_burst": {"services": list(T.SERVICES)},
    "memory_leak": {"services": list(T.SERVICES)},
    "dependency_down": {"services": [s for s, v in T.SERVICES.items() if v["external"]]},
    "bad_config": {"services": list(T.SERVICES)},
}


class ChaosError(ValueError):
    pass


class Chaos:
    def __init__(self, sup: Supervisor):
        self.sup = sup
        self.active: list[dict] = []

    def inject(self, fault: str, service: str, params: dict | None = None) -> dict:
        if fault not in FAULTS:
            raise ChaosError(f"unknown fault {fault!r}; one of {sorted(FAULTS)}")
        if service not in FAULTS[fault]["services"]:
            raise ChaosError(f"{fault} cannot target {service!r}; allowed: {FAULTS[fault]['services']}")
        p = dict(params or {})
        if fault == "crash":
            res = self.sup.admin(service, "/admin/crash")
        elif fault == "latency":
            res = self.sup.admin(service, "/admin/fault", {"type": "latency", "ms": float(p.get("ms", 600))})
        elif fault == "error_burst":
            res = self.sup.admin(service, "/admin/fault", {"type": "error", "rate": float(p.get("rate", 0.6))})
        elif fault == "memory_leak":
            res = self.sup.admin(service, "/admin/fault", {"type": "leak", "mb_per_req": float(p.get("mb_per_req", 4))})
        elif fault == "dependency_down":
            T.chaos_path(service).write_text(json.dumps({"external_down": True}))
            res = {"external": T.SERVICES[service]["external"], "down": True}
        else:  # bad_config
            cur = (configstore.current(service) or {}).get("config") or dict(T.DEFAULT_CONFIG)
            bad = {**cur, "pool_size": int(p.get("pool_size", 0))}
            ver = configstore.write(service, bad, source="deploy (chaos: bad_config)")
            res = {"config_version": ver}
        f = {"fault": fault, "service": service, "params": p, "injected_at": time.time(), "result": res}
        self.active.append(f)
        return f

    def clear(self) -> dict:
        """Undo every fault and every remediation side effect, back to a clean single-replica system."""
        done = []
        for s in T.SERVICES:
            cp = T.chaos_path(s)
            if cp.exists():
                cp.unlink()
                done.append(f"{s}: external dependency restored")
            cur = configstore.current(s) or {}
            if not cur.get("good"):
                configstore.write(s, dict(T.DEFAULT_CONFIG), source="chaos clear: restore default", good=True)
                done.append(f"{s}: config restored")
            while len(self.sup.ports(s)) > 1:
                self.sup.scale(s, -1)
                done.append(f"{s}: scaled back to 1")
            dead = [i.port for i in self.sup.instances[s] if not i.alive]
            for p in dead:
                self.sup.restart(s, p)
                done.append(f"{s}:{p} restarted")
            self.sup.admin(s, "/admin/fault", method="DELETE")
            self.sup.admin(s, "/admin/reload")
            self.sup.admin(s, "/admin/throttle", {"rps": None})
            for dep in T.SERVICES[s]["deps"] + ([T.SERVICES[s]["external"]] if T.SERVICES[s]["external"] else []):
                self.sup.admin(s, "/admin/breaker", {"dependency": dep, "open": False})
        cleared = self.active
        self.active = []
        return {"cleared_faults": cleared, "steps": done}
