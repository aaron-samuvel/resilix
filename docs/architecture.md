# Architecture

Resilix is one Python process, the **control plane**. It supervises a small demo microservice system, watches
it, and heals it through a closed MAPE-K loop. Everything runs as plain processes on one machine (about 360 MB
RSS measured for the control plane, four services and the load generator), so it fits an 8 GB laptop. Docker is optional.

## 1. Components

```mermaid
flowchart LR
  subgraph CP["Control plane (resilix.app, port B)"]
    API["REST API + auth<br/>/api/*"]
    DASH["Dashboard<br/>/dashboard"]
    PROM["/metrics/prometheus"]
    ENG["Engine (MAPE-K loop)"]
    COL["Collector"]
    DET["Detector<br/>EWMA z-score + floors<br/>log templates"]
    LOC["Localiser<br/>trace graph + propagation"]
    DIA["Diagnoser<br/>rules | llm | hybrid"]
    PB["Playbook<br/>(whitelist, validated)"]
    SUP["Supervisor<br/>(spawn / kill / scale)"]
    CH["Chaos module"]
    ST[("SQLite<br/>incidents, action_log")]
    AU[("Audit log<br/>hash-chained JSONL")]
    CFG[("Config store<br/>versioned JSON")]
  end
  subgraph APP["Demo system (child processes)"]
    GW["gateway :B+1"] --> OR["orders :B+2"]
    GW --> IN["inventory :B+3"]
    OR --> IN
    OR --> PA["payments :B+4"]
    OR -.-> DB[(db)]
    IN -.-> DB
    PA -.-> BK[(bank)]
    LG["loadgen :B+9"] --> GW
  end
  OL["Ollama (optional)<br/>llama3.2:3b"]
  COL -- "/health /metrics /spans" --> APP
  ENG --> COL --> DET --> LOC --> DIA --> PB --> SUP --> APP
  DIA -. "JSON classification" .-> OL
  PB -- "admin endpoints<br/>(X-Resilix-Token)" --> APP
  CH -- "faults" --> APP
  ENG --> ST & AU
  PB --> CFG
  API --> ENG & CH & PB
```

| Module | Responsibility |
|---|---|
| `demo/service.py` | One generic FastAPI service, parameterised by name. It provides the business endpoints, tracing middleware (server and client spans), `/health` (RSS, config version), `/metrics`, `/spans`, and token-protected admin endpoints (fault, crash, breaker, throttle, cache, reload). |
| `demo/loadgen.py` | Steady synthetic user traffic (browse/checkout/order). It reports exact user-visible success and failure counts for any time window. |
| `supervisor.py` | Starts, kills, respawns and scales service instances. It has **no auto-restart**, so healing is the engine's decision. |
| `collector.py` | Every tick it polls probes, metrics, spans and logs. It builds the call graph and computes per-service rates, p95, exclusive latency, self versus propagated errors, and per-peer connection errors. |
| `detect.py` | Robust online baselines and anomaly rules (section 3). |
| `localize.py` | Ranks suspect services (section 4). |
| `diagnose.py` | Turns evidence into an ordered list of whitelisted candidate actions (section 5). |
| `playbook.py` | The **only** code path that changes the system. It validates action, service and parameters against the topology, executes through the supervisor or admin API, and returns undo information. |
| `engine.py` | Incident lifecycle, modes, approval, verification, rollback, cooldowns and budgets. |
| `chaos.py` | Injects and clears faults. It is the only place ground truth exists. |
| `store.py` | SQLite with versioned migrations (`PRAGMA user_version`) and the tamper-evident audit log. |
| `app.py` | Lifespan, auth/limits middleware, probes, API, Prometheus metrics and dashboard. |

## 2. The healing loop

```mermaid
stateDiagram-v2
  [*] --> Watching
  Watching --> Open: anomalies after warm-up and no active incident
  Open --> Diagnosing: wait one tick, re-rank with fresh evidence
  Diagnosing --> Proposed: mode = dry_run
  Diagnosing --> AwaitingApproval: mode = approval
  Diagnosing --> Observing: mode = off
  Diagnosing --> Remediating: mode = auto
  AwaitingApproval --> Remediating: approve
  AwaitingApproval --> Rejected: reject
  Remediating --> Verifying: execute next candidate
  Verifying --> Resolved: all services clean for verify_ticks
  Verifying --> Undo: still anomalous (fail-fast 10 s, timeout 20 s)
  Undo --> Remediating: candidates left and budget left
  Undo --> Escalated: none left / cap / budget / cooldown
  Observing --> Recovered: clean for 5 ticks by itself
  Resolved --> Watching
  Escalated --> Watching
```

