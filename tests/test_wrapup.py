"""Wrap-up actions against a local remote and a fake GitHub CLI."""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

from pytest import MonkeyPatch

from raddle.buildinfo import Build
from raddle.results import IMPROVED, Result, commit_footer, pr_body, pr_title
from raddle.wrapup import (
    changed_files,
    files_changed,
    open_pr,
    pr_unavailable,
    save_report,
    snapshot,
)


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

    assert "changed no files" in pr_unavailable(project, [])
    assert "no uncommitted changes" not in pr_unavailable(project, ["code.py"])
    (project / "code.py").write_text("x = 2\n")
    (project / ".raddle").mkdir()
    (project / ".raddle" / "state.json").write_text("{}")
    assert changed_files(project) == ["code.py"]
    assert pr_unavailable(project) == ""

    git(project, "config", "commit.gpgsign", "false")
    (project / "mine.txt").write_text("a local change that the session did not make\n")
    url = open_pr(
        project,
        "20261210T000000Z",
        "perf: x",
        "body text\n",
        "Prepared with Raddle v1.",
        ["code.py"],
    )
    assert url == "https://example.test/pr/1"
    assert (bin_dir / "gh.body").read_text() == "body text\n"
    assert git(project, "branch", "--show-current").strip() == "raddle/20261210T000000Z"
    assert "raddle/20261210T000000Z" in git(remote, "branch")
    shown = git(project, "show", "--stat", "--format=%B", "HEAD")
    assert "state.json" not in shown and "mine.txt" not in shown
    assert "Prepared with Raddle v1." in shown
    assert (project / "mine.txt").exists()  # left where it was


def test_report_is_a_readable_file(tmp_path: Path) -> None:
    name = save_report(tmp_path, "# Raddle report\n\n- **Result:** 240x faster\n")
    assert "**Result:** 240x faster" in (tmp_path / name).read_text()


def test_file_changes_are_tracked_without_any_timing_evidence(tmp_path: Path) -> None:
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "config", "user.email", "a@example.com")
    git(tmp_path, "config", "user.name", "A")
    (tmp_path / "a.py").write_text("x = 1\n")
    (tmp_path / "keep.py").write_text("y = 1\n")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "init")
    (tmp_path / "keep.py").write_text("y = 2\n")  # a change made before the session
    before = snapshot(tmp_path)
    assert before is not None and list(before) == ["keep.py"]
    assert files_changed(before, snapshot(tmp_path)) == []
    (tmp_path / "a.py").write_text("x = 2\n")
    (tmp_path / "new.py").write_text("z = 1\n")
    (tmp_path / ".raddle").mkdir()
    (tmp_path / ".raddle" / "forge.jsonl").write_text("{}")
    assert files_changed(before, snapshot(tmp_path)) == ["a.py", "new.py"]
    (tmp_path / "keep.py").write_text("y = 3\n")
    assert "keep.py" in (files_changed(before, snapshot(tmp_path)) or [])


def test_outside_git_the_answer_is_unknown_not_unchanged(tmp_path: Path) -> None:
    assert snapshot(tmp_path) is None
    assert files_changed(None, None) is None
    assert files_changed({}, None) is None


def test_pull_request_text_leads_with_the_change_and_names_the_build() -> None:
    result = Result(
        "sleep-workload",
        IMPROVED,
        baseline="15.13 ms",
        candidate="64.4 µs",
        speedup=235.0,
        scope="end_to_end",
        checks="matched the reference before timing",
        validated=True,
        adoption="adopted",
    )
    sha = "a" * 40
    body = pr_body(
        [result],
        ["work.py"],
        Build("0.8.0", sha),
        change="Replace the loop with one vectorized call.",
        reproduce=["uv run python bench.py"],
    )
    order = [
        body.index(x) for x in ("## Change", "## Result", "## Checks", "## Reproduce")
    ]
    assert order == sorted(order) and body.startswith("## Change")
    assert "235.0× faster" in body and "15.13 ms" in body
    assert body.rstrip().endswith(
        "> Accelerated and checked with [Raddle](https://raddle.eu) v0.8.0 "
        f"([`aaaaaaa`](https://github.com/magnusgp/raddle/commit/{sha}))."
    )
    unverified = Result("x", IMPROVED, source="agent", checks="the agent says so")
    soft = pr_body([unverified], [], Build("0.8.0"))
    assert soft.rstrip().endswith("> Prepared with [Raddle](https://raddle.eu) v0.8.0.")
    assert "(agent-reported)" in soft
    assert commit_footer([result], Build("0.8.0", sha)) == (
        "Accelerated and checked with Raddle v0.8.0 (aaaaaaa)."
    )
    assert pr_title([result]) == "perf: accelerate sleep-workload"
