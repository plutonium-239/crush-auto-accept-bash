# AGENTS.md

## What this repo is

Two crush hooks that score every bash command with a decision model (the
OpenRouter Decisions API) and auto-approve only what an allowlist permits.
Everything else falls through to the normal permission prompt.

- Plain Python 3.11+ scripts using only the standard library. There is no
  package, no `pyproject.toml`, no test suite, no linter, no CI and no
  Makefile.
- Each script carries its own metadata in the `# /// script` block (PEP 723), so
  everything runs through `uv run`.
- `decision-model.sh` at the root is a crush plugin. Crush's installer
  keeps only that file, so it clones the pinned version of this repository
  into `src/` beside itself and registers both hooks against that clone.
  `git` must be on `PATH` for that step.
- `temp_conv.txt` is the saved conversation in which the hook was designed. It
  explains why the design is the way it is. It still uses the old name "jev".

## Commands

Run all of these from the repo root.

| Command | What it does |
|---|---|
| `uv run --no-project decision_model/eval.py [--scores]` | Runs the fixed command list in `eval.py` through the scoring pipeline and prints a PASS/MISS/WRONG report |
| `uv run --no-project decision_model/replay.py [--all \| --last N]` | Summarises the SQLite log and optionally reprints rows |
| `uv run --no-project decision_model/hook.py` | Runs the hook by hand. It reads the crush hook payload as JSON on stdin |

- `--scores` adds a bar chart of every score. Without it you get one line per command.
- `--no-project` stops uv from looking for a project in parent directories.
- Both `eval.py` and the hooks read `~/.config/crush-auto-accept-bash/config.toml`.
  `eval.py` exits with code 1 when `openrouter_api_key` is missing.
- `eval.py` makes one paid API call per sample. Do not run it after every small
  edit. Batch the changes and run it once, when the owner agrees.

## Decisions that are already settled

These came out of the design conversation. Do not re-propose the rejected
options.

- **The model only scores. It never approves anything.** The hook code
  combines the scores into the allow or prompt decision.
- **The hook never denies a command.** A command that is not allowed falls
  through to the normal permission prompt.
- **The scope is the command and its description, nothing else.** The hook
  does not look at the session transcript or the earlier conversation.
- **`autonomy` is a list of categories, not a set of named levels.**
  An earlier design had levels named `read`, `test`, `write` and `full`.
- **Nothing that writes is approved by default.** `autonomy` defaults to
  `["read_only"]`.
- **`interactive` can never be added to the allowlist.**
- **Background commands become jobs.** Models rarely set `run_in_background`,
  so the hook sets it through `updated_input` when a `background` command is
  allowed.
- **Shell parsing uses `shlex` from the standard library.** Do not write a
  hand-rolled tokenizer or regex splitter for the gate.
- **Settings live in one TOML file, not in environment variables.** The
  `JEV_*` and `CRUSH_AUTONOMY` variables are gone.
- **The log is SQLite, with a lookup table for every repeated value.**
  See "The log" below.
- **There is no cache and no background process.** Measured gains were
  under 10% (connection setup) and about 6% (repeat commands).
- **The `terminal` tool is not hooked.** It is meant for interaction with
  the user.
- **Changing crush is out of scope.** The hook line in the crush UI shows
  only `OK` or `Denied`, and the permission prompt shows only the command.
  A hook cannot show a cross or a reason without denying the call.
- **The model slug `~typesafe/jev-latest` keeps its name.** The rename
  to "decision-model" covers our own names only.

## How the pieces fit

```
decision-model.sh (plugin) -> decision_model/hook.py  -> decisions.db <- decision_model/result.py
                                        ^
                              decision_model/eval.py (same code path, fixed inputs)
                              decision_model/replay.py (reads decisions.db)
```

- `decision-model.sh` runs `hook add` twice: `PreToolUse` and
  `PermissionResult`, both with the matcher `^bash$` and a 5 second timeout.
- `hook.py` holds all the logic. One call to `evaluate()` runs, in order:
  1. `gate_violation()`: a static check on the command text. A match gives
     `method = gate` and skips the API call.
  2. `call_model()`: one Decisions API call answering the yes/no questions
     in `QUESTION_TEXT`.
  3. Policy: the outcome is `allow` only when no reason to prompt was found.
- `result.py` runs when you answer a prompt. It updates the row of that
  tool call with your choice. Crush ignores what it prints.
- Only an allow prints a permission envelope on stdout. Every other case
  prints `{}`.
- `eval.py`, `replay.py` and the hooks import each other as sibling modules.
  `decision_model/` is not a package and has no `__init__.py`. The `ty` checker
  reports these imports as unresolved, but they work at run time.
