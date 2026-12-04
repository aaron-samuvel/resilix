"""The control loop (MAPE-K): Monitor -> Analyse (detect, localise) -> Plan (diagnose) -> Execute
(safe playbook) -> verify, with automatic undo, cooldowns, an action budget and approval/dry-run modes."""

from __future__ import annotations

import asyncio
import collections
import logging
import time
import uuid

from . import configstore, playbook
from .collector import Collector
from .config import Settings
from .detect import Detector
from .diagnose import LLMDiagnoser, RuleDiagnoser, evidence
from .localize import rank
from .store import Audit, Store
from .supervisor import Supervisor

log = logging.getLogger("resilix.engine")
FINAL = ("resolved", "escalated", "recovered", "closed", "rejected", "proposed_recovered")


class Engine:
    def __init__(self, s: Settings, sup: Supervisor, store: Store, audit: Audit):
        self.s, self.sup, self.store, self.audit = s, sup, store, audit
        self.mode = s.mode
        self.collector = Collector(window_s=s.window_s)
        self.detector = Detector(
            list(sup.instances), z_threshold=s.z_threshold, consecutive=s.consecutive, warmup=s.warmup_ticks
        )
        self.rules = RuleDiagnoser()
        self.llm = (
            LLMDiagnoser(s.llm_base_url, s.llm_model, s.llm_timeout_s, hybrid=s.diagnoser == "hybrid")
            if s.diagnoser in ("llm", "hybrid")
            else None
        )
        self.snaps: dict = {}
        self.anoms: dict = {}
        self.clean_streak: collections.Counter = collections.Counter()
        self.tick_no = 0
        self.active: dict | None = None
        self.last_resolved = 0.0
        self.cooldowns: dict[tuple, float] = {}
        self.approvals: dict[str, asyncio.Event] = {}
        self.decisions: dict[str, str] = {}
        self.task: asyncio.Task | None = None
        self.handler: asyncio.Task | None = None
        self.counters = collections.Counter()
        self.action_counts = collections.Counter()
        self.durations: list[float] = []
        self.tick_event = asyncio.Event()
        self.stopping = False

    # ------------------------------------------------------------------ loop
    async def run(self):
        while not self.stopping:
            t = time.time()
            try:
                await self.tick()
            except Exception:  # noqa: BLE001 - the loop must survive any single bad tick
                log.exception("tick failed")
            await asyncio.sleep(max(0.05, self.s.poll_s - (time.time() - t)))

    async def tick(self):
        self.snaps = await self.collector.tick()
        learn = self.active is None and time.time() - self.last_resolved > 2 * self.s.window_s
        self.anoms = self.detector.update(self.snaps, learn=learn)
        self.tick_no += 1
        for svc, snap in self.snaps.items():
            d = self.detector.d[svc]
            clean = snap["probe_ok"] and not any(d.streak.values()) and svc not in self.anoms
            self.clean_streak[svc] = self.clean_streak[svc] + 1 if clean else 0
            if clean and self.clean_streak[svc] >= 3:
                self.collector.learn_templates(svc, snap)
            if clean and self.clean_streak[svc] * self.s.poll_s >= self.s.good_config_after_s:
                since = time.time() - self.clean_streak[svc] * self.s.poll_s
                if configstore.mark_good(svc, since, self.s.good_config_after_s, snap.get("config_version")):
                    self.audit.write("config_marked_good", service=svc, version=snap.get("config_version"))
        self.tick_event.set()
        self.tick_event = asyncio.Event()
        if self.anoms and self.active is None and time.time() - self.last_resolved > self.s.regroup_s:
            self.open_incident()
        elif self.active and self.anoms:
            for s, a in self.anoms.items():
                self.active["signals_seen"].setdefault(s, [])
                for k in a:
                    if k not in self.active["signals_seen"][s]:
                        self.active["signals_seen"][s].append(k)

    def all_clean(self, ticks: int) -> bool:
        return all(self.clean_streak[s] >= ticks for s in self.snaps)

    async def wait_ticks(self, n: int = 1):
        for _ in range(n):
            await self.tick_event.wait()

    # ------------------------------------------------------------------ incidents
    def _event(self, inc: dict, what: str, **kw):
        inc["timeline"].append({"t": round(time.time(), 3), "event": what, **kw})
        self.store.save(inc)

    def open_incident(self):
        now = time.time()
        inc = {
            "id": "inc-" + uuid.uuid4().hex[:8],
            "opened_at": now,
            "status": "open",
            "mode": self.mode,
            "diagnoser": self.s.diagnoser,
            "trigger": {s: sorted(a) for s, a in self.anoms.items()},
            "signals_seen": {s: sorted(a) for s, a in self.anoms.items()},
            "ranking": rank(self.snaps, self.anoms, self.detector.baselines())[:4],
            "diagnosis": None,
            "actions": [],
            "resolved_at": None,
            "duration_s": None,
            "timeline": [],
        }
        self.active = inc
        self.counters["incidents_opened"] += 1
        self._event(inc, "detected", trigger=inc["trigger"])
        self.audit.write(
            "incident_opened", incident=inc["id"], trigger=inc["trigger"], top=inc["ranking"][0]["service"]
        )
        log.warning("incident opened", extra={"fields": {"incident": inc["id"], "trigger": inc["trigger"]}})
        self.handler = asyncio.create_task(self.handle(inc))

    def _finish(self, inc: dict, status: str, **kw):
        inc["status"] = status
        inc["resolved_at"] = time.time()
        inc["duration_s"] = round(inc["resolved_at"] - inc["opened_at"], 2)
        self._event(inc, status, **kw)
        self.audit.write("incident_" + status, incident=inc["id"], duration_s=inc["duration_s"], **kw)
        self.counters["incidents_" + status] += 1
        if status in ("resolved", "recovered"):
            self.durations.append(inc["duration_s"])
        if self.active is inc:
            self.active = None
            self.last_resolved = time.time()
        log.info("incident " + status, extra={"fields": {"incident": inc["id"], "duration_s": inc["duration_s"]}})

    async def handle(self, inc: dict):
        try:
            await self._handle(inc)
        except asyncio.CancelledError:
            raise
        except Exception as ex:  # noqa: BLE001
            log.exception("incident handler failed")
            if inc["status"] not in FINAL:
                self._finish(inc, "escalated", reason=f"handler error: {type(ex).__name__}")

    async def _handle(self, inc: dict):
        await self.wait_ticks(1)  # let one more window of evidence arrive
        inc["ranking"] = rank(self.snaps, self.anoms or {}, self.detector.baselines())[:4]
        ev = evidence(self.snaps, self.anoms, inc["ranking"], self.detector.baselines())
        inc["status"] = "diagnosing"
        self._event(inc, "diagnosing", suspects=ev["suspects"])
        diag = await (self.llm or self.rules).diagnose(ev)
        if self.llm:
            if diag.get("llm"):
                self.counters["llm_" + ("ok" if diag["llm"]["valid"] else "fallback")] += 1
            else:
                self.counters["llm_skipped"] += 1
        inc["diagnosis"] = diag
        inc["evidence"] = ev
        self._event(inc, "diagnosed", diagnoser=diag["diagnoser"], service=diag["service"], first=diag["candidates"][0])
        self.audit.write(
            "diagnosis",
            incident=inc["id"],
            diagnoser=diag["diagnoser"],
            service=diag["service"],
            root_cause=diag["root_cause"],
            plan=[(c["service"], c["action"], c["params"]) for c in diag["candidates"]],
        )
        if self.mode == "off":
            inc["status"] = "observing"
            return await self._wait_recovery(inc, "recovered")
        if self.mode == "dry_run":
            inc["status"] = "proposed"
            self._event(inc, "proposed", plan=diag["candidates"][: self.s.max_actions_per_incident])
            return await self._wait_recovery(inc, "proposed_recovered")
        if self.mode == "approval":
            inc["status"] = "awaiting_approval"
            self._event(inc, "awaiting_approval", plan=diag["candidates"][: self.s.max_actions_per_incident])
            ev_ = self.approvals.setdefault(inc["id"], asyncio.Event())
            try:
                await asyncio.wait_for(ev_.wait(), self.s.approval_timeout_s)
            except TimeoutError:
                return self._finish(inc, "escalated", reason="approval timed out")
            if self.decisions.get(inc["id"]) != "approve":
                return self._finish(inc, "rejected", reason="operator rejected the plan")
        await self._remediate(inc, diag["candidates"])

    async def _wait_recovery(self, inc: dict, status: str):
        while self.active is inc:
            await self.wait_ticks(1)
            if self.all_clean(5):
                return self._finish(inc, status, reason="signals back to normal without any action")

    async def _remediate(self, inc: dict, cands: list[dict]):
        tried = 0
        for c in cands:
            if tried >= self.s.max_actions_per_incident:
                break
            key = (c["service"], c["action"])
            if time.time() - self.cooldowns.get(key, 0) < self.s.cooldown_s:
                self._event(inc, "skipped", action=c["action"], service=c["service"], reason="cooldown")
                continue
            if self.store.actions_since(time.time() - 3600) >= self.s.max_actions_per_hour:
                return self._finish(inc, "escalated", reason="hourly action budget exhausted")
            tried += 1
            inc["status"] = "remediating"
            rec = {"action": c["action"], "service": c["service"], "params": c["params"], "why": c.get("why")}
            rec["started_at"] = time.time()
            self._event(inc, "action_started", **{k: rec[k] for k in ("action", "service", "params")})
            self.audit.write(
                "action_started", incident=inc["id"], action=c["action"], service=c["service"], params=c["params"]
            )
            try:
                out = await asyncio.to_thread(playbook.execute, self.sup, c["action"], c["service"], c["params"])
            except playbook.ActionError as ex:
                rec.update(ok=False, error=str(ex), verified=False)
                inc["actions"].append(rec)
                self._event(inc, "action_invalid", error=str(ex))
                continue
            self.cooldowns[key] = time.time()
            self.action_counts[(c["action"], "executed")] += 1
            rec.update(ok=out.ok, detail=out.detail, finished_at=time.time())
            inc["status"] = "verifying"
            verified = await self._verify()
            rec["verified"] = verified
            rec["verified_at"] = time.time()
            self.store.log_action(inc["id"], c["service"], c["action"], "verified" if verified else "not_verified")
            self.action_counts[(c["action"], "verified" if verified else "failed")] += 1
            self.audit.write(
                "action_verified" if verified else "action_failed",
                incident=inc["id"],
                action=c["action"],
                service=c["service"],
            )
            if verified:
                inc["actions"].append(rec)
                return self._finish(inc, "resolved", by=f"{c['action']} {c['service']}")
            if out.undo:
                rec["undo"] = await asyncio.to_thread(playbook.undo, self.sup, out)
                self.action_counts[(c["action"], "rolled_back")] += 1
                self.audit.write("action_rolled_back", incident=inc["id"], action=c["action"], service=c["service"])
            inc["actions"].append(rec)
            self._event(inc, "action_not_verified", action=c["action"], undone=bool(out.undo))
        self._finish(inc, "escalated", reason=f"not recovered after {tried} action(s); human needed")

    async def _verify(self) -> bool:
        start = self.tick_no
        deadline = time.time() + self.s.verify_timeout_s
        fail_fast = time.time() + self.s.verify_fail_fast_s
        while time.time() < deadline:
            await self.wait_ticks(1)
            if self.tick_no - start >= self.s.verify_ticks and self.all_clean(self.s.verify_ticks):
                return True
            # a whole telemetry window after the action and still not one clean tick: the action did not help
            if time.time() > fail_fast and not self.all_clean(1) and self.anoms:
                return False
        return False

    # ------------------------------------------------------------------ operator API
    def decide(self, iid: str, decision: str, actor: str) -> bool:
        inc = self.active if self.active and self.active["id"] == iid else None
        if not inc or inc["status"] != "awaiting_approval":
            return False
        self.decisions[iid] = decision
        self.audit.write("approval_" + decision, actor=actor, incident=iid)
        self._event(inc, "operator_" + decision, actor=actor)
        self.approvals.setdefault(iid, asyncio.Event()).set()
        return True

    def close_active(self, reason: str, quiet_s: float | None = None):
        """Operator closed the incident (e.g. chaos clear). Residual errors still inside the telemetry
        window must not open a phantom incident, so detection stays quiet for one window + margin."""
        if self.active:
            if self.handler and not self.handler.done():
                self.handler.cancel()
            self._finish(self.active, "closed", reason=reason)
        q = self.s.window_s + 2 if quiet_s is None else quiet_s
        self.last_resolved = max(self.last_resolved, time.time() + q - self.s.regroup_s)
