#!/usr/bin/env bash
set -euo pipefail

# Resolve directories relative to BadgerForge
EXPERIMENT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "$EXPERIMENT_DIR/.." && pwd)"
cd "$PROJECT_DIR"

export PYTHONPATH=".:${PYTHONPATH:-}"
export PYTHONUNBUFFERED=1
export OKF_DIR="$EXPERIMENT_DIR/.okf"
mkdir -p "$OKF_DIR/runs"

export OPENAI_BASE_URL="${OPENAI_BASE_URL:-${LLM_BASE_URL:-https://llm-gw01.doit.wisc.edu/v1}}"
export LLM_BASE_URL="$OPENAI_BASE_URL"
API_KEY="${OPENAI_API_KEY:-${OPEN_API_KEY:-${LLM_API_KEY:-${BADGERBRAIN_API_KEY:-${API_KEY:-}}}}}"
if [ -n "$API_KEY" ]; then
  export OPENAI_API_KEY="$API_KEY"
  export OPEN_API_KEY="$API_KEY"
  export LLM_API_KEY="$API_KEY"
fi

INKLING_MODEL="${INKLING_MODEL:-inkling-2-mini}"
QWEN_MODEL="${QWEN_MODEL:-qwen3.8-27b}"

CONCURRENCY="${CONCURRENCY:-2}"
DATASET="${DATASET:-terminal-bench/terminal-bench-2-1}"
TRIALS="${TRIALS:-1}"

# Tasks from BadgerForge/run_evaluation_issues.sh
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
  "terminal-bench/reshard-c4-data"
  "terminal-bench/sam-cell-seg"
  "terminal-bench/tune-mjcf"
)

ALL_CONFIGS=(
  # LangGraph Agent - Qwen
  # "lg_agent_current|experiment.agents.lg.agent:Agent|${QWEN_MODEL}|dynamic"
  # "lg_agent_low|experiment.agents.lg.agent:Agent|${QWEN_MODEL}|low"
  # "lg_agent_medium|experiment.agents.lg.agent:Agent|${QWEN_MODEL}|medium"
  #  "lg_agent_xhigh|experiment.agents.lg.agent:Agent|${QWEN_MODEL}|xhigh"

  # Starter Agent - Qwen
  #  "starter_qwen_low|experiment.agents.starter.agent:Agent|${QWEN_MODEL}|low"
  #  "starter_qwen_medium|experiment.agents.starter.agent:Agent|${QWEN_MODEL}|medium"
   # "starter_qwen_xhigh|experiment.agents.starter.agent:Agent|${QWEN_MODEL}|xhigh"

  # ADK Agent - Qwen
  # "adk_qwen_low|experiment.agents.adk.agent:Agent|${QWEN_MODEL}|low"
  "adk_qwen_medium|experiment.agents.adk.agent:Agent|${QWEN_MODEL}|medium"
  "adk_qwen_xhigh|experiment.agents.adk.agent:Agent|${QWEN_MODEL}|xhigh"

  # LangGraph Agent - Inkling
  "lg_agent_inkling_01|experiment.agents.lg.agent:Agent|${INKLING_MODEL}|0.01"
  "lg_agent_inkling_25|experiment.agents.lg.agent:Agent|${INKLING_MODEL}|0.25"
  "lg_agent_inkling_50|experiment.agents.lg.agent:Agent|${INKLING_MODEL}|0.5"
  "lg_agent_inkling_75|experiment.agents.lg.agent:Agent|${INKLING_MODEL}|0.75"
  "lg_agent_inkling_90|experiment.agents.lg.agent:Agent|${INKLING_MODEL}|0.9"
  "lg_agent_inkling_99|experiment.agents.lg.agent:Agent|${INKLING_MODEL}|0.99"

  # Starter Agent - Inkling
  "starter_inkling_01|experiment.agents.starter.agent:Agent|${INKLING_MODEL}|0.01"
  "starter_inkling_25|experiment.agents.starter.agent:Agent|${INKLING_MODEL}|0.25"
  "starter_inkling_50|experiment.agents.starter.agent:Agent|${INKLING_MODEL}|0.5"
  "starter_inkling_75|experiment.agents.starter.agent:Agent|${INKLING_MODEL}|0.75"
  "starter_inkling_90|experiment.agents.starter.agent:Agent|${INKLING_MODEL}|0.9"
  "starter_inkling_99|experiment.agents.starter.agent:Agent|${INKLING_MODEL}|0.99"

  # ADK Agent - Inkling
  "adk_inkling_01|experiment.agents.adk.agent:Agent|${INKLING_MODEL}|0.01"
  "adk_inkling_25|experiment.agents.adk.agent:Agent|${INKLING_MODEL}|0.25"
  "adk_inkling_50|experiment.agents.adk.agent:Agent|${INKLING_MODEL}|0.5"
  "adk_inkling_75|experiment.agents.adk.agent:Agent|${INKLING_MODEL}|0.75"
  "adk_inkling_90|experiment.agents.adk.agent:Agent|${INKLING_MODEL}|0.9"
  "adk_inkling_99|experiment.agents.adk.agent:Agent|${INKLING_MODEL}|0.99"
)

