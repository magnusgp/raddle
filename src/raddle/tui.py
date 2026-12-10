"""Guided terminal session.

Raddle owns the setup choices and the approval gates. The coding agent runs one
turn at a time through its headless interface, inside a full-screen terminal UI
(``raddle.ui``). The session ends with a summary read from the Forge ledger and
the runtime's own usage report.
"""

from __future__ import annotations

import contextlib
import json
import re
import subprocess  # nosec B404 # argv arrays only, no shell
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from raddle import __version__
from raddle.agent import config_path, init, models, read_config
from raddle.ledger import CampaignSummary, find_campaigns
from raddle.runtime import (
    CLAUDE_ALLOWED_TOOLS,
    RUNTIMES,
    Runtime,
    Turn,
    Usage,
    available,
    build,
    run_turn,
)
from raddle.ui import CursesScreen, Quit, Terminal, clean
from raddle.wrapup import changed_files, open_pr, pr_unavailable, save_report

WORKTREES = ".raddle/worktrees"


GATES = {
    "a": "Approve.",
    "d": "Decline. Stop here. Keep the original code and the measured findings.",
}


@dataclass
class Session:
    runtime: Runtime
    root: Path
    started: float
    session_id: str = ""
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
    base_seconds: float = 0.0
    origin: float = 0.0
    stamp: str = ""
    perm_base: Counter[str] = field(default_factory=Counter)

    def __post_init__(self) -> None:
        self.origin = self.origin or self.started
        self.stamp = self.stamp or datetime.fromtimestamp(self.origin, UTC).strftime(
            "%Y%m%dT%H%M%SZ"
        )

    def seconds(self) -> float:
        return self.base_seconds + time.time() - self.started


MARK_CONTINUE = "RADDLE: continue"
MARK_FINISHED = "RADDLE: finished"
MARK_BLOCKED = "RADDLE: blocked"
MAX_LOOPS = 20

AUTO_RULES = (
    "- Full auto: the user chose to let you run until no more improvement is",
    "  found. The user pre-approved the target, the plan, every loop, the",
    "  environment setup that the skill asks for (such as raddle init in this",
    "  project) and adopting the best validated candidate into the working tree.",
    "  Do not ask for approval. Decide, and state what you decided.",
    "  Choose the most representative workload yourself. Run the Forge gate on",
    "  every candidate and keep only validated ones.",
    f"- End a turn with the exact line `{MARK_CONTINUE}` when work remains.",
    "  Raddle then sends you straight on.",
    "- When another loop is unlikely to help, adopt the best validated candidate,",
    "  verify it, summarize the result and end with the exact line",
    f"  `{MARK_FINISHED}`. Do not ask whether to run another loop.",
    f"- Use `{MARK_BLOCKED}` only when you cannot go on without the user,",
    "  for example missing access or a decision that is not yours.",
)


def kickoff(root: Path, workload: str, auto: bool = False) -> str:
    """The first message. It extends the installed skill's own kickoff text."""
    choice = (
        f"The user wants this workload accelerated: {workload}"
        if workload
        else "The user wants you to inspect this project and propose one workload."
    )
    rules = (
        "Use the installed raddle-accelerate skill.",
        choice,
        "A Raddle terminal runs this session. It shows your final message of",
        "each turn, rendered from Markdown, and sends the user's answer as the",
        "next message. If a tool needs permission, Raddle asks the user. If the",
        "user denies it, do not work around it. Rules:",
        *(
            ()
            if auto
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
                f"- When the campaign is over, add the exact line `{MARK_FINISHED}`.",
            )
        ),
        "- Never commit, push or open a pull request.",
        "  Keep source and data on this machine.",
        "Begin.",
    )
    return "\n".join(rules)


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


def _pick_model(ui: Terminal, agent: str, current: str) -> str | None:
    """Return a model name, or "" for the agent's default, or None to stop."""
    known = list(CLAUDE_MODELS) if agent == "claude" else list(models(agent))
    options = ["Agent default", *known, "Another model name…"]
    default = 1 + known.index(current) if current in known else 0
    index = ui.choose(
        "Step 4 of 7 · Model",
        "Which model should the agent use?",
        options,
        default,
        VARIES,
    )
    if index == 0:
        return ""
    if index <= len(known):
        return known[index - 1]
    name = ui.ask("Step 4 of 7 · Model", "Model name, as the agent expects it")
    if name is None:
        return None
    name = name.strip()
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,199}", name) is None:
        ui.message("Not a model name", "Use letters, digits and . _ : / - only.")
        return _pick_model(ui, agent, current)
    return name


