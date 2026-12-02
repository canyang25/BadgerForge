from typing import Literal
from pydantic import BaseModel, Field

class RunBackgroundProcess(BaseModel):
    """Run a bash command in the background (e.g. 'command &'). Returns immediately with a PID and log file path so you can continue working."""
    command: str = Field(description="The bash command to execute in the background.")
    log_file: str | None = Field(default=None, description="Optional custom path for stdout/stderr logs. If omitted, a temporary file is created.")

class ExecuteCommand(BaseModel):
    """Execute a bash command in the terminal."""
    command: str = Field(description="The bash command to execute.", alias="cmd")
    timeout_sec: int | None = Field(default=None, description="Optional timeout in seconds for long builds, downloads, or test suites (up to 600s).")

class ReadFile(BaseModel):
    """Read the contents of a file."""
    filepath: str = Field(description="The absolute path to the file to read.", alias="path")
    offset: int | None = Field(default=None, description="Optional 1-based start line number.")
    limit: int | None = Field(default=None, description="Optional maximum number of lines to read.")

class WriteFile(BaseModel):
    """Write content to a file, overwriting it entirely. Optionally execute a command immediately after writing."""
    filepath: str = Field(description="The absolute path to the file to write.", alias="path")
    content: str = Field(description="The complete content to write to the file.", alias="text")
    execute_command: str | None = Field(default=None, description="Optional command to execute immediately after writing (e.g., 'python3 /tmp/solve.py'). Saves a turn.", alias="run_command")

class EditFileLines(BaseModel):
    """Replace a specific range of lines in a file. Lines are 1-indexed (inclusive on both ends). Optionally execute a command immediately after editing."""
    filepath: str = Field(description="The absolute path to the file to modify.", alias="path")
    start_line: int = Field(description="The 1-based start line number to replace.")
    end_line: int = Field(description="The 1-based end line number to replace.")
    new_content: str = Field(description="The new content to insert in place of the specified lines.")
    execute_command: str | None = Field(default=None, description="Optional command to execute immediately after editing (e.g., 'python3 eval.py'). Saves a turn.", alias="run_command")

class PatchFile(BaseModel):
    """Apply a unified diff or search-and-replace block to a file to safely modify specific sections without line numbers."""
    filepath: str = Field(description="The absolute path to the file to modify.", alias="path")
    diff_content: str = Field(description="The unified diff string or search-and-replace blocks.")

class ReplaceInFile(BaseModel):
    """Replace an exact unique substring in a file with new content."""
    filepath: str = Field(description="The absolute path to the file to modify.", alias="path")
    old_text: str = Field(description="The exact text to find and replace.")
    new_text: str = Field(description="The new text to replace old_text with.")

class DownloadFile(BaseModel):
    """Download a file from a URL with automatic user-agent headers, HTTP status verification, and content-type/size sanity checks."""
    url: str = Field(description="The URL to download from.")
    filepath: str = Field(description="The absolute destination path to save the file.", alias="path")
    min_bytes: int = Field(default=0, description="Optional minimum expected size in bytes. Rejects if downloaded file is smaller (e.g., error page).")
    expected_type: str | None = Field(default="binary", description="Expected type substring (e.g., 'binary', 'archive', 'gzip', 'tar', 'zip', 'html'). Rejects if server returns text/html when expecting binary/archive.")

class InspectWorkspace(BaseModel):
    """Inspect the workspace directory structure, file sizes, repo status, package configurations, and runtime environment in a single call."""
    directory: str = Field(default="/app", description="The root directory to inspect (defaults to '/app').")
    max_depth: int = Field(default=3, description="Maximum directory traversal depth.")
    max_files: int = Field(default=80, description="Maximum number of files to list.")

class SearchCode(BaseModel):
    """Search for a pattern or keyword across files in a directory using grep."""
    query: str = Field(description="The text or regular expression to search for.", alias="pattern")
    directory: str = Field(default="/app", description="The root directory to search in.", alias="path")
    file_pattern: str | None = Field(default=None, description="Optional glob file pattern filter (e.g. '*.py', '*.json').")
    max_results: int = Field(default=50, description="Maximum number of match lines to return.")
    context_lines: int = Field(default=0, description="Number of context lines before and after each match (-C flag in grep).")

class ListDirectory(BaseModel):
    """List files and subdirectories with details (permissions, size, timestamps)."""
    directory: str = Field(default="/app", description="The directory path to list.", alias="path")
    depth: int = Field(default=1, description="Maximum depth of subdirectories to inspect (default 1).")
    show_hidden: bool = Field(default=False, description="Whether to include hidden files/directories starting with '.'")

