"""The main agent loop — this is where Harbor calls into your code.

How it works
============
Harbor orchestrates Terminal-Bench tasks. For each task it:
  1. Spins up a fresh Docker container with the task's source code and tests.
  2. Calls **your agent's** ``setup()`` (install tools if needed) and then
     ``run()`` (solve the task).
  3. After ``run()`` returns (or times out), Harbor runs the task's test suite
     against the container's final state to produce a reward (1.0 = pass).

This file implements ``BaselineAgent``, a minimal
`ReAct <https://arxiv.org/abs/2210.03629>`_ loop:

    ┌──────────────────────────────────────────────┐
    │  Send conversation (system prompt + history)  │
    │  to the LLM via HTTP (see llm.py)             │
    │                                               │
    │  Parse the LLM's response (see tools.py):     │
    │    ```bash ...```  → execute in container      │
    │    TASK_COMPLETE   → stop the loop             │
    │    anything else   → nudge the LLM to act      │
    │                                               │
    │  Append command output back as context          │
    │  Repeat up to MAX_TURNS                        │
    └──────────────────────────────────────────────┘

The agent **never touches your host filesystem** — it can only run commands
inside the task's Docker container via ``environment.exec()``.

What to improve
===============
This baseline has no planning, no error recovery, no context-window
management, and no self-critique. Those are the levers that separate a
20% score from an 80% score. Ideas to explore:

- **Planning:** Have the LLM outline a multi-step plan before acting.
- **Context management:** Summarize or drop old turns so the conversation
  doesn't exceed the model's context window.
- **Error recovery:** Detect repeated failures and try a different approach.
- **Self-verification:** Run the task's tests before declaring done.
- **Tool use:** Give the LLM higher-level actions (read_file, write_file)
  instead of making it compose raw bash every turn.

Run it
======
::

    harbor run -d terminal-bench@2.0 \\
        --agent agent.agent:BaselineAgent \\
        -i fix-git

Environment variables
=====================
- ``AGENT_MAX_TURNS``  — max reasoning/action cycles per task (default: 200).
- ``AGENT_COMMAND_TIMEOUT_SEC`` — per-command timeout in seconds (default: 60).
- ``AGENT_EFFORT_SWITCH`` — reasoning effort to drop to when a task runs long
  (default: empty, off; ``medium`` turns it on). See ``agent/effort_switch.py``.
- ``AGENT_EFFORT_SWITCH_AFTER_SEC`` — earliest switch, seconds into the task
  (default: 360).
- ``AGENT_THINKING_CAP`` — token limit for most replies; a reply cut off at it
  makes the next one use the full ``LLM_MAX_TOKENS`` (default: 8192; 0 is off).
- ``AGENT_OVERRUN_RECOVERY`` — ``on`` hands a cut-off reply's thinking back as
  notes and turns thinking off after 2 cut-offs in a row (default: on; any
  other value, including empty, is off).
  Both adapted from Badger Agents; see ``agent/llm.py``.
- ``AGENT_SUBMIT_CHECK`` — ``on`` answers the first TASK_COMPLETE once with a
  checklist; the next one is accepted (default: off).
- ``AGENT_TIME_AWARENESS`` — ``on`` shows the minutes used after each command
  and nudges once at 10 minutes (default: off).
  Both adapted from Badger Agents.
- ``AGENT_EFFORT_SWITCH_MIN_TOKENS`` — switch only if the last 3 replies
  averaged at least this many completion tokens (default: 3000).
"""

import os
import time

from harbor.agents.base import BaseAgent
from openai import BadRequestError
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext

from agent.effort_switch import EffortSwitch
from agent.llm import OVERRUN_CUT_MARKER, LLMClient
from agent.loop_guard import LoopGuard
from agent.prompts import (
    ACT_NUDGE_MESSAGE,
    CLOCK_TEMPLATE,
    NUDGE_MESSAGE,
    OVERRUN_NOTES_TEMPLATE,
    SUBMIT_CHECK_MESSAGE,
    SYSTEM_PROMPT,
    TIME_NUDGE_MESSAGE,
    TIME_RULE,
    observation_message,
)
from agent.tools import parse_action, parse_exit_code, run_shell

