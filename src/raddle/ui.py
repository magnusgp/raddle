"""Full-screen terminal interface for the guided session.

The screen has a top bar (agent and status), a sidebar (session numbers and the
agent's recent tool calls), a main pane (the question or the scrollable report)
and a button bar. Arrow keys move and scroll. Permission asks from the agent
open a dialog. The module uses only the standard library (``curses``).
"""

from __future__ import annotations

import contextlib
import curses
import os
import queue
import re
import sys
import textwrap
import threading
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from raddle.markdown import Line, render
from raddle.permission import Bridge, Decision, Request
from raddle.runtime import Event, Runtime, Turn

_CONTROL = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]"
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"
    r"|[\x00-\x08\x0b-\x1f\x7f]"
)
Grid = list[list[tuple[str, str]]]
SIDEBAR = 34
SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"


class Quit(Exception):
    """The user left the interface (Ctrl-C)."""


class Screen(Protocol):
    def size(self) -> tuple[int, int]: ...

    def key(self, timeout: float) -> str | None: ...

    def paint(self, grid: Grid) -> None: ...

    def notify(self, text: str) -> None: ...

    def close(self) -> None: ...


class CursesScreen:
    """The real terminal."""

    _KEYS = {
        "KEY_UP": "up",
        "KEY_DOWN": "down",
        "KEY_LEFT": "left",
        "KEY_RIGHT": "right",
        "KEY_PPAGE": "pgup",
        "KEY_NPAGE": "pgdn",
        "KEY_HOME": "home",
        "KEY_END": "end",
        "KEY_BACKSPACE": "backspace",
        "KEY_ENTER": "enter",
        "KEY_RESIZE": "resize",
    }

    def __init__(self) -> None:
        os.environ.setdefault("ESCDELAY", "25")
        self.scr = curses.initscr()
        curses.noecho()
        curses.raw()
        self.scr.keypad(True)
        with contextlib.suppress(curses.error):
            curses.curs_set(0)
        self.attrs: dict[str, int] = {}
        self._colors()

    def _colors(self) -> None:
        bold, dim, rev = curses.A_BOLD, curses.A_DIM, curses.A_REVERSE
        pair = {"green": 0, "yellow": 0, "red": 0, "cyan": 0}
        if curses.has_colors():
            curses.start_color()
            try:
                curses.use_default_colors()
                background = -1
            except curses.error:
                background = curses.COLOR_BLACK
            for number, (name, color) in enumerate(
                (
                    ("green", curses.COLOR_GREEN),
                    ("yellow", curses.COLOR_YELLOW),
                    ("red", curses.COLOR_RED),
                    ("cyan", curses.COLOR_CYAN),
                ),
                1,
            ):
                curses.init_pair(number, color, background)
                pair[name] = curses.color_pair(number)
        self.attrs = {
            "": 0,
            "b": bold,
            "dim": dim,
            "rule": dim,
            "accent": pair["green"],
            "good": pair["green"] | bold,
            "warn": pair["yellow"] | bold,
            "bad": pair["red"] | bold,
            "c": pair["cyan"],
            "h": pair["green"] | bold,
            "bar": rev,
            "sel": rev | bold,
            "key": pair["green"] | bold,
        }

    def size(self) -> tuple[int, int]:
        rows, cols = self.scr.getmaxyx()
        return cols, rows

    def key(self, timeout: float) -> str | None:
        self.scr.timeout(int(timeout * 1000))
        try:
            value = self.scr.get_wch()
        except curses.error:
            return None
        if isinstance(value, int):
            return self._KEYS.get(curses.keyname(value).decode(), None)
        if value == "\n" or value == "\r":
            return "enter"
        if value == "\x1b":
            return "esc"
        if value == "\x03":
            return "ctrl-c"
        if value in ("\x7f", "\x08"):
            return "backspace"
        if value == "\t":
            return "tab"
        return value if value.isprintable() else None

    def paint(self, grid: Grid) -> None:
        self.scr.erase()
        for y, row in enumerate(grid):
            x = 0
            run, style = "", ""
            for char, attr in [*row, ("", None)]:
                if attr == style and char:
                    run += char
                    continue
                if run:
                    with contextlib.suppress(curses.error):
                        # the last cell of a screen cannot be written
                        self.scr.addstr(y, x, run, self.attrs.get(style, 0))
                    x += len(run)
                run, style = char, attr or ""
        self.scr.refresh()

    def notify(self, text: str) -> None:
        """Ring the bell and send a desktop notice, as Claude Code does.

        OSC 9 is understood by iTerm2, Ghostty and WezTerm. Other terminals
        still get the bell.
        """
        message = " ".join(clean(text).replace(";", ",").split())[:120]
        with contextlib.suppress(OSError, ValueError):
            sys.stdout.flush()
            os.write(sys.stdout.fileno(), f"\x1b]9;{message}\x07\a".encode())

    def close(self) -> None:
        curses.endwin()


