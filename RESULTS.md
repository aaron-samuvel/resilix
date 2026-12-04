# Resilix results

All numbers below are measured. They are produced by `scripts/evaluate.py` (raw rows in `results/trials.csv` and
`results/quiet.csv`), summarised by `scripts/make_charts.py` (`results/summary.json`, `results/summary.md`, `results/charts/`) and
turned into this file by `scripts/write_results_md.py`. Nothing is typed by hand.

## Method

- **System under test:** the four-service demo system (gateway → orders → payments / inventory, with external bank and db
  dependencies) under steady synthetic load (8 requests/s), supervised as plain processes.
- **Strategies:** `none` (detection only, mode `off`), `rules` (rule-based diagnosis, auto mode), `llm` (local `llama3.2:3b` through
  Ollama, auto mode) and `hybrid` (rules for known signatures, LLM for ambiguous ones). Each strategy gets a fresh control plane.
- **Fault-free period:** 120 s per strategy with no fault, counting incidents opened (false alarms).
- **Trials:** crash 8, latency 8, error_burst 8, memory_leak 8, dependency_down 8, bad_config 8 per strategy, i.e. **48 trials per strategy,
  192 in total**. The same seeded sequence of (fault, target service) pairs is used for every strategy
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

| metric | no healing | rule-based | AI (LLM) | hybrid (rules + LLM) |
|---|---|---|---|---|
| trials | 48 | 48 | 48 | 48 |
| detection rate | 100.0% | 100.0% | 100.0% | 100.0% |
| false alarms (fault-free period) | 0 in 2.0 min | 0 in 2.0 min | 0 in 2.0 min | 0 in 2.0 min |
| MTTD median / mean | 1.25 s / 1.45 s | 1.87 s / 1.8 s | 1.61 s / 1.68 s | 1.92 s / 1.86 s |
| top-1 localisation | 100.0% | 100.0% | 100.0% | 100.0% |
| top-3 localisation | 100.0% | 100.0% | 100.0% | 100.0% |
| recovered within 60 s | 0.0% | 100.0% | 100.0% | 100.0% |
| remediation success (healed by an action) | – | 100.0% | 100.0% | 100.0% |
| first action correct | – | 83.3% | 100.0% | 100.0% |
| actions per incident | 0.0 | 1.17 | 1.0 | 1.0 |
| MTTR median / p90 (recovered) | – / – | 9.43 s / 19.17 s | 18.92 s / 21.61 s | 12.14 s / 19.3 s |
| failed user requests (total) | 9469 of 21406 | 999 of 4162 | 2095 of 7220 | 1251 of 5273 |
| LLM calls / median latency | 0 / – | 0 / – | 48 / 9684.0 ms | 24 / 8464.0 ms |
| LLM answers valid | – | – | 100.0% | 100.0% |

## Per fault (recovered within 60 s · median MTTR)

| fault | no healing: recovered · MTTR med | rule-based: recovered · MTTR med | AI (LLM): recovered · MTTR med | hybrid (rules + LLM): recovered · MTTR med |
|---|---|---|---|---|
| crash | 0.0% · – | 100.0% · 8.55 s | 100.0% · 15.8 s | 100.0% · 9.02 s |
| latency | 0.0% · – | 100.0% · 10.21 s | 100.0% · 19.52 s | 100.0% · 18.85 s |
| error_burst | 0.0% · – | 100.0% · 9.54 s | 100.0% · 18.48 s | 100.0% · 18.51 s |
| memory_leak | 0.0% · – | 100.0% · 6.08 s | 100.0% · 19.28 s | 100.0% · 6.04 s |
| dependency_down | 0.0% · – | 100.0% · 19.24 s | 100.0% · 20.09 s | 100.0% · 18.48 s |
| bad_config | 0.0% · – | 100.0% · 8.23 s | 100.0% · 18.59 s | 100.0% · 8.9 s |

Charts: [overview](results/charts/overview.png), [recovery](results/charts/recovery_by_fault.png),
[MTTR](results/charts/mttr_by_fault.png), [MTTD](results/charts/mttd_by_fault.png),
[failed user requests](results/charts/user_failed_by_fault.png).

![overview](results/charts/overview.png)
![MTTR by fault](results/charts/mttr_by_fault.png)
![failed user requests per trial](results/charts/user_failed_by_fault.png)

## What the numbers say

- **Healing works.** Without healing, 0.0% of 48 injected faults recovered within 60 s and 9469 of 21406 user requests failed during those trials. Every healing strategy recovered 100.0% / 100.0% / 100.0% (rules / LLM / hybrid).
- **Detection and localisation** were identical across strategies, because they share the same detector and localiser: detection 100.0%, top-1 100.0%, top-3 100.0% (rules). 0 false alarms in 8 fault-free minutes (summed over strategies).
- **Speed.** Median MTTR was 9.43 s for rules, 12.14 s for hybrid and 18.92 s for the LLM-only diagnoser. The LLM takes a median 9.7 s per diagnosis on this CPU-only machine, which accounts for most of the 9.5 s gap to the rules. Rules are the fastest strategy here.
- **Where the LLM helped: the ambiguous fault.** For `dependency_down` the rules first restart the service (which cannot help), verify, fail, undo, and only then circuit-break. That is why the rules' first action was correct in 83.3% of trials (every `dependency_down` trial was wrong, all others right) against 100.0% for the LLM and 100.0% for hybrid. Rules took 1.17 actions per incident, LLM 1.0 and hybrid 1.0. The gain is fewer wasted actions, not faster recovery: median MTTR for `dependency_down` was 19.24 s (rules), 20.09 s (LLM) and 18.48 s (hybrid), because the LLM's own latency cancels the saved restart.
- **Hybrid** uses the rules for faults with a known signature and asks the LLM only for the ambiguous ones, so it keeps the rules' speed on those faults and the LLM's accuracy on the others.
- **User impact.** Failed user requests per trial: 20.8 (rules), 26.1 (hybrid), 43.6 (LLM) and 197.3 (no healing). Totals: 999 of 4162, 1251 of 5273, 2095 of 7220 and 9469 of 21406. The counting window runs from injection to the end of the incident. For no healing the incident never ends, so the window is the 60 s timeout, which makes its number a one-minute cost of an unhealed fault, not a recovery time.

## Caveats

- **Small, synthetic system.** Four toy services, six injected fault types and synthetic traffic. The faults are the ones the
  playbook was designed for, so a 100% recovery rate here says the loop works, not that it would handle arbitrary production
  failures. Real incidents will include faults no playbook covers; Resilix escalates those instead of guessing.
- **48 trials per strategy (8 per fault type)** is enough to see large differences, not small ones.
  Small differences, such as 100% against 100%, say nothing about differences between strategies.
- **Same fault set for design and test.** The detector, rules and playbook were developed against this demo system and these six
  fault types. There is no held-out system or held-out fault type.
- **The LLM is a small local model on CPU** (`llama3.2:3b`, a median of 9.7 s per diagnosis). A GPU or a smaller
  prompt would shorten it, and a bigger model might behave differently. All LLM answers in this run were valid JSON and passed the
  allowed-action check (100.0% of 48 for LLM and 100.0% of 24 for hybrid).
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
