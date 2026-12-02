import base64
import operator
import os
import re
import shlex
import sys
import time
import uuid
from typing import Annotated, Any, Callable, Coroutine, Literal, Sequence, TypedDict

from langchain_core.messages import BaseMessage, HumanMessage, AIMessage, SystemMessage, ToolMessage
from langchain_openai import ChatOpenAI
from langgraph.graph import StateGraph, END

from lg_agent.prompts import CODER_PROMPT, PLAN_PROMPT, SUPERVISOR_PROMPT, TESTER_PROMPT
from lg_agent.tools import (
    Delegate,
    DownloadFile,
    EditFileLines,
    ExecuteCommand,
    ExplorePythonModule,
    FinishTask,
    InspectWorkspace,
    InstallPackages,
    ListDirectory,
    ListLanguages,
    PatchFile,
    PreviewFiles,
    ReadFile,
    ReplaceInFile,
    ReportBack,
    RunBackgroundProcess,
    RunPython,
    SearchCode,
    SearchPackages,
    TestRunPlan,
    WaitForProcess,
    WriteFile,
)

def merge_dict_add(left: dict[str, int], right: dict[str, int]) -> dict[str, int]:
    merged = dict(left)
    for k, v in right.items():
        merged[k] = merged.get(k, 0) + v
    return merged

# Define State
class GraphState(TypedDict):
    messages: Annotated[Sequence[BaseMessage], operator.add]
    sender: str
    next_agent: str
    finished: bool
    task_success: bool
    input_tokens: Annotated[int, operator.add]
    output_tokens: Annotated[int, operator.add]
    tokens_by_agent: Annotated[dict[str, int], merge_dict_add]
    action_taken: bool
    worker_turn_budget: int
    reasoning_effort: str
    enable_thinking: bool


def sanitize_output(output: str, truncate: bool = True) -> str:
    output = re.sub(r'>>>> Executing external compose provider.*?<<<<\r?\n?', '', output)
    output = re.sub(r'\x1b\[[0-9;]*[a-zA-Z]', '', output)
    if truncate and len(output) > 4000:
        output = output[:2000] + "\n\n... [OUTPUT TRUNCATED] ...\n\n" + output[-2000:]
    return output.strip()


def prune_messages(messages: Sequence[BaseMessage], max_recent: int = 60) -> list[BaseMessage]:
    """Keep initial task instruction and safe recent history without orphaned ToolMessages or unfulfilled tool calls.
    Compacts older tool outputs to prevent context bloat while preserving recent fidelity."""
    preserve_count = min(6, len(messages))
    while preserve_count > 1:
        last_pinned = messages[preserve_count - 1]
        if isinstance(last_pinned, AIMessage) and getattr(last_pinned, "tool_calls", None):
            preserve_count -= 1
        elif isinstance(last_pinned, ToolMessage) and preserve_count < len(messages) and isinstance(messages[preserve_count], ToolMessage):
            preserve_count -= 1
        else:
            break

    if len(messages) <= max_recent + preserve_count:
        active_msgs = list(messages)
    else:
        pinned_msgs = list(messages[:preserve_count])
        recent = list(messages[-max_recent:])
        while recent and isinstance(recent[0], ToolMessage):
            recent.pop(0)
        active_msgs = pinned_msgs + recent

    tool_msg_indices = [i for i, m in enumerate(active_msgs) if isinstance(m, ToolMessage)]
    recent_tool_threshold = set(tool_msg_indices[-16:]) if len(tool_msg_indices) > 16 else set(tool_msg_indices)

    compacted_msgs = []
    for idx, msg in enumerate(active_msgs):
        if isinstance(msg, ToolMessage) and idx not in recent_tool_threshold:
            content_str = str(msg.content or "")
            if len(content_str) > 1500:
                shortened = content_str[:1200].strip() + "\n\n... [Earlier tool output compacted for brevity] ..."
                compact_tool = ToolMessage(content=shortened, tool_call_id=msg.tool_call_id, name=msg.name)
                compact_tool.additional_kwargs = getattr(msg, "additional_kwargs", {})
                compacted_msgs.append(compact_tool)
                continue
        compacted_msgs.append(msg)

    return compacted_msgs


def is_connection_error(exc: BaseException) -> bool:
    """Check if an exception or any nested cause is a connection or network error."""
    if isinstance(exc, ConnectionError):
        return True

    cls_name = exc.__class__.__name__
    if any(k in cls_name for k in ("ConnectionError", "ConnectError", "ConnectTimeout", "NetworkError", "APIConnectionError", "RemoteDisconnected")):
        return True

    msg = str(exc).lower()
    conn_indicators = (
        "connection error",
        "connection refused",
        "connection reset",
        "connection aborted",
        "failed to connect",
        "connect error",
        "connect timeout",
        "name or service not known",
        "nodename nor servname provided",
        "network is unreachable",
        "apiconnectionerror",
        "remote end closed connection",
        "server disconnected",
    )
    if any(ind in msg for ind in conn_indicators):
        return True

    cause = getattr(exc, "__cause__", None) or getattr(exc, "__context__", None)
    if cause and cause is not exc:
        return is_connection_error(cause)

    return False


# --- Modular Tool Execution Handlers ---

async def handle_inspect_workspace(args: dict[str, Any], env: Any, timeout: int, **kwargs) -> tuple[str, bool]:
    target_dir = args.get("directory", "/app")
    depth = int(args.get("max_depth", 3))
    max_files = int(args.get("max_files", 80))
    q_dir = shlex.quote(target_dir)

    script = f"""
echo "=== OS & ARCHITECTURE ==="
uname -s -m 2>/dev/null
if [ -f /etc/os-release ]; then
    grep -E '^(PRETTY_NAME|ID|VERSION_ID)=' /etc/os-release 2>/dev/null
fi

echo "\n=== AVAILABLE RUNTIMES & TOOLS ==="
for tool in python3 python perl gcc g++ make cmake git cargo rustc go R Rscript javac java node npm curl wget; do
    if command -v "$tool" >/dev/null 2>&1; then
        printf "%s " "$tool"
    fi
done
echo ""

echo "\n=== REPOSITORY STATUS ==="
if [ -d {q_dir}/.git ]; then
    (cd {q_dir} && git status -s 2>/dev/null | head -15 || echo "git status failed")
else
    echo "No .git directory found in {q_dir}"
fi

echo "\n=== DIRECTORY STRUCTURE & SIZES ({q_dir}, depth <= {depth}) ==="
if [ -d {q_dir} ]; then
    total_count=$(find {q_dir} -maxdepth {depth} 2>/dev/null | wc -l)
    total_size=$(du -sh {q_dir} 2>/dev/null | cut -f1)
    echo "Total entries: $total_count | Total size: $total_size"
    echo "Files and directories (first {max_files}):"
    find {q_dir} -maxdepth {depth} -exec ls -ld {{}} + 2>/dev/null | head -n {max_files}
else
    echo "Directory {q_dir} does not exist"
fi

echo "\n=== CONFIGURATION & DEPENDENCY FILES ==="
for cfg in requirements.txt pyproject.toml setup.py Pipfile environment.yml Cargo.toml package.json go.mod Makefile CMakeLists.txt DESCRIPTION; do
    matches=$(find {q_dir} -maxdepth 2 -name "$cfg" 2>/dev/null | head -3)
    for match in $matches; do
        if [ -f "$match" ]; then
            echo "--- $match (first 30 lines) ---"
            head -n 30 "$match" 2>/dev/null
            echo ""
        fi
    done
done
"""
    res = await env.exec(command=script, timeout_sec=timeout)
    output_str = sanitize_output(
        res.stdout or res.stderr or "Inspection completed with no output.", truncate=False
    )
    return output_str, True


async def handle_search_code(args: dict[str, Any], env: Any, timeout: int, **kwargs) -> tuple[str, bool]:
    query = args.get("query") or args.get("pattern", "")
    target_dir = args.get("directory") or args.get("path", "/app")
    file_pattern = args.get("file_pattern")
    max_results = int(args.get("max_results", 50))
    context_lines = max(0, min(10, int(args.get("context_lines", 0))))

    if not query:
        return "Error: Search query cannot be empty.", False

    q_dir = shlex.quote(target_dir)
    q_query = shlex.quote(query)
    inc_flag = f"--include={shlex.quote(file_pattern)}" if file_pattern else ""
    ctx_flag = f"-C {context_lines}" if context_lines > 0 else ""
    grep_cmd = f"grep -rnI {ctx_flag} --exclude-dir=.git --exclude-dir=.venv --exclude-dir=venv --exclude-dir=node_modules --exclude-dir=__pycache__ {inc_flag} -e {q_query} {q_dir} 2>/dev/null | head -n {max_results * (context_lines * 2 + 1)}"
    res = await env.exec(command=grep_cmd, timeout_sec=20)
    stdout = sanitize_output(res.stdout or "")
    stderr = sanitize_output(res.stderr or "")
    if res.return_code == 0 and stdout:
        match_count = len(stdout.splitlines())
        return f"Found {match_count} matches for '{query}' in {target_dir}:\n{stdout}", True
    elif res.return_code == 1 or not stdout:
        return f"No matches found for '{query}' in {target_dir}.", False
    else:
        return f"Search failed with exit code {res.return_code}.\nStdout:\n{stdout}\nStderr:\n{stderr}", False


