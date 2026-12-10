"""Wrap-up actions against a local remote and a fake GitHub CLI."""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

from pytest import MonkeyPatch

from raddle.wrapup import changed_files, open_pr, pr_unavailable, save_report


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout


def test_pull_request_branches_commits_pushes_and_calls_gh(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    remote = tmp_path / "remote.git"
    project = tmp_path / "project"
    git(tmp_path, "init", "-q", "--bare", str(remote))
    project.mkdir()
    git(project, "init", "-q", "-b", "main")
    git(project, "config", "user.email", "a@example.com")
    git(project, "config", "user.name", "A")
    (project / "code.py").write_text("x = 1\n")
    git(project, "add", ".")
    git(project, "commit", "-qm", "init")
    git(project, "remote", "add", "origin", str(remote))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text('#!/bin/sh\ncat > "$0.body"\necho https://example.test/pr/1\n')
    gh.chmod(gh.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")

    assert "no uncommitted changes" in pr_unavailable(project)
    (project / "code.py").write_text("x = 2\n")
    (project / ".raddle").mkdir()
    (project / ".raddle" / "state.json").write_text("{}")
    assert changed_files(project) == ["code.py"]
    assert pr_unavailable(project) == ""

    url = open_pr(project, "20261210T000000Z", "perf: x", "body text\n")
    assert url == "https://example.test/pr/1"
    assert (bin_dir / "gh.body").read_text() == "body text\n"
    assert git(project, "branch", "--show-current").strip() == "raddle/20261210T000000Z"
    assert "raddle/20261210T000000Z" in git(remote, "branch")
    assert not (project / ".raddle").is_dir() or "state.json" not in git(
        project, "show", "--stat", "HEAD"
    )


def test_report_is_a_readable_file(tmp_path: Path) -> None:
    name = save_report(tmp_path, [("Result", "240x faster", "good")], "Done.")
    text = (tmp_path / name).read_text()
    assert "**Result:** 240x faster" in text and "Done." in text
