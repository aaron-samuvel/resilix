# Resilix

**An AI-driven self-healing framework for microservice architectures.**

[![CI](https://github.com/aaron-samuvel/resilix/actions/workflows/ci.yml/badge.svg)](https://github.com/aaron-samuvel/resilix/actions/workflows/ci.yml)
· [Project site with incident replay](https://aaron-samuvel.github.io/resilix/) · [Architecture](docs/architecture.md) · [Research notes](docs/research.md) · [Results](RESULTS.md)

Resilix is a control plane that keeps a set of microservices healthy without a human in the loop, and it keeps the AI part on
a short leash:

1. **Detect.** It watches health probes, latency and error metrics, memory and error logs, using robust EWMA z-scores with absolute floors.
2. **Localise.** It builds the live call graph from trace spans and ranks the root-cause service. Errors are split into self-originated
   and propagated, and latency into exclusive and inclusive.
3. **Diagnose.** A rules engine, or a **local LLM** through Ollama, classifies the fault into one of six classes. A fixed table maps each
   class to allowed actions. **The LLM never runs commands**, and invalid answers fall back to the rules.
4. **Remediate.** It runs a whitelisted playbook: `restart`, `rollback_config`, `scale`, `circuit_break`, `clear_cache` and `throttle`.
   After each action it **verifies** recovery. If recovery fails, the action is **undone** and the next candidate is tried, under
   cooldowns, an hourly budget and a per-incident cap. Modes are `auto`, `approval`, `dry_run` and `off`.
5. **Prove it.** A chaos module (crash, latency, error burst, memory leak, dependency down, bad config) plus an evaluation harness measure
   detection rate, false alarms, MTTD, top-1/top-3 localisation, remediation success, MTTR and user-visible failed requests. It compares
   no healing, rule-based, LLM and hybrid strategies.

It runs as **plain Python processes on an 8 GB laptop** (about 360 MB RAM measured for the control plane, four services and the load generator). Docker is optional.

## Quick start

```bash
git clone https://github.com/aaron-samuvel/resilix && cd resilix
./scripts/setup.sh          # Windows PowerShell: .\scripts\setup.ps1   (Python 3.12+)
./scripts/run.sh            # Windows PowerShell: .\scripts\run.ps1
```

Open <http://127.0.0.1:7100/dashboard> to see the live service map, the service tiles and incidents (with approve and reject buttons).
Pick a fault and click **Inject**, and the incident appears and heals in about 5–20 s. You can do the same from the CLI:

```bash
.venv/bin/python -m resilix.cli inject crash payments
.venv/bin/python -m resilix.cli status
.venv/bin/python -m resilix.cli incidents
```

**Optional AI diagnosis.** Install [Ollama](https://ollama.com), run `ollama pull llama3.2:3b` and set `DIAGNOSER=hybrid` (or `llm`) in `.env`.
Without Ollama everything works on rules, and if the LLM is unreachable, Resilix falls back to the rules automatically.

**Docker (optional).** `docker compose up --build` starts one container. The control plane supervises the demo services inside it. When
it is reached from outside the container, writes need `API_KEYS` to be set.

## The demo system

```
loadgen ──> gateway ──> orders ──> payments ··> bank (external)
               │          │  └──> inventory ··> db (external)
               └──────────┴──────> inventory
```

There are four small FastAPI services: `gateway`, `orders`, `inventory` and `payments`. Each one is a separate process with tracing
middleware, `/health`, `/metrics`, `/spans` and token-protected admin endpoints. A load generator sends steady user traffic and counts
every failed user request exactly. Ports are `BASE+1..4` for the services, `BASE+9` for the load generator, and `BASE+11` and up for replicas.

## Safety model

| Guardrail | Default |
|---|---|
| Whitelisted actions only, validated against the topology. There is no shell and no free-form command. | always |
| LLM output is a fault class, mapped through a fixed table. The service comes from the localiser, not the LLM. | always |
| Verification after each action: every service must be clean for `VERIFY_TICKS`, with fail-fast after `VERIFY_FAIL_FAST_S`. | 3 ticks / 10 s |
| Automatic undo of reversible actions that did not help | on |
| Cooldown per (service, action) | `COOLDOWN_S=30` |
| Max actions per incident / per hour | `3` / `30` |
| Modes: `auto`, `approval` (human approves the plan), `dry_run` (propose only), `off` (observe only) | `MODE=auto` |
| API keys with `admin` and `viewer` roles. With no keys, writes are allowed only from localhost. | `API_KEYS=` |
| Hash-chained audit log of every action, approval, mode change and chaos injection, with `GET /api/audit/verify` | always |

## API

| Method & path | What it does |
|---|---|
| `GET /live`, `/ready`, `/health` | Probes. |
| `GET /api/status` | Mode, per-service signals and anomalies, call graph, active incident. |
| `GET /api/services`, `/api/graph` | Process table, raw signals and baselines; call graph edges. |
| `GET /api/incidents`, `/api/incidents/{id}` | Incidents with ranking, evidence, diagnosis, actions and timeline. |
| `POST /api/incidents/{id}/approve` or `/reject` | Decide on a plan in approval mode. |
| `GET/PUT /api/mode` | Get or set `auto`, `approval`, `dry_run` or `off`. |
| `GET /api/playbook` | The allowed actions. |
| `POST /api/actions` | Run a manual playbook action (validated, audited, counts toward the budget). |
| `GET /api/config/{service}` | Versioned config history, with known-good markers. |
| `GET /api/chaos`, `POST /api/chaos/inject`, `POST /api/chaos/clear` | Fault injection. `ENABLE_CHAOS=false` turns it off. |
| `GET /api/audit`, `/api/audit/verify` | Audit log entries and chain verification. |
| `GET /metrics`, `/metrics/prometheus` | JSON and Prometheus metrics. |
| `GET /dashboard` | Live dashboard. |

Authenticate with `Authorization: Bearer <key>` or `X-API-Key: <key>`. Configuration is in [.env.example](.env.example). Every setting
is validated at start-up, and an invalid setting makes the process exit with code 2 and a clear message.

## Results

<!-- RESULTS:START -->
Measured on 192 fault-injection trials (48 per strategy, 6 fault types), full tables in [RESULTS.md](RESULTS.md):

| | no healing | rule-based | AI (LLM) | hybrid |
|---|---|---|---|---|
| recovered within 60 s | 0.0% | 100.0% | 100.0% | 100.0% |
| detection · top-1 · top-3 | 100.0% · 100.0% · 100.0% | 100.0% · 100.0% · 100.0% | 100.0% · 100.0% · 100.0% | 100.0% · 100.0% · 100.0% |
| MTTD median | 1.25 s | 1.87 s | 1.61 s | 1.92 s |
| MTTR median | – | 9.43 s | 18.92 s | 12.14 s |
| first action correct | – | 83.3% | 100.0% | 100.0% |
| false alarms (120 s fault-free each) | 0 | 0 | 0 | 0 |

This is a small synthetic system and the faults are the ones the playbook was built for; read the caveats in RESULTS.md.
<!-- RESULTS:END -->

Full tables, per-fault numbers, charts and caveats are in [RESULTS.md](RESULTS.md). Recorded incidents can be replayed on the
[project site](https://aaron-samuvel.github.io/resilix/#replay).

## Reproduce

```bash
.venv/bin/python scripts/evaluate.py --trials 8 --strategies rules,hybrid,llm,none --quiet-s 120 --fresh
.venv/bin/python scripts/make_charts.py
.venv/bin/python scripts/live_feature_check.py      # every feature end to end against real processes
```

## Tests

```bash
.venv/bin/python -m pytest -q        # unit tests plus end-to-end integration tests (real processes, real faults)
.venv/bin/ruff check resilix scripts tests
```

CI runs lint and tests on Python 3.12 and 3.13. It also builds the Docker image and smoke-tests it: probes, auth, a crash is detected,
the service is restarted and the fix verified, then a graceful stop.

## Project layout

```
resilix/            control plane: app, engine, collector, detect, localize, diagnose, playbook, supervisor, chaos, store, cli
resilix/demo/       demo microservices + load generator
resilix/static/     dashboard
scripts/            setup/run (sh + ps1), evaluate, make_charts, build_site_data, live_feature_check
docs/               research notes and architecture
results/            measured results (CSV/JSON/charts) and recorded incidents
site/               GitHub Pages site
```

## Licence

MIT. See [LICENSE](LICENSE).