async def handle_list_directory(args: dict[str, Any], env: Any, timeout: int, **kwargs) -> tuple[str, bool]:
    target_dir = args.get("directory") or args.get("path", "/app")
    depth = max(1, int(args.get("depth", 1)))
    show_hidden = bool(args.get("show_hidden", False))
    q_dir = shlex.quote(target_dir)
    hidden_expr = "" if show_hidden else "-not -path '*/.*'"
    cmd = f"if [ ! -d {q_dir} ]; then echo 'Directory not found: {q_dir}'; exit 1; fi; find {q_dir} -maxdepth {depth} {hidden_expr} -exec ls -ldh {{}} + 2>/dev/null | head -n 120"
    res = await env.exec(command=cmd, timeout_sec=15)
    stdout = sanitize_output(res.stdout or "")
    stderr = sanitize_output(res.stderr or "")
    if res.return_code == 0:
        return f"Directory listing for {target_dir} (depth={depth}):\n{stdout}", True
    else:
        return f"Failed to list {target_dir}. Exit code: {res.return_code}\nStdout:\n{stdout}\nStderr:\n{stderr}", False


async def handle_run_background_process(args: dict[str, Any], env: Any, timeout: int, **kwargs) -> tuple[str, bool]:
    command = args.get("command") or args.get("cmd", "")
    log_file = args.get("log_file")
    if not command or not command.strip():
        return "Error: Command cannot be empty.", False

    if not log_file:
        log_file = f"/tmp/bg_{uuid.uuid4().hex[:8]}.log"

    cmd_script = f"/tmp/__bg_cmd_{uuid.uuid4().hex[:8]}.sh"
    encoded_cmd = base64.b64encode(command.encode('utf-8')).decode('utf-8')
    bg_script = f"echo '{encoded_cmd}' | base64 -d > {cmd_script} && chmod +x {cmd_script} && nohup bash {cmd_script} > {shlex.quote(log_file)} 2>&1 & echo $!"
    result = await env.exec(command=bg_script, timeout_sec=5)
    raw_out = (result.stdout or "").strip()
    pid_match = re.search(r'\b\d+\b', raw_out.splitlines()[-1]) if raw_out else None
    pid = pid_match.group(0) if pid_match else raw_out
    return f"Started background process.\nPID: {pid}\nLog File: {log_file}\nUse WaitForProcess with pid={pid} or log_file='{log_file}' to check status.", True


async def handle_execute_command(args: dict[str, Any], env: Any, timeout: int, **kwargs) -> tuple[str, bool]:
    command = args.get("command") or args.get("cmd", "")
    cmd_timeout = min(600, max(5, int(args.get("timeout_sec") or timeout)))

    if not command or not command.strip():
        return "Error: Command cannot be empty. If you hit output token exhaustion, switch to WriteFile or RunPython to generate code directly.", False

    if re.search(r'\bsleep\s+([2-9]\d|\d{3,})\b', command):
        command = re.sub(r'\bsleep\s+([2-9]\d|\d{3,})\b', 'sleep 10', command)
    result = await env.exec(command=command, timeout_sec=cmd_timeout)
    stdout = sanitize_output(result.stdout or "")
    stderr = sanitize_output(result.stderr or "")
    output_str = f"Exit code: {result.return_code}\nStdout:\n{stdout}\nStderr:\n{stderr}"
    if result.return_code == 127:
        output_str += "\nSYSTEM WARNING: Command not found (Exit 127). If a required tool or package is missing, install it (e.g., apt-get update -qq && apt-get install -y <pkg> or pip install) before retrying."
    return output_str, True


async def handle_read_file(args: dict[str, Any], env: Any, timeout: int, sender: str = "", **kwargs) -> tuple[str, bool]:
    filepath = args.get("filepath") or args.get("path") or args.get("file_path", "")
    if not filepath:
        return "Error: 'filepath' is required.", False

    offset_val = None
    limit_val = None
    try:
        if args.get("offset") is not None and str(args.get("offset")).strip() != "":
            offset_val = int(args.get("offset"))
        if args.get("limit") is not None and str(args.get("limit")).strip() != "":
            limit_val = int(args.get("limit"))
    except (ValueError, TypeError):
        pass

    q_fp = shlex.quote(filepath)
    check_file = f"if [ ! -f {q_fp} ]; then echo 'File not found: {filepath}' >&2; exit 1; fi"
    if offset_val is not None and limit_val is not None:
        start = offset_val
        end = start + limit_val - 1
        read_cmd = f"{check_file}; nl -ba -w1 -s' | ' {q_fp} 2>/dev/null | sed -n '{start},{end}p'"
    elif offset_val is not None:
        start = offset_val
        read_cmd = f"{check_file}; nl -ba -w1 -s' | ' {q_fp} 2>/dev/null | sed -n '{start},$p'"
    elif limit_val is not None:
        end = limit_val
        read_cmd = f"{check_file}; nl -ba -w1 -s' | ' {q_fp} 2>/dev/null | head -n {end}"
    else:
        read_cmd = f"nl -ba -w1 -s' | ' {q_fp} 2>/dev/null || cat {q_fp}"

    result = await env.exec(command=read_cmd, timeout_sec=15)
    stdout = sanitize_output(result.stdout or "")
    stderr = sanitize_output(result.stderr or "")
    if result.return_code == 0:
        content_disp = stdout if stdout else "[File is empty (0 bytes)]"
        output_str = f"Exit code: 0\nFile {filepath} contents:\n{content_disp}"
        if len(stdout) > 2500 and sender in ("Supervisor", "Coder"):
            output_str += "\nSYSTEM WARNING: This file is large. DO NOT try to parse, match sequences, or analyze data mentally in your reasoning block. Write a script to process this data directly."
        return output_str, True
    else:
        return f"Failed to read {filepath}. Exit code: {result.return_code}\nStdout:\n{stdout}\nStderr:\n{stderr}", False


async def handle_preview_files(args: dict[str, Any], env: Any, timeout: int, **kwargs) -> tuple[str, bool]:
    filepaths = args.get("filepaths") or args.get("paths", [])
    max_lines = min(100, max(1, int(args.get("max_lines", 30))))
    if isinstance(filepaths, str):
        filepaths = [fp.strip() for fp in filepaths.split(",") if fp.strip()]
    if not filepaths:
        return "Error: 'filepaths' list cannot be empty.", False

    sections = []
    for fp in filepaths[:10]:
        q_fp = shlex.quote(fp)
        cmd = f"if [ -f {q_fp} ]; then nl -ba -w1 -s' | ' {q_fp} | head -n {max_lines}; elif [ -d {q_fp} ]; then echo '[Error: Path is a directory]'; else echo '[Error: File not found]'; fi"
        res = await env.exec(command=cmd, timeout_sec=15)
        content = sanitize_output(res.stdout or res.stderr or "")
        sections.append(f"=== {fp} (first {max_lines} lines) ===\n{content}")
    return "\n\n".join(sections), True


async def handle_write_file(args: dict[str, Any], env: Any, timeout: int, **kwargs) -> tuple[str, bool]:
    filepath = args.get("filepath") or args.get("path") or args.get("file_path", "")
    if not filepath:
        return "Error: 'filepath' is required.", False
    if "content" not in args and "text" not in args:
        return "Error: 'content' parameter is missing. WriteFile rejected because it appears truncated.", False

    content = args.get("content") if "content" in args else args.get("text", "")
    encoded = base64.b64encode(content.encode('utf-8')).decode('utf-8')
    q_fp = shlex.quote(filepath)
    command = f"mkdir -p $(dirname {q_fp}) && echo '{encoded}' | base64 -d > {q_fp}"
    result = await env.exec(command=command, timeout_sec=15)
    stdout = sanitize_output(result.stdout or "")
    stderr = sanitize_output(result.stderr or "")
    if result.return_code == 0:
        output_str = f"Exit code: 0\nSuccessfully wrote to {filepath}"
        exec_cmd = args.get("execute_command") or args.get("run_command")
        if exec_cmd and exec_cmd.strip():
            if re.search(r'\bsleep\s+([2-9]\d|\d{3,})\b', exec_cmd):
                exec_cmd = re.sub(r'\bsleep\s+([2-9]\d|\d{3,})\b', 'sleep 10', exec_cmd)
            cmd_res = await env.exec(command=exec_cmd, timeout_sec=timeout)
            stdout_cmd = sanitize_output(cmd_res.stdout or "")
            stderr_cmd = sanitize_output(cmd_res.stderr or "")
            output_str += f"\n\nExecuted command '{exec_cmd}' (Exit code: {cmd_res.return_code}):\nStdout:\n{stdout_cmd}\nStderr:\n{stderr_cmd}"
        return output_str, True
    else:
        return f"Failed to write to {filepath}. Exit code: {result.return_code}\nStdout:\n{stdout}\nStderr:\n{stderr}", False


