"""Guided session without paid model calls: a fake agent speaks the real protocol."""

import json
import os
import stat
import subprocess
from pathlib import Path

import pytest
from pytest import MonkeyPatch
from scripted import ScriptedScreen

from raddle import runtime, tui
from raddle import ui as ui_module
from raddle.cli import main
from raddle.ledger import find_campaigns, summarize
from raddle.ui import Terminal

CLAUDE_INIT = {"type": "system", "subtype": "init", "session_id": "sess-1"}
CLAUDE_TOOL = {
    "type": "assistant",
    "message": {
        "content": [
            {"type": "tool_use", "name": "Bash", "input": {"command": "uv run x"}}
        ]
    },
}
CLAUDE_RESULT = {
    "type": "result",
    "session_id": "sess-1",
    "result": "Is this the workload you want accelerated?",
    "total_cost_usd": 0.25,
    "usage": {
        "input_tokens": 4,
        "output_tokens": 53,
        "cache_read_input_tokens": 100,
        "cache_creation_input_tokens": 10,
    },
}


def test_claude_events() -> None:
    agent = runtime.ClaudeRuntime("/bin/claude", "m", "low")
    assert agent.parse(json.dumps(CLAUDE_INIT))[0].session_id == "sess-1"
    tool = agent.parse(json.dumps(CLAUDE_TOOL))[0]
    assert (tool.kind, tool.tool, tool.text) == ("tool", "Bash", "uv run x")
    end = agent.parse(json.dumps(CLAUDE_RESULT))[0]
    assert end.usage is not None
    assert (end.usage.input_tokens, end.usage.output_tokens) == (4, 53)
    assert end.usage.cached_tokens == 110 and end.usage.cost_usd == 0.25
    assert agent.parse("not json") == []
    argv = agent.command("sess-1")
    assert argv[:3] == ["/bin/claude", "-p", "--output-format"]
    assert argv[argv.index("--resume") :][:2] == ["--resume", "sess-1"]
    assert "--dangerously-skip-permissions" not in argv
    assert "Bash(git:*)" in argv[argv.index("--allowedTools") + 1]


def test_codex_events() -> None:
    agent = runtime.CodexRuntime("/bin/codex")
    assert (
        agent.parse('{"type":"thread.started","thread_id":"t-1"}')[0].session_id
        == "t-1"
    )
    item = {
        "type": "item.started",
        "item": {"type": "command_execution", "command": "ls"},
    }
    assert agent.parse(json.dumps(item))[0].tool == "shell"
    done = {
        "type": "turn.completed",
        "usage": {"input_tokens": 9, "output_tokens": 2, "cached_input_tokens": 5},
    }
    usage = agent.parse(json.dumps(done))[0].usage
    assert usage is not None and usage.total == 16
    assert agent.command("t-1")[:3] == ["/bin/codex", "exec", "resume"]
    assert agent.command("")[-1] == "-"


def test_agent_text_cannot_drive_the_terminal() -> None:
    hostile = "ok\x1b[2J\x1b]0;title\x07\x1b[31mred\x00done\r"
    assert ui_module.clean(hostile) == "okreddone"


def write_ledger(base: Path, rejected: bool = False) -> Path:
    directory = base / ".raddle" / "campaigns" / "c1"
    directory.mkdir(parents=True)
    baseline = {"median_ns": 1_000_000, "repeat": 3, "scope": "end_to_end"}
    rows = [
        {
            "event": "forge-campaign",
            "record": {"campaign_id": "sq", "baseline": baseline},
        },
        {
            "event": "forge-experiment",
            "record": {"experiment_id": "e1", "status": "pending"},
        },
        {
            "event": "forge-experiment",
            "record": {
                "experiment_id": "e1",
                "status": "rejected" if rejected else "accepted",
                "accepted": not rejected,
                "rejection_reason": "mismatch" if rejected else None,
                "benchmark": None if rejected else {"median_ns": 4000},
            },
        },
    ]
    path = directory / "forge.jsonl"
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n")
    return path


def test_ledger_summary(tmp_path: Path) -> None:
    accepted = summarize(write_ledger(tmp_path / "a"))
    assert accepted is not None and accepted.speedup == 250.0
    rejected = summarize(write_ledger(tmp_path / "b", rejected=True))
    assert rejected is not None and rejected.speedup is None
    assert rejected.experiments[0].rejection_reason == "mismatch"
    (tmp_path / "c").mkdir()
    (tmp_path / "c" / "forge.jsonl").write_text("garbage\n")
    assert summarize(tmp_path / "c" / "forge.jsonl") is None
    assert len(find_campaigns(tmp_path / "a", since=0)) == 1
    assert find_campaigns(tmp_path / "a", since=9e12) == []


