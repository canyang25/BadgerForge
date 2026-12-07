"""scripts/run_full.sh takes its job settings from configs/run.yaml.

The submission runs each task at twice its own agent time limit, capped at
60 minutes (the Badger Code per-task cap). Harbor caps before multiplying:
min(limit, max_timeout_sec) x agent_timeout_multiplier. These tests pin both
the arithmetic and that every new job (full or subset) gets the file, since
passing --agent on the command line would replace the config's agent entry
and silently drop its cap.
"""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).parent.parent
RUN_FULL = REPO / "scripts" / "run_full.sh"


def load(name):
    return yaml.safe_load((REPO / "configs" / name).read_text())


def agent_limit_min(config, task_limit_min):
    """Harbor 0.24's rule (trial.py, _resolve_timeout_sec) on one task limit."""
    agent = config["agents"][0]
    cap = agent.get("max_timeout_sec")
    base = min(task_limit_min * 60, cap if cap is not None else float("inf"))
    return base * config.get("agent_timeout_multiplier", 1.0) / 60


def test_twice_the_limit_never_over_an_hour():
    config = load("run.yaml")
    assert config["agents"][0]["import_path"] == "agent.agent:BaselineAgent"
    # Our task limits: 15, 20, 30 and 60 minutes; a few are longer still.
    got = {m: agent_limit_min(config, m) for m in (15, 20, 30, 60, 200)}
    assert got == {15: 30, 20: 40, 30: 60, 60: 60, 200: 60}


def test_the_1x_config_keeps_each_tasks_own_limit():
    config = load("run-1x.yaml")
    assert config["agents"][0]["import_path"] == "agent.agent:BaselineAgent"
    assert [agent_limit_min(config, m) for m in (15, 60)] == [15, 60]


@pytest.mark.parametrize("name, import_path, limits", [
    ("run-tool.yaml", "agent.tool_agent:ToolCallAgent", {15: 30, 20: 40, 27: 54, 30: 54, 60: 54, 200: 54}),
    ("run-tool-1x.yaml", "agent.tool_agent:ToolCallAgent", {15: 15, 20: 20, 30: 30, 60: 60, 200: 200}),
])
def test_the_tool_agent_configs(name, import_path, limits):
    config = load(name)
    assert config["agents"][0]["import_path"] == import_path
    assert {m: agent_limit_min(config, m) for m in limits} == limits


def launch(tmp_path, *args, **extra_env):
    """Run run_full.sh with a fake harbor that records its arguments."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    harbor = bin_dir / "harbor"
    harbor.write_text('#!/usr/bin/env bash\necho "$@" > "$HARBOR_ARGS"\n')
    harbor.chmod(0o755)
    (tmp_path / "env").write_text("LLM_MODEL=m1\n")
    tasks = tmp_path / "tasks"
    (tasks / "regex-log").mkdir(parents=True, exist_ok=True)
    env = {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "HOME": str(tmp_path),
        "ENV_FILE": str(tmp_path / "env"),
        "HARBOR_ARGS": str(tmp_path / "harbor-args"),
        "TB_TASKS": str(tasks),
        **extra_env,
    }
    r = subprocess.run(["bash", str(RUN_FULL), *args], env=env, capture_output=True, text=True)
    recorded = tmp_path / "harbor-args"
    return r, recorded.read_text().split() if recorded.exists() else []


def test_a_full_run_uses_the_config(tmp_path):
    r, args = launch(tmp_path)
    assert r.returncode == 0, r.stderr
    assert args[args.index("-c") + 1] == "configs/run.yaml"
    assert "--agent" not in args


def test_a_subset_uses_the_config(tmp_path):
    r, args = launch(tmp_path, "subset", "jobs/x", "regex-log")
    assert r.returncode == 0, r.stderr
    assert args[args.index("-c") + 1] == "configs/run.yaml"
    assert "--agent" not in args and args[args.index("-i") + 1] == "regex-log"


def test_run_config_selects_another_file(tmp_path):
    r, args = launch(tmp_path, "subset", "jobs/x", "regex-log", RUN_CONFIG="configs/run-1x.yaml")
    assert r.returncode == 0, r.stderr
    assert args[args.index("-c") + 1] == "configs/run-1x.yaml"


def test_a_missing_config_stops_before_harbor(tmp_path):
    r, args = launch(tmp_path, RUN_CONFIG="configs/nope.yaml")
    assert r.returncode != 0 and "configs/nope.yaml" in r.stderr
    assert args == []


@pytest.mark.skipif(shutil.which("harbor") is None, reason="harbor not installed")
def test_harbor_itself_resolves_the_cap(tmp_path):
    """Ask the installed harbor what it would run, with the subset's flags."""
    out = subprocess.run(
        ["harbor", "run", "-p", str(tmp_path), "-i", "regex-log", "-c", "configs/run.yaml",
         "-k", "1", "-n", "2", "-o", str(tmp_path / "jobs"), "--print-config"],
        cwd=REPO, capture_output=True, text=True, check=True,
    ).stdout
    config = json.loads(out[out.index("{"):])
    assert config["agent_timeout_multiplier"] == 2
    # Newer harbor versions print every agent field, so check only the two we set.
    (agent,) = config["agents"]
    assert agent["import_path"] == "agent.agent:BaselineAgent"
    assert agent["max_timeout_sec"] == 1800
