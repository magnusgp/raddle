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
WORKING = "The agent is working"
APPROVAL = "The agent is waiting for your approval"
PHRASES = (
    "Outrunning the GIL",
    "Teaching the loops to share",
    "Making the cache earn its keep",
    "Hoisting work out of the hot loop",
    "Asking the profiler nicely",
    "Trading allocations for cycles",
)
PHRASE_SECONDS = 4.0  # how long one phrase stays on screen
MAX_REPLIES = 40
MAX_REPLY_CHARS = 30_000
MAX_CALLS = 200

_HIDDEN_WORDS = (
    r"(?:token|secret|passw(?:or)?d|api[_-]?key|auth|credential|private[_-]?key)"
)
_REDACT = (
    (
        re.compile(
            rf"(?i)(\b[a-z0-9_]*{_HIDDEN_WORDS}[a-z0-9_]*=)(?:\"[^\"]*\"|'[^']*'|\S+)"
        ),
        r"\1***",
    ),
    (re.compile(rf"(?i)(--?[a-z0-9-]*{_HIDDEN_WORDS}[a-z0-9-]*[= ])\S+"), r"\1***"),
    (re.compile(r"(?i)(authorization:\s*(?:bearer|basic)\s+)\S+"), r"\1***"),
    (re.compile(r"\b(?:sk|ghp|gho|ghs|xox[abp])[-_][A-Za-z0-9_-]{8,}"), "***"),
)


def redact(text: str) -> str:
    """Hide the value of anything that looks like a credential."""
    for pattern, replacement in _REDACT:
        text = pattern.sub(replacement, text)
    return text


@dataclass(frozen=True)
class Call:
    """One tool call. ``text`` is complete, cleaned and redacted."""

    tool: str
    text: str

    @property
    def line(self) -> str:
        return " ".join(self.text.split())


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
        with contextlib.suppress(curses.error):
            # clicks and the wheel; terminals without mouse support ignore this
            curses.mousemask(
                curses.BUTTON1_CLICKED
                | curses.BUTTON1_PRESSED
                | getattr(curses, "BUTTON4_PRESSED", 0)
                | getattr(curses, "BUTTON5_PRESSED", 0)
            )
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
            if value == curses.KEY_MOUSE:
                return self._mouse()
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

    def _mouse(self) -> str | None:
        try:
            _, x, y, _, state = curses.getmouse()
        except curses.error:
            return None
        if state & getattr(curses, "BUTTON4_PRESSED", 0):
            return "up"
        if state & getattr(curses, "BUTTON5_PRESSED", 0):
            return "down"
        return f"click:{x}:{y}"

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


