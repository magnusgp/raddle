from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path

from pytest import MonkeyPatch
from scripted import ScriptedScreen

from raddle import permission, ui
from raddle.markdown import render
from raddle.runtime import ClaudeRuntime, Event, Runtime, Turn


def plain(lines: list[list[tuple[str, str]]]) -> list[str]:
    return ["".join(text for text, _ in line) for line in lines]


def test_markdown_is_rendered_not_printed_raw() -> None:
    text = (
        "## Proposed target: `x.v1`\n\n- **Case:** `integration.square` runs.\n\n"
        "| Check | Status |\n|---|---|\n| config | **BLOCKED** |\n"
    )
    out = "\n".join(plain(render(text, 60)))
    assert "##" not in out and "**" not in out and "`" not in out
    assert "Proposed target: x.v1" in out
    assert "• Case: integration.square runs." in out
    assert "config" in out and "BLOCKED" in out and "─" in out


def test_code_inside_bold_text_is_rendered() -> None:
    line = render("**Target: `a.b` and `c`** then `d`", 60)[0]
    assert "".join(text for text, _ in line) == "Target: a.b and c then d"
    assert ("a.b", "c") in line and ("Target:", "b") in line


def test_wide_tables_fall_back_to_blocks() -> None:
    row = "| " + " | ".join(["a" * 30, "b" * 30, "c" * 30]) + " |"
    head = "| One | Two | Three |\n|---|---|---|\n"
    out = plain(render(head + row, 50))
    assert any(line.strip().startswith("Two:") for line in out)


def test_mcp_server_answers_the_protocol() -> None:
    init = permission.handle(
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
    )
    assert init and init["result"]["capabilities"] == {"tools": {}}
    assert permission.handle({"jsonrpc": "2.0", "method": "notifications/x"}) is None
    tools = permission.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert tools and tools["result"]["tools"][0]["name"] == "approve"


def test_bridge_round_trip_and_bad_token(monkeypatch: MonkeyPatch) -> None:
    bridge = permission.Bridge(lambda request: permission.Decision(True))
    try:
        config = json.loads(bridge.mcp_config())["mcpServers"]["raddle"]
        for key, value in config["env"].items():
            monkeypatch.setenv(key, value)
        answer = permission._ask({"tool_name": "Bash", "input": {"command": "ls"}})
        assert answer == {"behavior": "allow", "updatedInput": {"command": "ls"}}
        monkeypatch.setenv("RADDLE_PERMISSION_TOKEN", "wrong")
        assert permission._ask({"tool_name": "Bash", "input": {}})["behavior"] == "deny"
    finally:
        bridge.close()
    assert not Path(bridge.path).exists()


def make_runner(results: list[dict[str, object]]) -> Callable[..., Turn]:
    """A fake agent that asks for a permission, as the MCP server would."""

    def runner(
        runtime: Runtime,
        root: Path,
        prompt: str,
        session_id: str,
        on_event: Callable[[Event], None],
        bridge: permission.Bridge | None = None,
        cancel: object = None,
    ) -> Turn:
        assert bridge is not None
        for key, value in json.loads(bridge.mcp_config())["mcpServers"]["raddle"][
            "env"
        ].items():
            os.environ[key] = value
        on_event(Event("tool", text="curl https://example.invalid", tool="Bash"))
        results.append(
            permission._ask(
                {
                    "tool_name": "Bash",
                    "input": {"command": "curl https://example.invalid"},
                }
            )
        )
        results.append(
            permission._ask({"tool_name": "Bash", "input": {"command": "curl again"}})
        )
        return Turn(session_id="s", message="Done.")

    return runner


def test_permission_asks_open_a_dialog_and_the_answer_returns() -> None:
    screen = ScriptedScreen(
        [
            ("asks to use Bash", "s"),  # allow for the session
        ]
    )
    terminal = ui.Terminal(screen, "0.7.0")
    results: list[dict[str, object]] = []
    turn = terminal.run_turn(
        make_runner(results), ClaudeRuntime("/bin/claude"), Path("."), "go", ""
    )
    assert turn.message == "Done."
    assert "curl https://example.invalid" in "\n".join(screen.frames)
    # The second curl was covered by "allow for the session": no second dialog.
    assert [r["behavior"] for r in results] == ["allow", "allow"]
    assert terminal.permissions["allowed for the session"] == 2


def test_denying_a_permission_tells_the_agent() -> None:
    screen = ScriptedScreen([("asks to use Bash", "n"), ("asks to use Bash", "n")])
    terminal = ui.Terminal(screen, "0.7.0")
    results: list[dict[str, object]] = []
    terminal.run_turn(
        make_runner(results), ClaudeRuntime("/bin/claude"), Path("."), "go", ""
    )
    assert [r["behavior"] for r in results] == ["deny", "deny"]
    assert "denied" in str(results[0]["message"])
    assert terminal.permissions["denied"] == 2


def test_report_scrolls_with_the_arrow_keys() -> None:
    body = "\n\n".join(f"Paragraph {i} of the report." for i in range(80))
    screen = ScriptedScreen(
        [
            ("Agent report", "pgdn"),
            ("Agent report", "pgdn"),
            ("Agent report", "right"),
            ("Agent report", "right"),
            ("Agent report", "right"),
            ("Agent report", "enter"),
            ("End the session?", "y"),
        ]
    )
    terminal = ui.Terminal(screen, "0.7.0")
    assert terminal.decide(body, 1) is None
    first = next(f for f in screen.frames if "Agent report" in f)
    assert "Paragraph 0 of" in first
    assert any("Paragraph 0 of" not in f and "Paragraph 2" in f for f in screen.frames)
    assert "┃" in first  # scrollbar thumb


def test_change_request_collects_text() -> None:
    screen = ScriptedScreen(
        [("Agent report", "c")]
        + [("Your message to the agent", ch) for ch in "ok"]
        + [("Your message to the agent", "enter")]
    )
    assert ui.Terminal(screen, "0.7.0").decide("Report.", 1) == ("c", "ok")


def test_small_terminals_are_told_to_resize() -> None:
    screen = ScriptedScreen([], size=(40, 10))
    terminal = ui.Terminal(screen, "0.7.0")
    terminal._paint(lambda *args: None)
    assert "at least 60 columns" in screen.frame
