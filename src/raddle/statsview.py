"""Interactive results by workload, for a terminal.

``view(ui, root, open_session)`` blocks until the user leaves. It reads the
same groups as ``raddle stats`` and paints through the session terminal. It
never starts an agent. Call it only when ``interactive()`` is true, and print
``stats.text(root)`` otherwise::

    if statsview.interactive():
        with the_terminal() as ui:
            statsview.view(ui, root, open_session)
    else:
        print(stats.text(root), end="")

``open_session`` gets the saved session of the run that the user picks. It is
optional. Without it, Enter on a run does nothing.
"""

from __future__ import annotations

import re
import sys
import textwrap
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from raddle import stats
from raddle.results import AGENT, FAILED, Result
from raddle.sessions import Saved
from raddle.stats import Group, Measurement
from raddle.ui import Canvas, Terminal, clip

_UNITS = {
    "ns": 1e-9,
    "us": 1e-6,
    "µs": 1e-6,
    "μs": 1e-6,
    "ms": 1e-3,
    "s": 1.0,
    "sec": 1.0,
    "min": 60.0,
    "h": 3600.0,
}
_TIME = re.compile(r"^\s*(\d+(?:[.,]\d+)?)\s*([^\d\s]+)\s*$")
_EIGHTHS = " ▏▎▍▌▋▊▉█"
_STEPS = "▁▂▃▄▅▆▇█"
WIDE = 80
EMPTY = "No saved results yet. Run `raddle start` to measure a workload."

Line = tuple[str, str, int]  # text, style, run index (-1 for none)


def interactive() -> bool:
    """True when both input and output are a terminal."""
    return sys.stdin.isatty() and sys.stdout.isatty()


def seconds(text: str) -> float | None:
    """Seconds for a time like ``0.237 s``, ``64.4 µs`` or ``2.5 min``."""
    found = _TIME.match(text or "")
    if not found:
        return None
    unit = _UNITS.get(found.group(2).lower())
    if unit is None:
        return None
    value = float(found.group(1).replace(",", ".")) * unit
    return value if value > 0 else None


def speedup_of(result: Result) -> float | None:
    """The speedup to show. None when there is no candidate or the check failed."""
    if result.state == FAILED or not result.candidate:
        return None
    if result.speedup is not None and result.speedup > 0:
        return result.speedup
    before, after = seconds(result.baseline), seconds(result.candidate)
    return before / after if before and after else None


def comparable(result: Result) -> bool:
    return (
        result.state != FAILED
        and seconds(result.baseline) is not None
        and seconds(result.candidate) is not None
    )


def say_speedup(value: float) -> str:
    return f"{value:.2f}× faster" if value >= 1 else f"{value:.2f}× (slower)"


def bar(value: float, top: float, width: int) -> str:
    """A bar of block characters, ``top`` filling ``width`` cells."""
    eighths = max(1, round(width * 8 * min(value / top, 1.0)))
    full, part = divmod(eighths, 8)
    return "█" * full + (_EIGHTHS[part] if part else "")


def plot(values: list[float]) -> str:
    low, high = min(values), max(values)
    if high - low < 1e-12:
        return _STEPS[3] * len(values)
    return "".join(
        _STEPS[round((v - low) / (high - low) * (len(_STEPS) - 1))] for v in values
    )


def _day(when: float) -> str:
    return datetime.fromtimestamp(when).strftime("%Y-%m-%d")


def _wrap(text: str, width: int, indent: str = "", first: str = "") -> list[str]:
    lines = textwrap.wrap(
        text,
        max(width, 10),
        initial_indent=first or indent,
        subsequent_indent=indent,
        break_long_words=True,
    )
    return lines or [first or indent]


def _tag(group: Group, groups: list[Group]) -> str:
    same = [g for g in groups if g.workload == group.workload]
    return f" · inputs {group.inputs}" if len(same) > 1 and group.inputs else ""


def _full(group: Group) -> str:
    """The workload name as the run recorded it. The group key is a short slug."""
    return group.items[0].result.name or group.workload


def _name(group: Group, groups: list[Group]) -> str:
    return _full(group) + _tag(group, groups)


def _after(m: Measurement) -> str:
    return m.result.candidate


def _table(group: Group, width: int, cursor: int) -> list[Line]:
    items = group.items
    agent = any(m.result.source == AGENT for m in items)

    def cells(m: Measurement) -> list[str]:
        r = m.result
        speed = speedup_of(r)
        mark = "*" if r.source == AGENT else ""
        return [
            _day(m.when),
            r.baseline,
            r.candidate + (mark if r.candidate else ""),
            (f"{speed:.2f}×{mark}" if speed is not None else ""),
            r.adoption if r.adoption != "unknown" else "",
        ]

    rows = [cells(m) for m in items]
    heads = ["Date", "Before", "After", "Speedup", "Adoption"]
    widths = [max(len(h), *(len(r[i]) for r in rows)) for i, h in enumerate(heads)]
    used = 2 + sum(widths[:4]) + 2 * 3
    show_adoption = used + 2 + widths[4] <= width
    if show_adoption:
        used += 2 + widths[4]
    room = width - used - 2
    session = room >= 8
    cols = 5 if show_adoption else 4
    out: list[Line] = []

    def join(parts: list[str], name: str) -> str:
        text = "  ".join(p.ljust(widths[i]) for i, p in enumerate(parts[:cols]))
        return text + (f"  {clip(name, room)}" if session else "")

    out.append(("  " + join(heads, "Session"), "dim", -1))
    for i, (m, row) in enumerate(zip(items, rows, strict=True)):
        mark = "▸ " if i == cursor else "  "
        out.append(
            (mark + join(row, m.session).rstrip(), "sel" if i == cursor else "", i)
        )
    if agent:
        out.append(("  * agent-reported", "dim", -1))
    return out


