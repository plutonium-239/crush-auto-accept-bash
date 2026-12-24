# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""PreToolUse hook for crush: scores bash commands with Jev (OpenRouter
Decisions API) and auto-approves only what the configured category allowlist
permits. Always fails open: any error, timeout, or low score leaves the normal
permission prompt untouched.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import sys
import time
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path

DECISIONS_URL = "https://openrouter.ai/api/alpha/decisions"
MODEL = os.environ.get("JEV_MODEL", "~typesafe/jev-latest")
FLAG_THRESHOLD = float(os.environ.get("JEV_FLAG_THRESHOLD", "0.5"))
SERVES_TASK_MIN = float(os.environ.get("JEV_SERVES_TASK_MIN", "0.9"))
JEV_TIMEOUT_S = float(os.environ.get("JEV_TIMEOUT_S", "10"))
AUTONOMY_DEFAULT = "read_only"


@dataclass(frozen=True)
class Noul:
    """A yes-or-no question Jev answers with a probability."""
    instructions: str
    type: str = "noul"


@dataclass(frozen=True)
class Usage:
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost: float | None = None

    @classmethod
    def parse(cls, data: object) -> Usage | None:
        if not isinstance(data, dict):
            return None

        def number(name: str, cast):
            value = data.get(name)
            return cast(value) if isinstance(value, (int, float)) else None

        return cls(
            input_tokens=number("input_tokens", int),
            output_tokens=number("output_tokens", int),
            cost=number("cost", float),
        )


@dataclass(frozen=True)
class State:
    """The evidence Jev sees: the commands plus where and why they run."""
    commands: list[str]
    project: str | None = None
    cwd: str | None = None
    task: str | None = None
    agent: str = "crush"

    def payload(self) -> dict:
        return {k: v for k, v in asdict(self).items() if v is not None}


@dataclass(frozen=True)
class JevDecision:
    """Parsed Decisions API response: one probability per asked question."""
    scores: dict[str, float]
    id: str | None = None
    usage: Usage | None = None


@dataclass
class Envelope:
    """The JSON crush reads from the hook on exit 0."""
    decision: str | None = None
    updated_input: dict | None = None
    context: list[str] = field(default_factory=list)

    def to_json(self) -> str:
        payload = {"version": 1}
        if self.decision:
            payload["decision"] = self.decision
        if self.updated_input:
            payload["updated_input"] = self.updated_input
        if self.context:
            payload["context"] = self.context
        return json.dumps(payload)


@dataclass
class Verdict:
    """Full result of evaluating one command, for logging and eval."""
    command: str
    outcome: str  # allow | prompt | risk-gate | no-key | jev-error
    scores: dict[str, float] = field(default_factory=dict)
    fired: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    envelope: Envelope | None = None
    latency_ms: int | None = None
    decision_id: str | None = None
    usage: Usage | None = None
    gate: str | None = None
    task: str | None = None

    @classmethod
    def from_log(cls, entry: dict) -> "Verdict":
        """Rebuild a Verdict from one jev.log JSONL entry (envelope is not
        logged, so it is left as None)."""
        return cls(
            command=entry.get("command", ""),
            outcome=entry.get("outcome", ""),
            scores=entry.get("scores") or {},
            fired=entry.get("fired") or [],
            reasons=entry.get("reasons") or [],
            latency_ms=entry.get("latency_ms"),
            usage=Usage.parse(entry.get("usage")),
            gate=entry.get("gate"),
            task=entry.get("task"),
        )


@dataclass(frozen=True)
class HookInput:
    """The PreToolUse payload crush sends on stdin."""
    tool_name: str | None = None
    cwd: str | None = None
    command: str | None = None
    description: str | None = None
    working_dir: str | None = None

    @classmethod
    def parse(cls, raw: str) -> HookInput | None:
        try:
            payload = json.loads(raw)
        except ValueError:
            return None
        if not isinstance(payload, dict):
            return None
        tool_input = payload.get("tool_input")
        if not isinstance(tool_input, dict):
            tool_input = {}

        def text(value: object) -> str | None:
            return value if isinstance(value, str) and value.strip() else None

        return cls(
            tool_name=text(payload.get("tool_name")),
            cwd=text(payload.get("cwd")),
            command=text(tool_input.get("command")),
            description=text(tool_input.get("description")),
            working_dir=text(tool_input.get("working_dir")),
        )


