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


def save_report(root: Path, text: str) -> str:
    """Write the report into the project. Return the file name."""
    (root / REPORT).write_text(text, encoding="utf-8")
    return REPORT


def _ignored(name: str) -> bool:
    return name.startswith(".raddle/") or name == REPORT


def snapshot(root: Path) -> dict[str, str] | None:
    """Content hashes of every path that Git reports as changed.

    This is the only evidence of file changes. It does not depend on timing or
    ledger evidence. Return None outside a Git repository, so callers can say
    "cannot tell" and never claim "unchanged".
    """
    try:
        out = _git(root, "status", "--porcelain", "-z", "--untracked-files=all")
    except (OSError, RuntimeError, subprocess.SubprocessError):
        return None
    entries = out.split("\0")
    names: list[str] = []
    index = 0
    while index < len(entries):
        entry = entries[index]
        index += 1
        if len(entry) < 4:
            continue
        names.append(entry[3:])
        if entry[0] in "RC":  # a rename or copy lists its source next
            index += 1
    state: dict[str, str] = {}
    for name in names:
        if _ignored(name):
            continue
        path = root / name
        if not path.is_file():
            state[name] = "deleted"
            continue
        try:
            state[name] = _git(root, "hash-object", "--", name).strip()
        except (OSError, RuntimeError, subprocess.SubprocessError):
            state[name] = "unreadable"
    return state


def files_changed(
    before: dict[str, str] | None, after: dict[str, str] | None
) -> list[str] | None:
    """Paths whose content differs between two snapshots, or None if unknown."""
    if before is None or after is None:
        return None
    return sorted(
        name
        for name in before.keys() | after.keys()
        if before.get(name, "clean") != after.get(name, "clean")
    )


def reference_revision(root: Path) -> str:
    """The short Git revision of the project, marked when it has local changes."""
    try:
        head = _git(root, "rev-parse", "--short=12", "HEAD").strip()
    except (OSError, RuntimeError, subprocess.SubprocessError):
        return ""
    try:
        dirty = _git(root, "status", "--porcelain", "--untracked-files=no").strip()
    except (OSError, RuntimeError, subprocess.SubprocessError):
        dirty = ""
    return head + ("+local changes" if dirty else "")


def changed_files(root: Path) -> list[str]:
    """Files with uncommitted changes, without Raddle's own state and report."""
    try:
        out = _git(root, "status", "--porcelain", "-z", "--untracked-files=all")
    except (OSError, RuntimeError, subprocess.SubprocessError):
        return []
    names = [entry[3:] for entry in out.split("\0") if len(entry) > 3]
    return [n for n in names if not n.startswith(".raddle/") and n != REPORT]


def pr_unavailable(root: Path, files: list[str] | None = None) -> str:
    """Return why a pull request cannot be opened, or an empty string."""
    if shutil.which("gh") is None:
        return "The GitHub CLI (gh) is not installed."
    try:
        if not _git(root, "remote").strip():
            return "This repository has no remote."
    except (OSError, RuntimeError, subprocess.SubprocessError):
        return "This is not a Git repository."
    if not (changed_files(root) if files is None else files):
        return "This session changed no files to propose."
    return ""


def open_pr(
    root: Path,
    stamp: str,
    title: str,
    body: str,
    footer: str = "",
    files: list[str] | None = None,
) -> str:
    """Branch, commit, push and open a pull request. Return its URL.

    Only the files that the session changed go into the commit. Other local
    changes stay where they are.
    """
    files = changed_files(root) if files is None else files
    if not files:
        raise RuntimeError("no files to commit")
    branch = "raddle/" + re.sub(r"[^A-Za-z0-9._-]", "-", stamp)[:40]
    _git(root, "switch", "-c", branch)
    _git(root, "add", "--", *files)
    _git(root, "commit", "-m", title, *(["-m", footer] if footer else []))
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
