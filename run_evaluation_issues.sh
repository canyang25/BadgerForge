#!/usr/bin/env bash
set -euo pipefail

# Resolve script directory so PYTHONPATH is always set correctly
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

export PYTHONPATH=".:${PYTHONPATH:-}"
export PYTHONUNBUFFERED=1

CONCURRENCY="${CONCURRENCY:-2}"
DATASET="${DATASET:-terminal-bench/terminal-bench-2-1}"
AGENT="${AGENT:-lg_agent.agent:LGAgent}"
TRIALS="${TRIALS:-1}"

RUN_FOLDER="$(date +'%Y-%m-%d--%H-%M')"
export OKF_RUN_FOLDER="${OKF_RUN_FOLDER:-$RUN_FOLDER}"

# 4 failed tasks that directly test the recent prompt improvements
# (apt-get backgrounding, sed peek-hole reading, and over-engineering analysis scripts)
TASKS=(
  "terminal-bench/adaptive-rejection-sampler"
  "terminal-bench/agent"
  "terminal-bench/build-pov-ray"
  "terminal-bench/caffe-cifar-10"
  "terminal-bench/compile-compcert"
  "terminal-bench/db-wal-recovery"
  "terminal-bench/dna-assembly"
  "terminal-bench/feal-differential-cryptanalysis"
  "terminal-bench/feal-linear-cryptanalysis"
  "terminal-bench/gcode-to-text"
  "terminal-bench/llm-inference-batching-scheduler"
  "terminal-bench/mailman"
  "terminal-bench/qemu-alpine-ssh"
  "terminal-bench/qemu-startup"
  "terminal-bench/reshard-c4-data"
  "terminal-bench/sam-cell-seg"
  "terminal-bench/tune-mjcf"
)

TASK_ARGS=()
for task in "${TASKS[@]}"; do
  TASK_ARGS+=(-i "$task")
done

echo "=== Running Targeted Issue Evaluation (${#TASKS[@]} Tasks) ==="
echo "Dataset: $DATASET | Concurrency: $CONCURRENCY | Trials: $TRIALS"
echo "Tasks to evaluate:"
printf '  - %s\n' "${TASKS[@]}"

harbor run \
  -d "$DATASET" \
  -a "$AGENT" \
  -n "$CONCURRENCY" \
  -k "$TRIALS" \
  -y \
  ${TASK_ARGS[@]+"${TASK_ARGS[@]}"} \
  ${@+"$@"}

python3 "$SCRIPT_DIR/generate_report.py"

echo "Observability output: $SCRIPT_DIR/.okf/runs/$OKF_RUN_FOLDER"