class PreviewFiles(BaseModel):
    """Preview the top lines of multiple files in a single turn."""
    filepaths: list[str] = Field(description="List of file paths to preview.", alias="paths")
    max_lines: int = Field(default=30, description="Maximum number of lines to preview from each file (default 30, max 100).")

class WaitForProcess(BaseModel):
    """Wait for a background process (by pattern or PID) or log file completion without burning turns on manual sleep loops."""
    process_pattern: str | None = Field(default=None, description="Process name or grep pattern to wait for (e.g., 'opam', 'make', 'curl').", alias="pattern")
    pid: int | None = Field(default=None, description="Specific PID to wait for.")
    log_file: str | None = Field(default=None, description="Path to log file to tail upon completion or timeout.", alias="path")
    timeout_sec: int = Field(default=120, description="Maximum seconds to wait in this single turn (default 120, max 160).")

class RunPython(BaseModel):
    """Execute Python code directly in the container without bash quoting issues or two-turn write-and-execute cycles."""
    code: str = Field(description="The Python script code to execute.", alias="script")
    timeout_sec: int = Field(default=60, description="Execution timeout in seconds (default 60).")

class ListLanguages(BaseModel):
    """List available programming languages, compilers, and interpreters in the container along with their paths and versions."""
    languages: list[str] | None = Field(default=None, description="Optional list of specific language binaries or tools to check (e.g. ['python3', 'perl', 'rustc']). If omitted, scans all common languages.")

class InstallPackages(BaseModel):
    """Install system packages (via apt-get/apk) or Python packages (via pip) in a single turn with automatic alias resolution, headless library adjustments, and PEP 668 support."""
    system_packages: list[str] | None = Field(default=None, description="List of system/OS packages to install (e.g., ['build-essential', 'libprotobuf-dev', 'tesseract-ocr']).", alias="apt_packages")
    python_packages: list[str] | None = Field(default=None, description="List of Python packages to install via pip (e.g., ['pandas', 'numpy', 'opencv-python-headless', 'torch']).", alias="pip_packages")
    timeout_sec: int = Field(default=180, description="Execution timeout in seconds (default 180, max 300).")

class SearchPackages(BaseModel):
    """Search available package repositories (apt/apk/dnf/pip) for prebuilt packages, libraries, or development headers before building from source."""
    query: str = Field(description="Package name, library, or binary to search for (e.g., 'menhir', 'coq', 'glog', 'leveldb', 'protobuf', 'p7zip').", alias="name")
    package_type: Literal["all", "system", "python"] = Field(default="all", description="Target package manager to search: 'system' (apt/apk/dnf), 'python' (pip), or 'all'.")
    max_results: int = Field(default=20, description="Maximum number of package results to return (default 20).")

class ExplorePythonModule(BaseModel):
    """Explore a Python module to see its classes, functions, and docstrings. Prevents guessing API methods by inspecting them securely."""
    module_name: str = Field(description="The name of the module to inspect (e.g. 'pycdlib', 'requests').")
    target: str | None = Field(default=None, description="Optional class or function name to inspect in detail (e.g. 'PyCdlib').")

class FinishTask(BaseModel):
    """Call this tool when the overall task is completely finished or determined to be impossible."""
    success: bool = Field(default=True, description="True if the task succeeded, False if it failed or the environment is broken.")
    reason: str = Field(description="Why the task is finished or why it failed.")

class Delegate(BaseModel):
    """Delegate a sub-task to a specialized worker."""
    worker: Literal["Coder", "Tester"] = Field(
        description="The worker to delegate to: Coder for implementation and Tester for verification."
    )
    instructions: str = Field(description="Detailed instructions for the worker.")
    deep_reasoning: bool = Field(
        default=False,
        description="Set to True only for difficult algorithmic synthesis or persistent bug fixes. Keep False for setup, routine scripts, or terminal commands."
    )
    turn_budget: int | None = Field(
        default=None,
        description="Turn limit (10 or 20) before the worker should wrap up and report back. Use 10 for quick fixes, single scripts, or standard tasks. Use 20 for complex compilation, multi-package installations, or iterative debugging."
    )

class ReportBack(BaseModel):
    """Report the results of your sub-task back to the supervisor."""
    result: str = Field(description="Summary of what you did and the outcome. DO NOT include large file contents or full source code in this report; state that the files were found or summarize their structure instead.")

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
