"""Draw the README animation from the screens in ``docs/media/frames.json``.

Record the screens first with ``scripts/record_session.py``. Run both with
``task media``.
"""

from __future__ import annotations

import json
from html import escape
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
MEDIA = ROOT / "docs" / "media"

CHAR = 7.8
LINE = 17
FONT = 13
PAD = 22
TOP = 50
HOLD = 4.6  # seconds each screen stays up
FADE = 0.3

BACKGROUND = "#14201a"
TEXT = "#e6ece4"
FILL = {
    "": TEXT,
    "b": "#faf9f6",
    "dim": "#7f9585",
    "rule": "#4b6652",
    "accent": "#9fd3a8",
    "good": "#9fd3a8",
    "warn": "#e8c46a",
    "bad": "#f08a7e",
    "c": "#8fcfd6",
    "h": "#9fd3a8",
    "key": "#9fd3a8",
}
REVERSE = {"bar": "#2c4636", "sel": "#d5e8bc"}
BOLD = {"b", "good", "warn", "bad", "h", "key", "sel"}


def _pct(seconds: float, total: float) -> float:
    return round(min(100.0, max(0.0, seconds / total * 100)), 3)


def render(data: dict[str, Any]) -> str:
    frames = data["frames"]
    cols, rows = int(data["cols"]), int(data["rows"])
    width = round(PAD * 2 + cols * CHAR)
    height = TOP + rows * LINE + PAD
    total = HOLD * len(frames)
    css = [
        f"text{{font:{FONT}px ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;"
        "white-space:pre}",
        ".bar{font-size:12px;fill:#9db8a2}",
        ".f{opacity:0}",
        "@media (prefers-reduced-motion:reduce){.f{animation:none}"
        ".f:not(.last){display:none}.f{opacity:1}}",
    ]
    body: list[str] = []
    for index, frame in enumerate(frames):
        begin = index * HOLD
        end = begin + HOLD
        css.append(
            f"@keyframes f{index}{{0%,{_pct(begin, total)}%{{opacity:0}}"
            f"{_pct(begin + FADE, total)}%,{_pct(end - FADE, total)}%{{opacity:1}}"
            f"{_pct(end, total)}%,100%{{opacity:0}}}}"
        )
        css.append(f".a{index}{{animation:f{index} {total}s linear infinite}}")
        last = " last" if index == len(frames) - 1 else ""
        group = [f'<g class="f a{index}{last}">']
        caption = f"{index + 1} of {len(frames)} · {frame['title']}"
        group.append(
            f'<text class="bar" x="{width - PAD}" y="28" text-anchor="end">'
            f"{escape(caption)}</text>"
        )
        for number, row in enumerate(frame["rows"]):
            column = 0
            y = TOP + number * LINE
            for text, attr in row:
                size = len(text)
                x = round(PAD + column * CHAR, 1)
                if attr in REVERSE and text.strip():
                    group.append(
                        f'<rect x="{x}" y="{y - 13}" '
                        f'width="{round(size * CHAR, 1)}" height="{LINE}" '
                        f'fill="{REVERSE[attr]}"/>'
                    )
                if text.strip():
                    fill = BACKGROUND if attr == "sel" else FILL.get(attr, TEXT)
                    weight = ' font-weight="700"' if attr in BOLD else ""
                    group.append(
                        f'<text x="{x}" y="{y}" fill="{fill}"{weight}>'
                        f"{escape(text)}</text>"
                    )
                column += size
        group.append("</g>")
        body.append("".join(group))
    desc = (
        "Raddle in a terminal. The user chooses a model and a mode, approves a "
        "target and a plan, and reads the validated result with its timings, "
        "tokens and tool calls."
    )
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="img" aria-labelledby="t d">'
        f'<title id="t">Raddle in action</title><desc id="d">{escape(desc)}</desc>'
        f"<style>{''.join(css)}</style>"
        f'<rect width="{width}" height="{height}" rx="12" fill="{BACKGROUND}"/>'
        f'<text class="bar" x="{PAD}" y="28">raddle start</text>'
        f'<path d="M0 40H{width}" stroke="#203126"/>' + "".join(body) + "</svg>\n"
    )


def main() -> None:
    data = json.loads((MEDIA / "frames.json").read_text("utf-8"))
    (MEDIA / "raddle-run.svg").write_text(render(data), encoding="utf-8")
    print("wrote docs/media/raddle-run.svg")


if __name__ == "__main__":
    main()