FAKE = """#!/usr/bin/env python3
import json, os, sys
log = os.environ["FAKE_LOG"]
prompt = sys.stdin.read()
with open(log, "a") as stream:
    stream.write(json.dumps({"argv": sys.argv[1:], "prompt": prompt}) + "\\n")
turn = sum(1 for _ in open(log))
print(json.dumps({"type": "system", "subtype": "init", "session_id": "sess-1"}))
print(json.dumps({"type": "assistant", "message": {"content": [
    {"type": "tool_use", "name": "Bash", "input": {"command": "uv run x"}}]}}))
print(json.dumps({"type": "result", "session_id": "sess-1",
    "result": "Turn %d \\x1b[2Jdone. Approve?" % turn + (
        (("\\nRADDLE: continue" if os.environ["FAKE_AUTO"] == "1" else "")
         if turn < 3 else "\\nRADDLE: finished")
        if os.environ.get("FAKE_AUTO") else ""), "total_cost_usd": 0.1,
    "usage": {"input_tokens": 10, "output_tokens": 5,
              "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}}))
"""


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
    return log


SETUP = [
    ("Which agent runs the session?", "enter"),
    ("Run in this project?", "enter"),
    ("Install the Raddle skill", "enter"),
    ("What should Raddle measure?", "enter"),
    ("Which model should the agent use?", "enter"),
    ("How much effort should the agent spend?", "enter"),
    ("How should the session run?", "enter"),
    ("Check the plan before it starts", "enter"),
]


def terminal(script: list[tuple[str, str]]) -> tuple[Terminal, ScriptedScreen]:
    screen = ScriptedScreen(script)
    return Terminal(screen, "0.7.0"), screen


