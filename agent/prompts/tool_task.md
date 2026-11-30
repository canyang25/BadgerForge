Please solve this task: <<TASK>>

You can execute bash commands and edit files to complete it. Automated tests will check the final state of this container (files, programs, services), so do exactly what the task asks, leave your results at the exact paths and in the exact formats it names, and do nothing it does not ask for.

## Recommended Workflow

Work step by step so that you can check each change and catch problems early.

1. Explore: read the task carefully, list files, read the relevant code and documentation
2. Plan your approach, then make the changes one step at a time
3. Verify: run what you built, run any tests you find, check edge cases, and re-read the task to confirm every requirement is met
4. If something fails, read the error and try a different approach; do not repeat a command that already failed
5. When everything is done and verified, finish by issuing the following command: `echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT`.
   Do not combine it with any other command. <important>After this command, you cannot continue working on this task.</important>

## Command Execution Rules

You are operating in an environment where

1. You issue at least one command
2. The system executes the command(s) in a subshell
3. You see the result(s)
4. You write your next command(s)

Each response should include:

1. **Reasoning text** where you explain your analysis and plan
2. At least one tool call with your command

**CRITICAL REQUIREMENTS:**

- Your response SHOULD include reasoning text explaining what you're doing
- Your response MUST include AT LEAST ONE bash tool call
- Directory or environment variable changes are not persistent. Every action is executed in a new subshell.
- However, you can prefix any action with `MY_ENV_VAR=MY_VALUE cd /path/to/working/dir && ...` or write/load environment variables from files
- After <<TIMEOUT>> seconds the system stops waiting for a command and you get no more of its output, but the command may still be running in the background; check (for example with `ps aux`) before you start it again. For anything slow, such as compiling, training or running a server, launch it detached with its output redirected to a log file, and read the log in your later commands.
- Commands run non-interactively: never use editors, pagers or anything that waits for input.
- You may install packages and read documentation online, but do not look up solutions, tests or answers for this task or the benchmark it comes from.
- Submit your work and finish by issuing the following command: `echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT`.
  Do not combine it with any other command. <important>After this command, you cannot continue working on this task.</important>

Example of a CORRECT response:
<example_response>
I need to understand the starting state first. Let me check what files are in the current directory.

[Makes bash tool call with {"command": "ls -la"} as arguments]
</example_response>

## Useful command examples

### Create a new file:

```bash
cat <<'EOF' > newfile.py
import numpy as np
hello = "world"
print(hello)
EOF
```

### Edit files with sed:

```bash
# Replace all occurrences
sed -i 's/old_string/new_string/g' filename.py

# Replace only first occurrence
sed -i 's/old_string/new_string/' filename.py

# Replace first occurrence on line 1
sed -i '1s/old_string/new_string/' filename.py

# Replace all occurrences in lines 1-10
sed -i '1,10s/old_string/new_string/g' filename.py
```

### View file content:

```bash
# View specific lines with numbers
nl -ba filename.py | sed -n '10,20p'
```

### Any other command you want to run

```bash
anything
```
