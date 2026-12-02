import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List
from lg_agent.models import RunMetadata

BASE_DIR = Path(__file__).resolve().parent.parent
OKF_DIR = Path(os.environ.get("OKF_DIR", str(BASE_DIR / ".okf")))
LOG_FILE = str(OKF_DIR / "logs.jsonl")
RUNS_DIR = str(OKF_DIR / "runs")

def scrub_secrets(text: str) -> str:
    if not isinstance(text, str):
        return text
    # Scrub Hugging Face tokens
    return re.sub(r'hf_[a-zA-Z0-9]{34}', '<REDACTED>', text)

def _extract_step_info(i: int, msg: Dict[str, Any]) -> Dict[str, Any]:
    mtype = msg.get("type", "Message")
    role = msg.get("role") or msg.get("name") or (
        "User" if mtype == "HumanMessage" else (
            f"Tool ({msg.get('name', 'tool')})" if mtype == "ToolMessage" else "Assistant"
        )
    )
    content_check = str(msg.get("content") or "")
    if mtype == "HumanMessage" and "Message from Supervisor" in content_check:
        role = "Supervisor"
    elif mtype == "HumanMessage" and "SYSTEM WARNING" in content_check:
        role = "System"

    duration = float(msg.get("duration_sec", 0.0) or 0.0)
    in_tok = int(msg.get("input_tokens", 0) or 0)
    out_tok = int(msg.get("output_tokens", 0) or 0)
    tot_tok = in_tok + out_tok
    return {
        "step": i + 1, "type": mtype, "role": role,
        "duration": duration, "in_tok": in_tok, "out_tok": out_tok, "tot_tok": tot_tok
    }