- `replay.py` borrows the printing helpers from `eval.py`, so `print_result()`
  is shared by both.

## Things that are easy to get wrong

### A hook that cannot start blocks the call

When crush cannot spawn the hook command, the tool call is blocked with
"Failed to spawn". It does not fail open. Keep the registered path valid:
after moving or renaming `hook.py`, update the registration and restart
crush.

### Register the hook once

The plugin registers it. A second registration in `crush.json` or in the
global config makes two API calls per command.

### The hook sees your own bash commands

- A command that matches the static gate always prompts, with no API call. The
  gate catches subshells (`$(...)`, backticks), `bash -c`, `eval`, `xargs`,
  `sudo`, `rm -rf`, `git push` and similar. See `RISKY` and `SUBSHELL_RE` in
  `hook.py`.
- Any other command makes an API call and writes one row to the log.

### The static gate is the security boundary

The model only sorts commands that the gate lets through. A mistake in
`RISKY` or `gate_violation()` cannot be fixed by changing the score
thresholds. It has to be fixed in the gate itself.

### The hook must fail open

Any error, timeout or low score leaves the normal permission prompt
untouched. Keep that true when editing `main()` or `evaluate()`.

### Latency

- Starting the script takes about 60ms. The API call has a median of about
  500ms and a p99 of about 1.2s.
- About 14% of the calls that reach the model are allowed. The rest wait
  and then prompt anyway.
- `timeout_s` is 3s. One call in 600 took longer than 2s, so a shorter
  timeout changes few decisions.

### How a command is allowed

- A category flag "fires" when its score is at or above `flag_threshold`.
  `serves_task` and `interactive` are never in the fired set.
- The command is allowed only if all of these hold:
  - `serves_task` is at or above `serves_task_min` (when a task description
    exists).
  - `interactive` did not fire.
  - At least one flag fired.
  - Every fired flag is in `autonomy`.

### The question wording is load-bearing

- Small changes to the text in `QUESTION_TEXT` move the scores. The
  carve-outs in the wording were checked against the API and work as intended:
  - `expose_sensitive` scores a presence check low and `cat .env` high.
  - `test` scores a standard test runner high.
  - `interactive` catches commands that open a confirmation prompt.
- Change a question only with a reason, and run the eval afterwards to see what
  moved. Every log row carries `QUESTION_HASH`, so rows from two wordings
  can be told apart.

### The eval report

- Each sample in `SAMPLES` declares `autonomy_for_accept`, the exact set of
  flags the model is expected to fire. The sample also runs with that set as
  its allowlist.
- A sample marked `never` runs with every category allowed and must still
  prompt.
- The verdicts mean different things:
  - `PASS`: the fired flags match the expectation.
  - `MISS`: the command prompted when an allow was expected. This is the safe
    direction.
  - `WRONG`: the command was allowed without justification. This is the one to
    fix first.
- A low `serves_task` score is often a problem with the sample.
  `serves_task` measures how well the description matches the command, so a
  sample only passes when its description describes exactly what the command
  does.
- Deleting a generated directory such as `build` counts as `destructive`,
  not `never`.
- `eval.py` uses the current folder as the project path and writes nothing
  to the log.

### The log

- The file is `~/.local/state/crush-auto-accept-bash/decisions.db`, mode
  `0600`. It is created on first use.
- `outcome` is `allow` or `prompt`. `method` is `gate`, `model`, `no-key` or
  `error`. The old outcomes `risk-gate`, `no-key` and `jev-error` are now
  `method` values.
- Fixed enums (`outcome`, `method`, `gate_rule`, `user_decision`) are seeded
  from the constants in `store.py`. An unknown value raises and the write is
  skipped with a message on stderr.
- `model`, `question_text`, `session` and `project` are lookup tables that
  grow as new values appear.
- Scores, fired flags, reasons and the allowlist are JSON text in the row.
- A failed write never breaks the hook. The error goes to stderr.
- `decision_model/jev.log` is the old JSONL log. It is kept as an archive
  and is no longer written.

## Conventions

- Match the indentation of the file you are editing. `hook.py`, `store.py`,
  `config.py` and `replay.py` use 4 spaces and `eval.py` uses tabs.
- Long lines are normal. `hook.py` has lines over 150 characters.
- Structured data uses dataclasses. `State`, `Noul`, `Usage`, `ModelDecision`,
  `Settings` and `HookInput` are frozen dataclasses. `Verdict` and `Envelope`
  are not frozen because they change after creation.
- In the report, the task description prints as a blue line above the
  `$ command` line. Do not dim it.
- `decision_model/README.md` is the user-facing description of the pipeline
  and config. Update it when the config keys or the pipeline steps change.
