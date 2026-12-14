"""Quit and resume at every saved step. Reopening a decision sends no turn."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from pytest import MonkeyPatch
from test_session import (  # noqa: F401  (fixtures come with the helpers)
    PICK_BOTH,
    calls,
    git_project,
    plan,
    run_start,
    setup_script,
    terminal,
    two_workload_plan,
)

from raddle import runtime, tui
from raddle.runtime import Turn
from raddle.ui import Quit

WORKFLOW = "Who approves the target, the plan and adoption?"


def receipt(project: Path) -> dict[str, Any]:
    path = next((project / ".raddle/sessions").glob("*.json"))
    data: dict[str, Any] = json.loads(path.read_text())
    return data


def quit_at(frame: str) -> list[tuple[str, str]]:
    return [(frame, "ctrl-c")]


def resume(
    project: Path, script: list[tuple[str, str]], **kwargs: Any
) -> tuple[int, Any]:
    ui, screen = terminal(script)
    return tui.resume(project, ui, last=True, **kwargs), screen


def test_resume_at_target_approval_reopens_the_same_proposal(
    tmp_path: Path, fake_claude: Path, monkeypatch: MonkeyPatch
) -> None:
    project = git_project(tmp_path)
    plan(monkeypatch, {"text": "I traced `sleep.py`. Is this the workload?"})
    run_start(
        project,
        [*setup_script(workload="sleep workload"), *quit_at("Agent report · turn 1")],
    )
    assert len(calls(fake_claude)) == 1
    saved = receipt(project)
    assert saved["state"] == "running"
    assert saved["screen"]["kind"] == "decision"
    assert saved["screen"]["step"] == "target"
    code, screen = resume(
        project,
        [("Agent report · turn 1", "ctrl-c")],
    )
    assert code == 0
    assert "approves the target" not in "\n".join(screen.frames)  # no setup question
    assert len(calls(fake_claude)) == 1  # no turn was sent to reopen the screen
    shown = "\n".join(screen.frames)
    assert "I traced `sleep.py`. Is this the workload?" in shown
    assert "Approve and continue" in shown and "Request changes" in shown


DECISIONS = [
    ("Is this the workload you want accelerated?", "target"),
    ("Here is the plan. Do you approve the plan?", "plan"),
    ("The change is ready. Do you approve adopting it?", "adoption"),
]


@pytest.mark.parametrize("quit_turn", [1, 2, 3])
def test_resume_reopens_target_plan_and_adoption_without_a_turn(
    tmp_path: Path, fake_claude: Path, monkeypatch: MonkeyPatch, quit_turn: int
) -> None:
    project = git_project(tmp_path)
    plan(monkeypatch, *({"text": text} for text, _ in DECISIONS))
    approve = [(f"Agent report · turn {n}", "a") for n in range(1, quit_turn)]
    run_start(
        project,
        [
            *setup_script(workload="sleep workload"),
            *approve,
            *quit_at(f"Agent report · turn {quit_turn}"),
        ],
    )
    sent = len(calls(fake_claude))
    assert sent == quit_turn
    saved = receipt(project)
    assert saved["screen"]["step"] == DECISIONS[quit_turn - 1][1]
    question, _ = DECISIONS[quit_turn - 1]
    # Reopen twice. Neither time may reach the provider.
    for _ in range(2):
        code, screen = resume(
            project,
            [(f"Agent report · turn {quit_turn}", "ctrl-c")],
        )
        assert code == 0
        assert len(calls(fake_claude)) == sent
        shown = "\n".join(screen.frames)
        assert question in shown
        assert "Approve and continue" in shown and "Decline" in shown
        assert receipt(project)["screen"] == saved["screen"]
    # Answering sends exactly one turn, in the same provider conversation.
    resume(
        project,
        [
            (f"Agent report · turn {quit_turn}", "a"),
            *quit_at(f"Agent report · turn {quit_turn + 1}"),
        ],
    )
    sent_calls = calls(fake_claude)
    assert len(sent_calls) == sent + 1
    assert sent_calls[-1]["prompt"] == "Approve."
    assert "--resume" in sent_calls[-1]["argv"]


def test_resume_at_the_workload_choice_shows_the_same_options(
    tmp_path: Path, fake_claude: Path, monkeypatch: MonkeyPatch
) -> None:
    project = git_project(tmp_path)
    two_workload_plan(monkeypatch)
    pick = "Which workloads should Raddle run?"
    run_start(project, [*setup_script(), (pick, "ctrl-c")])
    assert len(calls(fake_claude)) == 1
    assert receipt(project)["screen"]["kind"] == "options"
    code, screen = resume(project, [(pick, "ctrl-c")])
    assert code == 0 and len(calls(fake_claude)) == 1
    shown = "\n".join(screen.frames)
    assert "sleep loop · runtime 12.5 s (measured)" in shown
    assert "square loop · runtime 3.0 s (estimated)" in shown


def test_resume_between_two_workloads_runs_the_first_unfinished_one(
    tmp_path: Path, fake_claude: Path, monkeypatch: MonkeyPatch
) -> None:
    project = git_project(tmp_path)
    two_workload_plan(monkeypatch)
    count = {"n": 0}

    def quit_when_workload_two_starts(*args: Any, **kwargs: Any) -> Turn:
        count["n"] += 1
        if count["n"] == 4:
            raise Quit
        return runtime.run_turn(*args, **kwargs)

    run_start(
        project,
        [
            *setup_script(),
            *PICK_BOTH,
            ("Agent report · turn 2", "a"),
            ("Agent report · turn 3", "f"),
        ],
        runner=quit_when_workload_two_starts,
    )
    saved = receipt(project)
    assert [i["status"] for i in saved["queue"]] == ["done", "running"]
    assert saved["screen"]["kind"] == "turn" and saved["screen"]["fresh"] is True
    before = len(calls(fake_claude))
    resume(
        project,
        [
            (WORKFLOW, "enter"),
            ("Where do you want to continue?", "enter"),
            ("Agent report · turn 4", "a"),
            ("Agent report · turn 5", "f"),
            ("End the session?", "y"),
            ("Session summary", "enter"),
        ],
    )
    sent = calls(fake_claude)
    assert len(sent) == before + 2
    assert sent[before]["prompt"].startswith("Workload 2 of 2: square loop")
    assert sent[before + 1]["prompt"] == "Approve."
    final = receipt(project)
    assert [i["status"] for i in final["queue"]] == ["done", "done"]
    # The first workload's result was kept once, not recorded again.
    assert [r["name"] for r in final["results"]].count("sleep loop") == 1


def test_an_interrupted_turn_is_checked_for_changes_before_it_is_retried(
    tmp_path: Path, fake_claude: Path, monkeypatch: MonkeyPatch
) -> None:
    project = git_project(tmp_path)
    plan(monkeypatch, {"text": "Target. Is this right?"}, {"text": "Done. Next?"})
    count = {"n": 0}

    def change_then_quit(*args: Any, **kwargs: Any) -> Turn:
        count["n"] += 1
        if count["n"] == 2:
            (project / "half_done.py").write_text("x = 1\n")
            raise Quit
        return runtime.run_turn(*args, **kwargs)

    run_start(
        project,
        [
            *setup_script(workload="sleep workload"),
            ("Agent report · turn 1", "a"),
        ],
        runner=change_then_quit,
    )
    assert receipt(project)["screen"]["kind"] == "turn"
    code, screen = resume(
        project,
        [
            (WORKFLOW, "enter"),
            ("Where do you want to continue?", "enter"),
            ("Agent report · turn 2", "ctrl-c"),
        ],
    )
    assert code == 0
    first = "\n".join(screen.frames)
    assert "half_done.py" in first and "Files changed since" in first
    prompt = calls(fake_claude)[-1]["prompt"]
    assert "Approve." in prompt and "half_done.py" in prompt
    assert "Do not apply a change twice" in prompt


def test_a_finished_session_reopens_its_summary_and_runs_another_round(
    tmp_path: Path,
    fake_claude: Path,
    monkeypatch: MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project = git_project(tmp_path)
    from test_session import LEDGER, RESULT_BLOCK

    plan(
        monkeypatch,
        {"text": "Ready. Approve?"},
        {
            "text": f"Done.\n{RESULT_BLOCK}\nRADDLE: finished",
            "ledger": LEDGER,
            "write": "a.py",
        },
        {
            "text": "Round two done.\nRADDLE: finished",
            "ledger": {
                "id": "loop2",
                "baseline": {"median_ns": 64_000, "repeat": 3, "scope": "end_to_end"},
                "candidate": {"median_ns": 32_000},
            },
        },
    )
    run_start(
        project,
        [
            *setup_script(workload="square loop"),
            ("Agent report · turn 1", "a"),
            ("Agent report · turn 2", "f"),
            ("End the session?", "y"),
            ("Session summary", "enter"),
        ],
    )
    done = receipt(project)
    assert done["state"] == "finished" and done["screen"]["kind"] == "summary"
    sent = len(calls(fake_claude))
    stamp = done["session_id"]
    ui, screen = terminal([("Session summary", "enter")])
    assert tui.resume(project, ui, last=True) == 0
    assert len(calls(fake_claude)) == sent  # the summary opens without a turn
    shown = "\n".join(screen.frames)
    assert "Run another round" in shown and WORKFLOW not in shown
    assert "× faster" in capsys.readouterr().out
    assert receipt(project)["updated_epoch"] == done["updated_epoch"]

    ui, screen = terminal(
        [
            ("Session summary", "right"),
            ("Session summary", "right"),
            ("Session summary", "enter"),  # Run another round (no PR here: no origin)
            ("Agent report · turn 3", "f"),
            ("End the session?", "y"),
            ("Session summary", "enter"),
        ]
    )
    assert tui.resume(project, ui, last=True) == 0
    after = receipt(project)
    assert after["session_id"] == stamp
    sent_calls = calls(fake_claude)
    assert len(sent_calls) == sent + 1
    assert sent_calls[-1]["prompt"].startswith("Round 2 on workload 1 of 1")
    assert "next_loop" in sent_calls[-1]["prompt"]
    names = [r["name"] for r in after["results"]]
    assert len(names) == 2 and after["queue"][0]["round"] == 2
    assert after["results"][0]["speedup"] > 200  # the first round is kept


def test_closing_a_workload_twice_records_it_once(
    tmp_path: Path, fake_claude: Path
) -> None:
    from raddle.workloads import DONE, RUNNING, Item

    session = tui.Session(runtime.build("claude", "", ""), tmp_path, 0.0)
    item = Item("w", "run w")
    item.status = RUNNING
    session.queue = [item]
    session.block = {"baseline": "10 ms", "result": "1 ms", "speedup": 10}
    tui.close_item(session)
    first = list(item.results)
    assert item.status == DONE and len(first) == 1
    session.block = {"baseline": "10 ms", "result": "1 ms", "speedup": 10}
    tui.close_item(session)  # a retry after a crash
    assert item.results == first and item.status == DONE