def _pick_effort(ui: Terminal, agent: str, model: str, current: str) -> str:
    levels = (
        list(CLAUDE_EFFORTS)
        if agent == "claude"
        else models(agent).get(model, ["low", "medium", "high"])
    )
    options = ["Agent default", *levels]
    default = 1 + levels.index(current) if current in levels else 0
    index = ui.choose(
        "Step 5 of 7 · Effort",
        "How much effort should the agent spend?",
        options,
        default,
        VARIES,
    )
    return "" if index == 0 else levels[index - 1]


def setup(
    ui: Terminal, root: Path, agent: str | None
) -> tuple[Runtime, str, bool] | None:
    """Collect agent, project and workload. Return None when the user stops."""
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
            "Step 1 of 7 · Agent",
            "Which agent runs the session?",
            labels,
            default,
            "Raddle uses the sign-in and subscription that this agent already has. "
            "Raddle does not read or store credentials.",
        )
    ]
    if not ui.confirm("Step 2 of 7 · Project", "Run in this project?", f"`{root}`"):
        return None
    if not _skill_installed(root, picked):
        folder = ".agents" if picked == "codex" else ".claude"
        if not ui.confirm(
            "Step 2 of 7 · Project",
            "Install the Raddle skill in this project?",
            f"The skill is missing. It adds files under `{folder}/skills/`.",
        ):
            return None
        init(root, picked)
    mode = ui.choose(
        "Step 3 of 7 · Workload",
        "What should Raddle measure?",
        ["Let the agent inspect this project and suggest one", "I will describe it"],
    )
    workload = ""
    if mode == 1:
        answer = ui.ask(
            "Step 3 of 7 · Workload",
            "Describe the workload or paste its command",
        )
        if answer is None:
            return None
        workload = answer
    same = config.get("agent") == picked
    model = _pick_model(ui, picked, config.get("model", "") if same else "")
    if model is None:
        return None
    effort = _pick_effort(ui, picked, model, config.get("effort", "") if same else "")
    auto = (
        ui.choose(
            "Step 6 of 7 · Mode",
            "How should the session run?",
            [
                "You approve each step: target, plan, every loop and adoption",
                "Full auto: run until no more improvements are found",
            ],
            0,
            "Full auto picks the workload, plans, builds and validates each "
            "candidate, and loops while it finds improvements. Raddle still asks "
            "before anything is adopted, and the agent's permission asks still "
            "open a dialog. Press Esc at any time to stop the agent.",
        )
        == 1
    )
    runtime = build(picked, model, effort)
    allowed = (
        ", ".join(CLAUDE_ALLOWED_TOOLS)
        if runtime.name == "claude"
        else "workspace-write sandbox"
    )
    rows = [
        ("Agent", runtime.label),
        ("Model", model or "the agent's default"),
        ("Effort", effort or "the agent's default"),
        (
            "Mode",
            "full auto, until no more improvements are found"
            if auto
            else "you approve each step",
        ),
        ("Project", f"`{root}`"),
        ("Workload", workload or "chosen by the agent, and shown to you for approval"),
        ("Files", f"the agent edits only this project and `{WORKTREES}/`"),
        (
            "Approvals",
            "you approve the adoption of any change"
            if auto
            else "you answer at each gate: target, plan, adoption",
        ),
        (
            "Permissions",
            "anything else the agent asks for opens a dialog"
            if runtime.name == "claude"
            else "Codex runs in its sandbox and cannot ask during a turn",
        ),
        ("Not done", "no commit, no push, no pull request, no upload"),
        ("Allowed", allowed),
    ]
    ui.agent, ui.auto = runtime.label, auto
    ui.model, ui.effort = runtime.model, runtime.effort
    if not ui.review(
        "Step 7 of 7 · Review",
        "Check the plan before it starts",
        rows,
        "Start session begins the first agent turn.",
    ):
        return None
    ui.agent = runtime.label
    ui.auto = auto
    return runtime, workload, auto


def _format_duration(seconds: float) -> str:
    minutes, rest = divmod(int(seconds), 60)
    return f"{minutes}m {rest:02d}s" if minutes else f"{rest}s"


def _format_ns(value: int) -> str:
    if value >= 1_000_000:
        return f"{value / 1e6:.2f} ms"
    return f"{value / 1e3:.1f} µs"