def _block(m: Measurement, index: int, width: int, cursor: int) -> list[Line]:
    r = m.result
    out: list[Line] = []
    mark = "▸ " if index == cursor else "  "
    out.append(
        (clip(f"{mark}{_day(m.when)} · {m.session}", width), "b", index),
    )
    tag = " (agent-reported)" if r.source == AGENT else ""
    pad = "    "
    speed = speedup_of(r)
    if r.state == FAILED:
        out.append((f"{pad}Check failed. The result does not count.", "bad", index))
        if r.baseline:
            out.append((f"{pad}Baseline {r.baseline}{tag}", "", index))
        if r.candidate:
            out.append((f"{pad}Candidate {r.candidate}, not valid", "dim", index))
    elif not r.candidate:
        base = f"Baseline {r.baseline}{tag}. " if r.baseline else ""
        out.append((f"{pad}{base}No candidate measured.", "warn", index))
    elif comparable(r):
        before, after = seconds(r.baseline) or 1.0, seconds(r.candidate) or 1.0
        verdict = f"{say_speedup(speed)}{tag}" if speed is not None else tag.strip()
        if width >= WIDE:
            top = max(before, after)
            span = max(10, min(40, width - 8 - 14))
            out.append(
                (
                    f"{pad}before {bar(before, top, span):<{span}} {r.baseline}",
                    "",
                    index,
                )
            )
            out.append(
                (
                    f"{pad}after  {bar(after, top, span):<{span}} {r.candidate}",
                    "good" if speed and speed >= 1 else "warn",
                    index,
                )
            )
            if verdict:
                out.append((f"{pad}{verdict}", "b", index))
        else:
            line = f"before {r.baseline} → after {r.candidate}"
            line += f", {verdict}" if verdict else ""
            out += [(t, "", index) for t in _wrap(line, width, pad)]
    else:
        line = f"before {r.baseline or '–'} → after {r.candidate} (no bar)"
        out += [(t, "", index) for t in _wrap(line + tag, width, pad)]
    if r.checks:
        out += [(t, "", index) for t in _wrap(f"Checks: {r.checks}", width, pad)]
    if r.note:
        out += [(t, "dim", index) for t in _wrap(f"Note: {r.note}", width, pad)]
    source = "agent-reported" if r.source == AGENT else "benchmark record"
    out.append((f"{pad}Evidence: {source}", "dim", index))
    return out


def detail_lines(
    group: Group, groups: list[Group], width: int, cursor: int
) -> list[Line]:
    out: list[Line] = []
    out += [(t, "b", -1) for t in _wrap(_name(group, groups), width)]
    scope = group.scope or "not recorded"
    out.append((f"Timing scope: {scope}", "", -1))
    if group.case:
        out += [
            (t, "dim", -1)
            for t in _wrap(
                f"Inputs {group.inputs}: {group.case}", width, "  ", "Inputs "
            )
        ]
    else:
        out.append(("Inputs: not recorded", "", -1))
    refs = sorted({m.result.reference for m in group.items if m.result.reference})
    for ref in refs:
        out += [(t, "dim", -1) for t in _wrap(f"Reference: {ref}", width, "  ")]
    out.append(("", "", -1))
    spots = [
        s for m in reversed(group.items) if (s := speedup_of(m.result)) is not None
    ]
    if len(spots) >= 2:
        first = _day(group.items[-1].when)
        last = _day(group.items[0].when)
        out.append((f"Speedup over time  {plot(spots)}", "accent", -1))
        out.append((f"  {first} to {last}, oldest first. Not combined.", "dim", -1))
        out.append(("", "", -1))
    out.append(("Runs", "h", -1))
    out += _table(group, width, cursor)
    out.append(("", "", -1))
    for i, m in enumerate(group.items):
        out += _block(m, i, width, cursor)
        out.append(("", "", -1))
    return out


