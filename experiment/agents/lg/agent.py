import asyncio
import json
import logging
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

from harbor.agents.base import BaseAgent
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext
from langchain_core.messages import HumanMessage, AIMessage, ToolMessage

from experiment.agents.lg.graph import create_agent_graph, is_connection_error
from experiment.agents.lg.models import RunMetadata
from experiment.agents.lg.observability import log_run

logger = logging.getLogger("lg_experiment_agent")

try:
    from dotenv import load_dotenv
    for env_path in [
        Path(".env"),
        Path(__file__).resolve().parents[3] / ".env",
        Path(__file__).resolve().parents[3] / "starter" / ".env",
    ]:
        if env_path.is_file():
            load_dotenv(env_path, override=False)
            break
except ImportError:
    pass


class LGAgent(BaseAgent):
    """
    Parameterized LangGraph Agent completely isolated in BadgerForge/experiment.

    Supports configuring:
      - llm (e.g., 'qwen3.8-27b', 'inkling-2-mini')
      - reasoning_effort ('dynamic', 'low', 'medium', 'xhigh', 0.0, 0.25, 0.5, 0.75, 0.9, 0.99, 'none')
      - agent_name (recorded in telemetry reports)
    """

    agent_type: str = "lang chain"
    agent_display_name: str = "lg_agent"
    llm: str = "qwen3.8-27b"
    reasoning_effort: Any = "dynamic"
    version_str: str = "0.1.0"

    @staticmethod
    def _normalize_reasoning_effort(effort: Any) -> Any:
        if effort is None:
            return "dynamic"
        if isinstance(effort, (int, float)):
            return effort
        val = str(effort).strip()
        if val.lower() in ("dynamic", "none", "false", "low", "medium", "high", "xhigh"):
            return val.lower()
        try:
            return float(val) if "." in val else int(val)
        except ValueError:
            return val

    def __init__(
        self,
        llm: str | None = None,
        reasoning_effort: Any = None,
        agent_name: str | None = None,
        command_timeout_sec: int = 600,
        *args: Any,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self.llm = (
            llm
            or kwargs.get("model_name")
            or kwargs.get("model")
            or os.environ.get("EXPERIMENT_LLM")
            or os.environ.get("LLM_MODEL")
            or getattr(self, "llm", "qwen3.8-27b")
        )
        raw_effort = (
            reasoning_effort
            if reasoning_effort is not None
            else kwargs.get("reasoning_effort")
            or os.environ.get("EXPERIMENT_REASONING_EFFORT")
            or os.environ.get("REASONING_EFFORT")
            or getattr(self, "reasoning_effort", "dynamic")
        )
        self.reasoning_effort = self._normalize_reasoning_effort(raw_effort)
        self.agent_display_name = agent_name or os.environ.get("EXPERIMENT_AGENT_NAME") or getattr(self, "agent_display_name", "lg_agent")
        self.command_timeout_sec = command_timeout_sec
        self.model_name = self.llm

    @classmethod
    def name(cls) -> str:
        return getattr(cls, "agent_display_name", "lg_agent")

    def version(self) -> str | None:
        return self.version_str

    async def setup(self, environment: BaseEnvironment) -> None:
        pass

    def get_agent_name(self) -> str:
        return self.agent_display_name or self.name()

    async def run(
        self,
        instruction: str,
        environment: BaseEnvironment,
        context: AgentContext,
    ) -> None:
        start_time = time.time()
        api_key = (
            os.environ.get("OPENAI_API_KEY")
            or os.environ.get("OPEN_AI_KEY")
            or os.environ.get("LLM_API_KEY")
        )
        if not api_key or not api_key.strip() or api_key.strip() == "dummy":
            logger.error("API key is not configured for experiment LGAgent.")
            raise SystemExit("Error: OPENAI_API_KEY / OPEN_AI_KEY is required to run the agent.")
        if "OPENAI_API_KEY" not in os.environ:
            os.environ["OPENAI_API_KEY"] = api_key

        os.environ["LLM_MODEL"] = str(self.llm)
        os.environ["OPENAI_MODEL"] = str(self.llm)
        self.model_name = self.llm

        effort_str = str(self.reasoning_effort).strip().lower()
        is_inkling = "inkling" in str(self.llm).lower()
        if str(self.reasoning_effort).lower() != "dynamic":
            try:
                val = float(effort_str)
                if val > 1.0:
                    val = val / 10.0
                api_effort = "none" if val <= 0.05 else ("low" if val <= 0.35 else ("medium" if val <= 0.65 else ("high" if val <= 0.85 else ("xhigh" if val <= 0.95 else "max"))))
            except ValueError:
                api_effort = effort_str if effort_str in ("none", "minimal", "low", "medium", "high", "xhigh", "max") else "medium"
            os.environ["REASONING_EFFORT"] = api_effort
            os.environ["OPENAI_REASONING_EFFORT"] = api_effort
            if not is_inkling and api_effort == "none":
                os.environ["ENABLE_THINKING"] = "false"
            else:
                os.environ["ENABLE_THINKING"] = "true"

        task_timeout = (
            getattr(environment, "timeout", None)
            or getattr(context, "timeout", None)
            or getattr(getattr(environment, "task", None), "timeout", None)
        )
        if task_timeout and isinstance(task_timeout, (int, float)):
            max_wall_clock = int(task_timeout)
        else:
            max_wall_clock = int(os.environ.get("AGENT_MAX_WALL_CLOCK_SEC", "1800"))

        app = create_agent_graph(
            environment=environment,
            command_timeout_sec=self.command_timeout_sec,
            model_name=self.llm,
            reasoning_effort=self.reasoning_effort,
        )

        max_turns = int(os.environ.get("AGENT_MAX_TURNS", "250"))
        is_inkling = "inkling" in str(self.llm).lower()
        is_disabled = (not is_inkling) and (
            str(self.reasoning_effort).lower() in ("none", "false", "0", "0.0", "0.00")
        )
        time_limit_desc = f"\n\nNOTE: You have an overall task time budget of approximately {int(max_wall_clock // 60)} minutes. For long-running operations (downloads, compilation, training runs), specify an explicit 'timeout_sec' parameter (up to 1800s) on your tool calls."
        augmented_instruction = instruction + time_limit_desc
        initial_msg = HumanMessage(content=augmented_instruction)
        initial_msg.additional_kwargs = {"role": "User", "duration_sec": 0.0, "input_tokens": 0, "output_tokens": 0}
        initial_state = {
            "messages": [initial_msg],
            "sender": "Supervisor",
            "next_agent": "",
            "finished": False,
            "task_success": False,
            "input_tokens": 0,
            "output_tokens": 0,
            "thinking_tokens": 0,
            "tokens_by_agent": {},
            "action_taken": False,
            "worker_turn_budget": 20,
            "reasoning_effort": self.reasoning_effort,
            "enable_thinking": not is_disabled,
            "workspace_inspection": "",
            "task_instruction": augmented_instruction,
        }

        total_in_tokens = 0
        total_out_tokens = 0
        total_think_tokens = 0
        final_status = "running"
        current_state = initial_state
        turn_count = 0
        try:
            async for step in app.astream(initial_state, stream_mode="values"):
                turn_count += 1
                current_state = step
                total_in_tokens = step.get("input_tokens", 0)
                total_out_tokens = step.get("output_tokens", 0)
                total_think_tokens = step.get("thinking_tokens", 0)
                context.n_input_tokens = total_in_tokens
                context.n_output_tokens = total_out_tokens
                if time.time() - start_time > max_wall_clock:
                    final_status = "max_time_reached"
                    break
                if step.get("finished", False) or turn_count >= max_turns:
                    break
            final_status = "success" if current_state.get("task_success", True) and current_state.get("finished") else "failed"
        except (asyncio.CancelledError, asyncio.TimeoutError):
            final_status = "timeout"
        except Exception as e:
            logger.error(f"Error in experiment LGAgent execution: {e}")
            final_status = f"error: {e}"
            if is_connection_error(e):
                raise
        finally:
            exec_time = time.time() - start_time
            trajectory = []
            for msg in current_state.get("messages", []):
                kwargs = getattr(msg, "additional_kwargs", {}) or {}
                trajectory.append({
                    "type": msg.__class__.__name__,
                    "role": kwargs.get("role") or getattr(msg, "name", "Assistant"),
                    "content": getattr(msg, "content", str(msg)),
                    "duration_sec": kwargs.get("duration_sec", 0.0),
                    "input_tokens": kwargs.get("input_tokens", 0),
                    "output_tokens": kwargs.get("output_tokens", 0),
                    "thinking_tokens": kwargs.get("thinking_tokens", 0),
                    **({"tool_calls": msg.tool_calls} if hasattr(msg, "tool_calls") and msg.tool_calls else {}),
                })

            if hasattr(self, "logs_dir") and self.logs_dir:
                logs_path = Path(self.logs_dir)
                logs_path.mkdir(parents=True, exist_ok=True)
                try:
                    with open(logs_path / "trajectory.json", "w", encoding="utf-8") as f:
                        json.dump(trajectory, f, indent=2, ensure_ascii=False)
                except Exception as exc:
                    logger.warning(f"Could not write trajectory to {logs_path}: {exc}")

            task_name = (context.metadata or {}).get("test_name")
            if not task_name or task_name == "unknown_task":
                if hasattr(self, "logs_dir") and self.logs_dir:
                    p = Path(self.logs_dir)
                    task_name = p.parent.name.split("__")[0] if p.name == "agent" and p.parent else p.name.split("__")[0]
                else:
                    task_name = getattr(context, "task_id", "unknown_task")
            run_meta = RunMetadata(
                agent_name=self.get_agent_name(),
                agent_type=self.agent_type,
                llm=self.llm,
                reasoning_effort=str(current_state.get("reasoning_effort", self.reasoning_effort)),
                agent_version=self.version() or "0.1.0",
                test_name=task_name,
                total_input_tokens=total_in_tokens,
                total_output_tokens=total_out_tokens,
                total_thinking_tokens=total_think_tokens,
                tokens_by_agent=current_state.get("tokens_by_agent", {}),
                execution_time_sec=exec_time,
                cutoff_time_sec=float(max_wall_clock),
                final_status=final_status,
                trajectory=trajectory,
            )
            log_run(run_meta)

Agent = LGAgent