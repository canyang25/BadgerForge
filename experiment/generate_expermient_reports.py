#!/usr/bin/env python3
"""
Generate aggregated experiment reports from run markdown logs in BadgerForge/experiment/.okf/runs.

Includes experimental parameters (agent name, agent type, LLM model, reasoning effort)
across summary, detail, and issue reports.
"""

import argparse
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Set


def parse_md_file(filepath: str) -> Dict[str, Any]:
    """Parse an experiment run markdown report file."""
    with open(filepath, "r", encoding="utf-8", errors="replace") as f:
        content = f.read()

    task_match = re.search(r"# Run Report:\s*(.*)", content)
    task_name = task_match.group(1).strip() if task_match else "Unknown"

    run_id_match = re.search(r"- \*\*Run ID:\*\*\s*`?([^\n`]+)`?", content)
    run_id = (
        run_id_match.group(1).strip()
        if run_id_match
        else Path(filepath).stem
    )

    timestamp_match = re.search(r"- \*\*Timestamp:\*\*\s*(.*)", content)
    timestamp_str = timestamp_match.group(1).strip() if timestamp_match else ""
    timestamp = datetime.min
    if timestamp_str:
        # Normalize ISO formats
        iso_norm = timestamp_str.replace("Z", "+00:00")
        try:
            timestamp = datetime.fromisoformat(iso_norm)
            if timestamp.tzinfo is None:
                timestamp = timestamp.replace(tzinfo=timezone.utc)
        except Exception:
            for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d--%H-%M"):
                try:
                    timestamp = datetime.strptime(timestamp_str, fmt).replace(tzinfo=timezone.utc)
                    break
                except Exception:
                    continue

    agent_match = re.search(r"- \*\*Agent Name:\*\*\s*`?([^\n`]+)`?", content)
    agent_name = agent_match.group(1).strip() if agent_match else "unknown_agent"

    type_match = re.search(r"- \*\*Agent Type:\*\*\s*`?([^\n`]+)`?", content)
    agent_type = type_match.group(1).strip() if type_match else "lang chain"

    llm_match = re.search(r"- \*\*(?:LLM|Model Name|Model):\*\*\s*`?([^\n`]+)`?", content)
    llm = llm_match.group(1).strip() if llm_match else "unknown_model"

    reasoning_match = re.search(
        r"- \*\*(?:Reasoning Level|Reasoning Effort|Reasoning):\*\*\s*`?([^\n`]+)`?", content
    )
    reasoning_effort = reasoning_match.group(1).strip() if reasoning_match else "dynamic"

    status_match = re.search(r"- \*\*Status:\*\*\s*`?([^\n`]+)`?", content)
    status = status_match.group(1).strip() if status_match else "Unknown"

    exec_time_match = re.search(r"- \*\*Execution Time:\*\*\s*([0-9.]+)s", content)
    exec_time = float(exec_time_match.group(1)) if exec_time_match else 0.0

    tokens_in = 0
    tokens_out = 0
    tokens_think = 0
    tokens_total = 0

    tok_extended = re.search(
        r"- \*\*Tokens:\*\*\s*(\d+)\s*In\s*\+\s*(\d+)\s*Out(?:\s*\+\s*(\d+)\s*Thinking)?\s*=\s*(\d+)\s*Total",
        content,
    )
    if tok_extended:
        tokens_in = int(tok_extended.group(1))
        content_out = int(tok_extended.group(2))
        tokens_think = int(tok_extended.group(3)) if tok_extended.group(3) else 0
        tokens_total = int(tok_extended.group(4))
        tokens_out = content_out + tokens_think
    else:
        tok_simple = re.search(r"- \*\*Tokens:\*\*\s*(\d+)\s*In\s*/\s*(\d+)\s*Out", content)
        if tok_simple:
            tokens_in = int(tok_simple.group(1))
            tokens_out = int(tok_simple.group(2))
            tokens_total = tokens_in + tokens_out

    role_tokens_match = re.search(r"- \*\*Role Tokens:\*\*\s*(.*)", content)
    role_tokens_str = role_tokens_match.group(1).strip() if role_tokens_match else "N/A"

    reward_points = 0.0
    normalized_status = "error"
    if "Score:" in status:
        score_match = re.search(r"Score:\s*([0-9.]+)", status)
        if score_match:
            reward_points = float(score_match.group(1))
        
        if "success" in status.lower():
            normalized_status = "success"
        elif "failed" in status.lower():
            normalized_status = "failed"
    elif status == "success":
        reward_points = 1.0
        normalized_status = "success"
    elif status == "failed":
        normalized_status = "failed"
    else:
        normalized_status = status.lower()

    warnings_match = re.search(r"- \*\*Loop Warnings Triggered:\*\*\s*(\d+)", content)
    warnings_count = int(warnings_match.group(1)) if warnings_match else 0

    thinking_exh_match = re.search(r"- \*\*Thinking Exhaustions[^:]*:\*\*\s*(\d+)", content)
    thinking_exhaustions = int(thinking_exh_match.group(1)) if thinking_exh_match else 0

    dup_calls_match = re.search(r"- \*\*Duplicate Tool Calls:\*\*\s*(\d+)", content)
    duplicate_tool_calls = int(dup_calls_match.group(1)) if dup_calls_match else 0

    tool_exits_match = re.search(
        r"- \*\*Tool Non-Zero Exits / Rejections:\*\*\s*(\d+)\s*exits\s*/\s*(\d+)\s*rejections",
        content,
    )
    if tool_exits_match:
        tool_non_zero_exits = int(tool_exits_match.group(1))
        action_rejections = int(tool_exits_match.group(2))
    else:
        tool_non_zero_exits = 0
        action_rejections = 0

    time_breakdown_match = re.search(
        r"- \*\*Time Breakdown:\*\*\s*LLM:\s*([0-9.]+)s\s*\|\s*Tools/Env:\s*([0-9.]+)s",
        content,
    )
    llm_time_sec = float(time_breakdown_match.group(1)) if time_breakdown_match else 0.0
    tool_time_sec = float(time_breakdown_match.group(2)) if time_breakdown_match else 0.0

    return {
        "task_name": task_name,
        "run_id": run_id,
        "timestamp": timestamp,
        "timestamp_str": timestamp_str,
        "agent_name": agent_name,
        "agent_type": agent_type,
        "llm": llm,
        "reasoning_effort": reasoning_effort,
        "status": status,
        "normalized_status": normalized_status,
        "execution_time": exec_time,
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "tokens_think": tokens_think,
        "tokens_total": tokens_total,
        "role_tokens": role_tokens_str,
        "reward_points": reward_points,
        "warnings_count": warnings_count,
        "thinking_exhaustions": thinking_exhaustions,
        "duplicate_tool_calls": duplicate_tool_calls,
        "tool_non_zero_exits": tool_non_zero_exits,
        "action_rejections": action_rejections,
        "llm_time_sec": llm_time_sec,
        "tool_time_sec": tool_time_sec,
    }