def test_guided_session_end_to_end(
    tmp_path: Path, fake_claude: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    ui, screen = terminal(
        [
            *SETUP,
            ("Agent report · turn 1", "a"),
            ("Agent report · turn 2", "f"),
            ("End the session?", "y"),
            ("Session summary", "enter"),
        ]
    )
    write_ledger(project)
    assert tui.run(project, ui, agent="claude") == 0
    shown = "\n".join(screen.frames)
    assert "\x1b" not in shown  # agent control sequences removed
    assert "Turn 1 done. Approve?" in shown and "Turn 2 done. Approve?" in shown
    assert "▸ Bash" in shown  # the tool call reaches the sidebar
    out = capsys.readouterr().out
    assert "20 in · 10 out" in out
    assert "Bash × 2" in out
    assert "250.0× faster than the baseline" in out
    assert "1 approval(s)" in out
    calls = [json.loads(line) for line in fake_claude.read_text().splitlines()]
    assert "--resume" not in calls[0]["argv"] and "--resume" in calls[1]["argv"]
    assert "--permission-prompt-tool" in calls[0]["argv"]
    assert calls[1]["prompt"] == "Approve."
    assert ".raddle/worktrees/" in calls[0]["prompt"]
    assert all(call["prompt"] not in " ".join(call["argv"]) for call in calls)
    assert (project / ".claude/skills/raddle-accelerate/SKILL.md").is_file()
    receipt = next((project / ".raddle/sessions").glob("*.json")).read_text()
    assert str(tmp_path) not in receipt
    assert json.loads(receipt)["campaigns"][0]["speedup"] == 250.0
    exclude = subprocess.run(
        ["git", "rev-parse", "--git-path", "info/exclude"],
        cwd=project,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert ".raddle/" in (project / exclude).read_text()


def test_declining_setup_starts_nothing(tmp_path: Path, fake_claude: Path) -> None:
    ui, _ = terminal(
        [("Which agent runs the session?", "enter"), ("Run in this project?", "n")]
    )
    assert tui.run(tmp_path, ui, agent="claude") == 1
    assert not fake_claude.exists()


def test_no_campaign_is_reported_plainly(
    tmp_path: Path, fake_claude: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ui, _ = terminal(
        [
            *SETUP,
            ("Agent report · turn 1", "f"),
            ("End the session?", "y"),
            ("Session summary", "enter"),
        ]
    )
    assert tui.run(tmp_path, ui, agent="claude") == 0
    assert "No Forge campaign was recorded" in capsys.readouterr().out


def test_start_needs_a_terminal_and_previews(
    tmp_path: Path, fake_claude: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit):
        main(["start", "--target", str(tmp_path), "--agent", "claude"])
    capsys.readouterr()
    assert (
        main(["start", "--target", str(tmp_path), "--agent", "claude", "--dry-run"])
        == 0
    )
    preview = json.loads(capsys.readouterr().out)
    assert preview["mode"] == "guided"
    assert "--permission-mode" in preview["argv"]
    assert "kickoff" in preview["stdin"]


def test_full_auto_loops_until_the_agent_finishes(
    tmp_path: Path,
    fake_claude: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: MonkeyPatch,
) -> None:
    monkeypatch.setenv("FAKE_AUTO", "1")
    project = tmp_path / "project"
    project.mkdir()
    ui, screen = terminal(
        [
            ("Which agent runs the session?", "enter"),
            ("Run in this project?", "enter"),
            ("Install the Raddle skill", "enter"),
            ("What should Raddle measure?", "enter"),
            ("Which model should the agent use?", "down"),
            ("Which model should the agent use?", "enter"),
            ("How much effort", "down"),
            ("How much effort", "down"),
            ("How much effort", "down"),
            ("How much effort", "enter"),
            ("How should the session run?", "down"),
            ("How should the session run?", "enter"),
            ("full auto", "enter"),
            ("Session summary", "enter"),
        ]
    )
    assert tui.run(project, ui, agent="claude") == 0
    calls = [json.loads(line) for line in fake_claude.read_text().splitlines()]
    assert len(calls) == 3
    assert calls[0]["argv"][calls[0]["argv"].index("--model") + 1] == "fable"
    assert calls[0]["argv"][calls[0]["argv"].index("--effort") + 1] == "high"
    assert "RADDLE: continue" in calls[0]["prompt"]
    assert [c["prompt"] for c in calls[1:3]] == ["Continue.", "Continue."]
    assert any("auto" in n or "done" in n for n in screen.notices)
    shown = "\n".join(screen.frames)
    assert "RADDLE:" not in shown
    out = capsys.readouterr().out
    assert "fable · high · full auto, 2 automatic loop(s)" in out
    receipt = json.loads(
        next((project / ".raddle/sessions").glob("*.json")).read_text()
    )
    assert receipt["automatic_loops"] == 2 and receipt["model"] == "fable"


AUTO_SETUP = [
    ("Which agent runs the session?", "enter"),
    ("Run in this project?", "enter"),
    ("Install the Raddle skill", "enter"),
    ("What should Raddle measure?", "enter"),
    ("Which model should the agent use?", "enter"),
    ("How much effort", "enter"),
    ("How should the session run?", "down"),
    ("How should the session run?", "enter"),
    ("full auto", "enter"),
]


def test_auto_answers_questions_for_the_user_and_saves_a_report(
    tmp_path: Path, fake_claude: Path, monkeypatch: MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_AUTO", "plain")
    project = tmp_path / "project"
    project.mkdir()
    ui, screen = terminal(
        [
            *AUTO_SETUP,
            ("Session summary", "right"),
            ("Save report", "enter"),
            ("Saved the report", "q"),
        ]
    )
    assert tui.run(project, ui, agent="claude") == 0
    calls = [json.loads(line) for line in fake_claude.read_text().splitlines()]
    assert [c["prompt"] for c in calls[1:]] == ["Approve.", "Approve."]
    report = (project / "raddle-report.md").read_text()
    assert report.startswith("# Raddle report") and "Turn 3" in report
    assert "Create a pull request" not in screen.frame  # no git remote here


def test_resume_continues_the_saved_agent_session(
    tmp_path: Path, fake_claude: Path, monkeypatch: MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_AUTO", "1")
    project = tmp_path / "project"
    project.mkdir()
    ui, _ = terminal([*AUTO_SETUP, ("Session summary", "enter")])
    assert tui.run(project, ui, agent="claude") == 0
    receipt = next((project / ".raddle/sessions").glob("*.json"))
    saved = json.loads(receipt.read_text())
    assert saved["agent_session"] == "sess-1" and saved["state"] == "finished"
    ui, _ = terminal(
        [
            ("Which session do you want to continue?", "enter"),
            ("Resume · Mode", "up"),
            ("Resume · Mode", "enter"),
            ("Agent report · turn 4", "f"),
            ("End the session?", "y"),
            ("Session summary", "enter"),
        ]
    )
    monkeypatch.setenv("FAKE_AUTO", "")
    assert tui.run(project, ui, resume=True) == 0
    calls = [json.loads(line) for line in fake_claude.read_text().splitlines()]
    assert len(calls) == 4
    assert "--resume" in calls[3]["argv"] and "resumed" in calls[3]["prompt"]
    again = json.loads(receipt.read_text())
    assert (
        again["turns"] == 4
        and next((project / ".raddle/sessions").glob("*.json")) == receipt
    )


def test_resume_without_a_saved_session_says_so(
    tmp_path: Path, fake_claude: Path
) -> None:
    ui, _ = terminal([("Nothing to resume", "enter")])
    assert tui.run(tmp_path, ui, resume=True) == 1
