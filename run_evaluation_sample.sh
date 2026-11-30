#!/usr/bin/env bash
set -euo pipefail

# Resolve script directory so PYTHONPATH is always set correctly
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

export PYTHONPATH=".:${PYTHONPATH:-}"

CONCURRENCY="${CONCURRENCY:-1}"
DATASET="${DATASET:-terminal-bench/terminal-bench-2-1}"
TASK="${TASK:-terminal-bench/dna-assembly}"
AGENT="${AGENT:-lg_agent.agent:LGAgent}"

RUN_FOLDER="$(date +'%Y-%m-%d--%H-%M')"
export OKF_RUN_FOLDER="${OKF_RUN_FOLDER:-$RUN_FOLDER}"

echo "=== Running DNA Assembly Task ==="
echo "Dataset: $DATASET | Task: $TASK | Concurrency: $CONCURRENCY"
harbor run \
  -d "$DATASET" \
  -a "$AGENT" \
  -i "$TASK" \
  -n "$CONCURRENCY" \
  ${@+"$@"}

python3 "$SCRIPT_DIR/generate_report.py"

echo "Observability output: $SCRIPT_DIR/.okf/runs/$OKF_RUN_FOLDER"