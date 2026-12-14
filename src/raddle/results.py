"""One result record for each workload.

The terminal summary, the saved report, ``raddle stats`` and the pull request
text all read these records. Nothing else formats a result, so the four views
cannot disagree.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, fields
from typing import Any

from raddle.buildinfo import Build, link, plain
from raddle.ledger import CampaignSummary

Row = tuple[str, str, str]  # label, value, style

IMPROVED = "improved"
NO_GAIN = "no improvement"
FAILED = "failed"
SKIPPED = "skipped"
PENDING = "not started"
INTERRUPTED = "interrupted"
UNMEASURED = "not measured"
STATES = (IMPROVED, NO_GAIN, FAILED, SKIPPED, PENDING, INTERRUPTED, UNMEASURED)

ADOPTED = "adopted"
NOT_ADOPTED = "not adopted"
DECLINED = "declined"
NONE_TO_ADOPT = "nothing to adopt"
UNKNOWN = "unknown"
ADOPTION = (ADOPTED, NOT_ADOPTED, DECLINED, NONE_TO_ADOPT, UNKNOWN)

LEDGER = "ledger"
AGENT = "agent"


def format_ns(value: float) -> str:
    if value >= 1e9:
        return f"{value / 1e9:.2f} s"
    if value >= 1e6:
        return f"{value / 1e6:.2f} ms"
    return f"{value / 1e3:.1f} µs"


def format_speedup(speedup: float) -> str:
    return f"{speedup:,.1f}× faster" if speedup >= 1 else f"{speedup:.2f}× (slower)"


@dataclass(frozen=True)
class Result:
    name: str
    state: str = PENDING
    baseline: str = ""
    candidate: str = ""
    speedup: float | None = None
    scope: str = ""
    checks: str = ""
    validated: bool = False  # the ledger shows the reference check matched
    adoption: str = UNKNOWN
    source: str = LEDGER  # LEDGER: Forge evidence. AGENT: the agent's own report.
    reference: str = ""
    note: str = ""
    campaign: str = ""
    case: str = ""
    ledger: str = ""
    repeat: int = 0
    round: int = 1

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: object) -> Result | None:
        if not isinstance(data, dict) or not isinstance(data.get("name"), str):
            return None
        known = {item.name: item for item in fields(cls)}
        values: dict[str, Any] = {}
        for key, value in data.items():
            item = known.get(key)
            if item is None:
                continue
            kind = str(item.type)
            if "float" in kind and not isinstance(value, int | float):
                continue
            if "bool" in kind and not isinstance(value, bool):
                continue
            if kind == "str" and not isinstance(value, str):
                continue
            if kind == "int" and (
                isinstance(value, bool) or not isinstance(value, int)
            ):
                continue
            values[key] = value
        return cls(**values)


def adoption_for(accepted: bool, files: list[str] | None) -> str:
    if not accepted:
        return NONE_TO_ADOPT
    if files is None:
        return UNKNOWN
    return ADOPTED if files else NOT_ADOPTED


def from_campaign(
    name: str, campaign: CampaignSummary, files: list[str] | None
) -> Result:
    """The ledger result for one workload. Files are judged separately."""
    best = campaign.best
    speedup = campaign.speedup
    if campaign.timed:
        base = format_ns(campaign.baseline_ns or 0)
        cand = format_ns(best.median_ns or 0) if best and best.median_ns else ""
    else:
        base = f"score {campaign.baseline_score:g}" if campaign.baseline_score else ""
        score = campaign.measure(best) if best else None
        cand = f"score {score:g}" if score else ""
    if best is None:
        rejected = [e for e in campaign.experiments if e.rejection_reason]
        why = rejected[-1].rejection_reason if rejected else ""
        checks = (
            f"{sum(1 for e in campaign.experiments if e.checked)} of "
            f"{len(campaign.experiments)} candidate(s) matched the reference"
            if campaign.experiments
            else "no candidate was checked"
        )
        return Result(
            name,
            NO_GAIN,
            baseline=base,
            scope=campaign.scope,
            checks=checks,
            adoption=NONE_TO_ADOPT,
            reference=campaign.reference,
            note=why,
            campaign=campaign.campaign_id,
            case=campaign.case,
            ledger=campaign.ledger,
            repeat=campaign.repeat,
        )
    return Result(
        name,
        IMPROVED,
        baseline=base,
        candidate=cand,
        speedup=speedup,
        scope=campaign.scope,
        checks=(
            "matched the reference before timing"
            if best.checked
            else "the benchmark record does not show a reference check"
        ),
        validated=best.checked,
        adoption=adoption_for(True, files),
        reference=campaign.reference,
        campaign=campaign.campaign_id,
        case=campaign.case,
        ledger=campaign.ledger,
        repeat=campaign.repeat,
    )


def _text(value: object, limit: int = 200) -> str:
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def from_agent(name: str, block: dict[str, Any]) -> Result:
    """A result that the agent reported without Forge evidence."""
    speedup = block.get("speedup")
    adoption = _text(block.get("adoption"), 40)
    return Result(
        name,
        IMPROVED if isinstance(speedup, int | float) and speedup > 1 else UNMEASURED,
        baseline=_text(block.get("baseline"), 60),
        candidate=_text(block.get("result"), 60),
        speedup=float(speedup)
        if isinstance(speedup, int | float) and not isinstance(speedup, bool)
        else None,
        scope=_text(block.get("scope"), 40),
        checks=_text(block.get("checks")),
        adoption=adoption if adoption in ADOPTION else UNKNOWN,
        source=AGENT,
        note=_text(block.get("note")),
    )


def merge_agent(result: Result, block: dict[str, Any] | None) -> Result:
    """Let the agent's words fill gaps in ledger evidence, never overwrite it."""
    if not block or result.source != LEDGER:
        return result
    adoption = _text(block.get("adoption"), 40)
    note = result.note or _text(block.get("note"))
    if adoption in ADOPTION and adoption != UNKNOWN and result.adoption == UNKNOWN:
        return Result(**{**result.to_dict(), "adoption": adoption, "note": note})
    return Result(**{**result.to_dict(), "note": note})


