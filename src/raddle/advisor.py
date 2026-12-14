"""The Claude Advisor setting, read from Claude Code's own settings files.

Raddle reads one field, ``advisorModel``, and nothing else. It follows Claude
Code's order: managed settings, then the project's local file, the project file
and the user file. ``CLAUDE_CONFIG_DIR`` moves the user file. The value is a
model name. It is shown on screen only. Credentials and other settings are never
read into a variable, logged or saved.
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

FIELD = "advisorModel"
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/\[\]-]{0,63}")


@dataclass(frozen=True)
class Setting:
    value: str = ""  # a model name, or "" when none was found
    source: str = ""  # managed | local | project | user


def _managed() -> Path:
    if sys.platform == "darwin":
        return Path("/Library/Application Support/ClaudeCode/managed-settings.json")
    return Path("/etc/claude-code/managed-settings.json")


def _files(root: Path, env: Mapping[str, str]) -> list[tuple[str, Path]]:
    config = Path(env.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    return [
        ("managed", _managed()),
        ("local", root / ".claude" / "settings.local.json"),
        ("project", root / ".claude" / "settings.json"),
        ("user", config / "settings.json"),
    ]


def _field(path: Path) -> str:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    value = data.get(FIELD) if isinstance(data, dict) else None
    return value if isinstance(value, str) and _NAME.fullmatch(value) else ""


def resolve(root: Path, env: Mapping[str, str] | None = None) -> Setting:
    """The first file in Claude Code's order that sets the Advisor."""
    for source, path in _files(root, env if env is not None else os.environ):
        value = _field(path)
        if value:
            return Setting(value, source)
    return Setting()


def status(setting: Setting, supported: bool, chosen: str = "") -> str:
    """One line for the screen. It says what Raddle knows and what it cannot."""
    if chosen:
        return f"{chosen} · chosen in Raddle"
    if not setting.value:
        return "Use Claude Code default · setting unavailable to Raddle"
    name = setting.value[:1].upper() + setting.value[1:]
    if supported:
        return f"Use Claude Code setting · {name}"
    return f"Configured: {name} · availability unverified"
