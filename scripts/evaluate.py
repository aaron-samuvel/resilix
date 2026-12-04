"""Fault-injection evaluation: many trials per fault type, comparing healing strategies.

For every strategy a fresh Resilix control plane (and demo system) is started. It first runs a quiet period
with no faults (false alarms), then the same seeded sequence of injected faults. Each trial: wait for a steady
system, inject, follow the incident until it is final (or the timeout), record detection / localisation /
remediation and the user-facing failed requests (from the load generator), then clear the fault.

    python scripts/evaluate.py --trials 6 --strategies none,rules,llm,hybrid
Writes results/trials.csv (resumable), results/quiet.csv, results/summary.json.
"""

from __future__ import annotations

import argparse
import csv
import os
import random
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from resilix.chaos import FAULTS  # noqa: E402

RESULTS = ROOT / "results"
STRATEGIES = {
    "none": {"MODE": "off", "DIAGNOSER": "rules"},
    "rules": {"MODE": "auto", "DIAGNOSER": "rules"},
    "llm": {"MODE": "auto", "DIAGNOSER": "llm"},
    "hybrid": {"MODE": "auto", "DIAGNOSER": "hybrid"},
}
EXPECTED = {  # actions that actually remove each fault (ground truth of the chaos module)
    "crash": {"restart"},
    "latency": {"restart"},
    "error_burst": {"restart"},
    "memory_leak": {"clear_cache", "restart"},
    "dependency_down": {"circuit_break"},
    "bad_config": {"rollback_config"},
}
FIELDS = [
    "strategy", "trial", "fault", "service", "injected_at", "detected", "mttd_s", "top1", "top3", "localised_as",
    "status", "recovered", "mttr_s", "n_actions", "actions", "first_action_correct", "diagnoser", "llm_ms",
    "llm_valid", "user_requests", "user_failed", "incident", "explanation",
]  # fmt: skip


def plan(trials: int, seed: int) -> list[tuple[str, str]]:
    rng = random.Random(seed)
    out = []
    for f, spec in FAULTS.items():
        svcs = spec["services"]
        targets = [svcs[i % len(svcs)] for i in range(trials)]
        rng.shuffle(targets)
        out += [(f, s) for s in targets]
    rng.shuffle(out)
    return out


class Plane:
    def __init__(self, strategy: str, port: int, tmp: Path, name: str | None = None):
        self.port, self.base = port, f"http://127.0.0.1:{port}"
        name = name or strategy
        data = tmp / name
        shutil.rmtree(data, ignore_errors=True)
        env = {
            **os.environ,
            "PORT": str(port),
            "RESILIX_DEMO_BASE_PORT": str(port),
            "RESILIX_DATA_DIR": str(data),
            "LOADGEN_RPS": "8",
            "API_KEYS": "",
            "COOLDOWN_S": "5",
            # the hourly budget is a production guardrail; trials run back to back, so lift it here
            "MAX_ACTIONS_PER_HOUR": "100000",
            "LOG_FORMAT": "json",
            **STRATEGIES[strategy],
        }
        self.log = open(tmp / f"{name}.log", "w")  # noqa: SIM115
        self.p = subprocess.Popen(
            [sys.executable, "-m", "resilix.app"], cwd=ROOT, env=env, stdout=self.log, stderr=self.log
        )
        self.c = httpx.Client(base_url=self.base, timeout=30)
        for _ in range(120):
            try:
                if self.c.get("/health").json().get("warmed_up"):
                    break
            except (httpx.HTTPError, ValueError):
                pass
            time.sleep(1)
        else:
            raise SystemExit(f"{strategy}: control plane did not start; see {tmp}/{name}.log")

    def stop(self):
        self.p.send_signal(signal.SIGTERM)
        try:
            self.p.wait(30)
        except subprocess.TimeoutExpired:
            self.p.kill()

    def steady(self, timeout=90) -> bool:
        t, streak = time.time(), 0
        while time.time() - t < timeout:
            st = self.c.get("/api/status").json()
            ok = not st["active_incident"] and all(
                v["probe_ok"] and not v["anomalies"] for v in st["services"].values()
            )
            streak = streak + 1 if ok else 0
            if streak >= 4:
                return True
            time.sleep(1)
        return False

    def incidents_since(self, t0: float) -> list[dict]:
        return [
            i for i in self.c.get("/api/incidents", params={"limit": 20}).json()["incidents"] if i["opened_at"] >= t0
        ]

    def user(self, a: float, b: float) -> dict:
        lg = self.port + 9
        return httpx.get(f"http://127.0.0.1:{lg}/stats", params={"since": a, "until": b}, timeout=10).json()


def quiet(pl: Plane, strategy: str, seconds: float) -> dict:
    pl.steady()
    t0 = time.time()
    time.sleep(seconds)
    inc = pl.incidents_since(t0)
    return {"strategy": strategy, "quiet_s": round(time.time() - t0, 1), "false_alarms": len(inc),
            "incidents": ";".join(i["id"] for i in inc)}  # fmt: skip


