"""Turn results/trials.csv + results/quiet.csv into results/summary.json, results/summary.md and charts in
results/charts/. Only measured numbers; nothing is estimated.

    python scripts/make_charts.py [--results results]
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd

ORDER = ["none", "rules", "llm", "hybrid"]
LABEL = {"none": "no healing", "rules": "rule-based", "llm": "AI (LLM)", "hybrid": "hybrid (rules + LLM)"}
COLORS = {"none": "#8b949e", "rules": "#58a6ff", "llm": "#d2a8ff", "hybrid": "#3fb950"}
FAULTS = ["crash", "latency", "error_burst", "memory_leak", "dependency_down", "bad_config"]


def b(s):
    return s.astype(str).str.lower().eq("true")


def r(x, n=3):
    return None if pd.isna(x) else round(float(x), n)


def summarise(df: pd.DataFrame, quiet: pd.DataFrame) -> dict:
    out = {"strategies": {}, "per_fault": {}}
    for s in [x for x in ORDER if x in set(df.strategy)]:
        d = df[df.strategy == s]
        det = b(d.detected)
        rec = b(d.recovered)
        q = quiet[quiet.strategy == s]
        qs = float(q.quiet_s.sum()) if len(q) else 0.0
        fa = int(q.false_alarms.sum()) if len(q) else 0
        healed = d[rec & (d.n_actions.fillna(0) > 0)] if s != "none" else d.iloc[0:0]
        llm = pd.to_numeric(d.llm_ms, errors="coerce").dropna()
        out["strategies"][s] = {
            "label": LABEL[s],
            "trials": len(d),
            "detection_rate": r(det.mean()),
            "false_alarms": fa,
            "quiet_minutes": round(qs / 60, 1),
            "mttd_s_mean": r(pd.to_numeric(d.mttd_s, errors="coerce").mean(), 2),
            "mttd_s_median": r(pd.to_numeric(d.mttd_s, errors="coerce").median(), 2),
            "top1": r(b(d.top1)[det].mean()),
            "top3": r(b(d.top3)[det].mean()),
            "recovery_rate": r(rec.mean()),
            "remediation_success": r(len(healed) / len(d)) if s != "none" else None,
            "first_action_correct": r(b(d.first_action_correct)[det].mean()) if s != "none" else None,
            "actions_per_incident": r(pd.to_numeric(d.n_actions, errors="coerce").mean(), 2),
            "mttr_s_mean": r(pd.to_numeric(d.mttr_s, errors="coerce")[rec].mean(), 2),
            "mttr_s_median": r(pd.to_numeric(d.mttr_s, errors="coerce")[rec].median(), 2),
            "mttr_s_p90": r(pd.to_numeric(d.mttr_s, errors="coerce")[rec].quantile(0.9), 2),
            "user_requests": int(pd.to_numeric(d.user_requests, errors="coerce").sum()),
            "user_failed": int(pd.to_numeric(d.user_failed, errors="coerce").sum()),
            "user_failed_per_trial": r(pd.to_numeric(d.user_failed, errors="coerce").mean(), 1),
            "llm_calls": int(len(llm)),
            "llm_ms_median": r(llm.median(), 0) if len(llm) else None,
            "llm_valid_rate": r(b(d.llm_valid)[pd.to_numeric(d.llm_ms, errors="coerce").notna()].mean())
            if len(llm)
            else None,
            "statuses": d.status.value_counts().to_dict(),
        }
        for f in FAULTS:
            x = d[d.fault == f]
            if not len(x):
                continue
            xr = b(x.recovered)
            out["per_fault"].setdefault(f, {})[s] = {
                "trials": len(x),
                "detected": r(b(x.detected).mean()),
                "top1": r(b(x.top1)[b(x.detected)].mean()),
                "recovered": r(xr.mean()),
                "mttd_s_median": r(pd.to_numeric(x.mttd_s, errors="coerce").median(), 2),
                "mttr_s_median": r(pd.to_numeric(x.mttr_s, errors="coerce")[xr].median(), 2),
                "first_action_correct": r(b(x.first_action_correct)[b(x.detected)].mean()) if s != "none" else None,
                "user_failed_per_trial": r(pd.to_numeric(x.user_failed, errors="coerce").mean(), 1),
            }
    return out


def grouped(ax, summ, key, ylabel, pct=False):
    strategies = [s for s in ORDER if any(s in summ["per_fault"].get(f, {}) for f in FAULTS)]
    w = 0.8 / max(1, len(strategies))
    for i, s in enumerate(strategies):
        ys = [(summ["per_fault"].get(f, {}).get(s, {}).get(key)) for f in FAULTS]
        ys = [0 if y is None else (100 * y if pct else y) for y in ys]
        ax.bar([j + i * w - 0.4 + w / 2 for j in range(len(FAULTS))], ys, w, label=LABEL[s], color=COLORS[s])
    ax.set_xticks(range(len(FAULTS)), [f.replace("_", "\n") for f in FAULTS])
    ax.set_ylabel(ylabel)
    ax.grid(axis="y", alpha=0.3)
    ax.legend(fontsize=8)


def charts(summ, outdir: Path):
    outdir.mkdir(parents=True, exist_ok=True)
    plt.rcParams.update({"figure.dpi": 110, "font.size": 10})
    for key, ylabel, pct, name in [
        ("recovered", "trials recovered within 60 s (%)", True, "recovery_by_fault.png"),
        ("mttr_s_median", "median MTTR, recovered trials (s)", False, "mttr_by_fault.png"),
        ("mttd_s_median", "median time to detect (s)", False, "mttd_by_fault.png"),
        ("user_failed_per_trial", "failed user requests per trial", False, "user_failed_by_fault.png"),
    ]:
        fig, ax = plt.subplots(figsize=(8.5, 3.8))
        grouped(ax, summ, key, ylabel, pct)
        fig.tight_layout()
        fig.savefig(outdir / name)
        plt.close(fig)
    st = summ["strategies"]
    ss = [s for s in ORDER if s in st]
    fig, ax = plt.subplots(figsize=(8.5, 3.6))
    metrics = [("detection_rate", "detected"), ("top1", "top-1 localised"), ("top3", "top-3 localised"),
               ("recovery_rate", "recovered"), ("first_action_correct", "1st action correct")]  # fmt: skip
    w = 0.8 / len(ss)
    for i, s in enumerate(ss):
        ys = [100 * (st[s].get(k) or 0) for k, _ in metrics]
        ax.bar([j + i * w - 0.4 + w / 2 for j in range(len(metrics))], ys, w, label=LABEL[s], color=COLORS[s])
    ax.set_xticks(range(len(metrics)), [m for _, m in metrics])
    ax.set_ylabel("% of trials")
    ax.set_ylim(0, 105)
    ax.grid(axis="y", alpha=0.3)
    ax.legend(fontsize=8)
    fig.tight_layout()
    fig.savefig(outdir / "overview.png")
    plt.close(fig)


def markdown(summ) -> str:
    st = summ["strategies"]
    ss = [s for s in ORDER if s in st]

    def p(x):
        return "–" if x is None else f"{100 * x:.1f}%"

    def n(x, u=""):
        return "–" if x is None else f"{x}{u}"

    L = ["| metric | " + " | ".join(LABEL[s] for s in ss) + " |", "|---|" + "---|" * len(ss)]
    rows = [
        ("trials", lambda d: n(d["trials"])),
        ("detection rate", lambda d: p(d["detection_rate"])),
        ("false alarms (fault-free period)", lambda d: f"{d['false_alarms']} in {d['quiet_minutes']} min"),
        ("MTTD median / mean", lambda d: f"{n(d['mttd_s_median'], ' s')} / {n(d['mttd_s_mean'], ' s')}"),
        ("top-1 localisation", lambda d: p(d["top1"])),
        ("top-3 localisation", lambda d: p(d["top3"])),
        ("recovered within 60 s", lambda d: p(d["recovery_rate"])),
        ("remediation success (healed by an action)", lambda d: p(d["remediation_success"])),
        ("first action correct", lambda d: p(d["first_action_correct"])),
        ("actions per incident", lambda d: n(d["actions_per_incident"])),
        ("MTTR median / p90 (recovered)", lambda d: f"{n(d['mttr_s_median'], ' s')} / {n(d['mttr_s_p90'], ' s')}"),
        ("failed user requests (total)", lambda d: f"{d['user_failed']} of {d['user_requests']}"),
        ("LLM calls / median latency", lambda d: f"{d['llm_calls']} / {n(d['llm_ms_median'], ' ms')}"),
        ("LLM answers valid", lambda d: p(d["llm_valid_rate"])),
    ]
    for name, fn in rows:
        L.append(f"| {name} | " + " | ".join(fn(st[s]) for s in ss) + " |")
    L += ["", "| fault | " + " | ".join(f"{LABEL[s]}: recovered · MTTR med" for s in ss) + " |",
          "|---|" + "---|" * len(ss)]  # fmt: skip
    for f in FAULTS:
        pf = summ["per_fault"].get(f, {})
        cells = []
        for s in ss:
            d = pf.get(s)
            cells.append("–" if not d else f"{p(d['recovered'])} · {n(d['mttr_s_median'], ' s')}")
        L.append(f"| {f} | " + " | ".join(cells) + " |")
    return "\n".join(L) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", default="results")
    a = ap.parse_args()
    res = Path(a.results)
    df = pd.read_csv(res / "trials.csv")
    quiet = pd.read_csv(res / "quiet.csv") if (res / "quiet.csv").exists() else pd.DataFrame(columns=["strategy"])
    summ = summarise(df, quiet)
    (res / "summary.json").write_text(json.dumps(summ, indent=2))
    (res / "summary.md").write_text(markdown(summ))
    charts(summ, res / "charts")
    print(markdown(summ))


if __name__ == "__main__":
    main()
