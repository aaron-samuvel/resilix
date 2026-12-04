# Research notes

What the literature and existing tooling say about self-healing microservices, and which ideas Resilix borrows
(or deliberately does not). Every link below was checked to resolve when this file was written.

## 1. The control loop: MAPE-K

Autonomic computing frames self-healing as a closed **Monitor → Analyse → Plan → Execute** loop over shared
**Knowledge** ([Kephart & Chess, *The Vision of Autonomic Computing*, IEEE Computer 2003](https://doi.org/10.1109/MC.2003.1160055)).
Resilix is a literal MAPE-K loop: the collector and detector monitor, the localiser and diagnoser analyse, the
playbook plans, the supervisor executes, and the knowledge is the config history, baselines, incident store and
action log. The paper's warnings about the loop's own safety (oscillation, runaway actions) are why Resilix has
cooldowns, an hourly action budget, a per-incident action cap and verification with undo.

## 2. Benchmarks and agentic AIOps

| Work | What it is | What Resilix takes |
|---|---|---|
| [AIOpsLab (Chen et al., 2025, arXiv:2501.06706)](https://arxiv.org/abs/2501.06706) · [code](https://github.com/microsoft/AIOpsLab) | Framework that deploys microservice apps, injects faults, generates load and grades agents on detection, localisation, diagnosis and mitigation | The **task split** (detect / localise / diagnose / mitigate) and the idea of scoring each stage separately with injected ground truth. Resilix is a much smaller laptop-sized version of that harness. |
| [ITBench (Jha et al., 2025, arXiv:2502.05352)](https://arxiv.org/abs/2502.05352) | Benchmark of real-world IT automation tasks (SRE, compliance, FinOps) for AI agents | Measuring **end-to-end mitigation success**, not just RCA accuracy; reports that general LLM agents solve a minority of SRE scenarios, which argues for keeping the LLM's role narrow. |
| [RCAEval (Pham et al., 2024, arXiv:2412.17015)](https://arxiv.org/abs/2412.17015) | Benchmark + baselines for microservice root-cause analysis over metrics, logs and traces | Top-k localisation accuracy as the RCA metric (Resilix reports top-1 and top-3). |
| [RCACopilot (Chen et al., 2023, arXiv:2305.15778)](https://arxiv.org/abs/2305.15778) | Production incident RCA at Microsoft: handlers collect diagnostics, an LLM predicts the root-cause *category* and explains it | The **LLM classifies into a fixed set of categories** rather than free-form generation. Resilix's LLM picks one of six fault classes, each mapped to a fixed set of allowed actions. |
| [RCAgent (Wang et al., 2023, arXiv:2310.16340)](https://arxiv.org/abs/2310.16340) | Tool-augmented autonomous LLM agent for cloud RCA, built on locally hosted models | That a **locally hosted model** is viable for privacy-sensitive ops, and that agent outputs need self-consistency/validation. Resilix runs a 3B model under Ollama and validates every answer against a schema and the topology. |
| [Roy et al., 2024, *Exploring LLM-based Agents for Root Cause Analysis* (arXiv:2403.04123)](https://arxiv.org/abs/2403.04123) | Evaluates a ReAct-style LLM agent gathering diagnostics for production incidents | Agents help but are error-prone without tool constraints. Resilix gives the model **pre-collected evidence** and no tools. |
| [Ahmed et al., 2023, arXiv:2301.03797](https://arxiv.org/abs/2301.03797) | Large-scale study of LLMs recommending root causes and mitigations for cloud incidents | Generated mitigations are often plausible but wrong. This is the main reason Resilix **never executes LLM-generated commands**; the model can only choose among whitelisted actions. |

## 3. Root-cause localisation in microservices

* **Graph-based propagation.** [MicroRCA (Wu et al., NOMS 2020)](https://doi.org/10.1109/NOMS47738.2020.9110353),
  [CloudRanger (Wang et al., CCGRID 2018)](https://doi.org/10.1109/CCGRID.2018.00076) and
  [MonitorRank (Kim et al., SIGMETRICS 2013)](https://doi.org/10.1145/2465529.2465753) build a service dependency
  graph and rank candidates by how anomalies propagate along call edges. Resilix builds the graph from its own
  trace spans and scores each service with *self-originated* versus *propagated* evidence, so an upstream gateway
  that only relays a downstream failure is not blamed.
* **Learning-based RCA.** [Sage (Gan et al., ASPLOS 2021)](https://doi.org/10.1145/3445814.3446700) uses causal
  Bayesian networks over the RPC graph, and [Eadro (Lee et al., ICSE 2023, arXiv:2302.05092)](https://arxiv.org/abs/2302.05092)
  jointly learns detection and localisation from logs, metrics and traces. These need training data from many
  incidents, so Resilix uses transparent scoring instead, which can be explained line by line in the dashboard.
  Learned localisers are listed as future work.
* **Traces.** Span-based call graphs follow [Dapper (Sigelman et al., Google 2010)](https://research.google/pubs/dapper-a-large-scale-distributed-systems-tracing-infrastructure/)
  and the [OpenTelemetry trace model](https://opentelemetry.io/docs/concepts/signals/traces/) (server/client spans,
  parent ids). Resilix computes **exclusive latency** (span time minus child-call time) so a slow leaf is not
  hidden behind slow callers.
* **Benchmark apps.** [DeathStarBench (Gan et al., ASPLOS 2019)](https://doi.org/10.1145/3297858.3304013) is the
  standard large microservice testbed. It needs a cluster, so Resilix ships a 4-service demo shop that runs as
  plain processes on an 8 GB laptop.

## 4. Anomaly detection

* **Metrics.** EWMA baselines with z-score thresholds are the classic low-cost detector. Resilix winsorises
  updates (clips them at ±2σ) and freezes baselines during and after incidents, so a fault cannot teach the
  detector that "broken" is normal. Following the Google SRE book's
  [four golden signals](https://sre.google/sre-book/monitoring-distributed-systems/) (latency, traffic, errors,
  saturation), it watches p95 latency, error rate, RSS memory, request rate and probe health. Absolute floors
  stop tiny-baseline noise from alerting, in the spirit of the SRE workbook's
  [alerting on SLOs](https://sre.google/workbook/alerting-on-slos/) (alert on user-visible impact).
* **Logs.** [Drain (He et al., ICWS 2017)](https://doi.org/10.1109/ICWS.2017.13) parses logs into templates by
  masking variable tokens. [DeepLog (Du et al., CCS 2017)](https://doi.org/10.1145/3133956.3134015) learns normal
  log sequences with an LSTM. Resilix uses a Drain-style masker and flags never-before-seen error templates plus
  error-log rate spikes. The LSTM approach is out of scope for the laptop budget.
* **Empirical grounding.** [*Why Does the Cloud Stop Computing?* (Gunawi et al., SoCC 2016)](https://doi.org/10.1145/2987550.2987583)
  catalogues real cloud outages. Configuration errors, overload and dependency failures recur, which is why
  `bad_config`, `dependency_down` and resource faults are first-class in the chaos module.
* **Surveys.** [*A Systematic Mapping Study in AIOps* (Notaro, Cardoso & Gerndt, arXiv:2012.09108)](https://arxiv.org/abs/2012.09108)
  maps the failure-management pipeline (detection → localisation → remediation) that Resilix implements end to
  end. [*A Survey of Time Series Anomaly Detection Methods in the AIOps Domain* (arXiv:2308.00393)](https://arxiv.org/abs/2308.00393)
  reviews metric detectors. Resilix deliberately starts with the simplest robust statistical family (EWMA/z-score), since it has no labelled training data.

## 5. Remediation practice (what Kubernetes and SREs already do)

| Practice | Source | Resilix action |
|---|---|---|
| Liveness probe fails → restart container | [Kubernetes probes](https://kubernetes.io/docs/concepts/configuration/liveness-readiness-startup-probes/) · [configure probes](https://kubernetes.io/docs/tasks/configure-pod-container/configure-liveness-readiness-startup-probes/) | `restart` (supervisor kill + respawn, wait for health) |
| Bad rollout → roll back to previous revision | [Deployment rollback](https://kubernetes.io/docs/concepts/workloads/controllers/deployment/) | `rollback_config` to newest *verified-good* version |
| Load → add replicas | [Horizontal Pod Autoscaling](https://kubernetes.io/docs/tasks/run-application/horizontal-pod-autoscale/) | `scale` (+1 replica, max 3, undoable) |
| Failing dependency → stop calling it | [Fowler, *CircuitBreaker*](https://martinfowler.com/bliki/CircuitBreaker.html) | `circuit_break` on an external dependency (fail fast, degrade gracefully) |
| Overload → shed load | [SRE book, *Handling Overload*](https://sre.google/sre-book/handling-overload/) | `throttle` (token-bucket rps limit, undoable) |
| Memory pressure → drop caches before restarting | common runbook practice | `clear_cache` |

Kubernetes acts on one signal per probe and has no notion of *which* service caused a cascade. Resilix adds
localisation and verification on top: if health does not recover within the verify window, a reversible action
is undone and the next candidate is tried. If none is left, the incident is escalated to a human.

## 6. Chaos engineering

[Principles of Chaos Engineering](https://principlesofchaos.org/) and
[Basiri et al., *Chaos Engineering*, IEEE Software 2016](https://doi.org/10.1109/MS.2016.60)
([arXiv:1702.05843](https://arxiv.org/abs/1702.05843)) define the method: build a steady-state hypothesis, inject
realistic faults and measure deviation. [Chaos Mesh](https://chaos-mesh.org/) and [LitmusChaos](https://litmuschaos.io/)
implement it on Kubernetes. Resilix's chaos module follows the same pattern with six process-level faults:
crash, latency, error burst, memory leak, dependency down and bad config. It records ground truth that only the
evaluator reads; the healing loop never sees it.

## 7. Design decisions that follow from the research

1. **The LLM is a classifier, not an operator.** Following RCACopilot and the mitigation-quality findings of Ahmed
   et al., the model sees the evidence for the top-ranked service and returns one of six fault classes. A fixed
   table maps each class to allowed actions, and the topology validates them. Invalid output, timeouts or a missing
   Ollama install fall back to the rules diagnoser, so the system works with no LLM at all.
2. **Localisation is deterministic and explainable.** The graph-propagation approach (MicroRCA/MonitorRank) is
   implemented without training, so every score can be shown as evidence lines.
3. **Every action is verified, bounded and reversible where possible** (MAPE-K safety). The loop runs under
   cooldowns, an hourly budget, a per-incident cap, dry-run and approval modes, and a hash-chained audit log.
4. **Evaluation is AIOpsLab-style.** Injected ground truth, many trials per fault, and per-stage metrics: detection
   rate, false alarms, MTTD, top-1/top-3 localisation, remediation success, MTTR and user-visible failed requests.
   A no-healing baseline is included.

## Notes

* Resilix is a research/teaching-scale system. Its demo services are small FastAPI processes, not a production
  mesh, and the numbers in [RESULTS.md](../RESULTS.md) describe that environment only.
* The "optional small ML" detector from the original plan is implemented as Drain-style log-template novelty plus
  robust EWMA statistics. No trained model ships.