MAX_TURNS = int(os.environ.get("AGENT_MAX_TURNS", "200"))
"""200 since the time limit doubled (configs/run.yaml): a fifth of the trials
that timed out at the old limit had already used 75+ turns, so 150 would cut
them off before the extra time. The longest trials so far grew to about 1.3k
tokens of context per turn, so 200 turns stay inside the model's 262k window."""
MAX_TURNS_WITHOUT_ACTION = int(os.environ.get("AGENT_MAX_TURNS_WITHOUT_ACTION", "6"))
"""Give up after this many consecutive turns that produce no command.

A reasoning model that spends its whole output budget thinking returns nothing
usable, turn after turn. In our baseline one task emitted the same truncated
thought nine times in a row and then hit the task timeout, having spent 1M
tokens. Six strikes and we stop: the remaining budget buys nothing. (Four
until the overrun recovery came in; recovery needs a couple of command-less
turns of its own, so the 11-22 comparison ran it with six.)"""
COMMAND_TIMEOUT_SEC = int(os.environ.get("AGENT_COMMAND_TIMEOUT_SEC", "60"))
APT_WAIT_SEC = 120
APT_WAIT_COMMAND = (
    f"for _ in $(seq {APT_WAIT_SEC // 2}); do busy=0; "
    "for c in /proc/[0-9]*/comm; do "
    'case "$(cat "$c" 2>/dev/null)" in apt|apt-get|dpkg|unattended-upgr*) busy=1;; esac; '
    'done; [ "$busy" = 0 ] && exit 0; sleep 2; done; exit 0'
)
NO_COMMAND_TEMPERATURE = float(os.environ.get("AGENT_NO_COMMAND_TEMPERATURE", "0.7"))
"""Temperature for the request after a reply that ended without a command
and wasn't cut off. Those replies announce a step ("Let's start by exploring
the environment.") and never take it; the wording drifts, the decision not to
act doesn't, until the agent gives up: 4 of 89 tasks in the 2026-10-07 full
run, 3 of 30 trials on the 10-08 slice. At 0.2 the same context gives nearly
the same replies (two portfolio-optimization trials produced the identical
four), so the next sample is warmer as well as nudged."""
EFFORT_SWITCH = os.environ.get("AGENT_EFFORT_SWITCH", "")
EFFORT_SWITCH_AFTER_SEC = float(os.environ.get("AGENT_EFFORT_SWITCH_AFTER_SEC", "360"))
EFFORT_SWITCH_MIN_TOKENS = float(os.environ.get("AGENT_EFFORT_SWITCH_MIN_TOKENS", "3000"))
SUBMIT_CHECK = os.environ.get("AGENT_SUBMIT_CHECK", "").strip().lower() == "on"
TIME_AWARENESS = os.environ.get("AGENT_TIME_AWARENESS", "").strip().lower() == "on"
TIME_NUDGE_AFTER_SEC = 600
_clock = time.monotonic


