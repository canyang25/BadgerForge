#!/usr/bin/env python3
import os
import glob
import re
from datetime import datetime

def parse_md_file(filepath):
    with open(filepath, 'r', encoding='utf-8') as f:
        content = f.read()
        
    task_match = re.search(r'# Run Report:\s*(.*)', content)
    task_name = task_match.group(1).strip() if task_match else "Unknown"
    
    run_id_match = re.search(r'- \*\*Run ID:\*\*\s*`(.*?)`', content)
    run_id = run_id_match.group(1).strip() if run_id_match else "Unknown"
    
    timestamp_match = re.search(r'- \*\*Timestamp:\*\*\s*(.*)', content)
    timestamp_str = timestamp_match.group(1).strip() if timestamp_match else ""
    reasoning_match = re.search(r'- \*\*Reasoning Effort:\*\*\s*(.*)', content)
    reasoning_effort = reasoning_match.group(1).strip() if reasoning_match else "low"
    try:
        timestamp = datetime.strptime(timestamp_str, "%Y-%m-%d %H:%M:%S.%f")
    except ValueError:
        try:
            timestamp = datetime.strptime(timestamp_str, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            timestamp = datetime.min
        
    status_match = re.search(r'- \*\*Status:\*\*\s*`(.*?)`', content)
    status = status_match.group(1).strip() if status_match else "Unknown"
    
    exec_time_match = re.search(r'- \*\*Execution Time:\*\*\s*([0-9.]+)s', content)
    exec_time = float(exec_time_match.group(1)) if exec_time_match else 0.0
    
    tokens_match = re.search(r'- \*\*Tokens:\*\*\s*(\d+) In / (\d+) Out', content)
    tokens_in = int(tokens_match.group(1)) if tokens_match else 0
    tokens_out = int(tokens_match.group(2)) if tokens_match else 0
    tokens_total = tokens_in + tokens_out
    
    role_tokens_match = re.search(r'- \*\*Role Tokens:\*\*\s*(.*)', content)
    role_tokens_str = role_tokens_match.group(1).strip() if role_tokens_match else "N/A"

    # Calculate reward points based on status
    reward_points = 1 if status == "success" else 0

    warnings_match = re.search(r'- \*\*Loop Warnings Triggered:\*\*\s*(\d+)', content)
    warnings_count = int(warnings_match.group(1)) if warnings_match else 0

    thinking_exh_match = re.search(r'- \*\*Thinking Exhaustions \(>=7500 out tokens\):\*\*\s*(\d+)', content)
    thinking_exhaustions = int(thinking_exh_match.group(1)) if thinking_exh_match else 0

    dup_calls_match = re.search(r'- \*\*Duplicate Tool Calls:\*\*\s*(\d+)', content)
    duplicate_tool_calls = int(dup_calls_match.group(1)) if dup_calls_match else 0

    tool_exits_match = re.search(
        r'- \*\*Tool Non-Zero Exits / Rejections:\*\*\s*(\d+)\s*exits\s*/\s*(\d+)\s*rejections', content
    )
    if tool_exits_match:
        tool_non_zero_exits = int(tool_exits_match.group(1))
        action_rejections = int(tool_exits_match.group(2))
    else:
        tool_non_zero_exits = 0
        action_rejections = 0

    time_breakdown_match = re.search(
        r'- \*\*Time Breakdown:\*\*\s*LLM:\s*([0-9.]+)s\s*\|\s*Tools/Env:\s*([0-9.]+)s', content
    )
    llm_time_sec = float(time_breakdown_match.group(1)) if time_breakdown_match else 0.0
    tool_time_sec = float(time_breakdown_match.group(2)) if time_breakdown_match else 0.0
    
    return {
        "task_name": task_name,
        "run_id": run_id,
        "timestamp": timestamp,
        "timestamp_str": timestamp_str,
        "reasoning_effort": reasoning_effort,
        "status": status,
        "execution_time": exec_time,
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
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

def load_issue_tasks(filepath):
    issue_tasks = set()
    if not os.path.exists(filepath):
        return issue_tasks
    with open(filepath, 'r', encoding='utf-8') as f:
        content = f.read()
    match = re.search(r'TASKS=\s*\((.*?)\)', content, re.DOTALL)
    if match:
        for line in match.group(1).splitlines():
            line = line.strip()
            if not line or line.startswith('#'):
                continue
            task = line.strip('"\'').strip()
            if task:
                issue_tasks.add(task)
    return issue_tasks

def is_issue_task(task_name, issue_tasks):
    issue_basenames = {t.split('/')[-1] for t in issue_tasks}
    task_base = task_name.split('/')[-1]
    return (
        task_name in issue_tasks
        or task_base in issue_basenames
        or any(task_name.endswith('/' + t) or t.endswith('/' + task_name) for t in issue_tasks)
    )

def main():
    script_dir = os.path.dirname(os.path.abspath(__file__))
    runs_dir = os.path.join(script_dir, ".okf", "runs")
    reports_dir = os.path.join(script_dir, ".okf", "reports")
    
    os.makedirs(reports_dir, exist_ok=True)
    
    all_md_files = []
    for root, _, files in os.walk(runs_dir):
        for file in files:
            if file.endswith(".md") and file != "index.md":
                all_md_files.append(os.path.join(root, file))
    
    tasks = {}
    all_runs = []
    
    for f in all_md_files:
        data = parse_md_file(f)
        if data["task_name"] == "Unknown" and data["run_id"] == "Unknown":
            continue
        data["filepath"] = f
        data["rel_path"] = os.path.relpath(f, runs_dir)
        task = data["task_name"]
        if task not in tasks:
            tasks[task] = []
        tasks[task].append(data)
        all_runs.append(data)
        
    # Sort runs for each task by timestamp descending
    for task in tasks:
        tasks[task].sort(key=lambda x: x["timestamp"], reverse=True)
        
    # Generate task_summer.md
    summary_path = os.path.join(reports_dir, "task_summer.md")
    with open(summary_path, 'w', encoding='utf-8') as f:
        f.write("# Task Summary Report\n\n")
        f.write("| Task | Attempts | Reasoning | Timeouts/Exceptions | Successes | Failures | Min Run Time (s) | Max Run Time (s) | Recent Think Exh | Recent Dups | Most Recent Run | Recent Reward |\n")
        f.write("|---|---|---|---|---|---|---|---|---|---|---|---|\n")
        
        for task, runs in sorted(tasks.items()):
            attempts = len(runs)
            successes = sum(1 for r in runs if r["status"] == "success")
            failures = sum(1 for r in runs if r["status"] == "failed")
            timeouts_exceptions = attempts - successes - failures
            
            run_times = [r["execution_time"] for r in runs]
            min_run_time = min(run_times) if run_times else 0.0
            max_run_time = max(run_times) if run_times else 0.0
            
            recent_run = runs[0]
            effort = recent_run.get("reasoning_effort", "low")
            
            f.write(f"| {task} | {attempts} | `{effort}` | {timeouts_exceptions} | {successes} | {failures} | {min_run_time:.2f} | {max_run_time:.2f} | {recent_run['thinking_exhaustions']} | {recent_run['duplicate_tool_calls']} | {recent_run['timestamp_str']} | {recent_run['reward_points']} |\n")
            
    # Generate task_detail.md
    detail_path = os.path.join(reports_dir, "task_detail.md")
    with open(detail_path, 'w', encoding='utf-8') as f:
        f.write("# Task Detail Report\n\n")
        for task, runs in sorted(tasks.items()):
            f.write(f"## Task: {task}\n\n")
            f.write("| Status | Reasoning | Reward Points | Run Time (s) | LLM / Tool (s) | Tokens (In/Out) | Think Exh | Dups | Errors/Rej | Role Token Breakdown |\n")
            f.write("|---|---|---|---|---|---|---|---|---|---|\n")
            for r in runs:
                f.write(f"| {r['status']} | `{r.get('reasoning_effort', 'low')}` | {r['reward_points']} | {r['execution_time']:.2f} | {r['llm_time_sec']:.1f}s / {r['tool_time_sec']:.1f}s | {r['tokens_in']} / {r['tokens_out']} | {r['thinking_exhaustions']} | {r['duplicate_tool_calls']} | {r['tool_non_zero_exits']}/{r['action_rejections']} | {r['role_tokens']} |\n")
            f.write("\n")
            
    # Generate issue_detail.md
    issue_script_path = os.path.join(script_dir, "run_evaluation_issues.sh")
    issue_tasks = load_issue_tasks(issue_script_path)

    issue_detail_path = os.path.join(reports_dir, "issue_detail.md")
    with open(issue_detail_path, 'w', encoding='utf-8') as f:
        f.write("# Issue Detail Report\n\n")
        for task, runs in sorted(tasks.items()):
            if not is_issue_task(task, issue_tasks):
                continue
            f.write(f"## Task: {task}\n\n")
            f.write("| Status | Reasoning | Reward Points | Run Time (s) | LLM / Tool (s) | Tokens (In/Out) | Think Exh | Dups | Errors/Rej | Role Token Breakdown |\n")
            f.write("|---|---|---|---|---|---|---|---|---|---|\n")
            for r in runs:
                f.write(f"| {r['status']} | `{r.get('reasoning_effort', 'low')}` | {r['reward_points']} | {r['execution_time']:.2f} | {r['llm_time_sec']:.1f}s / {r['tool_time_sec']:.1f}s | {r['tokens_in']} / {r['tokens_out']} | {r['thinking_exhaustions']} | {r['duplicate_tool_calls']} | {r['tool_non_zero_exits']}/{r['action_rejections']} | {r['role_tokens']} |\n")
            f.write("\n")

    # Generate index.md in .okf/runs
    index_path = os.path.join(runs_dir, "index.md")
    sorted_all_runs = sorted(all_runs, key=lambda x: x["timestamp"], reverse=True)
    with open(index_path, 'w', encoding='utf-8') as f:
        f.write("# Runs Index\n\n")
        f.write("| Run File | Task Name | Reasoning | Run Time (s) | Token Count | Final Status | Reward Points |\n")
        f.write("|---|---|---|---|---|---|---|\n")
        for r in sorted_all_runs:
            rel_link = r["rel_path"]
            filename = os.path.basename(r["filepath"])
            tokens_str = f"{r['tokens_total']} ({r['tokens_in']} In / {r['tokens_out']} Out)"
            f.write(f"| {filename} | {r['task_name']} | `{r.get('reasoning_effort', 'low')}` | {r['execution_time']:.2f} | {tokens_str} | `{r['status']}` | {r['reward_points']} |\n")

if __name__ == "__main__":
    main()