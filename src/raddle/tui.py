"""Guided terminal session.

Raddle owns the setup choices and the approval gates. The coding agent runs one
turn at a time through its headless interface, inside a full-screen terminal UI
(``raddle.ui``). The session works through a queue of one or more workloads. It
ends with results first, read from the benchmark record or marked as agent-reported,
then the session's own numbers.

Two settings stay apart everywhere: the *Raddle workflow* (who approves the
target, the plan and adoption) and the *agent tool permissions* (what the agent
may run without asking).
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess  # nosec B404 # argv arrays only, no shell
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from raddle import __version__, advisor, buildinfo, guide, results, stats, statsview
from raddle.agent import config_path, init, models, read_config, validate_config
from raddle.buildinfo import Build
from raddle.ledger import CampaignSummary, find_campaigns
from raddle.results import Result, Row
from raddle.runtime import (
    CLAUDE_ALLOWED_TOOLS,
    CLAUDE_MODES,
    CODEX_MODES,
    RUNTIMES,
    Runtime,
    Turn,
    Usage,
    available,
    build,
    capabilities,
    run_turn,
    tool_options,
)
from raddle.sessions import (
    Saved,
    list_sessions,
    picker_label,
    resumable,
)
from raddle.ui import CursesScreen, Quit, Terminal, clean, question_of
from raddle.workloads import (
    DONE,
    FAILED,
    OPTIONS_TAG,
    QUEUED,
    RESULT_TAG,
    RUNNING,
    SKIPPED,
    Item,
    Option,
    fallback_name,
    parse_options,
    parse_result,
    session_name,
    useful_name,
)
from raddle.wrapup import (
    files_changed,
    open_pr,
    pr_unavailable,
    reference_revision,
    save_report,
    snapshot,
)

WORKTREES = ".raddle/worktrees"

GATES = {
    "a": "Approve.",
    "d": "Decline. Stop here. Keep the original code and the measured findings.",
}

DISCOVER = "discover"
WORK = "work"


@dataclass
class Session:
    runtime: Runtime
    root: Path
    started: float
    session_id: str = ""  # the agent's own conversation ID, latest reported
    session_origin: str = ""  # the first conversation ID, never overwritten
    turns: int = 0
    usage: Usage = field(default_factory=Usage)
    tools: Counter[str] = field(default_factory=Counter)
    answers: Counter[str] = field(default_factory=Counter)
    permissions: Counter[str] = field(default_factory=Counter)
    failures: int = 0
    auto: bool = False
    loops: int = 0
    model: str = ""
    effort: str = ""
    workload: str = ""
    message: str = ""
    agent_seconds: float = 0.0  # active agent work. Frozen while nothing runs.
    time_note: str = ""
    origin: float = 0.0
    stamp: str = ""  # the stable Raddle session ID
    perm_base: Counter[str] = field(default_factory=Counter)
    name: str = ""
    phase: str = WORK
    queue: list[Item] = field(default_factory=list)
    current: int = 0
    build: Build = field(default_factory=lambda: buildinfo.current())
    resumed_with: list[dict[str, str]] = field(default_factory=list)
    effective_mode: str = ""
    files_before: dict[str, str] | None = None
    block: dict[str, Any] | None = None  # the agent's latest result block
    change: str = ""
    reproduce: list[str] = field(default_factory=list)
    noted_modes: set[str] = field(default_factory=set)
    next_prompt: str = ""
    screen: dict[str, Any] | None = None  # what to show again after a quit
    replies: list[tuple[int, str]] = field(default_factory=list)
    round: int = 1
    approvals: int = 0  # approvals the user gave to the current workload
    loop_base: int = 0  # automatic loops before the current round

    def __post_init__(self) -> None:
        self.origin = self.origin or self.started
        self.stamp = self.stamp or datetime.fromtimestamp(self.origin, UTC).strftime(
            "%Y%m%dT%H%M%SZ"
        )
        self.name = self.name or session_name(self.queue, self.workload, self.stamp)

    @property
    def item(self) -> Item | None:
        return self.queue[self.current] if self.current < len(self.queue) else None

    @property
    def remaining(self) -> int:
        return sum(
            1 for item in self.queue[self.current + 1 :] if item.status == QUEUED
        )


MARK_CONTINUE = "RADDLE: continue"
MARK_FINISHED = "RADDLE: finished"
MARK_BLOCKED = "RADDLE: blocked"
MAX_LOOPS = 20

AUTO_RULES = (
    "- Full auto: the user chose to let you run until no more improvement is",
    "  found. The user pre-approved the target, the plan, every loop, the",
    "  environment setup that the skill asks for and adopting the best validated",
    "  candidate into the working tree.",
    "  Do not ask for approval. Decide, and state what you decided.",
    "  Run the Forge gate on every candidate and keep only validated ones.",
    f"- End a turn with the exact line `{MARK_CONTINUE}` when work remains.",
    "  Raddle then sends you straight on.",
    "- When another loop is unlikely to help, adopt the best validated candidate,",
    "  verify it, summarize the result and end with the exact line",
    f"  `{MARK_FINISHED}`. Do not ask whether to run another loop.",
    f"- Use `{MARK_BLOCKED}` only when you cannot go on without the user,",
    "  for example missing access or a decision that is not yours.",
)

DISCOVER_RULES = (
    "- Inspect this project. Offer one to four workloads that are worth",
    "  accelerating. Rank them by likely impact, best first.",
    f"  End your message with a fenced block tagged `{OPTIONS_TAG}`. It holds a",
    "  JSON list. Each item has: name (two to four lowercase words), runs (what",
    "  will run), why (why it matters), rank (one line that explains the",
    "  position), seconds (the full run), kind (measured, estimated or unknown),",
    "  basis (one line of evidence for an estimate), probe_seconds and",
    "  probe_scope (see below). Use measured only for a full run that you timed.",
    "  Before you offer workloads, try to time a small synthetic run of each when",
    "  suitable inputs and a safe command exist and the selected permissions",
    "  allow it. Keep the probe short. Report its time as probe_seconds and say",
    "  what it covered in probe_scope. A probe is not the benchmark baseline.",
    "  If a probe is impractical, estimate the full run from evidence, such as",
    "  a prior run, the fixture size or a measured throughput, and put that",
    "  evidence in basis. With no defensible basis use kind unknown.",
    "  Then end the turn. Do not start work until Raddle sends the selection.",
)

RESULT_RULES = (
    "- When a workload is done, put a fenced block tagged",
    f"  `{RESULT_TAG}` at the end of your report. It holds a JSON object with:",
    "  name (a short name for this session), baseline, result, speedup (a",
    "  number), scope (the timing scope), checks (what you checked against the",
    "  reference), adoption (adopted, not adopted, declined or nothing to adopt),",
    "  change (one sentence), reproduce (a list of steps) and note.",
    "  Use null for anything that you did not measure.",
    "- Record timings in the Forge ledger with median_ns as integer nanoseconds.",
    "  Packaging an artifact is optional. Report the checked result first.",
)


def kickoff(root: Path, workload: str, auto: bool = False) -> str:
    """The first message. It extends the installed skill's own kickoff text."""
    discover = not workload
    choice = (
        "The user wants you to inspect this project and offer workloads."
        if discover
        else f"The user wants this workload accelerated: {workload}"
    )
    rules = (
        "Use the installed raddle-accelerate skill.",
        choice,
        "A Raddle terminal runs this session. It shows your final message of",
        "each turn, rendered from Markdown, and sends the user's answer as the",
        "next message. If a tool needs permission, Raddle asks the user. If the",
        "user denies it, do not work around it. Rules:",
        *(DISCOVER_RULES if discover else ()),
        *(
            ()
            if auto or discover
            else (
                '- Trace one path. Ask "Is this the workload you want accelerated?"',
                "  Then end the turn.",
            )
        ),
        "- Run Raddle preflight before profiling. Keep missing evidence unmeasured.",
        *(
            AUTO_RULES
            if auto
            else ("- Propose a plan and end the turn. Build only after approval.",)
        ),
        f"- Create every Git worktree under {WORKTREES}/ in this project.",
        "- Validate with the Forge gate before you benchmark.",
        *(
            ()
            if auto
            else (
                "- Review adoption as a separate approval.",
                "  Offer another loop only after that.",
            )
        ),
        *(
            ()
            if auto
            else (
                "- End each turn with one clear question.",
                "  Offer: approve, request changes, or decline.",
                f"- When the workload is done, add the exact line `{MARK_FINISHED}`.",
            )
        ),
        *RESULT_RULES,
        "- Never commit, push or open a pull request.",
        "  Keep source and data on this machine.",
        "Begin.",
    )
    return "\n".join(rules)