def load_issue_tasks(search_dirs: List[Path]) -> Set[str]:
    """Locate and extract task names from run_evaluation_issues.sh."""
    issue_tasks: Set[str] = set()
    for d in search_dirs:
        sh_path = d / "run_evaluation_issues.sh"
        if sh_path.is_file():
            try:
                with open(sh_path, "r", encoding="utf-8") as f:
                    content = f.read()
                match = re.search(r"TASKS=\s*\((.*?)\)", content, re.DOTALL)
                if match:
                    for line in match.group(1).splitlines():
                        line = line.strip()
                        if not line or line.startswith("#"):
                            continue
                        t = line.strip("\"'").strip()
                        if t:
                            issue_tasks.add(t)
            except Exception:
                pass
            if issue_tasks:
                break
    return issue_tasks


def is_issue_task(task_name: str, issue_tasks: Set[str]) -> bool:
    if not issue_tasks:
        return False
    issue_basenames = {t.split("/")[-1] for t in issue_tasks}
    task_base = task_name.split("/")[-1]
    return (
        task_name in issue_tasks
        or task_base in issue_basenames
        or any(task_name.endswith("/" + t) or t.endswith("/" + task_name) for t in issue_tasks)
    )


def generate_reports(runs_dir: Path, reports_dir: Path, project_root: Path) -> None:
    reports_dir.mkdir(parents=True, exist_ok=True)

    all_md_files: List[str] = []
    for root, _, files in os.walk(runs_dir):
        for file in files:
            if file.endswith(".md") and file != "index.md":
                all_md_files.append(os.path.join(root, file))

    tasks: Dict[str, List[Dict[str, Any]]] = {}
    all_runs: List[Dict[str, Any]] = []

    for f in all_md_files:
        data = parse_md_file(f)
        if data["task_name"] == "Unknown" and data["run_id"] == "Unknown":
            continue
        data["filepath"] = f
        data["rel_path"] = os.path.relpath(f, runs_dir)
        task = data["task_name"]
        tasks.setdefault(task, []).append(data)
        all_runs.append(data)

    # Sort runs per task descending by timestamp
    for task in tasks:
        tasks[task].sort(key=lambda x: x["timestamp"], reverse=True)

    # -------------------------------------------------------------
    # 1. Generate task_summary.md (and alias task_summer.md)
    # -------------------------------------------------------------
    summary_rows: List[str] = []
    summary_rows.append("# Experiment Task Summary Report\n\n")
    summary_rows.append(
        "| Task | Agent | Model | Reasoning | Attempts | Timeouts/Errors | Successes | Failures | Min Run Time (s) | Max Run Time (s) | Recent Tokens (In/Out/Think) | Most Recent Run | Reward |\n"
    )
    summary_rows.append(
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|\n"
    )

    # Group runs by (Task, Agent, Model, Reasoning)
    config_groups: Dict[tuple, List[Dict[str, Any]]] = {}
    for r in all_runs:
        key = (r["task_name"], r["agent_name"], r["llm"], str(r["reasoning_effort"]))
        config_groups.setdefault(key, []).append(r)

    for (t_name, ag_name, model_name, effort), runs in sorted(config_groups.items()):
        runs.sort(key=lambda x: x["timestamp"], reverse=True)
        attempts = len(runs)
        successes = sum(1 for r in runs if r["normalized_status"] == "success")
        failures = sum(1 for r in runs if r["normalized_status"] == "failed")
        timeouts_errors = attempts - successes - failures

        times = [r["execution_time"] for r in runs]
        min_time = min(times) if times else 0.0
        max_time = max(times) if times else 0.0

        recent = runs[0]
        think_str = f" / {recent['tokens_think']}" if recent["tokens_think"] else " / 0"
        tok_str = f"{recent['tokens_in']} / {recent['tokens_out']}{think_str}"
        date_str = recent["timestamp_str"] or recent["timestamp"].strftime("%Y-%m-%d %H:%M")

        summary_rows.append(
            f"| {t_name} | `{ag_name}` | `{model_name}` | `{effort}` | "
            f"{attempts} | {timeouts_errors} | {successes} | {failures} | "
            f"{min_time:.2f} | {max_time:.2f} | {tok_str} | {date_str} | {recent['reward_points']} |\n"
        )

    summary_content = "".join(summary_rows)
    for summary_fname in ("task_summary.md", "task_summer.md"):
        with open(reports_dir / summary_fname, "w", encoding="utf-8") as f:
            f.write(summary_content)

    # -------------------------------------------------------------
    # 2. Generate task_detail.md
    # -------------------------------------------------------------
    detail_rows: List[str] = ["# Experiment Task Detail Report\n\n"]
    for task, runs in sorted(tasks.items()):
        detail_rows.append(f"## Task: {task}\n\n")
        detail_rows.append(
            "| Run File | Status | Agent | Model | Reasoning | Reward | Run Time (s) | Tokens (In/Out/Think) | Think Exh | Dups | Errors/Rej | Role Token Breakdown |\n"
        )
        detail_rows.append(
            "|---|---|---|---|---|---|---|---|---|---|---|---|\n"
        )
        for r in runs:
            fname = os.path.basename(r["filepath"])
            think_str = f" / {r['tokens_think']}" if r["tokens_think"] else " / 0"
            tok_str = f"{r['tokens_in']} / {r['tokens_out']}{think_str}"
            detail_rows.append(
                f"| `{fname}` | `{r['status']}` | `{r['agent_name']}` | `{r['llm']}` | `{r['reasoning_effort']}` | "
                f"{r['reward_points']} | {r['execution_time']:.2f} | {tok_str} | {r['thinking_exhaustions']} | "
                f"{r['duplicate_tool_calls']} | {r['tool_non_zero_exits']}/{r['action_rejections']} | {r['role_tokens']} |\n"
            )
        detail_rows.append("\n")

    with open(reports_dir / "task_detail.md", "w", encoding="utf-8") as f:
        f.writelines(detail_rows)

    # -------------------------------------------------------------
    # 3. Generate issue_detail.md
    # -------------------------------------------------------------
    issue_tasks = load_issue_tasks([project_root, project_root.parent, project_root / "experiment"])
    issue_rows: List[str] = ["# Experiment Issue Detail Report\n\n"]
    for task, runs in sorted(tasks.items()):
        if not is_issue_task(task, issue_tasks):
            continue
        issue_rows.append(f"## Task: {task}\n\n")
        issue_rows.append(
            "| Run File | Status | Agent | Model | Reasoning | Reward | Run Time (s) | Tokens (In/Out/Think) | Think Exh | Dups | Errors/Rej | Role Token Breakdown |\n"
        )
        issue_rows.append(
            "|---|---|---|---|---|---|---|---|---|---|---|---|\n"
        )
        for r in runs:
            fname = os.path.basename(r["filepath"])
            think_str = f" / {r['tokens_think']}" if r["tokens_think"] else " / 0"
            tok_str = f"{r['tokens_in']} / {r['tokens_out']}{think_str}"
            issue_rows.append(
                f"| `{fname}` | `{r['status']}` | `{r['agent_name']}` | `{r['llm']}` | `{r['reasoning_effort']}` | "
                f"{r['reward_points']} | {r['execution_time']:.2f} | {tok_str} | {r['thinking_exhaustions']} | "
                f"{r['duplicate_tool_calls']} | {r['tool_non_zero_exits']}/{r['action_rejections']} | {r['role_tokens']} |\n"
            )
        issue_rows.append("\n")

    with open(reports_dir / "issue_detail.md", "w", encoding="utf-8") as f:
        f.writelines(issue_rows)

    # -------------------------------------------------------------
    # 4. Generate agent_summary.md (Macro cross-task comparison)
    # -------------------------------------------------------------
    agent_macro: Dict[tuple, List[Dict[str, Any]]] = {}
    for r in all_runs:
        ag_key = (r["agent_name"], r["agent_type"], r["llm"], str(r["reasoning_effort"]))
        agent_macro.setdefault(ag_key, []).append(r)

    ag_rows: List[str] = ["# Experiment Agent & Parameter Summary\n\n"]
    ag_rows.append(
        "| Agent Name | Agent Type | LLM | Reasoning | Total Tasks | Total Runs | Successes | Failures | Success Rate | Avg Time (s) | Avg Tokens |\n"
    )
    ag_rows.append(
        "|---|---|---|---|---|---|---|---|---|---|---|\n"
    )
    for (ag_name, ag_type, model_name, effort), runs in sorted(agent_macro.items()):
        total_runs = len(runs)
        tasks_covered = len({r["task_name"] for r in runs})
        successes = sum(1 for r in runs if r["normalized_status"] == "success")
        failures = sum(1 for r in runs if r["normalized_status"] == "failed")
        rate = (successes / total_runs * 100.0) if total_runs else 0.0
        avg_time = (sum(r["execution_time"] for r in runs) / total_runs) if total_runs else 0.0
        avg_tokens = (sum(r["tokens_total"] for r in runs) / total_runs) if total_runs else 0.0
        ag_rows.append(
            f"| `{ag_name}` | `{ag_type}` | `{model_name}` | `{effort}` | "
            f"{tasks_covered} | {total_runs} | {successes} | {failures} | "
            f"{rate:.1f}% | {avg_time:.2f}s | {int(avg_tokens)} |\n"
        )

    with open(reports_dir / "agent_summary.md", "w", encoding="utf-8") as f:
        f.writelines(ag_rows)

    # -------------------------------------------------------------
    # 5. Rebuild / Synchronize index.md in runs_dir
    # -------------------------------------------------------------
    sorted_runs = sorted(all_runs, key=lambda x: x["timestamp"], reverse=True)
    index_path = runs_dir / "index.md"
    index_rows: List[str] = [
        "# Experiment Runs Index\n\n",
        "| Run File | Task Name | Agent Name | Agent Type | LLM | Reasoning | Run Time (s) | Token Count | Final Status | Reward Points |\n",
        "|---|---|---|---|---|---|---|---|---|---|\n",
    ]
    for r in sorted_runs:
        filename = os.path.basename(r["filepath"])
        think_str = f" / {r['tokens_think']} Think" if r["tokens_think"] else ""
        tok_str = f"{r['tokens_total']} ({r['tokens_in']} In / {r['tokens_out']} Out{think_str})"
        index_rows.append(
            f"| {filename} | {r['task_name']} | {r['agent_name']} | "
            f"`{r['agent_type']}` | `{r['llm']}` | `{r['reasoning_effort']}` | "
            f"{r['execution_time']:.2f} | {tok_str} | `{r['status']}` | {r['reward_points']} |\n"
        )

    with open(index_path, "w", encoding="utf-8") as f:
        f.writelines(index_rows)

    print(f"[OK] Generated experiment reports in: {reports_dir}")
    print(f"     - {reports_dir / 'task_summary.md'}")
    print(f"     - {reports_dir / 'task_detail.md'}")
    print(f"     - {reports_dir / 'issue_detail.md'}")
    print(f"     - {reports_dir / 'agent_summary.md'}")
    print(f"[OK] Synchronized index in: {index_path}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate experiment markdown reports.")
    parser.add_argument(
        "--runs-dir",
        type=Path,
        default=Path(__file__).resolve().parent / ".okf" / "runs",
        help="Path to runs directory containing markdown reports",
    )
    parser.add_argument(
        "--reports-dir",
        type=Path,
        default=Path(__file__).resolve().parent / ".okf" / "reports",
        help="Destination directory for generated summary reports",
    )
    args = parser.parse_args()
    project_root = Path(__file__).resolve().parents[1]
    generate_reports(args.runs_dir, args.reports_dir, project_root)


if __name__ == "__main__":
    main()