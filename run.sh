#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  uv venv .venv --python python3.13
  uv pip install --python .venv/bin/python -e '.[dev]'
fi
exec .venv/bin/python -m skilldex "$@"
