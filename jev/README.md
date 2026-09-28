# jev — bash safety scoring hook

A crush `PreToolUse` hook that scores every bash command with Jev
(`~typesafe/jev-latest`, OpenRouter Decisions API) and auto-approves only
what the configured category allowlist permits. Everything else falls
through to the normal permission prompt. Never hard-denies.

## Pipeline

1. **Static risk gate** (deterministic, no API call): `sudo`, `rm -rf`,
   force-push/hard-reset, publish/deploy verbs, subshells/eval/quoted-shell
   handoffs, obfuscated command starts. A match skips Jev and prompts.
   This list is the security boundary, not Jev.
2. **Jev scoring**: one Decisions call, 10 Noul questions, worst-case
   ("any part of the command") semantics. Flags: `read_only`, `write_safe`,
   `test`, `install`, `network`, `background`, `interactive`, `destructive`,
   `expose_sensitive`, plus `serves_task` (only when a task/description is
   present).
3. **Policy**: allow iff `serves_task` clears its threshold, nothing fired
   that is outside `CRUSH_AUTONOMY`, and at least one category fired
   (nothing fired = unclassifiable = prompt). `interactive` is never
   enterable in the allowlist.
   - `background` in the allowlist means "allowed *as a job*": the hook
     rewrites `run_in_background: true` via `updated_input` and adds
     context pointing at `job_output`/`job_kill`.
   - On allow, context nudges the model toward the built-in view/grep/glob
     and edit/write tools when the bash command duplicates them.

## Config

| Env var | Default | Meaning |
|---|---|---|
| `CRUSH_AUTONOMY` | `read_only` | Comma list of auto-approvable categories, e.g. `read_only,test` |
| `JEV_SERVES_TASK_MIN` | `0.9` | Minimum `serves_task` score |
| `JEV_FLAG_THRESHOLD` | `0.5` | Score at which a category flag fires |
| `JEV_MODEL` | `~typesafe/jev-latest` | Jev model slug |
| `JEV_TIMEOUT_S` | `10` | Decisions API timeout |
| `OPENROUTER_API_KEY` | — | From env, or `jev/.env` fallback (git-ignored) |

## Usage

- Registered in `../crush.json` (matcher `^bash$`, 20s timeout).
- Try scores without a live session:
  `uv run --no-project jev/eval.py read_only,test`
- Every decision is appended to `jev/jev.log` (JSONL, includes scores and
  `usage.cost`).
