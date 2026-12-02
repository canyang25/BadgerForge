import json
import logging
import os
import time
from pathlib import Path
import asyncio

from harbor.agents.base import BaseAgent
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext
from langchain_core.messages import HumanMessage, AIMessage, ToolMessage

from lg_agent.graph import create_agent_graph, is_connection_error
from lg_agent.models import RunMetadata
from lg_agent.observability import log_run

logger = logging.getLogger("lg_agent")

try:
    from dotenv import load_dotenv
    for env_path in [Path(".env"), Path(__file__).resolve().parent.parent / ".env", Path(__file__).resolve().parent.parent / "starter" / ".env"]:
        if env_path.is_file():
            load_dotenv(env_path, override=False)
            break
except ImportError:
    pass

MAX_TURNS = int(os.environ.get("AGENT_MAX_TURNS", "250"))
MAX_WALL_CLOCK_SEC = int(os.environ.get("AGENT_MAX_WALL_CLOCK_SEC", "1500"))
COMMAND_TIMEOUT_SEC = int(os.environ.get("AGENT_COMMAND_TIMEOUT_SEC", "300"))

class LGAgent(BaseAgent):
    @staticmethod
    def name() -> str:
        return "lg_agent"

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

        api_key = (
            os.environ.get("OPENAI_API_KEY")
            or os.environ.get("OPEN_AI_KEY")
            or os.environ.get("LLM_API_KEY")
        )
        if not api_key or not api_key.strip() or api_key.strip() == "dummy":
            logger.error("OPEN_AI_KEY (or OPENAI_API_KEY) is not specified. Benchmark cannot run.")
            raise SystemExit("Error: OPEN_AI_KEY (or OPENAI_API_KEY) is not specified. The benchmark cannot run.")

        if "OPENAI_API_KEY" not in os.environ:
            os.environ["OPENAI_API_KEY"] = api_key
        
        # Build graph
        app = create_agent_graph(
            environment,
            command_timeout_sec=COMMAND_TIMEOUT_SEC,
            model_name=getattr(self, "model_name", None),
        )
        
        # Initialize state
        initial_msg = HumanMessage(content=instruction)
        initial_msg.additional_kwargs = {
            "role": "User",
            "duration_sec": 0.0,
            "input_tokens": 0,
            "output_tokens": 0,
        }
        
        enable_thinking_default = os.environ.get("ENABLE_THINKING", "true").lower() in ("true", "1", "yes")

        initial_state = {
            "messages": [initial_msg],
            "sender": "Supervisor",
            "next_agent": "",
            "finished": False,
            "task_success": False,
            "input_tokens": 0,
            "output_tokens": 0,
            "tokens_by_agent": {},
            "action_taken": False,
            "worker_turn_budget": 20,
            "reasoning_effort": "low",
            "enable_thinking": enable_thinking_default,
        }
        
        total_in_tokens = 0
        total_out_tokens = 0
        final_status = "running"
        turn_count = 0
        current_state = initial_state
        
        try:
            # Run graph iteratively to update context and handle max turns
            async for step in app.astream(initial_state, stream_mode="values"):
                turn_count += 1
                current_state = step
                
                # GraphState now uses Annotated[..., operator.add] for tokens, so the state emits cumulative totals
                total_in_tokens = step.get("input_tokens", 0)
                total_out_tokens = step.get("output_tokens", 0)
                
                # Context updates for Harbor per turn
                context.n_input_tokens = total_in_tokens
                context.n_output_tokens = total_out_tokens
                context.metadata = {
                    **(context.metadata or {}),
                    "turns": turn_count,
                    "finished": step.get("finished", False),
                    "tokens_by_agent": step.get("tokens_by_agent", {}),
                    "messages": [
                        {
                            "role": "user" if isinstance(m, HumanMessage) else ("tool" if isinstance(m, ToolMessage) else "assistant"),
                            "content": m.content if hasattr(m, "content") else str(m),
                            **({"name": m.name} if hasattr(m, "name") and m.name else {})
                        }
                        for m in step.get("messages", [])
                    ],
                }
                
                if time.time() - start_time > MAX_WALL_CLOCK_SEC:
                    final_status = "max_time_reached"
                    break
                
                if step.get("finished", False) or turn_count >= MAX_TURNS:
                    break
                    
            if current_state.get("finished"):
                context.metadata["finished"] = True
                final_status = "success" if current_state.get("task_success", True) else "failed"
            elif final_status == "running":
                final_status = "max_turns_reached"

        except asyncio.CancelledError:
            final_status = "timeout"
        except asyncio.TimeoutError:
            final_status = "timeout"
        except Exception as e:
            logger.error(f"Error in run: {e}")
            final_status = f"error: {str(e)}"
            if is_connection_error(e):
                logger.critical(f"Connection error returned: {e}. Stopping benchmark run.")
                raise SystemExit(f"Connection error returned: {e}. The benchmark cannot run.") from e
        finally:
            if final_status == "running":
                final_status = "timeout"
            context.n_input_tokens = total_in_tokens
            context.n_output_tokens = total_out_tokens
            exec_time = time.time() - start_time

            # Serialize messages for the trajectory
            trajectory = []
            for msg in current_state.get("messages", []):
                msg_dict = {
                    "type": msg.__class__.__name__,
                    "content": getattr(msg, "content", str(msg)),
                }
                if hasattr(msg, "tool_calls") and msg.tool_calls:
                    msg_dict["tool_calls"] = msg.tool_calls
                if hasattr(msg, "tool_call_id") and msg.tool_call_id:
                    msg_dict["tool_call_id"] = msg.tool_call_id
                if hasattr(msg, "name") and msg.name:
                    msg_dict["name"] = msg.name

                kwargs = getattr(msg, "additional_kwargs", {}) or {}
                role = kwargs.get("role")
                if not role:
                    if hasattr(msg, "name") and msg.name:
                        role = msg.name
                    elif isinstance(msg, HumanMessage):
                        c = str(getattr(msg, "content", ""))
                        if "Message from Supervisor" in c:
                            role = "Supervisor"
                        elif "SYSTEM WARNING" in c:
                            role = "System"
                        else:
                            role = "User"
                    elif isinstance(msg, ToolMessage):
                        role = f"Tool ({getattr(msg, 'name', 'tool')})"
                    elif isinstance(msg, AIMessage):
                        role = "Assistant"
                    else:
                        role = msg.__class__.__name__

                msg_dict["role"] = role
                msg_dict["duration_sec"] = kwargs.get("duration_sec", 0.0)

                in_tok = kwargs.get("input_tokens", 0)
                out_tok = kwargs.get("output_tokens", 0)
                msg_dict["input_tokens"] = in_tok
                msg_dict["output_tokens"] = out_tok

                trajectory.append(msg_dict)

            # Save trajectory.json directly into self.logs_dir for Harbor
            if hasattr(self, "logs_dir") and self.logs_dir:
                logs_path = Path(self.logs_dir)
                logs_path.mkdir(parents=True, exist_ok=True)
                trajectory_file = logs_path / "trajectory.json"
                try:
                    with open(trajectory_file, "w", encoding="utf-8") as f:
                        json.dump(trajectory, f, indent=2, ensure_ascii=False)
                except Exception as exc:
                    logger.error(f"Failed writing trajectory to {trajectory_file}: {exc}")

            # Derive task name from logs_dir or metadata
            task_name = context.metadata.get("test_name")
            if not task_name or task_name == "unknown_task":
                if hasattr(self, "logs_dir") and self.logs_dir:
                    p = Path(self.logs_dir)
                    if p.name == "agent" and p.parent:
                        task_name = p.parent.name.split("__")[0]
                    else:
                        task_name = p.name.split("__")[0]
                elif getattr(context, "task_id", None):
                    task_name = getattr(context, "task_id")
                else:
                    task_name = "unknown_task"

            # Run metadata logging
            run_meta = RunMetadata(
                agent_version=self.version(),
                test_name=task_name,
                reasoning_effort=current_state.get("reasoning_effort", "low"),
                total_input_tokens=total_in_tokens,
                total_output_tokens=total_out_tokens,
                tokens_by_agent=current_state.get("tokens_by_agent", {}),
                execution_time_sec=exec_time,
                final_status=final_status,
                trajectory=trajectory,
            )
            try:
                log_run(run_meta)
            except Exception as exc:
                logger.error(f"Failed to log run: {exc}")
