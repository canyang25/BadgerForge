import importlib
import inspect
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

from harbor.agents.base import BaseAgent
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext

from experiment.telemetry import record_experiment_run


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

def _resolve_starter_base_class() -> type[BaseAgent]:
    """Dynamically locate and return the starter BaseAgent from BadgerForge/starter."""
    project_root = Path(__file__).resolve().parents[3]
    starter_dir = project_root / "starter"
    if str(starter_dir) not in sys.path:
        sys.path.insert(0, str(starter_dir))
    if str(project_root) not in sys.path:
        sys.path.insert(0, str(project_root))

    candidate_modules = [
        "starter.agent",
        "starter.agent.agent",
        "agent",
    ]

    for mod_path in candidate_modules:
        try:
            mod = importlib.import_module(mod_path)
            for attr_name in dir(mod):
                val = getattr(mod, attr_name)
                if (
                    inspect.isclass(val)
                    and issubclass(val, BaseAgent)
                    and val is not BaseAgent
                ):
                    return val
        except ImportError:
            continue

    return BaseAgent


_BaseStarter = _resolve_starter_base_class()


class StarterAgent(_BaseStarter):
    """
    Parameterized Starter Agent.

    Supports configuring:
      - llm (e.g., 'qwen3.8-27b', 'inkling-2-mini')
      - reasoning_effort ('dynamic', 'low', 'medium', 'xhigh', 0.0, 0.25, 0.5, 0.75, 0.9, 0.99)
      - agent_name (reported in telemetry)
    """

    agent_type: str = "starter"
    agent_display_name: str = "starter_agent"
    llm: str = "qwen3.8-27b"
    reasoning_effort: Any = "dynamic"

    def __init__(
        self,
        llm: str | None = None,
        reasoning_effort: Any = None,
        agent_name: str | None = None,
        *args: Any,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self.llm = (
            llm
            or os.environ.get("EXPERIMENT_LLM")
            or os.environ.get("LLM_MODEL")
            or self.llm
        )
        configured_effort = (
            reasoning_effort
            if reasoning_effort is not None
            else os.environ.get("EXPERIMENT_REASONING_EFFORT", self.reasoning_effort)
        )
        self.reasoning_effort = configured_effort
        self.agent_display_name = (
            agent_name
            or os.environ.get("EXPERIMENT_AGENT_NAME")
            or self.agent_display_name
        )

    @classmethod
    def name(cls) -> str:
        return getattr(cls, "agent_display_name", "starter_agent")

    def version(self) -> str | None:
        return "0.1.0"

    async def setup(self, environment: BaseEnvironment) -> None:
        pass

    async def run(
        self,
        instruction: str,
        environment: BaseEnvironment,
        context: AgentContext,
    ) -> None:
        start_time = time.time()

        base_url = (
            os.environ.get("LLM_BASE_URL")
            or os.environ.get("OPENAI_BASE_URL")
            or "https://llm-gw01.doit.wisc.edu/v1"
        )
        api_key = (
            os.environ.get("OPENAI_API_KEY")
            or os.environ.get("OPEN_AI_KEY")
            or os.environ.get("LLM_API_KEY")
        )
        if not api_key or not api_key.strip() or api_key.strip() == "dummy":
            raise SystemExit("Error: OPENAI_API_KEY / OPEN_AI_KEY is required to run the agent.")
        if base_url:
            os.environ["OPENAI_BASE_URL"] = base_url
            os.environ["LLM_BASE_URL"] = base_url
        os.environ["OPENAI_API_KEY"] = api_key
        os.environ["LLM_API_KEY"] = api_key

        # Inject model configurations into runtime environment
        os.environ["LLM_MODEL"] = str(self.llm)
        os.environ["OPENAI_MODEL"] = str(self.llm)
        is_inkling = "inkling" in str(self.llm).lower()

        effort_str = str(self.reasoning_effort)
        api_effort = effort_str.lower()
        try:
            val = float(api_effort)
            if val > 1.0:
                val = val / 10.0
            if val <= 0.005:
                api_effort = "none"
            elif val <= 0.15:
                api_effort = "minimal"
            elif val <= 0.35:
                api_effort = "low"
            elif val <= 0.65:
                api_effort = "medium"
            elif val <= 0.85:
                api_effort = "high"
            elif val <= 0.95:
                api_effort = "xhigh"
            else:
                api_effort = "max"
        except ValueError:
            if api_effort in ("2.5", "low"):
                api_effort = "low"
            elif api_effort in ("5", "5.0", "medium"):
                api_effort = "medium"
            elif api_effort in ("7.5", "high"):
                api_effort = "high"
            elif api_effort in ("9", "0.9", "xhigh"):
                api_effort = "xhigh"
            elif api_effort in ("99", "0.99", "max"):
                api_effort = "max"
            elif api_effort in ("0", "0.0", "none", "false"):
                api_effort = "none"

        if effort_str.lower() != "dynamic":
            os.environ["REASONING_EFFORT"] = api_effort
            os.environ["OPENAI_REASONING_EFFORT"] = api_effort
            if not is_inkling and (api_effort == "none" or effort_str.lower() in ("none", "false")):
                os.environ["ENABLE_THINKING"] = "false"
            else:
                os.environ["ENABLE_THINKING"] = "true"

        captured_trajectory: list[dict[str, Any]] = [
            {
                "type": "HumanMessage",
                "role": "User",
                "content": instruction,
                "duration_sec": 0.0,
                "input_tokens": 0,
                "output_tokens": 0,
                "thinking_tokens": 0,
            }
        ]

        # Intercept environment commands
        orig_env_exec = environment.exec
        async def tracking_exec(*args: Any, **kwargs: Any) -> Any:
            t0 = time.time()
            res = await orig_env_exec(*args, **kwargs)
            dur = time.time() - t0
            cmd = kwargs.get("command") or (args[0] if args else "")
            out = getattr(res, "stdout", "") or getattr(res, "stderr", "") or ""
            captured_trajectory.append({
                "type": "ToolMessage",
                "role": "Tool (ExecuteCommand)",
                "content": f"Command: {cmd}\nExit Code: {getattr(res, 'return_code', 0)}\nOutput:\n{out}",
                "duration_sec": dur,
                "input_tokens": 0,
                "output_tokens": 0,
                "thinking_tokens": 0,
            })
            return res
        environment.exec = tracking_exec

        # Intercept LLM completions
        orig_sync_create = None
        orig_async_create = None
        try:
            import openai.resources.chat.completions as cc_mod
            orig_sync_create = cc_mod.Completions.create
            orig_async_create = cc_mod.AsyncCompletions.create

            def _log_turn(res: Any, dur: float) -> None:
                usage = getattr(res, "usage", None)
                if isinstance(usage, dict):
                    in_tok = usage.get("prompt_tokens", 0) or usage.get("prompt_token_count", 0) or 0
                    out_tok = usage.get("completion_tokens", 0) or usage.get("candidates_token_count", 0) or 0
                    c_details = usage.get("completion_tokens_details") or {}
                    think_tok = (
                        c_details.get("reasoning_tokens", 0)
                        or usage.get("thoughts_token_count", 0)
                        or usage.get("reasoning_tokens", 0)
                        or 0
                    )
                elif usage:
                    in_tok = getattr(usage, "prompt_tokens", 0) or getattr(usage, "prompt_token_count", 0) or 0
                    out_tok = getattr(usage, "completion_tokens", 0) or getattr(usage, "candidates_token_count", 0) or 0
                    c_details = getattr(usage, "completion_tokens_details", None)
                    think_tok = (
                        getattr(c_details, "reasoning_tokens", 0)
                        or getattr(usage, "thoughts_token_count", 0)
                        or getattr(usage, "reasoning_tokens", 0)
                        or 0
                    )
                else:
                    in_tok = 0
                    out_tok = 0
                    think_tok = 0
                choice = res.choices[0] if getattr(res, "choices", None) else None
                msg = getattr(choice, "message", None) if choice else None
                content = getattr(msg, "content", "") if msg else str(res)
                raw_tools = getattr(msg, "tool_calls", None) if msg else None
                item: dict[str, Any] = {
                    "type": "AIMessage",
                    "role": "Assistant",
                    "content": content or "",
                    "duration_sec": dur,
                    "input_tokens": in_tok,
                    "output_tokens": out_tok,
                    "thinking_tokens": think_tok,
                }
                if raw_tools:
                    item["tool_calls"] = [
                        {
                            "id": getattr(tc, "id", str(i)),
                            "name": getattr(getattr(tc, "function", None), "name", "tool"),
                            "args": getattr(getattr(tc, "function", None), "arguments", {}),
                        }
                        for i, tc in enumerate(raw_tools)
                    ]
                captured_trajectory.append(item)

            def tracking_sync_create(*args: Any, **kwargs: Any) -> Any:
                t0 = time.time()
                if api_effort and kwargs.get("reasoning_effort") is None:
                    kwargs["reasoning_effort"] = api_effort
                if not is_inkling and api_effort == "none":
                    kwargs.setdefault("extra_body", {})["enable_thinking"] = False
                kwargs.setdefault("extra_body", {}).setdefault("litellm_params", {})["max_tokens"] = 1048576
                res = orig_sync_create(*args, **kwargs)
                _log_turn(res, time.time() - t0)
                return res

            async def tracking_async_create(*args: Any, **kwargs: Any) -> Any:
                t0 = time.time()
                if api_effort and kwargs.get("reasoning_effort") is None:
                    kwargs["reasoning_effort"] = api_effort
                if not is_inkling and api_effort == "none":
                    kwargs.setdefault("extra_body", {})["enable_thinking"] = False
                kwargs.setdefault("extra_body", {}).setdefault("litellm_params", {})["max_tokens"] = 1048576
                res = await orig_async_create(*args, **kwargs)
                _log_turn(res, time.time() - t0)
                return res

            cc_mod.Completions.create = tracking_sync_create
            cc_mod.AsyncCompletions.create = tracking_async_create
        except Exception:
            pass

        final_status = "running"
        try:
            await super().run(instruction, environment, context)
            final_status = "success"
        except Exception as exc:
            final_status = f"error: {exc}"
            raise
        finally:
            environment.exec = orig_env_exec
            if orig_sync_create is not None:
                cc_mod.Completions.create = orig_sync_create
            if orig_async_create is not None:
                cc_mod.AsyncCompletions.create = orig_async_create

            exec_time = time.time() - start_time

            # Derive task name
            task_name = (context.metadata or {}).get("test_name")
            if not task_name or task_name == "unknown_task":
                if hasattr(self, "logs_dir") and self.logs_dir:
                    p = Path(self.logs_dir)
                    task_name = p.parent.name.split("__")[0] if p.name == "agent" and p.parent else p.name.split("__")[0]
                elif getattr(context, "task_id", None):
                    task_name = getattr(context, "task_id")
                elif getattr(context, "agent_dir", None):
                    p = Path(context.agent_dir)
                    task_name = p.parent.name.split("__")[0] if p.name == "agent" and p.parent else p.name.split("__")[0]
                else:
                    task_name = "unknown_task"

            trajectory = None
            candidate_paths: list[Path] = []
            if hasattr(self, "logs_dir") and self.logs_dir:
                candidate_paths.append(Path(self.logs_dir) / "trajectory.json")
            if getattr(context, "agent_dir", None):
                candidate_paths.append(Path(context.agent_dir) / "trajectory.json")
            if getattr(context, "trial_dir", None):
                candidate_paths.append(Path(context.trial_dir) / "agent" / "trajectory.json")
                candidate_paths.append(Path(context.trial_dir) / "trajectory.json")
            if hasattr(environment, "host_dir") and environment.host_dir:
                candidate_paths.append(Path(environment.host_dir) / "agent" / "trajectory.json")
                candidate_paths.append(Path(environment.host_dir) / "trajectory.json")

            for traj_file in candidate_paths:
                if traj_file.is_file():
                    try:
                        with open(traj_file, "r", encoding="utf-8") as f:
                            trajectory = json.load(f)
                        if trajectory:
                            break
                    except Exception:
                        pass

            if not trajectory and hasattr(context, "trajectory"):
                trajectory = getattr(context, "trajectory")
            elif not trajectory and hasattr(self, "trajectory"):
                trajectory = getattr(self, "trajectory")

            captured_has_tokens = any(
                s.get("input_tokens", 0) > 0 or s.get("output_tokens", 0) > 0
                for s in captured_trajectory
            )
            traj_has_tokens = any(
                s.get("input_tokens", 0) > 0 or s.get("output_tokens", 0) > 0
                for s in (trajectory or [])
            )
            if (not trajectory or not traj_has_tokens) and captured_has_tokens:
                trajectory = captured_trajectory
            elif not trajectory and len(captured_trajectory) > 1:
                trajectory = captured_trajectory

            tot_in = getattr(context, "n_input_tokens", 0) or (
                sum(s.get("input_tokens", 0) for s in (trajectory or []))
            )
            tot_out = getattr(context, "n_output_tokens", 0) or (
                sum(s.get("output_tokens", 0) for s in (trajectory or []))
            )
            tot_think = sum(s.get("thinking_tokens", 0) for s in (trajectory or []))
            if tot_in == 0 and captured_has_tokens:
                tot_in = sum(s.get("input_tokens", 0) for s in captured_trajectory)
                tot_out = sum(s.get("output_tokens", 0) for s in captured_trajectory)
                tot_think = sum(s.get("thinking_tokens", 0) for s in captured_trajectory)

            task_timeout = (
                getattr(environment, "timeout", None)
                or getattr(context, "timeout", None)
                or getattr(getattr(environment, "task", None), "timeout", None)
            )
            cutoff_sec = (
                float(task_timeout)
                if task_timeout and isinstance(task_timeout, (int, float))
                else float(os.environ.get("AGENT_MAX_WALL_CLOCK_SEC", "1800"))
            )

            record_experiment_run(
                agent_name=self.agent_display_name,
                agent_type=self.agent_type,
                llm=self.llm,
                reasoning_effort=self.reasoning_effort,
                test_name=task_name,
                execution_time_sec=exec_time,
                cutoff_time_sec=cutoff_sec,
                final_status=final_status,
                total_input_tokens=tot_in,
                total_output_tokens=tot_out,
                total_thinking_tokens=tot_think,
                trajectory=trajectory,
            )

Agent = StarterAgent