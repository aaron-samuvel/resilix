#!/usr/bin/env bash
# Start the control plane; it supervises the demo services and load generator itself.
set -euo pipefail
cd "$(dirname "$0")/.."
exec .venv/bin/python -m resilix.app "$@"