def question_of(message: str) -> str:
    """The question that the agent asks at the end of its report."""
    for line in reversed([x for x in message.strip().splitlines() if x.strip()][-6:]):
        text = clean(line).strip().strip("*`>_ -")
        if text.endswith("?"):
            return text[:200]
    return "Choose how to continue."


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
        self,
        screen: Screen,
        version: str = "",
        now: Callable[[], float] = time.time,
        mono: Callable[[], float] = time.monotonic,
    ) -> None:
        self.screen = screen
        self.version = version
        self.now = now
        self.mono = mono
        self.agent_seconds = 0.0  # active agent work, summed over turns
        self.replies: list[tuple[int, str]] = []  # (turn, text), completed
        self.live = ""  # the reply that the agent is writing now
        self.reply_index = 0
        self.follow = True  # show the newest reply
        self.focus = "response"  # response | tools | buttons
        self.order = ["response", "tools"]  # what Tab visits, in order
        self.return_focus = "response"  # where Esc or Enter leaves the tool list
        self._wide = False
        self.calls: list[Call] = []
        self.call_index = 0
        self.call_follow = True
        self.call_open: int | None = None
        self.call_scroll = 0
        self._tool_rows: dict[int, tuple[int, int, int]] = {}  # y: (x0, x1, call)
        self._region = 20
        self.agent = ""
        self.status = "setup"
        self.started = now()
        self.turns = 0
        self.auto = False
        self.loops = 0
        self.model = ""
        self.effort = ""
        self.tool_mode = ""  # what the agent may do without asking
        self.advisor = ""
        self.queue = ""  # for example "workload 2 of 3"
        self.session_name = ""
        self.approving = False  # a permission question is open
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
        def entry(label: str, value: str) -> tuple[str, str]:
            return f"{label:<11}{value}", ""

        rows = [
            ("SESSION", "dim"),
            *([entry("Name", self.session_name)] if self.session_name else []),
            entry("Agent", self.agent),
            entry("Turn", str(self.turns)),
            entry("Agent time", clock(self.agent_seconds)),
            entry("Model", self.model or "default"),
            entry("Effort", self.effort or "default"),
            *([entry("Advisor", self.advisor)] if self.advisor else []),
            entry("Workflow", "full auto" if self.auto else "you approve"),
            entry("Tools", self.tool_mode or "default"),
            *([entry("Queue", self.queue)] if self.queue else []),
            entry("Tokens", f"{self.tokens:,}"),
            entry("Calls", str(self.tool_total)),
            ("", ""),
        ]
        y = top
        for text, attr in rows:
            c.put(y, 1, clip(text, SIDEBAR - 3), attr)
            y += 1
        focused = self.focus == "tools"
        head = f"{'▸ ' if focused else ''}TOOL CALLS · {len(self.calls)}"
        c.put(y, 1, clip(head, SIDEBAR - 3), "h" if focused else "dim")
        y += 1
        room = bottom - y
        if room > 0 and self.calls:
            index = max(0, min(self.call_index, len(self.calls) - 1))
            first = max(0, min(index - room // 2, len(self.calls) - room))
            for number in range(first, min(first + room, len(self.calls))):
                call = self.calls[number]
                sign = "▾" if number == self.call_open else "▸"
                text = f"{sign} {call.tool[:7]:<7} {call.line}"
                chosen = focused and number == index
                c.put(y, 1, clip(text, SIDEBAR - 3), "sel" if chosen else "")
                self._tool_rows[y] = (0, SIDEBAR - 1, number)
                y += 1
        elif room > 0:
            c.put(y, 1, "None yet.", "dim")
        for row in range(top, bottom):
            c.put(row, SIDEBAR, "│", "dim")

    def _title(self) -> str:
        """The pane title. Dots move only while the agent itself is working."""
        if self.status == "working" and self.title == WORKING:
            if self.approving:
                return APPROVAL
            return WORKING + "." * (1 + int(self.now() * 2) % 3)
        return self.title

    def _doc(self, c: Canvas, y: int, x: int, height: int, width: int) -> None:
        c.put(y, x, clip(self._title(), width), "h")
        self._body(c, y + 2, x, height - 2, width)

    def _body(self, c: Canvas, y: int, x: int, view: int, width: int) -> None:
        """The text of the pane, with a scroll bar, from row ``y``."""
        lines = self._lines(width - 3)
        self.scroll = max(0, min(self.scroll, max(len(lines) - view, 0)))
        for i, line in enumerate(lines[self.scroll : self.scroll + view]):
            c.spans(y + i, x, line, width - 2)
        if len(lines) > view:
            track = view
            thumb = max(1, track * view // len(lines))
            span = max(len(lines) - view, 1)
            at = (track - thumb) * self.scroll // span
            for i in range(track):
                on = at <= i < at + thumb
                c.put(
                    y + i,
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
        prompt: str = "",
    ) -> None:
        cols, rows = self.screen.size()
        c = Canvas(cols, rows)
        self._tool_rows = {}
        if cols < 60 or rows < 14:
            c.put(0, 0, "Make the terminal at least 60 columns by 14 rows.")
            self.screen.paint(c.grid)
            self.frame = c.text()
            return
        self._bar(c)
        body_top, body_end = 1, rows - 3 - (1 if prompt else 0)
        side = cols >= 100
        self._wide = side
        left = SIDEBAR + 2 if side else 1
        if side:
            self._sidebar(c, body_top, body_end)
        elif body_end - body_top - 1 < 15 and self.status == "working":
            # too short for the tool list: show the last two calls, read only
            for i, (tool, detail) in enumerate(self.tools[-2:]):
                c.put(body_top + i, 1, clip(f"▸ {tool}  {detail}", cols - 2), "dim")
            body_top += 3
        main(c, body_top + 1, left, body_end - body_top - 1, cols - left - 1)
        c.put(rows - 3, 0, "─" * cols, "dim")
        if prompt:
            c.put(rows - 4, 1, clip("▸ " + prompt, cols - 2), "b")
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
                pad = max((len(label) for label, _ in rows), default=0) + 2
                for label, value in rows:
                    c.put(row, x, label, "dim")
                    for part in render(value, width - pad - 2)[:3] or [[]]:
                        c.spans(row, x + pad, part, width - pad)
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
        self.order = ["response", "tools"]
        self.turn_started = self.now()
        self.set_text(WORKING, "")
        self.live = ""
        self.focus = "response"
        self.call_open = None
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
        last_tick = self.mono()
        paused = False  # the last interval went to waiting for the user
        try:
            while outcome is None:
                tick = self.mono()
                if not paused:
                    self.agent_seconds += max(tick - last_tick, 0.0)
                last_tick = tick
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
                self.approving = pending is not None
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
                        else self._focus_hint("Esc stop the agent")
                    ),
                    modal=modal,
                )
                paused = pending is not None or confirm_stop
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
                elif key == "esc" and not self._close_detail():
                    confirm_stop = True
                elif key:
                    self._pane_key(key)
        except Quit:
            cancel.set()
            raise
        finally:
            self.approving = False
            self.status = "waiting"  # the animation stops here, also on errors
            bridge.close()
        thread.join(2)
        kind, value = outcome
        if kind == "error":
            raise value
        return value  # type: ignore[no-any-return]

    def _working_main(self, c: Canvas, y: int, x: int, height: int, width: int) -> None:
        c.put(y, x, clip(self._title(), width), "h")
        if self.status == "working" and not self.approving:
            c.put(y + 1, x, clip(self.phrase() + "…", width), "dim")
        self._panes(c, y + 2, x, height - 2, width)

    def _on_event(self, event: Event, live: list[str]) -> None:
        if event.kind == "tool":
            self.tool_total += 1
            call = Call(
                clean(event.tool) or "tool", redact(clean(event.text).strip("\n"))
            )
            self.tools.append((call.tool, call.line))
            self.tools = self.tools[-MAX_CALLS:]
            self.calls.append(call)
            self.calls = self.calls[-MAX_CALLS:]
            if self.call_follow:
                self.call_index = len(self.calls) - 1
            elif self.call_index > 0 and len(self.calls) == MAX_CALLS:
                self.call_index -= 1  # the list slid; keep the same call selected
        elif event.kind == "message" and event.text.strip():
            live.append(event.text.strip())
            self.live = clean("\n\n".join(live))[:MAX_REPLY_CHARS]
            if self.follow:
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

    # -- replies and tool calls ----------------------------------------------

    def phrase(self) -> str:
        """A short line for the wait. It changes every few seconds."""
        slot = int(self.now() // PHRASE_SECONDS)
        return PHRASES[(slot + self.turns) % len(PHRASES)]

    def add_reply(self, turn: int, text: str) -> None:
        """Keep a completed reply. The same reply is never kept twice."""
        text = clean(text)[:MAX_REPLY_CHARS]
        if not self.replies or self.replies[-1] != (turn, text):
            self.replies.append((turn, text))
            if len(self.replies) > MAX_REPLIES:
                del self.replies[0]
                self.reply_index = max(self.reply_index - 1, 0)
        self.live = ""

    def _entries(self) -> list[tuple[str, int, str]]:
        items = [("done", turn, text) for turn, text in self.replies]
        if self.live and self.status == "working":
            items.append(("live", self.turns + 1, self.live))
        return items

    def _selected(self, count: int) -> int:
        if not count:
            return -1
        return count - 1 if self.follow else max(0, min(self.reply_index, count - 1))

    def browse(self, step: int) -> None:
        """Move through the replies. Reaching the newest one follows it again."""
        count = len(self._entries())
        if not count:
            return
        index = max(0, min(self._selected(count) + step, count - 1))
        self.follow = index == count - 1
        self.reply_index = index
        self.scroll = 0

    def _responses(self, c: Canvas, y: int, x: int, height: int, width: int) -> None:
        entries = self._entries()
        index = self._selected(len(entries))
        mark = "▸ " if self.focus == "response" else "  "
        if index < 0:
            c.put(y, x, clip(mark + "Latest response", width), "h")
            c.put(y + 2, x, "Nothing yet.", "dim")
            return
        kind, turn, text = entries[index]
        place = f"{index + 1} of {len(entries)}"
        if kind == "live":
            head = f"Latest response · {place} · in progress"
        elif self.status == "working":
            head = f"Latest response · {place} · turn {turn}"
        elif index == len(entries) - 1:
            head = f"Agent report · turn {turn} · {place}"
        else:
            head = f"Earlier reply · turn {turn} · {place} · n shows the newest"
        c.put(y, x, clip(mark + head, width), "h")
        if text != self.text:
            self.text, self._cache = text, (0, [])
        self._body(c, y + 2, x, height - 2, width)

    def _panes(self, c: Canvas, y: int, x: int, height: int, width: int) -> None:
        """The response pane and, below it, the list of tool calls."""
        rows = 0 if height < 12 or self._wide else (3 if height < 20 else 5)
        strip = rows + 1 if rows else 0
        region = height - strip
        self._region = max(region - 2, 1)
        if not strip and not self._wide:
            self.call_open = None
        if self.call_open is not None and self.call_open < len(self.calls):
            self._detail(c, y, x, region, width)
        else:
            self.call_open = None
            self._responses(c, y, x, region, width)
        if strip:
            self._strip(c, y + region, x, rows, width)

    def _strip(self, c: Canvas, y: int, x: int, rows: int, width: int) -> None:
        focused = self.focus == "tools"
        note = " · ↑/↓ select · Enter expand" if focused else ""
        c.put(
            y,
            x,
            clip(
                f"{'▸ ' if focused else '  '}Tool calls · {len(self.calls)}{note}",
                width,
            ),
            "h" if focused else "dim",
        )
        if not self.calls:
            c.put(y + 1, x, "No tool calls yet.", "dim")
            return
        index = max(0, min(self.call_index, len(self.calls) - 1))
        first = max(0, min(index - rows // 2, len(self.calls) - rows))
        for row, number in enumerate(range(first, min(first + rows, len(self.calls)))):
            call = self.calls[number]
            sign = "▾" if number == self.call_open else "▸"
            text = f"{sign} {number + 1:>3} {call.tool:<8} {call.line}"
            chosen = number == index and focused
            c.put(y + 1 + row, x, clip(text, width), "sel" if chosen else "")
            self._tool_rows[y + 1 + row] = (x, x + width, number)

    def _detail(self, c: Canvas, y: int, x: int, height: int, width: int) -> None:
        assert self.call_open is not None  # nosec B101 # checked by the caller
        call = self.calls[self.call_open]
        c.put(
            y,
            x,
            clip(
                f"▸ Tool call {self.call_open + 1} of {len(self.calls)} · {call.tool}"
                " · Enter or Esc closes · ←/→ other call",
                width,
            ),
            "h",
        )
        wrapped: list[str] = []
        for line in call.text.split("\n") or [""]:
            wrapped += textwrap.wrap(
                line,
                max(width - 3, 10),
                drop_whitespace=False,
                replace_whitespace=False,
                break_on_hyphens=False,
            ) or [""]
        view = max(height - 2, 1)
        self.call_scroll = max(0, min(self.call_scroll, max(len(wrapped) - view, 0)))
        for i, line in enumerate(wrapped[self.call_scroll : self.call_scroll + view]):
            c.put(y + 2 + i, x, line, "", width - 2)
        if len(wrapped) > view:
            thumb = max(1, view * view // len(wrapped))
            at = (view - thumb) * self.call_scroll // max(len(wrapped) - view, 1)
            for i in range(view):
                on = at <= i < at + thumb
                c.put(
                    y + 2 + i,
                    x + width - 1,
                    "┃" if on else "│",
                    "accent" if on else "dim",
                )

    def _open_call(self, number: int) -> None:
        """Expand one call. Any other expanded call closes."""
        self.call_index = number
        self.call_follow = number == len(self.calls) - 1
        self.call_open = None if self.call_open == number else number
        self.call_scroll = 0

    FOCUS_NAMES = {
        "buttons": "the buttons",
        "response": "the replies",
        "tools": "the tool calls",
    }
    FOCUS_KEYS = {
        "buttons": "←/→ choose · Enter confirm",
        "response": "←/→ replies · n newest · ↑/↓ scroll",
        "tools": "↑/↓ select · Enter open or close · Esc back",
    }

    def _focus_hint(self, extra: str) -> str:
        """Name the focus and where Tab goes. The keys follow from the focus."""
        keys = self.FOCUS_KEYS.get(self.focus, "")
        if self.focus == "response" and self._entries() == []:
            keys = "↑/↓ scroll"
        nxt = self.FOCUS_NAMES[self.next_focus()]
        return f"Focus: {self.FOCUS_NAMES[self.focus]} · Tab → {nxt} · {keys} · {extra}"

    def _enter_tools(self) -> None:
        if self.focus != "tools":
            self.return_focus = self.focus
        self.focus = "tools"

    def _close_detail(self) -> bool:
        """Esc: close the open call or leave the tool list. False if neither.

        Focus goes back to where it was before the tool list took it.
        """
        if self.call_open is not None:
            self.call_open = None
            if self.focus == "tools":
                self.focus = self.return_focus
            return True
        if self.focus == "tools":
            self.focus = self.return_focus
            return True
        return False

    def next_focus(self) -> str:
        """Where Tab goes next."""
        order = self.order
        return (
            order[(order.index(self.focus) + 1) % len(order)]
            if (self.focus in order)
            else order[0]
        )

    def _tab(self) -> None:
        if self.focus == "tools":
            self.call_open = None  # leave with or without a detail open
        target = self.next_focus()
        if target == "tools":
            self._enter_tools()
        else:
            self.focus = target

    def _click(self, key: str) -> bool:
        try:
            _, column, row = key.split(":")
            hit = self._tool_rows.get(int(row))
            x = int(column)
        except ValueError:
            return False
        if hit is None or not hit[0] <= x < hit[1]:
            return False
        self._enter_tools()
        if self.call_open == hit[2]:
            self._close_detail()
        else:
            self.call_open = None
            self._open_call(hit[2])
        return True

    def _pane_key(self, key: str | None) -> bool:
        """Keys for the response pane and the tool list. True when handled."""
        if key is None:
            return False
        if key.startswith("click:"):
            return self._click(key)
        if key == "tab":
            self._tab()
            return True
        if self.focus == "tools":
            return self._tools_key(key)
        if self.focus == "response":
            if key == "left":
                self.browse(-1)
            elif key == "right":
                self.browse(1)
            elif key == "n":
                self.follow, self.scroll = True, 0
            else:
                self._scroll(key, self._region + 4)
                return key in ("up", "down", "pgup", "pgdn", " ", "home", "end")
            return True
        return False

    def _tools_key(self, key: str) -> bool:
        count = len(self.calls)
        if not count:
            return key == "esc" and self._close_detail()
        if self.call_open is not None and key in ("up", "down", "pgup", "pgdn", " "):
            step = {"up": -1, "down": 1, "pgup": -self._region, "pgdn": self._region}
            self.call_scroll = max(0, self.call_scroll + step.get(key, self._region))
        elif key in ("left", "right") and self.call_open is not None:
            number = max(
                0, min(self.call_index + (1 if key == "right" else -1), count - 1)
            )
            self.call_open = None
            self._open_call(number)
        elif key in ("up", "down"):
            self.call_index = max(
                0, min(self.call_index + (1 if key == "down" else -1), count - 1)
            )
            self.call_follow = self.call_index == count - 1
        elif key == "home":
            self.call_index, self.call_follow = 0, count == 1
        elif key == "end":
            self.call_index, self.call_follow = count - 1, True
        elif key == "enter":
            number = max(0, min(self.call_index, count - 1))
            if self.call_open == number:
                self._close_detail()
            else:
                self._open_call(number)
        elif key == "esc":
            return self._close_detail()
        else:
            return False
        return True

    # -- the decision --------------------------------------------------------

    def notify(self, text: str) -> None:
        self.screen.notify(f"raddle: {text}")

    def decide(
        self,
        message: str,
        turn_number: int,
        final: bool = False,
        remaining: int = 0,
    ) -> tuple[str, str] | None:
        """Show the agent's report. Return ``(code, text)`` or None to finish."""
        self.status = "waiting"
        self.add_reply(turn_number, message or "(no message)")
        self.follow, self.scroll = True, 0
        self.focus, self.call_open = "buttons", None
        self.order = ["buttons", "response", "tools"]
        buttons = (
            [
                ("a", "Run another loop"),
                ("c", "Request changes"),
                ("d", "Decline"),
                ("f", "Next workload" if remaining else "Wrap up"),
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
        pinned = question_of(message)
        while True:

            def main(c: Canvas, y: int, x: int, h: int, width: int) -> None:
                nonlocal height
                height = h
                self._panes(c, y, x, h, width)

            self._paint(
                main,
                buttons=buttons,
                selected=index if self.focus == "buttons" else -1,
                hint=self._focus_hint("a c d f answer"),
                prompt=pinned,
            )
            key = self._key()
            if key == "tab":
                self._tab()
                continue
            pane = key is not None and (
                key.startswith("click:") or self.focus != "buttons"
            )
            if pane and self._pane_key(key):
                continue
            if key == "left" and self.focus == "buttons":
                index = (index - 1) % len(buttons)
            elif key == "right" and self.focus == "buttons":
                index = (index + 1) % len(buttons)
            elif key and self.focus == "buttons":
                self._scroll(key, height)
            code = ""
            if key == "enter" and self.focus == "buttons":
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
                if final and remaining:
                    return "f", ""
                if self.confirm(
                    "",
                    "End the session?",
                    "Raddle shows the summary next."
                    + (
                        f" {remaining} queued workload(s) will be marked skipped."
                        if remaining
                        else ""
                    ),
                    yes="End session",
                    no="Keep going",
                    default=False,
                ):
                    return None
            elif code:
                return code, ""

    def multi_choose(
        self,
        step: str,
        question: str,
        options: list[tuple[str, list[str]]],
        selected: set[int],
        note: str = "",
    ) -> list[int] | None:
        """Pick one or more options. Return their indexes in list order."""
        chosen = set(selected)
        cursor = 0
        while True:

            def main(
                c: Canvas,
                y: int,
                x: int,
                height: int,
                width: int,
                cursor: int = cursor,
                chosen: set[int] = chosen,
            ) -> None:
                self._block(step, question, "")(c, y, x, height, width)
                top = y + (3 if step else 2)
                lines: list[tuple[str, str]] = []
                starts: list[int] = []
                for i, (title, details) in enumerate(options):
                    starts.append(len(lines))
                    mark = "[x]" if i in chosen else "[ ]"
                    lines.append(
                        (
                            f"{'▸' if i == cursor else ' '} {mark} {i + 1}. {title}",
                            "sel" if i == cursor else "b",
                        )
                    )
                    for part in details:
                        for wrapped in textwrap.wrap(part, max(width - 8, 20))[:3]:
                            lines.append((f"        {wrapped}", "dim"))
                room = max(height - (top - y) - 2, 3)
                first = 0
                if starts[cursor] + 1 > room:
                    first = starts[cursor]
                for row, (text, attr) in enumerate(lines[first : first + room]):
                    c.put(top + row, x, clip(text, width), attr)
                if note:
                    c.put(
                        top + min(len(lines) - first, room) + 1,
                        x,
                        clip(note, width),
                        "dim",
                    )

            self._paint(
                main,
                hint="↑/↓ move · Space select · a all · Enter run · Esc cancel",
            )
            key = self._key()
            if key == "up":
                cursor = (cursor - 1) % len(options)
            elif key == "down":
                cursor = (cursor + 1) % len(options)
            elif key == " ":
                chosen ^= {cursor}
            elif key == "a":
                chosen = (
                    set(range(len(options))) if len(chosen) < len(options) else set()
                )
            elif key == "enter" and chosen:
                return sorted(chosen)
            elif key == "esc":
                return None

    def page(
        self,
        title: str,
        text: str,
        actions: list[tuple[str, str]] | None = None,
    ) -> str:
        """Show scrollable Markdown. Return the code of the chosen action."""
        actions = actions or [("exit", "Back")]
        self.status = "done"
        self.set_text(title, text)
        index = 0
        height = 20
        while True:

            def main(c: Canvas, y: int, x: int, h: int, width: int) -> None:
                nonlocal height
                height = h
                self._doc(c, y, x, h, width)

            self._paint(
                main,
                buttons=actions,
                selected=index,
                hint="↑/↓ PgUp/PgDn scroll · ←/→ choose · Enter confirm · q back",
            )
            key = self._key()
            if key in ("left", "tab"):
                index = (index - 1) % len(actions)
            elif key == "right":
                index = (index + 1) % len(actions)
            elif key == "enter":
                return actions[index][0]
            elif key in ("q", "esc"):
                return actions[0][0]
            elif key:
                self._scroll(key, height)

    def summary(
        self,
        rows: list[tuple[str, str, str]],
        actions: list[tuple[str, str]] | None = None,
        title: str = "Session summary",
    ) -> str:
        """Show the final overview. Return the code of the chosen action."""
        self.status = "done"
        self.notify("the session is done")
        actions = actions or [("exit", "Exit")]
        index = 0
        while True:

            def main(c: Canvas, y: int, x: int, h: int, width: int) -> None:
                c.put(y, x, title, "h")
                row = y + 2
                pad = min(max((len(label) for label, _, _ in rows), default=0), 18) + 2
                room = max(width - pad, 10)
                for label, value, style in rows:
                    c.put(row, x, label, "dim")
                    for part in textwrap.wrap(value, room) or [""]:
                        if row >= y + h:
                            break
                        c.put(row, x + pad, part, style)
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
