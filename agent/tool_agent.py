"""A tool-calling agent: one ``bash`` tool, native tool calls, run on the host.

Harbor runs it the same way as ``BaselineAgent``::

    harbor run -d terminal-bench/terminal-bench-2-1 \\
        --agent-import-path agent.tool_agent:ToolCallAgent -i fix-git

Where it comes from
===================
- The loop, the ``bash`` tool, the finish command and the prompt follow
  mini-swe-agent (https://github.com/SWE-agent/mini-swe-agent, MIT License,
  Copyright (c) 2025 Kilian A. Lieret and Carlos E. Jimenez). The prompt in
  ``prompts/tool_task.md`` is adapted from its ``config/mini.yaml``; the loop is
  our own async code, not the package.
- Running it on the host as a Harbor agent (the API key never enters the task
  container; only commands go in, through ``environment.exec()``) and its
  settings (180 s commands, temperature 0.6, 5 format errors in a row, 200
  steps, head and tail of long output, the model's earlier thinking sent back)
  follow Badger Agents (https://github.com/khayyum04/badger_agent), whose
  agent built this way scored 56, 56 and 57/89 on the same model. No code of
  theirs is used.
- The thinking cap and overrun recovery are the ones ``BaselineAgent`` uses
  (``agent/llm.py``), which we adapted from Badger Agents as well.

What differs from BaselineAgent
===============================
``BaselineAgent`` asks for a bash code block in plain text and sends every
command's output back as a user message. Here the model calls a ``bash`` tool
and gets each output back as a tool message. Qwen's chat template keeps the
model's own earlier thinking for the turns after the last user message, so
with tool messages (and the thinking sent back) the model can see its earlier
reasoning across the whole task instead of only its replies.

Environment variables
=====================
Shared with ``BaselineAgent``: ``LLM_BASE_URL``, ``LLM_MODEL``,
``LLM_API_KEY``, ``LLM_MAX_TOKENS``, ``LLM_REASONING_EFFORT``,
``LLM_TIMEOUT_SEC``, ``LLM_MAX_RETRIES``, ``AGENT_THINKING_CAP``,
``AGENT_OVERRUN_RECOVERY`` and ``AGENT_MAX_TURNS`` (default 200).

Own settings (defaults from Badger Agents):

- ``TOOL_AGENT_TEMPERATURE`` — sampling temperature (default: 0.6).
- ``TOOL_AGENT_COMMAND_TIMEOUT_SEC`` — per-command timeout (default: 180).
- ``TOOL_AGENT_MAX_FORMAT_ERRORS`` — stop after this many replies in a row
  without a usable tool call (default: 5).
- ``TOOL_AGENT_RESEND_THINKING`` — ``on`` sends each reply's thinking back with
  it, under the field name it arrived in (default: on; anything else is off).
  When a later request is rejected (an unknown field, or the history outgrowing
  the 262k context window: Qwen's template keeps all earlier thinking, roughly
  30 long turns' worth), the thinking is dropped for the rest of the task.

Known limit, shared with ``BaselineAgent``: Harbor's command timeout stops the
``docker exec`` client on the host, not necessarily the shell in the container,
so a command that outlives it can keep running in the background.
"""

import json
import os
import time
from pathlib import Path

from harbor.agents.base import BaseAgent
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext
from openai import BadRequestError

from agent.agent import APT_WAIT_COMMAND, APT_WAIT_SEC, MAX_TURNS
from agent.llm import OVERRUN_THINKING_OFF_AFTER, THINKING_OFF_BODY, LLMClient

_PROMPTS = Path(__file__).parent / "prompts"
SYSTEM_PROMPT = (_PROMPTS / "tool_system.md").read_text().strip()
TASK_TEMPLATE = (_PROMPTS / "tool_task.md").read_text().strip()

TEMPERATURE = float(os.environ.get("TOOL_AGENT_TEMPERATURE", "0.6"))
COMMAND_TIMEOUT_SEC = int(os.environ.get("TOOL_AGENT_COMMAND_TIMEOUT_SEC", "180"))
MAX_FORMAT_ERRORS = int(os.environ.get("TOOL_AGENT_MAX_FORMAT_ERRORS", "5"))
RESEND_THINKING = os.environ.get("TOOL_AGENT_RESEND_THINKING", "on").strip().lower() == "on"