def trial(pl: Plane, strategy: str, k: int, fault: str, svc: str, timeout: float) -> dict:
    pl.steady()
    time.sleep(2)
    t0 = time.time()
    pl.c.post("/api/chaos/inject", json={"fault": fault, "service": svc}).raise_for_status()
    inc = None
    while time.time() - t0 < timeout:
        new = pl.incidents_since(t0)
        if new:
            inc = new[-1]
            if inc["status"] in ("resolved", "escalated", "recovered", "closed", "rejected"):
                break
        time.sleep(0.5)
    t_end = time.time()
    row = {"strategy": strategy, "trial": k, "fault": fault, "service": svc, "injected_at": round(t0, 3)}
    if not inc:
        row.update(detected=False, status="undetected", recovered=False)
    else:
        rank = [r["service"] for r in inc["ranking"]]
        d = inc.get("diagnosis") or {}
        acts = inc.get("actions") or []
        llm = d.get("llm") or {}
        rec = inc["status"] == "resolved" or inc["status"] == "recovered"
        row.update(
            detected=True,
            mttd_s=round(inc["opened_at"] - t0, 2),
            top1=rank[:1] == [svc],
            top3=svc in rank[:3],
            localised_as=rank[0] if rank else "",
            status=inc["status"],
            recovered=rec,
            mttr_s=round(inc["resolved_at"] - t0, 2) if rec else "",
            n_actions=len(acts),
            actions=" > ".join(f"{a['action']}({a['service']}){'✓' if a.get('verified') else '✗'}" for a in acts),
            first_action_correct=bool(acts) and acts[0]["action"] in EXPECTED[fault] and acts[0]["service"] == svc,
            diagnoser=d.get("diagnoser", ""),
            llm_ms=llm.get("ms", ""),
            llm_valid=llm.get("valid", ""),
            incident=inc["id"],
            explanation=(d.get("explanation") or "")[:300],
        )
    time.sleep(3.5)  # let in-flight user requests of the trial finish before counting
    u = pl.user(t0, min(t_end, time.time() - 3))
    row.update(user_requests=u["requests"], user_failed=u["failed"])
    pl.c.post("/api/chaos/clear")
    return row


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--trials", type=int, default=6, help="trials per fault type")
    ap.add_argument("--strategies", default="none,rules,llm,hybrid")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--port", type=int, default=7400)
    ap.add_argument("--quiet-s", type=float, default=120)
    ap.add_argument("--timeout", type=float, default=60)
    ap.add_argument("--fresh", action="store_true", help="discard previous trials.csv")
    ap.add_argument(
        "--shard",
        default="0/1",
        help="I/N: run only trials k with k %% N == I (own control plane; "
        "shards can run in parallel on different --port values; shard 0 also does the quiet period)",
    )
    a = ap.parse_args()
    RESULTS.mkdir(exist_ok=True)
    tpath, qpath = RESULTS / "trials.csv", RESULTS / "quiet.csv"
    if a.fresh:
        for p in (tpath, qpath):
            p.unlink(missing_ok=True)
    done = set()
    if tpath.exists():
        with tpath.open() as f:
            done = {(r["strategy"], int(r["trial"])) for r in csv.DictReader(f)}
    seq = plan(a.trials, a.seed)
    tmp = Path("/tmp/resilix_eval")
    tmp.mkdir(exist_ok=True)
    si, sn = (int(x) for x in a.shard.split("/"))
    for strategy in a.strategies.split(","):
        todo = [(k, f, s) for k, (f, s) in enumerate(seq) if (strategy, k) not in done and k % sn == si]
        if not todo:
            continue
        print(f"== {strategy}: {len(todo)} trials", flush=True)
        pl = Plane(strategy, a.port, tmp, f"{strategy}-s{si}" if sn > 1 else strategy)
        try:
            full = len(seq) // sn + (len(seq) % sn > 0)
            if a.quiet_s > 0 and si == 0 and len(todo) == full:  # fresh strategy run: measure false alarms first
                q = quiet(pl, strategy, a.quiet_s)
                new = not qpath.exists()
                with qpath.open("a", newline="") as f:
                    w = csv.DictWriter(f, fieldnames=list(q))
                    if new:
                        w.writeheader()
                    w.writerow(q)
                print("quiet", q, flush=True)
            for k, f_, s in todo:
                row = trial(pl, strategy, k, f_, s, a.timeout)
                new = not tpath.exists()
                with tpath.open("a", newline="") as fh:
                    w = csv.DictWriter(fh, fieldnames=FIELDS)
                    if new:
                        w.writeheader()
                    w.writerow({k2: row.get(k2, "") for k2 in FIELDS})
                print(
                    strategy,
                    k,
                    f_,
                    s,
                    row.get("status"),
                    row.get("mttd_s"),
                    row.get("mttr_s"),
                    row.get("actions", ""),
                    flush=True,
                )
        finally:
            pl.stop()


if __name__ == "__main__":
    main()
