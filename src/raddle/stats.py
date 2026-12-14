"""Saved results by workload, read from this repository's receipts.

Stats stay local. A group holds measurements of the same workload, on the same
inputs, with the same timing scope. Results that differ in any of these stay in
separate groups. Raddle never multiplies speedups across sessions and counts a
resumed session once, because a resumed session is still one receipt.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from raddle.results import (
    IMPROVED,
    LEDGER,
    NO_GAIN,
    PENDING,
    SKIPPED,
    Result,
    format_ns,
    format_speedup,
)
from raddle.sessions import Saved, list_sessions
from raddle.workloads import fallback_name, slug


@dataclass(frozen=True)
class Measurement:
    result: Result
    session: str
    stamp: str
    when: float


@dataclass(frozen=True)
class Group:
    workload: str
    scope: str
    case: str
    items: tuple[Measurement, ...]

    @property
    def inputs(self) -> str:
        return hashlib.sha256(self.case.encode()).hexdigest()[:6] if self.case else ""


def _legacy(saved: Saved) -> list[Result]:
    """Results for a receipt from before result records existed."""
    name = fallback_name(str(saved.data.get("workload") or "")) or saved.name
    out: list[Result] = []
    for item in saved.data.get("campaigns", []):
        if not isinstance(item, dict):
            continue
        base = item.get("baseline_median_ns")
        speedup = item.get("speedup")
        accepted = [
            e
            for e in item.get("experiments", [])
            if isinstance(e, dict) and e.get("accepted") and e.get("median_ns")
        ]
        best = min((float(e["median_ns"]) for e in accepted), default=None)
        timed = isinstance(base, int | float) and not isinstance(base, bool)
        base_ns = float(base) if isinstance(base, int | float) else 0.0
        out.append(
            Result(
                name,
                IMPROVED if isinstance(speedup, int | float) and best else NO_GAIN,
                baseline=format_ns(base_ns) if timed else "",
                candidate=format_ns(best) if best is not None else "",
                speedup=float(speedup) if isinstance(speedup, int | float) else None,
                scope=str(item.get("timing_scope") or ""),
                checks="validated before timing" if accepted else "",
                validated=bool(accepted),
                campaign=str(item.get("campaign_id") or ""),
                repeat=int(item.get("repeat") or 0),
            )
        )
    return out


def results_of(saved: Saved) -> list[Result]:
    stored = saved.data.get("results")
    if isinstance(stored, list):
        parsed = [Result.from_dict(item) for item in stored]
        return [item for item in parsed if item is not None]
    return _legacy(saved)


def collect(root: Path) -> list[Group]:
    seen: set[tuple[str, ...]] = set()
    buckets: dict[tuple[str, str, str], list[Measurement]] = {}
    for saved in reversed(list_sessions(root)):  # oldest first
        for result in results_of(saved):
            if result.state in (PENDING, SKIPPED):
                continue
            identity = (
                (result.campaign, result.case, result.baseline, result.candidate)
                if result.campaign
                else (saved.stamp, result.name, result.baseline, result.candidate)
            )
            if identity in seen:
                continue
            seen.add(identity)
            key = (slug(result.name) or result.name, result.case, result.scope)
            buckets.setdefault(key, []).append(
                Measurement(result, saved.name, saved.stamp, saved.updated)
            )
    groups = [
        Group(key[0], key[2], key[1], tuple(sorted(items, key=lambda m: -m.when)))
        for key, items in buckets.items()
    ]
    return sorted(groups, key=lambda g: -g.items[0].when)


def _cell(text: str) -> str:
    return (text or "–").replace("|", "/")


def render(groups: list[Group]) -> str:
    """Markdown that reads well in a terminal and renders in the session UI."""
    if not groups:
        return (
            "No saved results in this repository yet.\n\n"
            "Run `raddle start` to measure a workload. Results appear here when "
            "a session records them.\n"
        )
    names = [g.workload for g in groups]
    lines = ["# Results by workload", ""]
    for group in groups:
        scope = group.scope or "timing scope not recorded"
        tag = f" · inputs {group.inputs}" if names.count(group.workload) > 1 else ""
        lines += [f"## {group.workload} · {scope}{tag}", ""]
        lines += [
            "| Date | Session | Baseline | Result | Speedup | Checks | Adoption |",
            "|---|---|---|---|---|---|---|",
        ]
        for m in group.items:
            r = m.result
            mark = "" if r.source == LEDGER else " (agent-reported)"
            speed = (
                format_speedup(r.speedup) if r.speedup and r.state == IMPROVED else "–"
            )
            checks = r.checks or ("–" if r.state == IMPROVED else r.state)
            lines.append(
                f"| {datetime.fromtimestamp(m.when).strftime('%Y-%m-%d')} "
                f"| {_cell(m.session)} | {_cell(r.baseline)}{mark} "
                f"| {_cell(r.candidate)}{mark} | {speed} | {_cell(checks)} "
                f"| {_cell(r.adoption)} |"
            )
        lines.append("")
    lines += [
        "Each row is one session on one machine. Raddle does not combine rows.",
        "Results with other inputs or another timing scope sit in separate groups.",
    ]
    return "\n".join(lines) + "\n"


def text(root: Path) -> str:
    return render(collect(root))


def saved_for(root: Path, stamp: str) -> Saved | None:
    """The saved session with this ID, or None when it is gone."""
    for saved in list_sessions(root):
        if saved.stamp == stamp:
            return saved
    return None
