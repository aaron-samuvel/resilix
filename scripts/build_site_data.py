"""Copy REAL measured results into site/ for GitHub Pages. No numbers are typed by hand.

1. --export strategy=path/to/resilix.db ... : export the recorded incidents of an evaluation run (joined
   with the ground truth in results/trials.csv) to results/incidents.jsonl
2. always: build site/data/results.json (summary, per-trial rows, live checks, replay incidents) and copy charts
"""

from __future__ import annotations

import argparse
import csv
import json
import shutil
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "results"
SITE = ROOT / "site"


def slim(doc: dict, truth: dict, strategy: str) -> dict:
    t0 = doc["opened_at"]
    inj = float(truth["injected_at"])
    ev = doc.get("evidence") or {"services": {}}
    d = doc.get("diagnosis") or {}
    llm = d.get("llm") or {}
    return {
        "id": doc["id"],
        "strategy": strategy,
        "fault": truth["fault"],
        "target": truth["service"],
        "status": doc["status"],
        "injected_to_detect_s": round(t0 - inj, 2),
        "duration_s": doc.get("duration_s"),
        "mttr_s": round(doc["resolved_at"] - inj, 2)
        if doc.get("resolved_at") and doc["status"] in ("resolved", "recovered")
        else None,
        "user_requests": int(truth["user_requests"] or 0),
        "user_failed": int(truth["user_failed"] or 0),
        "trigger": doc.get("trigger"),
        "ranking": doc.get("ranking"),
        "evidence": {
            s: {k: v.get(k) for k in ("anomalous_signals", "localiser_evidence", "error_log_templates", "health")}
            for s, v in ev.get("services", {}).items()
        },
        "diagnosis": {
            "diagnoser": d.get("diagnoser"),
            "root_cause": d.get("root_cause"),
            "explanation": d.get("explanation"),
            "fault_class": d.get("fault_class"),
            "candidates": [f"{c['action']}({c['service']})" for c in d.get("candidates", [])[:4]],
            "llm_ms": llm.get("ms"),
        },
        "actions": [
            {
                "action": a["action"],
                "service": a["service"],
                "params": a.get("params"),
                "verified": a.get("verified"),
                "undone": bool(a.get("undo")),
                "t_start": round(a["started_at"] - t0, 2) if a.get("started_at") else None,
                "t_verified": round(a["verified_at"] - t0, 2) if a.get("verified_at") else None,
            }
            for a in doc.get("actions", [])
        ],
        "timeline": [
            {"t": round(e["t"] - t0, 2), **{k: v for k, v in e.items() if k != "t"}} for e in doc.get("timeline", [])
        ],
    }


def export(pairs: list[str]):
    truth = {r["incident"]: r for r in csv.DictReader(open(RESULTS / "trials.csv")) if r["incident"]}
    out = []
    for p in pairs:
        strategy, path = p.split("=", 1)
        con = sqlite3.connect(path)
        for (doc,) in con.execute("select doc from incidents order by opened_at"):
            d = json.loads(doc)
            tr = truth.get(d["id"])
            if tr and tr["strategy"] == strategy:
                out.append(slim(d, tr, strategy))
    out.sort(key=lambda x: (x["strategy"], x["id"]))
    with open(RESULTS / "incidents.jsonl", "w") as f:
        for x in out:
            f.write(json.dumps(x, ensure_ascii=False) + "\n")
    print(f"exported {len(out)} incidents")


def replay(incs: list[dict], per=2) -> list[dict]:
    pick, seen = [], {}
    for x in sorted(incs, key=lambda x: x["id"]):
        k = (x["strategy"], x["fault"])
        if seen.get(k, 0) < per:
            seen[k] = seen.get(k, 0) + 1
            pick.append(x)
    return pick


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--export", nargs="*", default=[], help="strategy=path/to/resilix.db")
    a = ap.parse_args()
    if a.export:
        export(a.export)
    (SITE / "data").mkdir(parents=True, exist_ok=True)
    (SITE / "assets").mkdir(parents=True, exist_ok=True)
    for png in (RESULTS / "charts").glob("*.png"):
        shutil.copy(png, SITE / "assets" / png.name)
    incs = [json.loads(x) for x in open(RESULTS / "incidents.jsonl")] if (RESULTS / "incidents.jsonl").exists() else []
    trials = list(csv.DictReader(open(RESULTS / "trials.csv")))
    keep = ("strategy", "trial", "fault", "service", "detected", "mttd_s", "top1", "top3", "localised_as", "status",
            "recovered", "mttr_s", "actions", "first_action_correct", "diagnoser", "llm_ms", "user_requests",
            "user_failed")  # fmt: skip
    live = RESULTS / "live_feature_check.json"
    out = {
        "summary": json.loads((RESULTS / "summary.json").read_text()),
        "trials": [{k: r[k] for k in keep} for r in trials],
        "quiet": list(csv.DictReader(open(RESULTS / "quiet.csv"))) if (RESULTS / "quiet.csv").exists() else [],
        "live_checks": json.loads(live.read_text()) if live.exists() else None,
        "replay": replay(incs),
    }
    (SITE / "data" / "results.json").write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")))
    print(f"site/data/results.json: {len(out['trials'])} trials, {len(out['replay'])} replay incidents")


if __name__ == "__main__":
    main()
