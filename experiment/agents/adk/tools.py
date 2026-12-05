"""Environment tools for the ADK agent."""

from __future__ import annotations

import contextvars
import inspect
import re
from typing import Any, Optional

# Context variable to bind the active Harbor container environment to tools
current_env: contextvars.ContextVar[Any] = contextvars.ContextVar(
    "current_env", default=None
)


def _slice_output(output: str, max_chars: int = 4000) -> str:
    """Clean and truncate command output using a head/tail slice."""
    cleaned = re.sub(r"\x1b\[[0-9;]*[a-zA-Z]", "", output)
    cleaned = re.sub(r">>>> Executing external compose provider.*?<<<<\r?\n?", "", cleaned)
    cleaned = cleaned.strip()

    if len(cleaned) <= max_chars:
        return cleaned

    half = max_chars // 2
    omitted = len(cleaned) - max_chars
    return (
        f"{cleaned[:half]}\n\n"
        f"... [OUTPUT TRUNCATED: {omitted} characters omitted] ...\n\n"
        f"{cleaned[-half:]}"
    )


async def _execute_in_env(command: str, timeout_sec: int = 600) -> tuple[int, str]:
    """Execute a bash command in the active Harbor environment."""
    env = current_env.get()
    if env is None:
        return 1, "Error: Environment is not connected."

    exec_fn = getattr(env, "exec", None)
    if not callable(exec_fn):
        return 1, f"Error: {env} does not support exec command."

    try:
        sig = inspect.signature(exec_fn)
        exec_kwargs = {"timeout_sec": timeout_sec} if "timeout_sec" in sig.parameters else {}
        if inspect.iscoroutinefunction(exec_fn):
            result = await exec_fn(command, **exec_kwargs)
        else:
            result = exec_fn(command, **exec_kwargs)
            if inspect.isawaitable(result):
                result = await result
    except Exception as exc:
        return 124, f"Execution failed or timed out after {timeout_sec}s: {exc}"

    exit_code = getattr(result, "exit_code", getattr(result, "returncode", 0))
    stdout = getattr(result, "stdout", "")
    stderr = getattr(result, "stderr", "")
    output = (stdout or "") + (("\n" + stderr) if stderr else "")
    return exit_code, output


async def execute_command(cmd: str, timeout_sec: int = 600) -> str:
    """Execute a shell command inside the container environment.

    Args:
        cmd: The bash command to execute in the container terminal.
        timeout_sec: Timeout in seconds for long-running commands, downloads, or training runs (up to 1800s).

    Returns:
        The command execution details including exit code and combined output.
    """
    clamped_timeout = min(1800, max(5, int(timeout_sec)))
    exit_code, output = await _execute_in_env(cmd, timeout_sec=clamped_timeout)
    sliced_output = _slice_output(output)
    return f"Command: {cmd}\nExit Code: {exit_code}\nOutput:\n{sliced_output}"


async def read_file(path: str, offset: int = 0, limit: int = 100) -> str:
    """Read lines from a file with optional pagination.

    Args:
        path: Path to the file in the container.
        offset: Starting line number (0-indexed).
        limit: Maximum number of lines to read.

    Returns:
        File slice contents or an error message.
    """
    cmd = f"sed -n '{offset + 1},{offset + limit}p' {path} 2>&1"
    exit_code, output = await _execute_in_env(cmd)
    if exit_code != 0:
        return f"Error reading file {path}: {output}"
    return output


async def write_file(path: str, text: str) -> str:
    """Write full text contents to a file inside the container.

    Args:
        path: Path to the file to create or overwrite.
        text: Text content to write into the file.

    Returns:
        Status confirmation or error message.
    """
    import base64

    b64_content = base64.b64encode(text.encode("utf-8")).decode("ascii")
    cmd = f"mkdir -p $(dirname {path}) && echo '{b64_content}' | base64 -d > {path}"
    exit_code, output = await _execute_in_env(cmd)
    if exit_code != 0:
        return f"Failed to write {path}: {output}"
    return f"Successfully wrote to {path}"


def get_agent_tools() -> list[Any]:
    """Return standard ADK-compatible tools."""
    return [execute_command, read_file, write_file]