def item_prompt(session: Session, index: int) -> str:
    """The message that starts one workload of the queue."""
    item = session.queue[index]
    total = len(session.queue)
    lines = [
        f"Workload {index + 1} of {total}: {item.name}",
        f"What runs: {item.runs}" if item.runs else "",
        "Work on this workload only. The earlier rules still apply.",
    ]
    if index == 0 and session.phase == WORK and total > 1:
        order = "; ".join(f"{n}. {i.name}" for n, i in enumerate(session.queue, 1))
        lines.insert(0, f"The user selected {total} workloads, in this order: {order}.")
    if item.rebaselined:
        shown = ", ".join(item.earlier_files[:8])
        lines.append(
            "Earlier workloads in this session changed these files: "
            f"{shown}. Measure this workload's baseline again with the same "
            "method. In your report, say what changed compared with the first "
            "reference."
        )
    lines.append(
        f"When it is done, end with `{MARK_FINISHED}` and the `{RESULT_TAG}` block."
        if session.auto
        else "Trace the target and ask for approval before you profile."
    )
    return "\n".join(line for line in lines if line)


def _exclude_raddle_state(root: Path) -> None:
    """Keep Raddle state out of ``git status`` without editing tracked files."""
    try:
        result = subprocess.run(  # nosec B603 B607 # fixed argv, no shell
            ["git", "rev-parse", "--git-path", "info/exclude"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return
    path = Path(result.stdout.strip())
    path = path if path.is_absolute() else root / path
    try:
        existing = path.read_text(encoding="utf-8") if path.exists() else ""
        if ".raddle/" not in existing.splitlines():
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as stream:
                stream.write(
                    ("" if existing.endswith("\n") or not existing else "\n")
                    + ".raddle/\n"
                )
    except OSError:
        return


def _skill_installed(root: Path, agent: str) -> bool:
    folder = ".agents" if agent == "codex" else ".claude"
    return (root / folder / "skills" / "raddle-accelerate" / "SKILL.md").is_file()


CLAUDE_MODELS = ("fable", "opus", "sonnet", "haiku")
CLAUDE_EFFORTS = ("low", "medium", "high", "xhigh", "max")
VARIES = (
    "Results vary with the model and the effort. Stronger models and higher "
    "effort tend to find more and cost more time and tokens."
)
WELCOME = (
    "This repository has no Raddle sessions yet. Raddle asks a few questions, "
    "adds its skill to this project and starts your first session.\n\n"
    "Nothing is committed, pushed or uploaded."
)


def first_use(root: Path) -> bool:
    return not list_sessions(root)


def _pick_model(ui: Terminal, step: str, agent: str, current: str) -> str | None:
    """Return a model name, or "" for the agent's default, or None to stop."""
    known = list(CLAUDE_MODELS) if agent == "claude" else list(models(agent))
    options = ["Agent default", *known, "Another model name…"]
    default = 1 + known.index(current) if current in known else 0
    index = ui.choose(
        step, "Which model should the agent use?", options, default, VARIES
    )
    if index == 0:
        return ""
    if index <= len(known):
        return known[index - 1]
    name = ui.ask(step, "Model name, as the agent expects it")
    if name is None:
        return None
    name = name.strip()
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,199}", name) is None:
        ui.message("Not a model name", "Use letters, digits and . _ : / - only.")
        return _pick_model(ui, step, agent, current)
    return name


def _pick_effort(ui: Terminal, step: str, agent: str, model: str, current: str) -> str:
    levels = (
        list(CLAUDE_EFFORTS)
        if agent == "claude"
        else models(agent).get(model, ["low", "medium", "high"])
    )
    options = ["Agent default", *levels]
    default = 1 + levels.index(current) if current in levels else 0
    index = ui.choose(
        step, "How much effort should the agent spend?", options, default, VARIES
    )
    return "" if index == 0 else levels[index - 1]


def advisor_support(binary: str) -> bool:
    return capabilities(binary, "claude").advisor


def _pick_advisor(ui: Terminal, step: str, binary: str, root: Path) -> tuple[str, str]:
    """The Advisor for Claude. Return ``(model to pass, text to show)``.

    Without an Advisor option in the installed CLI there is nothing to choose.
    The screen then gets a status line and no picker.
    """
    supported = advisor_support(binary)
    setting = advisor.resolve(root)
    text = advisor.status(setting, supported)
    if not supported:
        return "", text
    options = [text, *CLAUDE_MODELS]
    index = ui.choose(
        step,
        "Which Advisor should Claude use?",
        options,
        0,
        "The Advisor is a second model that Claude can ask. Raddle passes your "
        "choice to Claude Code and saves it on the session.",
    )
    if index == 0:
        return "", text
    chosen = CLAUDE_MODELS[index - 1]
    return chosen, advisor.status(setting, supported, chosen)


def _pick_workflow(ui: Terminal, step: str, default: bool = False) -> bool:
    return (
        ui.choose(
            step,
            "Raddle workflow: who approves the target, the plan and adoption?",
            [
                "Review each step: you approve the target, the plan and adoption",
                "Full auto: the agent decides all three and loops until it finds "
                "no more improvements",
            ],
            1 if default else 0,
            "This is separate from the agent's tool permissions, which you set "
            "next. Press Esc at any time to stop the agent. Raddle never "
            "commits, pushes or opens a pull request without you.",
        )
        == 1
    )


def _pick_tools(ui: Terminal, step: str, runtime: Runtime) -> str:
    options = tool_options(runtime.name, runtime.binary)
    default = next(
        (i for i, o in enumerate(options) if o.value == runtime.tool_mode), 0
    )
    note = (
        "This is separate from the Raddle workflow. It sets what "
        f"{runtime.label} may do without asking."
    )
    if runtime.name == "claude" and "auto" not in {o.value for o in options}:
        note += " Claude Auto is not offered by the installed Claude Code."
    index = ui.choose(
        step,
        "Agent tool permissions: what may the agent do without asking?",
        [f"{o.label}: {o.detail}" for o in options],
        default,
        note,
    )
    return options[index].value


@dataclass
class Choices:
    runtime: Runtime
    workload: str
    auto: bool


def setup(ui: Terminal, root: Path, agent: str | None) -> Choices | None:
    """Collect agent, project, workload and settings. None when the user stops."""
    names = available()
    if not names:
        ui.message(
            "No supported agent found",
            "Install Codex or Claude Code, sign in, then run raddle start again.",
        )
        return None
    config: dict[str, str] = {}
    if config_path(root).exists():
        try:
            config = read_config(root, capabilities=False)
        except ValueError as error:
            ui.message("The Raddle configuration is invalid", str(error))
            return None
    preferred = agent or config.get("agent", "")
    if preferred and preferred not in names:
        ui.message("Agent not found", f"{preferred} is not installed or not on PATH.")
        return None
    labels = [RUNTIMES[name].label for name in names]
    default = names.index(preferred) if preferred in names else 0
    picked = names[
        ui.choose(
            "Step 1 · Agent",
            "Which agent runs the session?",
            labels,
            default,
            "Raddle uses the sign-in and subscription that this agent already has. "
            "Raddle does not read or store credentials.",
        )
    ]
    with_advisor = picked == "claude" and advisor_support(build(picked, "", "").binary)
    total = 9 if with_advisor else 8
    count = 1

    def label(name: str) -> str:
        nonlocal count
        count += 1
        return f"Step {count} of {total} · {name}"

    if not ui.confirm(label("Project"), "Run in this project?", f"`{root}`"):
        return None
    if not _skill_installed(root, picked):
        folder = ".agents" if picked == "codex" else ".claude"
        if not ui.confirm(
            f"Step {count} of {total} · Project",
            "Install the Raddle skill in this project?",
            f"The skill is missing. It adds files under `{folder}/skills/`.",
        ):
            return None
        init(root, picked)
    step = label("Workload")
    mode = ui.choose(
        step,
        "What should Raddle measure?",
        [
            "Let the agent inspect this project and offer workloads",
            "I will describe one",
        ],
    )
    workload = ""
    if mode == 1:
        answer = ui.ask(step, "Describe the workload or paste its command")
        if answer is None:
            return None
        workload = answer
    same = config.get("agent") == picked
    model = _pick_model(
        ui, label("Model"), picked, config.get("model", "") if same else ""
    )
    if model is None:
        return None
    effort = _pick_effort(
        ui, label("Effort"), picked, model, config.get("effort", "") if same else ""
    )
    probe = build(picked, model, effort)
    chosen_advisor, advisor_note = (
        _pick_advisor(ui, label("Advisor"), probe.binary, root)
        if with_advisor
        else (
            ("", advisor.status(advisor.resolve(root), False))
            if picked == "claude"
            else ("", "")
        )
    )
    auto = _pick_workflow(ui, label("Raddle workflow"))
    probe.tool_mode = _pick_tools(ui, label("Agent tool permissions"), probe)
    runtime = build(picked, model, effort, probe.tool_mode, chosen_advisor)
    runtime.advisor_note = advisor_note
    rows = review_rows(runtime, root, workload, auto)
    ui.agent, ui.auto = runtime.label, auto
    ui.model, ui.effort = runtime.model, runtime.effort
    ui.advisor = advisor_text(runtime) if runtime.name == "claude" else ""
    ui.tool_mode = runtime.tool_mode
    if not ui.review(
        label("Review"),
        "Check the plan before it starts",
        [(a, b) for a, b, _ in rows],
        "Start session begins the first agent turn.",
    ):
        return None
    _remember(root, runtime)
    return Choices(runtime, workload, auto)


def advisor_text(runtime: Runtime) -> str:
    if runtime.advisor:
        return f"{runtime.advisor} · chosen in Raddle"
    return (
        runtime.advisor_note
        or "Use Claude Code default · setting unavailable to Raddle"
    )


def tool_text(runtime: Runtime) -> str:
    if runtime.name == "claude":
        option = CLAUDE_MODES.get(runtime.tool_mode)
        allowed = ", ".join(CLAUDE_ALLOWED_TOOLS)
        return (
            f"{option.label if option else runtime.tool_mode} "
            f"(`--permission-mode {runtime.tool_mode}`). Allowlist: {allowed}"
        )
    option = CODEX_MODES.get(runtime.tool_mode)
    return (
        f"{option.label if option else runtime.tool_mode} "
        f"(sandbox `{runtime.tool_mode}`, approval policy `never`)"
    )


def review_rows(runtime: Runtime, root: Path, workload: str, auto: bool) -> list[Row]:
    rows: list[Row] = [
        ("Agent", runtime.label, ""),
        ("Model", runtime.model or "the agent's default", ""),
        ("Effort", runtime.effort or "the agent's default", ""),
    ]
    if runtime.name == "claude":
        rows.append(
            (
                "Advisor",
                advisor_text(runtime),
                "",
            ),
        )
    rows += [
        (
            "Raddle workflow",
            "Full auto: the agent decides the target, the plan and adoption"
            if auto
            else "Review each step: you approve the target, the plan and adoption",
            "",
        ),
        ("Agent tool permissions", tool_text(runtime), ""),
        ("Project", f"`{root}`", ""),
        (
            "Workload",
            workload or "offered by the agent. You choose one to four.",
            "",
        ),
        ("Files", f"the agent edits only this project and `{WORKTREES}/`", ""),
        ("Not done", "no commit, no push, no pull request, no upload", ""),
    ]
    return rows


def _remember(root: Path, runtime: Runtime) -> None:
    """Save the agent, model and effort as defaults for the next session."""
    config = {
        "agent": runtime.name,
        "backend": "default",
        "model": runtime.model,
        "effort": runtime.effort,
    }
    try:
        validate_config(config, capabilities=False)
        path = config_path(root)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    except (ValueError, OSError):
        return


def _format_duration(seconds: float) -> str:
    minutes, rest = divmod(int(seconds), 60)
    return f"{minutes}m {rest:02d}s" if minutes else f"{rest}s"


# --- results ---------------------------------------------------------------


def all_results(session: Session) -> list[Result]:
    """Every selected workload, in queue order, whatever happened to it."""
    out: list[Result] = []
    for item in session.queue:
        stored = [Result.from_dict(x) for x in item.results]
        done = [x for x in stored if x is not None]
        if done:
            out += done
        elif item.status == SKIPPED:
            out.append(Result(item.name, results.SKIPPED, note=item.note))
        elif item.status == FAILED:
            out.append(Result(item.name, results.FAILED, note=item.note))
        elif item.status == RUNNING:
            out.append(Result(item.name, results.INTERRUPTED, note=item.note))
        else:
            out.append(Result(item.name, results.PENDING, note=item.note))
    return out


def session_files(session: Session) -> list[str] | None:
    return files_changed(session.files_before, snapshot(session.root))


def tools_row(session: Session) -> str:
    runtime = session.runtime
    requested = runtime.tool_mode
    text = {
        "claude": CLAUDE_MODES,
        "codex": CODEX_MODES,
    }.get(runtime.name, {})
    name = text[requested].label if requested in text else requested
    if runtime.name == "codex":
        return f"{name} · sandbox `{requested}` (Codex does not report it back)"
    if not session.effective_mode:
        return f"{name} · requested `{requested}` · Claude Code did not report a mode"
    if session.effective_mode == requested:
        return f"{name} · Claude Code reported `{requested}`"
    return (
        f"{name} · requested `{requested}` · Claude Code ran in "
        f"`{session.effective_mode}`"
    )


def facts(session: Session) -> list[Row]:
    """Numbers about the run. They come after the results."""
    usage = session.usage
    cost = f" · ${usage.cost_usd:.2f} reported" if usage.cost_usd is not None else ""
    tool_calls = ", ".join(f"{n} × {c}" for n, c in session.tools.most_common())
    rows: list[Row] = [
        ("Name", session.name, ""),
        (
            "Agent",
            f"{session.runtime.label} · {session.turns} turn(s) · "
            f"{session.answers['a']} approval(s) · "
            f"{session.answers['c']} change request(s) · "
            f"{session.answers['d']} decline(s)",
            "",
        ),
        (
            "Raddle workflow",
            f"full auto, {session.loops} automatic loop(s)"
            if session.auto or session.loops
            else "you approved each step",
            "",
        ),
        ("Tool permissions", tools_row(session), ""),
    ]
    if session.runtime.name == "claude":
        rows.append(("Advisor", advisor_text(session.runtime), ""))
    rows += [
        (
            "Model",
            f"{session.model or 'default model'} · "
            f"{session.effort or 'default effort'}",
            "",
        ),
        ("Agent time", _format_duration(session.agent_seconds) + session.time_note, ""),
        (
            "Tokens",
            f"{usage.input_tokens:,} in · {usage.output_tokens:,} out · "
            f"{usage.cached_tokens:,} cached{cost}",
            "",
        ),
        (
            "Tools",
            f"{sum(session.tools.values())} calls"
            + (f" · {tool_calls}" if tool_calls else ""),
            "",
        ),
    ]
    if session.permissions:
        asks = ", ".join(f"{c} {k}" for k, c in session.permissions.items())
        rows.append(
            ("Permissions", f"asked {sum(session.permissions.values())} · {asks}", "")
        )
    rows.append(("Build", buildinfo.plain(session.build), "dim"))
    return rows


def summary_rows(session: Session) -> list[Row]:
    """Results first. Then files. Then the numbers about the run."""
    return [
        *results.rows(all_results(session), session_files(session)),
        ("", "", ""),
        *facts(session),
    ]


# --- queue -----------------------------------------------------------------


def _claimed(session: Session) -> set[str]:
    return {key for item in session.queue for key in item.campaigns}


def _key(campaign: CampaignSummary) -> str:
    return f"{campaign.ledger}#{campaign.campaign_id}"


def close_item(
    session: Session,
    status: str = DONE,
    note: str = "",
) -> None:
    """Record the outcome of the current workload from the best evidence."""
    item = session.item
    if item is None:
        return
    if status == DONE and item.status != RUNNING:
        return  # a retry never records a workload twice
    block = session.block
    if item.name == "workload":  # an implicit workload takes the agent's name
        item.name = useful_name((block or {}).get("name")) or item.name
    after = snapshot(session.root)
    files = files_changed(item.snapshot, after)
    found = [
        c
        for c in find_campaigns(session.root, session.origin - 1)
        if _key(c) not in _claimed(session)
    ]
    out: list[Result] = []
    earlier = [] if status in (SKIPPED, FAILED) else list(item.results)
    if status == SKIPPED:
        out = [Result(item.name, results.SKIPPED, note=note)]
    elif status == FAILED:
        out = [Result(item.name, results.FAILED, note=note)]
    else:
        for number, campaign in enumerate(found, 1):
            name = item.name if number == 1 else f"{item.name} (loop {number})"
            out.append(
                results.with_round(
                    results.with_reference(
                        results.merge_agent(
                            results.from_campaign(name, campaign, files), block
                        ),
                        item.reference,
                    ),
                    item.round,
                )
            )
        if not out and block and (block.get("baseline") or block.get("result")):
            reported = results.from_agent(item.name, block)
            if (
                reported.state == results.IMPROVED
                and reported.adoption == results.UNKNOWN
            ):
                reported = Result(
                    **{
                        **reported.to_dict(),
                        "adoption": results.adoption_for(True, files),
                    }
                )
            out = [
                results.with_round(
                    results.with_reference(reported, item.reference), item.round
                )
            ]
        if not out and earlier:
            item.status = status
            session.block = None
            return
        if not out:
            out = [
                Result(
                    item.name,
                    results.UNMEASURED,
                    note="No benchmark and no report from the agent gave timings.",
                    reference=item.reference,
                    adoption=results.adoption_for(False, files)
                    if not files
                    else results.UNKNOWN,
                )
            ]
    item.campaigns += [_key(c) for c in found]
    item.results = earlier + [r.to_dict() for r in out]
    item.status = status
    item.note = note
    session.block = None


def start_item(session: Session, index: int) -> str:
    """Mark one workload as running and return the message that starts it."""
    item = session.queue[index]
    item.status = RUNNING
    session.approvals = 0
    item.started_epoch = time.time()
    item.snapshot = snapshot(session.root)
    item.reference = reference_revision(session.root)
    earlier = files_changed(session.files_before, item.snapshot) if index else []
    if earlier:
        item.rebaselined = True
        item.earlier_files = earlier[:20]
    session.current = index
    return item_prompt(session, index)


def finish_queue(session: Session, reason: str) -> None:
    """Close the running workload and mark the rest skipped."""
    item = session.item
    refined = useful_name((session.block or {}).get("name"))
    if item is not None and item.status == RUNNING:
        has_evidence = bool(session.block) or bool(
            [
                c
                for c in find_campaigns(session.root, session.origin - 1)
                if _key(c) not in _claimed(session)
            ]
        )
        if has_evidence:
            close_item(session)
        else:
            close_item(session, SKIPPED, reason)
    for later in session.queue:
        if later.status == QUEUED:
            later.status = SKIPPED
            later.note = reason
    if refined and session.current == len(session.queue) - 1:
        session.name = refined


def options_to_items(options: list[Option], picked: list[int]) -> list[Item]:
    return [Item(options[i].name, options[i].runs, options[i].why) for i in picked]


def _option_rows(options: list[Option]) -> list[tuple[str, list[str]]]:
    rows = []
    for option in options:
        rows.append(
            (
                f"{option.name} · runtime {option.runtime}",
                [
                    f"Runs: {option.runs}",
                    f"Why: {option.why}" if option.why else "",
                    f"Ranked here: {option.rank}" if option.rank else "",
                    f"Basis: {option.basis}" if option.basis else "",
                    option.probe_line,
                ],
            )
        )
    return [(t, [d for d in details if d]) for t, details in rows]


# --- the loop --------------------------------------------------------------


def _auto_step(message: str, session: Session) -> tuple[str, str, str]:
    """Strip the markers. Return ``(text to show, action, next prompt)``.

    The action is ``send`` (Raddle answers for the user), ``finish`` (the
    workload is over, go on), ``final`` (a finished workload that the user
    decides on) or ``ask`` (the user decides).
    """
    lines = message.rstrip().splitlines()
    last = lines[-1].strip().strip("`") if lines else ""
    marked = last in (MARK_CONTINUE, MARK_FINISHED, MARK_BLOCKED)
    shown = "\n".join(lines[:-1]).rstrip() if marked else message
    if last == MARK_FINISHED:
        return shown, "finish" if session.auto else "final", ""
    if not session.auto or last == MARK_BLOCKED:
        return shown, "ask", ""
    if session.loops - session.loop_base >= MAX_LOOPS:
        note = f"Raddle stopped the automatic loop after {MAX_LOOPS} turns."
        return f"{shown}\n\n{note}", "ask", ""
    session.loops += 1
    return shown, "send", "Continue." if last == MARK_CONTINUE else GATES["a"]


RESUME = (
    "The user resumed this Raddle session. Say where things stand in "
    "two or three sentences, then propose the next step, for example one more "
    "loop against the current incumbent. "
)


def resume_prompt(session: Session) -> str:
    text = RESUME
    open_items = [i for i in session.queue if i.status in (QUEUED, RUNNING)]
    if session.phase == DISCOVER and not session.queue:
        text = (
            "The user resumed this Raddle session before choosing a workload. "
            f"Offer the workloads again in a `{OPTIONS_TAG}` block, as before. "
        )
    elif open_items:
        status = "; ".join(f"{i.name}: {i.status}" for i in session.queue)
        current = next((i for i in open_items if i.status == RUNNING), open_items[0])
        text = (
            "The user resumed this Raddle session. Workload queue: "
            f"{status}. Continue `{current.name}` from the step where it stopped. "
            "Completed workloads and their results stay as recorded. Do not "
            "redo them. "
        )
    if session.auto:
        return (
            text
            + "Full auto is on again: decide and go on without asking. "
            + f"End each turn with `{MARK_CONTINUE}` while work remains, "
            + f"`{MARK_FINISHED}` when done, or `{MARK_BLOCKED}` if you need the user."
        )
    return (
        text + f"Ask one clear question. Add `{MARK_FINISHED}` if the workload is over."
    )


def _from_saved(
    ui: Terminal, root: Path, saved: Saved, ask: bool = True
) -> tuple[Runtime, Session] | None:
    data = saved.data
    requested = str(data.get("tool_permissions", {}).get("requested", ""))
    saved_advisor = str(data.get("advisor", ""))
    try:
        runtime = build(
            saved.agent,
            str(data.get("model", "")),
            str(data.get("effort", "")),
        )
    except ValueError as error:
        ui.message("Cannot resume", str(error))
        return None
    if runtime.model == "default":
        runtime.model = ""
    if runtime.effort == "default":
        runtime.effort = ""
    offered = {o.value for o in tool_options(runtime.name, runtime.binary)}
    if requested in offered:
        runtime.tool_mode = requested
    elif requested:
        ui.message(
            "Tool permissions changed",
            f"This session used `{requested}`. The installed {runtime.label} does "
            f"not offer it now. Raddle uses `{runtime.tool_mode}` instead.",
        )
    if runtime.name == "claude":
        runtime.advisor_note = advisor.status(
            advisor.resolve(root), advisor_support(runtime.binary)
        )
    if saved_advisor:
        if runtime.name == "claude" and advisor_support(runtime.binary):
            runtime.advisor = saved_advisor
        else:
            ui.message(
                "Advisor unavailable",
                f"This session used the Advisor `{saved_advisor}`. The installed "
                f"{runtime.label} does not offer it. Raddle continues with your "
                "own Claude Code setting.",
            )
    auto = bool(data.get("auto"))
    if ask:
        auto = (
            ui.choose(
                "Resume · Raddle workflow",
                "Who approves the target, the plan and adoption?",
                ["You approve each step", "Full auto: run until no more improvements"],
                1 if data.get("auto") else 0,
                VARIES,
            )
            == 1
        )
    queue = [
        item
        for item in (Item.from_dict(x) for x in data.get("queue", []))
        if item is not None
    ]
    original = Build.from_dict(data.get("build")) or Build(
        str(data.get("raddle", __version__))
    )
    session = Session(
        runtime,
        root,
        time.time(),
        session_id=saved.provider_session,
        session_origin=str(data.get("agent_session_origin") or saved.provider_session),
        turns=int(data.get("turns", 0)),
        auto=auto,
        model=runtime.model,
        effort=runtime.effort,
        workload=str(data.get("workload", "")),
        agent_seconds=float(data.get("agent_seconds", 0.0) or 0.0),
        time_note=(
            ""
            if "agent_seconds" in data or not data.get("seconds")
            else " (counted from the resume. Earlier turns were not timed.)"
        ),
        origin=float(data.get("started_epoch", time.time())),
        stamp=saved.stamp,
        name=saved.name,
        phase=str(data.get("phase") or WORK),
        queue=queue,
        current=int(data.get("current", 0)),
        build=original,
        resumed_with=[x for x in data.get("resumed_with", []) if isinstance(x, dict)],
        loops=int(data.get("automatic_loops", 0)),
        change=str(data.get("pr", {}).get("change", "")),
        reproduce=[str(x) for x in data.get("pr", {}).get("reproduce", [])],
    )
    before = data.get("files_before")
    session.files_before = (
        {str(k): str(v) for k, v in before.items()}
        if isinstance(before, dict)
        else None
    )
    now = buildinfo.current()
    if now != session.build and now.to_dict() not in session.resumed_with:
        session.resumed_with.append(now.to_dict())
    session.answers.update(data.get("answers", {}))
    session.tools.update(data.get("tools", {}))
    session.permissions.update(data.get("permissions", {}))
    usage = data.get("usage", {})
    session.usage = Usage(
        int(usage.get("input_tokens", 0)),
        int(usage.get("output_tokens", 0)),
        int(usage.get("cached_tokens", 0)),
        usage.get("cost_usd"),
    )
    if session.queue and session.item is None:
        session.current = len(session.queue) - 1
    stored = data.get("screen")
    session.screen = stored if isinstance(stored, dict) else None
    session.round = int(data.get("round", 1) or 1)
    session.approvals = int(data.get("approvals", 0) or 0)
    session.loop_base = int(data.get("loop_base", 0) or 0)
    session.replies = [
        (int(x.get("turn", 0)), str(x.get("text", "")))
        for x in data.get("replies", [])
        if isinstance(x, dict) and x.get("text")
    ]
    ui.agent, ui.auto = runtime.label, auto
    ui.model, ui.effort = runtime.model, runtime.effort
    ui.advisor = advisor_text(runtime) if runtime.name == "claude" else ""
    ui.tool_mode = runtime.tool_mode
    ui.session_name = session.name
    ui.turns = session.turns
    return runtime, session


def _pick_saved(ui: Terminal, root: Path, last: bool) -> Saved | None:
    found = resumable(root)
    if not found:
        ui.message(
            "Nothing to resume",
            "No saved session with an agent conversation was found in this repo. "
            "Run `raddle start` to begin one.",
        )
        return None
    if last:
        return found[0]
    index = ui.choose(
        "Resume",
        "Which session do you want to continue?",
        [picker_label(item) for item in found],
        0,
        "Name, date, agent, status. The agent keeps its own history. Raddle "
        "restores the counters, the queue and the results.",
    )
    return found[index]


def _checkpoint(session: Session, ui: Terminal, state: str) -> None:
    """Save the receipt. It also lets an interrupted session be resumed."""
    session.permissions = session.perm_base + ui.permissions
    session.agent_seconds = ui.agent_seconds
    session.replies = list(ui.replies)
    write_receipt(session, state)


def _pr_body_parts(session: Session) -> tuple[str, list[str]]:
    return session.change, session.reproduce


def _wrap_up(ui: Terminal, session: Session, rows: list[Row]) -> tuple[list[str], bool]:
    """The summary and what to do with the result.

    Return the notices and whether the user chose another round.
    """
    notices: list[str] = []
    root = session.root
    while True:
        files = session_files(session)
        blocked = pr_unavailable(root, files)
        actions = [("exit", "Exit"), ("save", "Save report to a file")]
        if not blocked:
            actions.append(("pr", "Create a pull request"))
        if session.queue:
            actions.append(("round", "Run another round"))
        shown = rows + [("", "", "")] + [("Done", n, "good") for n in notices]
        if blocked:
            shown.append(("Pull request", blocked, "dim"))
        choice = ui.summary(shown, actions)
        if choice == "exit":
            return notices, False
        if choice == "round":
            return notices, True
        outcomes = all_results(session)
        if choice == "save":
            name = save_report(
                root,
                results.report_markdown(
                    outcomes, files, facts(session), session.message, session.build
                ),
            )
            notices.append(f"Saved the report to {name}")
        elif choice == "pr":
            names = files or []
            listing = "\n".join(f"- `{name}`" for name in names[:12])
            more = f"\n- and {len(names) - 12} more" if len(names) > 12 else ""
            if not ui.confirm(
                "",
                "Create a pull request?",
                "Raddle will create the branch `raddle/" + session.stamp + "`, "
                "commit the files that this session changed, push the branch to "
                "`origin` and open a pull request with the GitHub CLI.\n\n"
                f"{listing}{more}",
                yes="Create pull request",
                no="Cancel",
                default=False,
            ):
                continue
            change, reproduce = _pr_body_parts(session)
            try:
                url = open_pr(
                    root,
                    session.stamp,
                    results.pr_title(outcomes),
                    results.pr_body(
                        outcomes,
                        files,
                        session.build,
                        change=change,
                        reproduce=reproduce,
                    ),
                    results.commit_footer(outcomes, session.build),
                    files,
                )
            except (RuntimeError, OSError, subprocess.SubprocessError) as error:
                notices.append(clean(str(error))[:200])
            else:
                notices.append(f"Opened {url}")


@dataclass
class Outcome:
    rows: list[Row]
    notices: list[str]
    code: int = 0


def _note_mode(ui: Terminal, session: Session, turn: Turn) -> None:
    """Tell the user when the provider's mode differs from the one requested."""
    runtime = session.runtime
    if runtime.name != "claude":
        ui.tool_mode = runtime.tool_mode
        return
    requested = runtime.tool_mode
    effective = turn.mode or session.effective_mode
    session.effective_mode = effective
    if not effective:
        ui.tool_mode = f"{requested} (not confirmed)"
        key = f"{requested}:none"
        if requested != "acceptEdits" and key not in session.noted_modes:
            session.noted_modes.add(key)
            ui.message(
                "Permission mode not confirmed",
                f"Raddle requested `{requested}`. Claude Code did not report "
                "which mode it runs in, so Raddle cannot confirm it.",
            )
        return
    if effective == requested:
        ui.tool_mode = effective
        return
    ui.tool_mode = f"{requested} → {effective}"
    key = f"{requested}:{effective}"
    if key not in session.noted_modes:
        session.noted_modes.add(key)
        ui.message(
            "Claude Code changed the permission mode",
            f"Raddle requested `{requested}`. Claude Code is running in "
            f"`{effective}`. The mode may be unavailable for this account or "
            "model. The allowlist and your approvals still apply.",
        )


def _prepare(ui: Terminal, session: Session) -> None:
    """Point the interface at this session."""
    runtime = session.runtime
    _exclude_raddle_state(session.root)
    if session.files_before is None and session.turns == 0:
        session.files_before = snapshot(session.root)
    session.perm_base = Counter(session.permissions)
    ui.model, ui.effort = session.model, session.effort
    ui.advisor = advisor_text(runtime) if runtime.name == "claude" else ""
    ui.tool_mode = runtime.tool_mode
    ui.session_name = session.name
    ui.agent, ui.auto = runtime.label, session.auto
    ui.agent_seconds = session.agent_seconds
    ui.tokens = session.usage.input_tokens + session.usage.output_tokens
    ui.tool_total = sum(session.tools.values())
    ui.replies = list(session.replies)
    ui.follow, ui.live, ui.calls, ui.call_open = True, "", [], None
    ui.turns = session.turns


def _step_of(session: Session, action: str) -> str:
    """Which approval the user is giving. This follows the skill's order."""
    if action == "final":
        return "result"
    return ("target", "plan", "adoption")[min(session.approvals, 2)]


def _answer(
    ui: Terminal,
    session: Session,
    answer: tuple[str, str] | None,
    action: str,
) -> str | None:
    """Apply the user's answer once. Return the next prompt, or None to end."""
    if answer is None:
        return None
    code, text = answer
    session.answers[code] += 1
    if code == "f" and action == "final":
        return session.next_prompt if _advance(session, ui) else None
    if code == "a" and action == "ask":
        session.approvals += 1
    return text or GATES[code]


def _drive(
    ui: Terminal,
    session: Session,
    prompt: str | None,
    runner: Callable[..., Turn],
) -> None:
    """Run turns and decisions until the session ends. Raises ``Quit``.

    With ``prompt`` None the saved screen is shown again and no turn is sent.
    """
    runtime, root = session.runtime, session.root
    restored = session.screen if prompt is None else None

    def sync() -> None:
        ui.session_name = session.name
        ui.auto = session.auto
        ui.queue = (
            f"{session.current + 1} of {len(session.queue)}"
            if len(session.queue) > 1
            else ""
        )

    sync()
    while True:
        message = ""
        if restored is not None:
            screen, restored = restored, None
            if screen.get("kind") == "options":
                options = [
                    o
                    for o in (Option.from_dict(x) for x in screen.get("options", []))
                    if o is not None
                ]
                nxt = _offer(ui, session, options, str(screen.get("message", "")))
                if nxt is None:
                    return
                prompt = nxt
                continue
            shown = str(screen.get("message", ""))
            action = str(screen.get("action", "ask"))
            session.message = shown
            nxt = _answer(
                ui,
                session,
                ui.decide(
                    shown,
                    int(screen.get("turn", session.turns)),
                    final=action == "final",
                    remaining=session.remaining,
                ),
                action,
            )
            if nxt is None:
                return
            prompt = nxt
            sync()
            continue
        assert prompt is not None  # nosec B101 # set by every path that gets here
        session.screen = {
            "kind": "turn",
            "prompt": prompt,
            "snapshot": snapshot(root),
            "turn": session.turns + 1,
            "fresh": session.next_prompt == prompt,
        }
        _checkpoint(session, ui, "running")
        try:
            turn = ui.run_turn(runner, runtime, root, prompt, session.session_id)
        except OSError as error:
            ui.message(f"Cannot run {runtime.label}", str(error))
            return
        session.turns += 1
        ui.turns = session.turns
        session.session_id = turn.session_id or session.session_id
        session.session_origin = session.session_origin or session.session_id
        session.usage.add(turn.usage)
        session.tools.update(turn.tools)
        if turn.mode or turn.ok:
            _note_mode(ui, session, turn)
        if not turn.ok:
            session.failures += 1
            _checkpoint(session, ui, "running")
            if turn.error == "Stopped.":
                session.auto = ui.auto = False
                answer = ui.decide(
                    "You stopped the agent. Pick a button to continue.",
                    session.turns,
                )
                if answer is None:
                    return
                prompt = answer[1] or GATES.get(answer[0], "")
                session.answers[answer[0]] += 1
                continue
            if runtime.advisor and ui.confirm(
                "",
                "The Advisor selection may be the cause",
                clean(turn.error)[:300]
                + f"\n\nThe Advisor `{runtime.advisor}` may be unavailable. "
                "Continue without an explicit Advisor selection?",
                yes="Continue without Advisor",
                no="Other options",
            ):
                runtime.advisor = ""
                ui.advisor = advisor_text(runtime)
                continue
            if not ui.confirm(
                "",
                "The agent turn failed",
                clean(turn.error)[:400] + "\n\nTry again?",
                yes="Try again",
                no="End session",
            ):
                finish_queue_failed(session, clean(turn.error)[:200])
                return
            continue
        message = turn.message
        session.next_prompt = ""
        if session.phase == DISCOVER and not session.queue:
            options, shown_options = parse_options(message)
            if options:
                nxt = _offer(ui, session, options, shown_options, turn.message)
                if nxt is None:
                    return
                prompt = nxt
                sync()
                continue
            session.phase = WORK
        block, message = parse_result(message)
        if block:
            session.block = block
            if isinstance(block.get("change"), str):
                session.change = " ".join(block["change"].split())[:400]
            steps = block.get("reproduce")
            if isinstance(steps, list):
                session.reproduce = [
                    " ".join(str(x).split())[:200] for x in steps if str(x).strip()
                ][:8]
        if not session.queue:
            session.queue = [
                Item(
                    session.name if session.workload else "workload",
                    session.workload,
                )
            ]
            session.queue[0].status = RUNNING
            session.queue[0].snapshot = session.files_before
            session.queue[0].reference = reference_revision(root)
            session.name = session_name(session.queue, session.workload, session.stamp)
            session.current = 0
            sync()
        shown, action, reply = _auto_step(message, session)
        session.message = shown
        ui.loops = session.loops
        if action == "send":
            session.screen = None
            _checkpoint(session, ui, "running")
            session.answers["auto"] += 1
            prompt = reply
            ui.add_reply(session.turns, shown)
            continue
        if action == "finish":
            ui.add_reply(session.turns, shown)
            if _advance(session, ui):
                prompt = session.next_prompt
                sync()
                continue
            return
        session.screen = {
            "kind": "decision",
            "action": action,
            "message": shown,
            "turn": session.turns,
            "step": _step_of(session, action),
            "question": question_of(shown),
        }
        ui.add_reply(session.turns, shown)
        _checkpoint(session, ui, "running")
        answer = ui.decide(
            shown, session.turns, final=action == "final", remaining=session.remaining
        )
        nxt = _answer(ui, session, answer, action)
        if nxt is None:
            return
        prompt = nxt
        sync()


def _offer(
    ui: Terminal,
    session: Session,
    options: list[Option],
    shown: str,
    raw: str = "",
) -> str | None:
    """Show the workload choices. Return the first prompt, or None to stop."""
    session.message = shown
    session.screen = {
        "kind": "options",
        "message": shown,
        "options": [asdict(o) for o in options],
        "turn": session.turns,
    }
    ui.status = "waiting"
    ui.add_reply(session.turns, shown)
    ui.follow = True
    _checkpoint(session, ui, "running")
    picked = ui.multi_choose(
        "Workloads",
        "Which workloads should Raddle run?",
        _option_rows(options),
        {0},
        "Selected workloads run in this order. Runtime shows how Raddle knows it.",
    )
    if picked is None:
        return None
    session.queue = options_to_items(options, picked)
    session.phase = WORK
    session.name = session_name(session.queue, session.workload, session.stamp)
    prompt = start_item(session, 0)
    session.screen = {
        "kind": "turn",
        "prompt": prompt,
        "snapshot": snapshot(session.root),
        "turn": session.turns + 1,
        "fresh": True,
    }
    _checkpoint(session, ui, "running")
    return prompt


def _interrupted(ui: Terminal, session: Session) -> Outcome:
    _checkpoint(session, ui, "running")
    rows = summary_rows(session)
    rows.append(("Receipt", f".raddle/sessions/{session.stamp}.json", "dim"))
    rows.append(("Resume", "raddle resume --last", "dim"))
    return Outcome(rows, [])


def _conclude(
    ui: Terminal, session: Session, save: bool = True
) -> tuple[Outcome, bool]:
    """Show the summary. Return the outcome and whether another round was chosen.

    Reopening a saved summary writes nothing until the user starts new work.
    """
    ui.session_name = session.name
    if save:
        session.screen = {"kind": "summary"}
        _checkpoint(session, ui, "finished")
    rows = summary_rows(session)
    rows.append(("Receipt", f".raddle/sessions/{session.stamp}.json", "dim"))
    rows.append(("Resume", "raddle resume --last", "dim"))
    notices: list[str] = []
    again = False
    with contextlib.suppress(Quit):
        notices, again = _wrap_up(ui, session, rows)
    return Outcome(rows, notices), again


def round_prompt(session: Session, index: int) -> str:
    """The message that starts another round on one workload."""
    item = session.queue[index]
    earlier = [Result.from_dict(x) for x in item.results]
    adopted = any(r is not None and r.adoption == results.ADOPTED for r in earlier)
    state = (
        "The change from the earlier round is adopted in the working tree. "
        "Measure that state as the new baseline."
        if adopted
        else "The working tree holds the code as it is now. Measure that state "
        "as the baseline."
    )
    lines = [
        f"Round {item.round} on workload {index + 1} of {len(session.queue)}: "
        f"{item.name}",
        f"What runs: {item.runs}" if item.runs else "",
        state,
        "Use the same method and inputs as before. Check that the baseline "
        "reproduces. If it does not, say so and stop.",
        "Start a new Forge campaign. Use `next_loop` only if the earlier "
        "campaign has a recorded, packaged artifact. Without one, a fresh "
        "campaign is the right path.",
        "Earlier results stay as recorded. Do not redo or replace them.",
        f"When it is done, end with `{MARK_FINISHED}` and the `{RESULT_TAG}` block."
        if session.auto
        else "Trace the target again and ask for approval before you profile.",
    ]
    return "\n".join(line for line in lines if line)


def _begin_round(ui: Terminal, session: Session) -> str | None:
    """Reopen one workload for another round in the same session."""
    names = [f"{i.name} · {i.status}" for i in session.queue]
    index = 0
    if len(names) > 1:
        index = ui.choose(
            "Another round",
            "Which workload should get another round?",
            names,
            session.current if session.current < len(names) else 0,
            "Raddle keeps this session and all earlier results. The current "
            "project state becomes the new baseline.",
        )
    item = session.queue[index]
    item.round += 1
    item.status = RUNNING
    item.snapshot = snapshot(session.root)
    item.reference = reference_revision(session.root)
    session.current = index
    session.round = max(session.round, item.round)
    session.block = None
    session.phase = WORK
    session.approvals = 0
    session.loop_base = session.loops
    session.message = ""
    return round_prompt(session, index)


def _run_session(
    ui: Terminal,
    root: Path,
    session: Session,
    prompt: str | None,
    runner: Callable[..., Turn],
    summary: bool = False,
) -> Outcome:
    _prepare(ui, session)
    while True:
        if not summary:
            try:
                _drive(ui, session, prompt, runner)
            except Quit:
                return _interrupted(ui, session)
            finish_queue(session, "The session ended before this workload ran.")
        outcome, again = _conclude(ui, session, save=not summary)
        summary = False
        if not again:
            return outcome
        try:
            prompt = _begin_round(ui, session)
        except Quit:
            return outcome
        if prompt is None:
            return outcome


def finish_queue_failed(session: Session, error: str) -> None:
    """The user ended a session after a failed turn."""
    item = session.item
    if item is not None and item.status == RUNNING:
        close_item(session, FAILED, error or "The agent turn failed.")


def _advance(session: Session, ui: Terminal) -> bool:
    """Close the current workload. Start the next one. Return True if there is one."""
    last = session.remaining == 0
    refined = useful_name((session.block or {}).get("name"))
    close_item(session)
    if last:
        if refined:
            session.name = refined
        return False
    following = next(
        (i for i, item in enumerate(session.queue) if item.status == QUEUED), None
    )
    if following is None:
        return False
    session.next_prompt = start_item(session, following)
    session.screen = {
        "kind": "turn",
        "prompt": session.next_prompt,
        "snapshot": snapshot(session.root),
        "turn": session.turns + 1,
        "fresh": True,
    }
    ui.notify(f"next workload: {session.queue[following].name}")
    _checkpoint(session, ui, "running")
    return True


# --- entry points ----------------------------------------------------------


def _new_session(
    ui: Terminal, root: Path, agent: str | None
) -> tuple[Session, str] | None:
    chosen = setup(ui, root, agent)
    if chosen is None:
        return None
    runtime, workload, auto = chosen.runtime, chosen.workload, chosen.auto
    queue = [Item(fallback_name(workload), workload)] if workload else []
    session = Session(
        runtime,
        root,
        time.time(),
        auto=auto,
        model=runtime.model,
        effort=runtime.effort,
        workload=workload,
        phase=WORK if workload else DISCOVER,
        queue=queue,
    )
    if queue:
        start_item(session, 0)  # the kickoff message already names the workload
    return session, kickoff(root, workload, auto)


def _finish(ui: Terminal, own: bool, outcome: Outcome | None) -> int:
    if own:
        ui.close()
    if outcome is None:
        print("Nothing started.")
        return 1
    for label, value, _ in outcome.rows:
        print(f"{label:<18}{value}" if label else (f"{'':<18}{value}" if value else ""))
    for notice in outcome.notices:
        print(f"{'Done':<18}{notice}")
    return outcome.code


def _open(ui: Terminal | None) -> tuple[Terminal, bool]:
    return (
        (ui, False) if ui is not None else (Terminal(CursesScreen(), __version__), True)
    )


def start(
    root: Path,
    ui: Terminal | None = None,
    agent: str | None = None,
    runner: Callable[..., Turn] = run_turn,
) -> int:
    ui, own = _open(ui)
    outcome: Outcome | None = None
    with contextlib.suppress(Quit):
        outcome = _start(ui, root, agent, runner)
    return _finish(ui, own, outcome)


def _start(
    ui: Terminal, root: Path, agent: str | None, runner: Callable[..., Turn]
) -> Outcome | None:
    prepared = _new_session(ui, root, agent)
    if prepared is None:
        return None
    session, prompt = prepared
    return _run_session(ui, root, session, prompt, runner)


def resume(
    root: Path,
    ui: Terminal | None = None,
    runner: Callable[..., Turn] = run_turn,
    last: bool = False,
) -> int:
    ui, own = _open(ui)
    outcome: Outcome | None = None
    with contextlib.suppress(Quit):
        outcome = _resume(ui, root, runner, last)
    return _finish(ui, own, outcome)


def _resume(
    ui: Terminal, root: Path, runner: Callable[..., Turn], last: bool
) -> Outcome | None:
    saved = _pick_saved(ui, root, last)
    if saved is None:
        return None
    finished = saved.data.get("state") == "finished" and bool(saved.data.get("queue"))
    stored = saved.data.get("screen")
    pending = isinstance(stored, dict) and stored.get("kind") in ("decision", "options")
    # The approval mode belongs to new-session setup. A saved decision, workload
    # choice or summary reopens with the mode that the session already used.
    prepared = _from_saved(ui, root, saved, ask=not (finished or pending))
    if prepared is None:
        return None
    _, session = prepared
    _prepare(ui, session)
    if finished:
        return _run_session(ui, root, session, None, runner, summary=True)
    screen = session.screen or {}
    kind = screen.get("kind")
    if kind in ("decision", "options"):
        return _run_session(ui, root, session, None, runner)
    choice = _recover(ui, session, saved, screen)
    if choice is None:
        return None
    if choice == "":
        return _run_session(ui, root, session, None, runner, summary=True)
    return _run_session(ui, root, session, choice, runner)


def _recover(
    ui: Terminal, session: Session, saved: Saved, screen: dict[str, Any]
) -> str | None:
    """No decision to reopen. Say what was saved, then let the user choose.

    Return the prompt to send, ``""`` to open the saved summary, or None to stop.
    """
    done = sum(1 for i in session.queue if i.status in (DONE, SKIPPED, FAILED))
    saved_text = (
        f"{len(session.queue)} workload(s), {done} closed, "
        f"{len(session.replies)} saved reply(ies), {session.turns} turn(s)"
    )
    if screen.get("kind") != "turn":
        # A receipt from an earlier release: it has the queue and the results
        # but not the screen. The question that was open cannot be restored.
        pick = ui.choose(
            "Resume",
            "This session was saved before Raddle kept its screen.",
            [
                "Continue: ask the agent where things stand (sends one turn)",
                "Open the saved summary (sends nothing)",
                "Cancel",
            ],
            1 if not session.queue or done == len(session.queue) else 0,
            f"Raddle restored {saved_text}. It cannot show the question that was "
            "open when the session stopped.",
        )
        if pick == 2:
            return None
        return "" if pick == 1 else resume_prompt(session)
    changed = files_changed(screen.get("snapshot"), snapshot(session.root))
    item = session.item
    where = (
        f"`{item.name}`, turn {screen.get('turn', session.turns + 1)}"
        if item
        else "a turn"
    )
    if changed is None:
        seen = "Raddle cannot tell whether files changed. This is not a Git repository."
    elif changed:
        listing = ", ".join(f"`{n}`" for n in changed[:8])
        more = f" and {len(changed) - 8} more" if len(changed) > 8 else ""
        seen = f"Files changed since the turn began: {listing}{more}."
    else:
        seen = "No files changed since the turn began."
    note = (
        f"The agent was working on {where} when Raddle stopped. Raddle cannot "
        f"reattach to that turn. {seen}\n\nRestored: {saved_text}."
    )
    while True:
        pick = ui.choose(
            "Resume",
            "Where do you want to continue?",
            [
                "Continue from this checkpoint (sends one turn)",
                "Read the last response",
                "Open the saved summary (sends nothing)",
                "Cancel",
            ],
            0,
            note,
        )
        if pick == 1:
            text = session.replies[-1][1] if session.replies else "No reply was saved."
            ui.page("Last response", text)
        elif pick == 2:
            return ""
        elif pick == 3:
            return None
        else:
            return _checkpoint_prompt(session, screen, changed)


def _checkpoint_prompt(
    session: Session, screen: dict[str, Any], changed: list[str] | None
) -> str:
    sent = str(screen.get("prompt", ""))
    if screen.get("fresh") and not changed:
        return sent  # the workload had not started: nothing to check first
    lines = [resume_prompt(session)]
    if sent:
        lines.append(
            f"The user's last message may not have reached you: {sent!r}. "
            "Treat it as sent."
        )
    if changed:
        lines.append(
            "The interrupted turn may already have changed these files: "
            f"{', '.join(changed[:12])}. Inspect them first. Do not apply a "
            "change twice and do not redo finished work."
        )
    else:
        lines.append("No files changed since that turn began.")
    return "\n".join(lines)


def _show_saved(ui: Terminal, root: Path, saved: Saved) -> None:
    """Open a saved session's summary. No agent work starts."""
    prepared = _from_saved(ui, root, saved, ask=False)
    if prepared is None:
        return
    _, session = prepared
    rows = summary_rows(session)
    rows.append(("Receipt", f".raddle/sessions/{saved.stamp}.json", "dim"))
    ui.summary(rows, [("exit", "Back")], title=f"Saved session · {session.name}")


def stats_screen(root: Path, ui: Terminal | None = None) -> int:
    """``raddle stats`` in a terminal."""
    ui, own = _open(ui)
    try:
        with contextlib.suppress(Quit):
            statsview.view(ui, root, lambda saved: _show_saved(ui, root, saved))
    finally:
        if own:
            ui.close()
    return 0


def home(
    root: Path,
    ui: Terminal | None = None,
    runner: Callable[..., Turn] = run_turn,
) -> int:
    """The repo guide: set up on first use, otherwise a menu."""
    ui, own = _open(ui)
    outcome: Outcome | None = None
    with contextlib.suppress(Quit):
        outcome = _home(ui, root, runner)
    return _finish(ui, own, outcome)


def _home(ui: Terminal, root: Path, runner: Callable[..., Turn]) -> Outcome | None:
    if first_use(root):
        ui.message("Welcome to Raddle", WELCOME)
        return _start(ui, root, None, runner)
    while True:
        saved = resumable(root)
        has_results = bool(stats.collect(root))
        menu = [("start", "Start: begin a new session")]
        if saved:
            menu.append(("resume", f"Resume: continue one of {len(saved)} session(s)"))
        if has_results:
            menu.append(("stats", "Stats: results by workload"))
        menu += [
            ("help", "Help: commands and where to get help"),
            ("quit", "Quit"),
        ]
        recent = list_sessions(root)
        note = (
            f"{len(recent)} saved session(s). Most recent: {recent[0].name}, "
            f"{recent[0].date}."
            if recent
            else ""
        )
        index = ui.choose(
            "Raddle", "What do you want to do?", [m[1] for m in menu], 0, note
        )
        action = menu[index][0]
        if action == "start":
            return _start(ui, root, None, runner)
        if action == "resume":
            outcome = _resume(ui, root, runner, False)
            if outcome is not None:
                return outcome
        elif action == "stats":
            statsview.view(ui, root, lambda saved: _show_saved(ui, root, saved))
        elif action == "help":
            ui.page("Help", guide.help_markdown())
        else:
            return Outcome([], [])


# --- receipt ---------------------------------------------------------------


def write_receipt(session: Session, state: str = "finished") -> Path | None:
    """Save the session without absolute paths, host names or user names."""
    directory = session.root / ".raddle" / "sessions"
    now = time.time()
    receipt = {
        "schema": 3,
        "session_id": session.stamp,
        "name": session.name,
        "raddle": session.build.version,
        "build": session.build.to_dict(),
        "resumed_with": session.resumed_with,
        "agent": session.runtime.name,
        "agent_session": session.session_id,
        "agent_session_origin": session.session_origin or session.session_id,
        "state": state,
        "phase": session.phase,
        "workflow": "auto" if session.auto or session.loops > 0 else "review",
        "auto": session.auto or session.loops > 0,
        "tool_permissions": {
            "requested": session.runtime.tool_mode,
            "effective": session.effective_mode,
            "provider": session.runtime.name,
        },
        "advisor": session.runtime.advisor,
        "workload": session.workload.replace(str(session.root), "."),
        "started_epoch": session.origin,
        "updated_epoch": now,
        "turns": session.turns,
        "model": session.model or "default",
        "effort": session.effort or "default",
        "automatic_loops": session.loops,
        "answers": dict(session.answers),
        "tools": dict(session.tools),
        "permissions": dict(session.permissions),
        "usage": {
            "input_tokens": session.usage.input_tokens,
            "output_tokens": session.usage.output_tokens,
            "cached_tokens": session.usage.cached_tokens,
            "cost_usd": session.usage.cost_usd,
        },
        "agent_seconds": round(session.agent_seconds, 1),
        "round": session.round,
        "approvals": session.approvals,
        "loop_base": session.loop_base,
        "screen": session.screen,
        "replies": [
            {"turn": turn, "text": text} for turn, text in session.replies[-40:]
        ],
        "queue": [item.to_dict() for item in session.queue],
        "current": session.current,
        "results": [r.to_dict() for r in all_results(session)],
        "files_before": session.files_before,
        "pr": {"change": session.change, "reproduce": session.reproduce},
    }
    try:
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{session.stamp}.json"
        temporary = path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        os.replace(temporary, path)  # a crash never leaves half a receipt
    except OSError:
        return None
    return path


def preview(root: Path, agent: str | None = None) -> int:
    """Print the first agent turn as JSON without starting it."""
    names = available()
    config = read_config(root, capabilities=False) if config_path(root).exists() else {}
    name = agent or config.get("agent") or (names[0] if names else "")
    runtime = build(name, config.get("model", ""), config.get("effort", ""))
    print(
        json.dumps(
            {
                "mode": "guided",
                "cwd": str(root),
                "argv": runtime.command(""),
                "stdin": "kickoff prompt (not shown)",
            },
            indent=2,
        )
    )
    return 0