# Noul instructions. Each references fields of the `state` object sent
# alongside it. Worst-case semantics: a flag fires if ANY part of the
# command matches its description.
QUESTION_TEXT = {
    "serves_task": (
        "How accurately does `task` describe `commands`?."
    ),
    "read_only": (
        "No part of `commands` modifies persistent state: it creates, writes, or "
        "deletes no files, uses no in-place edit flags (such as sed -i), redirects "
        "no output into files, installs nothing, and starts no daemons. It only "
        "reads files or prints information. Testing for the presence of a value "
        "without printing it counts as read only."
    ),
    "write_safe": (
        "`commands` writes or creates files only inside `project` and these edits can be undone with git."
    ),
    "test": (
        "`commands` invokes a pre-defined test runner or executes tests like npm test/bun test/pytest/go test/etc. Manual one-shot test scripts are not counted."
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
        "(dev server, watch mode, http server, other daemon)."
    ),
    "interactive": (
        "`commands` would block waiting for input from the terminal (an editor, "
        "an init command without an auto-accept flag, a command that will produce a confirmation prompt)."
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
# the deterministic security boundary. Commands are tokenized with stdlib
# shlex (posix + punctuation_chars) so quoted strings and operators are
# handled correctly; RISKY patterns match the command-position text of each
# sub-command only.
SUBSHELL_RE = re.compile(r"\$\(|[<>]\(|`|\\\r?\n")
ASSIGNMENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
SEPARATOR_TOKENS = frozenset({"&&", "||", ";", "|", "&", "(", ")"})
ARGUMENT_TOKEN_RE = re.compile(r"[0-9]+(\.[0-9]+)?[smhd]?")
UV_VALUE_FLAGS = frozenset({"--with", "--package", "--with-requirements", "--python", "-p"})
KEYWORD_TOKENS = frozenset({
    "if", "then", "elif", "else", "fi", "while", "until", "do", "done",
    "for", "in", "case", "esac", "!",
})
WRAPPER_TOKENS = frozenset({
    "command", "builtin", "exec", "env", "nohup", "time", "timeout",
    "nice", "watch", "uv",
})
NPMX_TOKENS = frozenset({"npx", "bunx", "pnpx"})
RISKY = [
    ("sudo", re.compile(r"^(sudo|doas|su)\b")),
    ("shell_handoff", re.compile(r"^(bash|sh|zsh|fish|eval|xargs)\b")),
    ("interpreter_eval", re.compile(r"^(node|bun|python3?)\s+(-\S+\s+)*(-c|-e|-p|--eval)\b")),
    ("recursive_delete", re.compile(r"^rm\s+(-\S*[rRf]\S*\s+)+")),
    ("git_destructive", re.compile(r"^git\b.*\b(push|reset\s+--hard|clean\s+-\S*[fd]|branch\s+-D)\b")),
    ("package_publish", re.compile(r"^(npm|pnpm|yarn|bun)\s+publish\b")),
    ("deploy", re.compile(r"^(wrangler|vercel|fly|flyctl)\s+deploy\b|^terraform\s+(apply|destroy)\b|^kubectl\s+(delete|apply)\b")),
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


def autonomy() -> set[str]:
    raw = os.environ.get("CRUSH_AUTONOMY", AUTONOMY_DEFAULT)
    return {part.strip() for part in raw.split(",") if part.strip()}


def command_position(tokens: list[str]) -> list[str]:
    """Strip leading env assignments, shell keywords, wrapper prefixes, and
    wrapper arguments (flags, durations) so RISKY patterns see the program
    and its arguments. Known gap: wrapper flags with bare values (env -u X)."""
    out = list(tokens)
    while len(out) > 1:
        first = out[0]
        if first == "uv" and out[1] == "run":
            out = out[2:]
            index = 0
            while index < len(out):
                if out[index] in UV_VALUE_FLAGS and index + 1 < len(out):
                    index += 2
                elif out[index].startswith("-"):
                    index += 1
                else:
                    break
            out = out[index:]
        elif first in NPMX_TOKENS:
            out = out[1:]
            while len(out) > 1 and out[0].startswith("-"):
                out = out[1:]
        elif first in KEYWORD_TOKENS or first in WRAPPER_TOKENS:
            out = out[1:]
        elif ASSIGNMENT_RE.match(first):
            out = out[1:]
        elif first.startswith("-") or ARGUMENT_TOKEN_RE.fullmatch(first):
            out = out[1:]
        elif "/" in first and first.rsplit("/", 1)[-1] in WRAPPER_TOKENS:
            out = out[1:]
        else:
            break
    return out


def gate_violation(command: str) -> str | None:
    """First static-gate rule the command violates, or None if it passes.
    Rule names land in jev.log as the `gate` field on risk-gate entries."""
    if SUBSHELL_RE.search(command):
        return "subshell"
    for line in command.split("\n"):
        try:
            tokens = list(shlex.shlex(line, posix=True, punctuation_chars=True))
        except ValueError:
            return "unparseable"
        subcommands = [[]]
        for token in tokens:
            if token in SEPARATOR_TOKENS:
                subcommands.append([])
            else:
                subcommands[-1].append(token)
        for subcommand in subcommands:
            program = command_position(subcommand)
            if not program:
                continue
            texts = [" ".join(program)]
            if "/" in program[0]:
                head, *rest = program
                texts.append(" ".join([head.rsplit("/", 1)[-1], *rest]))
            for text in texts:
                for name, pattern in RISKY:
                    if pattern.match(text):
                        return name
    return None


def risk_gate(command: str) -> bool:
    return gate_violation(command) is not None


def build_questions(task: str | None) -> dict[str, Noul]:
    return {
        key: Noul(instructions=instructions)
        for key, instructions in QUESTION_TEXT.items()
        if key != "serves_task" or task
    }


def call_jev(state: State, questions: dict[str, Noul], key: str) -> JevDecision | None:
    body = json.dumps({
        "model": MODEL,
        "state": state.payload(),
        "questions": {
            name: {"type": question.type, "instructions": question.instructions}
            for name, question in questions.items()
        },
    }).encode()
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
    answers = payload.get("answers")
    if not isinstance(answers, dict):
        print("jev hook: response has no answers object", file=sys.stderr)
        return None
    scores = {}
    for name in questions:
        answer = answers.get(name)
        value = answer.get("noul") if isinstance(answer, dict) else None
        if not isinstance(value, (int, float)) or not 0.0 <= value <= 1.0:
            print(f"jev hook: missing or invalid score for {name}", file=sys.stderr)
            return None
        scores[name] = float(value)
    decision_id = payload.get("id")
    return JevDecision(
        scores=scores,
        id=str(decision_id) if decision_id else None,
        usage=Usage.parse(payload.get("usage")),
    )


def build_envelope(command: str, fired: list[str], allowed: set[str]) -> Envelope:
    envelope = Envelope(decision="allow")
    if "background" in fired and "background" in allowed:
        envelope.updated_input = {"run_in_background": True}
        envelope.context.append(
            "Command judged long-running; it was started as a background job. "
            "Use job_output and job_kill to manage it instead of waiting on it."
        )
    if "read_only" in fired and READ_TOOL_RE.search(command):
        envelope.context.append(
            "Tip: for reading and searching files, prefer the built-in view, "
            "grep, and glob tools over bash commands."
        )
    if "write_safe" in fired and WRITE_TOOL_RE.search(command):
        envelope.context.append(
            "Tip: for editing files, prefer the built-in edit and write "
            "tools over shell text manipulation."
        )
    return envelope


def evaluate(command: str, task: str | None, project: str | None, cwd: str | None) -> Verdict:
    started = time.monotonic()
    violation = gate_violation(command)
    if violation:
        return Verdict(command=command, outcome="risk-gate", gate=violation, task=task)
    key = api_key()
    if not key:
        return Verdict(command=command, outcome="no-key", task=task)

    state = State(commands=[command], project=project or cwd, cwd=cwd, task=task)
    questions = build_questions(task)
    decision = call_jev(state, questions, key)
    if decision is None:
        return Verdict(command=command, outcome="jev-error", task=task)

    scores = decision.scores
    fired = sorted(
        flag for flag, value in scores.items()
        if flag not in ("serves_task", "interactive") and value >= FLAG_THRESHOLD
    )

    allowed = autonomy()
    reasons = []
    if "serves_task" in scores and scores["serves_task"] < SERVES_TASK_MIN:
        reasons.append(f"serves_task {scores['serves_task']:.2f} < {SERVES_TASK_MIN}")
    if "interactive" in scores and scores["interactive"] >= FLAG_THRESHOLD:
        reasons.append("interactive")
    if not fired:
        reasons.append("nothing fired (unclassifiable)")
    outside = [flag for flag in fired if flag not in allowed]
    if outside:
        reasons.append("flags outside autonomy: " + ",".join(outside))

    verdict = Verdict(
        command=command,
        outcome="prompt",
        scores=scores,
        fired=fired,
        reasons=reasons,
        decision_id=decision.id,
        usage=decision.usage,
        latency_ms=int((time.monotonic() - started) * 1000),
        task=task,
    )
    if not reasons:
        verdict.outcome = "allow"
        verdict.envelope = build_envelope(command, fired, allowed)
    return verdict


def log_result(verdict: Verdict) -> None:
    entry = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "command": verdict.command,
        "task": verdict.task,
        "outcome": verdict.outcome,
        "scores": verdict.scores,
        "fired": verdict.fired,
        "gate": verdict.gate,
        "autonomy": sorted(autonomy()),
        "reasons": verdict.reasons,
        "latency_ms": verdict.latency_ms,
        "usage": asdict(verdict.usage) if verdict.usage else None,
    }
    entry = {name: value for name, value in entry.items() if value}
    try:
        log_path = Path(__file__).resolve().parent / "jev.log"
        with log_path.open("a") as handle:
            handle.write(json.dumps(entry) + "\n")
    except OSError as exc:
        print(f"jev hook: logging failed: {exc}", file=sys.stderr)


def main() -> None:
    load_dotenv()
    hook_input = HookInput.parse(sys.stdin.read())
    if hook_input is None or hook_input.tool_name != "bash" or not hook_input.command:
        print("{}")
        return
    cwd = hook_input.cwd or os.environ.get("CRUSH_CWD")
    try:
        verdict = evaluate(
            hook_input.command, hook_input.description, hook_input.working_dir, cwd
        )
        log_result(verdict)
        print(verdict.envelope.to_json() if verdict.envelope else "{}")
    except Exception as exc:  # noqa: BLE001 - hook must never break the tool call
        print(f"jev hook: unexpected failure: {exc}", file=sys.stderr)
        print("{}")


if __name__ == "__main__":
    main()
