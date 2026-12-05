#!/usr/bin/env python3
"""
Test script to run the 'openssl-selfsigned-cert' task across agent combinations
using the parameterized LangGraph, Starter, and ADK agents.

Telemetry and Markdown run reports are logged to BadgerForge/experiment/.okf/runs/.
"""

import argparse
import datetime
import os
import subprocess
import sys
from pathlib import Path

EXPERIMENT_DIR = Path(__file__).resolve().parent
PROJECT_DIR = EXPERIMENT_DIR.parent
TASK_NAME = "terminal-bench/openssl-selfsigned-cert"
DATASET = "terminal-bench/terminal-bench-2-1"

INKLING_MODEL = os.environ.get("INKLING_MODEL", "inkling-2-mini")
QWEN_MODEL = os.environ.get("QWEN_MODEL", "qwen3.8-27b")

# The 12 experiment agent configurations
COMBINATIONS = [
    # 1. LangGraph Agent - Qwen baseline (dynamic reasoning)
    {
        "name": "lg_agent_current",
        "agent_module": "experiment.agents.lg.agent:Agent",
        "agent_type": "lang chain",
        "llm": QWEN_MODEL,
        "reasoning_effort": "dynamic",
    },
    # 2. LangGraph Agent - Qwen low reasoning
    {
        "name": "lg_agent_low",
        "agent_module": "experiment.agents.lg.agent:Agent",
        "agent_type": "lang chain",
        "llm": QWEN_MODEL,
        "reasoning_effort": "low",
    },
    # 3. LangGraph Agent - Qwen medium reasoning
    {
        "name": "lg_agent_medium",
        "agent_module": "experiment.agents.lg.agent:Agent",
        "agent_type": "lang chain",
        "llm": QWEN_MODEL,
        "reasoning_effort": "medium",
    },
    # 4. LangGraph Agent - Inkling 2 Mini (reasoning_effort = 0.01)
    {
        "name": "lg_agent_inkling_01",
        "agent_module": "experiment.agents.lg.agent:Agent",
        "agent_type": "lang chain",
        "llm": INKLING_MODEL,
        "reasoning_effort": 0.01,
    },
    # 5. LangGraph Agent - Inkling 2 Mini (reasoning_effort = 0.25)
    {
        "name": "lg_agent_inkling_25",
        "agent_module": "experiment.agents.lg.agent:Agent",
        "agent_type": "lang chain",
        "llm": INKLING_MODEL,
        "reasoning_effort": 0.25,
    },
    # 6. LangGraph Agent - Inkling 2 Mini (reasoning_effort = 0.50)
    {
        "name": "lg_agent_inkling_50",
        "agent_module": "experiment.agents.lg.agent:Agent",
        "agent_type": "lang chain",
        "llm": INKLING_MODEL,
        "reasoning_effort": 0.5,
    },
    # 7. LangGraph Agent - Inkling 2 Mini (reasoning_effort = 0.75)
    {
        "name": "lg_agent_inkling_75",
        "agent_module": "experiment.agents.lg.agent:Agent",
        "agent_type": "lang chain",
        "llm": INKLING_MODEL,
        "reasoning_effort": 0.75,
    },
    # 8. LangGraph Agent - Inkling 2 Mini (reasoning_effort = 0.90)
    {
        "name": "lg_agent_inkling_90",
        "agent_module": "experiment.agents.lg.agent:Agent",
        "agent_type": "lang chain",
        "llm": INKLING_MODEL,
        "reasoning_effort": 0.9,
    },
    # 9. LangGraph Agent - Inkling 2 Mini (reasoning_effort = 0.99)
    {
        "name": "lg_agent_inkling_99",
        "agent_module": "experiment.agents.lg.agent:Agent",
        "agent_type": "lang chain",
        "llm": INKLING_MODEL,
        "reasoning_effort": 0.99,
    },
    # 7. Starter Agent - Qwen low reasoning
    {
        "name": "starter_qwen_low",
        "agent_module": "experiment.agents.starter.agent:Agent",
        "agent_type": "starter",
        "llm": QWEN_MODEL,
        "reasoning_effort": "low",
    },
    # 8. Starter Agent - Qwen medium reasoning
    {
        "name": "starter_qwen_medium",
        "agent_module": "experiment.agents.starter.agent:Agent",
        "agent_type": "starter",
        "llm": QWEN_MODEL,
        "reasoning_effort": "medium",
    },
    # 9. Starter Agent - Qwen xhigh reasoning
    {
        "name": "starter_qwen_xhigh",
        "agent_module": "experiment.agents.starter.agent:Agent",
        "agent_type": "starter",
        "llm": QWEN_MODEL,
        "reasoning_effort": "xhigh",
    },
    # 13. Starter Agent - Inkling 2 Mini (reasoning_effort = 0.01)
    {
        "name": "starter_inkling_01",
        "agent_module": "experiment.agents.starter.agent:Agent",
        "agent_type": "starter",
        "llm": INKLING_MODEL,
        "reasoning_effort": 0.01,
    },
    # 14. Starter Agent - Inkling 2 Mini (reasoning_effort = 0.25)
    {
        "name": "starter_inkling_25",
        "agent_module": "experiment.agents.starter.agent:Agent",
        "agent_type": "starter",
        "llm": INKLING_MODEL,
        "reasoning_effort": 0.25,
    },
    # 15. Starter Agent - Inkling 2 Mini (reasoning_effort = 0.50)
    {
        "name": "starter_inkling_50",
        "agent_module": "experiment.agents.starter.agent:Agent",
        "agent_type": "starter",
        "llm": INKLING_MODEL,
        "reasoning_effort": 0.5,
    },
    # 16. Starter Agent - Inkling 2 Mini (reasoning_effort = 0.75)
    {
        "name": "starter_inkling_75",
        "agent_module": "experiment.agents.starter.agent:Agent",
        "agent_type": "starter",
        "llm": INKLING_MODEL,
        "reasoning_effort": 0.75,
    },
    # 17. Starter Agent - Inkling 2 Mini (reasoning_effort = 0.90)
    {
        "name": "starter_inkling_90",
        "agent_module": "experiment.agents.starter.agent:Agent",
        "agent_type": "starter",
        "llm": INKLING_MODEL,
        "reasoning_effort": 0.9,
    },
    # 18. Starter Agent - Inkling 2 Mini (reasoning_effort = 0.99)
    {
        "name": "starter_inkling_99",
        "agent_module": "experiment.agents.starter.agent:Agent",
        "agent_type": "starter",
        "llm": INKLING_MODEL,
        "reasoning_effort": 0.99,
    },
    # 13. ADK Agent - Qwen low reasoning
    {
        "name": "adk_qwen_low",
        "agent_module": "experiment.agents.adk.agent:Agent",
        "agent_type": "adk",
        "llm": QWEN_MODEL,
        "reasoning_effort": "low",
    },
    # 14. ADK Agent - Qwen medium reasoning
    {
        "name": "adk_qwen_medium",
        "agent_module": "experiment.agents.adk.agent:Agent",
        "agent_type": "adk",
        "llm": QWEN_MODEL,
        "reasoning_effort": "medium",
    },
    # 21. ADK Agent - Inkling 2 Mini (reasoning_effort = 0.01)
    {
        "name": "adk_inkling_01",
        "agent_module": "experiment.agents.adk.agent:Agent",
        "agent_type": "adk",
        "llm": INKLING_MODEL,
        "reasoning_effort": 0.01,
    },
    # 22. ADK Agent - Inkling 2 Mini (reasoning_effort = 0.25)
    {
        "name": "adk_inkling_25",
        "agent_module": "experiment.agents.adk.agent:Agent",
        "agent_type": "adk",
        "llm": INKLING_MODEL,
        "reasoning_effort": 0.25,
    },
    # 23. ADK Agent - Inkling 2 Mini (reasoning_effort = 0.50)
    {
        "name": "adk_inkling_50",
        "agent_module": "experiment.agents.adk.agent:Agent",
        "agent_type": "adk",
        "llm": INKLING_MODEL,
        "reasoning_effort": 0.5,
    },
    # 24. ADK Agent - Inkling 2 Mini (reasoning_effort = 0.75)
    {
        "name": "adk_inkling_75",
        "agent_module": "experiment.agents.adk.agent:Agent",
        "agent_type": "adk",
        "llm": INKLING_MODEL,
        "reasoning_effort": 0.75,
    },
    # 25. ADK Agent - Inkling 2 Mini (reasoning_effort = 0.90)
    {
        "name": "adk_inkling_90",
        "agent_module": "experiment.agents.adk.agent:Agent",
        "agent_type": "adk",
        "llm": INKLING_MODEL,
        "reasoning_effort": 0.9,
    },
    # 26. ADK Agent - Inkling 2 Mini (reasoning_effort = 0.99)
    {
        "name": "adk_inkling_99",
        "agent_module": "experiment.agents.adk.agent:Agent",
        "agent_type": "adk",
        "llm": INKLING_MODEL,
        "reasoning_effort": 0.99,
    },
]