class Canvas:
    """A grid of styled cells. Drawing is clipped to the screen."""

    def __init__(self, cols: int, rows: int) -> None:
        self.cols, self.rows = cols, rows
        self.grid: Grid = [[(" ", "")] * cols for _ in range(rows)]

    def put(self, y: int, x: int, text: str, attr: str = "", limit: int = 0) -> int:
        if not 0 <= y < self.rows:
            return x
        end = min(self.cols, x + limit) if limit else self.cols
        for char in text:
            if x >= end:
                break
            if x >= 0:
                self.grid[y][x] = (char, attr)
            x += 1
        return x

    def spans(self, y: int, x: int, line: Line, limit: int) -> None:
        end = x + limit
        for text, style in line:
            x = self.put(y, x, text, style, end - x)

    def fill(self, y: int, x: int, width: int, attr: str) -> None:
        for i in range(max(x, 0), min(x + width, self.cols)):
            if 0 <= y < self.rows:
                self.grid[y][i] = (self.grid[y][i][0], attr)

    def text(self) -> str:
        return "\n".join("".join(c for c, _ in row).rstrip() for row in self.grid)


def clean(text: str) -> str:
    """Remove terminal control sequences from text that an agent wrote."""
    return _CONTROL.sub("", text)


def clip(text: str, width: int) -> str:
    return text if len(text) <= width else text[: max(width - 1, 0)] + "…"


def clock(seconds: float) -> str:
    minutes, rest = divmod(int(seconds), 60)
    return f"{minutes}:{rest:02d}"


@dataclass
class Pending:
    request: Request
    done: threading.Event = field(default_factory=threading.Event)
    decision: Decision = field(default_factory=lambda: Decision(False))


