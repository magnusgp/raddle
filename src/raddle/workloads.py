"""Workload options, the queue and session names.

The agent talks to Raddle through two fenced JSON blocks in its message. A
``raddle-workloads`` block offers one to four workloads. A ``raddle-result``
block closes a workload with its outcome and a short name for the session.
Raddle strips both blocks before it shows the message.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field, fields
from typing import Any

MAX_OPTIONS = 4
RUNTIME_KINDS = ("measured", "estimated", "unknown")
PROBE_NOTE = "synthetic probe, not the benchmark baseline"

OPTIONS_TAG = "raddle-workloads"
RESULT_TAG = "raddle-result"

# Queue states
QUEUED = "queued"
RUNNING = "running"
DONE = "done"
FAILED = "failed"
SKIPPED = "skipped"

_BLOCK = re.compile(r"```(?P<tag>raddle-[a-z]+)[ \t]*\n(?P<body>.*?)\n[ \t]*```", re.S)
_GENERIC = {
    "session",
    "workload",
    "workloads",
    "report",
    "result",
    "results",
    "raddle",
    "final",
    "run",
    "test",
    "untitled",
}
_STOP = {
    "a", "an", "the", "in", "on", "of", "for", "to", "and", "with", "my", "this",
    "that", "it", "is", "at", "by", "from", "uv", "run", "python", "python3", "py",
    "please", "make", "faster", "speed", "up", "accelerate",
}  # fmt: skip


def split_block(message: str, tag: str) -> tuple[Any, str]:
    """Return the JSON of the last ``tag`` block, and the message without blocks."""
    value: Any = None
    for match in _BLOCK.finditer(message):
        if match["tag"] == tag:
            try:
                value = json.loads(match["body"])
            except ValueError:
                value = None
    stripped = _BLOCK.sub("", message)
    return value, re.sub(r"\n{3,}", "\n\n", stripped).strip()


@dataclass(frozen=True)
class Option:
    name: str
    runs: str  # what will run
    why: str  # why it matters
    rank: str = ""  # one line on the ranking
    seconds: float | None = None
    kind: str = "unknown"  # measured | estimated | unknown
    basis: str = ""  # why the estimate is believable, in one line
    probe_seconds: float | None = None  # a short synthetic run, not the baseline
    probe: str = ""  # what the probe covered

    @classmethod
    def from_dict(cls, data: object) -> Option | None:
        if not isinstance(data, dict):
            return None
        try:
            seconds = data.get("seconds")
            return cls(
                str(data["name"]),
                str(data["runs"]),
                str(data.get("why", "")),
                str(data.get("rank", "")),
                float(seconds) if isinstance(seconds, int | float) else None,
                str(data.get("kind", "unknown")),
                str(data.get("basis", "")),
                float(probe)
                if isinstance(probe := data.get("probe_seconds"), int | float)
                else None,
                str(data.get("probe", "")),
            )
        except (KeyError, TypeError, ValueError):
            return None

    @property
    def runtime(self) -> str:
        """The full-run time and how Raddle knows it. A probe is kept apart."""
        if self.seconds is None or self.kind == "unknown":
            text = "unknown"
        else:
            value = (
                f"{self.seconds:.1f} s"
                if self.seconds < 90
                else f"{self.seconds / 60:.1f} min"
            )
            text = f"{value} ({self.kind})"
        return text

    @property
    def probe_line(self) -> str:
        if self.probe_seconds is None:
            return ""
        scope = f" of {self.probe}" if self.probe else ""
        return f"Probe: {_short(self.probe_seconds)}{scope} ({PROBE_NOTE})"


def _short(seconds: float) -> str:
    return f"{seconds * 1000:.0f} ms" if seconds < 1 else f"{seconds:.1f} s"


def _line(value: object, limit: int) -> str:
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def parse_options(message: str) -> tuple[list[Option], str]:
    """Options in the agent's ranking order, and the message without the block."""
    data, shown = split_block(message, OPTIONS_TAG)
    if isinstance(data, dict):
        data = data.get("options")
    options: list[Option] = []
    for item in data if isinstance(data, list) else []:
        if not isinstance(item, dict):
            continue
        name = _line(item.get("name"), 40)
        runs = _line(item.get("runs"), 200)
        if not name or not runs:
            continue
        seconds = item.get("seconds")
        valid = (
            isinstance(seconds, int | float)
            and not isinstance(seconds, bool)
            and seconds >= 0
        )
        kind = _line(item.get("kind"), 12)
        basis = _line(item.get("basis"), 160)
        if not valid:
            kind = "unknown"
        elif kind not in ("measured", "estimated"):
            kind = "estimated"  # never claim a measurement the agent did not label
        if kind == "estimated" and not basis:
            kind = "unknown"  # an estimate without a stated basis is a guess
        probe = item.get("probe_seconds")
        probed = (
            isinstance(probe, int | float)
            and not isinstance(probe, bool)
            and probe >= 0
        )
        options.append(
            Option(
                name,
                runs,
                _line(item.get("why"), 200),
                _line(item.get("rank"), 120),
                float(seconds) if valid and isinstance(seconds, int | float) else None,
                kind,
                basis if kind == "estimated" else "",
                float(probe) if probed and isinstance(probe, int | float) else None,
                _line(item.get("probe_scope"), 100) if probed else "",
            )
        )
    return options[:MAX_OPTIONS], shown


def parse_result(message: str) -> tuple[dict[str, Any] | None, str]:
    data, shown = split_block(message, RESULT_TAG)
    return (data if isinstance(data, dict) else None), shown


@dataclass
class Item:
    """One workload in the queue, saved in the receipt."""

    name: str
    runs: str = ""
    why: str = ""
    status: str = QUEUED
    started_epoch: float = 0.0
    reference: str = ""  # reference revision when the workload started
    rebaselined: bool = False
    earlier_files: list[str] = field(default_factory=list)
    note: str = ""
    campaigns: list[str] = field(default_factory=list)  # ledger campaigns it owns
    results: list[dict[str, Any]] = field(default_factory=list)
    snapshot: dict[str, str] | None = None  # project files when it started
    round: int = 1

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: object) -> Item | None:
        if not isinstance(data, dict) or not isinstance(data.get("name"), str):
            return None
        known = {item.name for item in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in known})


def slug(text: str, limit: int = 32) -> str:
    words = re.findall(r"[a-z0-9]+", text.lower())
    return "-".join(words)[:limit].strip("-")


def fallback_name(workload: str) -> str:
    """A deterministic short name, for example ``sleep-workload``."""
    tokens = [
        word
        for chunk in workload.split()
        if not chunk.startswith("-")
        for word in re.findall(r"[a-z0-9]+", chunk.rsplit("/", 1)[-1].lower())
    ]
    words = [word for word in tokens if word not in _STOP][:2]
    return "-".join(words)[:32].strip("-") or "workload"


def useful_name(name: object) -> str:
    """A slug for the agent's name, or an empty string when it says nothing."""
    if not isinstance(name, str):
        return ""
    value = slug(name)
    words = value.split("-")
    if not value or len(value) < 3 or all(word in _GENERIC for word in words):
        return ""
    return value


def session_name(items: list[Item], workload: str, stamp: str) -> str:
    """The name from the selected workloads. Deterministic."""
    if items:
        first = slug(items[0].name) or fallback_name(items[0].runs)
        return first if len(items) == 1 else f"{first}-plus-{len(items) - 1}"
    if workload.strip():
        return fallback_name(workload)
    return f"session-{stamp[:8]}" if stamp else "session"
