"""Configuration and experimentation parameters for the ADK agent."""

import os
from dataclasses import dataclass, field
from typing import Optional


@dataclass
class ADKConfig:
    """Hyperparameters and runtime settings for agent runs."""

    model_name: str = field(
        default_factory=lambda: os.getenv("EXPERIMENT_LLM")
        or os.getenv("LLM_MODEL")
        or os.getenv("OPENAI_MODEL")
        or os.getenv("MODEL_NAME", "qwen3.8-27b")
    )
    agent_name: str = field(
        default_factory=lambda: os.getenv("EXPERIMENT_AGENT_NAME")
        or os.getenv("AGENT_NAME", "adk_agent")
    )
    agent_type: str = "adk"
    openai_api_key: Optional[str] = field(
        default_factory=lambda: os.getenv("OPENAI_API_KEY")
        or os.getenv("OPEN_API_KEY")
        or os.getenv("LLM_API_KEY")
        or os.getenv("BADGERBRAIN_API_KEY")
        or os.getenv("API_KEY")
    )
    openai_api_base: Optional[str] = field(
        default_factory=lambda: os.getenv("OPENAI_BASE_URL")
        or os.getenv("OPENAI_API_BASE")
        or os.getenv("LLM_BASE_URL")
    )
    reasoning_level: Optional[float | str] = field(
        default_factory=lambda: os.getenv("EXPERIMENT_REASONING_EFFORT")
        or os.getenv("REASONING_EFFORT")
        or os.getenv("REASONING_LEVEL", "0.75")
    )
    temperature: float = field(
        default_factory=lambda: float(os.getenv("TEMPERATURE", "0.0"))
    )
    max_turns: int = field(
        default_factory=lambda: int(os.getenv("MAX_TURNS", "250"))
    )
    max_wall_clock_sec: float = field(
        default_factory=lambda: float(os.getenv("MAX_WALL_CLOCK_SEC", "1800.0"))
    )
    experiment_group: Optional[str] = field(
        default_factory=lambda: os.getenv("OKF_RUN_FOLDER")
        or os.getenv("EXPERIMENT_GROUP")
    )
    runs_dir: str = field(
        default_factory=lambda: os.getenv(
            "RUNS_DIR", "experiment/.okf/runs"
        )
    )