async def handle_edit_file_lines(args: dict[str, Any], env: Any, timeout: int, **kwargs) -> tuple[str, bool]:
    filepath = args.get("filepath") or args.get("path") or args.get("file_path", "")
    if not filepath:
        return "Error: 'filepath' is required.", False

    start_line = int(args.get("start_line") or 0)
    end_line = int(args.get("end_line") or 0)
    new_content = args.get("new_content", "")

    q_fp = shlex.quote(filepath)
    read_res = await env.exec(command=f"base64 {q_fp}", timeout_sec=15)
    if read_res.return_code != 0:
        return f"Failed to read {filepath} for editing. Stderr: {read_res.stderr}", False

    b64_out = re.sub(r'>>>> Executing external compose provider.*?<<<<\r?\n?', '', read_res.stdout or "")
    b64_out = re.sub(r'\x1b\[[0-9;]*[a-zA-Z]', '', b64_out).strip()
    try:
        raw_content = base64.b64decode(b64_out).decode('utf-8')
        lines = raw_content.split('\n')
        if start_line < 1 or end_line > len(lines) or start_line > end_line:
            return f"Error: Invalid line range {start_line}-{end_line}. File has {len(lines)} lines.", False

        new_lines = new_content.rstrip('\r\n').split('\n') if new_content else []
        lines[start_line-1:end_line] = new_lines
        updated_content = '\n'.join(lines)
        encoded = base64.b64encode(updated_content.encode('utf-8')).decode('utf-8')
        write_cmd = f"mkdir -p $(dirname {q_fp}) && echo '{encoded}' | base64 -d > {q_fp}"
        res = await env.exec(command=write_cmd, timeout_sec=15)
        if res.return_code == 0:
            output_str = f"Successfully updated lines {start_line}-{end_line} in {filepath}"
            exec_cmd = args.get("execute_command") or args.get("run_command")
            if exec_cmd and exec_cmd.strip():
                if re.search(r'\bsleep\s+([2-9]\d|\d{3,})\b', exec_cmd):
                    exec_cmd = re.sub(r'\bsleep\s+([2-9]\d|\d{3,})\b', 'sleep 10', exec_cmd)
                cmd_res = await env.exec(command=exec_cmd, timeout_sec=timeout)
                stdout_cmd = sanitize_output(cmd_res.stdout or "")
                stderr_cmd = sanitize_output(cmd_res.stderr or "")
                output_str += f"\n\nExecuted command '{exec_cmd}' (Exit code: {cmd_res.return_code}):\nStdout:\n{stdout_cmd}\nStderr:\n{stderr_cmd}"
            return output_str, True
        else:
            return f"Failed to write updated content to {filepath}: {res.stderr}", False
    except Exception as e:
        return f"Error decoding or editing file {filepath}: {e}", False


async def handle_patch_file(args: dict[str, Any], env: Any, timeout: int, **kwargs) -> tuple[str, bool]:
    filepath = args.get("filepath") or args.get("path") or ""
    if not filepath:
        return "Error: 'filepath' is required.", False

    diff_content = args.get("diff_content", "")
    q_fp = shlex.quote(filepath)
    encoded_diff = base64.b64encode(diff_content.encode('utf-8')).decode('utf-8')
    patch_cmd = f"echo '{encoded_diff}' | base64 -d > /tmp/__patch.diff && patch -p1 -d / {q_fp} < /tmp/__patch.diff || patch -p0 {q_fp} < /tmp/__patch.diff"
    res = await env.exec(command=patch_cmd, timeout_sec=15)
    if res.return_code == 0:
        return f"Successfully patched {filepath}", True
    else:
        err_msg = f"Failed to patch {filepath}. Exit code: {res.return_code}\nStdout:\n{sanitize_output(res.stdout or '')}\nStderr:\n{sanitize_output(res.stderr or '')}"
        if res.return_code == 127:
            err_msg += "\nSYSTEM WARNING: 'patch' command not found. Install it via InstallPackages(system_packages=['patch']) or use EditFileLines / ReplaceInFile / WriteFile instead."
        return err_msg, False


async def handle_replace_in_file(args: dict[str, Any], env: Any, timeout: int, **kwargs) -> tuple[str, bool]:
    filepath = args.get("filepath") or args.get("path") or args.get("file_path", "")
    if not filepath:
        return "Error: 'filepath' is required.", False

    old_text = args.get("old_text") if "old_text" in args else args.get("old_str", args.get("target", ""))
    new_text = args.get("new_text") if "new_text" in args else args.get("new_str", args.get("replacement", ""))
    q_fp = shlex.quote(filepath)
    read_res = await env.exec(command=f"base64 {q_fp}", timeout_sec=15)
    if read_res.return_code != 0:
        return f"Failed to read {filepath} for replacement. Stderr: {read_res.stderr}", False

    b64_out = re.sub(r'>>>> Executing external compose provider.*?<<<<\r?\n?', '', read_res.stdout or "")
    b64_out = re.sub(r'\x1b\[[0-9;]*[a-zA-Z]', '', b64_out).strip()
    try:
        raw_content = base64.b64decode(b64_out).decode('utf-8')
        match_count = raw_content.count(old_text)
        if match_count == 0:
            return f"Error: old_text not found in {filepath}. Please verify the EXACT text including spaces and newlines. Alternatively, use WriteFile to rewrite the whole file, or ExecuteCommand with sed/awk.", False
        elif match_count > 1:
            return f"Error: old_text matches {match_count} locations in {filepath}. Please include more surrounding context to make the match unique.", False
        else:
            updated_content = raw_content.replace(old_text, new_text, 1)
            encoded = base64.b64encode(updated_content.encode('utf-8')).decode('utf-8')
            write_cmd = f"mkdir -p $(dirname {q_fp}) && echo '{encoded}' | base64 -d > {q_fp}"
            res = await env.exec(command=write_cmd, timeout_sec=15)
            if res.return_code == 0:
                return f"Successfully updated {filepath}", True
            else:
                return f"Failed to write updated content to {filepath}: {res.stderr}", False
    except Exception as e:
        return f"Error decoding file {filepath}: {e}", False


async def handle_download_file(args: dict[str, Any], env: Any, timeout: int, **kwargs) -> tuple[str, bool]:
    url = args.get("url", "").strip()
    filepath = args.get("filepath") or args.get("path") or args.get("dest_path", "")
    min_bytes = int(args.get("min_bytes") or 0)
    expected_type = str(args.get("expected_type") or "binary")

    if not url or not filepath:
        return "Error: Both 'url' and 'filepath' (or 'path') are required.", False

    if "web.archive.org/web/" in url and not re.search(r'/web/\d+[a-z_]{2,3}_/', url):
        url = re.sub(r'(/web/\d+)(/)', r'\1id_\2', url)

    q_url = shlex.quote(url)
    q_path = shlex.quote(filepath)
    ua = shlex.quote("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36")

    dl_cmd = (
        f"mkdir -p $(dirname {q_path}) && "
        f"if command -v curl >/dev/null 2>&1; then "
        f"OUT=$(curl -sSL --connect-timeout 15 --max-time 180 -A {ua} -w '\\nHTTP_CODE:%{{http_code}}\\nCONTENT_TYPE:%{{content_type}}\\n' -o {q_path} {q_url}) && "
        f"CODE=$(echo \"$OUT\" | grep '^HTTP_CODE:' | cut -d: -f2) && "
        f"CTYPE=$(echo \"$OUT\" | grep '^CONTENT_TYPE:' | cut -d: -f2); "
        f"elif command -v wget >/dev/null 2>&1; then "
        f"wget -q --timeout=120 --tries=2 -U {ua} --server-response -O {q_path} {q_url} 2>/tmp/__wget_dl.log; "
        f"CODE=$(grep 'HTTP/' /tmp/__wget_dl.log 2>/dev/null | tail -1 | awk '{{print $2}}'); "
        f"CTYPE=$(grep -i 'Content-Type:' /tmp/__wget_dl.log 2>/dev/null | tail -1 | cut -d: -f2 | xargs); "
        f"rm -f /tmp/__wget_dl.log; "
        f"else echo 'NO_TOOL'; exit 127; fi; "
        f"if [ ! -f {q_path} ]; then echo 'FILE_MISSING'; exit 1; fi; "
        f"SIZE=$(wc -c < {q_path} | tr -d ' '); "
        f"HEAD_BYTES=$(head -c 250 {q_path} | tr -d '\\000'); "
        f"echo \"STATUS:$CODE\"; echo \"CTYPE:$CTYPE\"; echo \"SIZE:$SIZE\"; echo \"PREVIEW:$HEAD_BYTES\""
    )
    result = await env.exec(command=dl_cmd, timeout_sec=timeout)
    stdout = result.stdout or ""
    if result.return_code == 127 and "NO_TOOL" in stdout:
        return "Error: Neither curl nor wget is available in the container environment.", False
    elif result.return_code != 0 and "FILE_MISSING" in stdout:
        return f"Download failed: URL '{url}' could not be fetched.", False
    elif result.return_code != 0:
        return f"Download failed: URL '{url}' could not be fetched.", False

    status_code = ""
    ctype = ""
    size_bytes = 0
    preview = ""
    for line in stdout.splitlines():
        if line.startswith("STATUS:"): status_code = line.split(":", 1)[1].strip()
        elif line.startswith("CTYPE:"): ctype = line.split(":", 1)[1].strip()
        elif line.startswith("SIZE:"): size_bytes = int(line.split(":", 1)[1].strip()) if line.split(":", 1)[1].strip().isdigit() else 0
        elif line.startswith("PREVIEW:"): preview = line.split(":", 1)[1].strip()

    is_html = ("text/html" in ctype.lower() or preview.lstrip().startswith("<!DOCTYPE") or "<html" in preview.lower() or "<title>Just a moment" in preview)
    if status_code and status_code not in ("200", "201", "204", "206", "302"):
        return f"Download Failed (HTTP {status_code}): Server returned error status {status_code}. Content-Type was '{ctype}'. File size: {size_bytes} bytes.\nPreview: {preview[:150]}\nHint: Endpoint is failing or blocked by Cloudflare. Do NOT retry this exact URL; check Debian snapshots, GitHub mirrors, or raw Wayback URLs.", False
    elif is_html and expected_type and expected_type.lower() not in ("html", "text"):
        return f"Download Rejected (Anti-Bot/HTML Challenge): Server returned HTML instead of expected binary '{expected_type}' (Size: {size_bytes} bytes, Content-Type: '{ctype}').\nPreview: {preview[:150]}\nHint: Download endpoint is blocked by a bot challenge or dead redirect. Do NOT pass this file to tar/gcc.", False
    elif size_bytes == 0:
        return "Download Warning/Rejected: Downloaded file is 0 bytes (empty response).", False
    elif min_bytes > 0 and size_bytes < min_bytes:
        return f"Download Warning/Rejected: Downloaded file is only {size_bytes} bytes (expected at least {min_bytes} bytes).\nPreview: {preview[:150]}\nHint: File is abnormally small and likely contains an error/redirect response.", False
    else:
        return f"Successfully downloaded {size_bytes} bytes to {filepath} (HTTP {status_code}, Content-Type: '{ctype}').", True


