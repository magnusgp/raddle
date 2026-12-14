"""Guided session without paid model calls: a fake agent speaks the real protocol."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
from pytest import MonkeyPatch
from scripted import ScriptedScreen

from raddle import __version__, runtime, tui
from raddle import ui as ui_module
from raddle.buildinfo import Build
from raddle.ledger import find_campaigns, summarize
from raddle.runtime import Turn
from raddle.ui import Quit, Terminal

CLAUDE_INIT = {
    "type": "system",
    "subtype": "init",
    "session_id": "sess-1",
    "permissionMode": "auto",
}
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


def test_claude_events_and_launch_arguments() -> None:
    agent = runtime.ClaudeRuntime("/bin/claude", "m", "low")
    started = agent.parse(json.dumps(CLAUDE_INIT))
    assert started[0].session_id == "sess-1"
    assert [(e.kind, e.text) for e in started[1:]] == [("mode", "auto")]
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
    assert argv[argv.index("--permission-mode") + 1] == "acceptEdits"
    assert "--dangerously-skip-permissions" not in argv and "--advisor" not in argv
    assert "Bash(git:*)" in argv[argv.index("--allowedTools") + 1]


def test_native_claude_auto_is_requested_on_start_and_resume() -> None:
    agent = runtime.ClaudeRuntime("/bin/claude", tool_mode="auto", advisor="opus")
    for session in ("", "sess-1"):
        argv = agent.command(session)
        assert argv[argv.index("--permission-mode") + 1] == "auto"
        assert argv[argv.index("--advisor") + 1] == "opus"
        # Provider restrictions stay in place in every mode.
        assert "--allowedTools" in argv and "bypassPermissions" not in argv


def test_codex_events_and_selected_permissions() -> None:
    agent = runtime.CodexRuntime("/bin/codex", tool_mode="read-only")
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
    start, resumed = agent.command(""), agent.command("t-1")
    assert resumed[:3] == ["/bin/codex", "exec", "resume"] and start[-1] == "-"
    for argv in (start, resumed):
        assert 'sandbox_mode="read-only"' in argv
        assert 'approval_policy="never"' in argv
    default = runtime.CodexRuntime("/bin/codex").command("")
    assert 'sandbox_mode="workspace-write"' in default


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
    found = find_campaigns(tmp_path / "a", since=0)
    assert len(found) == 1 and found[0].ledger == ".raddle/campaigns/c1/forge.jsonl"
    assert find_campaigns(tmp_path / "a", since=9e12) == []


# --- the fake agent -------------------------------------------------------


def plan(monkeypatch: MonkeyPatch, *steps: dict[str, Any]) -> None:
    monkeypatch.setenv("FAKE_PLAN", json.dumps(steps))


def calls(log: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in log.read_text().splitlines()]


def argv_value(argv: list[str], flag: str) -> str:
    return argv[argv.index(flag) + 1]


def terminal(script: list[tuple[str, str]]) -> tuple[Terminal, ScriptedScreen]:
    screen = ScriptedScreen(script)
    return Terminal(screen, "0.8.0"), screen


def git_project(tmp_path: Path) -> Path:
    project = tmp_path / "project"
    project.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=project, check=True)
    return project


def type_text(step: str, text: str) -> list[tuple[str, str]]:
    return [*((step, ch) for ch in text), (step, "enter")]


def setup_script(
    *,
    workload: str = "",
    advisor: list[str] | None = None,
    auto: bool = False,
    tools: list[str] | None = None,
    skill: bool = True,
) -> list[tuple[str, str]]:
    """Keys for the setup steps. Defaults accept every default."""
    measure = "What should Raddle measure?"
    script = [
        ("Which agent runs the session?", "enter"),
        ("Run in this project?", "enter"),
        *([("Install the Raddle skill", "enter")] if skill else []),
        *(
            [(measure, "down"), (measure, "enter")]
            if workload
            else [(measure, "enter")]
        ),
        *(type_text("Describe the workload", workload) if workload else []),
        ("Which model should the agent use?", "enter"),
        ("How much effort should the agent spend?", "enter"),
    ]
    for key in advisor or []:
        script.append(("Which Advisor should Claude use?", key))
    flow = "Raddle workflow: who approves"
    script += [(flow, "down")] if auto else []
    script.append((flow, "enter"))
    for key in tools or ["enter"]:
        script.append(("Agent tool permissions: what may", key))
    script.append(("Check the plan before it starts", "enter"))
    return script


RESULT_BLOCK = (
    "```raddle-result\n"
    '{"name": "square-loop", "baseline": "15.13 ms", "result": "64 µs", '
    '"speedup": 235.0, "scope": "end_to_end", "checks": "matched", '
    '"adoption": "adopted", "change": "Use one vectorized call.", '
    '"reproduce": ["uv run python bench.py"]}\n```'
)
LEDGER = {
    "id": "loop1",
    "baseline": {"median_ns": 15130000.0, "repeat": 3, "scope": "end_to_end"},
    "candidate": {"median_ns": 64400.0},
}


def run_start(
    project: Path,
    script: list[tuple[str, str]],
    **kwargs: Any,
) -> tuple[int, ScriptedScreen]:
    ui, screen = terminal(script)
    return tui.start(project, ui, agent="claude", **kwargs), screen


# --- start ------------------------------------------------------------------


def test_guided_session_end_to_end(
    tmp_path: Path,
    fake_claude: Path,
    monkeypatch: MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project = git_project(tmp_path)
    plan(
        monkeypatch,
        {"text": "Is this the workload you want accelerated?"},
        {
            "text": f"Done.\n{RESULT_BLOCK}\nRADDLE: finished",
            "write": "work.py",
            "ledger": LEDGER,
        },
    )
    script = [
        *setup_script(workload="sleep workload"),
        ("Agent report · turn 1", "a"),
        ("Agent report · turn 2", "f"),
        ("End the session?", "y"),
        ("Session summary", "enter"),
    ]
    code, screen = run_start(project, script)
    assert code == 0
    shown = "\n".join(screen.frames)
    assert (
        "\x1b" not in shown and "RADDLE:" not in shown and "raddle-result" not in shown
    )
    assert "▸ Bash" in shown  # the tool call reaches the sidebar
    out = capsys.readouterr().out
    # Results come first. Numbers about the run come after.
    for label in ("Baseline", "Candidate", "Speedup", "Checks", "Adoption"):
        assert out.index(label) < out.index("Tokens")
    assert "15.13 ms" in out and "64.4 µs" in out and "234.9× faster" in out
    assert "matched the reference before timing" in out
    assert "1 changed: `work.py`" in out
    assert "Raddle workflow" in out and "Tool permissions" in out
    assert "20 in · 10 out" in out and "Bash × 2" in out
    sent = calls(fake_claude)
    assert "--resume" not in sent[0]["argv"] and "--resume" in sent[1]["argv"]
    assert argv_value(sent[0]["argv"], "--permission-mode") == "acceptEdits"
    assert "--permission-prompt-tool" in sent[0]["argv"]
    assert sent[1]["prompt"] == "Approve."
    assert ".raddle/worktrees/" in sent[0]["prompt"]
    assert "raddle-result" in sent[0]["prompt"] and "median_ns" in sent[0]["prompt"]
    assert all(c["prompt"] not in " ".join(c["argv"]) for c in sent)
    assert (project / ".claude/skills/raddle-accelerate/SKILL.md").is_file()
    path = next((project / ".raddle/sessions").glob("*.json"))
    receipt = json.loads(path.read_text())
    assert str(tmp_path) not in path.read_text()
    assert receipt["session_id"] == path.stem and receipt["name"] == "square-loop"
    assert receipt["agent_session"] == "sess-1" and receipt["state"] == "finished"
    assert receipt["workflow"] == "review"
    assert receipt["tool_permissions"] == {
        "requested": "acceptEdits",
        "effective": "acceptEdits",
        "provider": "claude",
    }
    assert receipt["results"][0]["speedup"] == pytest.approx(234.9, abs=0.1)
    assert receipt["results"][0]["reference"] == "ref1234"
    assert receipt["build"]["version"] == __version__
    exclude = subprocess.run(
        ["git", "rev-parse", "--git-path", "info/exclude"],
        cwd=project,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert ".raddle/" in (project / exclude).read_text()
    assert (project / ".raddle/agent.json").is_file()  # defaults for next time


def test_declining_setup_starts_nothing(tmp_path: Path, fake_claude: Path) -> None:
    code, _ = run_start(
        tmp_path,
        [("Which agent runs the session?", "enter"), ("Run in this project?", "n")],
    )
    assert code == 1 and not fake_claude.exists()


@pytest.mark.parametrize(
    ("git", "write", "expected"),
    [
        (True, "", "No files changed in your project."),
        (True, "edited.py", "1 changed: `edited.py`"),
        (False, "", "Cannot tell. This project is not a Git repository."),
    ],
)
def test_missing_timing_never_claims_the_files_are_unchanged(
    tmp_path: Path,
    fake_claude: Path,
    monkeypatch: MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    git: bool,
    write: str,
    expected: str,
) -> None:
    project = git_project(tmp_path) if git else tmp_path / "plain"
    project.mkdir(exist_ok=True)
    plan(monkeypatch, {"text": "Looks slow. Approve?", "write": write})
    script = [
        *setup_script(workload="sleep workload"),
        ("Agent report · turn 1", "f"),
        ("End the session?", "y"),
        ("Session summary", "enter"),
    ]
    assert run_start(project, script)[0] == 0
    out = capsys.readouterr().out
    assert "Your code is unchanged" not in out and "No Forge campaign" not in out
    assert expected in out
    assert "Skipped." in out or "No timing evidence" in out


def test_start_needs_a_terminal_and_previews(
    tmp_path: Path, fake_claude: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from raddle.cli import main

    assert main(["start", "--target", str(tmp_path), "--agent", "claude"]) == 2
    assert "needs an interactive terminal" in capsys.readouterr().err
    assert (
        main(["start", "--target", str(tmp_path), "--agent", "claude", "--dry-run"])
        == 0
    )
    preview = json.loads(capsys.readouterr().out)
    assert preview["mode"] == "guided"
    assert "--permission-mode" in preview["argv"]
    assert "kickoff" in preview["stdin"]


def test_claude_auto_is_requested_and_a_fallback_is_reported(
    tmp_path: Path,
    fake_claude: Path,
    monkeypatch: MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project = git_project(tmp_path)
    plan(monkeypatch, {"text": "Ready. Approve?", "mode": "acceptEdits"})
    script = [
        *setup_script(workload="sleep workload", tools=["down", "enter"]),
        ("Claude Code changed the permission mode", "enter"),
        ("Agent report · turn 1", "a"),
        ("Agent report · turn 2", "f"),
        ("End the session?", "y"),
        ("Session summary", "enter"),
    ]
    code, screen = run_start(project, script)
    assert code == 0
    sent = calls(fake_claude)
    assert argv_value(sent[0]["argv"], "--permission-mode") == "auto"
    assert argv_value(sent[1]["argv"], "--permission-mode") == "auto"
    shown = "\n".join(screen.frames)
    assert "Raddle requested" in shown and "acceptEdits" in shown
    out = capsys.readouterr().out
    assert "requested `auto` · Claude Code ran in `acceptEdits`" in out
    receipt = json.loads(
        next((project / ".raddle/sessions").glob("*.json")).read_text()
    )
    assert receipt["tool_permissions"]["requested"] == "auto"
    assert receipt["tool_permissions"]["effective"] == "acceptEdits"
    assert receipt["workflow"] == "review"  # the two settings stay apart


def test_workflow_and_tool_permissions_are_separate_steps(
    tmp_path: Path, fake_claude: Path, monkeypatch: MonkeyPatch
) -> None:
    """Full auto must not decide the tool permission mode."""
    project = git_project(tmp_path)
    plan(monkeypatch, {"text": "Done.\nRADDLE: finished"})
    script = [
        *setup_script(workload="sleep workload", auto=True),
        ("Session summary", "enter"),
    ]
    assert run_start(project, script)[0] == 0
    first = calls(fake_claude)[0]
    assert argv_value(first["argv"], "--permission-mode") == "acceptEdits"
    assert "Full auto" in first["prompt"]
    receipt = json.loads(
        next((project / ".raddle/sessions").glob("*.json")).read_text()
    )
    assert receipt["workflow"] == "auto"
    assert receipt["tool_permissions"]["requested"] == "acceptEdits"


def test_full_auto_loops_until_the_agent_finishes(
    tmp_path: Path,
    fake_claude: Path,
    monkeypatch: MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project = git_project(tmp_path)
    plan(
        monkeypatch,
        {"text": "Working.\nRADDLE: continue"},
        {"text": "Working.\nRADDLE: continue"},
        {"text": "Done.\nRADDLE: finished"},
    )
    model, effort = "Which model should the agent use?", "How much effort"
    script = [
        ("Which agent runs the session?", "enter"),
        ("Run in this project?", "enter"),
        ("Install the Raddle skill", "enter"),
        ("What should Raddle measure?", "down"),
        ("What should Raddle measure?", "enter"),
        *type_text("Describe the workload", "sleep workload"),
        (model, "down"),
        (model, "enter"),
        *((effort, "down") for _ in range(3)),
        (effort, "enter"),
        ("Raddle workflow: who approves", "down"),
        ("Raddle workflow: who approves", "enter"),
        ("Agent tool permissions: what may", "enter"),
        ("Full auto: the agent decides", "enter"),
        ("Session summary", "enter"),
    ]
    code, screen = run_start(project, script)
    assert code == 0
    sent = calls(fake_claude)
    assert len(sent) == 3
    assert argv_value(sent[0]["argv"], "--model") == "fable"
    assert argv_value(sent[0]["argv"], "--effort") == "high"
    assert "RADDLE: continue" in sent[0]["prompt"]
    assert [c["prompt"] for c in sent[1:3]] == ["Continue.", "Continue."]
    assert any("auto" in n or "done" in n for n in screen.notices)
    assert "RADDLE:" not in "\n".join(screen.frames)
    out = capsys.readouterr().out
    assert "full auto, 2 automatic loop(s)" in out
    receipt = json.loads(
        next((project / ".raddle/sessions").glob("*.json")).read_text()
    )
    assert receipt["automatic_loops"] == 2 and receipt["model"] == "fable"


def test_auto_answers_questions_for_the_user_and_saves_a_report(
    tmp_path: Path, fake_claude: Path, monkeypatch: MonkeyPatch
) -> None:
    project = git_project(tmp_path)
    plan(
        monkeypatch,
        {"text": "Turn 1. Approve?"},
        {"text": "Turn 2. Approve?"},
        {"text": "Turn 3. Done.\nRADDLE: finished"},
    )
    script = [
        *setup_script(workload="sleep workload", auto=True),
        ("Session summary", "right"),
        ("Save report", "enter"),
        ("Saved the report", "q"),
    ]
    assert run_start(project, script)[0] == 0
    assert [c["prompt"] for c in calls(fake_claude)[1:]] == ["Approve.", "Approve."]
    report = (project / "raddle-report.md").read_text()
    assert report.startswith("# Raddle report") and "Turn 3" in report
    assert report.index("## sleep-workload") < report.index("## Session")
    assert f"Raddle v{__version__}" in report


# --- the Advisor ---------------------------------------------------------


def test_advisor_is_optional_and_checked_against_the_installed_cli(
    tmp_path: Path, fake_claude: Path, monkeypatch: MonkeyPatch
) -> None:
    project = git_project(tmp_path)
    plan(monkeypatch, {"text": "Ready. Approve?"})
    script = [
        *setup_script(workload="sleep workload"),
        ("Agent report · turn 1", "f"),
        ("End the session?", "y"),
        ("Session summary", "enter"),
    ]
    _, screen = run_start(project, script)
    shown = "\n".join(screen.frames)
    assert "Which Advisor should Claude use?" not in shown  # nothing to choose
    assert "Use Claude Code default · setting unavailable to Raddle" in shown
    assert "--advisor" not in calls(fake_claude)[0]["argv"]


def test_a_supported_advisor_is_passed_and_saved(
    tmp_path: Path, fake_claude: Path, monkeypatch: MonkeyPatch
) -> None:
    project = git_project(tmp_path)
    monkeypatch.setenv("FAKE_ADVISOR", "1")
    plan(monkeypatch, {"text": "Ready. Approve?"})
    script = [
        *setup_script(workload="sleep workload", advisor=["down", "down", "enter"]),
        ("Agent report · turn 1", "a"),
        ("Agent report · turn 2", "f"),
        ("End the session?", "y"),
        ("Session summary", "enter"),
    ]
    run_start(project, script)
    sent = calls(fake_claude)
    assert [argv_value(c["argv"], "--advisor") for c in sent] == ["opus", "opus"]
    receipt = json.loads(
        next((project / ".raddle/sessions").glob("*.json")).read_text()
    )
    assert receipt["advisor"] == "opus"


def test_an_unavailable_advisor_can_be_dropped(
    tmp_path: Path,
    fake_claude: Path,
    monkeypatch: MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project = git_project(tmp_path)
    monkeypatch.setenv("FAKE_ADVISOR", "1")
    monkeypatch.setenv("FAKE_FAIL", "unknown advisor model")
    script = [
        *setup_script(workload="sleep workload", advisor=["down", "enter"]),
        ("The Advisor selection may be the cause", "y"),
        ("The agent turn failed", "n"),
        ("Session summary", "enter"),
    ]
    assert run_start(project, script)[0] == 0
    sent = calls(fake_claude)
    assert "--advisor" in sent[0]["argv"] and "--advisor" not in sent[1]["argv"]
    assert "Failed." in capsys.readouterr().out


# --- workload options and the queue --------------------------------------

OPTIONS = (
    "Two candidates.\n```raddle-workloads\n"
    + json.dumps(
        [
            {
                "name": "sleep loop",
                "runs": "uv run python sleepy.py",
                "why": "Most of the wall time.",
                "rank": "Largest share of the runtime.",
                "seconds": 12.5,
                "kind": "measured",
            },
            {
                "name": "square loop",
                "runs": "uv run python square.py",
                "why": "Hot in profiles.",
                "rank": "Smaller, but cheap to fix.",
                "seconds": 3,
                "kind": "bogus",
                "basis": "Last run took 3 s.",
                "probe_seconds": 0.4,
                "probe_scope": "100 rows",
            },
        ]
    )
    + "\n```"
)


def two_workload_plan(monkeypatch: MonkeyPatch) -> None:
    first = {
        "id": "loop1",
        "baseline": {"median_ns": 10_000_000, "repeat": 3, "scope": "end_to_end"},
        "candidate": {"median_ns": 100_000},
    }
    second = {
        "id": "loop2",
        "baseline": {"median_ns": 4_000_000, "repeat": 3, "scope": "warm"},
        "candidate": {"median_ns": 2_000_000},
    }
    block = RESULT_BLOCK.replace("square-loop", "tidy-loops")
    plan(
        monkeypatch,
        {"text": OPTIONS},
        {"text": "Is this the workload you want accelerated?"},
        {
            "text": "First done.\nRADDLE: finished",
            "write": "a.py",
            "ledger": first,
        },
        {"text": "Is this the workload you want accelerated?"},
        {
            "text": f"Second done.\n{block}\nRADDLE: finished",
            "ledger": second,
        },
    )


PICK_BOTH = [
    ("Which workloads should Raddle run?", "down"),
    ("Which workloads should Raddle run?", " "),
    ("Which workloads should Raddle run?", "enter"),
]


def test_options_are_shown_with_runtime_labels_and_run_in_order(
    tmp_path: Path,
    fake_claude: Path,
    monkeypatch: MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project = git_project(tmp_path)
    two_workload_plan(monkeypatch)
    script = [
        *setup_script(),
        *PICK_BOTH,
        ("Agent report · turn 2", "a"),
        ("Agent report · turn 3", "f"),  # "Next workload"
        ("Agent report · turn 4", "a"),
        ("Agent report · turn 5", "f"),
        ("End the session?", "y"),
        ("Session summary", "enter"),
    ]
    code, screen = run_start(project, script)
    assert code == 0
    shown = "\n".join(screen.frames)
    assert "sleep loop · runtime 12.5 s (measured)" in shown
    assert "square loop · runtime 3.0 s (estimated)" in shown  # never "measured"
    assert "Basis: Last run took 3 s." in shown
    assert "Probe: 400 ms of 100 rows" in shown and "not the benchmark" in shown
    assert "Ranked here: Largest share of the runtime." in shown
    assert "Why: Hot in profiles." in shown
    sent = calls(fake_claude)
    assert (
        "offer workloads" in sent[0]["prompt"]
        and "raddle-workloads" in sent[0]["prompt"]
    )
    assert "Workload 1 of 2: sleep loop" in sent[1]["prompt"]
    assert "1. sleep loop; 2. square loop" in sent[1]["prompt"]
    # Workload 1 changed a.py, so workload 2 measures its baseline again.
    assert "Workload 2 of 2: square loop" in sent[3]["prompt"]
    assert "changed these files: a.py" in sent[3]["prompt"]
    out = capsys.readouterr().out
    assert out.index("sleep loop") < out.index("square loop")
    assert "100.0× faster" in out and "2.0× faster" in out
    assert out.index("2.0× faster") < out.index("Tokens")
    receipt = json.loads(
        next((project / ".raddle/sessions").glob("*.json")).read_text()
    )
    assert receipt["name"] == "tidy-loops"  # refined by the agent's final report
    assert [i["status"] for i in receipt["queue"]] == ["done", "done"]
    assert receipt["queue"][1]["rebaselined"] is True
    assert receipt["queue"][1]["earlier_files"] == ["a.py"]
    assert [r["campaign"] for r in receipt["results"]] == ["loop1", "loop2"]
    assert receipt["session_id"] != receipt["name"]


def test_an_interrupted_queue_resumes_where_it_stopped(
    tmp_path: Path,
    fake_claude: Path,
    monkeypatch: MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project = git_project(tmp_path)
    two_workload_plan(monkeypatch)
    count = {"n": 0}

    def interrupt_on_turn_four(*args: Any, **kwargs: Any) -> Turn:
        count["n"] += 1
        if count["n"] == 4:
            raise Quit
        return runtime.run_turn(*args, **kwargs)

    script = [
        *setup_script(),
        *PICK_BOTH,
        ("Agent report · turn 2", "a"),
        ("Agent report · turn 3", "f"),
    ]
    code, _ = run_start(project, script, runner=interrupt_on_turn_four)
    assert code == 0
    out = capsys.readouterr().out
    assert "raddle resume --last" in out
    path = next((project / ".raddle/sessions").glob("*.json"))
    saved = json.loads(path.read_text())
    assert saved["state"] == "running"
    assert [i["status"] for i in saved["queue"]] == ["done", "running"]
    done = [r for r in saved["results"] if r["state"] == "improved"]
    assert [r["name"] for r in done] == ["sleep loop"]  # kept

    ui, screen = terminal(
        [
            ("Who approves the target, the plan and adoption?", "enter"),
            ("Where do you want to continue?", "enter"),
            ("Agent report · turn 4", "a"),
            ("Agent report · turn 5", "f"),
            ("End the session?", "y"),
            ("Session summary", "enter"),
        ]
    )
    assert tui.resume(project, ui, last=True) == 0
    sent = calls(fake_claude)
    resumed = sent[3]  # the interrupted turn never reached the agent log
    assert (
        "--resume" in resumed["argv"]
        and argv_value(resumed["argv"], "--resume") == "sess-1"
    )
    # The turn never started, so the workload's own start message goes out.
    assert "Workload 2 of 2: square loop" in resumed["prompt"]
    assert "sleep loop" not in resumed["prompt"].split("Workload 2 of 2")[0]
    out = capsys.readouterr().out
    assert out.count("sleep loop") == 1 and out.count("square loop") >= 1
    assert "100.0× faster" in out and "2.0× faster" in out
    final = json.loads(path.read_text())
    assert final["state"] == "finished" and final["agent_session"] == "sess-1"
    assert [i["status"] for i in final["queue"]] == ["done", "done"]
    assert len(list((project / ".raddle/sessions").glob("*.json"))) == 1


def test_ending_early_lists_every_selected_workload(
    tmp_path: Path,
    fake_claude: Path,
    monkeypatch: MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project = git_project(tmp_path)
    two_workload_plan(monkeypatch)
    script = [
        *setup_script(),
        *PICK_BOTH,
        ("Agent report · turn 2", "f"),
        ("End the session?", "y"),
        ("Session summary", "enter"),
    ]
    assert run_start(project, script)[0] == 0
    out = capsys.readouterr().out
    assert "sleep loop" in out and "square loop" in out
    assert out.count("Skipped.") == 2


def test_option_blocks_are_validated() -> None:
    from raddle.workloads import parse_options

    message = (
        "Hi\n```raddle-workloads\n"
        + json.dumps(
            [{"name": f"w{i}", "runs": "x", "seconds": i} for i in range(7)]
            + [{"name": "", "runs": "x"}, "junk"]
        )
        + "\n```"
    )
    options, shown = parse_options(message)
    assert len(options) == 4 and shown == "Hi"
    assert options[0].runtime == "unknown"  # an estimate needs a stated basis
    assert parse_options("```raddle-workloads\nnot json\n```")[0] == []


# --- resume --------------------------------------------------------------


LEGACY_RECEIPT = {
    "raddle": "0.7.0",
    "agent": "claude",
    "agent_session": "old-conversation",
    "state": "finished",
    "auto": False,
    "workload": "the sleep workload in tests/foo.py",
    "started_epoch": 1_700_000_000.0,
    "turns": 3,
    "model": "default",
    "effort": "default",
    "automatic_loops": 0,
    "answers": {"a": 2},
    "tools": {"Bash": 4},
    "permissions": {},
    "usage": {
        "input_tokens": 5,
        "output_tokens": 6,
        "cached_tokens": 7,
        "cost_usd": 0.5,
    },
    "seconds": 90.0,
    "campaigns": [
        {
            "campaign_id": "sq",
            "timing_scope": "end_to_end",
            "repeat": 3,
            "baseline_median_ns": 1_000_000,
            "experiments": [
                {"status": "accepted", "accepted": True, "median_ns": 4000}
            ],
            "speedup": 250.0,
            "artifact": False,
        }
    ],
}


def save_legacy(project: Path) -> Path:
    folder = project / ".raddle" / "sessions"
    folder.mkdir(parents=True)
    path = folder / "20261201T100000Z.json"
    path.write_text(json.dumps(LEGACY_RECEIPT))
    return path


def test_resume_from_a_receipt_written_by_an_older_release(
    tmp_path: Path,
    fake_claude: Path,
    monkeypatch: MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project = git_project(tmp_path)
    path = save_legacy(project)
    plan(monkeypatch, {"text": "Where things stand. Next loop?"})
    ui, screen = terminal(
        [
            ("Which session do you want to continue?", "enter"),
            ("Who approves the target, the plan and adoption?", "enter"),
            ("saved before Raddle kept its screen", "1"),
            ("Agent report · turn 4", "f"),
            ("End the session?", "y"),
            ("Session summary", "enter"),
        ]
    )
    assert tui.resume(project, ui) == 0
    picker = next(f for f in screen.frames if "Which session do you want" in f)
    line = next(x for x in picker.splitlines() if "sleep-workload" in x)
    row = line.split("│", 1)[-1].strip()  # the sidebar shares the screen row
    assert row.startswith("▸ sleep-workload")  # the name comes first
    date = re.search(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}", row)
    assert date is not None  # an old receipt takes its date from the file
    assert row.index("sleep-workload") < date.start() < row.index("claude")
    assert row.index("claude") < row.index("finished")
    sent = calls(fake_claude)
    assert argv_value(sent[0]["argv"], "--resume") == "old-conversation"
    assert argv_value(sent[0]["argv"], "--permission-mode") == "acceptEdits"
    saved = json.loads(path.read_text())
    # The conversation that the user resumed is kept even if the provider
    # reports another ID afterwards. The latest ID is what the next resume uses.
    assert saved["agent_session_origin"] == "old-conversation"
    assert saved["agent_session"] == "sess-1" and saved["turns"] == 4
    assert saved["build"]["version"] == "0.7.0"  # the original identity stays
    assert saved["name"] == "sleep-workload" and path.stem == saved["session_id"]
    out = capsys.readouterr().out
    assert "Speedup" in out or "Not measured" in out or "Result" in out


def test_resume_last_picks_the_most_recent_resumable_session(
    tmp_path: Path, fake_claude: Path, monkeypatch: MonkeyPatch
) -> None:
    project = git_project(tmp_path)
    folder = project / ".raddle" / "sessions"
    folder.mkdir(parents=True)
    other = dict(LEGACY_RECEIPT, agent_session="older", updated_epoch=1_700_000_100.0)
    newer = dict(LEGACY_RECEIPT, agent_session="newer", updated_epoch=1_700_009_000.0)
    broken = dict(LEGACY_RECEIPT, agent_session="", updated_epoch=1_800_000_000.0)
    for name, data in (("a", other), ("b", newer), ("c", broken)):
        (folder / f"{name}.json").write_text(json.dumps(data))
    plan(monkeypatch, {"text": "Next loop?"})
    ui, _ = terminal(
        [
            ("Who approves the target, the plan and adoption?", "enter"),
            ("saved before Raddle kept its screen", "1"),
            ("Agent report · turn 4", "f"),
            ("End the session?", "y"),
            ("Session summary", "enter"),
        ]
    )
    assert tui.resume(project, ui, last=True) == 0
    assert argv_value(calls(fake_claude)[0]["argv"], "--resume") == "newer"


def test_resume_without_a_saved_session_says_so(
    tmp_path: Path, fake_claude: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from raddle.cli import main

    assert main(["resume", "--last", "--target", str(tmp_path)]) == 1
    assert "No session to resume in this repo" in capsys.readouterr().err
    ui, _ = terminal([("Nothing to resume", "enter")])
    assert tui.resume(tmp_path, ui, last=True) == 1


def test_resume_keeps_the_original_build_identity(
    tmp_path: Path, fake_claude: Path, monkeypatch: MonkeyPatch
) -> None:
    project = git_project(tmp_path)
    sha = "b" * 40
    monkeypatch.setattr("raddle.buildinfo.current", lambda: Build("0.8.0", sha))
    monkeypatch.setattr("raddle.tui.buildinfo.current", lambda: Build("0.8.0", sha))
    plan(monkeypatch, {"text": "Ready. Approve?"})
    script = [
        *setup_script(workload="sleep workload"),
        ("Agent report · turn 1", "ctrl-c"),
    ]
    run_start(project, script)
    path = next((project / ".raddle/sessions").glob("*.json"))
    assert json.loads(path.read_text())["build"] == {
        "version": "0.8.0",
        "revision": sha,
    }
    newer = Build("0.9.0", "c" * 40)
    monkeypatch.setattr("raddle.tui.buildinfo.current", lambda: newer)
    ui, _ = terminal(
        [
            ("Agent report · turn 1", "f"),
            ("End the session?", "y"),
            ("Session summary", "enter"),
        ]
    )
    assert tui.resume(project, ui, last=True) == 0
    saved = json.loads(path.read_text())
    assert saved["build"] == {"version": "0.8.0", "revision": sha}
    assert saved["resumed_with"] == [newer.to_dict()]


# --- the home screen -----------------------------------------------------


def test_first_use_explains_then_sets_up(
    tmp_path: Path, fake_claude: Path, monkeypatch: MonkeyPatch
) -> None:
    project = git_project(tmp_path)
    plan(monkeypatch, {"text": "Ready. Approve?"})
    ui, screen = terminal(
        [
            ("Welcome to Raddle", "enter"),
            *setup_script(workload="sleep workload"),
            ("Agent report · turn 1", "f"),
            ("End the session?", "y"),
            ("Session summary", "enter"),
        ]
    )
    assert tui.home(project, ui) == 0
    assert "adds its skill to this project" in "\n".join(screen.frames)
    assert (project / ".claude/skills/raddle-accelerate/SKILL.md").is_file()


def menu_of(screen: ScriptedScreen) -> str:
    return next(f for f in screen.frames if "What do you want to do?" in f)


def test_returning_use_adapts_the_menu_to_the_sessions_here(
    tmp_path: Path, fake_claude: Path
) -> None:
    project = git_project(tmp_path)
    folder = project / ".raddle" / "sessions"
    folder.mkdir(parents=True)
    ask = "What do you want to do?"
    # A saved session that cannot be resumed and has no results: Start, Help, Quit.
    (folder / "x.json").write_text(
        json.dumps(dict(LEGACY_RECEIPT, agent_session="", campaigns=[]))
    )
    ui, screen = terminal([(ask, "down"), (ask, "down"), (ask, "enter")])
    assert tui.home(project, ui) == 0
    menu = menu_of(screen)
    assert "Start" in menu and "Help" in menu and "Quit" in menu
    assert "Resume" not in menu and "Stats" not in menu
    # A resumable session with a result adds Resume and Stats.
    (folder / "y.json").write_text(json.dumps(LEGACY_RECEIPT))
    keys = [(ask, "down")] * 2 + [(ask, "enter"), ("Results by workload", "esc")]
    keys += [(ask, "down")] * 3 + [(ask, "enter"), ("Commands", "q")]
    keys += [(ask, "down")] * 4 + [(ask, "enter")]
    ui, screen = terminal(keys)
    assert tui.home(project, ui) == 0
    menu = menu_of(screen)
    for entry in ("Start", "Resume", "Stats", "Help"):
        assert entry in menu
    shown = "\n".join(screen.frames)
    assert "sleep-workload" in shown and "Results by workload" in shown  # stats
    assert "raddle resume --last" in shown  # the help page


def test_the_working_title_animates_only_while_the_agent_works() -> None:
    clock = {"t": 0.0}
    ui = Terminal(ScriptedScreen([]), "0.8.0", now=lambda: clock["t"])
    ui.status = "working"
    ui.set_text(ui_module.WORKING, "")
    seen = set()
    for step in range(12):
        clock["t"] = step * 0.5
        seen.add(ui._title())
    assert seen == {
        "The agent is working.",
        "The agent is working..",
        "The agent is working...",
    }
    ui.approving = True
    assert ui._title() == ui_module.APPROVAL
    ui.approving = False
    for status in ("waiting", "done"):
        ui.status = status
        assert ui._title() == ui_module.WORKING  # static, no dots
