#!/usr/bin/env bash
# Offline serve smoke test for the SPARK entry (no Docker, no model key).
#
# Builds (or refreshes) a venv under /tmp/spark-serve-smoke that mirrors the
# submission.yaml install command, then runs scripts/serve_smoke.py from it:
# serve.py is started with a dummy model env, driven through one task over
# the WebSocket protocol against a local dummy model endpoint that always
# fails, and checked to bind, speak the protocol, attempt the model call,
# degrade cleanly, and keep serving. Exit code 0 means every check passed.
#
# Usage:
#   scripts/serve_smoke.sh [extra serve_smoke.py args...]
#
# Environment:
#   SPARK_SMOKE_VENV  venv directory to build/refresh
#                    (default /tmp/spark-serve-smoke/venv)
#   SPARK_PYTHON      use this interpreter instead of building a venv
#
# What "good" looks like: the run ends with
#   RESULT: PASS (7/7 checks)
# including "clean end: received 'done'" -- the pipeline wraps up on its step
# budget even though the model endpoint returns HTTP 500 forever.

set -euo pipefail

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
venv="${SPARK_SMOKE_VENV:-/tmp/spark-serve-smoke/venv}"

if [[ -n "${SPARK_PYTHON:-}" ]]; then
  py="$SPARK_PYTHON"
  echo "==> using SPARK_PYTHON: $py"
else
  # Mirror the submission.yaml install command under /tmp (the real build
  # runs it against /opt/harness as root in the builder container).
  echo "==> (re)building $venv from requirements.txt (mirrors install)"
  if command -v uv >/dev/null 2>&1; then
    uv venv --python 3.12 "$venv"
    uv pip install --python "$venv/bin/python" -r "$repo/requirements.txt"
  else
    # Fallback for machines without uv; fine for a local smoke (the real
    # build requires uv).
    python3 -m venv "$venv"
    "$venv/bin/python" -m pip install -q -r "$repo/requirements.txt"
  fi
  py="$venv/bin/python"
fi

echo "==> serve python: $py ($("$py" --version 2>&1))"
exec "$py" "$repo/scripts/serve_smoke.py" --python "$py" --repo "$repo" "$@"
