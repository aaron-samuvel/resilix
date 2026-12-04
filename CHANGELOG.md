# Changelog

## 0.1.0 — 2026-12-04

First release.

- Control plane with a MAPE-K healing loop: collector, robust EWMA detector, trace-graph localiser, rules / LLM / hybrid diagnosers,
  whitelisted playbook, verification with automatic undo, cooldowns, per-incident and hourly budgets.
- Modes: `auto`, `approval`, `dry_run`, `off`.
- Demo system: four FastAPI services plus a load generator, run as plain processes under a supervisor.
- Chaos module: crash, latency, error burst, memory leak, dependency down, bad config.
- Operations: REST API with admin and viewer API keys, dashboard, CLI, hash-chained audit log, Prometheus metrics, JSON logs,
  probes, graceful shutdown, strict config validation, SQLite with versioned migrations, Dockerfile and Compose.
- Evaluation harness (no healing / rules / LLM / hybrid), charts, live feature check, and a GitHub Pages site with incident replay.
- Evaluation results (192 fault-injection trials, four strategies), `RESULTS.md`, charts and site data. `evaluate.py --shard` runs parts of the trial sequence in parallel.
