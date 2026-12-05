import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List

from experiment.agents.lg.models import RunMetadata

EXPERIMENT_DIR = Path(__file__).resolve().parents[2]
OKF_DIR = Path(os.environ.get("OKF_DIR", str(EXPERIMENT_DIR / ".okf")))
LOG_FILE = OKF_DIR / "logs.jsonl"
RUNS_DIR = OKF_DIR / "runs"

def scrub_secrets(text: str) -> str:
    if not isinstance(text, str):
        return text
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
    think_tok = int(msg.get("thinking_tokens", 0) or 0)
    return {
        "step": i + 1, "type": mtype, "role": role,
        "duration": duration, "in_tok": in_tok, "out_tok": out_tok,
        "think_tok": think_tok, "tot_tok": in_tok + out_tok
    }

def update_experiment_runs_index(runs_dir: Path, metadata: RunMetadata, rel_path: str) -> None:
    index_path = runs_dir / "index.md"
    filename = f"{metadata.run_id}.md"
    total_tokens = metadata.total_input_tokens + metadata.total_output_tokens
    think_str = f" / {metadata.total_thinking_tokens} Think" if metadata.total_thinking_tokens else ""
    tokens_str = f"{total_tokens} ({metadata.total_input_tokens} In / {metadata.total_output_tokens} Out{think_str})"
    reward_points = 1 if metadata.final_status == "success" else 0

    new_row = (
        f"| {filename} | {metadata.test_name} | {metadata.agent_name} | "
        f"`{metadata.agent_type}` | `{metadata.llm}` | `{metadata.reasoning_effort}` | "
        f"{metadata.execution_time_sec:.2f} | {tokens_str} | `{metadata.final_status}` | {reward_points} |\n"
    )

    header = (
        "# Experiment Runs Index\n\n"
        "| Run File | Task Name | Agent Name | Agent Type | LLM | Reasoning | Run Time (s) | Token Count | Final Status | Reward Points |\n"
        "|---|---|---|---|---|---|---|---|---|---|\n"
    )

    if not index_path.exists():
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

def log_run(metadata: RunMetadata) -> None:
    OKF_DIR.mkdir(parents=True, exist_ok=True)
    RUNS_DIR.mkdir(parents=True, exist_ok=True)

    folder_name = os.environ.get("OKF_RUN_FOLDER") or f"{metadata.timestamp.strftime('%Y-%m-%d--%H-%M')}--{metadata.agent_name}"
    batch_dir = RUNS_DIR / folder_name
    batch_dir.mkdir(parents=True, exist_ok=True)

    # 1. Append JSONL log
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(scrub_secrets(metadata.model_dump_json()) + "\n")

    # 2. Generate Markdown run report
    md_path = batch_dir / f"{metadata.run_id}.md"
    rel_path = f"{folder_name}/{metadata.run_id}.md"
    total_tokens = metadata.total_input_tokens + metadata.total_output_tokens
    content_out = max(0, metadata.total_output_tokens - metadata.total_thinking_tokens)
    role_strs = [
        f"{r}: {c} ({(c / total_tokens * 100):.1f}%)" if total_tokens else f"{r}: {c}"
        for r, c in sorted(metadata.tokens_by_agent.items())
    ]

    with open(md_path, "w", encoding="utf-8") as f:
        f.write(f"# Run Report: {metadata.test_name}\n\n")
        f.write(f"- **Run ID:** `{metadata.run_id}`\n")
        f.write(f"- **Timestamp:** {metadata.timestamp.isoformat()}\n")
        f.write(f"- **Agent Name:** {metadata.agent_name}\n")
        f.write(f"- **Agent Type:** {metadata.agent_type}\n")
        f.write(f"- **LLM:** {metadata.llm}\n")
        f.write(f"- **Reasoning Level:** {metadata.reasoning_effort}\n")
        f.write(f"- **Status:** `{metadata.final_status}`\n")
        f.write(f"- **Execution Time:** {metadata.execution_time_sec:.2f}s\n")
        f.write(f"- **Cutoff Time:** {metadata.cutoff_time_sec:.2f}s\n" if metadata.cutoff_time_sec is not None else "- **Cutoff Time:** None\n")
        f.write(f"- **Tokens:** {metadata.total_input_tokens} In + {content_out} Out + {metadata.total_thinking_tokens} Thinking = {total_tokens} Total\n")
        f.write(f"- **Role Tokens:** {', '.join(role_strs) if role_strs else 'None'}\n\n")

        if metadata.trajectory:
            f.write("## Trajectory Summary\n\n")
            f.write("| Step | Type | Role | Duration (s) | Tokens (In / Out / Think) | Total |\n")
            f.write("|---|---|---|---|---|---|---|\n")
            for i, msg in enumerate(metadata.trajectory):
                info = _extract_step_info(i, msg)
                think_col = f" / {info['think_tok']}" if info['think_tok'] else " / 0"
                f.write(f"| {info['step']} | `{info['type']}` | `{info['role']}` | {info['duration']:.2f} | {info['in_tok']} / {info['out_tok']}{think_col} | {info['tot_tok']} |\n")
            f.write("\n")

            f.write("## Trajectory Steps\n\n")
            for i, msg in enumerate(metadata.trajectory):
                info = _extract_step_info(i, msg)
                step_out = max(0, info['out_tok'] - info['think_tok'])
                f.write(f"### Step {info['step']}: {info['type']} ({info['role']})\n\n")
                f.write(f"- **Role:** `{info['role']}`\n")
                f.write(f"- **Runtime:** {info['duration']:.2f}s\n")
                f.write(f"- **Tokens:** {info['in_tok']} In + {step_out} Out + {info['think_tok']} Thinking = {info['tot_tok']} Total\n\n")
                content = msg.get("content")
                if content:
                    f.write(f"```text\n{scrub_secrets(str(content).strip())}\n```\n\n")
                f.write("---\n\n")

    update_experiment_runs_index(RUNS_DIR, metadata, rel_path)