async def handle_wait_for_process(args: dict[str, Any], env: Any, timeout: int, **kwargs) -> tuple[str, bool]:
    pattern = args.get("process_pattern") or args.get("pattern")
    pid = args.get("pid")
    log_file = args.get("log_file") or args.get("path")
    timeout_val = min(timeout - 10, max(5, int(args.get("timeout_sec", 120))))

    check_cond = f"kill -0 {pid} 2>/dev/null" if pid else (f"pgrep -f {shlex.quote(pattern)} >/dev/null 2>&1" if pattern else "false")
    log_tail = f"if [ -f {shlex.quote(log_file)} ]; then echo '--- Log Tail ({shlex.quote(log_file)}) ---'; tail -n 40 {shlex.quote(log_file)}; fi" if log_file else ""

    wait_cmd = f"""
start_t=$(date +%s)
while {check_cond}; do
    now_t=$(date +%s)
    if [ $((now_t - start_t)) -ge {timeout_val} ]; then
        echo "PROCESS_STILL_RUNNING (elapsed: $((now_t - start_t))s, timed out after {timeout_val}s)"
        {log_tail}
        exit 0
    fi
    sleep 5
done
echo "PROCESS_COMPLETED (elapsed: $(($(date +%s) - start_t))s)"
{log_tail}
"""
    res = await env.exec(command=wait_cmd, timeout_sec=timeout)
    stdout = sanitize_output(res.stdout or "")
    stderr = sanitize_output(res.stderr or "")
    return f"Wait status:\n{stdout}\n{stderr}".strip(), True


async def handle_run_python(args: dict[str, Any], env: Any, timeout: int, **kwargs) -> tuple[str, bool]:
    code = args.get("code") or args.get("script", "")
    timeout_val = min(timeout, max(5, int(args.get("timeout_sec", 60))))
    if not code or not code.strip():
        return "Error: 'code' parameter cannot be empty.", False

    script_path = f"/tmp/__run_script_{uuid.uuid4().hex[:8]}.py"
    encoded = base64.b64encode(code.encode('utf-8')).decode('utf-8')
    py_cmd = f"if ! command -v python3 >/dev/null 2>&1; then echo 'Error: python3 is not installed. Install it (apt-get update -qq && apt-get install -y python3) or use an available language (perl, awk, bash, gcc).' >&2; exit 127; fi; echo '{encoded}' | base64 -d > {script_path} && python3 {script_path}"
    try:
        res = await env.exec(command=py_cmd, timeout_sec=timeout_val)
    finally:
        await env.exec(command=f"rm -f {script_path}", timeout_sec=10)
    return f"Exit code: {res.return_code}\nStdout:\n{sanitize_output(res.stdout or '')}\nStderr:\n{sanitize_output(res.stderr or '')}", True


async def handle_list_languages(args: dict[str, Any], env: Any, timeout: int, **kwargs) -> tuple[str, bool]:
    requested = args.get("languages") or []
    if isinstance(requested, str):
        requested = [x.strip() for x in requested.split(",") if x.strip()]

    if requested:
        chk_list = " ".join(shlex.quote(str(x)) for x in requested)
    else:
        chk_list = "python3 python perl ruby php node npm lua R Rscript rustc cargo go javac java gcc g++ clang clang++ make cmake bash sh awk"

    script = f"""
echo "=== AVAILABLE PROGRAMMING LANGUAGES & COMPILERS ==="
found=0
for cmd in {chk_list}; do
    if command -v "$cmd" >/dev/null 2>&1; then
        loc=$(command -v "$cmd")
        ver=$(timeout 2 "$cmd" --version 2>&1 | head -n 1)
        if [ -z "$ver" ] || echo "$ver" | grep -qi "usage\\|invalid\\|error\\|unknown"; then
            ver=$(timeout 2 "$cmd" -v 2>&1 | head -n 1)
        fi
        if [ -n "$ver" ] && ! echo "$ver" | grep -qi "usage\\|invalid\\|error"; then
            printf "%-10s -> %s (%s)\\n" "$cmd" "$loc" "$ver"
        else
            printf "%-10s -> %s\\n" "$cmd" "$loc"
        fi
        found=1
    fi
done
if [ "$found" -eq 0 ]; then
    echo "No matching language runtimes or compilers detected."
fi
"""
    res = await env.exec(command=script, timeout_sec=15)
    return sanitize_output(res.stdout or res.stderr or "No output.", truncate=False), True


async def handle_install_packages(args: dict[str, Any], env: Any, timeout: int, **kwargs) -> tuple[str, bool]:
    sys_pkgs = args.get("system_packages") or args.get("apt_packages") or []
    py_pkgs = args.get("python_packages") or args.get("pip_packages") or []
    pkg_timeout = min(300, max(15, int(args.get("timeout_sec", 180))))

    if isinstance(sys_pkgs, str):
        sys_pkgs = [p.strip() for p in sys_pkgs.replace(",", " ").split() if p.strip()]
    if isinstance(py_pkgs, str):
        py_pkgs = [p.strip() for p in py_pkgs.replace(",", " ").split() if p.strip()]

    resolved_py = ["opencv-python-headless" if p == "opencv-python" else p for p in py_pkgs]

    sys_alias_map = {
        "libglog-dev": "libgoogle-glog-dev",
        "libgperftools-dev": "libgoogle-perftools-dev",
        "tesseract": "tesseract-ocr",
    }
    resolved_sys = [sys_alias_map.get(p, p) for p in sys_pkgs]

    commands = []
    if resolved_sys:
        pkg_str = " ".join(shlex.quote(p) for p in resolved_sys)
        sys_script = f"""
if command -v apt-get >/dev/null 2>&1; then
    export DEBIAN_FRONTEND=noninteractive
    if ! apt-get update -qq 2>/dev/null; then
        echo "apt-get update failed, attempting to switch to archive.debian.org (for EOL releases)" >&2
        sed -i 's/deb.debian.org/archive.debian.org/g' /etc/apt/sources.list 2>/dev/null || true
        sed -i 's/security.debian.org/archive.debian.org/g' /etc/apt/sources.list 2>/dev/null || true
        sed -i '/bullseye-updates/d' /etc/apt/sources.list 2>/dev/null || true
        sed -i 's/bullseye-security/bullseye/g' /etc/apt/sources.list 2>/dev/null || true
        apt-get update -qq || true
    fi
    apt-get install -y --no-install-recommends {pkg_str}
elif command -v apk >/dev/null 2>&1; then
    apk add --no-cache {pkg_str}
elif command -v dnf >/dev/null 2>&1; then
    dnf install -y {pkg_str}
elif command -v yum >/dev/null 2>&1; then
    yum install -y {pkg_str}
else
    echo "No supported system package manager found." >&2
    exit 1
fi
"""
        commands.append(sys_script.strip())

    if resolved_py:
        py_pkg_str = " ".join(shlex.quote(p) for p in resolved_py)
        py_script = f"""
if ! command -v pip3 >/dev/null 2>&1 && ! command -v pip >/dev/null 2>&1; then
    if command -v apt-get >/dev/null 2>&1; then
        export DEBIAN_FRONTEND=noninteractive
        apt-get install -y python3-pip python3-dev 2>/dev/null || true
    fi
    if ! command -v pip3 >/dev/null 2>&1 && ! command -v pip >/dev/null 2>&1; then
        if command -v python3 >/dev/null 2>&1; then
            python3 -m ensurepip --upgrade 2>/dev/null || true
        fi
    fi
    if ! command -v pip3 >/dev/null 2>&1 && ! command -v pip >/dev/null 2>&1; then
        if command -v python3 >/dev/null 2>&1; then
            echo "Falling back to get-pip.py" >&2
            wget -qO /tmp/get-pip.py https://bootstrap.pypa.io/pip/$(python3 -c 'import sys; print(f"{{sys.version_info.major}}.{{sys.version_info.minor}}")')/get-pip.py || wget -qO /tmp/get-pip.py https://bootstrap.pypa.io/get-pip.py
            python3 /tmp/get-pip.py || true
        fi
    fi
fi

PIP_CMD="pip"
if command -v pip3 >/dev/null 2>&1; then
    PIP_CMD="pip3"
elif command -v python3 >/dev/null 2>&1; then
    PIP_CMD="python3 -m pip"
fi

$PIP_CMD install --no-cache-dir --break-system-packages {py_pkg_str} 2>&1 || $PIP_CMD install --no-cache-dir {py_pkg_str}
"""
        commands.append(py_script.strip())

    if not commands:
        return "Error: At least one of 'system_packages' or 'python_packages' must be specified.", False

    full_script = " && ".join(f"( {c} )" for c in commands)
    res = await env.exec(command=full_script, timeout_sec=pkg_timeout)
    stdout = sanitize_output(res.stdout or "")
    stderr = sanitize_output(res.stderr or "")
    return f"Package installation exit code: {res.return_code}\nStdout:\n{stdout}\nStderr:\n{stderr}".strip(), True