* **Tick.** The loop polls every `POLL_INTERVAL_S` (1 s) and aggregates over a sliding `WINDOW_S` (4 s).
* **One incident at a time.** A cascade (payments down → orders 5xx → gateway 5xx) is one incident, not three.
  New anomalies are folded into `signals_seen`. A 3 s regroup period after a close stops stragglers from opening
  a second incident.
* **Verification** requires every service to be clean, not just the target, for `VERIFY_TICKS` consecutive ticks.
  If anything is still anomalous after `VERIFY_FAIL_FAST_S` the action counts as failed. Reversible actions
  (config rollback, scale, circuit break, throttle) are undone before the next candidate is tried, so failed
  attempts do not pile up.
* **Guardrails.**

  | Guardrail | Setting | Default |
  |---|---|---|
  | Per (service, action) cooldown | `COOLDOWN_S` | 30 |
  | Hourly action budget | `MAX_ACTIONS_PER_HOUR` | 30 |
  | Per-incident cap | `MAX_ACTIONS_PER_INCIDENT` | 3 |

  An action blocked by a guardrail is recorded and the incident escalates instead of looping.
* **Config knowledge.** A config version becomes *known-good* after 15 s of continuous health. Rollback always
  targets the newest known-good version, never just "the previous one", which might also be bad.

```mermaid
sequenceDiagram
  participant L as Loadgen
  participant P as payments
  participant C as Collector/Detector
  participant E as Engine
  participant D as Diagnoser
  participant S as Supervisor
  Note over P: chaos: crash (os._exit)
  L->>P: requests fail (via gateway → orders)
  C->>C: probe_down(payments), error_rate(orders, gateway)
  C->>E: anomalies
  E->>E: open incident, rank: payments 4.0+ (probe down), orders propagated
  E->>D: evidence(payments)
  D-->>E: [restart(payments)]
  E->>S: restart payments
  S-->>E: healthy
  E->>C: verify 3 clean ticks
  E->>E: resolved, MTTR recorded, audit entry
```

## 3. Detection

Each (service, signal) pair keeps an exponentially weighted mean and variance. Updates are **winsorised**: the
deviation is clipped to ±2σ once there are at least 5 samples, so one outlier cannot inflate the baseline.
Baselines are **frozen** while an incident is active and for 2 × window afterwards.

A signal is anomalous when it exceeds the z-score threshold (default 3) for 2 consecutive ticks **and** an
absolute floor, so a baseline of 0.1% errors does not page at 0.5%:

| Signal | Floor |
|---|---|
| error_rate | ≥ 8% |
| p95 latency | > max(2 × mean, mean + 150 ms) |
| RSS | > mean + 60 MB |
| error-log rate | ≥ 1/s |

Other detectors:

* `probe_down`: 2 consecutive failed health probes.
* `rss_growth`: a least-squares slope above 6 MB per tick.
* `new_log_template`: an error template never seen before. Templates are Drain-style, with numbers, ids and hex
  masked.

There is no detection during the 8-tick warm-up.

## 4. Localisation

The collector turns spans into a call graph and per-service evidence. The localiser scores each service:

| Evidence | Score |
|---|---|
| Health probe failing | +4 |
| Self-originated error rate r (errors raised inside the service, not relayed from a callee) | +3r + 0.5 |
| Callers' connection errors to this service (≥ 20% of calls) | +3 × ratio |
| Exclusive p95 ratio > 2 (time spent in the service itself, child calls excluded) | +min(3, ratio − 1) |
| Memory anomaly | +2.5 |
| Error-log anomaly | +0.5 |
| Anomalous with no stronger evidence | +0.25 |

Because errors are split into **self versus propagated** and latency into **exclusive versus inclusive**, the
gateway, which sees every failure, does not outrank the real culprit. The top 4 services and their evidence
lines are stored with the incident and shown in the dashboard.

## 5. Diagnosis and the safety boundary

```mermaid
flowchart TB
  EV["Evidence for top-ranked service<br/>(signals vs baseline, logs, config change, health)"]
  R["Rules diagnoser<br/>(always available)"]
  Q{"hybrid and<br/>rules confident?"}
  LLM["Local LLM (Ollama)<br/>JSON: {fault_class, dependency, explanation}"]
  V{"valid class<br/>& params?"}
  MAP["CLASS_ACTIONS table<br/>class → allowed actions"]
  PBV["playbook.validate()<br/>action × service × params vs topology"]
  OUT["Ordered candidates<br/>(LLM plan + rule fallbacks)"]
  EV --> R --> Q
  Q -- yes --> OUT
  Q -- "no / mode=llm" --> LLM --> V
  V -- no --> R
  V -- yes --> MAP --> PBV --> OUT
```