class BaselineAgent(BaseAgent):
    """A minimal ReAct agent that solves tasks by issuing bash commands.

    Harbor discovers this class via the ``--agent`` CLI flag.
    It calls ``setup()`` once, then ``run()`` once per task. The class must
    implement all four methods below (``name``, ``version``, ``setup``,
    ``run``) — that's the Harbor BaseAgent contract.
    """

    @staticmethod
    def name() -> str:
        return "mlm26-baseline"

    def version(self) -> str | None:
        return "0.1.0"

    async def setup(self, environment: BaseEnvironment) -> None:
        """Called once before ``run()``: wait for any apt/dpkg still running.

        Some images start an apt process that holds the dpkg lock for a while.
        In full run 3 that made the model's own installs fail in six trials.
        Waiting here (up to APT_WAIT_SEC, then carrying on regardless) costs
        nothing when the lock is free. Plain sh and /proc only: minimal images
        have no pgrep or fuser.
        """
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
        """Solve the task. This is the main agent loop.

        Parameters
        ----------
        instruction : str
            The task description (e.g., "find the lost git changes and merge
            them into master"). This is what the LLM sees as the first user
            message.
        environment : BaseEnvironment
            The Docker container interface. The only way to interact with the
            task is ``environment.exec(command=..., timeout_sec=...)``, which
            returns an ``ExecResult`` with ``.stdout``, ``.stderr``, and
            ``.return_code``.
        context : AgentContext
            A mutable object where you report token usage and metadata.
            Harbor reads this after ``run()`` returns (or times out) to
            record stats in ``result.json``. **Update it every turn** so
            that even a timeout produces partial usage data.
        """
        llm = LLMClient(model_name=self.model_name)

        # The conversation is a plain list of OpenAI-format message dicts.
        # The system prompt (from prompts.py) tells the LLM how to behave;
        # the first user message is the task instruction from Harbor.
        messages = [
            {"role": "system", "content": f"{SYSTEM_PROMPT}\n\n{TIME_RULE}" if TIME_AWARENESS else SYSTEM_PROMPT},
            {"role": "user", "content": instruction},
        ]

        guard = LoopGuard()
        effort = EffortSwitch(EFFORT_SWITCH, EFFORT_SWITCH_AFTER_SEC, EFFORT_SWITCH_MIN_TOKENS)
        n_input = 0
        n_output = 0
        turns = 0
        finished = False
        turns_without_action = 0
        stop_reason = None
        stopped_by_guard = None
        no_command_replies = 0
        commands_after_bump = 0
        next_temperature = None
        started = _clock()
        submit_checked_turn = None
        time_nudged_at = None

        def with_clock(content: str) -> str:
            """Time awareness: append the minutes used, and the 10-minute nudge once."""
            nonlocal time_nudged_at
            if not TIME_AWARENESS:
                return content
            elapsed = _clock() - started
            content = f"{content}\n\n{CLOCK_TEMPLATE.format(minutes=int(elapsed // 60))}"
            if time_nudged_at is None and elapsed >= TIME_NUDGE_AFTER_SEC:
                time_nudged_at = round(elapsed, 1)
                context.metadata["time_nudged_at_sec"] = time_nudged_at
                content = f"{content}\n{TIME_NUDGE_MESSAGE}"
            return content

        for _ in range(MAX_TURNS):
            turns += 1

            # 1. Ask the LLM what to do next.
            try:
                text, usage = await llm.chat(messages, temperature=next_temperature)
            except BadRequestError as exc:
                # A late 400 is almost always the conversation outgrowing the
                # model's context window (262k tokens; the longest trials grow
                # ~1.3k per turn). Raising would make Harbor skip the verifier
                # and lose whatever the agent already built, so stop and let
                # the tests grade it. On the first turn it is a configuration
                # error (model name, parameters): fail loudly.
                if turns == 1:
                    raise
                stop_reason = "request_rejected"
                context.metadata["stop_reason"] = stop_reason
                context.metadata["request_error"] = str(exc)[:500]
                self.logger.info("turn %d: request rejected, stopping: %s", turns, exc)
                break
            bumped = next_temperature is not None
            next_temperature = None
            n_input += usage.get("prompt_tokens", 0)
            n_output += usage.get("completion_tokens", 0)
            if effort.record(usage.get("completion_tokens", 0), turns):
                # Long replies this late: lower the effort for the rest of the task.
                llm.reasoning_effort = effort.target
                self.logger.info(
                    "turn %d: reasoning effort -> %s after %.0f s",
                    turns, effort.target, effort.switched_elapsed,
                )

            # Update context every turn (not just at the end) so that if
            # Harbor kills us for a timeout, partial stats are still saved.
            context.n_input_tokens = n_input
            context.n_output_tokens = n_output
            context.metadata = {
                "turns": turns,
                "finished": finished,
                "stopped_by_guard": stopped_by_guard,
                "no_command_replies": no_command_replies,
                "commands_after_bump": commands_after_bump,
                "effort_switch_turn": effort.switched_turn,
                "effort_switch_elapsed_sec": effort.switched_elapsed,
                "overruns": llm.n_overruns,
                "thinking_off_calls": llm.n_thinking_off_calls,
                "thinking_off_rejected": llm.thinking_off_rejected,
                "submit_checked_turn": submit_checked_turn,
                "time_nudged_at_sec": time_nudged_at,
                "messages": messages,
            }

            messages.append({"role": "assistant", "content": text})

            # 2. Parse the response into an action (see tools.py).
            action = parse_action(text)

            if (
                action.kind == "done"
                and SUBMIT_CHECK
                and submit_checked_turn is None
                and turns < MAX_TURNS
            ):
                # Hold back the first finish once and ask for a final check.
                submit_checked_turn = turns
                context.metadata["submit_checked_turn"] = turns
                turns_without_action = 0
                messages.append({"role": "user", "content": with_clock(SUBMIT_CHECK_MESSAGE)})
                continue

            if action.kind == "done":
                finished = True
                context.metadata["finished"] = True
                break

            if action.kind == "none":
                # The LLM didn't produce a bash block or TASK_COMPLETE.
                turns_without_action += 1
                if not llm.last_truncated:
                    no_command_replies += 1
                    context.metadata["no_command_replies"] = no_command_replies
                if turns_without_action >= MAX_TURNS_WITHOUT_ACTION:
                    stop_reason = "no_action"
                    context.metadata["stop_reason"] = stop_reason
                    self.logger.info(
                        "stopping after %d turns with no command", turns_without_action
                    )
                    break
                if llm.last_truncated and llm.last_notes:
                    # Overrun recovery: the notes carry the cut-off thinking
                    # (start and end), so don't also keep its tail.
                    messages[-1]["content"] = OVERRUN_CUT_MARKER
                    notes = OVERRUN_NOTES_TEMPLATE.format(notes=llm.last_notes)
                    messages.append({"role": "user", "content": f"{NUDGE_MESSAGE}\n\n{notes}"})
                elif llm.last_truncated:
                    # Out of budget mid-thought; the kept tail says so.
                    messages.append({"role": "user", "content": NUDGE_MESSAGE})
                else:
                    # It finished a reply that announces a step instead of
                    # taking it. Ask for the command itself, and sample the
                    # next reply hotter so it can't repeat this one.
                    next_temperature = NO_COMMAND_TEMPERATURE
                    messages.append({"role": "user", "content": ACT_NUDGE_MESSAGE})
                continue

            turns_without_action = 0
            if bumped:
                commands_after_bump += 1
                context.metadata["commands_after_bump"] = commands_after_bump

            # 3. Ask the loop guard whether this command is worth running.
            verdict = guard.before(action.command)
            if not verdict.run:
                self.logger.info("turn %d: refused repeat: %s", turns, action.command[:120])
                messages.append({"role": "user", "content": verdict.note})
                continue

            # 4. Execute the command inside the task's Docker container.
            self.logger.info("turn %d: %s", turns, action.command[:200])
            observation = await run_shell(
                environment, action.command, timeout_sec=COMMAND_TIMEOUT_SEC
            )
            after = guard.after(action.command, parse_exit_code(observation))

            # 5. Feed the output back to the LLM as context for the next turn.
            note = verdict.note or after.note
            content = observation_message(observation)
            if note:
                content = f"{content}\n\n{note}"
            messages.append({"role": "user", "content": with_clock(content)})

            if after.stop:
                stopped_by_guard = "consecutive_failures"
                context.metadata["stopped_by_guard"] = stopped_by_guard
                self.logger.info("stopping: %s", after.note)
                break
        else:
            # Every turn used. Say so, so the export needn't guess from the turn count.
            stop_reason = "max_turns"
            context.metadata["stop_reason"] = stop_reason
