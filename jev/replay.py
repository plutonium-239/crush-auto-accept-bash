# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Print jev JSONL logs from stdin in the eval report format.

Usage:
  cat jev/jev.log | uv run jev/replay.py [--scores]
  crush ... | uv run jev/replay.py
"""
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import eval as ev  # noqa: E402  (print helpers)
import hook  # noqa: E402


def load_entries(stream) -> list[dict]:
    entries = []
    for line in stream:
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            print("replay: skipping malformed line", file=sys.stderr)
            continue
        if isinstance(entry, dict):
            entries.append(entry)
    return entries


def main() -> None:
    show_scores = "--scores" in sys.argv
    entries = load_entries(sys.stdin)
    outcomes = Counter(entry.get("outcome") for entry in entries)
    header = ", ".join(f"{count} {name}" for name, count in outcomes.most_common())
    print()
    print(ev.dim(f"{len(entries)} entries · {header}"))
    for entry in entries:
        verdict = hook.Verdict.from_log(entry)
        allowed = set(entry.get("autonomy") or [])
        print()
        ev.print_result(verdict, allowed, show_scores)
    cost = sum((entry.get("usage") or {}).get("cost") or 0.0 for entry in entries)
    latencies = [
        entry["latency_ms"] for entry in entries
        if entry.get("latency_ms") is not None
    ]
    avg = sum(latencies) / len(latencies) if latencies else 0
    print()
    print(ev.dim(f"${cost:.6f} total · avg {avg:.0f}ms"))


if __name__ == "__main__":
    main()