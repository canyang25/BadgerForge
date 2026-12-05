import os
from experiment.base_agents import StarterExperimentAgent


class StarterInkling75(StarterExperimentAgent):
    agent_display_name = "starter_inkling_75"
    llm = os.environ.get("INKLING_MODEL", "inkling-2-mini")
    reasoning_effort = 0.75


Agent = StarterInkling75