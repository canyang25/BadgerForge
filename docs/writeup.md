# BadgerForge: same model, new harness, 58 of 89 on Terminal-Bench 2.1

**Subtitle:** Through two months of fixes our text-parsing ReAct agent stayed between 44 and 55 of 89; a tool-calling loop that hands Qwen3.8-27B its own earlier thinking scored 58, 61 and 57 in three default-limit runs, and we submit the median.

<!-- DRAFT 2026-12-02, fact-checked by Codex. TODO markers: team lines.
Failure examples from jobs/tool1x-1-failure-notes.md; run 2 added 12/3, run 3 12/5 (card = median of three, rule fixed before run 3). Word limit 2,500 (title, subtitle and report).
Figures: python3 scripts/make_figures.py -->

## Submission card

| Field | Value |
|---|---|
| code_url | https://github.com/canyang25/BadgerForge/tree/v1.0-submission (agent code from commit `f11ff25`) |
| scaffold | Tool-calling ReAct loop (one `bash` tool, mini-swe-agent-style prompt); the model's thinking sent back every turn; 8k reply cap with overrun recovery |
| model | `Qwen/Qwen3.8-27B-FP8` (served as `qwen3.8-27b` by UW–Madison's BadgerBrain gateway) |
| quantization | FP8 |
| reported_vram | 37.2 GB (the MLM26 starter's `estimate_vram.py`) |
| tb_score | 0.65169 |
| total_tokens | 162197287 |
| leaderboard_score | 0.65150 |
| gpu | NVIDIA RTX PRO 6000 Blackwell Server Edition, 96 GB (BadgerBrain gateway, shared) |
| mean_wallclock_per_task | 14m 0s (mean agent time) |

## 1. Summary

We built a coding agent for Qwen3.8-27B-FP8. Our submitted run solved 58 of 89 Terminal-Bench 2.1 tasks at each task's own time limit (TB 0.65169, 162,197,287 tokens, leaderboard score 0.65150). For two months we improved the starter's text-parsing ReAct loop: handling cut-off and command-less replies took our first full run from 39 to about 50, and a dozen later ideas never separated from run-to-run noise. In the last week we replaced the loop with one that calls a native `bash` tool and sends the model's own earlier thinking back every turn, following mini-swe-agent and Badger Agents' design. At default limits it scored 58, 61 and 57 in three runs, against 52 and 51 for our best text agent; we submit the median. Several things changed at once.

## 2. Architecture

![Every full run](figures/runs.png)

Harbor calls `ToolCallAgent.run()` (`agent/tool_agent.py`). Like our earlier agents it runs on the host, so the API key never enters the task container: only commands go in, through `environment.exec()`.

1. **Start.** Wait up to 120 s for any `apt`/`dpkg` the image left running. The system prompt is one line. The task prompt is adapted from mini-swe-agent: explore, plan, verify, and finish with `echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT` on its own. It adds Terminal-Bench specifics: tests check the final container state, each command runs in a fresh subshell, slow jobs run detached with a log, and the benchmark's solutions must not be looked up.
2. **Each turn.** Send the whole conversation with the `bash` tool schema, at temperature 0.6 and the server's default reasoning effort. A reply may use at most 8,192 tokens, thinking included; the request after a reply cut off at that limit gets 16,384.
3. **Act.** Each tool call runs in the container. We stop waiting after 180 s; the command may keep running, and the prompt says so. The tool message carries the exit status and the output; output of 10,000 characters or more comes back as its first and last 5,000.
4. **Memory.** Each reply's thinking (`reasoning_content`) stays on the assistant message and is sent back, so the model sees its earlier reasoning for the whole task, not just its final words. There is no compaction; Qwen's 262k window holds the history. If a later request is rejected, the stored thinking is dropped and the request retried once; a second rejection ends the task.
5. **Overrun recovery.** A reply cut off before a usable tool call is replaced by a short message asking for one concise call, with the cut-off thinking attached as notes (its first 1,500 and last 4,500 characters). After two cut-off replies in a row, requests go out with thinking off until one is not cut off.
6. **Errors.** Any other reply without a usable tool call gets a message restating the rule; five in a row end the task. Gateway errors are retried.
7. **Done.** A command that succeeds with the finish marker as its first output line ends the task, as do 200 steps or Harbor's time limit. The verifier then grades whatever the container holds.

We ran Harbor 0.24.0 in WSL2 on a Windows laptop, two tasks at a time (reruns one at a time), against the shared gateway.

## 3. What we tried

**Phase 1: the text ReAct agent (September–October, full runs 1–8).** We forked the starter: the model writes a bash block, we parse and run it.

| Change | What happened |
|---|---|
| Keep only the tail of a reply cut off at the output limit; gateway retries; loop guard | 7-task slice 0.57 → 0.86 (21 trials), half the tokens |
| First full run | 39/89; half the failures were the agent giving up after replies with no command |
| Nudge that asks for the command; output limit 8k → 16k | give-ups halved; run 2: 48 |
| Reasoning effort `medium` | timeouts 20 → 10, wrong answers 8 → 18; run 3: 52 |
| Parser fixes (code fences, finish marker on its own line) | run 6: 54 |
| Prompt rewrite, environment probe, check before finishing, requirement checklist, model-card sampling, never giving up, three cut-off variants | no gain on slices or full runs |
| LangGraph port of the same loop | run 8: 46, no drop beyond noise |

Runs 3 to 7, three small revisions of one agent, scored 52, 44, 49, 54 and 47; runs 3 and 4 had identical code. That spread was our first real lesson: one full run cannot tell a 2-task improvement from luck.

**Phase 2: measuring before believing (November).** An "effort switch" (drop to medium effort when replies grow long) scored 55 in its first full run and 46 in a repeat with identical settings. A rule written before the repeat rejected it, and we wrote such a rule before every later run that could change our submission.

Next we compared three variants: three rounds on the 33 tasks that pass only sometimes plus one on the other 56, giving estimated passes out of 89. B, the effort switch, 53.3; C, Badger Agents' 8k reply cap with overrun recovery, 56.3; D, C plus a submit check and a time reminder, 47.7. D's additions backfired: 32 wrong answers against C's 21, out of 155 trials each. C won, then scored 52 and 51 in two full runs; the best of three noisy arms looks better than it is. With double time (capped at 60 minutes) C scored 51: more time did not lift the text agent.

**Phase 3: the harness (November 30–December 5).** Badger Agents had published 56, 56 and 57 on Terminal-Bench 2.0 with a mini-swe-agent-style tool loop on the same model. We wrote our own version (none of their code), kept our reply cap and recovery, and raised the step limit from 150 to 200. A 10-task pilot at capped double time passed 9. A full run at double time, capped at 54 minutes, passed 61; the cap gave the 15 tasks with limits of an hour or more less than their own limit. On November 30 the organizers ruled out time multipliers, so both double-time runs are comparisons only. At default limits it passed 58, 61 and 57. Before the third run we fixed the rule: submit the median run by passes (ties: fewer passes past the real-time limit, then the earlier run).

We also screened `inkling-2-mini` with the same agent on 12 tasks. At the gateway's first context limit of 28,672 tokens it passed 3, and 7 trials ended on context-length errors. After the limit rose to 400,000 it passed 4 with no such errors, against 8, 10 and 7 for Qwen in its three runs; five trials stopped after repeated cut-off replies. We did not run Inkling with the text agent.

## 4. Results

![Outcomes](figures/outcomes.png)

- **Submitted run** (the median of three): 58/89 passed, 22 timed out, 8 wrong answers, 1 gave up; 157.0M input and 5.2M output tokens; mean agent time 840 s.
- **Command:** `harbor run -p ~/terminal-bench-2-1/tasks -c configs/run-tool-1x.yaml -k 1 -n 2 -o jobs/tool1x-1-b<k> -i <task> …`. The config names `agent.tool_agent:ToolCallAgent` as the agent import path (the same as `--agent-import-path`) and sets no multiplier. Tasks are `harbor-framework/terminal-bench-2-1` at `7131e43`, the `terminal-bench/terminal-bench-2-1` dataset. The 89 tasks ran as seven blocks, jobs `tool1x-1-b1` to `tool1x-1-b7`, so WSL could restart between blocks (Section 7). Per-trial data: branch `ruoshi/data-tool-1x`, `eval/results/tool1x-1.csv`.
- **Other two runs:** 61 and 57 passed (20 and 18 timed out, 8 and 14 wrong answers); 201.9M and 200.3M tokens; mean agent time 936 s each. Jobs `tool1x-2-b*` and `tool1x-3-b*`, same code and config. Mean of the three: 58.7.
- **Every full run of these agents**, good or bad, is in the first figure. Not shown: the 10-task pilot, the 12-task Inkling screen, and a default-limit start stopped after four minutes with no trial finished. A teammate's separate LangGraph agent was evaluated on its own and is not part of this series.

Patterns, with one to three runs per agent, so suggestive only:
- On the 17 thirty-minute tasks the three tool runs passed 10, 8 and 8, against 5 and 7 for the text agent; on the 48 fifteen-minute tasks, 33, 36 and 32 against 31 and 29.
- Any two of our default-limit tool-agent runs disagree on 12 to 21 tasks; the submitted run and the capped double-time run on 17, within that spread.

![Score against tokens](figures/tokens.png)

The tool agent used 2.1 to 2.6 times the tokens of the text agent. 97% of the submitted run's tokens are input, because the whole conversation is sent again every turn. The entire token penalty is 0.00018, about a sixtieth of one task.

## 5. Failure analysis

Of the submitted run's 31 failures, 22 are timeouts and 8 wrong answers. Four examples, from the message history Harbor keeps for each trial. Three of the four passed in run 2 or 3, so those failures are single draws; winning-avg-corewars never passed.

**Still working when time ran out: cobol-modernization.** In 15 minutes the agent made 70 turns and 83 commands, then hit the limit. Its last ten turns went to working out how GnuCOBOL reads non-digit bytes in numeric fields, from the compiler's C source and byte-level probes. It never wrote `/app/program.py`, the file the tests check first. The text agent passed it in both default-limit runs.

**Long thinking: winning-avg-corewars.** In 60 minutes, 17 replies were cut off at the reply limit (142 across the run). A cut-off reply is the longest kind of turn, and none of these 17 carried a tool call. Harbor keeps no per-turn times, so we count tokens: the 17 used 147,456 of the trial's 397,484 output tokens (37%). The notes kept from them circle one question, how to beat the "stone" bomber, with lines like "going in circles". The agent never saved a final warrior, so both tests failed on a missing file.

**Declared done too early: model-extraction-relu-logits.** The agent finished at 629 s of 900 with a wrong answer, on a task it passed with more time and the text agent passed in both default-limit runs. It trusted one check: every stolen row matched the visible example network, which has 20 hidden neurons, with cosine 1.0. It never tried a network of another size. The verifier's network has 30; the script found 29, so one row had no match. sam-cell-seg (2,115 s of 7,200) is also wrong with time left. Self-checks did not help earlier: a requirement checklist scored 20/39 with and without it, and arm D's submit check raised wrong answers.

**Broke the grader's setup: compile-compcert.** The agent built CompCert, its own test programs ran correctly, and it stopped at 1,007 s of 2,400. Midway, though, it had force-installed Coq packages over the system's (`dpkg -i --force-depends`), which left apt broken. The verifier's script starts by installing curl with apt; that failed, and no test ran.

Thirteen tasks never passed in any of our default-limit full runs, among them both QEMU tasks, make-doom-for-mips and install-windows-3.11.

## 6. Borrowed and built

- **MLM26 starter:** Harbor integration, the first ReAct loop, the VRAM estimator.
- **mini-swe-agent** (MIT, Kilian A. Lieret and Carlos E. Jimenez): the loop shape, the finish command and the task prompt, which we adapted; the code is ours.
- **Badger Agents** (github.com/khayyum04/badger_agent): their published results pointed us to the tool-calling harness and its settings (temperature 0.6, 180 s commands, thinking sent back), and our 8k reply cap with overrun recovery follows theirs. No code of theirs is used.
- **Ours:** the tool agent, the cut-off and command-less handling, an evaluation pipeline (CSV export, scoring, blocked runs with resume and rerun rules, clock and network monitoring), and an experiment log (`docs/experiments.md`).

## 7. Limitations and next steps

- **Noise.** Our two final text-agent runs disagreed on 13 tasks. Across our three tool-agent runs, 24 tasks passed in some but not all. Badger Agents' 56–57 were measured on Terminal-Bench 2.0, which differs from 2.1 in 26 tasks, so the numbers are not directly comparable.
- **No ablation.** Tool calls, re-sent thinking, 180 s commands, temperature 0.6, the new prompt and the 200-step limit changed together. We don't know which carried the gain, and the 30-minute pattern cannot tell them apart.
- **Clock.** Harbor's timers run on the WSL clock, which ran slow under load. In the submitted run, whole-block ratios ran from 0.998 down to 0.971 against Windows time, with WSL restarted before a block whenever a reading fell below 0.97. All 23 timeouts fired at the configured limits, but in real time those trials ran 2 to 90 s past them. One of them passed (tune-mjcf, 905 s of 900). In the second and third runs the clock ran slower, 0.947 to 0.968 within blocks: 28 and 21 trials ran past their limits in real time, by up to 6%, and 7 and 3 of them passed. Counting only passes within real-time limits, the three runs score 57, 54 and 54.
- **Network.** Two first-run verifiers timed out while downloading CUDA wheels over a slow home connection. Under a rule fixed before the run we paused until the connection recovered, then reran them and three trials the pause had interrupted. The second and third runs each paused overnight under the same rule, for about 12 and 13 hours; during the third, we switched Wi-Fi networks and Windows restarted for an update, with no trial running. The reruns are logged in the data branch, and the original trial folders are kept.
- **Next:** context management (97% of tokens are re-sent input), a time budget that cuts long thinking on short tasks, and an ablation of the tool agent's ingredients.

## 8. Team contributions

- **Ruoshi Zhang:** evaluation pipeline, Windows runner, every reported full run, most experiments, most text-agent changes, three-arm comparison, tool-calling agent, this writeup.
- **Preston Zhao:** repository owner and reviews; parser, runner and edge-case fixes; LangGraph port and its ten-task comparison; controlled-experiment tooling.
- **Andrew Reichert:** initial setup and reviews; a separate LangGraph supervisor/coder/tester agent and a 14-task agent/model/reasoning-level sweep.
