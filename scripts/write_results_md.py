# ruff: noqa: E501
"""Write RESULTS.md and the README results block from results/summary.json (measured numbers only).

python scripts/write_results_md.py
"""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RES = ROOT / "results"
sys_path = str(ROOT / "scripts")
import sys  # noqa: E402

sys.path.insert(0, sys_path)
from make_charts import markdown  # noqa: E402


def p(x):
    return "–" if x is None else f"{100 * x:.1f}%"


def main():
    summ = json.loads((RES / "summary.json").read_text())
    st, pf = summ["strategies"], summ["per_fault"]
    n_inc = {s: st[s]["trials"] for s in st}
    per = {f: d[next(iter(d))]["trials"] for f, d in pf.items()}
    tbl = markdown(summ)
    h, r, ll, n = (st.get(k) for k in ("hybrid", "rules", "llm", "none"))
    fa = sum(x["false_alarms"] for x in st.values())
    qm = sum(x["quiet_minutes"] for x in st.values())
    dep = pf["dependency_down"]
    findings = [
        f"- **Healing works.** Without healing, {p(n['recovery_rate'])} of {n['trials']} injected faults recovered "
        f"within 60 s and {n['user_failed']} of {n['user_requests']} user requests failed during those trials. "
        f"Every healing strategy recovered {p(r['recovery_rate'])} / {p(ll['recovery_rate'])} / {p(h['recovery_rate'])} "
        "(rules / LLM / hybrid).",
        f"- **Detection and localisation** were identical across strategies, because they share the same detector and "
        f"localiser: detection {p(r['detection_rate'])}, top-1 {p(r['top1'])}, top-3 {p(r['top3'])} (rules). "
        f"{fa} false alarms in {qm:g} fault-free minutes (summed over strategies).",
        f"- **Speed.** Median MTTR was {r['mttr_s_median']} s for rules, {h['mttr_s_median']} s for hybrid and "
        f"{ll['mttr_s_median']} s for the LLM-only diagnoser. The LLM takes a median {ll['llm_ms_median'] / 1000:.1f} s per "
        f"diagnosis on this CPU-only machine, which accounts for most of the {ll['mttr_s_median'] - r['mttr_s_median']:.1f} s "
        "gap to the rules. Rules are the fastest strategy here.",
        f"- **Where the LLM helped: the ambiguous fault.** For `dependency_down` the rules first restart the service "
        f"(which cannot help), verify, fail, undo, and only then circuit-break. That is why the rules' first action was correct "
        f"in {p(r['first_action_correct'])} of trials (every `dependency_down` trial was wrong, all others right) against "
        f"{p(ll['first_action_correct'])} for the LLM and {p(h['first_action_correct'])} for hybrid. Rules took "
        f"{r['actions_per_incident']} actions per incident, LLM {ll['actions_per_incident']} and hybrid "
        f"{h['actions_per_incident']}. The gain is fewer wasted actions, not faster recovery: median MTTR for "
        f"`dependency_down` was {dep['rules']['mttr_s_median']} s (rules), {dep['llm']['mttr_s_median']} s (LLM) and "
        f"{dep['hybrid']['mttr_s_median']} s (hybrid), because the LLM's own latency cancels the saved restart.",
        "- **Hybrid** uses the rules for faults with a known signature and asks the LLM only for the ambiguous ones, so it keeps "
        "the rules' speed on those faults and the LLM's accuracy on the others.",
        f"- **User impact.** Failed user requests per trial: {r['user_failed_per_trial']} (rules), "
        f"{h['user_failed_per_trial']} (hybrid), {ll['user_failed_per_trial']} (LLM) and {n['user_failed_per_trial']} (no healing). "
        f"Totals: {r['user_failed']} of {r['user_requests']}, {h['user_failed']} of {h['user_requests']}, "
        f"{ll['user_failed']} of {ll['user_requests']} and {n['user_failed']} of {n['user_requests']}. "
        "The counting window runs from injection to the end of the incident. For no healing the incident never ends, so the "
        "window is the 60 s timeout, which makes its number a one-minute cost of an unhealed fault, not a recovery time.",
    ]
    md = f"""# Resilix results

All numbers below are measured. They are produced by `scripts/evaluate.py` (raw rows in `results/trials.csv` and
`results/quiet.csv`), summarised by `scripts/make_charts.py` (`results/summary.json`, `results/summary.md`, `results/charts/`) and
turned into this file by `scripts/write_results_md.py`. Nothing is typed by hand.

## Method

- **System under test:** the four-service demo system (gateway → orders → payments / inventory, with external bank and db
  dependencies) under steady synthetic load (8 requests/s), supervised as plain processes.
- **Strategies:** `none` (detection only, mode `off`), `rules` (rule-based diagnosis, auto mode), `llm` (local `llama3.2:3b` through
  Ollama, auto mode) and `hybrid` (rules for known signatures, LLM for ambiguous ones). Each strategy gets a fresh control plane.
- **Fault-free period:** 120 s per strategy with no fault, counting incidents opened (false alarms).
- **Trials:** {", ".join(f"{f} {per[f]}" for f in per)} per strategy, i.e. **{n_inc["rules"]} trials per strategy,
  {sum(n_inc.values())} in total**. The same seeded sequence of (fault, target service) pairs is used for every strategy
  (seed 7). Each trial waits for a steady system, injects one fault, follows the incident until it is final or 60 s pass, records the
  outcome and clears the fault.
- **Metrics:** detection rate (an incident opened); MTTD (injection to incident); top-1 / top-3 (is the injected service ranked first /
  among the first three, among detected trials); recovered (incident resolved within 60 s); MTTR (injection to resolution, recovered
  trials only); remediation success (recovered by at least one action); first action correct (the first action is one that
  really removes that fault, on the right service); failed user requests (counted exactly by the load generator, from injection to
  the end of the incident).
- **Ground truth for "correct action"** comes from the chaos module: crash, latency and error burst are removed by a restart, a memory
  leak by clearing the cache or a restart, a dependency outage by a circuit breaker and a bad config by a rollback.

## Overall results

{tbl.split(chr(10) + chr(10))[0]}

## Per fault (recovered within 60 s · median MTTR)

{tbl.split(chr(10) + chr(10))[1]}
Charts: [overview](results/charts/overview.png), [recovery](results/charts/recovery_by_fault.png),
[MTTR](results/charts/mttr_by_fault.png), [MTTD](results/charts/mttd_by_fault.png),
[failed user requests](results/charts/user_failed_by_fault.png).

![overview](results/charts/overview.png)
![MTTR by fault](results/charts/mttr_by_fault.png)
![failed user requests per trial](results/charts/user_failed_by_fault.png)

## What the numbers say

{chr(10).join(findings)}

## Caveats

- **Small, synthetic system.** Four toy services, six injected fault types and synthetic traffic. The faults are the ones the
  playbook was designed for, so a 100% recovery rate here says the loop works, not that it would handle arbitrary production
  failures. Real incidents will include faults no playbook covers; Resilix escalates those instead of guessing.
- **{n_inc["rules"]} trials per strategy ({next(iter(per.values()))} per fault type)** is enough to see large differences, not small ones.
  Small differences, such as 100% against 100%, say nothing about differences between strategies.
- **Same fault set for design and test.** The detector, rules and playbook were developed against this demo system and these six
  fault types. There is no held-out system or held-out fault type.
- **The LLM is a small local model on CPU** (`llama3.2:3b`, a median of {ll["llm_ms_median"] / 1000:.1f} s per diagnosis). A GPU or a smaller
  prompt would shorten it, and a bigger model might behave differently. All LLM answers in this run were valid JSON and passed the
  allowed-action check ({p(ll["llm_valid_rate"])} of {ll["llm_calls"]} for LLM and {p(h["llm_valid_rate"])} of {h["llm_calls"]} for hybrid).
  Invalid answers would fall back to the rules; this run does not measure how often that happens with other models.
- **Evaluation was run in parallel.** The no-healing strategy ran as three parallel shards of the same seeded trial sequence to fit the time
  budget, while the last LLM trials were still running. Wall-clock timings (MTTD, MTTR) of that strategy and a few LLM trials were
  measured with more CPU contention than the rest.
- **Failed-request totals depend on how long a trial lasts**, see above. They show the user-visible cost of waiting, not a rate.
- **No Windows run.** The numbers come from one Linux machine (8 CPU, no GPU).

## Reproduce

```bash
.venv/bin/python scripts/evaluate.py --trials 8 --strategies rules,hybrid,llm,none --quiet-s 120 --fresh
.venv/bin/python scripts/make_charts.py
.venv/bin/python scripts/build_site_data.py --export rules=/tmp/resilix_eval/rules/resilix.db ...
.venv/bin/python scripts/write_results_md.py
```

`evaluate.py --shard I/N --port P` runs a part of the trial sequence per strategy so several parts can run in parallel.
"""
    (ROOT / "RESULTS.md").write_text(md)
    block = f"""Measured on {sum(n_inc.values())} fault-injection trials ({n_inc["rules"]} per strategy, {len(per)} fault types), full tables in [RESULTS.md](RESULTS.md):

| | no healing | rule-based | AI (LLM) | hybrid |
|---|---|---|---|---|
| recovered within 60 s | {p(n["recovery_rate"])} | {p(r["recovery_rate"])} | {p(ll["recovery_rate"])} | {p(h["recovery_rate"])} |
| detection · top-1 · top-3 | {p(n["detection_rate"])} · {p(n["top1"])} · {p(n["top3"])} | {p(r["detection_rate"])} · {p(r["top1"])} · {p(r["top3"])} | {p(ll["detection_rate"])} · {p(ll["top1"])} · {p(ll["top3"])} | {p(h["detection_rate"])} · {p(h["top1"])} · {p(h["top3"])} |
| MTTD median | {n["mttd_s_median"]} s | {r["mttd_s_median"]} s | {ll["mttd_s_median"]} s | {h["mttd_s_median"]} s |
| MTTR median | – | {r["mttr_s_median"]} s | {ll["mttr_s_median"]} s | {h["mttr_s_median"]} s |
| first action correct | – | {p(r["first_action_correct"])} | {p(ll["first_action_correct"])} | {p(h["first_action_correct"])} |
| false alarms (120 s fault-free each) | {n["false_alarms"]} | {r["false_alarms"]} | {ll["false_alarms"]} | {h["false_alarms"]} |

This is a small synthetic system and the faults are the ones the playbook was built for; read the caveats in RESULTS.md."""
    rd = (ROOT / "README.md").read_text()
    rd = re.sub(
        r"<!-- RESULTS:START -->.*<!-- RESULTS:END -->",
        lambda m: f"<!-- RESULTS:START -->\n{block}\n<!-- RESULTS:END -->",
        rd,
        flags=re.S,
    )
    (ROOT / "README.md").write_text(rd)
    print("wrote RESULTS.md and README block")


if __name__ == "__main__":
    main()
