#!/bin/sh
# Unified entry: ./run.sh build|infer|annotate|iterate|evaluate [args]
set -eu
ROOT="$(cd "$(dirname "$0")" && pwd)"
PY="${AUDIT_PYTHON:-}"
if [ -z "$PY" ]; then
  if [ -x "$ROOT/.venv/bin/python" ]; then PY="$ROOT/.venv/bin/python"; else PY=python3; fi
fi
export PYTHONDONTWRITEBYTECODE=1
export PYTHONPATH="$ROOT/src${PYTHONPATH:+:$PYTHONPATH}"
exec "$PY" -B -m auditor.cli "$@"
