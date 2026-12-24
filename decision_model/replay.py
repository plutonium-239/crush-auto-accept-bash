# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Summarise and reprint decisions from the SQLite log.

Usage:
  uv run --no-project decision_model/replay.py                summary of every decision
  uv run --no-project decision_model/replay.py --last 20      summary plus the last 20 rows
  uv run --no-project decision_model/replay.py --all          summary plus every row
  Add --scores for the bar chart, --session ID or --project PATH to filter.
"""
from __future__ import annotations

import argparse
import sys
from collections import Counter
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config  # noqa: E402
import eval as ev  # noqa: E402
import hook  # noqa: E402
import store  # noqa: E402


def percentile(values: list[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[round((len(ordered) - 1) * fraction)]


def print_summary(rows: list[dict]) -> None:
    outcomes = Counter(row["outcome"] for row in rows)
    methods = Counter(row["method"] for row in rows)
    scored = [row for row in rows if row["method"] == "model"]
    allowed = sum(row["outcome"] == "allow" for row in scored)
    rate = f"{100 * allowed / len(scored):.0f}%" if scored else "n/a"
    user = Counter(row["user_decision"] or "none" for row in rows)
    latencies = [row["latency_ms"] for row in scored if row["latency_ms"] is not None]
    cost = sum(row["cost"] or 0.0 for row in rows)
    models = sorted({row["model_resolved"] or "?" for row in scored})
    print()
    print(ev.dim(f"{len(rows)} decisions · {len(scored)} scored by the model · allow rate {rate}"))
    print(ev.dim("outcome: " + ", ".join(f"{count} {name}" for name, count in outcomes.most_common())))
    print(ev.dim("method: " + ", ".join(f"{count} {name}" for name, count in methods.most_common())))
    print(ev.dim("user choice at the prompt: " + ", ".join(f"{count} {name}" for name, count in user.most_common())))
    if latencies:
        print(
            ev.dim(
                f"model latency: p50 {percentile(latencies, 0.5):.0f}ms"
                f" · p90 {percentile(latencies, 0.9):.0f}ms · max {max(latencies):.0f}ms"
            )
        )
    print(ev.dim(f"models: {', '.join(models) or 'n/a'}"))
    print(ev.dim(f"${cost:.6f} total"))
    if not rows:
        return
    print(
        ev.dim(
            f"first {rows[0]['ts']} · last {rows[-1]['ts']}"
            f" · question wording {hook.QUESTION_HASH}"
        )
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Read the decision-model log.")
    parser.add_argument("--scores", action="store_true", help="print a bar chart of every score")
    parser.add_argument("--session", help="only rows from this crush session id")
    parser.add_argument("--project", help="only rows from this project path")
    parser.add_argument("--last", type=int, metavar="N", help="print the last N rows")
    parser.add_argument("--all", action="store_true", help="print every row")
    args = parser.parse_args()
    rows = store.fetch(session=args.session, project=args.project, last=args.last)
    settings = config.load_settings()
    print_summary(rows)
    if not (args.all or args.last):
        return
    shown = rows if args.all else rows[-args.last:]
    for row in shown:
        verdict = hook.Verdict.from_row(row)
        print()
        ev.print_result(
            verdict,
            set(verdict.autonomy),
            replace(settings, autonomy=frozenset(verdict.autonomy)),
            args.scores,
        )


if __name__ == "__main__":
    main()