FINISH_COMMAND_OUTPUT = "COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT"
OUTPUT_HEAD_CHARS = 5000
OUTPUT_TAIL_CHARS = 5000
"""Output of 10,000 characters or more is shown as its first and last 5,000."""
NOTES_HEAD_CHARS = 1500
NOTES_TAIL_CHARS = 4500
COMMAND_ENV = {
    "PAGER": "cat",
    "MANPAGER": "cat",
    "LESS": "-R",
    "PIP_PROGRESS_BAR": "off",
    "TQDM_DISABLE": "1",
}
"""Keeps pagers and progress bars from flooding or hanging a command."""

BASH_TOOL = {
    "type": "function",
    "function": {
        "name": "bash",
        "description": "Execute a bash command",
        "parameters": {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "The bash command to execute"}
            },
            "required": ["command"],
        },
    },
}

CUT_OFF_MESSAGE = (
    "Your previous response reached the output token limit before it made a tool call, "
    "so it was cut off. Respond more concisely and finish with exactly one bash tool call."
)
NOTES_MESSAGE = (
    "Your notes from the cut-off response (its thinking: the start, then the end). Continue "
    "from them; don't start over. They are notes, not checked results.\n<notes>\n{notes}\n</notes>"
)
NO_TOOL_CALL_MESSAGE = (
    "Your response had no tool call. Every response MUST call the bash tool at least once, "
    'with arguments {"command": "your_command_here"}. To end the task, call it with '
    f"`echo {FINISH_COMMAND_OUTPUT}` and no other command."
)
BAD_TOOL_CALL_MESSAGE = (
    "Tool call error: {error} The only tool is bash, called with arguments "
    '{{"command": "your_command_here"}}.'
)


class ToolLLMClient(LLMClient):
    """``LLMClient`` with the bash tool on every request and the full reply returned.

    Same endpoint, retries, thinking cap and thinking-off switch as the
    baseline client; only the request (tools) and the result (the message,
    not just its text) differ.
    """

    def __init__(self, model_name: str | None = None):
        super().__init__(model_name=model_name)
        self.temperature = TEMPERATURE

    def extra_params(self) -> dict:
        return {"tools": [BASH_TOOL], **super().extra_params()}

    async def chat_tools(self, messages: list[dict]):
        """Send one request. Returns (message, usage, truncated)."""
        max_tokens = self.max_tokens
        if self.thinking_cap and not self._boost_next:
            max_tokens = min(self.thinking_cap, self.max_tokens)
        thinking_off = (
            self.overrun_recovery
            and not self.thinking_off_rejected
            and self._overruns_in_row >= OVERRUN_THINKING_OFF_AFTER
        )
        if thinking_off:
            try:
                response = await self._request_with_retries(
                    messages, None, max_tokens, extra_body=THINKING_OFF_BODY
                )
                self.n_thinking_off_calls += 1
            except BadRequestError:
                # Only if the same request goes through without the switch was
                # it the switch that was refused (not, say, the context length).
                response = await self._request_with_retries(messages, None, max_tokens)
                self.thinking_off_rejected = True
        else:
            response = await self._request_with_retries(messages, None, max_tokens)
        choice = response.choices[0]
        truncated = choice.finish_reason == "length"
        self.last_truncated = truncated
        if self.thinking_cap:
            self._boost_next = truncated
        self._overruns_in_row = self._overruns_in_row + 1 if truncated else 0
        self.n_overruns += truncated
        usage = {}
        if response.usage is not None:
            usage = {
                "prompt_tokens": response.usage.prompt_tokens or 0,
                "completion_tokens": response.usage.completion_tokens or 0,
            }
        return choice.message, usage, truncated


THINKING_FIELDS = ("reasoning_content", "reasoning")
"""Where vLLM puts a reply's thinking (older versions: reasoning_content)."""


def _thinking_field(message) -> tuple[str, str]:
    """The reply's thinking and the field it came in, or ("", "")."""
    for field in THINKING_FIELDS:
        text = getattr(message, field, None)
        if isinstance(text, str) and text.strip():
            return field, text.strip()
    return "", ""


def _thinking(message) -> str:
    return _thinking_field(message)[1]


