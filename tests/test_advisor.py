"""The Advisor setting: Claude Code's precedence, one field, honest labels."""

from __future__ import annotations

import json
from pathlib import Path

from pytest import MonkeyPatch
from test_session import (
    calls,
    git_project,
    plan,
    run_start,
    setup_script,
)

from raddle import advisor


def write(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


def isolate(monkeypatch: MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setattr(advisor, "_managed", lambda: tmp_path / "no-managed.json")
    config = tmp_path / "config"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    return config


def test_settings_follow_claude_codes_precedence(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    config = isolate(monkeypatch, tmp_path)
    project = tmp_path / "p"
    assert advisor.resolve(project) == advisor.Setting()
    write(config / "settings.json", {"advisorModel": "sonnet"})
    assert advisor.resolve(project) == advisor.Setting("sonnet", "user")
    write(project / ".claude/settings.json", {"advisorModel": "haiku"})
    assert advisor.resolve(project).source == "project"
    write(project / ".claude/settings.local.json", {"advisorModel": "opus"})
    assert advisor.resolve(project) == advisor.Setting("opus", "local")
    managed = tmp_path / "managed.json"
    write(managed, {"advisorModel": "fable"})
    monkeypatch.setattr(advisor, "_managed", lambda: managed)
    assert advisor.resolve(project) == advisor.Setting("fable", "managed")


def test_only_the_advisor_field_is_read_and_junk_is_ignored(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    config = isolate(monkeypatch, tmp_path)
    write(
        config / "settings.json",
        {
            "apiKeyHelper": "secret-command",
            "env": {"TOKEN": "x"},
            "advisorModel": "a b;",
        },
    )
    assert advisor.resolve(tmp_path) == advisor.Setting()  # not a model name
    (config / "settings.json").write_text("{broken")
    assert advisor.resolve(tmp_path) == advisor.Setting()
    write(config / "settings.json", {"advisorModel": ["opus"]})
    assert advisor.resolve(tmp_path) == advisor.Setting()


def test_labels() -> None:
    found = advisor.Setting("opus", "user")
    assert advisor.status(found, True) == "Use Claude Code setting · Opus"
    assert advisor.status(found, False) == "Configured: Opus · availability unverified"
    assert (
        advisor.status(advisor.Setting(), True)
        == "Use Claude Code default · setting unavailable to Raddle"
    )
    assert advisor.status(found, True, "sonnet") == "sonnet · chosen in Raddle"


def test_the_review_screen_shows_an_unverified_setting_and_no_picker(
    tmp_path: Path, fake_claude: Path, monkeypatch: MonkeyPatch
) -> None:
    isolate(monkeypatch, tmp_path)
    project = git_project(tmp_path)
    write(project / ".claude/settings.json", {"advisorModel": "opus"})
    plan(monkeypatch, {"text": "Ready. Approve?"})
    _, screen = run_start(
        project,
        [*setup_script(workload="sleep workload"), ("Agent report · turn 1", "ctrl-c")],
    )
    shown = "\n".join(screen.frames)
    assert "Configured: Opus · availability unverified" in shown
    assert "Which Advisor should Claude use?" not in shown
    assert "--advisor" not in calls(fake_claude)[0]["argv"]
    receipt = next((project / ".raddle/sessions").glob("*.json")).read_text()
    assert "opus" not in receipt.lower()  # the setting stays out of the receipt


def test_a_supported_cli_offers_the_setting_as_the_first_choice(
    tmp_path: Path, fake_claude: Path, monkeypatch: MonkeyPatch
) -> None:
    isolate(monkeypatch, tmp_path)
    monkeypatch.setenv("FAKE_ADVISOR", "1")
    project = git_project(tmp_path)
    write(project / ".claude/settings.json", {"advisorModel": "opus"})
    plan(monkeypatch, {"text": "Ready. Approve?"})
    _, screen = run_start(
        project,
        [
            *setup_script(workload="sleep workload", advisor=["enter"]),
            ("Agent report · turn 1", "ctrl-c"),
        ],
    )
    assert "Use Claude Code setting · Opus" in "\n".join(screen.frames)
    assert "--advisor" not in calls(fake_claude)[0]["argv"]  # nothing was overridden