def summary_rows(
    session: Session, campaigns: list[CampaignSummary]
) -> list[tuple[str, str, str]]:
    """Rows of ``(label, value, style)`` for the final overview."""
    rows: list[tuple[str, str, str]] = []
    usage = session.usage
    cost = f" · ${usage.cost_usd:.2f} reported" if usage.cost_usd is not None else ""
    tools = ", ".join(f"{n} × {c}" for n, c in session.tools.most_common())
    rows += [
        (
            "Agent",
            f"{session.runtime.label} · {session.turns} turn(s) · "
            f"{session.answers['a']} approval(s) · "
            f"{session.answers['c']} change request(s) · "
            f"{session.answers['d']} decline(s)",
            "",
        ),
        (
            "Setup",
            f"{session.model or 'default model'} · "
            f"{session.effort or 'default effort'} · "
            + (
                f"full auto, {session.loops} automatic loop(s)"
                if session.auto or session.loops
                else "you approved each step"
            ),
            "",
        ),
        ("Time", _format_duration(session.seconds()), ""),
        (
            "Tokens",
            f"{usage.input_tokens:,} in · {usage.output_tokens:,} out · "
            f"{usage.cached_tokens:,} cached{cost}",
            "",
        ),
        (
            "Tools",
            f"{sum(session.tools.values())} calls" + (f" · {tools}" if tools else ""),
            "",
        ),
    ]
    if session.permissions:
        asks = ", ".join(f"{c} {k}" for k, c in session.permissions.items())
        rows.append(
            ("Permissions", f"asked {sum(session.permissions.values())} · {asks}", "")
        )
    rows.append(("", "", ""))
    if not campaigns:
        rows += [
            ("Result", "No Forge campaign was recorded in this session.", "warn"),
            ("", "Your code is unchanged by Raddle.", "dim"),
        ]
        return rows
    for campaign in campaigns:
        rows.append(("Campaign", campaign.campaign_id, ""))
        rows.append(
            (
                "Baseline",
                f"{_format_ns(campaign.baseline_ns)} median · {campaign.repeat} "
                f"repeats · scope {campaign.scope}",
                "",
            )
        )
        for experiment in campaign.experiments:
            if experiment.accepted and experiment.median_ns:
                rows.append(
                    (
                        "Change",
                        "accepted · validated before timing · "
                        f"{_format_ns(experiment.median_ns)} median",
                        "good",
                    )
                )
            else:
                reason = (
                    f" · {clean(experiment.rejection_reason)}"
                    if experiment.rejection_reason
                    else ""
                )
                rows.append(
                    ("Change", (experiment.status or "rejected") + reason, "bad")
                )
        speedup = campaign.speedup
        if speedup is not None:
            rows.append(
                (
                    "Result",
                    f"{speedup:,.1f}× faster than the baseline"
                    " · this machine, this workload",
                    "good",
                )
            )
        else:
            rows.append(
                (
                    "Result",
                    "No change passed the checks and improved on the original.",
                    "warn",
                )
            )
        rows.append(
            (
                "Artifact",
                "packaged with evidence" if campaign.artifact else "not packaged",
                "",
            )
        )
    rows += [
        ("", "These numbers describe one run on this machine.", "dim"),
        ("", "They do not predict other workloads.", "dim"),
    ]
    return rows


def _auto_step(message: str, session: Session) -> tuple[str, str, str]:
    """Strip the markers. Return ``(text to show, action, next prompt)``.

    The action is ``send`` (Raddle answers for the user), ``finish`` (the
    campaign is over, go to the summary), ``final`` (a finished campaign that
    the user decides on) or ``ask`` (the user decides).
    """
    lines = message.rstrip().splitlines()
    last = lines[-1].strip().strip("`") if lines else ""
    marked = last in (MARK_CONTINUE, MARK_FINISHED, MARK_BLOCKED)
    shown = "\n".join(lines[:-1]).rstrip() if marked else message
    if last == MARK_FINISHED:
        return shown, "finish" if session.auto else "final", ""
    if not session.auto or last == MARK_BLOCKED:
        return shown, "ask", ""
    if session.loops >= MAX_LOOPS:
        note = f"Raddle stopped the automatic loop after {MAX_LOOPS} turns."
        return f"{shown}\n\n{note}", "ask", ""
    session.loops += 1
    return shown, "send", "Continue." if last == MARK_CONTINUE else GATES["a"]


RESUME = (
    "The user resumed this Raddle session. Say where the campaign stands in "
    "two or three sentences, then propose the next step, for example one more "
    "loop against the current incumbent. "
)