def _notes(message) -> str:
    """A cut-off reply's thinking (else its text), trimmed to its start and end."""
    text = _thinking(message) or (getattr(message, "content", None) or "").strip()
    if len(text) <= NOTES_HEAD_CHARS + NOTES_TAIL_CHARS:
        return text
    return f"{text[:NOTES_HEAD_CHARS]}\n[...]\n{text[-NOTES_TAIL_CHARS:]}"


def parse_tool_calls(message, step: int) -> tuple[list[dict], str]:
    """The reply's bash commands as [{"id", "command"}], or an error for the model."""
    calls = getattr(message, "tool_calls", None) or []
    actions = []
    for i, call in enumerate(calls):
        function = getattr(call, "function", None)
        if function is None:
            return [], "Malformed tool call."
        name = getattr(function, "name", "")
        try:
            args = json.loads(getattr(function, "arguments", None) or "")
        except (TypeError, ValueError) as exc:
            return [], f"Error parsing tool call arguments: {exc}."
        if name != "bash":
            return [], f"Unknown tool '{name}'."
        if not isinstance(args, dict) or not isinstance(args.get("command"), str):
            return [], "Missing 'command' argument in bash tool call."
        if not args["command"].strip():
            return [], "Empty command in bash tool call."
        call_id = getattr(call, "id", None)
        actions.append({"id": call_id or f"call_{step}_{i}", "command": args["command"]})
    return actions, ""


def assistant_message(message, actions: list[dict], resend_thinking: bool) -> dict:
    """The reply as a plain dict to send back (and to save in result.json)."""
    entry = {
        "role": "assistant",
        "content": message.content or "",
        "tool_calls": [
            {
                "id": action["id"],
                "type": "function",
                "function": {"name": "bash", "arguments": json.dumps({"command": action["command"]})},
            }
            for action in actions
        ],
    }
    field, thinking = _thinking_field(message)
    if resend_thinking and thinking:
        entry[field] = thinking
    return entry


def observation(result) -> str:
    """A command's result as the tool message the model sees (JSON, like mini-swe-agent)."""
    if isinstance(result, Exception):
        return json.dumps({"returncode": -1, "output": "", "exception_info": f"The command did not complete: {result}. It may still be running in the background."})
    output = result.stdout or ""
    if result.stderr:
        output = f"{output}\n{result.stderr}" if output else result.stderr
    if len(output) < OUTPUT_HEAD_CHARS + OUTPUT_TAIL_CHARS:
        return json.dumps({"returncode": result.return_code, "output": output})
    return json.dumps(
        {
            "returncode": result.return_code,
            "output_head": output[:OUTPUT_HEAD_CHARS],
            "output_tail": output[-OUTPUT_TAIL_CHARS:],
            "elided_chars": len(output) - OUTPUT_HEAD_CHARS - OUTPUT_TAIL_CHARS,
            "warning": "Output too long.",
        }
    )


def is_finish(result) -> bool:
    """mini-swe-agent's rule: the first output line is the finish word and the command succeeded."""
    if isinstance(result, Exception) or result.return_code != 0:
        return False
    first_line = (result.stdout or "").lstrip()[: len(FINISH_COMMAND_OUTPUT) + 200].split("\n", 1)[0]
    return first_line.strip() == FINISH_COMMAND_OUTPUT


def _has_thinking(messages: list[dict]) -> bool:
    return any(field in entry for entry in messages for field in THINKING_FIELDS)


def _strip_thinking(messages: list[dict]) -> None:
    for entry in messages:
        for field in THINKING_FIELDS:
            entry.pop(field, None)


