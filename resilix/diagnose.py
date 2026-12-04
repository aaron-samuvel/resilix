"""Diagnosis: turn evidence into an ordered list of candidate remediations.

* RuleDiagnoser: Kubernetes-style policy from metrics and change events (liveness -> restart, recent
  unverified config change -> rollback, memory growth -> clear cache, errors/latency -> restart, ...).
  It does not read log text.
* LLMDiagnoser: a small local LLM (Ollama) reads the evidence for the localised service *plus* its error
  log lines and classifies the fault into one of six classes, with an explanation. A fixed, reviewed table
  maps the class to playbook actions, so the model never names a command. Localisation stays deterministic
  (trace graph). Invalid, slow or unparsable answers fall back to the rules, whose candidates are always
  appended as fallbacks.
"""

from __future__ import annotations

import json
import logging
import time

import httpx

from . import configstore, playbook
from .demo import topology as T

log = logging.getLogger("resilix.diagnose")
RECENT_CONFIG_S = 300


def evidence(snaps: dict, anomalies: dict, ranking: list[dict], baselines: dict | None = None) -> dict:
    top = [r["service"] for r in ranking[:3]]
    now = time.time()
    services = {}
    for s in top:
        x = snaps[s]
        ch = configstore.last_change(s)
        services[s] = {
            "localiser_score": next(r["score"] for r in ranking if r["service"] == s),
            "localiser_evidence": next(r["evidence"] for r in ranking if r["service"] == s),
            "anomalous_signals": sorted(anomalies.get(s, {})),
            "health": f"{x['instances_up']}/{x['instances']} instances up",
            "error_rate": x["error_rate"],
            "self_error_rate": x["self_error_rate"],
            "p95_ms": x["p95_ms"],
            "rss_mb": x["rss_mb"],
            "baseline": {
                k: v for k, v in (baselines or {}).get(s, {}).items() if k in ("p95_ms", "rss_mb", "error_rate")
            },
            "error_log_templates": list(x.get("error_templates", {}))[:4],
            "last_config_change": None
            if not ch
            else {
                "version": ch["version"],
                "seconds_ago": round(now - ch["ts"], 1),
                "verified_good": ch["good"],
            },
            "dependencies": playbook.allowed_dependencies(s),
        }
    return {"suspects": top, "services": services}


class RuleDiagnoser:
    name = "rules"

    def candidates(self, ev: dict) -> list[dict]:
        s = ev["suspects"][0]
        e = ev["services"][s]
        sig = set(e["anomalous_signals"])
        ch = e["last_config_change"]
        recent_change = bool(ch and not ch["verified_good"] and ch["seconds_ago"] < RECENT_CONFIG_S)
        ext = T.SERVICES[s]["external"]
        c: list[tuple[str, dict, str]] = []
        if "probe_down" in sig or e["health"].split("/")[0] == "0":
            c += [("restart", {}, "rule: health probe failing -> restart (liveness policy)")]
        elif recent_change and (e["self_error_rate"] >= 0.05 or "error_rate" in sig):
            why = "rule: errors started after an unverified config change"
            c += [("rollback_config", {}, why + " -> roll back"), ("restart", {}, why + "; rollback failed -> restart")]
        elif sig & {"rss_growth", "rss_mb"}:
            c += [
                ("clear_cache", {}, "rule: memory growth -> clear cache"),
                ("restart", {}, "rule: memory still high -> restart"),
            ]
        elif e["self_error_rate"] >= 0.05 or sig & {"error_rate", "log_error_rate", "new_log_template"}:
            c += [("restart", {}, "rule: errors originate in this service -> restart to reset in-process state")]
            if ext:
                c += [
                    ("circuit_break", {"dependency": ext}, f"rule: errors persist -> isolate external dependency {ext}")
                ]
            c += [("rollback_config", {}, "rule: errors persist -> roll back to the last known-good config")]
        elif "p95_ms" in sig or any("exclusive p95" in x for x in e["localiser_evidence"]):
            c += [
                ("restart", {}, "rule: time is spent inside this service -> restart"),
                ("scale", {}, "rule: still slow -> add a replica"),
            ]
        else:
            c += [("restart", {}, "rule: anomalous with no specific signature -> restart")]
        return [{"service": s, "action": a, "params": p, "why": why} for a, p, why in c]

    @staticmethod
    def confident(ev: dict) -> bool:
        """Known signatures (process down, fresh unverified config change, memory growth) are handled with high
        confidence; generic errors / latency are ambiguous (restart? dependency? config?)."""
        e = ev["services"][ev["suspects"][0]]
        sig = set(e["anomalous_signals"])
        ch = e["last_config_change"]
        recent = bool(ch and not ch["verified_good"] and ch["seconds_ago"] < RECENT_CONFIG_S)
        return "probe_down" in sig or e["health"].split("/")[0] == "0" or recent or bool(sig & {"rss_growth", "rss_mb"})

    async def diagnose(self, ev: dict) -> dict:
        c = self.candidates(ev)
        return {
            "diagnoser": "rules",
            "rule_confidence": "high" if self.confident(ev) else "low",
            "service": c[0]["service"],
            "root_cause": f"{c[0]['service']}: " + "; ".join(ev["services"][c[0]["service"]]["localiser_evidence"]),
            "explanation": c[0]["why"],
            "candidates": c,
            "llm": None,
        }


