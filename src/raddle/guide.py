"""The command guide that ``raddle help``, ``--help`` and the home screen show."""

from __future__ import annotations

COMMANDS = (
    ("raddle", "Open the guide. It sets up this repo on first use."),
    ("raddle start", "Start a new session."),
    ("raddle resume", "Pick a saved session from this repo and continue it."),
    ("raddle resume --last", "Continue the most recent session."),
    ("raddle stats", "Show saved results by workload."),
    ("raddle help", "Show this guide."),
)

HOW = (
    "Run raddle in a Git repository that you already use.",
    "Pick a coding agent, a workload and how much you approve.",
    "The agent proposes a change. Raddle checks it against the original code.",
    "Review the result. Save a report or open a pull request.",
)

SUPPORT = (
    "Questions and bugs: https://github.com/magnusgp/raddle/issues",
    "Security: see SECURITY.md in the repository.",
    "Docs: https://raddle.eu/docs",
)

NEEDS_TERMINAL = (
    "This command needs an interactive terminal. Run it in a terminal window.\n"
    "To read results without one, run: raddle stats"
)


def help_text() -> str:
    width = max(len(command) for command, _ in COMMANDS)
    lines = ["Commands", ""]
    lines += [f"  {command:<{width}}  {what}" for command, what in COMMANDS]
    lines += ["", "How it works", ""]
    lines += [f"  {number}. {step}" for number, step in enumerate(HOW, 1)]
    lines += ["", "Get help", ""]
    lines += [f"  {line}" for line in SUPPORT]
    return "\n".join(lines) + "\n"


def help_markdown() -> str:
    lines = ["## Commands", ""]
    lines += [f"- `{command}`: {what}" for command, what in COMMANDS]
    lines += ["", "## How it works", ""]
    lines += [f"{number}. {step}" for number, step in enumerate(HOW, 1)]
    lines += ["", "## Get help", ""]
    lines += [f"- {line}" for line in SUPPORT]
    return "\n".join(lines) + "\n"
