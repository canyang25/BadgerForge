import operator
import os
import re
import shlex
import time
from typing import Annotated, Sequence, TypedDict, Any, Literal

from langchain_core.messages import BaseMessage, HumanMessage, AIMessage, SystemMessage, ToolMessage
from langchain_openai import ChatOpenAI
from langgraph.graph import StateGraph, END
from pydantic import BaseModel, Field

# Define State
class GraphState(TypedDict):
    messages: Annotated[Sequence[BaseMessage], operator.add]
    sender: str
    next_agent: str
    finished: bool
    task_success: bool
    input_tokens: Annotated[int, operator.add]
    output_tokens: Annotated[int, operator.add]
    action_taken: bool
    worker_turn_budget: int

def create_agent_graph(environment: Any, command_timeout_sec: int = 120, model_name: str | None = None):
    base_model = model_name or "qwen3.8-27b"
    base_url = "https://llm-gw01.doit.wisc.edu/v1"
    api_key = os.environ.get("OPENAI_API_KEY", "dummy")

    llm_low = ChatOpenAI(
        model=base_model,
        base_url=base_url,
        api_key=api_key,
        timeout=300,
        max_retries=5,
        max_tokens=16384,
        reasoning_effort="low",
        extra_body={"reasoning_effort": "low"},
    )
    llm_medium = ChatOpenAI(
        model=base_model,
        base_url=base_url,
        api_key=api_key,
        timeout=300,
        max_retries=5,
        max_tokens=16384,
        reasoning_effort="medium",
        extra_body={"reasoning_effort": "medium"},
    )
    llm_high = ChatOpenAI(
        model=base_model,
        base_url=base_url,
        api_key=api_key,
        timeout=300,
        max_retries=5,
        max_tokens=16384,
        reasoning_effort="medium",
        extra_body={"reasoning_effort": "medium"},
    )
    
    # Common execution tools
    class ExecuteCommand(BaseModel):
        """Execute a bash command in the terminal."""
        command: str = Field(description="The bash command to execute.", alias="cmd")

    class ReadFile(BaseModel):
        """Read the contents of a file."""
        filepath: str = Field(description="The absolute path to the file to read.", alias="path")
        offset: int | None = Field(default=None, description="Optional 1-based start line number.")
        limit: int | None = Field(default=None, description="Optional maximum number of lines to read.")

    class WriteFile(BaseModel):
        """Write content to a file, overwriting it entirely."""
        filepath: str = Field(description="The absolute path to the file to write.", alias="path")
        content: str = Field(description="The complete content to write to the file.", alias="text")

    class EditFileLines(BaseModel):
        """Replace a specific range of lines in a file. Lines are 1-indexed (inclusive on both ends)."""
        filepath: str = Field(description="The absolute path to the file to modify.", alias="path")
        start_line: int = Field(description="The 1-based start line number to replace.")
        end_line: int = Field(description="The 1-based end line number to replace.")
        new_content: str = Field(description="The new content to insert in place of the specified lines.")

    class ReplaceInFile(BaseModel):
        """Replace an exact unique substring in a file with new content."""
        filepath: str = Field(description="The absolute path to the file to modify.", alias="path")
        old_text: str = Field(description="The exact text to find and replace.")
        new_text: str = Field(description="The new text to replace old_text with.")

    class DownloadFile(BaseModel):
        """Download a file from a URL with automatic user-agent headers, HTTP status verification, and content-type/size sanity checks."""
        url: str = Field(description="The URL to download from.")
        filepath: str = Field(description="The absolute destination path to save the file.", alias="path")
        min_bytes: int = Field(default=512, description="Minimum expected size in bytes. Rejects if downloaded file is smaller (e.g., error page).")
        expected_type: str | None = Field(default="binary", description="Expected type substring (e.g., 'binary', 'archive', 'gzip', 'tar', 'zip', 'html'). Rejects if server returns text/html when expecting binary/archive.")

    class InspectWorkspace(BaseModel):
        """Inspect the workspace directory structure, file sizes, repo status, package configurations, and runtime environment in a single call."""
        directory: str = Field(default="/app", description="The root directory to inspect (defaults to '/app').")
        max_depth: int = Field(default=3, description="Maximum directory traversal depth.")
        max_files: int = Field(default=80, description="Maximum number of files to list.")

    # Multi-agent coordination tools
    class FinishTask(BaseModel):
        """Call this tool when the overall task is completely finished or determined to be impossible."""
        success: bool = Field(default=True, description="True if the task succeeded, False if it failed or the environment is broken.")
        reason: str = Field(description="Why the task is finished or why it failed.")

    class Delegate(BaseModel):
        """Delegate a sub-task to a specialized worker."""
        worker: Literal["Researcher", "Coder", "MediumCoder", "ExpertCoder", "Tester"] = Field(
            description="The worker to delegate to. Follow escalation & de-escalation: Coder (initial implementation/minor fixes) -> MediumCoder (debugging/first failure) -> ExpertCoder (persistent/complex failure). De-escalate back to MediumCoder or Coder when test results improve."
        )
        instructions: str = Field(description="Detailed instructions for the worker.")
        turn_budget: int | None = Field(
            default=None,
            description="Turn limit (10 or 20) before the worker should wrap up and report back. Use 10 for quick research, inspections, single scripts, or simple fixes. Use 20 for complex compilation, multi-package installations, or iterative debugging."
        )

    class ReportBack(BaseModel):
        """Report the results of your sub-task back to the supervisor."""
        result: str = Field(description="Summary of what you did and the outcome.")

    class TestRunPlan(BaseModel):
        """Structured plan containing test code and execution command."""
        test_script_code: str | None = Field(
            default=None,
            description="If no existing test suite exists, provide complete verification script code with assertions. This will be written to a temporary test runner and executed."
        )
        test_script_filename: str = Field(
            default="/tmp/__verify_test_runner.sh",
            description="Path for the temporary test script (e.g., /tmp/__verify_test_runner.py or /tmp/__verify_test_runner.sh)."
        )
        command: str = Field(
            default="",
            description="The shell command to execute the tests in the workspace."
        )

    def sanitize_output(output: str) -> str:
        output = re.sub(r'>>>> Executing external compose provider.*?<<<<\r?\n?', '', output)
        output = output.replace('\x1b[4m', '').replace('\x1b[0m', '') 
        if len(output) > 4000:
            output = output[:2000] + "\n\n... [OUTPUT TRUNCATED] ...\n\n" + output[-2000:]
        return output.strip()

    def prune_messages(messages: Sequence[BaseMessage], max_recent: int = 35) -> list[BaseMessage]:
        """Keep initial task instruction and safe recent history without orphaned ToolMessages."""
        if len(messages) <= max_recent + 2:
            return list(messages)
        first_msg = messages[0]
        recent = list(messages[-max_recent:])
        # Never start the recent window on an orphaned ToolMessage (causes gateway HTTP 400)
        while recent and isinstance(recent[0], ToolMessage):
            recent.pop(0)
        return [first_msg] + recent

    def create_agent_node(agent_name: str, tools: list, system_prompt: str, model_client: ChatOpenAI | None = None):
        active_llm = model_client or llm_low
        bound_llm = active_llm.bind_tools(tools)
        async def node(state: GraphState):
            sys_msg = SystemMessage(content=system_prompt)
            messages = state.get("messages", [])
            effective_messages = prune_messages(messages, max_recent=35)
            
            start_t = time.time()
            response = await bound_llm.ainvoke([sys_msg] + effective_messages)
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

            has_tool_calls = hasattr(response, "tool_calls") and bool(response.tool_calls)
            return {
                "messages": [response],
                "sender": agent_name,
                "next_agent": "",
                "finished": False,
                "input_tokens": in_tokens,
                "output_tokens": out_tokens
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
            "You are a specialized test engineer verifying code in the workspace container.\n"
            f"Original task requirement:\n{task_instruction}\n\n"
            f"Supervisor instructions for testing:\n{instructions}\n\n"
            "Instructions:\n"
            "1. If an existing test suite or CLI verification command exists (e.g., pytest, cargo test, make test, openssl verify, service checks, CLI binary checks), prioritize running it directly.\n"
            "2. For compiled languages (C, C++, Rust, Go), include any required compilation step in `command` (e.g., `gcc -O3 -o /tmp/runner /tmp/__verify_test_runner.c && /tmp/runner`).\n"
            "3. If testing a script or library without tests, provide complete verification script code in `test_script_code`. Do NOT use bash heredocs (`<< 'EOF'`) inside `command`; the system will automatically decode and write `test_script_code` to `test_script_filename`.\n"
            "4. For non-Python tasks (shell, OpenSSL, C, daemons), use native shell commands or standalone scripts without forcing Python installation.\n"
            "5. Ensure the `command` accurately executes the test suite or custom test script.\n"
            "6. STRICTLY verify that the output perfectly matches the requested format. Add strict assertions to your test script to fail if extra data or incorrect formatting is present."
        )
        plan_model = llm_medium.with_structured_output(TestRunPlan)
        try:
            plan: TestRunPlan = await plan_model.ainvoke([
                SystemMessage(content=plan_prompt),
                HumanMessage(content=instructions),
            ])
            target_file = plan.test_script_filename or "/tmp/__verify_test_runner.sh"
            script_code = plan.test_script_code
            if plan.command and plan.command.strip():
                cmd = plan.command.strip()
            elif target_file.endswith(".py"):
                cmd = f"python3 {target_file}"
            elif target_file.endswith(".sh"):
                cmd = f"bash {target_file}"
            else:
                cmd = f"{target_file}"
        except Exception:
            target_file = "/tmp/__verify_test_runner.sh"
            # Generic fallback: execute instructions if simple command, else check test targets
            cmd = "pytest 2>/dev/null || make test 2>/dev/null || cargo test 2>/dev/null || true"
            script_code = None

        stdout = ""
        stderr = ""
        return_code = 1
        try:
            if script_code:
                import base64
                encoded = base64.b64encode(script_code.encode("utf-8")).decode("utf-8")
                write_cmd = f"mkdir -p $(dirname '{target_file}') && echo '{encoded}' | base64 -d > '{target_file}' && chmod +x '{target_file}'"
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
                    await environment.exec(command=f"rm -f '{target_file}'", timeout_sec=15)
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
            eval_resp = await llm_medium.ainvoke([
                SystemMessage(content="You are the Tester reporting factual test results back to the Supervisor."),
                HumanMessage(content=eval_prompt),
            ])
            summary_content = eval_resp.content
            in_tokens = getattr(eval_resp, "usage_metadata", {}).get("input_tokens", 0)
            out_tokens = getattr(eval_resp, "usage_metadata", {}).get("output_tokens", 0)
        except Exception as e:
            summary_content = f"Execution completed with exit code {return_code}. Error evaluating summary: {e}"
            in_tokens = 0
            out_tokens = 0

        report_content = (
            f"### Tester Execution Report\n"
            f"**Command executed:** `{cmd}`\n"
            f"**Exit code:** `{return_code}`\n\n"
            f"**Result Summary:**\n{summary_content}"
        )
        report_msg = AIMessage(content=report_content, name="Tester")
        report_msg.additional_kwargs = {
            "role": "Tester",
            "duration_sec": time.time() - start_t,
            "input_tokens": in_tokens,
            "output_tokens": out_tokens,
        }
        return {
            "messages": [report_msg],
            "sender": "Tester",
            "next_agent": "Supervisor",
            "finished": False,
            "input_tokens": in_tokens,
            "output_tokens": out_tokens,
        }

    async def execute_tools(state: GraphState):
        messages = state["messages"]
        last_message = messages[-1]
        
        # Count consecutive no-tool turns to break reasoning loops
        if not hasattr(last_message, "tool_calls") or not last_message.tool_calls:
            consecutive_no_tools = 0
            for m in reversed(messages):
                if isinstance(m, AIMessage) and (not hasattr(m, "tool_calls") or not m.tool_calls):
                    consecutive_no_tools += 1
                elif isinstance(m, ToolMessage):
                    break
            if consecutive_no_tools >= 2:
                force_content = "SYSTEM OVERRIDE: You are trapped in an internal reasoning loop without calling tools. STOP thinking and immediately emit a tool call. Keep your response under 2 sentences and invoke a tool now."
                return {
                    "messages": [HumanMessage(content=force_content, additional_kwargs={"role": "System", "duration_sec": 0.0, "input_tokens": 0, "output_tokens": 0})],
                    "input_tokens": 0, "output_tokens": 0
                }
            # No tool call, nudge the model
            nudge_msg = HumanMessage(
                content="You must call a tool. If you are a worker, call ReportBack when done. If you are the Supervisor, Delegate or FinishTask.",
                additional_kwargs={"role": "System", "duration_sec": 0.0, "input_tokens": 0, "output_tokens": 0}
            )
            return {
                "messages": [nudge_msg],
                "input_tokens": 0, "output_tokens": 0
            }

        new_messages = []
        finished = state.get("finished", False)
        task_success = state.get("task_success", True)
        next_agent = ""
        next_action_taken = state.get("action_taken", False)
        next_worker_turn_budget = state.get("worker_turn_budget", 20)
        delegated_this_turn = False
        
        for tool_call in last_message.tool_calls:
            t0 = time.time()
            tool_name = tool_call["name"]
            tool_args = tool_call.get("args", {})
            tool_call_id = tool_call["id"]
            
            output_str = ""
            try:
                current_sender = state.get("sender", "")
                if tool_name == "InspectWorkspace":
                    target_dir = tool_args.get("directory", "/app")
                    depth = int(tool_args.get("max_depth", 3))
                    max_files = int(tool_args.get("max_files", 80))
                    q_dir = shlex.quote(target_dir)

                    script = f"""
echo "=== OS & ARCHITECTURE ==="
uname -s -m 2>/dev/null
if [ -f /etc/os-release ]; then
    grep -E '^(PRETTY_NAME|ID|VERSION_ID)=' /etc/os-release 2>/dev/null
fi

echo "\n=== AVAILABLE RUNTIMES & TOOLS ==="
for tool in python3 python gcc g++ make cmake git cargo rustc go R Rscript javac java node npm curl wget; do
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
                    res = await environment.exec(command=script, timeout_sec=command_timeout_sec)
                    output_str = sanitize_output(res.stdout or res.stderr or "Inspection completed with no output.")
                    next_action_taken = True

                elif tool_name == "ExecuteCommand":
                    command = tool_args.get("command") or tool_args.get("cmd", "")

                    # Hard safety filter: Researcher is strictly read-only
                    if current_sender == "Researcher":
                        is_version_or_help = bool(re.search(r"\b(--version|-v|-V|--help|-h)\b", command))
                        if is_version_or_help and not re.search(r"\b(install|remove|purge|build|make\s+[a-z]|gcc\s+-[a-zA-Z0-9])\b", command):
                            pass
                        unsafe_patterns = [
                            r"\b(apt|apt-get|dpkg)\s+(install|remove|purge|upgrade)",
                            r"\b(pip|pip3)\s+install",
                            r"\b(npm|yarn)\s+install",
                            r"\b(cargo)\s+(install|build)",
                            r"\b(make|cmake|ninja|gcc|g\+\+|clang|clang\+\+)\b",
                            r"\b(sed\s+-i|rm\s+|rmdir|touch|mkdir|mv\s+)",
                            r"\bsqlite3\b(?!\s.*-(readonly|version))\b",
                            r"\b(kill|pkill)\b",
                            r"\bgit\s+(clone|checkout|commit|merge|rebase|pull|push)\b",
                        ]
                        is_unsafe = any(re.search(p, command, re.IGNORECASE) for p in unsafe_patterns)
                        if is_unsafe:
                            output_str = (
                                "Command rejected by safety policy: Researcher is strictly READ-ONLY. "
                                "You cannot run package managers, builds, compilers, file modification tools, or destructive operations. "
                                "Please use `InspectWorkspace` or `ReadFile`, or call `ReportBack` so the Supervisor can delegate to a Coder."
                            )
                    if not output_str:
                        result = await environment.exec(command=command, timeout_sec=command_timeout_sec)
                        stdout = sanitize_output(result.stdout or "")
                        stderr = sanitize_output(result.stderr or "")
                        next_action_taken = True
                        output_str = f"Exit code: {result.return_code}\nStdout:\n{stdout}\nStderr:\n{stderr}"
                    
                elif tool_name == "ReadFile":
                    filepath = tool_args.get("filepath") or tool_args.get("path") or tool_args.get("file_path", "")
                    offset = tool_args.get("offset")
                    limit = tool_args.get("limit")
                    if offset is not None and limit is not None:
                        start = int(offset)
                        end = start + int(limit) - 1
                        read_cmd = f"sed -n '{start},{end}p' '{filepath}'"
                    else:
                        read_cmd = f"cat '{filepath}'"
                    result = await environment.exec(command=read_cmd, timeout_sec=15)
                    stdout = sanitize_output(result.stdout or "")
                    stderr = sanitize_output(result.stderr or "")
                    if result.return_code == 0:
                        output_str = f"Exit code: 0\nFile {filepath} contents:\n{stdout}"
                    else:
                        output_str = f"Failed to read {filepath}. Exit code: {result.return_code}\nStdout:\n{stdout}\nStderr:\n{stderr}"
                        
                elif tool_name == "WriteFile":
                    filepath = tool_args.get("filepath") or tool_args.get("path") or tool_args.get("file_path", "")
                    content = tool_args.get("content") if "content" in tool_args else tool_args.get("text", "")
                    import base64
                    encoded = base64.b64encode(content.encode('utf-8')).decode('utf-8')
                    command = f"mkdir -p \"$(dirname '{filepath}')\" && echo '{encoded}' | base64 -d > '{filepath}'"
                    result = await environment.exec(command=command, timeout_sec=15)
                    next_action_taken = True
                    stdout = sanitize_output(result.stdout or "")
                    stderr = sanitize_output(result.stderr or "")
                    if result.return_code == 0:
                        output_str = f"Exit code: 0\nSuccessfully wrote to {filepath}"
                    else:
                        output_str = f"Failed to write to {filepath}. Exit code: {result.return_code}\nStdout:\n{stdout}\nStderr:\n{stderr}"
                        
                elif tool_name == "EditFileLines":
                    filepath = tool_args.get("filepath") or tool_args.get("path") or tool_args.get("file_path", "")
                    start_line = int(tool_args.get("start_line", 0))
                    end_line = int(tool_args.get("end_line", 0))
                    new_content = tool_args.get("new_content", "")
                    
                    read_res = await environment.exec(command=f"base64 '{filepath}'", timeout_sec=15)
                    if read_res.return_code != 0:
                        output_str = f"Failed to read {filepath} for editing. Stderr: {read_res.stderr}"
                    else:
                        b64_out = re.sub(r'>>>> Executing external compose provider.*?<<<<\r?\n?', '', read_res.stdout or "")
                        b64_out = b64_out.replace('\x1b[4m', '').replace('\x1b[0m', '').strip()
                        import base64
                        try:
                            raw_content = base64.b64decode(b64_out).decode('utf-8')
                            lines = raw_content.split('\n')
                            if start_line < 1 or end_line > len(lines) or start_line > end_line:
                                output_str = f"Error: Invalid line range {start_line}-{end_line}. File has {len(lines)} lines."
                            else:
                                new_lines = new_content.split('\n')
                                lines[start_line-1:end_line] = new_lines
                                updated_content = '\n'.join(lines)
                                encoded = base64.b64encode(updated_content.encode('utf-8')).decode('utf-8')
                                write_cmd = f"mkdir -p \"$(dirname '{filepath}')\" && echo '{encoded}' | base64 -d > '{filepath}'"
                                res = await environment.exec(command=write_cmd, timeout_sec=15)
                                if res.return_code == 0:
                                    next_action_taken = True
                                    output_str = f"Successfully updated lines {start_line}-{end_line} in {filepath}"
                                else:
                                    output_str = f"Failed to write updated content to {filepath}: {res.stderr}"
                        except Exception as e:
                            output_str = f"Error decoding or editing file {filepath}: {e}"
                        
                elif tool_name == "ReplaceInFile":
                    filepath = tool_args.get("filepath") or tool_args.get("path") or tool_args.get("file_path", "")
                    old_text = tool_args.get("old_text") if "old_text" in tool_args else tool_args.get("old_str", tool_args.get("target", ""))
                    new_text = tool_args.get("new_text") if "new_text" in tool_args else tool_args.get("new_str", tool_args.get("replacement", ""))
                    read_res = await environment.exec(command=f"base64 '{filepath}'", timeout_sec=15)
                    if read_res.return_code != 0:
                        output_str = f"Failed to read {filepath} for replacement. Stderr: {read_res.stderr}"
                    else:
                        b64_out = re.sub(r'>>>> Executing external compose provider.*?<<<<\r?\n?', '', read_res.stdout or "")
                        b64_out = b64_out.replace('\x1b[4m', '').replace('\x1b[0m', '').strip()
                        import base64
                        try:
                            raw_content = base64.b64decode(b64_out).decode('utf-8')
                            match_count = raw_content.count(old_text)
                            if match_count == 0:
                                output_str = f"Error: old_text not found in {filepath}. Please verify the EXACT text including spaces and newlines. Alternatively, use WriteFile to rewrite the whole file, or ExecuteCommand with sed/awk."
                            elif match_count > 1:
                                output_str = f"Error: old_text matches {match_count} locations in {filepath}. Please include more surrounding context to make the match unique."
                            else:
                                updated_content = raw_content.replace(old_text, new_text, 1)
                                encoded = base64.b64encode(updated_content.encode('utf-8')).decode('utf-8')
                                write_cmd = f"mkdir -p \"$(dirname '{filepath}')\" && echo '{encoded}' | base64 -d > '{filepath}'"
                                res = await environment.exec(command=write_cmd, timeout_sec=15)
                                if res.return_code == 0:
                                    next_action_taken = True
                                    output_str = f"Successfully updated {filepath}"
                                else:
                                    output_str = f"Failed to write updated content to {filepath}: {res.stderr}"
                        except Exception as e:
                            output_str = f"Error decoding file {filepath}: {e}"

                elif tool_name == "DownloadFile":
                    url = tool_args.get("url", "").strip()
                    filepath = tool_args.get("filepath") or tool_args.get("path") or tool_args.get("dest_path", "")
                    min_bytes = int(tool_args.get("min_bytes", 512))
                    expected_type = str(tool_args.get("expected_type") or "binary")

                    if not url or not filepath:
                        output_str = "Error: Both 'url' and 'filepath' (or 'path') are required."
                    else:
                        if "web.archive.org/web/" in url and not re.search(r'/web/\d+[a-z_]{2,3}_/', url):
                            url = re.sub(r'(/web/\d+)(/)', r'\1id_\2', url)

                        q_url = shlex.quote(url)
                        q_path = shlex.quote(filepath)
                        ua = shlex.quote("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36")

                        dl_cmd = (
                            f"mkdir -p $(dirname {q_path}) && "
                            f"if command -v curl >/dev/null 2>&1; then "
                            f"OUT=$(curl -sSL -A {ua} -w '\\nHTTP_CODE:%{{http_code}}\\nCONTENT_TYPE:%{{content_type}}\\n' -o {q_path} {q_url}) && "
                            f"CODE=$(echo \"$OUT\" | grep '^HTTP_CODE:' | cut -d: -f2) && "
                            f"CTYPE=$(echo \"$OUT\" | grep '^CONTENT_TYPE:' | cut -d: -f2); "
                            f"elif command -v wget >/dev/null 2>&1; then "
                            f"wget -q -U {ua} --server-response -O {q_path} {q_url} 2>/tmp/__wget_dl.log; "
                            f"CODE=$(grep 'HTTP/' /tmp/__wget_dl.log 2>/dev/null | tail -1 | awk '{{print $2}}'); "
                            f"CTYPE=$(grep -i 'Content-Type:' /tmp/__wget_dl.log 2>/dev/null | tail -1 | cut -d: -f2 | xargs); "
                            f"rm -f /tmp/__wget_dl.log; "
                            f"else echo 'NO_TOOL'; exit 127; fi; "
                            f"if [ ! -f {q_path} ]; then echo 'FILE_MISSING'; exit 1; fi; "
                            f"SIZE=$(wc -c < {q_path} | tr -d ' '); "
                            f"HEAD_BYTES=$(head -c 250 {q_path} | tr -d '\\000'); "
                            f"echo \"STATUS:$CODE\"; echo \"CTYPE:$CTYPE\"; echo \"SIZE:$SIZE\"; echo \"PREVIEW:$HEAD_BYTES\""
                        )
                        result = await environment.exec(command=dl_cmd, timeout_sec=command_timeout_sec)
                        stdout = result.stdout or ""
                        if result.return_code == 127 and "NO_TOOL" in stdout:
                            output_str = "Error: Neither curl nor wget is available in the container environment."
                        elif result.return_code != 0 and "FILE_MISSING" in stdout:
                            output_str = f"Download failed: URL '{url}' could not be fetched."
                        else:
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
                                output_str = f"Download Failed (HTTP {status_code}): Server returned error status {status_code}. Content-Type was '{ctype}'. File size: {size_bytes} bytes.\nPreview: {preview[:150]}\nHint: Endpoint is failing or blocked by Cloudflare. Do NOT retry this exact URL; check Debian snapshots, GitHub mirrors, or raw Wayback URLs."
                            elif is_html and expected_type and expected_type.lower() not in ("html", "text"):
                                output_str = f"Download Rejected (Anti-Bot/HTML Challenge): Server returned HTML instead of expected binary '{expected_type}' (Size: {size_bytes} bytes, Content-Type: '{ctype}').\nPreview: {preview[:150]}\nHint: Download endpoint is blocked by a bot challenge or dead redirect. Do NOT pass this file to tar/gcc."
                            elif min_bytes > 0 and size_bytes < min_bytes:
                                output_str = f"Download Warning/Rejected: Downloaded file is only {size_bytes} bytes (expected at least {min_bytes} bytes).\nPreview: {preview[:150]}\nHint: File is abnormally small and likely contains an error/redirect response."
                            else:
                                next_action_taken = True
                                output_str = f"Successfully downloaded {size_bytes} bytes to {filepath} (HTTP {status_code}, Content-Type: '{ctype}')."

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
                        "researcher": "Researcher",
                        "coder": "Coder",
                        "mediumcoder": "MediumCoder",
                        "medium_coder": "MediumCoder",
                        "expertcoder": "ExpertCoder",
                        "expert_coder": "ExpertCoder",
                        "tester": "Tester",
                    }
                    worker = worker_map.get(raw_worker.strip().lower(), raw_worker.strip())
                    budget_arg = tool_args.get("turn_budget")
                    if budget_arg:
                        try:
                            b_val = int(budget_arg)
                            next_worker_turn_budget = 10 if b_val <= 14 else 20
                        except (ValueError, TypeError):
                            next_worker_turn_budget = 20 if worker in ("Coder", "MediumCoder", "ExpertCoder") else 10
                    else:
                        next_worker_turn_budget = 20 if worker in ("Coder", "MediumCoder", "ExpertCoder") else 10
                    if worker not in ["Researcher", "Coder", "MediumCoder", "ExpertCoder", "Tester"]:
                        output_str = f"Error: '{raw_worker}' is not a valid worker. You must delegate to one of: Researcher, Coder, MediumCoder, ExpertCoder, Tester."
                        new_messages.append(ToolMessage(content=output_str, tool_call_id=tool_call_id, name=tool_name))
                        continue

                    output_str = f"Successfully delegated task to {worker}."
                    next_action_taken = False # Reset for new worker
                    next_agent = worker
                    tool_dur = time.time() - t0
                    t_msg = ToolMessage(content=output_str, tool_call_id=tool_call_id, name=tool_name)
                    t_msg.additional_kwargs = {"role": f"Tool ({tool_name})", "duration_sec": tool_dur, "input_tokens": 0, "output_tokens": 0}
                    new_messages.append(t_msg)
                    deleg_msg = HumanMessage(
                        content=f"Message from Supervisor to {worker}:\n{instructions}\n\nYou MUST use your tools to perform this task. Do not just hallucinate results and report back without acting.",
                        additional_kwargs={"role": "Supervisor", "duration_sec": 0.0, "input_tokens": 0, "output_tokens": 0}
                    )
                    new_messages.append(deleg_msg)
                    continue
                    
                elif tool_name == "ReportBack":
                    result_str = tool_args.get("result", "")
                    sender = state.get("sender", "")
                    
                    # Check if an action was taken in a previous turn OR in this turn.
                    acted_in_this_batch = any(
                        m.name in ("WriteFile", "EditFileLines", "ReplaceInFile", "ExecuteCommand", "DownloadFile", "InspectWorkspace")
                        for m in new_messages if isinstance(m, ToolMessage)
                    )
                    has_acted = state.get("action_taken", False) or acted_in_this_batch
                    
                    if not has_acted and sender in ("Coder", "MediumCoder", "ExpertCoder"):
                        action_name = "WriteFile, EditFileLines, ReplaceInFile, or ExecuteCommand to implement/build code changes"
                        output_str = f"Action rejected: You have NOT executed any actions yet. You MUST call {action_name} before calling ReportBack."
                        next_agent = sender
                    else:
                        output_str = f"Reported back to Supervisor from {sender}. Result: {result_str}"
                        next_action_taken = False # Reset after successful report
                        next_agent = "Supervisor"
                    
                else:
                    output_str = f"Unknown tool: {tool_name}"
            except Exception as e:
                output_str = f"Error executing {tool_name}: {e}"
                
            tool_dur = time.time() - t0
            t_msg = ToolMessage(content=output_str, tool_call_id=tool_call_id, name=tool_name)
            t_msg.additional_kwargs = {"role": f"Tool ({tool_name})", "duration_sec": tool_dur, "input_tokens": 0, "output_tokens": 0}
            new_messages.append(t_msg)
            
        # Check for analysis paralysis (endless action loops without ReportBack/Delegate)
        if not finished and not next_agent:
            current_sender = state.get("sender", "")
            consecutive_agent_turns = 0
            for m in reversed(state["messages"]):
                if isinstance(m, AIMessage):
                    if getattr(m, "name", "") == current_sender or not getattr(m, "name", ""):
                        consecutive_agent_turns += 1
                    else:
                        break
                elif isinstance(m, HumanMessage) and "SYSTEM WARNING:" in str(m.content):
                    # Only reset the counter if the warning was for this agent, but let's just break
                    break
                elif isinstance(m, HumanMessage) and "Message from Supervisor" in str(m.content):
                    break
            
            if current_sender == "Supervisor":
                threshold = 5
            elif current_sender == "Researcher":
                threshold = 6
            else:
                threshold = state.get("worker_turn_budget", 20)

            if consecutive_agent_turns >= threshold:
                if current_sender == "Supervisor":
                    nudge_str = f"SYSTEM WARNING: You are trapped in a loop ({threshold}+ consecutive turns without delegating). IMMEDIATELY call Delegate or FinishTask."
                elif current_sender == "Researcher":
                    nudge_str = f"SYSTEM WARNING: You are trapped in an investigative loop ({threshold}+ consecutive turns). You are a Researcher and MUST NOT modify code, attempt builds, or loop endlessly. IMMEDIATELY call ReportBack to yield control back to the Supervisor."
                else:
                    nudge_str = f"SYSTEM WARNING: You are trapped in a loop ({threshold}+ consecutive turns). IMMEDIATELY take final action (WriteFile/EditFileLines/ReplaceInFile) or call ReportBack to yield control back to the Supervisor. DO NOT run any more exploratory commands."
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
        if next_a and next_a in ["Supervisor", "Researcher", "Coder", "MediumCoder", "ExpertCoder", "Tester"]:
            return next_a
        
        # Nudges and warnings go back to sender
        if isinstance(last_message, HumanMessage) and isinstance(last_message.content, str):
            if last_message.content.startswith("You must call a tool") or last_message.content.startswith("SYSTEM WARNING:"):
                return state.get("sender", "Supervisor")
            
        # Tool outputs route back to sender if no next_agent was assigned
        if isinstance(last_message, ToolMessage):
            return state.get("sender", "Supervisor")
            
        return "Supervisor"

    workflow = StateGraph(GraphState)
    
    supervisor_prompt = (
        "You are the Supervisor Agent managing a software engineering task in a headless container. "
        "You coordinate specialized worker agents: Researcher, Coder, MediumCoder, ExpertCoder, and Tester.\n\n"
        "Strict Workflow & Strategy:\n"
        "0. **CONCISE REASONING**: Never output long essays. Keep your message under 3 sentences and call a tool immediately.\n"
        "1. **PLAN & RECONNAISSANCE**: On your FIRST turn, briefly state your numbered plan. Then, delegate to Researcher to discover files, packages, and schemas BEFORE taking code actions. Do NOT ask Researcher to compile, build, or fix code; only ask Researcher to inspect and report findings.\n"
        "2. **SANITY-CHECK CORE TOOLS**: For tasks involving complex tools (e.g., QEMU), verify the tool actually runs (e.g., `timeout 3 qemu-system-x86_64 -display none -serial null`). If it crashes with an OS/architecture error (e.g., `rosetta error: Unimplemented syscall number 282`), DO NOT attempt to patch binaries, recompile libraries, or write LD_PRELOAD shims. Immediately call `FinishTask(success=False)`.\n"
        "3. **INITIAL RECONNAISSANCE**: Instruct the Researcher to call `InspectWorkspace` on its first turn to get the full filesystem hierarchy, dependencies, and environment status in a single operation.\n"
        "3. **ENVIRONMENT SETUP**: When installing system packages or downloading large datasets (e.g., via `apt-get`, `wget`, `curl`), NEVER run the command in the background using `&`. Always wait for them to finish synchronously to avoid lock deadlocks or endless sleep loops.\n"
        "4. **ONE-SHOT SCRIPTS**: For complex data tasks (e.g., DNA assembly, GCode parsing), NEVER write interactive analysis scripts that just print data to the terminal. Instead, write ONE comprehensive Python script that performs all parsing, alignments, and calculations, and writes the final requested output file directly. Do not use the terminal as a REPL.\n"
        "5. **STRATEGY SELECTION**: Based on reconnaissance, choose a strategy:\n"
        "   - For **setup/DevOps tasks**, create a linear shell command plan.\n"
        "   - For **complex code generation** (e.g., writing a large JSON, a complex algorithm from scratch), plan an **iterative development loop**. Delegate to a Coder to implement a small piece, then immediately delegate to the Tester to verify that piece. Repeat for each part of the implementation. Do not try to generate the entire complex file in one step.\n"
        "6. **GROUNDING & ENVIRONMENT**: Never assume file structures or installed tools. If a command (e.g., python3, gcc) is not found, remember on Debian/Ubuntu to run `apt-get update -qq` BEFORE `apt-get install -y <pkg>`.\n"
        "7. **DAEMONS & SERVERS**: When launching background services (e.g., pypi-server, qemu), ALWAYS redirect stdout/stderr: `nohup <cmd> > /tmp/daemon.log 2>&1 &` so the shell returns immediately.\n"
        "8. **IMPLEMENTATION & VERIFICATION LOOP**:\n"
        "   - **Delegate Implementation**: Delegate to Coder (or MediumCoder for complex tasks) following your chosen strategy. Choose `turn_budget=10` for quick fixes, single scripts, or standard tasks; choose `turn_budget=20` for complex builds, compilation from source, or iterative debugging.\n"
        "   - **Delegate Verification**: After EVERY code modification, ALWAYS delegate to Tester to verify the fix. Explicitly instruct the Tester to check that the requested output exactly matches expectations and to fail the test if there is extra data or an incorrect format.\n"
        "9. **HANDLING FAILURES**:\n"
        "   - **First failure**: Delegate error trace and fix instructions to MediumCoder.\n"
        "   - **Repeated failures**: Escalate to ExpertCoder with the full context.\n"
        "   - **De-escalation**: When test results improve, DE-ESCALATE back to MediumCoder or Coder.\n"
        "   - **Unresolvable Failures**: If you have attempted to fix a failing test more than 4 times without success, DO NOT keep retrying the same approach. Either propose a radically different solution or call `FinishTask` with a failure reason to avoid endless loops.\n"
        "10. **TIME LIMIT**: You are operating under a strict time limit. Do not let yourself or workers get trapped in endless loops of Python analysis scripts or command executions. Make decisions quickly.\n"
        "11. **NO FILE WRITING**: Do NOT write the final output or implementation files yourself. Always delegate file modifications and final output generation to a Coder.\n"
        "12. **FINISH**: Once all tests pass and the solution is fully verified, call FinishTask.\n"
        "Do NOT call FinishTask with success=True without verified test execution. If the environment is irreparably broken, call FinishTask with success=False."
    )
    
    researcher_prompt = (
        "You are the Researcher Agent. Your supervisor has delegated a task to you. "
        "Your FIRST action should almost always be to call `InspectWorkspace` to get the directory structure, file sizes, repo status, and dependency configs in a single operation. "
        "CRITICAL: Keep reasoning under 2 sentences. Always end your message with a tool call. Never emit long essays or analysis text.\n"
        "Use ReadFile to inspect specific configuration or code files identified by InspectWorkspace. "
        "CRITICAL: Do NOT use `sed`, `head`, or `tail` to read files line-by-line. ALWAYS use the `ReadFile` tool to read file contents, as it safely handles truncation and offsets for you.\n"
        "Do NOT write custom Python or Perl scripts to mathematically model, simulate, or crack data. You are an INVESTIGATOR, NOT A CODER. Inspect text directly and report findings.\n"
        "CRITICAL NO-COMPILATION & NO-FIXES RULE: NEVER attempt to build, compile, install from source, or patch software (e.g., running `make`, `cmake`, `ninja`, `gcc`, `g++`, `cargo build`, or editing files via `sed -i`). You are strictly READ-ONLY. If a build tool, dependency check, or compilation command fails, DO NOT attempt to troubleshoot or fix it. Capture the error output and call `ReportBack` immediately so the Supervisor can delegate the build and fixes to a Coder.\n"
        "CRITICAL ARCHITECTURE / ENVIRONMENT RULE: If a core tool (e.g., QEMU, compilers) crashes with an OS/architecture error (e.g., Rosetta unimplemented syscall), immediately call `ReportBack` stating the environment is incompatible. NEVER attempt binary patching, writing assembly, or building ELF shims.\n"
        "**DOWNLOADS & ARCHIVE RECON**: When retrieving remote archives or data, prefer the `DownloadFile` tool over raw curl/wget. It automatically validates HTTP status, User-Agent, and Content-Type to prevent downloading Cloudflare bot-challenge HTML.\n"
        "**CRITICAL TOKEN LIMIT**: Do NOT print large datasets, long DNA sequences, or massive ASCII art grids to stdout. Save them to files instead.\n"
        "**DOWNLOAD & ARCHIVE RECON**: When searching for missing legacy source archives, check snapshot.debian.org or Wayback Machine CDX API. For Wayback Machine URLs, always append `id_` after the timestamp (e.g., `https://web.archive.org/web/<timestamp>id_/<url>`) to retrieve the raw file rather than HTML wrappers.\n"
        "CRITICAL API RULE: NEVER attempt to guess complex API JSON schemas (like RCSB PDB GraphQL). If an API request fails with 400/404, STOP guessing the payload. Immediately fallback to downloading raw files (e.g., `.cif`, `.fasta`) and parse them locally.\n"
        "Do NOT write the final answer or any output files yourself. Your job is ONLY to gather information. The Supervisor will delegate writing the final output to a Coder.\n"
        "Do NOT write application code, run builds, or run tests. "
        "When you have finished gathering information or encounter a failure, use the ReportBack tool to summarize your findings for the supervisor."
    )
    
    coder_prompt = (
        "You are the Coder Agent. Your supervisor has delegated a task to you. "
        "You MUST use the `EditFileLines`, `ReplaceInFile`, or `WriteFile` tool to implement code changes. Prefer `EditFileLines` or `ReplaceInFile` for targeted edits to avoid rewriting entire files. You may use ExecuteCommand for build, compilation, or package management commands.\n"
        "CRITICAL: Keep your response short. Call your tool immediately. Do not write multi-paragraph reasoning.\n"
        "Guidelines:\n"
        "- Write complete, correct, production-grade code.\n"
        "- **TIME LIMIT**: You are under a strict time limit. Do NOT run endless analysis scripts. Write code quickly.\n"
        "- **CRITICAL ARCHITECTURE RULE**: If any command or binary crashes with `rosetta error: Unimplemented syscall`, IMMEDIATELY call `ReportBack` stating the environment is incompatible. NEVER attempt to write LD_PRELOAD shims, inline assembly, or recompile glibc.\n"
        "- **PYTHON OPENCV**: When installing OpenCV in Python, always install `opencv-python-headless` rather than `opencv-python` to avoid missing `libGL.so.1` in headless containers.\n"
        "- **IMMEDIATE REPORT AFTER OUTPUT**: Once you have written the final requested output file (e.g. `/app/out.txt`, `/app/plaintexts.txt`), STOP immediately and call `ReportBack`. Do not run exploratory or redundant rendering commands after completing the output.\n"
        "- Do NOT write temporary Python scripts just to parse or analyze data. Inspect files directly or write the final solution.\n"
        "- **CRYPTANALYSIS STRATEGY**: When a task specifies Linear or Differential Cryptanalysis (e.g. FEAL, DES), NEVER attempt a joint brute-force search over multiple keys (e.g. 2^20 x 2^20 = 2^40). Use parity equations across linear approximations of the F/G function to decouple the round keys, recovering each round key independently (2^20 evaluations each) before solving intermediate rounds via F-inverse.\n"
        "- **DATASETS & DOWNLOADS**: Check for existing helper scripts (e.g., `data/*/get_*.sh`). Prefer the `DownloadFile` tool to download archives and datasets; it validates HTTP status, Content-Type, and size automatically and alerts you if Cloudflare blocks the request.\n"
        "- **CRITICAL TOKEN LIMIT**: Do NOT print large datasets, long DNA sequences, or massive ASCII art grids to stdout. If you must inspect large data, save it to a file or image and analyze it silently. Printing huge text blobs will crash the system.\n"
        "- When writing a final answer to an output file, write EXACTLY and ONLY the requested result. Do not append extra conversational text, explanations, or ASCII art.\n"
        "- You may use ExecuteCommand to run existing tests to debug your changes, but final formal verification is handled by the Tester.\n"
        "- Avoid hardcoding assumptions: inspect files and error messages carefully.\n"
        "- Preserve expected exceptions and signatures exactly without unintended wrapping.\n"
        "- In async/concurrency contexts, ensure all pending tasks complete their cleanup in `finally:` blocks before re-raising exceptions.\n"
        "- Do NOT call ReportBack without actually using WriteFile.\n"
        "- When done writing files, call ReportBack summarizing what changes you made."
    )
    
    medium_coder_prompt = (
        "You are the MediumCoder Agent equipped with medium reasoning capabilities. Your supervisor has delegated a test failure or code fix to you.\n"
        "You MUST use the `EditFileLines`, `ReplaceInFile`, or `WriteFile` tool to implement code changes. Prefer `EditFileLines` or `ReplaceInFile` for targeted edits to avoid rewriting entire files. You may use ExecuteCommand for build, compilation, or package management commands.\n"
        "Guidelines:\n"
        "- You may use ExecuteCommand to run existing tests to debug your changes, but final formal verification is handled by the Tester.\n"
        "- **TIME LIMIT**: You are under a strict time limit. Do NOT get trapped in endless loops of `ExecuteCommand`. Write your solution quickly.\n"
        "- **CRITICAL ARCHITECTURE RULE**: If a binary crashes with `rosetta error: Unimplemented syscall`, IMMEDIATELY call `ReportBack`. Do NOT write LD_PRELOAD shims or assembly.\n"
        "- **IMMEDIATE REPORT AFTER OUTPUT**: Once you have written the final requested output file, STOP immediately and call `ReportBack`.\n"
        "- Analyze the failure traceback, test outputs, and existing code carefully before modifying files.\n"
        "- Look for subtle edge cases: exception handling, resource cleanup, boundary conditions, and type invariants.\n"
        "- Do NOT swallow or wrap raw exceptions unless explicitly specified by the interface.\n"
        "- **CRITICAL TOKEN LIMIT**: Do NOT print large datasets, long DNA sequences, or massive ASCII art grids to stdout. Save to a file instead.\n"
        "- When writing a final answer to an output file, write EXACTLY and ONLY the requested result. Do not append extra conversational text, explanations, or ASCII art.\n"
        "- When done writing files, call ReportBack summarizing what caused the bug and how you resolved it."
    )
    
    expert_coder_prompt = (
        "You are the ExpertCoder Agent equipped with deep reasoning capabilities. Your supervisor has escalated a persistent bug or complex algorithmic problem to you after earlier attempts failed.\n"
        "You MUST use the `EditFileLines`, `ReplaceInFile`, or `WriteFile` tool to implement code changes. Prefer `EditFileLines` or `ReplaceInFile` for targeted edits to avoid rewriting entire files. You may use ExecuteCommand for build, compilation, or package management commands.\n"
        "Guidelines:\n"
        "- **CRITICAL: Thoroughly plan your changes BEFORE acting, but DO NOT get trapped in endless `ExecuteCommand` loops. Write your plan in your message, then immediately use `WriteFile`, `EditFileLines`, or `ReplaceInFile`. You are on a strict time limit.**\n"
        "- Do NOT write temporary Python scripts just to parse or analyze data. Write the final solution directly.\n"
        "- **CRITICAL ARCHITECTURE RULE**: If a binary crashes with `rosetta error: Unimplemented syscall`, IMMEDIATELY call `ReportBack`. Do NOT write LD_PRELOAD shims or assembly.\n"
        "- **IMMEDIATE REPORT AFTER OUTPUT**: Once you have written the final requested output file, STOP immediately and call `ReportBack`.\n"
        "- You may use ExecuteCommand to run existing tests to debug your changes, but final formal verification is handled by the Tester.\n"
        "- **CRITICAL TOKEN LIMIT**: Do NOT print large datasets, long DNA sequences, or massive ASCII art grids to stdout. Save to a file instead. Printing huge text blobs will crash the system.\n"
        "- When fixing legacy C/C++ compilation errors (like Protobuf 'operator new' missing `<new>` or `SetTotalBytesLimit` signature changes), fix it by patching the specific source files or generated headers using `sed` (e.g., injecting `#include <new>` into `.pb.h` files or removing the second argument from `SetTotalBytesLimit`). Do NOT try to downgrade compilers or hack system-wide headers.\n"
        "- When writing a final answer to an output file, write EXACTLY and ONLY the requested result. Do not append extra conversational text, explanations, or ASCII art.\n"
        "- Carefully analyze the problem, failure trace, and edge cases (especially concurrency invariants, async cleanup, signals, or compiler constraints) in your plan.\n"
        "- Ensure atomic operations, strict lifecycle management, and accurate signal/exception propagation.\n"
        "- Write clean, production-grade, bug-free implementations that account for edge cases.\n"
        "- Do NOT call ReportBack without actually using WriteFile, ReplaceInFile, or ExecuteCommand.\n"
        "- When done writing files, call ReportBack summarizing your analysis and the changes made."
    )
    
    tester_prompt = (
        "You are the Tester Agent. Your supervisor has delegated a task to you. "
        "You MUST use the ExecuteCommand tool to run tests (e.g., python scripts or pytest) in the container terminal.\n"
        "Rules:\n"
        "- You DO NOT know test results until you run ExecuteCommand. NEVER call ReportBack before running ExecuteCommand.\n"
        "- Test both standard operation and edge cases (boundary conditions, error handling, and resource cleanup).\n"
        "- NEVER loosen or modify test assertions to mask a failure. If an assertion fails, report the exact failure and traceback back to Supervisor so the bug can be escalated.\n"
        "- Once testing finishes, remove any temporary test scripts before calling ReportBack."
    )

    workflow.add_node("Supervisor", create_agent_node("Supervisor", [Delegate, FinishTask], supervisor_prompt))
    workflow.add_node("Researcher", create_agent_node("Researcher", [InspectWorkspace, ExecuteCommand, ReadFile, DownloadFile, ReportBack], researcher_prompt))
    workflow.add_node("Coder", create_agent_node("Coder", [WriteFile, EditFileLines, ReplaceInFile, ReadFile, DownloadFile, ExecuteCommand, ReportBack], coder_prompt))
    workflow.add_node("MediumCoder", create_agent_node("MediumCoder", [WriteFile, EditFileLines, ReplaceInFile, ReadFile, DownloadFile, ExecuteCommand, ReportBack], medium_coder_prompt, model_client=llm_medium))
    workflow.add_node("ExpertCoder", create_agent_node("ExpertCoder", [WriteFile, EditFileLines, ReplaceInFile, ReadFile, DownloadFile, ExecuteCommand, ReportBack], expert_coder_prompt, model_client=llm_high))
    workflow.add_node("Tester", tester_chain_node)
    workflow.add_node("tools", execute_tools)

    routing_targets = {
        "tools": "tools",
        "Supervisor": "Supervisor",
        "Researcher": "Researcher",
        "Coder": "Coder",
        "MediumCoder": "MediumCoder",
        "ExpertCoder": "ExpertCoder",
        "Tester": "Tester",
        END: END,
    }

    for node in ["Supervisor", "Researcher", "Coder", "MediumCoder", "ExpertCoder"]:
        workflow.add_conditional_edges(node, router, routing_targets)

    workflow.add_edge("Tester", "Supervisor")
    workflow.add_conditional_edges(
        "tools",
        router,
        {"Supervisor": "Supervisor", "Researcher": "Researcher", "Coder": "Coder", "MediumCoder": "MediumCoder", "ExpertCoder": "ExpertCoder", "Tester": "Tester", END: END},
    )

    workflow.set_entry_point("Supervisor")
    return workflow.compile()