SYSTEM = """You are an SRE assistant. Classify the incident of ONE microservice into exactly one fault class.
Fault classes:
- process_down: the health probe is FAILING / the process is not running
- bad_config: errors began right after a config change that is NOT yet verified, or logs mention a config error
- memory_leak: memory is ANOMALOUS and growing
- dependency_unreachable: error logs say an upstream/external dependency is unreachable or refusing connections
- corrupted_state: unhandled exceptions inside the service itself (e.g. corrupted in-memory state)
- slow_process: latency is ANOMALOUS but there are no errors and memory is normal
Reply with JSON only: {"fault_class": "<one class>", "dependency": "<dependency name if dependency_unreachable, \
else empty>", "explanation": "<two sentences citing the evidence>"}"""

# The LLM only classifies; this fixed, reviewed mapping turns a class into playbook actions.
CLASS_ACTIONS: dict[str, list[str]] = {
    "process_down": ["restart"],
    "bad_config": ["rollback_config", "restart"],
    "memory_leak": ["clear_cache", "restart"],
    "dependency_unreachable": ["circuit_break", "restart"],
    "corrupted_state": ["restart", "rollback_config"],
    "slow_process": ["restart", "scale"],
}


def prompt(ev: dict) -> str:
    s = ev["suspects"][0]
    e = ev["services"][s]
    sig = set(e["anomalous_signals"])
    ch = e["last_config_change"]
    change = (
        "none recorded"
        if not ch
        else f"{ch['seconds_ago']:.0f} s ago, " + ("verified good" if ch["verified_good"] else "NOT verified")
    )
    logs = "\n".join(f"  - {t}" for t in e["error_log_templates"]) or "  (none)"
    probe = "FAILING" if "probe_down" in sig or e["health"].startswith("0/") else "passing"
    return (
        f"Service: {s}\n"
        f"Health probe: {probe} ({e['health']})\n"
        f"Error rate: {e['error_rate']:.0%} (self-originated {e['self_error_rate']:.0%})\n"
        f"Latency: {'ANOMALOUS' if 'p95_ms' in sig else 'normal'} (p95 {e['p95_ms']} ms)\n"
        f"Memory: {'ANOMALOUS, growing' if sig & {'rss_mb', 'rss_growth'} else 'normal'} ({e['rss_mb']} MB)\n"
        f"Error log lines:\n{logs}\n"
        f"Last config change: {change}\n"
        f"Dependencies: {', '.join(e['dependencies']) or 'none'}"
    )