async def handle_search_packages(args: dict[str, Any], env: Any, timeout: int, **kwargs) -> tuple[str, bool]:
    query = args.get("query") or args.get("name") or args.get("package", "")
    pkg_type = args.get("package_type", "all")
    max_results = min(50, max(1, int(args.get("max_results", 20))))

    if not query or not query.strip():
        return "Error: Search query cannot be empty.", False

    q_query = shlex.quote(query.strip())
    parts = []
    if pkg_type in ("all", "system"):
        sys_search = f"""
echo "=== SYSTEM PACKAGES ({query.strip()}) ==="
if command -v apt-cache >/dev/null 2>&1; then
    if [ ! -d /var/lib/apt/lists ] || [ -z "$(ls -A /var/lib/apt/lists 2>/dev/null)" ]; then
        apt-get update -qq >/dev/null 2>&1
    fi
    apt-cache search --names-only {q_query} 2>/dev/null | head -n {max_results}
    if [ $? -ne 0 ] || [ -z "$(apt-cache search --names-only {q_query} 2>/dev/null)" ]; then
        apt-cache search {q_query} 2>/dev/null | head -n {max_results}
    fi
    madison=$(apt-cache madison {q_query} 2>/dev/null | head -n 5)
    if [ -n "$madison" ]; then
        echo "\nAvailable Versions (apt):"
        echo "$madison"
    fi
elif command -v apk >/dev/null 2>&1; then
    apk search -v {q_query} 2>/dev/null | head -n {max_results}
elif command -v dnf >/dev/null 2>&1; then
    dnf search {q_query} 2>/dev/null | head -n {max_results}
elif command -v yum >/dev/null 2>&1; then
    yum search {q_query} 2>/dev/null | head -n {max_results}
fi
"""
        parts.append(sys_search.strip())

    if pkg_type in ("all", "python"):
        py_search = f"""
echo "=== PYTHON PACKAGES ({query.strip()}) ==="
PIP_CMD="pip"
if command -v pip3 >/dev/null 2>&1; then
    PIP_CMD="pip3"
elif command -v python3 >/dev/null 2>&1; then
    PIP_CMD="python3 -m pip"
fi
if command -v $PIP_CMD >/dev/null 2>&1; then
    $PIP_CMD index versions {q_query} 2>/dev/null | head -n 10 || echo "No pip index results for {q_query}."
fi
"""
        parts.append(py_search.strip())

    full_cmd = "\n".join(parts)
    res = await env.exec(command=full_cmd, timeout_sec=20)
    stdout = sanitize_output(res.stdout or "")
    stderr = sanitize_output(res.stderr or "")
    out = f"Search results for '{query}':\n{stdout}".strip()
    if stderr:
        out += f"\nStderr:\n{stderr}"
    return out, True


async def handle_explore_python_module(args: dict[str, Any], env: Any, timeout: int, **kwargs) -> tuple[str, bool]:
    mod_name = args.get("module_name", "").strip()
    target = args.get("target", "")
    if not mod_name:
        return "Error: module_name is required.", False

    target_code = f"import pydoc; print(pydoc.render_doc({mod_name}.{target}, renderer=pydoc.plaintext))" if target else f"import pydoc; print(pydoc.render_doc({mod_name}, renderer=pydoc.plaintext))"
    script = f"""
if ! command -v python3 >/dev/null 2>&1; then echo "python3 not found"; exit 1; fi
python3 -c "import {mod_name}
{target_code}
"
"""
    res = await env.exec(command=script, timeout_sec=30)
    stdout = sanitize_output(res.stdout or "")
    stderr = sanitize_output(res.stderr or "")
    if res.return_code == 0:
        return f"Exploration of {mod_name}{'.' + target if target else ''}:\n{stdout}", True
    else:
        return f"Failed to explore module. Exit code: {res.return_code}\nStdout:\n{stdout}\nStderr:\n{stderr}\nHint: The module might not be installed. Use InstallPackages if it's missing.", True


TOOL_HANDLERS: dict[str, Callable[..., Coroutine[Any, Any, tuple[str, bool]]]] = {
    "InspectWorkspace": handle_inspect_workspace,
    "SearchCode": handle_search_code,
    "ListDirectory": handle_list_directory,
    "RunBackgroundProcess": handle_run_background_process,
    "ExecuteCommand": handle_execute_command,
    "ReadFile": handle_read_file,
    "PreviewFiles": handle_preview_files,
    "WriteFile": handle_write_file,
    "EditFileLines": handle_edit_file_lines,
    "PatchFile": handle_patch_file,
    "ReplaceInFile": handle_replace_in_file,
    "DownloadFile": handle_download_file,
    "WaitForProcess": handle_wait_for_process,
    "RunPython": handle_run_python,
    "ListLanguages": handle_list_languages,
    "InstallPackages": handle_install_packages,
    "SearchPackages": handle_search_packages,
    "ExplorePythonModule": handle_explore_python_module,
}

SUPERVISOR_ALLOWED_TOOLS = frozenset({
    "Delegate",
    "FinishTask",
    "InspectWorkspace",
    "ReadFile",
    "PreviewFiles",
    "SearchCode",
    "ListDirectory",
    "ListLanguages",
    "SearchPackages",
    "ExplorePythonModule",
})

READ_TOOLS = frozenset({
    "ReadFile",
    "PreviewFiles",
    "SearchCode",
    "ListDirectory",
    "InspectWorkspace",
    "ListLanguages",
    "SearchPackages",
    "ExplorePythonModule",
})

ACTION_TOOLS = frozenset({
    "WriteFile",
    "EditFileLines",
    "PatchFile",
    "ReplaceInFile",
    "ExecuteCommand",
    "InstallPackages",
    "RunPython",
    "WaitForProcess",
    "DownloadFile",
    "RunBackgroundProcess",
})

