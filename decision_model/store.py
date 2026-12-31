"""SQLite log of decisions, one row per evaluated command.

Lives in `~/.local/state/crush-auto-accept-bash/decisions.db`. Every value
that repeats is stored as an integer that points at a small lookup table,
so the database itself refuses a value that is not on the list. `outcome`,
`method`, `gate_rule`, `flag` and `user_decision` are enums: their values
are fixed in this file and the caller passes the gate rules. `model`,
`question_text`, `session` and `project` are lookup tables that grow as
new values appear.
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

STATE_DIR = Path.home() / ".local" / "state" / "crush-auto-accept-bash"
DB_PATH = STATE_DIR / "decisions.db"
SCHEMA_VERSION = 1
LOCK_WAIT_S = 5.0

OUTCOMES = ("allow", "prompt")
METHODS = ("gate", "model", "no-key", "error")
USER_DECISIONS = ("granted", "denied", "cancelled")

ENUM_TABLES = ("outcome", "method", "gate_rule", "flag", "user_decision")
LOOKUP_TABLES = ENUM_TABLES + ("model", "question_text", "session", "project")

SCHEMA = """
CREATE TABLE IF NOT EXISTS outcome (id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS method (id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS gate_rule (id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS flag (id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS user_decision (id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS model (id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS question_text (
    id INTEGER PRIMARY KEY,
    hash TEXT NOT NULL UNIQUE,
    text TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS session (id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS project (id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS decision (
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL,
    schema_version INTEGER NOT NULL DEFAULT 1,
    session_id INTEGER REFERENCES session(id),
    project_id INTEGER REFERENCES project(id),
    tool_use_id TEXT,
    command TEXT NOT NULL,
    description TEXT,
    method_id INTEGER NOT NULL REFERENCES method(id),
    outcome_id INTEGER NOT NULL REFERENCES outcome(id),
    gate_rule_id INTEGER REFERENCES gate_rule(id),
    model_requested_id INTEGER REFERENCES model(id),
    model_resolved_id INTEGER REFERENCES model(id),
    provider TEXT,
    question_id INTEGER REFERENCES question_text(id),
    scores TEXT NOT NULL,
    fired TEXT NOT NULL,
    reasons TEXT NOT NULL,
    autonomy TEXT NOT NULL,
    latency_ms INTEGER,
    api_decision_id TEXT,
    input_tokens INTEGER,
    output_tokens INTEGER,
    cost REAL,
    user_decision_id INTEGER REFERENCES user_decision(id),
    user_decision_ts TEXT
);
CREATE INDEX IF NOT EXISTS decision_tool_use_id ON decision(tool_use_id);
CREATE INDEX IF NOT EXISTS decision_session_id ON decision(session_id);
CREATE INDEX IF NOT EXISTS decision_ts ON decision(ts);
"""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def connect() -> sqlite3.Connection:
    """Open the log database, creating it and its tables on first use."""
    STATE_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    conn = sqlite3.connect(DB_PATH, timeout=LOCK_WAIT_S)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA)
    try:
        os.chmod(DB_PATH, 0o600)
    except OSError:
        pass
    return conn


def seed_enums(conn: sqlite3.Connection, gate_rules: tuple[str, ...]) -> None:
    """Insert the fixed enum values that do not exist yet."""
    for table, keys in (
        ("outcome", OUTCOMES),
        ("method", METHODS),
        ("gate_rule", gate_rules),
        ("user_decision", USER_DECISIONS),
    ):
        conn.executemany(f"INSERT OR IGNORE INTO {table}(key) VALUES (?)", [(key,) for key in keys])


def lookup_id(conn: sqlite3.Connection, table: str, key: str | None) -> int | None:
    """The id of `key` in a lookup table, inserting it first when the table
    is allowed to grow. None for a missing key."""
    if key is None:
        return None
    if table not in LOOKUP_TABLES:
        raise ValueError(f"unknown lookup table: {table}")
    conn.execute(f"INSERT OR IGNORE INTO {table}(key) VALUES (?)", (key,))
    row = conn.execute(f"SELECT id FROM {table} WHERE key = ?", (key,)).fetchone()
    return int(row["id"]) if row else None


def question_id(conn: sqlite3.Connection, question_hash: str | None, text: str | None) -> int | None:
    if not question_hash:
        return None
    conn.execute(
        "INSERT OR IGNORE INTO question_text(hash, text) VALUES (?, ?)",
        (question_hash, text),
    )
    row = conn.execute(
        "SELECT id FROM question_text WHERE hash = ?", (question_hash,)
    ).fetchone()
    return int(row["id"])


def record(verdict: Any, gate_rules: tuple[str, ...]) -> int | None:
    """Append one decision row. Returns the row id, or None when the write
    failed: the log must never break the hook."""
    try:
        with connect() as conn:
            seed_enums(conn, gate_rules)
            autonomy = json.dumps(verdict.autonomy)
            cursor = conn.execute(
                """
                INSERT INTO decision (
                    ts, schema_version, session_id, project_id, tool_use_id,
                    command, description, method_id, outcome_id, gate_rule_id,
                    model_requested_id, model_resolved_id, provider, question_id,
                    scores, fired, reasons, autonomy, latency_ms, api_decision_id,
                    input_tokens, output_tokens, cost
                ) VALUES (
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                )
                """,
                (
                    utc_now(),
                    SCHEMA_VERSION,
                    lookup_id(conn, "session", verdict.session_id),
                    lookup_id(conn, "project", verdict.project),
                    verdict.tool_use_id,
                    verdict.command,
                    verdict.task,
                    lookup_id(conn, "method", verdict.method),
                    lookup_id(conn, "outcome", verdict.outcome),
                    lookup_id(conn, "gate_rule", verdict.gate),
                    lookup_id(conn, "model", verdict.model_requested),
                    lookup_id(conn, "model", verdict.model_resolved),
                    verdict.provider,
                    question_id(conn, verdict.question_hash, verdict.question_text),
                    json.dumps(verdict.scores),
                    json.dumps(verdict.fired),
                    json.dumps(verdict.reasons),
                    autonomy,
                    verdict.latency_ms,
                    verdict.api_decision_id,
                    verdict.usage.input_tokens if verdict.usage else None,
                    verdict.usage.output_tokens if verdict.usage else None,
                    verdict.usage.cost if verdict.usage else None,
                ),
            )
            row_id = cursor.lastrowid
            return int(row_id) if row_id is not None else None
    except sqlite3.Error as exc:
        print(f"decision-model: logging failed: {exc}", file=sys.stderr)
        return None


def record_user_decision(tool_use_id: str, decision: str) -> int | None:
    """Store what the user chose at the permission prompt for one tool call.
    Returns the number of rows updated, or None when the write failed."""
    if decision not in USER_DECISIONS:
        return None
    try:
        with connect() as conn:
            seed_enums(conn, ())
            cursor = conn.execute(
                """
                UPDATE decision
                SET user_decision_id = ?, user_decision_ts = ?
                WHERE tool_use_id = ? AND user_decision_id IS NULL
                """,
                (lookup_id(conn, "user_decision", decision), utc_now(), tool_use_id),
            )
            return cursor.rowcount
    except sqlite3.Error as exc:
        print(f"decision-model: logging failed: {exc}", file=sys.stderr)
        return None


def fetch(
    session: str | None = None,
    project: str | None = None,
    last: int | None = None,
) -> list[dict[str, Any]]:
    """Decision rows with lookup ids resolved to their keys, oldest first."""
    clauses, params = [], []
    if session:
        clauses.append("s.key = ?")
        params.append(session)
    if project:
        clauses.append("p.key = ?")
        params.append(project)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    limit = "LIMIT ?" if last else ""
    if last:
        params.append(last)
    query = f"""
        SELECT * FROM (
            SELECT
                d.id, d.ts, s.key AS session, p.key AS project, d.tool_use_id,
                d.command, d.description, m.key AS method, o.key AS outcome,
                g.key AS gate, mr.key AS model_requested, mv.key AS model_resolved,
                d.provider, d.scores, d.fired, d.reasons, d.autonomy, d.latency_ms,
                d.api_decision_id, d.cost, u.key AS user_decision
            FROM decision d
            JOIN method m ON m.id = d.method_id
            JOIN outcome o ON o.id = d.outcome_id
            LEFT JOIN gate_rule g ON g.id = d.gate_rule_id
            LEFT JOIN model mr ON mr.id = d.model_requested_id
            LEFT JOIN model mv ON mv.id = d.model_resolved_id
            LEFT JOIN session s ON s.id = d.session_id
            LEFT JOIN project p ON p.id = d.project_id
            LEFT JOIN user_decision u ON u.id = d.user_decision_id
            {where}
            ORDER BY d.id DESC
            {limit}
        ) ORDER BY id ASC
    """
    try:
        with connect() as conn:
            rows = [dict(row) for row in conn.execute(query, params)]
    except sqlite3.Error as exc:
        print(f"decision-model: cannot read {DB_PATH}: {exc}", file=sys.stderr)
        return []
    for row in rows:
        for column in ("scores", "fired", "reasons", "autonomy"):
            row[column] = json.loads(row[column])
    return rows