def run_combination(config: dict, concurrency: int = 1, trials: int = 1, dry_run: bool = False) -> int:
    agent_name = config["name"]
    timestamp_str = datetime.datetime.now().strftime("%Y-%m-%d--%H-%M")
    run_folder = f"{timestamp_str}--{agent_name}"

    env = os.environ.copy()
    env["PYTHONPATH"] = f"{PROJECT_DIR}:{env.get('PYTHONPATH', '')}"
    env["PYTHONUNBUFFERED"] = "1"
    env["OKF_DIR"] = str(EXPERIMENT_DIR / ".okf")

    gateway_base_url = (
        env.get("LLM_BASE_URL")
        or env.get("OPENAI_BASE_URL")
        or "https://llm-gw01.doit.wisc.edu/v1"
    )
    env["OPENAI_BASE_URL"] = gateway_base_url
    env["LLM_BASE_URL"] = gateway_base_url
    api_key = (
        env.get("OPENAI_API_KEY")
        or env.get("OPEN_API_KEY")
        or env.get("LLM_API_KEY")
        or env.get("BADGERBRAIN_API_KEY")
        or env.get("API_KEY")
    )
    if api_key:
        env["OPENAI_API_KEY"] = api_key
        env["OPEN_API_KEY"] = api_key
        env["LLM_API_KEY"] = api_key
    env["OKF_RUN_FOLDER"] = run_folder
    env["EXPERIMENT_AGENT_NAME"] = agent_name
    env["EXPERIMENT_LLM"] = str(config["llm"])
    env["EXPERIMENT_REASONING_EFFORT"] = str(config["reasoning_effort"])
    env["LLM_MODEL"] = str(config["llm"])
    env["OPENAI_MODEL"] = str(config["llm"])
    env["REASONING_EFFORT"] = str(config["reasoning_effort"])

    cmd = [
        "harbor", "run",
        "-d", DATASET,
        "-a", config["agent_module"],
        "-i", TASK_NAME,
        "-n", str(concurrency),
        "-k", str(trials),
        "-y",
    ]

    print("\n" + "=" * 70)
    print(f"RUNNING: {agent_name}")
    print(f"Type: {config['agent_type']} | LLM: {config['llm']} | Reasoning: {config['reasoning_effort']}")
    print(f"Run folder: {EXPERIMENT_DIR / '.okf' / 'runs' / run_folder}")
    print(f"Command: {' '.join(cmd)}")
    print("=" * 70 + "\n")

    if dry_run:
        print("[DRY RUN] Skipping command execution.")
        return 0

    result = subprocess.run(cmd, cwd=PROJECT_DIR, env=env)
    return result.returncode


