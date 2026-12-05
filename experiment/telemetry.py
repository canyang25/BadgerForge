import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

EXPERIMENT_DIR = Path(__file__).resolve().parent
OKF_DIR = EXPERIMENT_DIR / ".okf"
RUNS_DIR = OKF_DIR / "runs"
LOG_FILE = OKF_DIR / "logs.jsonl"


def scrub_secrets(text: str) -> str:
    if not isinstance(text, str):
        return text
    return re.sub(r"hf_[a-zA-Z0-9]{34}", "<REDACTED>", text)


def update_experiment_runs_index(runs_dir: Path, metadata: Dict[str, Any], rel_path: str) -> None:
    index_path = runs_dir / "index.md"
    filename = f"{metadata['run_id']}.md"
    tokens_total = metadata.get("total_input_tokens", 0) + metadata.get("total_output_tokens", 0)
    think_tok = metadata.get("total_thinking_tokens", 0)
    think_str = f" / {think_tok} Think" if think_tok else ""
    tokens_str = f"{tokens_total} ({metadata.get('total_input_tokens', 0)} In / {metadata.get('total_output_tokens', 0)} Out{think_str})"
    reward_points = 1 if metadata.get("final_status") == "success" else 0

    new_row = (
        f"| {filename} | {metadata.get('test_name')} | {metadata.get('agent_name')} | "
        f"`{metadata.get('agent_type')}` | `{metadata.get('llm')}` | `{metadata.get('reasoning_effort')}` | "
        f"{metadata.get('execution_time_sec', 0.0):.2f} | {tokens_str} | `{metadata.get('final_status')}` | {reward_points} |\n"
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


def record_experiment_run(
    agent_name: str,
    agent_type: str,
    llm: str,
    reasoning_effort: Any,
    test_name: str,
    execution_time_sec: float,
    final_status: str,
    total_input_tokens: int,
    total_output_tokens: int,
    total_thinking_tokens: int = 0,
    tokens_by_agent: Dict[str, int] | None = None,
    trajectory: List[Dict[str, Any]] | None = None,
    run_id: str | None = None,
    cutoff_time_sec: float | None = None,
) -> None:
    OKF_DIR.mkdir(parents=True, exist_ok=True)
    RUNS_DIR.mkdir(parents=True, exist_ok=True)

    now = datetime.now(timezone.utc)
    folder_name = os.environ.get("OKF_RUN_FOLDER") or f"{now.strftime('%Y-%m-%d--%H-%M')}--{agent_name}"
    batch_dir = RUNS_DIR / folder_name
    batch_dir.mkdir(parents=True, exist_ok=True)

    run_id_val = run_id or now.strftime("%Y%m%d%H%M%S%f")
    meta: Dict[str, Any] = {
        "run_id": run_id_val,
        "timestamp": now.isoformat(),
        "agent_name": agent_name,
        "agent_type": agent_type,
        "llm": llm,
        "reasoning_effort": str(reasoning_effort),
        "test_name": test_name,
        "execution_time_sec": execution_time_sec,
        "cutoff_time_sec": cutoff_time_sec,
        "final_status": final_status,
        "total_input_tokens": total_input_tokens,
        "total_output_tokens": total_output_tokens,
        "total_thinking_tokens": total_thinking_tokens,
        "tokens_by_agent": tokens_by_agent or {},
        "trajectory": trajectory or [],
    }

    # 1. JSONL log
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(scrub_secrets(json.dumps(meta, default=str)) + "\n")

    # 2. Markdown run report
    md_path = batch_dir / f"{run_id_val}.md"
    rel_path = f"{folder_name}/{run_id_val}.md"
    total_tokens = total_input_tokens + total_output_tokens
    content_out = max(0, total_output_tokens - total_thinking_tokens)
    role_strs = [
        f"{r}: {c} ({(c / total_tokens * 100):.1f}%)" if total_tokens else f"{r}: {c}"
        for r, c in sorted((tokens_by_agent or {}).items())
    ]

    with open(md_path, "w", encoding="utf-8") as f:
        f.write(f"# Run Report: {test_name}\n\n")
        f.write(f"- **Run ID:** `{run_id_val}`\n")
        f.write(f"- **Timestamp:** {meta['timestamp']}\n")
        f.write(f"- **Agent Name:** {agent_name}\n")
        f.write(f"- **Agent Type:** {agent_type}\n")
        f.write(f"- **LLM:** {llm}\n")
        f.write(f"- **Reasoning Level:** {reasoning_effort}\n")
        f.write(f"- **Status:** `{final_status}`\n")
        f.write(f"- **Execution Time:** {execution_time_sec:.2f}s\n")
        f.write(f"- **Cutoff Time:** {cutoff_time_sec:.2f}s\n" if cutoff_time_sec is not None else "- **Cutoff Time:** None\n")
        f.write(f"- **Tokens:** {total_input_tokens} In + {content_out} Out + {total_thinking_tokens} Thinking = {total_tokens} Total\n")
        f.write(f"- **Role Tokens:** {', '.join(role_strs) if role_strs else 'None'}\n\n")

        if trajectory:
            f.write("## Trajectory Summary\n\n")
            f.write("| Step | Type | Role | Duration (s) | Tokens (In / Out / Think) |\n")
            f.write("|---|---|---|---|---|\n")
            for i, step in enumerate(trajectory, start=1):
                stype = step.get("type", "Message")
                role = step.get("role", "Unknown")
                dur = float(step.get("duration_sec", 0.0) or 0.0)
                in_tok = step.get("input_tokens", 0)
                out_tok = step.get("output_tokens", 0)
                think_tok = step.get("thinking_tokens", 0)
                think_col = f" / {think_tok}" if think_tok else " / 0"
                f.write(f"| {i} | `{stype}` | `{role}` | {dur:.2f} | {in_tok} / {out_tok}{think_col} |\n")
            f.write("\n")

            f.write("## Trajectory Steps\n\n")
            for i, step in enumerate(trajectory, start=1):
                stype = step.get("type", "Message")
                role = step.get("role", "Unknown")
                dur = float(step.get("duration_sec", 0.0) or 0.0)
                in_tok = step.get("input_tokens", 0)
                out_tok = step.get("output_tokens", 0)
                think_tok = step.get("thinking_tokens", 0)
                step_out = max(0, out_tok - think_tok)
                f.write(f"### Step {i}: {stype}\n\n")
                f.write(f"- **Role:** `{role}`\n")
                f.write(f"- **Runtime:** {dur:.2f}s\n")
                f.write(f"- **Tokens:** {in_tok} In + {step_out} Out + {think_tok} Thinking = {in_tok + out_tok} Total\n\n")
                content = step.get("content")
                if content:
                    f.write(f"```text\n{scrub_secrets(str(content).strip())}\n```\n\n")
                tool_calls = step.get("tool_calls")
                if tool_calls:
                    f.write("**Tool Calls:**\n")
                    for tc in tool_calls:
                        f.write(f"- `{tc.get('name', 'tool') if isinstance(tc, dict) else tc}`: `{tc.get('args', {}) if isinstance(tc, dict) else ''}`\n")
                    f.write("\n")
                f.write("---\n\n")

    update_experiment_runs_index(RUNS_DIR, meta, rel_path)