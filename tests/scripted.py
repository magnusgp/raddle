"""A fake terminal. Keys are sent when the screen shows the text they answer."""

from __future__ import annotations

import time

from raddle.ui import Grid


class ScriptedScreen:
    def __init__(
        self, script: list[tuple[str, str]], size: tuple[int, int] = (110, 34)
    ):
        self.script = list(script)
        self.dimensions = size
        self.frame = ""
        self.frames: list[str] = []
        self.closed = False
        self.notices: list[str] = []
        self._idle = 0

    def size(self) -> tuple[int, int]:
        return self.dimensions

    def paint(self, grid: Grid) -> None:
        self.frame = "\n".join("".join(c for c, _ in row).rstrip() for row in grid)
        self.frames.append(self.frame)

    def key(self, timeout: float) -> str | None:
        if self.script and self.script[0][0] in self.frame:
            self._idle = 0
            return self.script.pop(0)[1]
        time.sleep(0.01)
        self._idle += 1
        if self._idle > 800:
            expected = self.script[0] if self.script else "nothing"
            raise EOFError(f"waiting for {expected!r}; screen:\n{self.frame}")
        return None

    def notify(self, text: str) -> None:
        self.notices.append(text)

    def close(self) -> None:
        self.closed = True