class StatsView:
    def __init__(
        self,
        ui: Terminal,
        root: Path,
        open_session: Callable[[Saved], None] | None = None,
    ) -> None:
        self.ui = ui
        self.root = root
        self.open_session = open_session
        self.groups = stats.collect(root)
        self.query = ""
        self.current = 0
        self.scroll = 0
        self._height = 10
        self._follow = False

    # -- picker --------------------------------------------------------------

    def _visible(self) -> list[int]:
        needle = self.query.lower()
        return [
            i
            for i, g in enumerate(self.groups)
            if needle in g.workload.lower() or needle in _full(g).lower()
        ]

    def _picker_row(self, i: int, width: int, on: bool) -> str:
        g = self.groups[i]
        runs = f"{len(g.items)} run" + ("" if len(g.items) == 1 else "s")
        speed = speedup_of(g.items[0].result)
        tail = f"  {runs:<7} {f'{speed:.2f}×' if speed is not None else '':>7}"
        scope = g.scope or "scope not recorded"
        scope_w = min(len(scope), max(width // 4, 12))
        name_w = max(width - len(tail) - scope_w - 6, 12)
        name = clip(_name(g, self.groups), name_w)
        mark = "▸ " if on else "  "
        scope = clip(scope, scope_w)
        return f"{mark}{name:<{name_w}}  {scope:<{scope_w}}{tail}"

    def picker(self) -> None:
        ui = self.ui
        while True:
            shown = self._visible()
            if shown and self.current not in shown:
                self.current = shown[0]

            def main(
                c: Canvas,
                y: int,
                x: int,
                height: int,
                width: int,
                shown: list[int] = shown,
            ) -> None:
                c.put(y, x, "Results by workload", "b")
                c.put(
                    y + 1, x, "Saved on this computer. Runs are never combined.", "dim"
                )
                if not shown:
                    c.put(y + 3, x, clip(f"No workload matches “{self.query}”.", width))
                    return
                room = max(height - 3, 1)
                at = shown.index(self.current)
                top = max(0, min(at - room // 2, len(shown) - room))
                for row, i in enumerate(shown[top : top + room]):
                    on = i == self.current
                    text = self._picker_row(i, width, on)
                    c.put(y + 3 + row, x, text, "sel" if on else "", width)
                    if on:
                        c.fill(y + 3 + row, x, width, "sel")

            ui._paint(
                main,
                buttons=[("back", "Back")],
                hint="Type to search · ↑/↓ select · Enter details · Esc back",
                prompt=f"Search: {self.query}_",
            )
            key = ui._key()
            if key == "esc":
                if self.query:
                    self.query = ""
                else:
                    return
            elif key == "backspace":
                self.query = self.query[:-1]
            elif key in ("up", "down") and shown:
                at = shown.index(self.current)
                at = max(0, at - 1) if key == "up" else min(len(shown) - 1, at + 1)
                self.current = shown[at]
            elif key == "enter" and shown:
                self.detail(self.current)
            elif key and len(key) == 1 and key.isprintable():
                self.query += key

    # -- detail --------------------------------------------------------------

    def detail(self, index: int) -> None:
        ui = self.ui
        group = self.groups[index]
        cursor = 0
        self.scroll = 0
        self._follow = False
        enter = "Enter open session summary · " if self.open_session else ""
        while True:

            def main(
                c: Canvas,
                y: int,
                x: int,
                height: int,
                width: int,
                at: int = cursor,
            ) -> None:
                lines = detail_lines(group, self.groups, width, at)
                self._height = height
                limit = max(len(lines) - height, 0)
                if self._follow:
                    row = next((n for n, ln in enumerate(lines) if ln[2] == at), 0)
                    self.scroll = min(max(self.scroll, row - height + 1), row)
                    self._follow = False
                self.scroll = max(0, min(self.scroll, limit))
                for n, (text, style, _run) in enumerate(
                    lines[self.scroll : self.scroll + height]
                ):
                    c.put(y + n, x, text, style, width)
                    if style == "sel":
                        c.fill(y + n, x, width, "sel")

            ui._paint(
                main,
                buttons=[("back", "Back")],
                hint=f"{enter}↑/↓ run · PgUp/PgDn scroll · Esc back",
            )
            key = ui._key()
            if key in ("esc", "left", "q"):
                return
            if key == "up":
                cursor = max(0, cursor - 1)
                self._follow = True
            elif key == "down":
                cursor = min(len(group.items) - 1, cursor + 1)
                self._follow = True
            elif key == "pgup":
                self.scroll = max(0, self.scroll - max(self._height - 2, 1))
            elif key in ("pgdn", " "):
                self.scroll += max(self._height - 2, 1)
            elif key == "enter" and self.open_session is not None:
                saved = stats.saved_for(self.root, group.items[cursor].stamp)
                if saved is not None:
                    self.open_session(saved)

    # -- empty ---------------------------------------------------------------

    def empty(self) -> None:
        def main(c: Canvas, y: int, x: int, height: int, width: int) -> None:
            c.put(y, x, "Results by workload", "b")
            for n, text in enumerate(_wrap(EMPTY, width)):
                c.put(y + 2 + n, x, text)

        while True:
            self.ui._paint(
                main, buttons=[("back", "Back")], hint="Enter or Esc to go back"
            )
            if self.ui._key() in ("esc", "enter", "q", "left"):
                return


def view(
    ui: Terminal,
    root: Path,
    open_session: Callable[[Saved], None] | None = None,
) -> None:
    """Show results by workload. Blocks until the user leaves."""
    shown = StatsView(ui, root, open_session)
    if shown.groups:
        shown.picker()
    else:
        shown.empty()
