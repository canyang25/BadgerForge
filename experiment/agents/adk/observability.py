"""Telemetry and run report generation matching the experiment format."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional


@dataclass
class TrajectoryStep:
    """A single step in an agent run trajectory."""

    step: int
    type_name: str  # e.g. HumanMessage, AIMessage, ToolMessage
    role: str  # e.g. User, Assistant, Tool (ExecuteCommand)
    duration: float
    tokens_in: int = 0
    tokens_out: int = 0
    tokens_thinking: int = 0
    content: str = ""


@dataclass
class RunTracker:
    """Tracks tokens, timings, steps, and formats the markdown report."""

    task_name: str
    agent_name: str
    agent_type: str
    model_name: str
    reasoning_level: Optional[float | str]
    cutoff_time_sec: Optional[float] = None
    run_id: str = field(
        default_factory=lambda: datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S%f")
    )
    timestamp: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    status: str = "running"
    start_time: float = field(default_factory=time.time)
    end_time: Optional[float] = None
    steps: list[TrajectoryStep] = field(default_factory=list)
    total_tokens_in: int = 0
    total_tokens_out: int = 0
    total_tokens_thinking: int = 0

    def add_step(
        self,
        type_name: str,
        role: str,
        duration: float,
        content: str,
        tokens_in: int = 0,
        tokens_out: int = 0,
        tokens_thinking: int = 0,
    ) -> None:
        """Record a trajectory step and accumulate tokens."""
        step_num = len(self.steps) + 1
        self.steps.append(
            TrajectoryStep(
                step=step_num,
                type_name=type_name,
                role=role,
                duration=duration,
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                tokens_thinking=tokens_thinking,
                content=content,
            )
        )
        self.total_tokens_in += tokens_in
        self.total_tokens_out += tokens_out
        self.total_tokens_thinking += tokens_thinking

    def finish(self, status: str) -> None:
        """Mark the run as finished."""
        self.status = status
        self.end_time = time.time()

    @property
    def execution_time(self) -> float:
        """Calculate total elapsed execution time."""
        end = self.end_time if self.end_time is not None else time.time()
        return end - self.start_time

    def generate_report(self) -> str:
        """Generate the exact markdown run report format."""
        total_tokens = self.total_tokens_in + self.total_tokens_out
        content_out = max(0, self.total_tokens_out - self.total_tokens_thinking)
        lines = [
            f"# Run Report: {self.task_name}",
            "",
            f"- **Run ID:** `{self.run_id}`",
            f"- **Timestamp:** {self.timestamp}",
            f"- **Agent Name:** {self.agent_name}",
            f"- **Agent Type:** {self.agent_type}",
            f"- **LLM:** {self.model_name}",
            f"- **Reasoning Level:** {self.reasoning_level}",
            f"- **Status:** `{self.status}`",
            f"- **Execution Time:** {self.execution_time:.2f}s",
            f"- **Cutoff Time:** {f'{self.cutoff_time_sec:.2f}s' if self.cutoff_time_sec is not None else 'None'}",
            f"- **Tokens:** {self.total_tokens_in} In + {content_out} Out + {self.total_tokens_thinking} Thinking = {total_tokens} Total",
            "- **Role Tokens:** None",
            "",
            "## Trajectory Summary",
            "",
            "| Step | Type | Role | Duration (s) | Tokens (In/Out/Think) |",
            "|---|---|---|---|---|---|",
        ]

        for s in self.steps:
            think_str = f"/{s.tokens_thinking}" if s.tokens_thinking else ""
            lines.append(
                f"| {s.step} | `{s.type_name}` | `{s.role}` | {s.duration:.2f} | {s.tokens_in} / {s.tokens_out}{think_str} |"
            )

        lines.append("")
        lines.append("## Trajectory Steps")

        for s in self.steps:
            total_s_tokens = s.tokens_in + s.tokens_out
            step_out = max(0, s.tokens_out - s.tokens_thinking)
            lines.append("")
            lines.append(f"### Step {s.step}: {s.type_name}")
            lines.append("")
            lines.append(f"- **Role:** `{s.role}`")
            lines.append(f"- **Runtime:** {s.duration:.2f}s")
            lines.append(
                f"- **Tokens:** {s.tokens_in} In + {step_out} Out + {s.tokens_thinking} Thinking = {total_s_tokens} Total"
            )
            lines.append("")
            lines.append("```text")
            lines.append(s.content)
            lines.append("```")
            lines.append("")
            lines.append("---")

        return "\n".join(lines) + "\n"

    def save_report(
        self, base_dir: str = "experiment/.okf/runs", group: Optional[str] = None
    ) -> str:
        """Save markdown run report to target directory."""
        if group:
            target_dir = os.path.join(base_dir, group)
        else:
            target_dir = base_dir

        os.makedirs(target_dir, exist_ok=True)
        file_path = os.path.join(target_dir, f"{self.run_id}.md")
        content = self.generate_report()
        with open(file_path, "w", encoding="utf-8") as f:
            f.write(content)

        try:
            from experiment.telemetry import update_experiment_runs_index

            rel_path = f"{group}/{self.run_id}.md" if group else f"{self.run_id}.md"
            metadata = {
                "run_id": self.run_id,
                "test_name": self.task_name,
                "agent_name": self.agent_name,
                "agent_type": self.agent_type,
                "llm": self.model_name,
                "reasoning_effort": str(self.reasoning_level),
                "execution_time_sec": self.execution_time,
                "cutoff_time_sec": self.cutoff_time_sec,
                "total_input_tokens": self.total_tokens_in,
                "total_output_tokens": self.total_tokens_out,
                "total_thinking_tokens": self.total_tokens_thinking,
                "final_status": self.status,
            }
            update_experiment_runs_index(Path(base_dir), metadata, rel_path)
        except Exception:
            pass

        return file_path