def with_reference(result: Result, reference: str) -> Result:
    if result.reference or not reference:
        return result
    return Result(**{**result.to_dict(), "reference": reference})


def with_round(result: Result, number: int) -> Result:
    return Result(**{**result.to_dict(), "round": number})


def with_state(result: Result, state: str, note: str = "") -> Result:
    return Result(**{**result.to_dict(), "state": state, "note": note or result.note})


def files_line(files: list[str] | None) -> tuple[str, str]:
    """Return ``(text, style)`` for the files that changed. Never guess."""
    if files is None:
        return "Cannot tell. This project is not a Git repository.", "warn"
    if not files:
        return "No files changed in your project.", "dim"
    shown = ", ".join(f"`{name}`" for name in files[:6])
    more = f" and {len(files) - 6} more" if len(files) > 6 else ""
    return f"{len(files)} changed: {shown}{more}", ""


def _rank(result: Result) -> int:
    if result.state in (IMPROVED, NO_GAIN) and result.source == LEDGER:
        return 0  # benchmarked
    if result.state in (IMPROVED, NO_GAIN):
        return 1  # reported by the agent
    return 2  # nothing comparable


def ordered(results: list[Result]) -> list[Result]:
    """Benchmarked results first, then agent-reported ones. Order is kept."""
    return sorted(results, key=_rank)


def rows(results: list[Result], files: list[str] | None) -> list[Row]:
    """The result section of the summary and of the saved report."""
    out: list[Row] = []
    for index, result in enumerate(ordered(results)):
        if index:
            out.append(("", "", ""))
        label = result.name + (f" · round {result.round}" if result.round > 1 else "")
        out.append(("Workload", label, "b"))
        if result.state in (PENDING, SKIPPED, INTERRUPTED):
            out.append(("Result", f"{result.state.capitalize()}.", "warn"))
            if result.note:
                out.append(("", result.note, "dim"))
            continue
        scope = f" · {result.scope} timing" if result.scope else ""
        agent = " · agent-reported" if result.source == AGENT else ""
        if result.baseline:
            out.append(("Baseline", result.baseline + scope + agent, ""))
        if result.candidate:
            out.append(("Candidate", result.candidate + agent, ""))
        if result.state == IMPROVED and result.speedup:
            out.append(
                (
                    "Speedup",
                    format_speedup(result.speedup) + " · this machine, this workload",
                    "good",
                )
            )
        elif result.state == FAILED:
            out.append(("Result", "Failed. " + result.note, "bad"))
        elif result.state == UNMEASURED:
            out.append(
                (
                    "Result",
                    "No comparable timing recorded"
                    + (f". {result.note}" if result.note else "."),
                    "warn",
                )
            )
        else:
            out.append(
                (
                    "Result",
                    "No change passed the checks and improved on the original."
                    + (f" {result.note}" if result.note else ""),
                    "warn",
                )
            )
        if result.checks:
            out.append(("Checks", result.checks, "good" if result.validated else ""))
        out.append(("Adoption", result.adoption, ""))
        if result.reference:
            out.append(("Reference", result.reference, "dim"))
        if result.source == LEDGER and result.ledger:
            out.append(("Evidence", f"Benchmark record `{result.ledger}`", "dim"))
        elif result.source == AGENT:
            out.append(("Evidence", "The agent's report. No benchmark record.", "dim"))
    text, style = files_line(files)
    out += [("", "", ""), ("Files", text, style)]
    return out