# Allow overriding agents via TARGET_AGENTS env var or run all by default
CONFIGS_TO_RUN=("${TARGET_AGENTS[@]:-${ALL_CONFIGS[@]}}")
if [ -n "${FILTER:-}" ]; then
  FILTERED=()
  for c in "${CONFIGS_TO_RUN[@]}"; do
    if [[ "$c" =~ $FILTER ]]; then
      FILTERED+=("$c")
    fi
  done
  CONFIGS_TO_RUN=("${FILTERED[@]}")
fi

TASK_ARGS=()
for task in "${TASKS[@]}"; do
  TASK_ARGS+=(-i "$task")
done

for ENTRY in "${CONFIGS_TO_RUN[@]}"; do
  if [[ "$ENTRY" == *"|"* ]]; then
    IFS='|' read -r AGENT_NAME AGENT_MODULE AGENT_LLM AGENT_EFFORT <<< "$ENTRY"
  else
    AGENT_MODULE="$ENTRY"
    AGENT_NAME="$(echo "$ENTRY" | awk -F'.' '{print $(NF-1)}')"
    AGENT_LLM="${EXPERIMENT_LLM:-$QWEN_MODEL}"
    AGENT_EFFORT="${EXPERIMENT_REASONING_EFFORT:-${REASONING_EFFORT:-medium}}"
  fi

  RUN_FOLDER="$(date +'%Y-%m-%d--%H-%M')--${AGENT_NAME}"
  export OKF_RUN_FOLDER="$RUN_FOLDER"
  export EXPERIMENT_AGENT_NAME="$AGENT_NAME"
  export EXPERIMENT_LLM="$AGENT_LLM"
  export LLM_MODEL="$AGENT_LLM"
  export OPENAI_MODEL="$AGENT_LLM"
  export EXPERIMENT_REASONING_EFFORT="$AGENT_EFFORT"
  export REASONING_EFFORT="$AGENT_EFFORT"

  echo "============================================================"
  echo "Running Experiment for Agent: $AGENT_NAME ($AGENT_MODULE)"
  echo "LLM: $AGENT_LLM | Reasoning Effort: $AGENT_EFFORT"
  echo "Output Run Folder: $EXPERIMENT_DIR/.okf/runs/$RUN_FOLDER"
  echo "============================================================"

  harbor run \
    -d "$DATASET" \
    -a "$AGENT_MODULE" \
    -n "$CONCURRENCY" \
    -k "$TRIALS" \
    -y \
    ${TASK_ARGS[@]+"${TASK_ARGS[@]}"} \
    ${@+"$@"} || true
done

echo "=== All experiment runs completed and reports generated ==="