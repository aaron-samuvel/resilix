# Contributing to Resilix

Thanks for your interest. Resilix is a self-healing control plane for
microservices that keeps the AI part on a short leash; contributions
that preserve that safety model are especially welcome.

## Before you start

- Open an issue first for anything larger than a small fix, so the
  approach can be agreed before code is written.
- Read `docs/architecture.md` and `docs/research.md` for the design,
  the detection/localisation method, and the safety model.

## Development

```bash
./scripts/setup.sh                       # Windows: .\scripts\setup.ps1 (Python 3.12+)
.venv/bin/python -m pytest -q            # unit + end-to-end integration tests
.venv/bin/ruff check resilix scripts tests
```

- Keep changes small and focused; one concern per pull request.
- Add or update tests for behaviour you change, and make sure CI passes
  (lint and tests on Python 3.12 and 3.13, plus the Docker smoke test).
- Do not commit secrets, `.env` files, or model weights.
- The safety model is not negotiable: the LLM never runs commands,
  remediation stays within the whitelisted playbook, and every action
  is verified and undone if recovery fails. A change that widens what
  the system can do to a service needs tests proving the new action is
  still verified, budgeted and reversible.
- If you change detection, diagnosis or remediation logic, update
  `RESULTS.md` or the relevant docs with how the numbers were
  produced — no unverified claims.

## Pull requests

Describe what changed, why, and how you verified it. Link the issue it
closes where one exists.
