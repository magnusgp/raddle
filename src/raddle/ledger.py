"""Read Forge ledgers for the session summary.

The summary reports only what the ledger records. It does not rerun anything.
"""

from __future__ import annotations

import json
import math
import os
import subprocess  # nosec B404 # argv arrays only, no shell
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Experiment:
    experiment_id: str
    status: str
    accepted: bool
    median_ns: float | None
    rejection_reason: str
    score: float | None = None  # lower is better; the unit is the workload's own
    checked: bool = False  # the reference check matched before timing


@dataclass(frozen=True)
class CampaignSummary:
    campaign_id: str
    scope: str
    repeat: int
    baseline_ns: float | None
    experiments: tuple[Experiment, ...] = field(default_factory=tuple)
    artifact: bool = False
    baseline_score: float | None = None
    ledger: str = ""  # path relative to the project, never absolute
    case: str = ""  # identity of the workload case, for grouping measurements
    reference: str = ""  # reference revision, when the ledger records one
    policy: str = ""  # validation policy identity

    @property
    def timed(self) -> bool:
        """True when baseline and result are in nanoseconds."""
        return self.baseline_ns is not None

    def measure(self, experiment: Experiment) -> float | None:
        return experiment.median_ns if self.timed else experiment.score

    @property
    def baseline(self) -> float | None:
        return self.baseline_ns if self.timed else self.baseline_score

    @property
    def best(self) -> Experiment | None:
        accepted = [e for e in self.experiments if e.accepted and self.measure(e)]
        return min(accepted, key=lambda e: self.measure(e) or 0, default=None)

    @property
    def speedup(self) -> float | None:
        best = self.best
        value = self.measure(best) if best else None
        if best is None or not value or not self.baseline:
            return None
        return self.baseline / value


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


def _positive(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if math.isfinite(value) and value > 0 else None


_UNITS = (
    ("median_ns", 1.0),
    ("median_ms", 1e6),
    ("median_s", 1e9),
    ("median_seconds", 1e9),
)


def _nanoseconds(evidence: object) -> float | None:
    """A median time in nanoseconds from the evidence a workload recorded.

    Workloads write their own evidence. Accept the median as integer or float
    nanoseconds, milliseconds or seconds.
    """
    if not isinstance(evidence, dict):
        return None
    for key, scale in _UNITS:
        value = _positive(evidence.get(key))
        if value is not None:
            return value * scale
    return None


def _identity(value: object) -> str:
    if isinstance(value, dict) and value:
        return json.dumps(value, sort_keys=True, separators=(",", ":"))[:300]
    return ""


def _reference(contract: object) -> str:
    reference = (
        contract.get("reference_identity") if isinstance(contract, dict) else None
    )
    if isinstance(reference, dict):
        for key in ("revision", "git_revision", "commit", "sha", "source_revision"):
            value = reference.get(key)
            if isinstance(value, str) and value:
                return value[:80]
    return ""


def summarize(path: Path) -> CampaignSummary | None:
    """Summarize one ``forge.jsonl``. Return None when it has no baseline.

    Forge always records ``baseline_score`` and a ``score`` for each measured
    candidate, so a campaign stays readable when the workload's own timing
    evidence uses another key or unit. Timings are used when both sides have them.
    """
    campaign: dict[str, Any] | None = None
    latest: dict[str, dict[str, Any]] = {}
    artifact = False
    for row in _rows(path):
        record = row["record"]
        if row.get("event") == "forge-campaign" and campaign is None:
            campaign = record
        elif row.get("event") == "forge-artifact":
            artifact = True
        elif "experiment_id" in record:
            # ForgeCampaign lets a workload name its own experiment event.
            if (
                record.get("status") == "started"
                and str(record.get("experiment_id")) in latest
            ):
                continue  # a resume marker never replaces a finished record
            latest[str(record.get("experiment_id"))] = record
    if campaign is None:
        return None
    baseline = campaign.get("baseline")
    baseline_ns = _nanoseconds(baseline)
    baseline_score = _positive(campaign.get("baseline_score"))
    if baseline_ns is None and baseline_score is None:
        return None
    experiments = []
    for key, record in latest.items():
        validation = record.get("validation")
        experiments.append(
            Experiment(
                experiment_id=key,
                status=str(record.get("status", "")),
                accepted=record.get("accepted") is True,
                median_ns=_nanoseconds(record.get("benchmark")),
                rejection_reason=str(record.get("rejection_reason") or ""),
                score=_positive(record.get("score")),
                checked=isinstance(validation, dict)
                and validation.get("status") == "matched",
            )
        )
    repeat = baseline.get("repeat") if isinstance(baseline, dict) else 0
    contract = campaign.get("contract")
    policy = contract.get("validation_policy") if isinstance(contract, dict) else None
    return CampaignSummary(
        campaign_id=str(campaign.get("campaign_id", "")),
        scope=str(baseline.get("scope", "")) if isinstance(baseline, dict) else "",
        repeat=repeat
        if isinstance(repeat, int) and not isinstance(repeat, bool)
        else 0,
        baseline_ns=baseline_ns,
        experiments=tuple(experiments),
        artifact=artifact,
        baseline_score=baseline_score,
        case=_identity(
            contract.get("case_identity") if isinstance(contract, dict) else None
        ),
        reference=_reference(contract),
        policy=_identity(policy),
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


def _relative(root: Path, base: Path, ledger: Path) -> str:
    """A path that names the ledger without naming the machine."""
    for anchor in (root, base):
        try:
            return ledger.relative_to(anchor).as_posix()
        except ValueError:
            continue
    return "/".join(ledger.parts[-4:])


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
                found.append(
                    (modified, replace(summary, ledger=_relative(root, base, ledger)))
                )
    return [summary for _, summary in sorted(found, key=lambda item: item[0])]
