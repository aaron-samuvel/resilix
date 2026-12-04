#!/usr/bin/env bash
# Create a virtualenv and install pinned dependencies (Linux/macOS).
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${PYTHON:-python3}"
"$PY" -c 'import sys; assert sys.version_info >= (3, 12), "Python 3.12+ required"'
[ -d .venv ] || "$PY" -m venv .venv
.venv/bin/python -m pip install -q --upgrade pip
.venv/bin/python -m pip install -q -r requirements-dev.txt -r requirements-eval.txt
[ -f .env ] || cp .env.example .env
echo "ok: run ./scripts/run.sh then open http://127.0.0.1:7100/dashboard"
echo "optional: install Ollama and 'ollama pull llama3.2:3b' for DIAGNOSER=llm|hybrid"
