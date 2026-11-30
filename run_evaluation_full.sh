#!/usr/bin/env bash
set -euo pipefail

# Resolve script directory so PYTHONPATH is always set correctly
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

export PYTHONPATH=".:${PYTHONPATH:-}"
export PYTHONUNBUFFERED=1

# Concurrency defaults to 2 for overnight reliability; can be overridden via CONCURRENCY=4
CONCURRENCY="${CONCURRENCY:-2}"
DATASET="${DATASET:-terminal-bench/terminal-bench-2-1}"
AGENT="${AGENT:-lg_agent.agent:LGAgent}"
TRIALS="${TRIALS:-1}"

RUN_FOLDER="$(date +'%Y-%m-%d--%H-%M')"
export OKF_RUN_FOLDER="${OKF_RUN_FOLDER:-$RUN_FOLDER}"

echo "=== Running Full Benchmark ==="
echo "Dataset: $DATASET | Concurrency: $CONCURRENCY | Trials: $TRIALS"
harbor run \
  -d "$DATASET" \
  -a "$AGENT" \
  -n "$CONCURRENCY" \
  -k "$TRIALS" \
  ${@+"$@"}

python3 "$SCRIPT_DIR/generate_report.py"

echo "Observability output: $SCRIPT_DIR/.okf/runs/$OKF_RUN_FOLDER"