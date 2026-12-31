# decision-model: bash safety scoring hook

A crush `PreToolUse` hook that scores every bash command with a decision
model (`~typesafe/jev-latest`, OpenRouter Decisions API) and auto-approves
only what the configured category allowlist permits. Everything else falls
through to the normal permission prompt. It never denies a command.

## Pipeline

1. **Static risk gate** (deterministic, no API call): `sudo`, `rm -rf`,
   force-push/hard-reset, publish and deploy verbs, subshells, `eval`,
   `bash -c`. A match skips the model and prompts. This list is the
   security boundary, not the model.
2. **Model scoring**: one Decisions call, 10 yes-or-no questions, worst-case
   ("any part of the command") semantics. Flags: `read_only`, `write_safe`,
   `test`, `install`, `network`, `background`, `interactive`,
   `destructive`, `expose_sensitive`, plus `serves_task` (only when a
   description is present).
3. **Policy**: allow only when `serves_task` clears its threshold, nothing
   fired that is outside `autonomy`, and at least one category fired
   (nothing fired means unclassifiable, so prompt). `interactive` is never
   enterable in the allowlist.
   - `background` in the allowlist means "allowed as a job": the hook sets
     `run_in_background: true` through `updated_input` and adds a context
     note pointing at `job_output` and `job_kill`.
   - On allow, a context note points the model at the built-in view, grep
     and glob tools, or the edit and write tools, when the bash command
     duplicates them.

Every decision is written to a SQLite log before the hook returns. A
second hook (`result.py`, on the `PermissionResult` event) records what you
chose when a prompt was shown.

## Install

1. Copy `config.example.toml` to
   `~/.config/crush-auto-accept-bash/config.toml` and fill in
   `openrouter_api_key`. The hook never prompts for it.
2. Install the plugin:

   ```bash
   crush plugin install plutonium-239/crush-auto-accept-bash
   ```

   Crush keeps only `decision-model.sh`, the plugin script at the
   repository root. On every start that script checks for a checkout
   beside it, clones the pinned version of the repository into `src/`
   when the checkout is missing, and registers both hooks against it.
   It needs `git` on your `PATH`.

   The clone is deleted by `crush plugin update` and
   `crush plugin uninstall`, so the script clones again after an update.
   If the clone fails, the script registers nothing and bash calls get
   the normal permission prompt.

3. Restart crush.

Do not register the hook a second time in `crush.json` or your global
config. Two registrations mean two API calls per command.

## Config

One file: `~/.config/crush-auto-accept-bash/config.toml`. It is read
on every hook run. A missing file or an invalid value falls back to its
default, and the hook still runs.

| Key | Default | Meaning |
|---|---|---|
| `openrouter_api_key` | none | Without it every command prompts |
| `model` | `~typesafe/jev-latest` | Decision model slug |
| `flag_threshold` | `0.5` | Score at which a category flag fires |
| `serves_task_min` | `0.9` | Minimum `serves_task` score |
| `timeout_s` | `3.0` | Decisions API timeout. A timeout prompts |
| `autonomy` | `["read_only"]` | Categories that may be auto-approved, for example `["read_only", "test"]` |

## Log

- **Location:** `~/.local/state/crush-auto-accept-bash/decisions.db`, readable by
  you only, because it stores every command.
- **One row per command**, in the `decision` table.
- **`outcome`** is `allow` or `prompt`. **`method`** says which part of
  this project decided: `gate`, `model`, `no-key` or `error`.
- **Repeated values are lookup tables:** `outcome`, `method`, `gate_rule`,
  `model`, `question_text`, `session`, `project`. The database refuses a
  value that is not in the list.
- **Each row also records** the session id, the tool call id, the project
  path, the model you asked for and the model that answered, the provider,
  latency, cost and a hash of the question wording.
- **Your choice:** the `user_decision` column holds `granted`, `denied` or
  `cancelled` when a prompt was shown for that call.

## Usage

Run these from the repository root.

| Command | What it does |
|---|---|
| `uv run --no-project decision_model/eval.py [--scores]` | Scores a fixed list of sample commands and prints a PASS/MISS/WRONG report. One paid API call per sample |
| `uv run --no-project decision_model/replay.py [--all \| --last N]` | Summarises the log and optionally reprints rows. Takes `--session`, `--project` and `--scores` |
| `uv run --no-project decision_model/hook.py` | Runs the hook by hand. It reads the crush hook payload as JSON on stdin |
