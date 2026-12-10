"""Read Forge ledgers for the session summary.

The summary reports only what the ledger records. It does not rerun anything.
"""

from __future__ import annotations

import json
import os
import subprocess  # nosec B404 # argv arrays only, no shell
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Experiment:
    experiment_id: str
    status: str
    accepted: bool
    median_ns: int | None
    rejection_reason: str


@dataclass(frozen=True)
class CampaignSummary:
    campaign_id: str
    scope: str
    repeat: int
    baseline_ns: int
    experiments: tuple[Experiment, ...] = field(default_factory=tuple)
    artifact: bool = False

    @property
    def best(self) -> Experiment | None:
        accepted = [e for e in self.experiments if e.accepted and e.median_ns]
        return min(accepted, key=lambda e: e.median_ns or 0, default=None)

    @property
    def speedup(self) -> float | None:
        best = self.best
        if best is None or not best.median_ns:
            return None
        return self.baseline_ns / best.median_ns


def _rows(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and isinstance(row.get("record"), dict):
            rows.append(row)
    return rows


def summarize(path: Path) -> CampaignSummary | None:
    """Summarize one ``forge.jsonl``. Return None when it has no baseline."""
    campaign: dict[str, Any] | None = None
    latest: dict[str, dict[str, Any]] = {}
    artifact = False
    for row in _rows(path):
        record = row["record"]
        if row.get("event") == "forge-campaign" and campaign is None:
            campaign = record
        elif row.get("event") == "forge-experiment":
            latest[str(record.get("experiment_id"))] = record
        elif row.get("event") == "forge-artifact":
            artifact = True
    baseline = (campaign or {}).get("baseline")
    if not isinstance(baseline, dict) or not isinstance(baseline.get("median_ns"), int):
        return None
    experiments = []
    for key, record in latest.items():
        benchmark = record.get("benchmark")
        median = benchmark.get("median_ns") if isinstance(benchmark, dict) else None
        experiments.append(
            Experiment(
                experiment_id=key,
                status=str(record.get("status", "")),
                accepted=record.get("accepted") is True,
                median_ns=median if isinstance(median, int) else None,
                rejection_reason=str(record.get("rejection_reason") or ""),
            )
        )
    return CampaignSummary(
        campaign_id=str((campaign or {}).get("campaign_id", "")),
        scope=str(baseline.get("scope", "")),
        repeat=int(baseline.get("repeat", 0)),
        baseline_ns=baseline["median_ns"],
        experiments=tuple(experiments),
        artifact=artifact,
    )


def _worktrees(root: Path) -> list[Path]:
    try:
        output = subprocess.run(  # nosec B603 B607 # fixed argv, no shell
            ["git", "worktree", "list", "--porcelain"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    return [
        Path(line.removeprefix("worktree "))
        for line in output.splitlines()
        if line.startswith("worktree ")
    ]


_SKIP = {".git", ".venv", "node_modules", "__pycache__", ".mypy_cache"}


def _ledgers(base: Path, depth: int = 6) -> list[Path]:
    found: list[Path] = []
    for current, directories, _ in os.walk(base):
        here = Path(current)
        if len(here.relative_to(base).parts) >= depth:
            directories[:] = []
        directories[:] = [name for name in directories if name not in _SKIP]
        if here.name == "campaigns" and here.parent.name == ".raddle":
            found += [
                item / "forge.jsonl"
                for item in sorted(here.iterdir())
                if (item / "forge.jsonl").is_file()
            ]
            directories[:] = []
    return found


def find_campaigns(root: Path, since: float) -> list[CampaignSummary]:
    """Find ledgers written at or after ``since`` in the project and its worktrees."""
    seen: set[Path] = set()
    found: list[tuple[float, CampaignSummary]] = []
    for base in [root, *_worktrees(root)]:
        for ledger in _ledgers(base):
            resolved = ledger.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            modified = resolved.stat().st_mtime
            summary = summarize(resolved) if modified >= since else None
            if summary:
                found.append((modified, summary))
    return [summary for _, summary in sorted(found, key=lambda item: item[0])]
