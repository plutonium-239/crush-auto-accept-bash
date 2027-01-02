"""Settings for the hooks, read from the user's config file.

The file is `~/.config/crush-auto-accept-bash/config.toml`. A
missing or invalid value falls back to its default with a warning on
stderr, so the hook never fails on its own settings.
"""
from __future__ import annotations

import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

CONFIG_DIR = Path.home() / ".config" / "crush-auto-accept-bash"
CONFIG_PATH = CONFIG_DIR / "config.toml"
AUTONOMY_DEFAULT = "read_only"


@dataclass(frozen=True)
class Settings:
    api_key: str | None = None
    model: str = "~typesafe/jev-latest"
    flag_threshold: float = 0.5
    serves_task_min: float = 0.9
    timeout_s: float = 3.0
    autonomy: frozenset[str] = frozenset({AUTONOMY_DEFAULT})
    decisions_url: str = "https://openrouter.ai/api/v1/decisions"


def text_or_none(value: object) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _number(data: dict, name: str, default: float) -> float:
    value = data.get(name, default)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    print(f"decision-model: {name} is not a number, using {default}", file=sys.stderr)
    return default


def _text(data: dict, name: str, default: str) -> str:
    value = data.get(name, default)
    if isinstance(value, str) and value.strip():
        return value
    print(f"decision-model: {name} is not set, using {default!r}", file=sys.stderr)
    return default


def load_settings(path: Path = CONFIG_PATH) -> Settings:
    try:
        data = tomllib.loads(path.read_text())
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        print(f"decision-model: cannot read {path}: {exc}", file=sys.stderr)
        return Settings()
    key = text_or_none(data.get("openrouter_api_key"))
    raw_autonomy = data.get("autonomy", [AUTONOMY_DEFAULT])
    autonomy = (
        frozenset(part.strip() for part in raw_autonomy if isinstance(part, str) and part.strip())
        if isinstance(raw_autonomy, list)
        else frozenset({AUTONOMY_DEFAULT})
    )
    return Settings(
        api_key=key,
        model=_text(data, "model", "~typesafe/jev-latest"),
        flag_threshold=_number(data, "flag_threshold", 0.5),
        serves_task_min=_number(data, "serves_task_min", 0.9),
        timeout_s=_number(data, "timeout_s", 3.0),
        autonomy=autonomy,
        decisions_url=_text(data, "decisions_api_url", "https://openrouter.ai/api/v1/decisions")
    )