def validated(results: list[Result]) -> bool:
    return any(r.state == IMPROVED and r.validated for r in results)


def commit_footer(results: list[Result], build: Build) -> str:
    verb = "Accelerated and checked with" if validated(results) else "Prepared with"
    return f"{verb} {plain(build)}."


def pr_footer(results: list[Result], build: Build) -> str:
    verb = "Accelerated and checked with" if validated(results) else "Prepared with"
    return f"> {verb} {link(build)}."


def pr_title(results: list[Result]) -> str:
    names = [r.name for r in results if r.state == IMPROVED] or [
        r.name for r in results
    ]
    return "perf: accelerate " + (", ".join(names)[:60] or "workload")


def pr_body(
    results: list[Result],
    files: list[str] | None,
    build: Build,
    *,
    change: str = "",
    reproduce: list[str] | None = None,
) -> str:
    """Pull request text. The change, result, checks and reproduction come first."""
    lines = ["## Change", ""]
    if change:
        lines += [change, ""]
    else:
        names = ", ".join(f"`{r.name}`" for r in results if r.state == IMPROVED)
        lines += [f"Accelerates {names or 'the selected workload'}.", ""]
    if files:
        lines += [f"- `{name}`" for name in files[:20]]
        lines += [f"- and {len(files) - 20} more"] if len(files) > 20 else []
        lines.append("")
    lines += [
        "## Result",
        "",
        "| Workload | Baseline | Candidate | Speedup | Timing scope | Adoption |",
        "|---|---|---|---|---|---|",
    ]
    for r in results:
        mark = " (agent-reported)" if r.source == AGENT else ""
        speed = format_speedup(r.speedup) if r.speedup and r.state == IMPROVED else "–"
        lines.append(
            f"| `{r.name}` | {r.baseline or '–'}{mark} | {r.candidate or '–'}{mark} "
            f"| {speed} | {r.scope or '–'} | {r.adoption} |"
        )
    lines += [
        "",
        "Measured on one machine. The numbers do not predict other workloads.",
    ]
    lines += ["", "## Checks", ""]
    for r in results:
        label = "agent-reported: " if r.source == AGENT else ""
        lines.append(f"- `{r.name}`: {label}{r.checks or 'no check recorded'}")
    lines += ["", "## Reproduce", ""]
    steps = reproduce or [
        "Check out the base commit and run the workload. Note the median time.",
        "Check out this branch and run the same workload with the same inputs.",
        "Compare the output with the reference. The check must match.",
    ]
    lines += [f"{n}. {step}" for n, step in enumerate(steps, 1)]
    references = sorted({r.reference for r in results if r.reference})
    if references:
        lines += ["", "Reference revision: " + ", ".join(f"`{x}`" for x in references)]
    lines += ["", pr_footer(results, build), ""]
    return "\n".join(lines)


def report_markdown(
    results: list[Result],
    files: list[str] | None,
    facts: list[Row],
    message: str,
    build: Build,
) -> str:
    """The saved report. Results first. Session facts after."""
    lines = ["# Raddle report", ""]
    for label, value, _ in rows(results, files):
        if label == "Workload":
            lines += ["", f"## {value}", ""]
        elif label and value:
            lines.append(f"- **{label}:** {value}")
        elif value:
            lines.append(f"  {value}")
    lines += ["", "## Session", ""]
    lines += [f"- **{label}:** {value}" for label, value, _ in facts if label and value]
    lines.append(f"- **Build:** {plain(build)}")
    if message.strip():
        lines += ["", "## Final agent report", "", message.strip()]
    return "\n".join(lines).rstrip() + "\n"
