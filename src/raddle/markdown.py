"""Render the small part of Markdown that coding agents write, for a terminal.

The renderer returns wrapped lines. Each line is a list of ``(text, style)``
spans. The styles are ``""``, ``"b"`` (bold), ``"c"`` (code), ``"h"`` (heading),
``"dim"`` and ``"rule"``. It handles headings, bullets, numbered lists, quotes,
fenced code, tables, bold text and inline code. Anything else prints as text.
"""

from __future__ import annotations

import re
import textwrap

Span = tuple[str, str]
Line = list[Span]

_INLINE = re.compile(r"(\*\*(?:(?!\*\*).)+\*\*|`[^`]+`)")
_BULLET = re.compile(r"^(\s*)([-*+]|\d+[.)])\s+(.*)$")


def _inline(text: str, base: str = "") -> list[Span]:
    spans: list[Span] = []
    for part in _INLINE.split(text):
        if not part:
            continue
        if part.startswith("**") and part.endswith("**") and len(part) > 4:
            style = "b" if base != "h" else "h"
            for piece in re.split(r"(`[^`]+`)", part[2:-2]):
                if piece.startswith("`") and piece.endswith("`") and len(piece) > 2:
                    spans.append((piece[1:-1], "c"))
                elif piece:
                    spans.append((piece, style))
        elif part.startswith("`") and part.endswith("`") and len(part) > 2:
            spans.append((part[1:-1], "c"))
        else:
            spans.append((part, base))
    return spans


def _wrap(spans: list[Span], width: int, first: str, rest: str) -> list[Line]:
    """Wrap styled words to ``width``. ``first`` and ``rest`` are indents."""
    words: list[Span] = []
    for text, style in spans:
        for word in re.split(r"(?<=\s)|(?=\s)", text):
            if word:
                words.append((word, style))
    lines: list[Line] = []
    current: Line = [(first, "")] if first else []
    size = len(first)
    for word, style in words:
        if word.isspace():
            if size > len(first if not lines else rest) and size < width:
                current.append((" ", style))
                size += 1
            continue
        while len(word) > width - len(rest):  # a very long word
            room = max(width - size, 1)
            current.append((word[:room], style))
            lines.append(current)
            word = word[room:]
            current, size = ([(rest, "")] if rest else []), len(rest)
        if size + len(word) > width and size > len(rest):
            while current and current[-1][0] == " ":
                current.pop()
            lines.append(current)
            current, size = ([(rest, "")] if rest else []), len(rest)
        current.append((word, style))
        size += len(word)
    while current and current[-1][0] == " ":
        current.pop()
    if current:
        lines.append(current)
    return lines or [[(first, "")]]


def _cells(row: str) -> list[str]:
    return [cell.strip() for cell in row.strip().strip("|").split("|")]


def _table(rows: list[str], width: int) -> list[Line]:
    parsed = [_cells(row) for row in rows]
    body = [r for r in parsed if not all(re.fullmatch(r":?-{2,}:?", c) for c in r if c)]
    if not body:
        return []
    count = max(len(r) for r in body)
    body = [r + [""] * (count - len(r)) for r in body]
    plain = [[re.sub(r"[*`]", "", c) for c in r] for r in body]
    sizes = [max(len(r[i]) for r in plain) for i in range(count)]
    if sum(sizes) + 3 * (count - 1) + 2 <= width:
        out: list[Line] = []
        for index, row in enumerate(plain):
            style = "b" if index == 0 else ""
            line: Line = [("  ", "")]
            for i, cell in enumerate(row):
                line.append((cell.ljust(sizes[i]), style))
                if i < count - 1:
                    line.append(("  │  ", "dim"))
            out.append(line)
            if index == 0:
                out.append([("  " + "─" * (sum(sizes) + 5 * (count - 1)), "dim")])
        return out
    # Too wide: one block per row, "heading: value" for each column.
    out = []
    for row in plain[1:]:
        for i, cell in enumerate(row):
            out.extend(
                _wrap([(plain[0][i] + ": ", "b"), (cell, "")], width, "  ", "    ")
            )
        out.append([])
    return out


def render(text: str, width: int) -> list[Line]:
    """Return wrapped, styled lines for ``text``."""
    width = max(width, 20)
    lines = text.replace("\r\n", "\n").split("\n")
    out: list[Line] = []
    index = 0
    fenced = False
    while index < len(lines):
        raw = lines[index].rstrip()
        index += 1
        if raw.strip().startswith("```"):
            fenced = not fenced
            continue
        if fenced:
            for chunk in textwrap.wrap(
                raw, width - 4, drop_whitespace=False, replace_whitespace=False
            ) or [""]:
                out.append([("  " + chunk, "c")])
            continue
        if raw.lstrip().startswith("|"):
            block = [raw]
            while index < len(lines) and lines[index].lstrip().startswith("|"):
                block.append(lines[index].rstrip())
                index += 1
            out.extend(_table(block, width))
            continue
        heading = re.match(r"^(#{1,6})\s+(.*)$", raw)
        if heading:
            if out and out[-1]:
                out.append([])
            out.extend(_wrap(_inline(heading.group(2), "h"), width, "", ""))
            continue
        if re.fullmatch(r"\s*([-*_])\1{2,}\s*", raw):
            out.append([("─" * min(width, 60), "rule")])
            continue
        bullet = _BULLET.match(raw)
        if bullet:
            lead, mark, rest = bullet.groups()
            marker = "•" if mark in "-*+" else mark
            pad = " " * (len(lead) + 2)
            out.extend(
                _wrap(
                    _inline(rest),
                    width,
                    f"{lead}{marker} ",
                    pad + " " * (len(marker) - 1),
                )
            )
            continue
        if raw.startswith(">"):
            out.extend(_wrap(_inline(raw.lstrip("> "), "dim"), width, "▌ ", "▌ "))
            continue
        if not raw.strip():
            if out and out[-1]:
                out.append([])
            continue
        out.extend(_wrap(_inline(raw.strip()), width, "", ""))
    while out and not out[-1]:
        out.pop()
    return out