def main():
    parser = argparse.ArgumentParser(description="Test experiment runs on openssl-selfsigned-cert.")
    parser.add_argument("--filter", "-f", type=str, default="", help="Filter combinations by name substring")
    parser.add_argument("--concurrency", "-n", type=int, default=1, help="Concurrency for harbor run (default: 1)")
    parser.add_argument("--trials", "-k", type=int, default=1, help="Trials per task (default: 1)")
    parser.add_argument("--dry-run", action="store_true", help="Print configurations without executing harbor")
    args = parser.parse_args()

    targets = [c for c in COMBINATIONS if args.filter.lower() in c["name"].lower()]
    if not targets:
        print(f"No agent combinations matched filter: '{args.filter}'")
        sys.exit(1)

    print(f"Found {len(targets)} matching agent configurations to test.")
    exit_codes = {}
    for cfg in targets:
        rc = run_combination(cfg, concurrency=args.concurrency, trials=args.trials, dry_run=args.dry_run)
        exit_codes[cfg["name"]] = rc

    print("\n" + "=" * 70)
    print("EXPERIMENT SUMMARY:")
    for name, code in exit_codes.items():
        status = "OK" if code == 0 else f"EXIT {code}"
        print(f"  - {name:30s}: {status}")
    print(f"\nTelemetry index updated at: {EXPERIMENT_DIR / '.okf' / 'runs' / 'index.md'}")
    print("=" * 70)


if __name__ == "__main__":
    main()