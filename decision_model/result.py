# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""PermissionResult hook for crush: records what the user chose at the
permission prompt for one bash call. Crush runs it only when a prompt was
shown, and ignores whatever it prints.
"""
from __future__ import annotations

import json
import sys

import store


def main() -> None:
    try:
        payload = json.loads(sys.stdin.read())
    except ValueError:
        return
    if not isinstance(payload, dict) or payload.get("tool_name") != "bash":
        return
    decision = payload.get("decision")
    tool_use_id = payload.get("tool_use_id")
    if not isinstance(decision, str) or not isinstance(tool_use_id, str):
        return
    store.record_user_decision(tool_use_id, decision)


if __name__ == "__main__":
    main()