* **Rules.**

  | Evidence | Candidates, in order |
  |---|---|
  | Probe down | restart |
  | Errors after a recent unverified config change | rollback_config, restart |
  | Memory | clear_cache, restart |
  | Errors | restart, circuit_break(external dependency), rollback_config |
  | Latency | restart, scale |

  "Confident" means the signature is unambiguous: a probe down, a recent unverified config change, or a memory
  anomaly.
* **LLM.** The model never chooses the *service*; localisation already did that. It does not write commands. It
  returns one of six fault classes, which map to actions through a fixed table:

  | Class | Actions |
  |---|---|
  | process_down | restart |
  | bad_config | rollback_config, restart |
  | memory_leak | clear_cache, restart |
  | dependency_unreachable | circuit_break, restart |
  | corrupted_state | restart, rollback_config |
  | slow_process | restart, scale |

  Any parse error, unknown class, timeout or HTTP error falls back to the rules. The settings are temperature 0,
  JSON format, 120 output tokens, and the model stays loaded (`keep_alive`).
* **Playbook whitelist.** There are six action types. No shell is ever invoked, and parameters are bounded:
  the breaker dependency must be a direct callee or the service's own external dependency, rps must be in 0.5–1000, and replicas are capped at 3.

## 6. Chaos faults (ground truth only here)

| Fault | Mechanism | Expected healthy fix |
|---|---|---|
| crash | `/admin/crash` → `os._exit` | restart |
| latency | +600 ms in-process on every request | restart |
| error_burst | 60% of requests raise "corrupted in-memory state" | restart |
| memory_leak | +4 MB retained per request, latency grows with leaked MB | clear_cache (or restart) |
| dependency_down | external dependency refuses connections (persists across restarts) | circuit_break |
| bad_config | a new config version with `pool_size: 0` is deployed and loaded | rollback_config |

`clear` restores everything: chaos files, default config, replicas, dead instances, breakers and throttles.

## 7. Security model

* **Auth.** `API_KEYS="key:admin,key2:viewer"`, sent as Bearer or `X-API-Key`. Viewers are read-only. With no
  keys configured, reads are open and writes are accepted only from localhost.
* **Admin endpoints** on the demo services need `X-Resilix-Token`, a random value generated per run unless set.
* **Limits.** Request bodies over 64 KB get 413, and all inputs are validated.
* **Audit.** Every action, approval, mode change, chaos injection and incident transition is appended to a
  sha256 hash-chained JSONL log. `GET /api/audit/verify` recomputes the chain and reports the first broken entry.
* **Configuration.** Settings are validated at start-up. An invalid value makes the process exit with code 2 and
  a clear message, before anything is spawned.

## 8. Operations

* **Probes.** `/live` (process up), `/ready` (supervisor started and first tick done) and `/health` (details).
* **Logs.** `LOG_FORMAT=json` writes one JSON object per line with structured fields.
* **Metrics.** `/metrics/prometheus` exposes incidents by status, actions by type and outcome, an incident
  duration histogram, LLM call outcomes, per-service gauges and engine tick counters.
* **Shutdown.** On SIGTERM uvicorn stops accepting connections and drains in-flight requests (`timeout_graceful_shutdown=15`). The lifespan then cancels the engine, closes the collector and stops the load generator and every service instance (SIGTERM, then SIGKILL after 5 s). Finally it writes `control_plane_stopped` to the audit log and logs `Resilix stopped`.
  period), then uvicorn drains in-flight requests (`timeout_graceful_shutdown=15`).
* **Storage.** All state lives under `RESILIX_DATA_DIR`. The SQLite schema is migrated in place on start-up.

## 9. Evaluation harness

`scripts/evaluate.py` starts a fresh control plane per strategy:

| Strategy | Mode | Diagnoser |
|---|---|---|
| none | off | – |
| rules | auto | rules |
| llm | auto | llm |
| hybrid | auto | hybrid |

It runs a seeded plan of trials (fault × service) against each strategy. Each trial follows the same steps:

1. Wait for steady state.
2. Inject the fault.
3. Wait for the incident to end or time out (60 s).
4. Record the incident, actions, timings and the load generator's exact user-visible failures.
5. Clear the fault and wait for steady state again.

A fault-free quiet period measures false alarms. Metrics and caveats are in [RESULTS.md](../RESULTS.md).
