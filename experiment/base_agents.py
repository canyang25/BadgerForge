import importlib
import inspect
import os
import time
from typing import Any

from harbor.agents.base import BaseAgent
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext
from langchain_openai import ChatOpenAI

import lg_agent.observability
from experiment.telemetry import record_experiment_run
from lg_agent.agent import LGAgent, COMMAND_TIMEOUT_SEC
import lg_agent.graph as graph_module


class LangGraphExperimentAgent(LGAgent):
    """Configurable LangGraph agent accepting LLM and fixed or dynamic reasoning effort."""

    agent_type: str = "lang chain"
    agent_display_name: str = "lg_agent"
    llm: str = "qwen3.8-27b"
    reasoning_effort: Any = "dynamic"

    @classmethod
    def name(cls) -> str:
        return cls.agent_display_name

    async def run(
        self,
        instruction: str,
        environment: BaseEnvironment,
        context: AgentContext,
    ) -> None:
        # Configure model environment
        os.environ["LLM_MODEL"] = self.llm
        os.environ["OPENAI_MODEL"] = self.llm
        self.model_name = self.llm

        # Intercept lg_agent observability calls to capture experiment metadata
        orig_log_run = lg_agent.observability.log_run

        def patched_log_run(metadata: Any) -> None:
            effective_reasoning = (
                metadata.reasoning_effort
                if self.reasoning_effort == "dynamic"
                else self.reasoning_effort
            )
            record_experiment_run(
                agent_name=self.name(),
                agent_type=self.agent_type,
                llm=self.llm,
                reasoning_effort=effective_reasoning,
                test_name=metadata.test_name,
                execution_time_sec=metadata.execution_time_sec,
                final_status=metadata.final_status,
                total_input_tokens=metadata.total_input_tokens,
                total_output_tokens=metadata.total_output_tokens,
                tokens_by_agent=metadata.tokens_by_agent,
                trajectory=metadata.trajectory,
                run_id=metadata.run_id,
            )

        lg_agent.observability.log_run = patched_log_run

        # Override model client reasoning if a non-dynamic level is specified
        orig_create_graph = graph_module.create_agent_graph
        if self.reasoning_effort != "dynamic":
            def custom_create_graph(env: Any, command_timeout_sec: int = 120, model_name: str | None = None):
                base_url = os.environ.get("LLM_BASE_URL") or os.environ.get("OPENAI_BASE_URL", "https://llm-gw01.doit.wisc.edu/v1")
                api_key = os.environ.get("OPENAI_API_KEY") or os.environ.get("OPEN_AI_KEY") or os.environ.get("LLM_API_KEY")
                base_m = model_name or self.llm
                
                # Worker client explicitly uses the configured reasoning effort tier
                custom_client = ChatOpenAI(
                    model=base_m,
                    base_url=base_url,
                    api_key=api_key,
                    timeout=300,
                    max_retries=5,
                    max_tokens=16384,
                    extra_body={"enable_thinking": True, "reasoning_effort": self.reasoning_effort},
                )
                return orig_create_graph(env, command_timeout_sec=command_timeout_sec, model_name=base_m)
            graph_module.create_agent_graph = custom_create_graph

        try:
            await super().run(instruction, environment, context)
        finally:
            lg_agent.observability.log_run = orig_log_run
            graph_module.create_agent_graph = orig_create_graph


def _load_starter_agent_class() -> type[BaseAgent]:
    candidates = ["starter.agent", "starter.agent.agent", "BadgerForge.starter.agent"]
    for mod_path in candidates:
        try:
            mod = importlib.import_module(mod_path)
            for attr in dir(mod):
                val = getattr(mod, attr)
                if inspect.isclass(val) and issubclass(val, BaseAgent) and val is not BaseAgent:
                    return val
        except ImportError:
            continue
    return BaseAgent


_StarterAgentBase = _load_starter_agent_class()


class StarterExperimentAgent(_StarterAgentBase):
    """Configurable Starter agent accepting LLM and reasoning effort."""

    agent_type: str = "starter"
    agent_display_name: str = "starter_agent"
    llm: str = "qwen3.8-27b"
    reasoning_effort: Any = "low"

    @classmethod
    def name(cls) -> str:
        return cls.agent_display_name

    async def run(
        self,
        instruction: str,
        environment: BaseEnvironment,
        context: AgentContext,
    ) -> None:
        start_t = time.time()
        os.environ["LLM_MODEL"] = self.llm
        os.environ["OPENAI_MODEL"] = self.llm
        os.environ["REASONING_EFFORT"] = str(self.reasoning_effort)
        os.environ["OPENAI_REASONING_EFFORT"] = str(self.reasoning_effort)
        if str(self.reasoning_effort).lower() in ("none", "false"):
            os.environ["ENABLE_THINKING"] = "false"
        else:
            os.environ["ENABLE_THINKING"] = "true"

        status = "success"
        try:
            await super().run(instruction, environment, context)
        except Exception:
            status = "failed"
            raise
        finally:
            exec_time = time.time() - start_t
            task_name = (context.metadata or {}).get("test_name") or getattr(context, "task_id", "unknown_task")
            in_tok = getattr(context, "n_input_tokens", 0) or 0
            out_tok = getattr(context, "n_output_tokens", 0) or 0
            record_experiment_run(
                agent_name=self.name(), agent_type=self.agent_type, llm=self.llm,
                reasoning_effort=self.reasoning_effort, test_name=task_name, execution_time_sec=exec_time,
                final_status=status, total_input_tokens=in_tok, total_output_tokens=out_tok,
            )