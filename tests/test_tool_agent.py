"""ToolCallAgent: one bash tool, native tool calls, run on the host.

The requests go through a fake OpenAI client and the commands through a fake
container, so these tests check the loop itself: what is sent, what is run,
when it stops, and what Harbor gets back.
"""

import asyncio
import copy
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from harbor.agents.base import BaseAgent
from harbor.models.agent.context import AgentContext
from openai import BadRequestError

import agent.tool_agent as tool_module
from agent.llm import THINKING_OFF_BODY
from agent.tool_agent import (
    BASH_TOOL,
    CUT_OFF_MESSAGE,
    FINISH_COMMAND_OUTPUT,
    NO_TOOL_CALL_MESSAGE,
    ToolCallAgent,
    ToolLLMClient,
    is_finish,
    observation,
)

REPO = Path(__file__).parent.parent
FINISH = f"echo {FINISH_COMMAND_OUTPUT}"


def call(command, name="bash", call_id=None):
    args = command if name == "raw" else json.dumps({"command": command})
    return SimpleNamespace(
        id=call_id, function=SimpleNamespace(name="bash" if name == "raw" else name, arguments=args)
    )


def reply(*calls, content="", reasoning="", finish="tool_calls", field="reasoning_content", usage=True):
    message = SimpleNamespace(content=content, tool_calls=list(calls) or None, **{field: reasoning})
    return SimpleNamespace(
        choices=[SimpleNamespace(message=message, finish_reason=finish)],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=100) if usage else None,
    )


def rejected(text="This model's maximum context length is 262144 tokens"):
    return BadRequestError(
        text, response=httpx.Response(400, request=httpx.Request("POST", "http://x")), body=None
    )


