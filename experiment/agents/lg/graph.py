import base64
import operator
import os
import re
import shlex
import time
import uuid
from typing import Annotated, Any, Callable, Coroutine, Literal, Sequence, TypedDict

from langchain_core.messages import BaseMessage, HumanMessage, AIMessage, SystemMessage, ToolMessage
from langchain_openai import ChatOpenAI
from langgraph.graph import StateGraph, END

from experiment.agents.lg.prompts import CODER_PROMPT, PLAN_PROMPT, SUPERVISOR_PROMPT, TESTER_PROMPT
from experiment.agents.lg.tools import (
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

class GraphState(TypedDict):
    messages: Annotated[Sequence[BaseMessage], operator.add]
    sender: str
    next_agent: str
    finished: bool
    task_success: bool
    input_tokens: Annotated[int, operator.add]
    output_tokens: Annotated[int, operator.add]
    thinking_tokens: Annotated[int, operator.add]
    tokens_by_agent: Annotated[dict[str, int], merge_dict_add]
    action_taken: bool
    worker_turn_budget: int
    reasoning_effort: Any
    enable_thinking: bool
    workspace_inspection: str
    task_instruction: str

def sanitize_output(output: str, truncate: bool = True) -> str:
    output = re.sub(r'>>>> Executing external compose provider.*?<<<<\r?\n?', '', output)
    output = re.sub(r'\x1b\[[0-9;]*[a-zA-Z]', '', output)
    if truncate and len(output) > 4000:
        output = output[:2000] + "\n\n... [OUTPUT TRUNCATED] ...\n\n" + output[-2000:]
    return output.strip()

def filter_agent_messages(agent_name: str, messages: Sequence[BaseMessage]) -> list[BaseMessage]:
    if not messages:
        return []
    if agent_name == "Supervisor":
        filtered: list[BaseMessage] = []
        supervisor_tool_ids: set[str] = set()
        for m in messages:
            if isinstance(m, AIMessage) and (getattr(m, "name", "") == "Supervisor" or m.additional_kwargs.get("role") == "Supervisor"):
                filtered.append(m)
                if hasattr(m, "tool_calls") and m.tool_calls:
                    for tc in m.tool_calls:
                        if isinstance(tc, dict) and "id" in tc:
                            supervisor_tool_ids.add(tc["id"])
            elif isinstance(m, ToolMessage):
                if m.tool_call_id in supervisor_tool_ids or getattr(m, "name", "") in SUPERVISOR_ALLOWED_TOOLS:
                    filtered.append(m)
            elif isinstance(m, HumanMessage):
                content = str(m.content or "")
                role = m.additional_kwargs.get("role", "")
                if (
                    m == messages[0] or
                    "Message from Supervisor" in content or
                    "Report from" in content or
                    "Tester Execution Report" in content or
                    "SYSTEM CIRCUIT BREAKER:" in content or
                    "SYSTEM WARNING:" in content or
                    role in ("User", "Supervisor", "Tester", "System")
                ):
                    filtered.append(m)
        return filtered
    elif agent_name == "Coder":
        last_deleg_idx = -1
        for i in range(len(messages) - 1, -1, -1):
            if isinstance(messages[i], HumanMessage) and "Message from Supervisor to Coder" in str(messages[i].content or ""):
                last_deleg_idx = i
                break
        return list(messages[last_deleg_idx:]) if last_deleg_idx != -1 else list(messages)
    return list(messages)

def prune_messages(messages: Sequence[BaseMessage], max_recent: int = 28) -> list[BaseMessage]:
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
    recent_tool_threshold = set(tool_msg_indices[-8:]) if len(tool_msg_indices) > 8 else set(tool_msg_indices)

    compacted_msgs = []
    for idx, msg in enumerate(active_msgs):
        if isinstance(msg, ToolMessage) and idx not in recent_tool_threshold and idx >= preserve_count:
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
    if isinstance(exc, ConnectionError):
        return True
    cls_name = exc.__class__.__name__
    if any(k in cls_name for k in ("ConnectionError", "ConnectError", "ConnectTimeout", "NetworkError", "APIConnectionError", "RemoteDisconnected")):
        return True
    msg = str(exc).lower()
    conn_indicators = (
        "connection error", "connection refused", "connection reset", "connection aborted",
        "failed to connect", "connect error", "connect timeout", "name or service not known",
        "nodename nor servname provided", "network is unreachable", "apiconnectionerror",
        "remote end closed connection", "server disconnected",
    )
    if any(ind in msg for ind in conn_indicators):
        return True
    cause = getattr(exc, "__cause__", None) or getattr(exc, "__context__", None)
    if cause and cause is not exc:
        return is_connection_error(cause)
    return False

async def handle_inspect_workspace(args: dict[str, Any], env: Any, timeout: int, **kwargs) -> tuple[str, bool]:
    target_dir = args.get("directory", "/app")
    depth = int(args.get("max_depth", 3))
    max_files = int(args.get("max_files", 80))
    q_dir = shlex.quote(target_dir)
    script = f"""
uname -s -m 2>/dev/null
find {q_dir} -maxdepth {depth} -exec ls -ld {{}} + 2>/dev/null | head -n {max_files}
"""
    res = await env.exec(command=script, timeout_sec=timeout)
    return sanitize_output(res.stdout or res.stderr or "Inspection completed with no output.", truncate=False), True

async def handle_search_code(args: dict[str, Any], env: Any, timeout: int, **kwargs) -> tuple[str, bool]:
    query = args.get("query") or args.get("pattern", "")
    target_dir = args.get("directory") or args.get("path", "/app")
    if not query:
        return "Error: Search query cannot be empty.", False
    q_dir = shlex.quote(target_dir)
    q_query = shlex.quote(query)
    grep_cmd = f"grep -rnI --exclude-dir=.git --exclude-dir=node_modules -e {q_query} {q_dir} 2>/dev/null | head -n 50"
    res = await env.exec(command=grep_cmd, timeout_sec=20)
    stdout = sanitize_output(res.stdout or "")
    return (f"Matches for '{query}':\n{stdout}", True) if stdout else (f"No matches for '{query}'.", False)

async def handle_list_directory(args: dict[str, Any], env: Any, timeout: int, **kwargs) -> tuple[str, bool]:
    target_dir = args.get("directory") or args.get("path", "/app")
    depth = max(1, int(args.get("depth", 1)))
    q_dir = shlex.quote(target_dir)
    cmd = f"find {q_dir} -maxdepth {depth} -exec ls -ldh {{}} + 2>/dev/null | head -n 120"
    res = await env.exec(command=cmd, timeout_sec=15)
    return sanitize_output(res.stdout or res.stderr or "Empty directory.", truncate=False), True

async def handle_run_background_process(args: dict[str, Any], env: Any, timeout: int, **kwargs) -> tuple[str, bool]:
    command = args.get("command") or args.get("cmd", "")
    log_file = args.get("log_file") or f"/tmp/bg_{uuid.uuid4().hex[:8]}.log"
    cmd_script = f"/tmp/__bg_cmd_{uuid.uuid4().hex[:8]}.sh"
    encoded = base64.b64encode(command.encode('utf-8')).decode('utf-8')
    bg_script = f"echo '{encoded}' | base64 -d > {cmd_script} && chmod +x {cmd_script} && nohup bash {cmd_script} > {shlex.quote(log_file)} 2>&1 & echo $!"
    result = await env.exec(command=bg_script, timeout_sec=5)
    raw_out = (result.stdout or "").strip()
    pid = raw_out.splitlines()[-1] if raw_out else "unknown"
    return f"Started background process PID: {pid}. Log: {log_file}", True

async def handle_execute_command(args: dict[str, Any], env: Any, timeout: int, **kwargs) -> tuple[str, bool]:
    command = args.get("command") or args.get("cmd", "")
    cmd_timeout = min(1800, max(5, int(args.get("timeout_sec") or max(timeout, 600))))
    if not command.strip():
        return "Error: Command cannot be empty.", False
    try:
        result = await env.exec(command=command, timeout_sec=cmd_timeout)
    except Exception as exc:
        return f"Exit code: 124\nError: Command timed out or failed: {exc}", False
    return f"Exit code: {result.return_code}\nStdout:\n{sanitize_output(result.stdout or '')}\nStderr:\n{sanitize_output(result.stderr or '')}", True

async def handle_read_file(args: dict[str, Any], env: Any, timeout: int, **kwargs) -> tuple[str, bool]:
    filepath = args.get("filepath") or args.get("path") or ""
    if not filepath:
        return "Error: 'filepath' is required.", False
    q_fp = shlex.quote(filepath)
    result = await env.exec(command=f"nl -ba -w1 -s' | ' {q_fp} 2>/dev/null || cat {q_fp}", timeout_sec=15)
    return sanitize_output(result.stdout or result.stderr or "[File is empty]", truncate=False), True

async def handle_preview_files(args: dict[str, Any], env: Any, timeout: int, **kwargs) -> tuple[str, bool]:
    filepaths = args.get("filepaths") or args.get("paths", [])
    if isinstance(filepaths, str):
        filepaths = [fp.strip() for fp in filepaths.split(",") if fp.strip()]
    sections = []
    for fp in filepaths[:10]:
        res = await env.exec(command=f"head -n 30 {shlex.quote(fp)} 2>/dev/null", timeout_sec=15)
        sections.append(f"=== {fp} ===\n{sanitize_output(res.stdout or res.stderr or '')}")
    return "\n\n".join(sections), True

async def handle_write_file(args: dict[str, Any], env: Any, timeout: int, **kwargs) -> tuple[str, bool]:
    filepath = args.get("filepath") or args.get("path") or ""
    content = args.get("content") if "content" in args else args.get("text", "")
    encoded = base64.b64encode(content.encode('utf-8')).decode('utf-8')
    q_fp = shlex.quote(filepath)
    cmd = f"mkdir -p $(dirname {q_fp}) && echo '{encoded}' | base64 -d > {q_fp}"
    res = await env.exec(command=cmd, timeout_sec=15)
    if res.return_code == 0:
        exec_cmd = args.get("execute_command") or args.get("run_command")
        if exec_cmd and exec_cmd.strip():
            c_res = await env.exec(command=exec_cmd, timeout_sec=timeout)
            return f"Wrote {filepath} and executed command:\n{sanitize_output(c_res.stdout or c_res.stderr or '')}", True
        return f"Successfully wrote to {filepath}", True
    return f"Failed to write to {filepath}: {res.stderr}", False

async def handle_edit_file_lines(args: dict[str, Any], env: Any, timeout: int, **kwargs) -> tuple[str, bool]:
    filepath = args.get("filepath") or args.get("path") or ""
    start_l = int(args.get("start_line", 1))
    end_l = int(args.get("end_line", 1))
    new_content = args.get("new_content", "")
    read_res = await env.exec(command=f"base64 {shlex.quote(filepath)}", timeout_sec=15)
    if read_res.return_code != 0:
        return f"Failed to read {filepath}", False
    try:
        raw = base64.b64decode((read_res.stdout or "").strip()).decode('utf-8')
        lines = raw.split('\n')
        lines[start_l - 1:end_l] = new_content.split('\n')
        updated = base64.b64encode('\n'.join(lines).encode('utf-8')).decode('utf-8')
        write_res = await env.exec(command=f"echo '{updated}' | base64 -d > {shlex.quote(filepath)}", timeout_sec=15)
        return f"Successfully updated lines {start_l}-{end_l} in {filepath}", write_res.return_code == 0
    except Exception as e:
        return f"Edit failed: {e}", False

async def handle_patch_file(args: dict[str, Any], env: Any, timeout: int, **kwargs) -> tuple[str, bool]:
    filepath = args.get("filepath") or args.get("path") or ""
    diff_content = args.get("diff_content", "")
    encoded = base64.b64encode(diff_content.encode('utf-8')).decode('utf-8')
    cmd = f"echo '{encoded}' | base64 -d > /tmp/__patch.diff && patch -p1 -d / {shlex.quote(filepath)} < /tmp/__patch.diff || patch -p0 {shlex.quote(filepath)} < /tmp/__patch.diff"
    res = await env.exec(command=cmd, timeout_sec=15)
    return (f"Successfully patched {filepath}", True) if res.return_code == 0 else (f"Patch failed: {res.stderr}", False)

async def handle_replace_in_file(args: dict[str, Any], env: Any, timeout: int, **kwargs) -> tuple[str, bool]:
    filepath = args.get("filepath") or args.get("path") or ""
    old_t = args.get("old_text", "")
    new_t = args.get("new_text", "")
    read_res = await env.exec(command=f"base64 {shlex.quote(filepath)}", timeout_sec=15)
    if read_res.return_code != 0:
        return f"Failed to read {filepath}", False
    try:
        raw = base64.b64decode((read_res.stdout or "").strip()).decode('utf-8')
        if old_t not in raw:
            return f"Error: old_text not found in {filepath}", False
        updated = base64.b64encode(raw.replace(old_t, new_t, 1).encode('utf-8')).decode('utf-8')
        res = await env.exec(command=f"echo '{updated}' | base64 -d > {shlex.quote(filepath)}", timeout_sec=15)
        return f"Updated {filepath}", res.return_code == 0
    except Exception as e:
        return f"Replace error: {e}", False

async def handle_download_file(args: dict[str, Any], env: Any, timeout: int, **kwargs) -> tuple[str, bool]:
    url = args.get("url", "").strip()
    filepath = args.get("filepath") or args.get("path") or ""
    dl_timeout = min(1800, max(30, int(args.get("timeout_sec") or max(timeout, 600))))
    cmd = f"mkdir -p $(dirname {shlex.quote(filepath)}) && curl -sSL -o {shlex.quote(filepath)} {shlex.quote(url)}"
    try:
        res = await env.exec(command=cmd, timeout_sec=dl_timeout)
    except Exception as exc:
        return f"Download failed or timed out after {dl_timeout}s: {exc}", False
    return f"Download status exit code: {res.return_code}", res.return_code == 0

async def handle_wait_for_process(args: dict[str, Any], env: Any, timeout: int, **kwargs) -> tuple[str, bool]:
    pid = args.get("pid")
    wait_timeout = min(1800, max(10, int(args.get("timeout_sec", 300))))
    wait_cmd = f"while kill -0 {pid} 2>/dev/null; do sleep 2; done; echo 'Process finished'" if pid else "sleep 5"
    try:
        res = await env.exec(command=wait_cmd, timeout_sec=wait_timeout)
    except Exception as exc:
        return f"Wait for process failed or timed out: {exc}", False
    return sanitize_output(res.stdout or "Done"), True

async def handle_run_python(args: dict[str, Any], env: Any, timeout: int, **kwargs) -> tuple[str, bool]:
    code = args.get("code") or args.get("script", "")
    encoded = base64.b64encode(code.encode('utf-8')).decode('utf-8')
    cmd = f"python3 -c \"$(echo '{encoded}' | base64 -d)\""
    py_timeout = min(1800, max(10, int(args.get("timeout_sec") or max(timeout, 300))))
    res = await env.exec(command=cmd, timeout_sec=py_timeout)
    return f"Exit code: {res.return_code}\nStdout:\n{sanitize_output(res.stdout or '')}\nStderr:\n{sanitize_output(res.stderr or '')}", True

async def handle_list_languages(args: dict[str, Any], env: Any, timeout: int, **kwargs) -> tuple[str, bool]:
    script = "for t in python3 gcc g++ perl rustc go; do command -v $t 2>/dev/null; done"
    res = await env.exec(command=script, timeout_sec=15)
    return sanitize_output(res.stdout or "None detected"), True

async def handle_install_packages(args: dict[str, Any], env: Any, timeout: int, **kwargs) -> tuple[str, bool]:
    sys_pkgs = args.get("system_packages") or []
    py_pkgs = args.get("python_packages") or []
    cmds = []
    if sys_pkgs:
        cmds.append(f"apt-get update -qq && apt-get install -y --no-install-recommends {' '.join(shlex.quote(p) for p in sys_pkgs)}")
    if py_pkgs:
        cmds.append(f"pip install --no-cache-dir {' '.join(shlex.quote(p) for p in py_pkgs)}")
    full = " && ".join(cmds) if cmds else "true"
    inst_timeout = min(1800, max(30, int(args.get("timeout_sec") or max(timeout, 600))))
    res = await env.exec(command=full, timeout_sec=inst_timeout)
    return f"Install exit code: {res.return_code}\n{sanitize_output(res.stdout or res.stderr or '')}", True

async def handle_search_packages(args: dict[str, Any], env: Any, timeout: int, **kwargs) -> tuple[str, bool]:
    query = args.get("query") or ""
    res = await env.exec(command=f"apt-cache search {shlex.quote(query)} | head -n 20", timeout_sec=15)
    return sanitize_output(res.stdout or "No results"), True

async def handle_explore_python_module(args: dict[str, Any], env: Any, timeout: int, **kwargs) -> tuple[str, bool]:
    mod = args.get("module_name", "")
    res = await env.exec(command=f"python3 -c 'import pydoc, {mod}; print(pydoc.render_doc({mod}, renderer=pydoc.plaintext)[:2000])'", timeout_sec=15)
    return sanitize_output(res.stdout or res.stderr or "No doc"), True

TOOL_HANDLERS = {
    "InspectWorkspace": handle_inspect_workspace, "SearchCode": handle_search_code,
    "ListDirectory": handle_list_directory, "RunBackgroundProcess": handle_run_background_process,
    "ExecuteCommand": handle_execute_command, "ReadFile": handle_read_file,
    "PreviewFiles": handle_preview_files, "WriteFile": handle_write_file,
    "EditFileLines": handle_edit_file_lines, "PatchFile": handle_patch_file,
    "ReplaceInFile": handle_replace_in_file, "DownloadFile": handle_download_file,
    "WaitForProcess": handle_wait_for_process, "RunPython": handle_run_python,
    "ListLanguages": handle_list_languages, "InstallPackages": handle_install_packages,
    "SearchPackages": handle_search_packages, "ExplorePythonModule": handle_explore_python_module,
}

SUPERVISOR_ALLOWED_TOOLS = frozenset({
    "Delegate", "FinishTask", "InspectWorkspace", "ReadFile", "PreviewFiles",
    "SearchCode", "ListDirectory", "ListLanguages", "SearchPackages", "ExplorePythonModule"
})
WORKER_ALLOWED_TOOLS = frozenset({
    "ReportBack", "InspectWorkspace", "SearchCode", "ListDirectory", "ListLanguages",
    "SearchPackages", "ExplorePythonModule", "ReadFile", "PreviewFiles",
    "WriteFile", "EditFileLines", "PatchFile", "ReplaceInFile",
    "DownloadFile", "ExecuteCommand", "RunBackgroundProcess",
    "WaitForProcess", "RunPython", "InstallPackages"
})

def create_agent_graph(
    environment: Any,
    command_timeout_sec: int = 600,
    model_name: str | None = None,
    reasoning_effort: Any = "dynamic",
):
    base_model = model_name or os.environ.get("LLM_MODEL") or os.environ.get("OPENAI_MODEL", "qwen3.8-27b")
    base_url = os.environ.get("LLM_BASE_URL") or os.environ.get("OPENAI_BASE_URL", "https://llm-gw01.doit.wisc.edu/v1")
    api_key = os.environ.get("OPENAI_API_KEY") or os.environ.get("OPEN_AI_KEY") or os.environ.get("LLM_API_KEY")

    if not api_key or not api_key.strip() or api_key.strip() == "dummy":
        raise SystemExit("Error: OPENAI_API_KEY is not specified.")
    if "OPENAI_API_KEY" not in os.environ:
        os.environ["OPENAI_API_KEY"] = api_key

    is_inkling = "inkling" in base_model.lower()
    is_dynamic = str(reasoning_effort).lower() == "dynamic"
    def to_api_reasoning(effort: Any) -> str:
        if effort is None:
            return "low"
        s = str(effort).strip().lower()
        if s in ("none", "false", "0", "0.0", "0.00"):
            return "none"
        try:
            val = float(s)
            if val > 1.0:
                val = val / 10.0
            if val <= 0.05:
                return "none"
            if val <= 0.15:
                return "minimal"
            if val <= 0.35:
                return "low"
            if val <= 0.65:
                return "medium"
            if val <= 0.85:
                return "high"
            if val <= 0.95:
                return "xhigh"
            return "max"
        except ValueError:
            pass
        if s in ("minimal", "low", "medium", "high", "xhigh", "max"):
            return s
        return "medium"

    fixed_disabled = str(reasoning_effort).lower() in ("none", "false") or (
        to_api_reasoning(reasoning_effort) == "none"
    )
    display_dynamic_low: Any = 0.25 if is_inkling else "low"
    display_dynamic_medium: Any = 0.5 if is_inkling else "medium"

    def _get_extra_body(base_extra: dict) -> dict:
        base_extra["litellm_params"] = {"max_tokens": 1048576}
        return base_extra

    # Dynamic tiers matching lg_agent logic
    llm_low = ChatOpenAI(
        model=base_model, base_url=base_url, api_key=api_key,
        timeout=300, max_retries=5, max_tokens=16384,
        extra_body=_get_extra_body({"reasoning_effort": "low"} if is_inkling else {"enable_thinking": True, "reasoning_effort": "low"}),
    )
    llm_medium = ChatOpenAI(
        model=base_model, base_url=base_url, api_key=api_key,
        timeout=300, max_retries=5, max_tokens=16384,
        extra_body=_get_extra_body({"reasoning_effort": "medium"} if is_inkling else {"enable_thinking": True, "reasoning_effort": "medium"}),
    )
    llm_no_think = ChatOpenAI(
        model=base_model, base_url=base_url, api_key=api_key,
        timeout=300, max_retries=5, max_tokens=16384,
        extra_body=_get_extra_body({"reasoning_effort": "none"} if is_inkling else {"enable_thinking": False}),
    )

    # Dedicated worker client when using a fixed effort level
    if is_inkling:
        worker_extra = {"reasoning_effort": to_api_reasoning(reasoning_effort)}
    elif fixed_disabled:
        worker_extra = {"enable_thinking": False}
    else:
        worker_extra = {"enable_thinking": True, "reasoning_effort": to_api_reasoning(reasoning_effort)}

    llm_fixed_worker = ChatOpenAI(
        model=base_model, base_url=base_url, api_key=api_key,
        timeout=300, max_retries=5, max_tokens=16384, extra_body=_get_extra_body(worker_extra),
    )
    llm_supervisor = ChatOpenAI(
        model=base_model, base_url=base_url, api_key=api_key,
        timeout=180, max_retries=5, max_tokens=4096,
        extra_body=_get_extra_body({"reasoning_effort": "none"} if is_inkling else {"enable_thinking": False})
    )

    def create_agent_node(agent_name: str, tools: list, system_prompt: str):
        async def node(state: GraphState):
            current_effort = state.get("reasoning_effort", reasoning_effort)
            enable_thinking = state.get("enable_thinking", True)

            if agent_name == "Supervisor":
                active_client = llm_supervisor
            elif not is_inkling and (not enable_thinking or to_api_reasoning(current_effort) == "none"):
                active_client = llm_no_think
            elif is_dynamic:
                if agent_name == "Coder" and (str(current_effort).lower() in ("medium", "5", "5.0", "0.5") or current_effort in (5, 5.0, 0.5)):
                    active_client = llm_medium
                else:
                    active_client = llm_low
            else:
                active_client = llm_fixed_worker

            bound_llm = active_client.bind_tools(tools)
            messages = state.get("messages", [])
            task_instr = state.get("task_instruction") or (messages[0].content if messages and isinstance(messages[0], HumanMessage) else "")
            ws_insp = state.get("workspace_inspection", "")

            context_header = []
            if task_instr:
                context_header.append(f"=== ORIGINAL TASK INSTRUCTION ===\n{task_instr}")
            if ws_insp:
                context_header.append(f"=== LATEST WORKSPACE RECONNAISSANCE ===\n{ws_insp}")
            full_system_prompt = system_prompt + ("\n\n" + "\n\n".join(context_header) if context_header else "")
            sys_msg = SystemMessage(content=full_system_prompt)
            effective_messages = prune_messages(filter_agent_messages(agent_name, messages), max_recent=28)
            start_t = time.time()
            response = await bound_llm.ainvoke([sys_msg] + effective_messages)
            duration = time.time() - start_t
            response.name = agent_name

            in_tokens = getattr(response, "usage_metadata", {}).get("input_tokens", 0)
            out_tokens = getattr(response, "usage_metadata", {}).get("output_tokens", 0)
            output_details = getattr(response, "usage_metadata", {}).get("output_token_details", {}) or {}
            think_tokens = output_details.get("reasoning", 0) or 0
            if not think_tokens:
                resp_meta = getattr(response, "response_metadata", {}) or {}
                usage_meta = resp_meta.get("token_usage", {}) or {}
                think_tokens = (
                    (usage_meta.get("completion_tokens_details") or {}).get("reasoning_tokens", 0)
                    or 0
                )
            response.additional_kwargs = {
                "role": agent_name, "duration_sec": duration,
                "input_tokens": in_tokens, "output_tokens": out_tokens,
                "thinking_tokens": think_tokens,
            }
            return {
                "messages": [response], "sender": agent_name, "next_agent": "",
                "finished": False, "input_tokens": in_tokens, "output_tokens": out_tokens,
                "thinking_tokens": think_tokens,
                "tokens_by_agent": {agent_name: in_tokens + out_tokens},
                "reasoning_effort": (
                    display_dynamic_low if (is_dynamic and str(current_effort).lower() == "dynamic")
                    else current_effort
                ),
                "enable_thinking": enable_thinking,
            }
        return node

    async def tester_chain_node(state: GraphState):
        start_t = time.time()
        cmd = "pytest 2>&1 || make test 2>&1"
        exec_res = await environment.exec(command=cmd, timeout_sec=command_timeout_sec)
        stdout = sanitize_output(exec_res.stdout or "")
        report_content = f"### Tester Execution Report\n**Command:** `{cmd}`\n**Exit:** `{exec_res.return_code}`\n\n```text\n{stdout}\n```"
        report_msg = HumanMessage(content=report_content, name="Tester")
        report_msg.additional_kwargs = {"role": "Tester", "duration_sec": time.time() - start_t, "input_tokens": 0, "output_tokens": 0}
        return {"messages": [report_msg], "sender": "Tester", "next_agent": "Supervisor", "finished": False, "input_tokens": 0, "output_tokens": 0}

    async def execute_tools(state: GraphState):
        last_message = state["messages"][-1]
        enable_thinking = state.get("enable_thinking", True)
        current_effort = state.get("reasoning_effort", reasoning_effort)
        next_effort = (
            display_dynamic_low if (is_dynamic and str(current_effort).lower() == "dynamic")
            else current_effort
        )

        if not hasattr(last_message, "tool_calls") or not last_message.tool_calls:
            nudge_msg = HumanMessage(content="You must call a tool.", additional_kwargs={"role": "System", "duration_sec": 0.0, "input_tokens": 0, "output_tokens": 0})
            return {
                "messages": [nudge_msg], "input_tokens": 0, "output_tokens": 0,
                "enable_thinking": enable_thinking, "reasoning_effort": next_effort,
            }

        new_messages = []
        finished = state.get("finished", False)
        task_success = state.get("task_success", True)
        next_agent = ""
        current_sender = state.get("sender", "")

        for tool_call in last_message.tool_calls:
            t0 = time.time()
            t_name = tool_call["name"]
            t_args = tool_call.get("args", {})
            call_id = tool_call["id"]

            if t_name == "FinishTask":
                finished = True
                task_success = bool(t_args.get("success", True))
                out_str = f"Task finished recorded (success={task_success})."
            elif t_name == "Delegate":
                next_agent = "Coder"
                instr = t_args.get("instructions", "")
                is_deep = bool(t_args.get("deep_reasoning"))
                if is_dynamic:
                    next_effort = "none" if not enable_thinking else (display_dynamic_medium if is_deep else display_dynamic_low)
                else:
                    next_effort = "none" if not enable_thinking else reasoning_effort

                new_messages.append(ToolMessage(content="Delegated to Coder.", tool_call_id=call_id, name=t_name))
                deleg_msg = HumanMessage(content=f"Message from Supervisor to Coder:\n{instr}", additional_kwargs={"role": "Supervisor", "duration_sec": 0.0, "input_tokens": 0, "output_tokens": 0})
                new_messages.append(deleg_msg)
                continue
            elif t_name == "ReportBack":
                next_agent = "Supervisor"
                res_txt = t_args.get("result", "")
                new_messages.append(ToolMessage(content=f"Reported back: {res_txt}", tool_call_id=call_id, name=t_name))
                rep_msg = HumanMessage(content=f"Report from {current_sender} to Supervisor:\n{res_txt}", additional_kwargs={"role": current_sender, "duration_sec": 0.0, "input_tokens": 0, "output_tokens": 0})
                new_messages.append(rep_msg)
                continue
            elif t_name in TOOL_HANDLERS:
                handler = TOOL_HANDLERS[t_name]
                try:
                    out_str, _ = await handler(
                        t_args,
                        env=environment,
                        timeout=command_timeout_sec,
                        sender=current_sender,
                    )
                except Exception as exc:
                    out_str = f"Tool execution failed: {exc}"
            else:
                out_str = f"Unknown tool: {t_name}"

            t_msg = ToolMessage(content=out_str, tool_call_id=call_id, name=t_name)
            t_msg.additional_kwargs = {"role": f"Tool ({t_name})", "duration_sec": time.time() - t0, "input_tokens": 0, "output_tokens": 0}
            new_messages.append(t_msg)

        return {
            "messages": new_messages, "finished": finished, "task_success": task_success,
            "next_agent": next_agent or state.get("next_agent", ""), "input_tokens": 0, "output_tokens": 0,
            "enable_thinking": enable_thinking, "reasoning_effort": next_effort,
        }

    def router(state: GraphState):
        if state.get("finished", False):
            return END
        last_msg = state["messages"][-1]
        if isinstance(last_msg, AIMessage):
            return "tools"
        next_a = state.get("next_agent")
        if next_a in ("Supervisor", "Coder", "Tester"):
            return next_a
        return state.get("sender", "Supervisor")

    workflow = StateGraph(GraphState)
    workflow.add_node("Supervisor", create_agent_node("Supervisor", [Delegate, FinishTask, InspectWorkspace, ReadFile, PreviewFiles, SearchCode, ListDirectory, ListLanguages, SearchPackages, ExplorePythonModule], SUPERVISOR_PROMPT))
    workflow.add_node("Coder", create_agent_node("Coder", [InspectWorkspace, ReadFile, PreviewFiles, SearchCode, ListDirectory, ListLanguages, SearchPackages, ExplorePythonModule, WriteFile, EditFileLines, PatchFile, ReplaceInFile, DownloadFile, ExecuteCommand, RunBackgroundProcess, WaitForProcess, RunPython, InstallPackages, ReportBack], CODER_PROMPT))
    workflow.add_node("Tester", tester_chain_node)
    workflow.add_node("tools", execute_tools)

    for node in ["Supervisor", "Coder"]:
        workflow.add_conditional_edges(node, router, {"tools": "tools", "Supervisor": "Supervisor", "Coder": "Coder", "Tester": "Tester", END: END})
    workflow.add_edge("Tester", "Supervisor")
    workflow.add_conditional_edges("tools", router, {"Supervisor": "Supervisor", "Coder": "Coder", "Tester": "Tester", END: END})

    workflow.set_entry_point("Supervisor")
    return workflow.compile()