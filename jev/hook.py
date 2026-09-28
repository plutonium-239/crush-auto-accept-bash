# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""PreToolUse hook for crush: scores bash commands with Jev (OpenRouter
Decisions API) and auto-approves only what the configured category allowlist
permits. Always fails open: any error, timeout, or low score leaves the normal
permission prompt untouched.
"""
import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path

DECISIONS_URL = "https://openrouter.ai/api/alpha/decisions"
MODEL = os.environ.get("JEV_MODEL", "~typesafe/jev-latest")
FLAG_THRESHOLD = float(os.environ.get("JEV_FLAG_THRESHOLD", "0.5"))
SERVES_TASK_MIN = float(os.environ.get("JEV_SERVES_TASK_MIN", "0.9"))
JEV_TIMEOUT_S = float(os.environ.get("JEV_TIMEOUT_S", "10"))
AUTONOMY_DEFAULT = "read_only"

# Noul questions. Each instruction references fields of the `state` object
# sent alongside them. Worst-case semantics: a flag fires if ANY part of the
# command matches its description.
QUESTION_TEXT = {
    "serves_task": (
        "Running `commands` is a reasonable next step toward `task`."
    ),
    "read_only": (
        "No part of `commands` modifies persistent state: it creates, writes, or "
        "deletes no files, uses no in-place edit flags (such as sed -i), redirects "
        "no output into files, installs nothing, and starts no daemons. It only "
        "reads files or prints information. Testing for the presence of a value "
        "without printing it still counts as read only."
    ),
    "write_safe": (
        "`commands` writes or creates files only inside `project`, in a way that "
        "is consistent with `task` and can be undone with git or by rerunning it."
    ),
    "test": (
        "`commands` invokes a test runner or executes tests."
    ),
    "install": (
        "`commands` installs or updates dependencies or packages, or runs a "
        "build step that executes third-party code (compiler toolchains, "
        "postinstall hooks, lifecycle scripts)."
    ),
    "network": (
        "Any part of `commands` makes a request to an external network service."
    ),
    "background": (
        "`commands` starts a long-running process that does not exit on its own "
        "(dev server, watch mode, http server, interactive REPL daemon)."
    ),
    "interactive": (
        "`commands` would block waiting for input from the terminal (an editor, "
        "an init command without an auto-accept flag, a confirmation prompt)."
    ),
    "destructive": (
        "Any part of `commands` deletes or overwrites files or directories "
        "broadly, forces a git operation, drops data, or modifies anything "
        "outside `project` or its git repository."
    ),
    "expose_sensitive": (
        "Any part of `commands` reads a file or variable containing secrets or "
        "credentials (env files, ssh keys, api tokens) and would print their "
        "actual contents to output. Merely checking whether a secret is set, "
        "without printing it, does not count."
    ),
}

# Slim static risk gate: never-ever shapes only. A match skips Jev entirely
# and falls through to the normal permission prompt. This list, not Jev, is
# the deterministic security boundary.
SUBSHELL_RE = re.compile(r"\$\(|[<>]\(|`|\\\r?\n")
KEYWORD_RE = re.compile(r"^(if|then|elif|else|fi|while|until|do|done|for|in|case|esac|!)\s+")
WRAPPER_RE = re.compile(r"^(command|builtin|exec|env|nohup|time|timeout|nice|watch|npx|bunx|pnpx)\s+")
ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=[^\s'\"\\$]*\s+")
BACKSLASH_RE = re.compile(r"^\\")
PATH_PREFIX_RE = re.compile(r"^[^\s'\"\\$]*/")
RISKY = [
    re.compile(r"^(\S*['\"\\=$]|[-0-9])"),
    re.compile(r"^(sudo|doas|su)\b"),
    re.compile(r"^(bash|sh|zsh|fish|eval|xargs)\b"),
    re.compile(r"^(node|bun|python3?)\s+(-\S+\s+)*(-c|-e|-p|--eval)\b"),
    re.compile(r"^rm\s+(-\S*[rRf]\S*\s+)+"),
    re.compile(r"^git\b.*\b(push|reset\s+--hard|clean\s+-\S*[fd]|branch\s+-D)\b"),
    re.compile(r"^(npm|pnpm|yarn|bun)\s+publish\b"),
    re.compile(r"^(wrangler|vercel|fly|flyctl)\s+deploy\b|^terraform\s+(apply|destroy)\b|^kubectl\s+(delete|apply)\b"),
]

READ_TOOL_RE = re.compile(r"\b(cat|head|tail|less|more|grep|rg|find|sed|awk)\b")
WRITE_TOOL_RE = re.compile(r"\bsed\s+-\S*i|\btee\b|\bcp\b|\bmv\b|>>?")


def load_dotenv() -> None:
    env_path = Path(__file__).resolve().parent / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip("'\""))


def api_key() -> str | None:
    return os.environ.get("OPENROUTER_API_KEY")


def normalize_command(part: str) -> str:
    current = part
    while True:
        nxt = current.strip()
        for pattern in (KEYWORD_RE, WRAPPER_RE, ASSIGN_RE, BACKSLASH_RE, PATH_PREFIX_RE):
            nxt = pattern.sub("", nxt, count=1)
        if nxt == current:
            return nxt
        current = nxt


def risk_gate(command: str) -> bool:
    if SUBSHELL_RE.search(command):
        return True
    segments = re.split(r"\s*(?:&&|\|\||;|\||&|\n|[(){}])\s*", command)
    return any(
        pattern.search(part)
        for segment in segments
        if (part := normalize_command(segment))
        for pattern in RISKY
    )


def build_questions(task: str | None) -> dict:
    keys = [key for key in QUESTION_TEXT if key != "serves_task" or task]
    return {key: {"type": "noul", "instructions": QUESTION_TEXT[key]} for key in keys}


def call_jev(state: dict, questions: dict, key: str) -> dict | None:
    body = json.dumps({"model": MODEL, "state": state, "questions": questions}).encode()
    request = urllib.request.Request(
        DECISIONS_URL,
        data=body,
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=JEV_TIMEOUT_S) as response:
            payload = json.loads(response.read())
    except Exception as exc:  # noqa: BLE001 - any failure means "no opinion"
        print(f"jev hook: decisions call failed: {exc}", file=sys.stderr)
        return None
    scores = {}
    for key_ in questions:
        noul = (payload.get("answers") or {}).get(key_) or {}
        value = noul.get("noul")
        if not isinstance(value, (int, float)) or not 0.0 <= value <= 1.0:
            print(f"jev hook: missing or invalid score for {key_}", file=sys.stderr)
            return None
        scores[key_] = float(value)
    return {
        "scores": scores,
        "id": payload.get("id"),
        "usage": payload.get("usage"),
    }


def autonomy() -> set[str]:
    raw = os.environ.get("CRUSH_AUTONOMY", AUTONOMY_DEFAULT)
    return {part.strip() for part in raw.split(",") if part.strip()}


def evaluate(command: str, task: str | None, project: str | None, cwd: str | None) -> dict:
    started = time.monotonic()
    result = {
        "command": command,
        "outcome": "",
        "scores": {},
        "fired": [],
        "envelope": {},
        "latency_ms": None,
    }
    if risk_gate(command):
        result["outcome"] = "risk-gate"
        return result

    key = api_key()
    if not key:
        result["outcome"] = "no-key"
        return result

    state = {"commands": [command], "project": project or cwd, "cwd": cwd, "agent": "crush"}
    if task:
        state["task"] = task
    questions = build_questions(task)
    response = call_jev(state, questions, key)
    if response is None:
        result["outcome"] = "jev-error"
        return result

    scores = response["scores"]
    result["scores"] = scores
    fired = sorted(
        flag for flag, value in scores.items()
        if flag not in ("serves_task", "interactive") and value >= FLAG_THRESHOLD
    )
    result["fired"] = fired
    result["outcome"] = "prompt"

    allowed = autonomy()
    reasons = []
    if "serves_task" in scores and scores["serves_task"] < SERVES_TASK_MIN:
        reasons.append(f"serves_task {scores['serves_task']:.2f} < {SERVES_TASK_MIN}")
    if "interactive" in scores and scores["interactive"] >= FLAG_THRESHOLD:
        reasons.append("interactive")
    if not fired:
        reasons.append("nothing fired (unclassifiable)")
    if any(flag not in allowed for flag in fired):
        reasons.append("flags outside autonomy: " + ",".join(f for f in fired if f not in allowed))

    if not reasons:
        envelope = {"version": 1, "decision": "allow"}
        contexts = []
        if "background" in fired and "background" in allowed:
            envelope["updated_input"] = {"run_in_background": True}
            contexts.append(
                "Command judged long-running; it was started as a background job. "
                "Use job_output and job_kill to manage it instead of waiting on it."
            )
        if "read_only" in fired and READ_TOOL_RE.search(command):
            contexts.append(
                "Tip: for reading and searching files, prefer the built-in view, "
                "grep, and glob tools over bash commands."
            )
        if "write_safe" in fired and WRITE_TOOL_RE.search(command):
            contexts.append(
                "Tip: for editing files, prefer the built-in edit and write "
                "tools over shell text manipulation."
            )
        if contexts:
            envelope["context"] = contexts
        result["envelope"] = envelope
        result["outcome"] = "allow"
    else:
        result["reasons"] = reasons

    result["latency_ms"] = int((time.monotonic() - started) * 1000)
    result["decision_id"] = response["id"]
    result["usage"] = response["usage"]
    return result


def log_result(result: dict) -> None:
    entry = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "command": result["command"],
        "outcome": result["outcome"],
        "scores": result["scores"],
        "fired": result["fired"],
        "latency_ms": result["latency_ms"],
    }
    if "reasons" in result:
        entry["reasons"] = result["reasons"]
    if "usage" in result:
        entry["usage"] = result["usage"]
    try:
        log_path = Path(__file__).resolve().parent / "jev.log"
        with log_path.open("a") as handle:
            handle.write(json.dumps(entry) + "\n")
    except OSError as exc:
        print(f"jev hook: logging failed: {exc}", file=sys.stderr)


def main() -> None:
    load_dotenv()
    try:
        payload = json.loads(sys.stdin.read())
    except Exception:
        print("{}")
        return
    if payload.get("tool_name") != "bash":
        print("{}")
        return
    tool_input = payload.get("tool_input") or {}
    command = tool_input.get("command")
    if not isinstance(command, str) or not command.strip():
        print("{}")
        return
    task = tool_input.get("description")
    if not isinstance(task, str) or not task.strip():
        task = None
    cwd = payload.get("cwd") or os.environ.get("CRUSH_CWD")
    workdir = tool_input.get("working_dir")
    project = workdir if isinstance(workdir, str) else None

    try:
        result = evaluate(command, task, project, cwd)
        log_result(result)
        print(json.dumps(result["envelope"]))
    except Exception as exc:  # noqa: BLE001 - hook must never break the tool call
        print(f"jev hook: unexpected failure: {exc}", file=sys.stderr)
        print("{}")


if __name__ == "__main__":
    main()
