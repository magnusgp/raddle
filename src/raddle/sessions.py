"""Saved sessions in this repository.

Each session is one receipt, ``.raddle/sessions/<id>.json``. The file name is
the stable session ID. The name that people see is a separate field, and the
agent's own conversation ID is saved next to it. Receipts from earlier releases
have no name, so a name is derived when one is missing.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from raddle.workloads import DONE, SKIPPED, fallback_name


@dataclass(frozen=True)
class Saved:
    path: Path
    data: dict[str, Any]

    @property
    def stamp(self) -> str:
        """The stable session ID."""
        return self.path.stem

    @property
    def name(self) -> str:
        value = self.data.get("name")
        if isinstance(value, str) and value:
            return value
        workload = self.data.get("workload")
        if isinstance(workload, str) and workload.strip():
            return fallback_name(workload)
        return f"session-{self.stamp[:8]}"

    @property
    def agent(self) -> str:
        value = self.data.get("agent")
        return value if isinstance(value, str) and value else "?"

    @property
    def provider_session(self) -> str:
        value = self.data.get("agent_session")
        return value if isinstance(value, str) else ""

    @property
    def updated(self) -> float:
        value = self.data.get("updated_epoch")
        if isinstance(value, int | float) and not isinstance(value, bool):
            return float(value)
        try:
            return self.path.stat().st_mtime
        except OSError:
            return 0.0

    @property
    def resumable(self) -> bool:
        return bool(self.provider_session)

    @property
    def date(self) -> str:
        return datetime.fromtimestamp(self.updated).strftime("%Y-%m-%d %H:%M")

    @property
    def status(self) -> str:
        state = self.data.get("state")
        base = "interrupted" if state == "running" else "finished"
        queue = [q for q in self.data.get("queue", []) if isinstance(q, dict)]
        if len(queue) > 1:
            closed = sum(
                1 for q in queue if q.get("status") in (DONE, SKIPPED, "failed")
            )
            return f"{base} · {closed} of {len(queue)} workloads"
        return base


def list_sessions(root: Path) -> list[Saved]:
    """Every readable receipt, most recently active first."""
    found: list[Saved] = []
    for path in (root / ".raddle" / "sessions").glob("*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            found.append(Saved(path, data))
    return sorted(found, key=lambda item: (item.updated, item.stamp), reverse=True)


def resumable(root: Path) -> list[Saved]:
    return [item for item in list_sessions(root) if item.resumable]


def last_resumable(root: Path) -> Saved | None:
    """The most recently active session that has a conversation to continue."""
    found = resumable(root)
    return found[0] if found else None


def picker_label(item: Saved, width: int = 24) -> str:
    """Name first, then date, agent and status."""
    name = item.name if len(item.name) <= width else item.name[: width - 1] + "…"
    return f"{name:<{width}}  {item.date}  {item.agent:<7}  {item.status}"