def create_agent_graph(environment: Any, command_timeout_sec: int = 120, model_name: str | None = None):
    base_model = model_name or os.environ.get("LLM_MODEL") or os.environ.get("OPENAI_MODEL", "qwen3.8-27b")
    base_url = os.environ.get("LLM_BASE_URL") or os.environ.get("OPENAI_BASE_URL", "https://llm-gw01.doit.wisc.edu/v1")
    api_key = (
        os.environ.get("OPENAI_API_KEY")
        or os.environ.get("OPEN_AI_KEY")
        or os.environ.get("LLM_API_KEY")
    )
    if not api_key or not api_key.strip() or api_key.strip() == "dummy":
        raise SystemExit("Error: OPEN_AI_KEY (or OPENAI_API_KEY) is not specified. The benchmark cannot run.")
    if "OPENAI_API_KEY" not in os.environ:
        os.environ["OPENAI_API_KEY"] = api_key

    llm_low = ChatOpenAI(
        model=base_model,
        base_url=base_url,
        api_key=api_key,
        timeout=300,
        max_retries=5,
        max_tokens=16384,
        extra_body={"enable_thinking": True, "reasoning_effort": "low"},
    )
    llm_medium = ChatOpenAI(
        model=base_model,
        base_url=base_url,
        api_key=api_key,
        timeout=300,
        max_retries=5,
        max_tokens=16384,
        extra_body={"enable_thinking": True, "reasoning_effort": "medium"},
    )
    llm_no_think = ChatOpenAI(
        model=base_model,
        base_url=base_url,
        api_key=api_key,
        timeout=300,
        max_retries=3,
        max_tokens=4096,
        extra_body={"enable_thinking": False},
    )
    
    def create_agent_node(agent_name: str, tools: list, system_prompt: str, model_client: ChatOpenAI | None = None):
        default_client = model_client or llm_low
        async def node(state: GraphState):
            # Escalate Coder to llm_medium if requested by supervisor in state
            reasoning_effort = state.get("reasoning_effort", "low")
            enable_thinking = state.get("enable_thinking", True)
            
            if agent_name == "Supervisor":
                active_client = llm_no_think
            elif not enable_thinking or reasoning_effort == "none":
                active_client = llm_no_think
            elif agent_name == "Coder" and reasoning_effort == "medium":
                active_client = llm_medium
            else:
                active_client = default_client
            bound_llm = active_client.bind_tools(tools)

            sys_msg = SystemMessage(content=system_prompt)
            messages = state.get("messages", [])
            effective_messages = prune_messages(messages, max_recent=60)
            
            start_t = time.time()
            try:
                response = await bound_llm.ainvoke([sys_msg] + effective_messages)
            except Exception as e:
                if is_connection_error(e):
                    raise ConnectionError(f"LLM connection error in {agent_name}: {e}") from e
                raise
            duration = time.time() - start_t
            # Annotate the message with the originating agent's name for clarity
            response.name = agent_name
            
            in_tokens = 0
            out_tokens = 0
            if hasattr(response, "usage_metadata") and response.usage_metadata:
                in_tokens = response.usage_metadata.get("input_tokens", 0)
                out_tokens = response.usage_metadata.get("output_tokens", 0)
            turn_tokens = in_tokens + out_tokens

            response.additional_kwargs = {
                **(getattr(response, "additional_kwargs", {}) or {}),
                "role": agent_name,
                "duration_sec": duration,
                "input_tokens": in_tokens,
                "output_tokens": out_tokens,
            }

            return {
                "messages": [response],
                "sender": agent_name,
                "next_agent": "",
                "finished": False,
                "input_tokens": in_tokens,
                "output_tokens": out_tokens,
                "tokens_by_agent": {agent_name: turn_tokens},
                "reasoning_effort": reasoning_effort,
                "enable_thinking": enable_thinking,
            }
        return node

    async def tester_chain_node(state: GraphState):
        """Deterministic chain: extract/generate command -> execute in container -> evaluate results."""
        start_t = time.time()
        messages = state.get("messages", [])
        last_human = next((m for m in reversed(messages) if isinstance(m, HumanMessage)), None)
        instructions = last_human.content if last_human else "Run tests in the workspace."
        task_instruction = messages[0].content if messages else instructions

        # Step 1: Formulate / extract the test command from instructions
        plan_prompt = (
            f"Original task requirement:\n{task_instruction}\n\n"
            f"Supervisor instructions for testing:\n{instructions}\n\n"
            f"{PLAN_PROMPT}"
        )
        plan_model = llm_medium.with_structured_output(TestRunPlan, include_raw=True)
        plan_in_tok = 0
        plan_out_tok = 0
        try:
            plan_raw = await plan_model.ainvoke([
                SystemMessage(content=plan_prompt),
                HumanMessage(content=instructions),
            ])
            plan = plan_raw["parsed"]
            raw_msg = plan_raw.get("raw")
            if raw_msg and hasattr(raw_msg, "usage_metadata") and raw_msg.usage_metadata:
                plan_in_tok = raw_msg.usage_metadata.get("input_tokens", 0)
                plan_out_tok = raw_msg.usage_metadata.get("output_tokens", 0)
            target_file = (plan.test_script_filename if plan else None) or "/tmp/__verify_test_runner.sh"
            script_code = plan.test_script_code if plan else None
            if plan and plan.command and plan.command.strip():
                cmd = plan.command.strip()
            elif script_code:
                # Detect if script code is Python despite default .sh filename
                if target_file.endswith(".sh") and any(ind in script_code for ind in ("import ", "def ", "from ", "print(")):
                    target_file = "/tmp/__verify_test_runner.py"
                if target_file.endswith(".py"):
                    cmd = f"python3 {shlex.quote(target_file)}"
                elif target_file.endswith(".sh"):
                    cmd = f"bash {shlex.quote(target_file)}"
                else:
                    cmd = f"{target_file}"
            else:
                cmd = "pytest 2>&1 || make test 2>&1 || cargo test 2>&1"
        except Exception as e:
            if is_connection_error(e):
                raise ConnectionError(f"LLM connection error during test planning: {e}") from e
            target_file = "/tmp/__verify_test_runner.sh"
            # Generic fallback: execute command or instructions without hiding errors with || true
            cmd = "pytest 2>&1 || make test 2>&1 || cargo test 2>&1"
            script_code = None

        stdout = ""
        stderr = ""
        return_code = 1
        q_target = shlex.quote(target_file)
        try:
            if script_code:
                encoded = base64.b64encode(script_code.encode("utf-8")).decode("utf-8")
                write_cmd = f"mkdir -p $(dirname {q_target}) && echo '{encoded}' | base64 -d > {q_target} && chmod +x {q_target}"
                await environment.exec(command=write_cmd, timeout_sec=15)

            exec_result = await environment.exec(command=cmd, timeout_sec=command_timeout_sec)
            stdout = sanitize_output(exec_result.stdout or "")
            stderr = sanitize_output(exec_result.stderr or "")
            return_code = exec_result.return_code
        except Exception as e:
            stderr = f"Execution failed or timed out: {e}"
        finally:
            if script_code:
                try:
                    await environment.exec(command=f"rm -f {q_target}", timeout_sec=15)
                except Exception:
                    pass

        # Step 3: Synthesis / reporting
        eval_prompt = (
            f"You executed the following test command in the container:\n```bash\n{cmd}\n```\n\n"
            f"Exit Code: {return_code}\n\n"
            f"Stdout:\n{stdout}\n\n"
            f"Stderr:\n{stderr}\n\n"
            "Summarize the test outcomes for the Supervisor.\n"
            "CRITICAL RULES:\n"
            "- If Exit Code is NOT 0, the test FAILED.\n"
            "- If Exit Code is 0 and CLI validation or command output confirms successful execution, report PASSED.\n"
            "- For assertion scripts, report PASSED if all assertions passed and Exit Code is 0.\n"
            "- Check that the output strictly matches expectations. If there is extra data or an incorrect format, report the test as FAILED.\n"
            "- If failed, detail the exact failure, traceback, or missing behavior so the coder can fix it."
        )
        try:
            eval_resp = await llm_low.ainvoke([
                SystemMessage(content="You are the Tester reporting factual test results back to the Supervisor."),
                HumanMessage(content=eval_prompt),
            ])
            summary_content = (eval_resp.content or "").strip() or getattr(eval_resp, "additional_kwargs", {}).get("reasoning_content", "").strip()
            if not summary_content:
                status_word = "PASSED" if return_code == 0 else "FAILED"
                summary_content = f"Test command executed with exit code {return_code} ({status_word}).\nStdout:\n{stdout}\nStderr:\n{stderr}"
            in_tokens = getattr(eval_resp, "usage_metadata", {}).get("input_tokens", 0)
            out_tokens = getattr(eval_resp, "usage_metadata", {}).get("output_tokens", 0)
        except Exception as e:
            if is_connection_error(e):
                raise ConnectionError(f"LLM connection error during test evaluation: {e}") from e
            summary_content = f"Execution completed with exit code {return_code}. Error evaluating summary: {e}"
            in_tokens = 0
            out_tokens = 0

        total_in_tokens = plan_in_tok + in_tokens
        total_out_tokens = plan_out_tok + out_tokens
        report_content = (
            f"### Tester Execution Report\n"
            f"**Command executed:** `{cmd}`\n"
            f"**Exit code:** `{return_code}`\n\n"
            f"**Result Summary:**\n{summary_content}"
        )
        report_msg = HumanMessage(content=report_content, name="Tester")
        report_msg.additional_kwargs = {
            "role": "Tester",
            "duration_sec": time.time() - start_t,
            "input_tokens": total_in_tokens,
            "output_tokens": total_out_tokens,
        }
        return {
            "messages": [report_msg],
            "sender": "Tester",
            "next_agent": "Supervisor",
            "finished": False,
            "input_tokens": total_in_tokens,
            "output_tokens": total_out_tokens,
            "tokens_by_agent": {"Tester": total_in_tokens + total_out_tokens},
            "enable_thinking": state.get("enable_thinking", True),
        }

    async def execute_tools(state: GraphState):
        messages = state["messages"]
        last_message = messages[-1]
        reasoning_effort = state.get("reasoning_effort", "low")
        enable_thinking = state.get("enable_thinking", True)
        exhaustion_threshold = 15000 if reasoning_effort in ("medium", "xhigh") else 7500
        
        out_toks = getattr(last_message, "additional_kwargs", {}).get("output_tokens", 0)
        is_exhausted = out_toks >= exhaustion_threshold
        
        # If the agent gets stuck thinking too much, immediately disable thinking for subsequent turns
        if is_exhausted:
            enable_thinking = False
            reasoning_effort = "none"

        # If the model hit max output tokens inside <think>, any trailing tool call is truncated/corrupt
        if is_exhausted and hasattr(last_message, "tool_calls") and last_message.tool_calls:
            for tc in last_message.tool_calls:
                t_args = tc.get("args") or {}
                t_name = tc.get("name", "")
                # Discard empty or truncated ExecuteCommand calls
                if t_name == "ExecuteCommand" and not (t_args.get("command") or t_args.get("cmd")):
                    last_message.tool_calls = []
                    break
                # Discard truncated tool calls that lack required payloads
                if t_name == "WriteFile" and not ("content" in t_args or "text" in t_args):
                    last_message.tool_calls = []
                    break
                if t_name == "RunPython" and not (t_args.get("code") or t_args.get("script")):
                    last_message.tool_calls = []
                    break
                elif t_name == "Delegate" and not t_args.get("instructions"):
                    last_message.tool_calls = []
                    break


        # Count consecutive no-tool turns to break reasoning loops
        if not hasattr(last_message, "tool_calls") or not last_message.tool_calls:
            current_sender = state.get("sender", "Supervisor")
            
            # Count consecutive thinking exhaustions to break deadlocks without aborting long productive runs
            consecutive_exhaustions = 0
            for m in reversed(messages):
                if isinstance(m, AIMessage):
                    if getattr(m, "additional_kwargs", {}).get("output_tokens", 0) >= exhaustion_threshold:
                        consecutive_exhaustions += 1
                    else:
                        break
                elif isinstance(m, ToolMessage):
                    break

            if consecutive_exhaustions >= 3:
                last_message.tool_calls = [{
                    "id": f"call_synth_abort_{int(time.time())}",
                    "name": "FinishTask",
                    "args": {"success": False, "reason": f"SYSTEM CIRCUIT BREAKER: Aborting task after {consecutive_exhaustions} consecutive thinking token exhaustions (>=7500 tokens). Model trapped in an unresolvable mental calculation loop."}
                }]
            elif is_exhausted or consecutive_exhaustions >= 1:
                # Break the loop immediately: force non-thinking mode and direct the agent to act via code/tools
                nudge_text = (
                    "SYSTEM OVERRIDE: Thinking token limit was reached. Thinking has been disabled. "
                    "Do NOT calculate or simulate mentally. Write and execute code using WriteFile or RunPython directly."
                )
                nudge_msg = HumanMessage(
                    content=nudge_text,
                    additional_kwargs={"role": "System", "duration_sec": 0.0, "input_tokens": 0, "output_tokens": 0}
                )
                return {
                    "messages": [nudge_msg],
                    "reasoning_effort": "none",
                    "enable_thinking": False,
                    "input_tokens": 0,
                    "output_tokens": 0,
                }
            elif any("Unable to proceed mentally" in str(getattr(m, "content", "")) for m in messages[-3:]) and current_sender == "Supervisor":
                # Break ping-pong loop: force concrete script inspection instead of re-delegating the whole prompt
                last_message.tool_calls = [{
                    "id": f"call_synth_inspect_{int(time.time())}",
                    "name": "Delegate",
                    "args": {
                        "worker": "Coder",
                        "instructions": "Do NOT calculate or write complete solutions yet. First, inspect available compilers and runtimes with ListLanguages, and inspect target files with ReadFile.",
                    }
                }]
            else:
                consecutive_no_tools = 0
                for m in reversed(messages):
                    if isinstance(m, AIMessage) and (not hasattr(m, "tool_calls") or not m.tool_calls):
                        consecutive_no_tools += 1
                    elif isinstance(m, ToolMessage) or (isinstance(m, HumanMessage) and "Message from Supervisor" in str(getattr(m, "content", ""))):
                        break

                # If model hit output token exhaustion OR stalled without tools, immediately force action instead of wasting turns on passive warnings
                if is_exhausted or consecutive_no_tools >= 2:
                    if current_sender == "Supervisor":
                        task_context = str(messages[0].content)[:1000] if messages else ""
                        last_message.tool_calls = [{
                            "id": f"call_synth_{int(time.time())}",
                            "name": "Delegate",
                            "args": {
                                "worker": "Coder",
                                "instructions": f"Write and execute a standalone script to solve the task. Do NOT attempt to calculate or derive equations mentally.\n\nTask requirements:\n{task_context}",
                            }
                        }]
                    else:
                        last_message.tool_calls = [{
                            "id": f"call_synth_{int(time.time())}",
                            "name": "ReportBack",
                            "args": {"result": "Unable to proceed mentally: hit output token limit in reasoning. Please break down instructions into smaller script-based steps."}
                        }]
                else:
                    warning_text = "You must call a tool. If you are a worker, call ReportBack when done. If you are the Supervisor, Delegate or FinishTask."
                    
                    nudge_msg = HumanMessage(
                        content=warning_text,
                        additional_kwargs={"role": "System", "duration_sec": 0.0, "input_tokens": 0, "output_tokens": 0}
                    )
                    return {
                        "messages": [nudge_msg],
                        "reasoning_effort": reasoning_effort,
                        "enable_thinking": enable_thinking,
                        "input_tokens": 0,
                        "output_tokens": 0,
                    }

        new_messages = []
        finished = state.get("finished", False)
        task_success = state.get("task_success", True)
        next_agent = ""
        next_action_taken = state.get("action_taken", False)
        next_worker_turn_budget = state.get("worker_turn_budget", 20)
        enable_thinking = state.get("enable_thinking", True) and enable_thinking
        delegated_this_turn = False
        followup_messages = []
        
        for tool_call in last_message.tool_calls:
            t0 = time.time()
            tool_name = tool_call["name"]
            tool_args = tool_call.get("args", {})
            tool_call_id = tool_call["id"]
            
            output_str = ""
            try:
                current_sender = state.get("sender", "")
                # Enforce tool permissions: Supervisor may inspect and read, but cannot modify files or execute arbitrary bash commands directly
                if current_sender == "Supervisor" and tool_name not in SUPERVISOR_ALLOWED_TOOLS:
                    allowed_list = tuple(sorted(SUPERVISOR_ALLOWED_TOOLS))
                    output_str = f"Action rejected: As Supervisor, you are only permitted to call {allowed_list}. You DO NOT have '{tool_name}'. Delegate this command or file write to Coder."
                    tool_dur = time.time() - t0
                    t_msg = ToolMessage(content=output_str, tool_call_id=tool_call_id, name=tool_name)
                    t_msg.additional_kwargs = {"role": f"Tool ({tool_name})", "duration_sec": tool_dur, "input_tokens": 0, "output_tokens": 0}
                    new_messages.append(t_msg)
                    continue

                # Prevent deep reading of python system packages that cause analysis paralysis
                read_path = str(tool_args.get("filepath") or tool_args.get("path") or tool_args.get("directory") or "")
                if tool_name in ("ReadFile", "SearchCode", "PreviewFiles") and ("/usr/lib/python" in read_path or "/site-packages" in read_path or "/dist-packages" in read_path):
                    output_str = f"Action rejected: Reading installed system library code in '{read_path}' is prohibited to prevent context bloat. Inspect workspace files and project documentation instead."
                    t_msg = ToolMessage(content=output_str, tool_call_id=tool_call_id, name=tool_name)
                    t_msg.additional_kwargs = {"role": f"Tool ({tool_name})", "duration_sec": time.time() - t0, "input_tokens": 0, "output_tokens": 0}
                    new_messages.append(t_msg)
                    continue
                if tool_name in TOOL_HANDLERS:
                    handler = TOOL_HANDLERS[tool_name]
                    output_str, acted = await handler(tool_args, environment, command_timeout_sec, sender=current_sender)
                    if acted:
                        next_action_taken = True
                elif tool_name == "FinishTask":
                    finished = True
                    task_success = bool(tool_args.get("success", True))
                    output_str = f"Task finished recorded (success={task_success})."
                    
                elif tool_name == "Delegate":
                    if delegated_this_turn:
                        output_str = "Action rejected: You have already delegated a task in this turn. Delegate to only one worker at a time."
                        new_messages.append(ToolMessage(content=output_str, tool_call_id=tool_call_id, name=tool_name))
                        continue
                    delegated_this_turn = True
                    raw_worker = tool_args.get("worker", "")
                    instructions = tool_args.get("instructions", "")
                    worker_map = {
                        "researcher": "Coder",
                        "coder": "Coder",
                        "tester": "Tester",
                    }
                    worker = worker_map.get(raw_worker.strip().lower(), raw_worker.strip())
                    is_deep = bool(tool_args.get("deep_reasoning"))
                    reasoning_effort = "none" if not enable_thinking else ("medium" if is_deep else "low")
                    budget_arg = tool_args.get("turn_budget")
                    if budget_arg:
                        try:
                            b_val = int(budget_arg)
                            next_worker_turn_budget = 8 if b_val <= 10 else 15
                        except (ValueError, TypeError):
                            next_worker_turn_budget = 15 if worker == "Coder" else 8
                    else:
                        next_worker_turn_budget = 15 if worker == "Coder" else 8
                    if worker not in ["Coder", "Tester"]:
                        output_str = f"Error: '{raw_worker}' is not a valid worker. You must delegate to one of: Coder, Tester."
                        new_messages.append(ToolMessage(content=output_str, tool_call_id=tool_call_id, name=tool_name))
                        continue

                    output_str = f"Successfully delegated task to {worker}."
                    next_action_taken = False # Reset for new worker
                    next_agent = worker
                    tool_dur = time.time() - t0
                    t_msg = ToolMessage(content=output_str, tool_call_id=tool_call_id, name=tool_name)
                    t_msg.additional_kwargs = {"role": f"Tool ({tool_name})", "duration_sec": tool_dur, "input_tokens": 0, "output_tokens": 0}
                    new_messages.append(t_msg)
                    deep_tag = "\n[deep_reasoning=True]" if is_deep else ""
                    deleg_msg = HumanMessage(
                        content=f"Message from Supervisor to {worker}:{deep_tag}\n{instructions}\n\nYou MUST use your tools to perform this task. Do not just hallucinate results and report back without acting.",
                        additional_kwargs={"role": "Supervisor", "duration_sec": 0.0, "input_tokens": 0, "output_tokens": 0}
                    )
                    followup_messages.append(deleg_msg)
                    continue
                    
                elif tool_name == "ReportBack":
                    result_str = tool_args.get("result", "")
                    if len(result_str) > 2000:
                        result_str = result_str[:2000] + "\n...[TRUNCATED BY SYSTEM: Your ReportBack was too large. Do not paste full file contents into reports.]"
                    sender = state.get("sender", "")
                    has_acted = next_action_taken
                    
                    is_distress = "unable to proceed" in result_str.lower() or "token limit" in result_str.lower()
                    if not has_acted and sender == "Coder" and not is_exhausted and not is_distress:
                        action_name = "tools (inspect, read, write, or execute commands)"
                        output_str = f"Action rejected: You have NOT executed any actions yet. You MUST call {action_name} before calling ReportBack."
                        next_agent = sender
                    else:
                        output_str = f"Reported back to Supervisor from {sender}. Result: {result_str}"
                        next_action_taken = False # Reset after successful report
                        next_agent = "Supervisor"
                    
                else:
                    output_str = f"Unknown tool: {tool_name}"
            except Exception as e:
                if is_connection_error(e):
                    raise ConnectionError(f"Connection error executing tool {tool_name}: {e}") from e
                output_str = f"Error executing {tool_name}: {e}"
                
            tool_dur = time.time() - t0
            t_msg = ToolMessage(content=output_str, tool_call_id=tool_call_id, name=tool_name)
            t_msg.additional_kwargs = {"role": f"Tool ({tool_name})", "duration_sec": tool_dur, "input_tokens": 0, "output_tokens": 0}
            new_messages.append(t_msg)
            
        # Append follow-up messages (e.g. delegation prompt) after all tool results
        new_messages.extend(followup_messages)

        # Check for analysis paralysis (endless action loops without ReportBack/Delegate)
        if not finished and not next_agent:
            current_sender = state.get("sender", "")
            consecutive_agent_turns = 0
            consecutive_reads = 0
            counting_reads = True
            for m in reversed(state["messages"]):
                if isinstance(m, AIMessage):
                    if getattr(m, "name", "") == current_sender or not getattr(m, "name", ""):
                        consecutive_agent_turns += 1
                    else:
                        break
                elif isinstance(m, ToolMessage):
                    if counting_reads:
                        if m.name in READ_TOOLS:
                            consecutive_reads += 1
                        elif m.name in ACTION_TOOLS:
                            counting_reads = False
                elif isinstance(m, HumanMessage) and ("SYSTEM WARNING:" in str(m.content) or "SYSTEM CIRCUIT BREAKER:" in str(m.content)):
                    break
                elif isinstance(m, HumanMessage) and "Message from Supervisor" in str(m.content):
                    break
            
            threshold = 3 if current_sender == "Supervisor" else state.get("worker_turn_budget", 12)
            read_loop_exceeded = current_sender != "Supervisor" and consecutive_reads >= 6

            if consecutive_agent_turns >= threshold or read_loop_exceeded:
                if current_sender == "Supervisor":
                    # Supervisor cannot self-loop: force delegation to Coder
                    next_agent = "Coder"
                    if read_loop_exceeded:
                        nudge_content = "SYSTEM CIRCUIT BREAKER: Extensive reading detected without progress. DO NOT read any more files. You MUST now write and execute implementation scripts to solve the task."
                    else:
                        nudge_content = "Proceed with implementation. Write code or execute commands to complete the task. Do NOT inspect more files."
                    nudge_msg = HumanMessage(
                        content=f"Message from Supervisor to Coder:\n{nudge_content}",
                        additional_kwargs={"role": "Supervisor", "duration_sec": 0.0, "input_tokens": 0, "output_tokens": 0}
                    )
                    new_messages.append(nudge_msg)
                else:
                    # Hard Circuit Breaker: Forcibly yield control to Supervisor instead of self-looping
                    next_agent = "Supervisor"
                    if read_loop_exceeded:
                        nudge_str = f"SYSTEM CIRCUIT BREAKER: Worker {current_sender} performed {consecutive_reads} consecutive read/inspection operations without action. Forcibly yielding control back to Supervisor to direct implementation."
                    else:
                        nudge_str = f"SYSTEM CIRCUIT BREAKER: Worker {current_sender} exceeded its turn budget ({threshold} turns). Forcibly yielding control back to Supervisor with current progress."
                    nudge_msg = HumanMessage(
                        content=nudge_str,
                        additional_kwargs={"role": "System", "duration_sec": 0.0, "input_tokens": 0, "output_tokens": 0}
                    )
                    new_messages.append(nudge_msg)
            
        return {
            "messages": new_messages, 
            "finished": finished,
            "task_success": task_success,
            "next_agent": next_agent if next_agent else state.get("next_agent", ""),
            "action_taken": next_action_taken,
            "worker_turn_budget": next_worker_turn_budget,
            "reasoning_effort": reasoning_effort,
            "enable_thinking": enable_thinking,
            "input_tokens": 0, "output_tokens": 0
        }

    def router(state: GraphState):
        if state.get("finished", False):
            return END
        
        last_message = state["messages"][-1]
        
        # AI messages route to tools (executes tools or nudges if no tools called)
        if isinstance(last_message, AIMessage):
            return "tools"

        # If next_agent was targeted by delegation or reporting, route to that worker/supervisor
        next_a = state.get("next_agent")
        if next_a and next_a in ["Supervisor", "Coder", "Tester"]:
            return next_a
        
        # Nudges and warnings go back to sender
        if isinstance(last_message, HumanMessage) and isinstance(last_message.content, str):
            if (
                last_message.content.startswith("You must call a tool") or 
                last_message.content.startswith("SYSTEM WARNING:") or
                last_message.content.startswith("SYSTEM CIRCUIT BREAKER:") or
                last_message.content.startswith("SYSTEM OVERRIDE:") or
                last_message.content.startswith("SYSTEM ERROR:")
            ):
                return state.get("sender", "Supervisor")
            
        # Tool outputs route back to sender if no next_agent was assigned
        if isinstance(last_message, ToolMessage):
            return state.get("sender", "Supervisor")
            
        return "Supervisor"

    workflow = StateGraph(GraphState)
    
    supervisor_tools = [Delegate, FinishTask, InspectWorkspace, ReadFile, PreviewFiles, SearchCode, ListDirectory, ListLanguages, SearchPackages, ExplorePythonModule]
    coder_tools = [
        InspectWorkspace, ReadFile, PreviewFiles, SearchCode, ListDirectory, ListLanguages, SearchPackages, ExplorePythonModule,
        WriteFile, EditFileLines, PatchFile, ReplaceInFile, DownloadFile, ExecuteCommand, RunBackgroundProcess, WaitForProcess, RunPython, InstallPackages, ReportBack
    ]
    workflow.add_node("Supervisor", create_agent_node("Supervisor", supervisor_tools, SUPERVISOR_PROMPT, model_client=llm_no_think))
    workflow.add_node("Coder", create_agent_node("Coder", coder_tools, CODER_PROMPT, model_client=llm_low))
    workflow.add_node("Tester", tester_chain_node)
    workflow.add_node("tools", execute_tools)

    routing_targets = {
        "tools": "tools",
        "Supervisor": "Supervisor",
        "Coder": "Coder",
        "Tester": "Tester",
        END: END,
    }

    for node in ["Supervisor", "Coder"]:
        workflow.add_conditional_edges(node, router, routing_targets)

    workflow.add_edge("Tester", "Supervisor")
    workflow.add_conditional_edges(
        "tools",
        router,
        {"Supervisor": "Supervisor", "Coder": "Coder", "Tester": "Tester", END: END},
    )

    workflow.set_entry_point("Supervisor")
    return workflow.compile()