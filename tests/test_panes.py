"""Replies, tool calls, the agent timer and the wait phrases."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

import pytest
from pytest import MonkeyPatch
from scripted import ScriptedScreen
from test_session import (
    LEDGER,
    PICK_BOTH,
    RESULT_BLOCK,
    calls,
    git_project,
    plan,
    run_start,
    setup_script,
    terminal,
)

from raddle import runtime, tui
from raddle import ui as ui_module
from raddle.permission import Request
from raddle.runtime import Event, Turn
from raddle.ui import Terminal

WORKFLOW = "Who approves the target, the plan and adoption?"


def receipt(project: Path) -> dict[str, Any]:
    path = next((project / ".raddle/sessions").glob("*.json"))
    data: dict[str, Any] = json.loads(path.read_text())
    return data


def test_phrases_rotate_slowly_and_stop_when_the_agent_waits() -> None:
    clock = {"t": 1000.0}
    ui = Terminal(ScriptedScreen([]), "0.9.0", now=lambda: clock["t"])
    ui.status = "working"
    ui.set_text(ui_module.WORKING, "")
    seen: list[tuple[float, str]] = []
    for step in range(0, 241):
        clock["t"] = 1000.0 + step * 0.1
        ui._paint(ui._working_main)
        found = [p for p in ui_module.PHRASES if p in ui.frame]
        assert len(found) == 1
        seen.append((clock["t"], found[0]))
    phrases = [p for _, p in seen]
    assert len(set(phrases)) >= 4  # several phrases over 24 seconds
    run = 1
    runs = []
    for before, after in zip(phrases, phrases[1:], strict=False):
        if before == after:
            run += 1
        else:
            runs.append(run)
            run = 1
    assert min(runs) >= 30  # each stays on screen for about four seconds
    assert {"Outrunning the GIL", "Teaching the loops to share"} <= set(
        ui_module.PHRASES
    )
    for status in ("waiting", "done"):
        ui.status = status
        ui._paint(ui._working_main)
        assert not any(p in ui.frame for p in ui_module.PHRASES)
    ui.status = "working"
    ui.approving = True
    ui._paint(ui._working_main)
    assert not any(p in ui.frame for p in ui_module.PHRASES)


class SlowScreen(ScriptedScreen):
    """Waits before the first answer to a permission question."""

    def key(self, timeout: float) -> str | None:
        if (
            self.script
            and self.script[0][0] in self.frame
            and not getattr(self, "waited", False)
        ):
            self.waited = True
            time.sleep(0.6)
        return super().key(timeout)


def test_agent_time_counts_work_and_not_the_wait_for_an_answer(
    tmp_path: Path, fake_claude: Path
) -> None:
    ui = Terminal(SlowScreen([("asks to use Bash", "y")]), "0.9.0")

    def runner(
        rt: Any, root: Any, prompt: Any, sid: Any, on_event: Any, **kw: Any
    ) -> Turn:
        time.sleep(0.3)
        on_event(Event("tool", text="ls", tool="Bash"))
        kw["bridge"]._handler(Request("Bash", {"command": "rm -rf build"}))
        time.sleep(0.3)
        return Turn("s1", "Done?")

    turn = ui.run_turn(runner, runtime.build("claude", "", ""), tmp_path, "go", "")
    assert turn.ok
    # about 0.6 s of work. The 0.6 s wait for the answer is not counted.
    assert 0.45 <= ui.agent_seconds < 0.95


COMMAND = (
    "export API_TOKEN=abc123secret\n"
    "uv run python bench.py --size 1000 \\\n"
    "  --repeat 5 --label parse-orders-with-a-very-long-label-that-must-wrap-in-the-"
    "detail-view-and-stay-complete-after-wrapping"
)


def test_replies_and_tool_calls_work_by_keyboard_in_a_real_session(
    tmp_path: Path, fake_claude: Path, monkeypatch: MonkeyPatch
) -> None:
    project = git_project(tmp_path)
    plan(
        monkeypatch,
        {"text": "First reply. Approve?", "command": "echo one"},
        {"text": "Second reply. Approve?", "command": COMMAND},
        {"text": "Third reply. Approve?", "command": "echo three"},
    )
    _, screen = run_start(
        project,
        [
            *setup_script(workload="sleep workload"),
            ("Agent report · turn 1", "a"),
            ("Agent report · turn 2", "a"),
            ("Focus: the buttons · Tab → the replies", "tab"),
            ("Focus: the replies · Tab → the tool calls", "left"),
            ("Earlier reply · turn 2 · 2 of 3", "left"),
            ("Earlier reply · turn 1 · 1 of 3", "n"),
            ("Agent report · turn 3 · 3 of 3", "tab"),  # the tool calls
            ("Focus: the tool calls · Tab → the buttons", "enter"),
            ("Tool call 3 of 3 · Bash", "left"),  # one at a time: call 2
            ("Tool call 2 of 3 · Bash", "tab"),  # leave with the detail open
            ("Focus: the buttons · Tab → the replies", "tab"),
            ("Focus: the replies · Tab → the tool calls", "tab"),
            ("Focus: the tool calls · Tab → the buttons", "enter"),
            ("Tool call 2 of 3 · Bash", "esc"),  # close: back to the replies
            ("Focus: the replies · Tab → the tool calls", "tab"),
            ("Focus: the tool calls · Tab → the buttons", "tab"),
            ("Focus: the buttons · Tab → the replies", "enter"),  # approve
            ("Agent report · turn 4", "ctrl-c"),
        ],
    )
    assert len(calls(fake_claude)) == 4  # Enter on the button sent one turn
    shown = "\n".join(screen.frames)
    assert "Second reply. Approve?" in shown and "First reply. Approve?" in shown
    detail = next(f for f in screen.frames if "Tool call 2 of 3" in f)
    assert "API_TOKEN=***" in detail and "abc123secret" not in detail
    assert "Tool call 3 of 3" not in detail  # one call is open at a time
    assert "Tool calls · 3" not in detail  # wide layout: one list, in the sidebar
    saved = receipt(project)
    assert [r["text"] for r in saved["replies"]][:3] == [
        "First reply. Approve?",
        "Second reply. Approve?",
        "Third reply. Approve?",
    ]


def test_tool_detail_shows_the_whole_command_wrapped_and_redacted() -> None:
    ui = Terminal(ScriptedScreen([], size=(90, 40)), "0.9.0")
    ui.status = "waiting"
    for text in ("echo one", COMMAND, "echo three"):
        ui._on_event(Event("tool", text=text, tool="Bash"), [])
    ui.focus = "tools"
    ui._pane_key("up")
    ui._pane_key("enter")
    assert ui.call_open == 1
    ui._paint(ui._working_main)
    frame = ui.frame
    assert "Tool call 2 of 3 · Bash" in frame
    assert "API_TOKEN=***" in frame and "abc123secret" not in frame
    flat = "".join(line.strip() for line in frame.splitlines())
    assert "parse-orders-with-a-very-long-label" in flat
    assert "stay-complete-after-wrapping" in flat
    ui._pane_key("left")  # another call: the first one closes
    assert ui.call_open == 0
    ui._pane_key("esc")
    assert ui.call_open is None
    ui._paint(ui._working_main)
    row = next(y for y, (_, _, number) in ui._tool_rows.items() if number == 2)
    assert ui._pane_key(f"click:20:{row}")  # a mouse click opens that call
    assert ui.call_open == 2 and ui.focus == "tools"


def test_reply_history_keeps_the_selection_while_new_replies_arrive() -> None:
    ui = Terminal(ScriptedScreen([], size=(140, 40)), "0.9.0")
    ui.status = "working"
    for turn in (1, 2, 3):
        ui.add_reply(turn, f"reply number {turn}")
    ui.focus = "response"
    ui.browse(-1)  # reply 2
    ui.add_reply(4, "reply number 4")  # a new reply arrives
    ui._paint(ui._working_main)
    assert "reply number 2" in ui.frame and "2 of 4" in ui.frame
    ui._pane_key("n")
    ui._paint(ui._working_main)
    assert "reply number 4" in ui.frame and "4 of 4" in ui.frame
    ui.live = "writing now"  # the next turn does not replace completed replies
    ui._paint(ui._working_main)
    assert "writing now" in ui.frame and "5 of 5" in ui.frame
    ui.browse(-1)
    ui._paint(ui._working_main)
    assert "reply number 4" in ui.frame and "4 of 5" in ui.frame


def two_auto_plan(monkeypatch: MonkeyPatch) -> None:
    from test_session import OPTIONS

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
    block = RESULT_BLOCK.replace("square-loop", "both-loops")
    plan(
        monkeypatch,
        {"text": OPTIONS},
        {"text": "Working on the first.\nRADDLE: continue"},
        {"text": "First done.\nRADDLE: finished", "write": "a.py", "ledger": first},
        {"text": "Working on the second.\nRADDLE: continue"},
        {"text": f"Second done.\n{block}\nRADDLE: finished", "ledger": second},
        {
            "text": "Round done.\nRADDLE: finished",
            "ledger": {
                "id": "loop3",
                "baseline": {"median_ns": 2_000_000, "repeat": 3, "scope": "warm"},
                "candidate": {"median_ns": 1_000_000},
            },
        },
    )


def test_full_auto_runs_two_workloads_then_another_round(
    tmp_path: Path,
    fake_claude: Path,
    monkeypatch: MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project = git_project(tmp_path)
    two_auto_plan(monkeypatch)
    ui, screen = terminal(
        [
            *setup_script(auto=True),
            *PICK_BOTH,
            ("Session summary", "right"),
            ("Session summary", "right"),
            ("Session summary", "enter"),  # Run another round
            ("Which workload should get another round?", "enter"),
            ("Session summary", "enter"),
        ]
    )
    assert tui.start(project, ui, agent="claude") == 0
    sent = calls(fake_claude)
    assert len(sent) == 6
    marks = [
        (i, m.group(0))
        for i, c in enumerate(sent)
        if (m := re.search(r"Workload \d of 2", c["prompt"]))
    ]
    assert [m for _, m in marks] == ["Workload 1 of 2", "Workload 2 of 2"]
    starts = [i for i, _ in marks]
    assert starts[1] == 3  # workload 2 starts once, after workload 1 closed
    assert sent[5]["prompt"].startswith("Round 2 on workload 2 of 2")
    data = receipt(project)
    assert len(data["replies"]) >= 5  # completed replies were kept
    assert [i["status"] for i in data["queue"]] == ["done", "done"]
    assert [i["round"] for i in data["queue"]] == [1, 2]
    assert len(data["results"]) == 3
    assert {r["source"] for r in data["results"]} == {"ledger"}  # no artifact needed
    assert data["agent_seconds"] > 0
    out = capsys.readouterr().out
    assert "Agent time" in out


def test_the_timer_stays_frozen_on_the_summary_and_survives_a_resume(
    tmp_path: Path, fake_claude: Path, monkeypatch: MonkeyPatch
) -> None:
    project = git_project(tmp_path)
    plan(monkeypatch, {"text": "Done.\nRADDLE: finished", "ledger": LEDGER})
    ticks = {"t": 0.0}

    def mono() -> float:
        ticks["t"] += 2.0  # every look at the clock costs two seconds
        return ticks["t"]

    screen = ScriptedScreen(
        [*setup_script(workload="square loop", auto=True), ("Session summary", "q")]
    )
    ui = Terminal(screen, "0.9.0", mono=mono)
    assert tui.start(project, ui, agent="claude") == 0
    saved = receipt(project)["agent_seconds"]
    assert saved >= 2.0
    assert ui.agent_seconds == pytest.approx(saved, abs=0.1)
    stamps = {
        match.group(0)
        for f in screen.frames
        if "Session summary" in f
        for match in re.finditer(r"Agent time\s+\d+:\d\d", f)
    }
    assert len(stamps) == 1  # one value on every summary frame
    ui2 = Terminal(ScriptedScreen([("Session summary", "q")]), "0.9.0", mono=mono)
    assert tui.resume(project, ui2, last=True) == 0
    assert ui2.agent_seconds == pytest.approx(saved, abs=0.1)
    assert receipt(project)["agent_seconds"] == saved


def loaded(size: tuple[int, int]) -> Terminal:
    ui = Terminal(ScriptedScreen([], size=size), "0.9.0")
    ui.status = "waiting"
    for text in ("echo one", COMMAND, "echo three"):
        ui._on_event(Event("tool", text=text, tool="Bash"), [])
    return ui


def test_wide_layout_has_one_tool_list_in_the_sidebar_and_clicks_open_it() -> None:
    ui = loaded((140, 40))
    ui._paint(ui._working_main)
    assert ui.frame.count("TOOL CALLS · 3") == 1
    assert "Tool calls ·" not in ui.frame  # no second list in the main pane
    row, (x0, x1, number) = next(
        (y, hit) for y, hit in ui._tool_rows.items() if hit[2] == 1
    )
    assert (x0, number) == (0, 1) and x1 <= ui_module.SIDEBAR
    assert not ui._pane_key(f"click:{x1 + 5}:{row}")  # the main pane is not a row
    ui.focus = "response"
    assert ui._pane_key(f"click:3:{row}")
    ui._paint(ui._working_main)
    flat = "".join(line.split("│", 1)[-1].strip() for line in ui.frame.splitlines())
    assert ui.call_open == 1 and ui.focus == "tools"
    assert "Tool call 2 of 3" in ui.frame
    assert "API_TOKEN=***" in ui.frame and "abc123secret" not in ui.frame
    assert "stay-complete-after-wrapping" in flat
    # Esc closes the detail and gives focus back to where it was.
    assert ui._close_detail()
    assert ui.call_open is None and ui.focus == "response"


def test_narrow_layout_keeps_one_accessible_list_in_the_main_pane() -> None:
    ui = loaded((90, 40))
    ui._paint(ui._working_main)
    assert ui.frame.count("Tool calls · 3") == 1
    assert "TOOL CALLS" not in ui.frame and "│" not in ui.frame.split("\n")[2][:40]
    row = next(y for y, (_, _, n) in ui._tool_rows.items() if n == 0)
    assert ui._pane_key(f"click:4:{row}") and ui.call_open == 0
    assert ui._pane_key("tab")  # leaves the list with the detail open
    assert ui.call_open is None and ui.focus == "response"


def test_tab_names_its_destination_and_focus_is_visible() -> None:
    ui = loaded((140, 40))
    ui.order = ["buttons", "response", "tools"]
    ui.focus = "buttons"
    seen = []
    for _ in range(3):
        seen.append(ui._focus_hint(""))
        ui._tab()
    assert seen[0].startswith("Focus: the buttons · Tab → the replies")
    assert seen[1].startswith("Focus: the replies · Tab → the tool calls")
    assert seen[2].startswith("Focus: the tool calls · Tab → the buttons")
    assert ui.focus == "buttons"
    ui.focus = "tools"
    ui._paint(ui._working_main)
    assert "▸ TOOL CALLS" in ui.frame  # the focused list is marked
