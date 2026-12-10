"""What the user can do with a finished session: save a report or open a PR.

Both actions run only when the user picks them in the summary. Raddle never
commits, pushes or opens a pull request on its own.
"""

from __future__ import annotations

import re
import shutil
import subprocess  # nosec B404 # argv arrays only, no shell
from pathlib import Path

REPORT = "raddle-report.md"
TIMEOUT = 120


def _git(root: Path, *args: str, stdin: str | None = None) -> str:
    result = subprocess.run(  # nosec B603 B607 # fixed argv, no shell
        ["git", *args],
        cwd=root,
        input=stdin,
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        check=False,
    )
    if result.returncode:
        detail = (result.stderr or result.stdout).strip().splitlines()
        raise RuntimeError(f"git {args[0]}: {detail[-1] if detail else 'failed'}")
    return result.stdout


def report_text(rows: list[tuple[str, str, str]], message: str) -> str:
    lines = ["# Raddle report", ""]
    lines += [f"- **{label}:** {value}" for label, value, _ in rows if label and value]
    lines += [""] + [value for label, value, _ in rows if value and not label]
    if message.strip():
        lines += ["", "## Final agent report", "", message.strip()]
    return "\n".join(lines).rstrip() + "\n"


def save_report(root: Path, rows: list[tuple[str, str, str]], message: str) -> str:
    """Write the report into the project. Return the file name."""
    (root / REPORT).write_text(report_text(rows, message), encoding="utf-8")
    return REPORT


def changed_files(root: Path) -> list[str]:
    """Files with uncommitted changes, without Raddle's own state and report."""
    try:
        out = _git(root, "status", "--porcelain", "-z", "--untracked-files=all")
    except (OSError, RuntimeError, subprocess.SubprocessError):
        return []
    names = [entry[3:] for entry in out.split("\0") if len(entry) > 3]
    return [n for n in names if not n.startswith(".raddle/") and n != REPORT]


def pr_unavailable(root: Path) -> str:
    """Return why a pull request cannot be opened, or an empty string."""
    if shutil.which("gh") is None:
        return "The GitHub CLI (gh) is not installed."
    try:
        if not _git(root, "remote").strip():
            return "This repository has no remote."
    except (OSError, RuntimeError, subprocess.SubprocessError):
        return "This is not a Git repository."
    if not changed_files(root):
        return "There are no uncommitted changes to propose."
    return ""


def open_pr(root: Path, stamp: str, title: str, body: str) -> str:
    """Branch, commit, push and open a pull request. Return its URL."""
    files = changed_files(root)
    if not files:
        raise RuntimeError("no uncommitted changes")
    branch = "raddle/" + re.sub(r"[^A-Za-z0-9._-]", "-", stamp)[:40]
    _git(root, "switch", "-c", branch)
    _git(root, "add", "--", *files)
    _git(root, "commit", "-m", title, "-m", "Accelerated and checked with Raddle.")
    _git(root, "push", "-u", "origin", branch)
    result = subprocess.run(  # nosec B603 B607 # fixed argv, no shell
        ["gh", "pr", "create", "--title", title, "--body-file", "-"],
        cwd=root,
        input=body,
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        check=False,
    )
    if result.returncode:
        detail = (result.stderr or result.stdout).strip().splitlines()
        raise RuntimeError(
            f"gh pr create: {detail[-1] if detail else 'failed'} "
            f"(the branch {branch} was pushed)"
        )
    return result.stdout.strip().splitlines()[-1] if result.stdout.strip() else branch