class LLMDiagnoser:
    """hybrid=True: ask the LLM only when the rules are not confident (saves 5-15 s of CPU inference on
    incidents with a known signature)."""

    name = "llm"

    def __init__(self, base_url: str, model: str, timeout_s: float = 40.0, hybrid: bool = False, transport=None):
        self.base_url, self.model, self.timeout, self.hybrid = base_url.rstrip("/"), model, timeout_s, hybrid
        self.transport = transport  # tests inject an httpx.MockTransport
        self.rules = RuleDiagnoser()
        self.calls = {"ok": 0, "invalid": 0, "error": 0}

    async def ask(self, ev: dict) -> tuple[dict | None, dict]:
        svc = ev["suspects"][0]
        t = time.time()
        meta = {"model": self.model, "ms": None, "valid": False, "raw": None, "error": None}
        try:
            async with httpx.AsyncClient(timeout=self.timeout, transport=self.transport) as c:
                r = await c.post(
                    f"{self.base_url}/api/chat",
                    json={
                        "model": self.model,
                        "stream": False,
                        "format": "json",
                        "keep_alive": "30m",
                        "options": {"temperature": 0, "num_predict": 120},
                        "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt(ev)}],
                    },
                )
                r.raise_for_status()
                raw = r.json()["message"]["content"]
        except (httpx.HTTPError, KeyError, ValueError) as ex:
            meta.update(ms=round((time.time() - t) * 1000), error=f"{type(ex).__name__}: {str(ex)[:120]}")
            self.calls["error"] += 1
            return None, meta
        meta.update(ms=round((time.time() - t) * 1000), raw=raw[:600])
        try:
            d = json.loads(raw)
            fc = d.get("fault_class")
            if fc not in CLASS_ACTIONS:
                raise ValueError(f"fault_class {fc!r} is not one of {sorted(CLASS_ACTIONS)}")
            plan = []
            for act in CLASS_ACTIONS[fc]:
                params = {}
                if act == "circuit_break":
                    dep = str(d.get("dependency") or "").strip()
                    deps = playbook.allowed_dependencies(svc)
                    params = {"dependency": dep if dep in deps else T.SERVICES[svc]["external"] or deps[0]}
                plan.append((act, playbook.validate(act, svc, params)))
        except (ValueError, TypeError, AttributeError, IndexError, playbook.ActionError) as ex:
            meta["error"] = f"invalid answer: {ex}"
            self.calls["invalid"] += 1
            return None, meta
        meta["valid"] = True
        self.calls["ok"] += 1
        return {
            "service": svc,
            "fault_class": fc,
            "plan": plan,
            "explanation": str(d.get("explanation", ""))[:600],
        }, meta

    async def diagnose(self, ev: dict) -> dict:
        base = await self.rules.diagnose(ev)
        if self.hybrid and base["rule_confidence"] == "high":
            base["diagnoser"] = "hybrid: rules (known signature, LLM not needed)"
            return base
        ans, meta = await self.ask(ev)
        if not ans:
            base.update(diagnoser=("hybrid: " if self.hybrid else "") + "llm failed -> rules fallback", llm=meta)
            return base
        first = [
            {"service": ans["service"], "action": a, "params": p, "why": f"llm: {ans['fault_class']}"}
            for a, p in ans["plan"]
        ]
        seen = {(c["service"], c["action"]) for c in first}
        rest = [c for c in base["candidates"] if (c["service"], c["action"]) not in seen]
        return {
            "diagnoser": ("hybrid: " if self.hybrid else "") + "llm",
            "rule_confidence": base["rule_confidence"],
            "service": ans["service"],
            "fault_class": ans["fault_class"],
            "root_cause": f"{ans['service']}: {ans['fault_class']}",
            "explanation": ans["explanation"],
            "candidates": first + rest,
            "llm": meta,
        }