class ToolCallAgent(BaseAgent):
    """One bash tool, native tool calls; see the module docstring."""

    @staticmethod
    def name() -> str:
        return "badgerforge-tool-agent"

    def version(self) -> str | None:
        return "0.1.0"

    async def setup(self, environment: BaseEnvironment) -> None:
        """Wait for any apt/dpkg still running, as ``BaselineAgent.setup`` does."""
        try:
            await environment.exec(command=APT_WAIT_COMMAND, timeout_sec=APT_WAIT_SEC + 30)
        except Exception as exc:  # never fail a task over this
            self.logger.info("apt wait skipped: %s", exc)

    async def run(
        self,
        instruction: str,
        environment: BaseEnvironment,
        context: AgentContext,
    ) -> None:
        llm = ToolLLMClient(model_name=self.model_name)
        task = TASK_TEMPLATE.replace("<<TIMEOUT>>", str(COMMAND_TIMEOUT_SEC)).replace(
            "<<TASK>>", instruction
        )
        messages: list[dict] = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": task},
        ]
        resend_thinking = RESEND_THINKING
        thinking_dropped = False
        n_input = 0
        n_output = 0
        steps = 0
        commands = 0
        format_errors = 0
        format_errors_in_row = 0
        finished = False
        stop_reason = None
        request_error = None
        calls_without_usage = 0
        started = time.monotonic()

        def record() -> None:
            # Every step, so a timeout still leaves usage and the transcript.
            context.n_input_tokens = n_input
            context.n_output_tokens = n_output
            context.metadata = {
                "agent": self.name(),
                "turns": steps,
                "commands": commands,
                "format_errors": format_errors,
                "finished": finished,
                "stop_reason": stop_reason,
                "overruns": llm.n_overruns,
                "thinking_off_calls": llm.n_thinking_off_calls,
                "thinking_off_rejected": llm.thinking_off_rejected,
                "resend_thinking": resend_thinking,
                "thinking_dropped": thinking_dropped,
                "elapsed_sec": round(time.monotonic() - started, 1),
                "request_error": request_error,
                "calls_without_usage": calls_without_usage,
                "messages": messages,
            }

        while steps < MAX_TURNS:
            steps += 1
            try:
                message, usage, truncated = await llm.chat_tools(messages)
            except BadRequestError as exc:
                if resend_thinking and _has_thinking(messages):
                    # The server may not take thinking in the history, or the
                    # history outgrew the context window: drop the thinking for
                    # the rest of the task and ask again once.
                    resend_thinking = False
                    thinking_dropped = True
                    _strip_thinking(messages)
                    self.logger.info("step %d: request rejected, retrying without thinking: %s", steps, exc)
                    try:
                        message, usage, truncated = await llm.chat_tools(messages)
                    except BadRequestError as retry_exc:
                        exc = retry_exc
                    else:
                        exc = None
                if exc is not None:
                    # A late 400 is almost always the context window overflowing.
                    # Raising would make Harbor skip the verifier, so stop and
                    # let the tests grade the work. On step 1 it is a setup
                    # error: fail loudly.
                    if steps == 1:
                        raise exc
                    stop_reason = "request_rejected"
                    request_error = str(exc)[:500]
                    self.logger.info("step %d: request rejected, stopping: %s", steps, exc)
                    break
            if not usage:
                # Counted as zero tokens; the count shows how far the totals undercount.
                calls_without_usage += 1
            n_input += usage.get("prompt_tokens", 0)
            n_output += usage.get("completion_tokens", 0)
            record()

            actions, error = parse_tool_calls(message, steps)
            if error or not actions:
                # Like mini-swe-agent, the unusable reply is not kept; the
                # error goes back as a user message.
                format_errors += 1
                format_errors_in_row += 1
                if truncated:
                    content = CUT_OFF_MESSAGE
                    notes = _notes(message) if llm.overrun_recovery else ""
                    if notes:
                        content = f"{content}\n\n{NOTES_MESSAGE.format(notes=notes)}"
                elif error:
                    content = BAD_TOOL_CALL_MESSAGE.format(error=error)
                else:
                    content = NO_TOOL_CALL_MESSAGE
                messages.append({"role": "user", "content": content})
                if format_errors_in_row >= MAX_FORMAT_ERRORS:
                    stop_reason = "no_action"  # same name as BaselineAgent, so the export calls it gave_up
                    record()
                    self.logger.info("stopping after %d replies without a tool call", format_errors_in_row)
                    break
                record()
                continue

            format_errors_in_row = 0
            messages.append(assistant_message(message, actions, resend_thinking))
            record()
            for action in actions:
                self.logger.info("step %d: %s", steps, action["command"][:200])
                try:
                    result = await environment.exec(
                        command=action["command"], env=COMMAND_ENV, timeout_sec=COMMAND_TIMEOUT_SEC
                    )
                except Exception as exc:
                    result = exc
                commands += 1
                if is_finish(result):
                    finished = True
                    break
                messages.append(
                    {"role": "tool", "tool_call_id": action["id"], "content": observation(result)}
                )
            record()
            if finished:
                break
        else:
            stop_reason = "max_turns"
        record()