class Terminal:
    """The interface. Every method blocks until the user answers."""

    def __init__(
        self, screen: Screen, version: str = "", now: Callable[[], float] = time.time
    ) -> None:
        self.screen = screen
        self.version = version
        self.now = now
        self.agent = ""
        self.status = "setup"
        self.started = now()
        self.turns = 0
        self.auto = False
        self.loops = 0
        self.model = ""
        self.effort = ""
        self.tools: list[tuple[str, str]] = []
        self.tool_total = 0
        self.tokens = 0
        self.permissions: Counter[str] = Counter()
        self._allowed: set[str] = set()
        self.title = ""
        self.text = ""
        self.scroll = 0
        self._cache: tuple[int, list[Line]] = (0, [])
        self.frame = ""  # text of the last painted frame, for tests

    # -- drawing -------------------------------------------------------------

    def _lines(self, width: int) -> list[Line]:
        if self._cache[0] != width or not self._cache[1]:
            self._cache = (width, render(self.text, width))
        return self._cache[1]

    def set_text(self, title: str, text: str) -> None:
        self.title, self.text, self.scroll = title, clean(text), 0
        self._cache = (0, [])

    def _bar(self, c: Canvas) -> None:
        c.fill(0, 0, c.cols, "bar")
        c.put(0, 1, f"raddle {self.version}".strip(), "bar")
        if self.agent:
            c.put(0, 3 + len(f"raddle {self.version}"), f"│ {self.agent}", "bar")
        if self.status == "working":
            frame = SPINNER[int(self.now() * 10) % len(SPINNER)]
            label = f"{frame} working {clock(self.now() - self.turn_started)}"
            if self.auto:
                label += f" · auto, loop {self.loops + 1}"
        elif self.status == "waiting":
            label = "◆ waiting for you"
        else:
            label = "setup" if self.status == "setup" else "done"
        c.put(0, c.cols - len(label) - 2, label, "bar")

    def _sidebar(self, c: Canvas, top: int, bottom: int) -> None:
        rows = [
            ("SESSION", "dim"),
            (f"Agent    {self.agent}", ""),
            (f"Turn     {self.turns}", ""),
            (f"Time     {clock(self.now() - self.started)}", ""),
            (f"Model    {self.model or 'default'}", ""),
            (f"Effort   {self.effort or 'default'}", ""),
            (f"Mode     {'auto' if self.auto else 'you approve'}", ""),
            (f"Tokens   {self.tokens:,}", ""),
            (f"Tools    {self.tool_total}", ""),
            ("", ""),
            ("TOOLS", "dim"),
        ]
        y = top
        for text, attr in rows:
            c.put(y, 1, clip(text, SIDEBAR - 3), attr)
            y += 1
        room = bottom - y
        for tool, detail in self.tools[-room:] if room > 0 else []:
            c.put(y, 1, clip(f"▸ {tool}", 9), "accent")
            c.put(y, 11, clip(detail, SIDEBAR - 13), "dim")
            y += 1
        for row in range(top, bottom):
            c.put(row, SIDEBAR, "│", "dim")

    def _doc(self, c: Canvas, y: int, x: int, height: int, width: int) -> None:
        c.put(y, x, clip(self.title, width), "h")
        lines = self._lines(width - 3)
        view = height - 2
        self.scroll = max(0, min(self.scroll, max(len(lines) - view, 0)))
        for i, line in enumerate(lines[self.scroll : self.scroll + view]):
            c.spans(y + 2 + i, x, line, width - 2)
        if len(lines) > view:
            track = view
            thumb = max(1, track * view // len(lines))
            span = max(len(lines) - view, 1)
            at = (track - thumb) * self.scroll // span
            for i in range(track):
                on = at <= i < at + thumb
                c.put(
                    y + 2 + i,
                    x + width - 1,
                    "┃" if on else "│",
                    "accent" if on else "dim",
                )

    def _paint(
        self,
        main: Callable[[Canvas, int, int, int, int], None],
        buttons: list[tuple[str, str]] | None = None,
        selected: int = 0,
        hint: str = "",
        modal: Callable[[Canvas], None] | None = None,
    ) -> None:
        cols, rows = self.screen.size()
        c = Canvas(cols, rows)
        if cols < 60 or rows < 14:
            c.put(0, 0, "Make the terminal at least 60 columns by 14 rows.")
            self.screen.paint(c.grid)
            self.frame = c.text()
            return
        self._bar(c)
        body_top, body_end = 1, rows - 3
        side = cols >= 100
        left = SIDEBAR + 2 if side else 1
        if side:
            self._sidebar(c, body_top, body_end)
        else:
            for i, (tool, detail) in enumerate(self.tools[-2:]):
                c.put(body_top + i, 1, clip(f"▸ {tool}  {detail}", cols - 2), "dim")
            body_top += 3 if self.status == "working" else 0
        main(c, body_top + 1, left, body_end - body_top - 1, cols - left - 1)
        c.put(rows - 3, 0, "─" * cols, "dim")
        c.put(rows - 2, 1, clip(hint, cols - 2), "dim")
        x = 1
        for index, (_key, label) in enumerate(buttons or []):
            text = f" {label} "
            c.put(rows - 1, x, text, "sel" if index == selected else "b")
            x += len(text) + 2
        if modal:
            modal(c)
        self.screen.paint(c.grid)
        self.frame = c.text()

    # -- input ---------------------------------------------------------------

    def _key(self, wait: float = 0.1) -> str | None:
        key = self.screen.key(wait)
        if key == "ctrl-c":
            raise Quit
        return key

    def _scroll(self, key: str, height: int) -> None:
        page = max(height - 4, 1)
        moves = {
            "up": -1,
            "down": 1,
            "pgup": -page,
            "pgdn": page,
            " ": page,
        }
        if key in moves:
            self.scroll = max(0, self.scroll + moves[key])
        elif key == "home":
            self.scroll = 0
        elif key == "end":
            self.scroll = 10**9

    def _block(self, step: str, question: str, note: str) -> Callable[..., None]:
        def main(c: Canvas, y: int, x: int, height: int, width: int) -> None:
            if step:
                c.put(y, x, step, "accent")
                y += 1
            c.put(y, x, clip(question, width), "b")
            y += 2
            for line in render(note, width) if note else []:
                c.spans(y, x, line, width)
                y += 1

        return main

    def choose(
        self,
        step: str,
        question: str,
        options: list[str],
        default: int = 0,
        note: str = "",
    ) -> int:
        index = default
        while True:

            def main(
                c: Canvas, y: int, x: int, height: int, width: int, index: int = index
            ) -> None:
                self._block(step, question, "")(c, y, x, height, width)
                row = y + (3 if step else 2)
                for i, option in enumerate(options):
                    mark = "▸ " if i == index else "  "
                    c.put(
                        row + i,
                        x,
                        clip(mark + option, width),
                        "sel" if i == index else "",
                    )
                for j, line in enumerate(render(note, width) if note else []):
                    c.spans(row + len(options) + 1 + j, x, line, width)

            self._paint(main, hint="↑/↓ choose · Enter confirm · Ctrl-C quit")
            key = self._key()
            if key == "up":
                index = (index - 1) % len(options)
            elif key == "down":
                index = (index + 1) % len(options)
            elif key == "enter":
                return index
            elif key and key.isdigit() and 1 <= int(key) <= len(options):
                return int(key) - 1

    def confirm(
        self,
        step: str,
        question: str,
        note: str = "",
        yes: str = "Yes",
        no: str = "No",
        default: bool = True,
    ) -> bool:
        index = 0 if default else 1
        while True:
            self._paint(
                self._block(step, question, note),
                buttons=[("", yes), ("", no)],
                selected=index,
                hint="←/→ choose · Enter confirm · y / n · Ctrl-C quit",
            )
            key = self._key()
            if key in ("left", "right", "tab"):
                index = 1 - index
            elif key == "enter":
                return index == 0
            elif key == "y":
                return True
            elif key in ("n", "esc"):
                return False

    def ask(self, step: str, question: str, note: str = "") -> str | None:
        value = ""
        while True:

            def main(
                c: Canvas, y: int, x: int, height: int, width: int, value: str = value
            ) -> None:
                self._block(step, question, note)(c, y, x, height, width)
                row = y + (4 if step else 3) + len(render(note, width) if note else [])
                shown = value[-(width - 4) :]
                c.put(row, x, "› " + shown, "")
                c.put(row, x + 2 + len(shown), " ", "sel")

            self._paint(main, hint="Type · Enter send · Esc cancel")
            key = self._key()
            if key == "enter" and value.strip():
                return value.strip()
            if key == "esc":
                return None
            if key == "backspace":
                value = value[:-1]
            elif key and len(key) == 1:
                value += key

    def review(
        self, step: str, title: str, rows: list[tuple[str, str]], note: str
    ) -> bool:
        index = 0
        while True:

            def main(c: Canvas, y: int, x: int, height: int, width: int) -> None:
                c.put(y, x, step, "accent")
                c.put(y + 1, x, title, "b")
                row = y + 3
                for label, value in rows:
                    c.put(row, x, label, "dim")
                    for part in render(value, width - 14)[:3] or [[]]:
                        c.spans(row, x + 12, part, width - 12)
                        row += 1
                c.put(row + 1, x, clip(note, width), "dim")

            self._paint(
                main,
                buttons=[("", "Start session"), ("", "Cancel")],
                selected=index,
                hint="←/→ choose · Enter confirm · Ctrl-C quit",
            )
            key = self._key()
            if key in ("left", "right", "tab"):
                index = 1 - index
            elif key == "enter":
                return index == 0
            elif key == "esc":
                return False

    def message(self, title: str, text: str) -> None:
        self.confirm("", title, text, yes="OK", no="Close")

    # -- the agent turn ------------------------------------------------------

    turn_started = 0.0

    def run_turn(
        self,
        runner: Callable[..., Turn],
        runtime: Runtime,
        root: Any,
        prompt: str,
        session_id: str,
    ) -> Turn:
        self.status = "working"
        self.turn_started = self.now()
        self.set_text("The agent is working", "")
        updates: queue.Queue[tuple[str, Any]] = queue.Queue()
        cancel = threading.Event()

        def ask(request: Request) -> Decision:
            pending = Pending(request)
            updates.put(("permission", pending))
            while not pending.done.wait(0.2):
                if cancel.is_set():
                    return Decision(False, "The turn was stopped.")
            return pending.decision

        bridge = Bridge(ask)

        def work() -> None:
            try:
                turn = runner(
                    runtime,
                    root,
                    prompt,
                    session_id,
                    lambda event: updates.put(("event", event)),
                    bridge=bridge,
                    cancel=cancel,
                )
                updates.put(("done", turn))
            except BaseException as error:  # reported on the main thread
                updates.put(("error", error))

        thread = threading.Thread(target=work, daemon=True)
        thread.start()
        pending: Pending | None = None
        confirm_stop = False
        announced: Pending | None = None
        outcome: tuple[str, Any] | None = None
        live: list[str] = []
        try:
            while outcome is None:
                while True:
                    try:
                        kind, value = updates.get_nowait()
                    except queue.Empty:
                        break
                    if kind == "event":
                        self._on_event(value, live)
                    elif kind == "permission":
                        pending = self._remember(value)
                    else:
                        outcome = (kind, value)
                if outcome:
                    break
                modal = None
                buttons = None
                selected = 0
                if pending:
                    if pending is not announced:
                        announced = pending
                        self.notify(f"permission needed for {pending.request.tool}")
                    modal = self._permission_modal(runtime, pending.request)
                elif confirm_stop:
                    modal = self._stop_modal()
                self._paint(
                    self._working_main,
                    buttons=buttons,
                    selected=selected,
                    hint=(
                        "y allow once · s allow for the session · n deny · Esc deny"
                        if pending
                        else "↑/↓ PgUp/PgDn scroll · Esc stop the agent · Ctrl-C quit"
                    ),
                    modal=modal,
                )
                key = self._key(0.1)
                if pending:
                    answer = self._permission_key(key, pending)
                    if answer:
                        pending.done.set()
                        pending = None
                elif confirm_stop:
                    if key in ("y", "enter"):
                        cancel.set()
                        confirm_stop = False
                    elif key in ("n", "esc"):
                        confirm_stop = False
                elif key == "esc":
                    confirm_stop = True
                elif key:
                    self._scroll(key, 20)
        except Quit:
            cancel.set()
            raise
        finally:
            bridge.close()
        thread.join(2)
        kind, value = outcome
        if kind == "error":
            raise value
        return value  # type: ignore[no-any-return]

    def _working_main(self, c: Canvas, y: int, x: int, height: int, width: int) -> None:
        self._doc(c, y, x, height, width)

    def _on_event(self, event: Event, live: list[str]) -> None:
        if event.kind == "tool":
            self.tool_total += 1
            self.tools.append(
                (clean(event.tool) or "tool", " ".join(clean(event.text).split()))
            )
            self.tools = self.tools[-200:]
        elif event.kind == "message" and event.text.strip():
            live.append(event.text.strip())
            self.set_text("The agent is working", "\n\n".join(live))
            self.scroll = 10**9
        elif event.kind == "turn_end" and event.usage:
            self.tokens += event.usage.input_tokens + event.usage.output_tokens

    def _remember(self, pending: Pending) -> Pending | None:
        key = _permission_key(pending.request)
        if key in self._allowed:
            self.permissions["allowed for the session"] += 1
            self.tools.append(("allowed", pending.request.tool))
            pending.decision = Decision(True)
            pending.done.set()
            return None
        return pending

    def _permission_key(self, key: str | None, pending: Pending) -> bool:
        if key in ("y", "enter"):
            self.permissions["allowed once"] += 1
            pending.decision = Decision(True)
        elif key == "s":
            self.permissions["allowed for the session"] += 1
            self._allowed.add(_permission_key(pending.request))
            pending.decision = Decision(True)
        elif key in ("n", "esc"):
            self.permissions["denied"] += 1
            pending.decision = Decision(
                False, "The user denied this action in the Raddle terminal."
            )
        else:
            return False
        return True

    def _permission_modal(
        self, runtime: Runtime, request: Request
    ) -> Callable[[Canvas], None]:
        def modal(c: Canvas) -> None:
            width = min(c.cols - 6, 78)
            body = render(
                f"`{request.detail}`" if "\n" not in request.detail else request.detail,
                width - 6,
            )[:8]
            height = 9 + len(body)
            top, left = max((c.rows - height) // 2, 1), (c.cols - width) // 2
            for y in range(top, top + height):
                c.put(y, left, " " * width, "")
            c.put(top, left, "┌" + "─" * (width - 2) + "┐", "accent")
            for y in range(top + 1, top + height - 1):
                c.put(y, left, "│", "accent")
                c.put(y, left + width - 1, "│", "accent")
            c.put(top + height - 1, left, "└" + "─" * (width - 2) + "┘", "accent")
            c.put(
                top + 1,
                left + 2,
                clip(f"{runtime.label} asks to use {request.tool}", width - 4),
                "b",
            )
            for i, line in enumerate(body):
                c.spans(top + 3 + i, left + 3, line, width - 6)
            row = top + 4 + len(body)
            c.put(
                row,
                left + 2,
                "It is not on Raddle's allowlist. Nothing runs until you answer.",
                "dim",
                width - 4,
            )
            c.put(
                row + 2,
                left + 2,
                "[y] Allow once   [s] Allow for the session   [n] Deny",
                "key",
                width - 4,
            )

        return modal

    def _stop_modal(self) -> Callable[[Canvas], None]:
        def modal(c: Canvas) -> None:
            width, top, left = 44, max(c.rows // 2 - 2, 1), max((c.cols - 44) // 2, 0)
            for y in range(top, top + 5):
                c.put(y, left, " " * width, "")
            c.put(top, left, "┌" + "─" * (width - 2) + "┐", "warn")
            c.put(top + 4, left, "└" + "─" * (width - 2) + "┘", "warn")
            for y in range(top + 1, top + 4):
                c.put(y, left, "│", "warn")
                c.put(y, left + width - 1, "│", "warn")
            c.put(top + 1, left + 2, "Stop the agent for this turn?", "b")
            c.put(top + 3, left + 2, "[y] Stop   [n] Keep working", "key")

        return modal

    # -- the decision --------------------------------------------------------

    def notify(self, text: str) -> None:
        self.screen.notify(f"raddle: {text}")

    def decide(
        self, message: str, turn_number: int, final: bool = False
    ) -> tuple[str, str] | None:
        """Show the agent's report. Return ``(code, text)`` or None to finish."""
        self.status = "waiting"
        self.set_text(f"Agent report · turn {turn_number}", message or "(no message)")
        buttons = (
            [
                ("a", "Run another loop"),
                ("c", "Request changes"),
                ("d", "Decline"),
                ("f", "Wrap up"),
            ]
            if final
            else [
                ("a", "Approve and continue"),
                ("c", "Request changes"),
                ("d", "Decline"),
                ("f", "End session"),
            ]
        )
        self.notify("the campaign is finished" if final else "waiting for you")
        index = 0
        height = 20
        while True:

            def main(c: Canvas, y: int, x: int, h: int, width: int) -> None:
                nonlocal height
                height = h
                self._doc(c, y, x, h, width)

            self._paint(
                main,
                buttons=buttons,
                selected=index,
                hint="↑/↓ scroll · ←/→ choose · Enter confirm · a c d f",
            )
            key = self._key()
            if key in ("left", "tab"):
                index = (index - 1) % len(buttons)
            elif key == "right":
                index = (index + 1) % len(buttons)
            elif key:
                self._scroll(key, height)
            code = ""
            if key == "enter":
                code = buttons[index][0]
            elif key in ("a", "c", "d", "f"):
                code = key
            if code == "c":
                text = self.ask(
                    "",
                    "Your message to the agent",
                    "Ask a question or describe the change you want.",
                )
                if text:
                    return "c", text
            elif code == "f":
                if self.confirm(
                    "",
                    "End the session?",
                    "Raddle shows the summary next.",
                    yes="End session",
                    no="Keep going",
                    default=False,
                ):
                    return None
            elif code:
                return code, ""

    def summary(
        self,
        rows: list[tuple[str, str, str]],
        actions: list[tuple[str, str]] | None = None,
    ) -> str:
        """Show the final overview. Return the code of the chosen action."""
        self.status = "done"
        self.notify("the session is done")
        actions = actions or [("exit", "Exit")]
        index = 0
        while True:

            def main(c: Canvas, y: int, x: int, h: int, width: int) -> None:
                c.put(y, x, "Session summary", "h")
                row = y + 2
                room = max(width - 14, 10)
                for label, value, style in rows:
                    c.put(row, x, label, "dim")
                    for part in textwrap.wrap(value, room) or [""]:
                        if row >= y + h:
                            break
                        c.put(row, x + 14, part, style)
                        row += 1

            self._paint(
                main,
                buttons=actions,
                selected=index,
                hint="←/→ choose · Enter confirm · q exit",
            )
            key = self._key()
            if key in ("left", "tab"):
                index = (index - 1) % len(actions)
            elif key == "right":
                index = (index + 1) % len(actions)
            elif key == "enter":
                return actions[index][0]
            elif key in ("q", "esc"):
                return "exit"

    def close(self) -> None:
        self.screen.close()


def _permission_key(request: Request) -> str:
    if request.tool == "Bash":
        word = request.detail.split(None, 1)[0] if request.detail.strip() else ""
        return f"Bash:{word}"
    return request.tool