class Scripted:
    """Plays back replies (an exception is raised instead) and records each request."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    async def create(self, **kwargs):
        self.calls.append(copy.deepcopy(kwargs))
        item = self.replies.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class FakeEnvironment:
    def __init__(self, fail=()):
        self.commands = []
        self.envs = []
        self.timeouts = []
        self.fail = set(fail)

    async def exec(self, command, cwd=None, env=None, timeout_sec=None, user=None):
        self.commands.append(command)
        self.envs.append(env)
        self.timeouts.append(timeout_sec)
        if command in self.fail:
            raise TimeoutError("timed out")
        if command == FINISH:
            return SimpleNamespace(stdout=f"{FINISH_COMMAND_OUTPUT}\n", stderr="", return_code=0)
        return SimpleNamespace(stdout=f"out of {command}", stderr="", return_code=0)


def run(monkeypatch, tmp_path, replies, env=None, **settings):
    for name in ("AGENT_THINKING_CAP", "AGENT_OVERRUN_RECOVERY", "LLM_MAX_TOKENS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LLM_MODEL", "qwen3.8-27b")
    monkeypatch.setenv("LLM_API_KEY", "test")
    for name, value in settings.items():
        monkeypatch.setattr(tool_module, name, value)
    fake = Scripted(replies)

    def client(model_name=None):
        c = ToolLLMClient(model_name=model_name)
        c._client.chat.completions = fake
        return c

    monkeypatch.setattr(tool_module, "ToolLLMClient", client)
    context = AgentContext()
    env = env or FakeEnvironment()
    asyncio.run(ToolCallAgent(logs_dir=tmp_path).run("make it work", env, context))
    return context, env, fake


def test_runs_the_commands_and_stops_at_the_finish_command(monkeypatch, tmp_path):
    context, env, fake = run(monkeypatch, tmp_path, [
        reply(call("ls", call_id="a")),
        reply(call(FINISH, call_id="b")),
    ])
    assert env.commands == ["ls", FINISH]
    assert context.metadata["finished"] and context.metadata["stop_reason"] is None
    assert context.metadata["turns"] == 2 and context.metadata["commands"] == 2
    assert (context.n_input_tokens, context.n_output_tokens) == (20, 200)
    sent = fake.calls[1]["messages"]
    assert sent[-2]["role"] == "assistant" and sent[-2]["tool_calls"][0]["id"] == "a"
    assert sent[-1] == {"role": "tool", "tool_call_id": "a",
                        "content": json.dumps({"returncode": 0, "output": "out of ls"})}
    assert "make it work" in sent[1]["content"] and "180 seconds" in sent[1]["content"]


def test_every_request_has_the_bash_tool_and_the_settings(monkeypatch, tmp_path):
    _, env, fake = run(monkeypatch, tmp_path, [reply(call("ls")), reply(call(FINISH))])
    assert all(c["tools"] == [BASH_TOOL] for c in fake.calls)
    assert [c["temperature"] for c in fake.calls] == [0.6, 0.6]
    assert [c["max_tokens"] for c in fake.calls] == [8192, 8192]
    assert env.timeouts == [180, 180] and env.envs[0]["PAGER"] == "cat"


def test_several_tool_calls_run_in_order_each_with_its_answer(monkeypatch, tmp_path):
    context, env, fake = run(monkeypatch, tmp_path, [
        reply(call("ls"), call("pwd")),  # no ids from the server: the agent makes them
        reply(call(FINISH)),
    ])
    assert env.commands == ["ls", "pwd", FINISH]
    sent = fake.calls[1]["messages"]
    ids = [c["id"] for c in sent[-3]["tool_calls"]]
    assert ids == ["call_1_0", "call_1_1"]
    assert [m["tool_call_id"] for m in sent[-2:]] == ids


def test_the_finish_command_ends_the_task_even_mid_reply(monkeypatch, tmp_path):
    context, env, _ = run(monkeypatch, tmp_path, [reply(call(FINISH), call("rm -rf /app"))])
    assert env.commands == [FINISH] and context.metadata["finished"]


def test_a_cut_off_reply_gets_its_notes_and_then_the_full_budget(monkeypatch, tmp_path):
    cut = reply(reasoning="first idea. " + "thinking " * 50 + "last idea.", finish="length")
    context, env, fake = run(monkeypatch, tmp_path, [cut, reply(call("ls")), reply(call(FINISH))])
    assert [c["max_tokens"] for c in fake.calls] == [8192, 16384, 8192]
    note = fake.calls[1]["messages"][-1]
    assert note["role"] == "user" and note["content"].startswith(CUT_OFF_MESSAGE)
    assert "first idea." in note["content"] and "last idea." in note["content"]
    assert context.metadata["overruns"] == 1 and context.metadata["format_errors"] == 1
    assert env.commands == ["ls", FINISH]


def test_thinking_goes_off_after_two_cut_offs_in_a_row(monkeypatch, tmp_path):
    cut = reply(reasoning="long", finish="length")
    context, _, fake = run(monkeypatch, tmp_path, [cut, cut, reply(call(FINISH))])
    assert "extra_body" not in fake.calls[1]
    assert fake.calls[2]["extra_body"] == THINKING_OFF_BODY
    assert context.metadata["thinking_off_calls"] == 1


def test_five_replies_without_a_tool_call_give_up(monkeypatch, tmp_path):
    context, env, fake = run(monkeypatch, tmp_path, [reply(content="Let me look.")] * 5)
    assert env.commands == [] and len(fake.calls) == 5
    assert context.metadata["stop_reason"] == "no_action"
    assert fake.calls[1]["messages"][-1] == {"role": "user", "content": NO_TOOL_CALL_MESSAGE}
    # the unusable replies themselves are not kept
    assert not any(m["role"] == "assistant" for m in fake.calls[4]["messages"])


def test_a_good_call_resets_the_count(monkeypatch, tmp_path):
    none = reply(content="hmm")
    context, env, _ = run(monkeypatch, tmp_path, [none] * 4 + [reply(call("ls"))] + [none] * 4 + [reply(call(FINISH))])
    assert context.metadata["finished"] and env.commands == ["ls", FINISH]


def test_a_broken_tool_call_is_explained(monkeypatch, tmp_path):
    _, env, fake = run(monkeypatch, tmp_path, [
        reply(call("ls", name="python")),
        reply(call("{not json", name="raw")),
        reply(call(FINISH)),
    ])
    assert env.commands == [FINISH]
    assert "Unknown tool 'python'" in fake.calls[1]["messages"][-1]["content"]
    assert "Error parsing tool call arguments" in fake.calls[2]["messages"][-1]["content"]


def test_thinking_is_sent_back_with_the_reply(monkeypatch, tmp_path):
    _, _, fake = run(monkeypatch, tmp_path, [
        reply(call("ls"), reasoning="I should list files."),
        reply(call(FINISH)),
    ])
    assert fake.calls[1]["messages"][2]["reasoning_content"] == "I should list files."


def test_thinking_can_be_kept_out(monkeypatch, tmp_path):
    _, _, fake = run(monkeypatch, tmp_path, [
        reply(call("ls"), reasoning="I should list files."), reply(call(FINISH)),
    ], RESEND_THINKING=False)
    assert "reasoning_content" not in fake.calls[1]["messages"][2]


def test_a_rejected_request_retries_once_without_the_thinking(monkeypatch, tmp_path):
    context, env, fake = run(monkeypatch, tmp_path, [
        reply(call("ls"), reasoning="plan"),
        rejected("unknown field reasoning_content"),
        reply(call("pwd"), reasoning="more"),
        reply(call(FINISH)),
    ])
    assert env.commands == ["ls", "pwd", FINISH]
    assert "reasoning_content" in fake.calls[1]["messages"][2]
    assert not any("reasoning_content" in m for c in fake.calls[2:] for m in c["messages"])
    assert context.metadata["thinking_dropped"] and not context.metadata["resend_thinking"]


def test_a_late_rejection_stops_without_raising(monkeypatch, tmp_path):
    # Harbor skips the verifier when run() raises, so the work done must stay gradable.
    context, env, _ = run(monkeypatch, tmp_path, [reply(call("ls")), rejected(), rejected()])
    assert env.commands == ["ls"]
    assert context.metadata["stop_reason"] == "request_rejected"
    assert "maximum context length" in context.metadata["request_error"]


def test_a_rejection_on_the_first_step_raises(monkeypatch, tmp_path):
    with pytest.raises(BadRequestError):
        run(monkeypatch, tmp_path, [rejected("bad model name")])


def test_a_command_that_fails_to_run_is_reported(monkeypatch, tmp_path):
    _, env, fake = run(monkeypatch, tmp_path, [reply(call("sleep 999")), reply(call(FINISH))],
                       env=FakeEnvironment(fail={"sleep 999"}))
    shown = json.loads(fake.calls[1]["messages"][-1]["content"])
    assert shown["returncode"] == -1 and "timed out" in shown["exception_info"]


def test_the_step_limit_ends_the_task(monkeypatch, tmp_path):
    context, env, _ = run(monkeypatch, tmp_path, [reply(call("ls"))] * 3, MAX_TURNS=3)
    assert env.commands == ["ls"] * 3 and context.metadata["stop_reason"] == "max_turns"


def test_long_output_shows_its_head_and_tail():
    out = observation(SimpleNamespace(stdout="a" * 6000 + "b" * 6000, stderr="", return_code=0))
    shown = json.loads(out)
    assert shown["output_head"] == "a" * 5000 and shown["output_tail"] == "b" * 5000
    assert shown["elided_chars"] == 2000
    short = json.loads(observation(SimpleNamespace(stdout="x", stderr="warn", return_code=1)))
    assert short == {"returncode": 1, "output": "x\nwarn"}


def test_finishing_needs_the_word_first_and_success():
    ok = SimpleNamespace(stdout=f"\n{FINISH_COMMAND_OUTPUT}\n", stderr="", return_code=0)
    assert is_finish(ok)
    assert not is_finish(SimpleNamespace(stdout=f"{FINISH_COMMAND_OUTPUT}\n", stderr="", return_code=1))
    assert not is_finish(SimpleNamespace(stdout=f"done\n{FINISH_COMMAND_OUTPUT}", stderr="", return_code=0))
    assert not is_finish(TimeoutError("x"))


def test_harbor_can_load_it_by_import_path(tmp_path):
    # The rules require `harbor run --agent-import-path <module:Class>` without changes.
    from harbor.agents.factory import AgentFactory

    agent = AgentFactory.create_agent_from_import_path(
        "agent.tool_agent:ToolCallAgent", logs_dir=tmp_path, model_name="qwen3.8-27b"
    )
    assert isinstance(agent, BaseAgent) and agent.name() == "badgerforge-tool-agent"


def test_clean_environment_settings():
    names = ("AGENT_THINKING_CAP", "AGENT_OVERRUN_RECOVERY", "AGENT_MAX_TURNS", "LLM_MAX_TOKENS",
             "LLM_REASONING_EFFORT", "TOOL_AGENT_TEMPERATURE", "TOOL_AGENT_COMMAND_TIMEOUT_SEC",
             "TOOL_AGENT_MAX_FORMAT_ERRORS", "TOOL_AGENT_RESEND_THINKING")
    env = {k: v for k, v in os.environ.items() if k not in names}
    code = (
        "import agent.tool_agent as t\n"
        "c = t.ToolLLMClient('qwen3.8-27b')\n"
        "print(c.temperature, c.thinking_cap, c.overrun_recovery, c.max_tokens, t.MAX_TURNS,\n"
        "      t.COMMAND_TIMEOUT_SEC, t.MAX_FORMAT_ERRORS, t.RESEND_THINKING,\n"
        "      [k for k in c.extra_params() if k != 'tools'])\n"
    )
    out = subprocess.run([sys.executable, "-c", code], env=env, cwd=REPO,
                         capture_output=True, text=True, check=True).stdout
    assert out.splitlines() == ["0.6 8192 True 16384 200 180 5 True []"]


def test_a_late_rejection_with_thinking_retries_once_then_stops(monkeypatch, tmp_path):
    context, env, fake = run(monkeypatch, tmp_path, [
        reply(call("ls"), reasoning="plan"), rejected(), rejected(),
    ])
    assert env.commands == ["ls"] and len(fake.calls) == 3
    assert "reasoning_content" in fake.calls[1]["messages"][2]
    assert "reasoning_content" not in fake.calls[2]["messages"][2]
    assert context.metadata["stop_reason"] == "request_rejected"
    assert context.metadata["thinking_dropped"]


def test_thinking_comes_back_under_the_field_it_arrived_in(monkeypatch, tmp_path):
    _, _, fake = run(monkeypatch, tmp_path, [
        reply(call("ls"), reasoning="plan", field="reasoning"), reply(call(FINISH)),
    ])
    sent = fake.calls[1]["messages"][2]
    assert sent["reasoning"] == "plan" and "reasoning_content" not in sent


def test_blank_and_malformed_calls_count_as_format_errors(monkeypatch, tmp_path):
    malformed = SimpleNamespace(id="x", function=None)
    context, env, fake = run(monkeypatch, tmp_path, [
        reply(call("   ")), reply(malformed), reply(call(FINISH)),
    ])
    assert env.commands == [FINISH] and context.metadata["format_errors"] == 2
    assert "Empty command" in fake.calls[1]["messages"][-1]["content"]
    assert "Malformed tool call" in fake.calls[2]["messages"][-1]["content"]


def test_replies_without_usage_are_counted(monkeypatch, tmp_path):
    context, _, _ = run(monkeypatch, tmp_path, [reply(call("ls"), usage=False), reply(call(FINISH))])
    assert context.metadata["calls_without_usage"] == 1
    assert (context.n_input_tokens, context.n_output_tokens) == (10, 100)


def _client(monkeypatch, replies):
    monkeypatch.setenv("LLM_MODEL", "qwen3.8-27b")
    monkeypatch.setenv("LLM_API_KEY", "test")
    client = ToolLLMClient()
    client._client.chat.completions = Scripted(replies)
    client._overruns_in_row = 2  # the next request asks for thinking off
    return client


def test_a_context_rejection_does_not_switch_off_the_thinking_off_recovery(monkeypatch):
    client = _client(monkeypatch, [rejected(), rejected()])
    with pytest.raises(BadRequestError):
        asyncio.run(client.chat_tools([]))
    assert not client.thinking_off_rejected


def test_a_refused_switch_is_remembered(monkeypatch):
    client = _client(monkeypatch, [rejected("unknown field chat_template_kwargs"), reply(call("ls"))])
    asyncio.run(client.chat_tools([]))
    assert client.thinking_off_rejected and client.n_thinking_off_calls == 0
