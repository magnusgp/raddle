"""Shared fixtures."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest
from fake_agent import FAKE
from pytest import MonkeyPatch


@pytest.fixture
def fake_claude(tmp_path: Path, monkeypatch: MonkeyPatch) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / "claude"
    script.write_text(FAKE)
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    log = tmp_path / "calls.jsonl"
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.delenv("FAKE_PLAN", raising=False)
    monkeypatch.delenv("FAKE_ADVISOR", raising=False)
    monkeypatch.delenv("FAKE_FAIL", raising=False)
    return log


@pytest.fixture(autouse=True)
def private_claude_settings(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: MonkeyPatch
) -> None:
    """Tests never read the real Claude Code settings of whoever runs them."""
    from raddle import advisor

    base = tmp_path_factory.mktemp("claude-settings")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(base))
    monkeypatch.setattr(advisor, "_managed", lambda: base / "no-managed.json")