def resume_prompt(auto: bool) -> str:
    if auto:
        return (
            RESUME
            + "Full auto is on again: decide and go on without asking. "
            + f"End each turn with `{MARK_CONTINUE}` while work remains, "
            + f"`{MARK_FINISHED}` when done, or `{MARK_BLOCKED}` if you need the user."
        )
    return (
        RESUME
        + f"Ask one clear question. Add `{MARK_FINISHED}` if the campaign is over."
    )


def list_sessions(root: Path) -> list[tuple[Path, dict[str, Any]]]:
    """Saved sessions that can be resumed, newest first."""
    found: list[tuple[Path, dict[str, Any]]] = []
    for path in sorted((root / ".raddle" / "sessions").glob("*.json"), reverse=True):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get("agent_session"):
            found.append((path, data))
    return found


def _label(path: Path, data: dict[str, Any]) -> str:
    speedups = [c.get("speedup") for c in data.get("campaigns", []) if c.get("speedup")]
    best = f" · {max(speedups):,.1f}×" if speedups else ""
    return (
        f"{path.stem} · {data.get('agent', '?')} · {data.get('turns', 0)} turn(s)"
        f" · {data.get('state', 'finished')}{best}"
    )


def resume_setup(ui: Terminal, root: Path) -> tuple[Runtime, Session] | None:
    saved = list_sessions(root)
    if not saved:
        ui.message(
            "Nothing to resume",
            "No saved session with an agent session was found in this project.",
        )
        return None
    index = ui.choose(
        "Resume",
        "Which session do you want to continue?",
        [_label(path, data) for path, data in saved],
        0,
        "The agent keeps its own history. Raddle restores the counters.",
    )
    path, data = saved[index]
    try:
        runtime = build(
            str(data.get("agent", "")),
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
    auto = (
        ui.choose(
            "Resume · Mode",
            "How should the session run?",
            ["You approve each step", "Full auto: run until no more improvements"],
            1 if data.get("auto") else 0,
            VARIES,
        )
        == 1
    )
    session = Session(
        runtime,
        root,
        time.time(),
        session_id=str(data["agent_session"]),
        turns=int(data.get("turns", 0)),
        auto=auto,
        model=runtime.model,
        effort=runtime.effort,
        workload=str(data.get("workload", "")),
        base_seconds=float(data.get("seconds", 0.0)),
        origin=float(data.get("started_epoch", time.time())),
        stamp=path.stem,
    )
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
    ui.agent, ui.auto = runtime.label, auto
    ui.model, ui.effort = runtime.model, runtime.effort
    ui.turns = session.turns
    return runtime, session


def _checkpoint(session: Session, ui: Terminal, state: str) -> list[CampaignSummary]:
    """Save the receipt. It also lets an interrupted session be resumed."""
    session.permissions = session.perm_base + ui.permissions
    campaigns = find_campaigns(session.root, session.origin - 1)
    write_receipt(session, campaigns, state)
    return campaigns


def _pr_body(rows: list[tuple[str, str, str]]) -> str:
    lines = [f"- **{label}:** {value}" for label, value, _ in rows if label and value]
    return "\n".join(["Accelerated and checked with Raddle.", "", *lines]) + "\n"


def _wrap_up(
    ui: Terminal, session: Session, rows: list[tuple[str, str, str]]
) -> list[str]:
    """The summary and what to do with the result. Return the notices."""
    notices: list[str] = []
    root = session.root
    while True:
        blocked = pr_unavailable(root)
        actions = [("exit", "Exit"), ("save", "Save report to a file")]
        if not blocked:
            actions.append(("pr", "Create a pull request"))
        shown = rows + [("", "", "")] + [("Done", n, "good") for n in notices]
        if blocked:
            shown.append(("Pull request", blocked, "dim"))
        choice = ui.summary(shown, actions)
        if choice == "exit":
            return notices
        if choice == "save":
            name = save_report(root, rows, session.message)
            notices.append(f"Saved the report to {name}")
        elif choice == "pr":
            files = changed_files(root)
            listing = "\n".join(f"- `{name}`" for name in files[:12])
            more = f"\n- and {len(files) - 12} more" if len(files) > 12 else ""
            if not ui.confirm(
                "",
                "Create a pull request?",
                "Raddle will create the branch `raddle/" + session.stamp + "`, "
                "commit these files, push the branch to `origin` and open a pull "
                f"request with the GitHub CLI.\n\n{listing}{more}",
                yes="Create pull request",
                no="Cancel",
                default=False,
            ):
                continue
            try:
                url = open_pr(
                    root,
                    session.stamp,
                    "perf: accelerate " + (session.workload[:60] or "workload"),
                    _pr_body(rows),
                )
            except (RuntimeError, OSError, subprocess.SubprocessError) as error:
                notices.append(clean(str(error))[:200])
            else:
                notices.append(f"Opened {url}")


def run(
    root: Path,
    ui: Terminal | None = None,
    agent: str | None = None,
    runner: Callable[..., Turn] = run_turn,
    resume: bool = False,
) -> int:
    own = ui is None
    ui = ui or Terminal(CursesScreen(), __version__)
    session: Session | None = None
    rows: list[tuple[str, str, str]] = []
    notices: list[str] = []
    try:
        try:
            if resume:
                resumed = resume_setup(ui, root)
                chosen = None
                if resumed:
                    runtime, session = resumed
                    prompt = resume_prompt(session.auto)
                    chosen = (runtime, session.workload, session.auto)
            else:
                chosen = setup(ui, root, agent)
        except Quit:
            chosen = None
        if chosen is None:
            if own:
                ui.close()
            print("Nothing started.")
            return 1
        runtime, workload, auto = chosen
        _exclude_raddle_state(root)
        if session is None:
            session = Session(
                runtime,
                root,
                time.time(),
                auto=auto,
                model=runtime.model,
                effort=runtime.effort,
                workload=workload,
            )
            prompt = kickoff(root, workload, auto)
        session.perm_base = Counter(session.permissions)
        ui.model, ui.effort = session.model, session.effort
        try:
            while True:
                try:
                    turn = ui.run_turn(
                        runner, runtime, root, prompt, session.session_id
                    )
                except OSError as error:
                    ui.message(f"Cannot run {runtime.label}", str(error))
                    break
                session.turns += 1
                ui.turns = session.turns
                session.session_id = turn.session_id or session.session_id
                session.usage.add(turn.usage)
                session.tools.update(turn.tools)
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
                            break
                        prompt = answer[1] or GATES.get(answer[0], "")
                        session.answers[answer[0]] += 1
                        continue
                    if not ui.confirm(
                        "",
                        "The agent turn failed",
                        clean(turn.error)[:400] + "\n\nTry again?",
                        yes="Try again",
                        no="End session",
                    ):
                        break
                    continue
                shown, action, reply = _auto_step(turn.message, session)
                session.message = shown
                ui.loops = session.loops
                _checkpoint(session, ui, "running")
                if action == "send":
                    session.answers["auto"] += 1
                    prompt = reply
                    continue
                if action == "finish":
                    break
                answer = ui.decide(shown, session.turns, final=action == "final")
                if answer is None:
                    break
                code, text = answer
                session.answers[code] += 1
                prompt = text or GATES[code]
        except Quit:
            pass
        campaigns = _checkpoint(session, ui, "finished")
        rows = summary_rows(session, campaigns)
        rows.append(("Receipt", f".raddle/sessions/{session.stamp}.json", "dim"))
        rows.append(("Resume", "raddle start --resume", "dim"))
        with contextlib.suppress(Quit):
            notices = _wrap_up(ui, session, rows)
    finally:
        if own:
            ui.close()
    for label, value, _ in rows:
        print(f"{label:<12}{value}" if label else (f"{'':<12}{value}" if value else ""))
    for notice in notices:
        print(f"{'Done':<12}{notice}")
    return 0


def write_receipt(
    session: Session, campaigns: list[CampaignSummary], state: str = "finished"
) -> Path | None:
    """Save the summary without absolute paths, host names or user names."""
    directory = session.root / ".raddle" / "sessions"
    receipt = {
        "raddle": __version__,
        "agent": session.runtime.name,
        "agent_session": session.session_id,
        "state": state,
        "auto": session.auto or session.loops > 0,
        "workload": session.workload.replace(str(session.root), "."),
        "started_epoch": session.origin,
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
        "seconds": round(session.seconds(), 1),
        "campaigns": [
            {
                "campaign_id": item.campaign_id,
                "timing_scope": item.scope,
                "repeat": item.repeat,
                "baseline_median_ns": item.baseline_ns,
                "experiments": [
                    {
                        "status": e.status,
                        "accepted": e.accepted,
                        "median_ns": e.median_ns,
                        "rejection_reason": e.rejection_reason,
                    }
                    for e in item.experiments
                ],
                "speedup": item.speedup,
                "artifact": item.artifact,
            }
            for item in campaigns
        ],
    }
    try:
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{session.stamp}.json"
        path.write_text(
            json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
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
