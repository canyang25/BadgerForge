"""A rejected request after the first turn ends the task normally.

With the doubled time limit and 200 turns, the longest trials can outgrow the
model's 262k-token context window, and the gateway answers 400. If that
exception left run(), Harbor 0.24 would record the error and skip the
verifier, so work already done would never be graded.
"""

import asyncio
from types import SimpleNamespace

import httpx
import pytest
from harbor.models.agent.context import AgentContext
from openai import BadRequestError

import agent.agent as agent_module
from agent.agent import BaselineAgent

COMMAND = "```bash\nls\n```"


def too_long():
    return BadRequestError(
        "This model's maximum context length is 262144 tokens",
        response=httpx.Response(400, request=httpx.Request("POST", "http://x")),
        body=None,
    )


class ScriptedLLM:
    """Plays back replies; an exception in the list is raised instead."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.last_truncated = False
        self.last_notes = ""
        self.n_overruns = 0
        self.n_thinking_off_calls = 0
        self.thinking_off_rejected = False

    async def chat(self, messages, temperature=None):
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply, {"prompt_tokens": 10, "completion_tokens": 5}


class FakeEnvironment:
    def __init__(self):
        self.commands = []

    async def exec(self, command, timeout_sec):
        self.commands.append(command)
        return SimpleNamespace(stdout="ok", stderr="", return_code=0)


def run(monkeypatch, tmp_path, replies):
    monkeypatch.setattr(agent_module, "LLMClient", lambda model_name=None: ScriptedLLM(replies))
    context = AgentContext()
    env = FakeEnvironment()
    asyncio.run(BaselineAgent(logs_dir=tmp_path).run("do the task", env, context))
    return context, env


def test_a_late_rejection_stops_the_task_without_raising(monkeypatch, tmp_path):
    context, env = run(monkeypatch, tmp_path, [COMMAND, COMMAND, too_long()])
    assert len(env.commands) == 2  # the work done so far stays for the verifier
    assert context.metadata["stop_reason"] == "request_rejected"
    assert "maximum context length" in context.metadata["request_error"]


def test_a_rejection_on_the_first_turn_still_raises(monkeypatch, tmp_path):
    # A bad model name or parameter should fail loudly, not as a quiet zero.
    with pytest.raises(BadRequestError):
        run(monkeypatch, tmp_path, [too_long()])