def analyze_trajectory_turns(trajectory: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Analyze trajectory messages to extract streaks, tool errors, duplicate calls, and timing metrics."""
    streaks_by_agent: Dict[str, List[int]] = {}
    current_agent = None
    current_streak = 0
    warnings_by_agent: Dict[str, int] = {}
    total_warnings = 0
    
    thinking_exhaustion_count = 0
    delegations_by_worker: Dict[str, int] = {}
    action_rejections = 0
    tool_non_zero_exits = 0
    seen_tool_calls: set[str] = set()
    duplicate_tool_call_count = 0
    llm_time_sec = 0.0
    tool_time_sec = 0.0

    for msg in trajectory:
        mtype = msg.get("type", "")
        content = str(msg.get("content") or "")
        name = msg.get("name")
        tool_calls = msg.get("tool_calls") or []
        tool_names = [tc.get("name") for tc in tool_calls if isinstance(tc, dict)]
        duration = float(msg.get("duration_sec", 0.0) or 0.0)
        out_tok = int(msg.get("output_tokens", 0) or 0)

        # Track timing breakdown
        if mtype == "AIMessage":
            llm_time_sec += duration
            if out_tok >= 7500:
                thinking_exhaustion_count += 1

            for tc in tool_calls:
                if isinstance(tc, dict):
                    t_name = tc.get("name", "")
                    t_args = tc.get("args") or {}
                    call_signature = f"{t_name}::{json.dumps(t_args, sort_keys=True)}"
                    if call_signature in seen_tool_calls:
                        duplicate_tool_call_count += 1
                    else:
                        seen_tool_calls.add(call_signature)

                    if t_name == "Delegate" and isinstance(t_args, dict):
                        worker = t_args.get("worker", "Unknown")
                        delegations_by_worker[worker] = delegations_by_worker.get(worker, 0) + 1

        elif mtype == "ToolMessage":
            tool_time_sec += duration
            if "Action rejected:" in content or content.startswith("Error:"):
                action_rejections += 1
            if "Exit code:" in content and not re.search(r'Exit code:\s*0\b', content):
                tool_non_zero_exits += 1

        # Count loop warnings triggered
        if mtype == "HumanMessage" and ("SYSTEM WARNING:" in content or "SYSTEM CIRCUIT BREAKER:" in content):
            total_warnings += 1
            if current_agent:
                warnings_by_agent[current_agent] = warnings_by_agent.get(current_agent, 0) + 1

        if mtype == "AIMessage":
            agent = name or "Unknown"
            if agent != current_agent:
                if current_agent and current_streak > 0:
                    streaks_by_agent.setdefault(current_agent, []).append(current_streak)
                current_agent = agent
                current_streak = 1
            else:
                current_streak += 1

            # Streak ends if the agent yields control
            if any(t in ("Delegate", "ReportBack", "FinishTask") for t in tool_names):
                streaks_by_agent.setdefault(current_agent, []).append(current_streak)
                current_agent = None
                current_streak = 0

    if current_agent and current_streak > 0:
        streaks_by_agent.setdefault(current_agent, []).append(current_streak)

    max_turns_by_agent = {a: max(s) if s else 0 for a, s in streaks_by_agent.items()}
    overall_max = max(max_turns_by_agent.values()) if max_turns_by_agent else 0

    return {
        "max_consecutive_turns_by_agent": max_turns_by_agent,
        "overall_max_consecutive_turns": overall_max,
        "streaks_by_agent": streaks_by_agent,
        "warnings_count": total_warnings,
        "warnings_by_agent": warnings_by_agent,
        "thinking_exhaustions": thinking_exhaustion_count,
        "duplicate_tool_calls": duplicate_tool_call_count,
        "action_rejections": action_rejections,
        "tool_non_zero_exits": tool_non_zero_exits,
        "delegations_by_worker": delegations_by_worker,
        "llm_time_sec": round(llm_time_sec, 2),
        "tool_time_sec": round(tool_time_sec, 2),
    }

def update_runs_index(runs_dir: str, metadata: RunMetadata, rel_path: str):
    """Update BadgerForge/.okf/runs/index.md with the newly logged run."""
    index_path = os.path.join(runs_dir, "index.md")
    filename = f"{metadata.run_id}.md"
    total_tokens = metadata.total_input_tokens + metadata.total_output_tokens
    tokens_str = f"{total_tokens} ({metadata.total_input_tokens} In / {metadata.total_output_tokens} Out)"
    reward_points = 1 if metadata.final_status == "success" else 0
    reasoning_str = getattr(metadata, "reasoning_effort", "low")
    new_row = f"| {filename} | {metadata.test_name} | `{reasoning_str}` | {metadata.execution_time_sec:.2f} | {tokens_str} | `{metadata.final_status}` | {reward_points} |\n"

    header = (
        "# Runs Index\n\n"
        "| Run File | Task Name | Reasoning | Run Time (s) | Token Count | Final Status | Reward Points |\n"
        "|---|---|---|---|---|---|---|\n"
    )

    if not os.path.exists(index_path):
        with open(index_path, "w", encoding="utf-8") as f:
            f.write(header + new_row)
        return

    with open(index_path, "r", encoding="utf-8") as f:
        lines = f.readlines()

    target_link = f"{filename}"
    existing_idx = next((i for i, line in enumerate(lines) if target_link in line), None)

    if existing_idx is not None:
        lines[existing_idx] = new_row
    else:
        sep_idx = next((i for i, line in enumerate(lines) if line.strip().startswith("|---")), -1)
        if sep_idx != -1:
            lines.insert(sep_idx + 1, new_row)
        else:
            lines.append(new_row)

    with open(index_path, "w", encoding="utf-8") as f:
        f.writelines(lines)

def log_run(metadata: RunMetadata):
    os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
    os.makedirs(RUNS_DIR, exist_ok=True)
    folder_name = os.environ.get("OKF_RUN_FOLDER") or metadata.timestamp.strftime("%Y-%m-%d--%H-%M")
    batch_dir = os.path.join(RUNS_DIR, folder_name)
    os.makedirs(batch_dir, exist_ok=True)

    if metadata.turn_telemetry is None:
        metadata.turn_telemetry = analyze_trajectory_turns(metadata.trajectory)

    telemetry = metadata.turn_telemetry
    
    # 1. Append to JSONL
    # Pydantic's model_dump_json takes care of datetime serialization
    log_entry = scrub_secrets(metadata.model_dump_json())
    with open(LOG_FILE, "a") as f:
        f.write(log_entry + "\n")
        
    # 2. Generate a Markdown report for easy viewing in VS Code
    md_path = os.path.join(batch_dir, f"{metadata.run_id}.md")
    rel_path = f"{folder_name}/{metadata.run_id}.md"
    agent_max_summary = ", ".join(
        f"{agent}: {val}" for agent, val in telemetry.get("max_consecutive_turns_by_agent", {}).items()
    ) or "None"

    total_tokens = metadata.total_input_tokens + metadata.total_output_tokens
    role_token_strs = []
    for role, count in sorted(metadata.tokens_by_agent.items()):
        pct = (count / total_tokens * 100) if total_tokens > 0 else 0
        role_token_strs.append(f"{role}: {count} ({pct:.1f}%)")
    role_tokens_summary = ", ".join(role_token_strs) or "None"

    with open(md_path, "w") as f:
        f.write(f"# Run Report: {metadata.test_name}\n\n")
        f.write(f"- **Run ID:** `{metadata.run_id}`\n")
        f.write(f"- **Timestamp:** {metadata.timestamp}\n")
        f.write(f"- **Reasoning Effort:** {metadata.reasoning_effort}\n")
        f.write(f"- **Status:** `{metadata.final_status}`\n")
        f.write(f"- **Execution Time:** {metadata.execution_time_sec:.2f}s\n")
        f.write(f"- **Tokens:** {metadata.total_input_tokens} In / {metadata.total_output_tokens} Out\n")
        f.write(f"- **Role Tokens:** {role_tokens_summary}\n")
        f.write(f"- **Max Consecutive Turns:** {telemetry.get('overall_max_consecutive_turns', 0)} ({agent_max_summary})\n")
        f.write(f"- **Loop Warnings Triggered:** {telemetry.get('warnings_count', 0)}\n")
        f.write(f"- **Thinking Exhaustions (>=7500 out tokens):** {telemetry.get('thinking_exhaustions', 0)}\n")
        f.write(f"- **Duplicate Tool Calls:** {telemetry.get('duplicate_tool_calls', 0)}\n")
        f.write(f"- **Tool Non-Zero Exits / Rejections:** {telemetry.get('tool_non_zero_exits', 0)} exits / {telemetry.get('action_rejections', 0)} rejections\n")
        f.write(f"- **Delegations by Worker:** {telemetry.get('delegations_by_worker', {})}\n")
        f.write(f"- **Time Breakdown:** LLM: {telemetry.get('llm_time_sec', 0.0)}s | Tools/Env: {telemetry.get('tool_time_sec', 0.0)}s\n\n")

        if metadata.trajectory:
            f.write("## Step Execution Summary\n\n")
            f.write("| Step | Type | Role | Runtime (s) | Tokens (In / Out) | Total Tokens |\n")
            f.write("|---|---|---|---|---|---|\n")
            for i, msg in enumerate(metadata.trajectory):
                info = _extract_step_info(i, msg)
                f.write(
                    f"| {info['step']} | `{info['type']}` | `{info['role']}` | {info['duration']:.2f} | "
                    f"{info['in_tok']} / {info['out_tok']} | {info['tot_tok']} |\n"
                )
            f.write("\n")

        f.write("## Turn & Loop Telemetry\n\n")
        f.write(f"- **Overall Longest Turn Streak:** {telemetry.get('overall_max_consecutive_turns', 0)}\n")
        f.write(f"- **Total Loop Warnings:** {telemetry.get('warnings_count', 0)}\n")
        if telemetry.get("streaks_by_agent"):
            f.write("- **Turn Streaks by Agent:**\n")
            for agent, streaks in telemetry["streaks_by_agent"].items():
                f.write(f"  - `{agent}`: max={max(streaks) if streaks else 0}, streaks={streaks}\n")
        if telemetry.get("warnings_by_agent"):
            f.write("- **Warnings by Agent:**\n")
            for agent, wcount in telemetry["warnings_by_agent"].items():
                f.write(f"  - `{agent}`: {wcount}\n")
        f.write("\n")
        
        f.write("## Trajectory\n\n")
        for i, msg in enumerate(metadata.trajectory):
            info = _extract_step_info(i, msg)
            f.write(f"### Step {info['step']}: {info['type']}\n\n")
            f.write(f"- **Role:** `{info['role']}`\n")
            f.write(f"- **Runtime:** {info['duration']:.2f}s\n")
            f.write(f"- **Tokens:** {info['in_tok']} In / {info['out_tok']} Out ({info['tot_tok']} Total)\n\n")
            
            content = msg.get('content')
            if content:
                content_scrubbed = scrub_secrets(content.strip())
                f.write(f"```text\n{content_scrubbed}\n```\n\n")
                
            tool_calls = msg.get('tool_calls')
            if tool_calls:
                f.write("**Tool Calls:**\n")
                for tc in tool_calls:
                    args_scrubbed = scrub_secrets(str(tc.get('args')))
                    f.write(f"- `{tc.get('name')}`: `{args_scrubbed}`\n")
                f.write("\n")
            f.write("---\n\n")

    update_runs_index(RUNS_DIR, metadata, rel_path)
