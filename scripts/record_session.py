"""Record screens of the guided session for the README and the website.

This drives the real terminal interface (``raddle.tui.run``) with a scripted
agent, then saves the screens it paints to ``docs/media/frames.json``. The agent
turns are in ``docs/media/agent-turns.json``. Run it with ``task media``.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from scripted import ScriptedScreen  # noqa: E402

from raddle import __version__, tui  # noqa: E402
from raddle.runtime import Event, Runtime, Turn, Usage  # noqa: E402
from raddle.ui import Grid, Terminal  # noqa: E402

MEDIA = ROOT / "docs" / "media"
COLS, ROWS = 100, 30
# The shown path has the same length as the real one so the layout stays exact.
REAL_PATH = "/private/tmp/rd/external-workload"
SHOWN_PATH = "~/Developer/oss/external-workload"
assert len(REAL_PATH) == len(SHOWN_PATH)  # nosec B101
STAMP = "20261210T101500Z"

BASELINE_NS = 15_134_000
CANDIDATE_NS = 64_400

# (label, title, text the screen must show, wait for the screen to settle)
SHOTS: list[tuple[str, str, str]] = [
    ("review", "Choose the agent, model and mode", "Check the plan before it starts"),
    ("target", "Approve the target", "Agent report · turn 1"),
    ("working", "Watch the agent work", "shasum"),
    ("plan", "Approve the plan", "Agent report · turn 2"),
    ("final", "Run another loop, or wrap up", "Run another loop"),
    ("summary", "Read the evidence", "Session summary"),
]


class Recorder(ScriptedScreen):
    """A scripted screen that keeps a styled copy of the screens it shows."""

    def __init__(self, script: list[tuple[str, str]]) -> None:
        super().__init__(script, size=(COLS, ROWS))
        self.shots: dict[str, Grid] = {}
        self.pending = {text: label for label, _, text in SHOTS}

    def paint(self, grid: Grid) -> None:
        super().paint(grid)
        for text, label in list(self.pending.items()):
            if text in self.frame and label not in self.shots:
                self.shots[label] = [list(row) for row in grid]


class Clock:
    """A clock the scripted agent moves forward, so every run looks the same."""

    def __init__(self) -> None:
        self.offset = 0.0

    def __call__(self) -> float:
        return 1_796_000_000.0 + self.offset


CLOCK = Clock()
SECONDS = [41.0, 52.0, 56.0]  # time each scripted turn takes: 2m 29s in all


def turns() -> list[dict[str, Any]]:
    data = json.loads((MEDIA / "agent-turns.json").read_text("utf-8"))
    return list(data["turns"])


def scripted_runner(
    scenario: list[dict[str, Any]], recorder: Recorder
) -> Callable[..., Turn]:
    """Replace the agent process. Each call plays the next scripted turn."""
    calls = iter(zip(scenario, SECONDS, strict=True))

    def run_turn(
        runtime: Runtime,
        root: Path,
        prompt: str,
        session_id: str,
        on_event: Callable[[Event], None],
        bridge: Any = None,
        cancel: threading.Event | None = None,
    ) -> Turn:
        step, seconds = next(calls)
        turn = Turn(session_id="session-1")
        for name, command in step["tools"]:
            on_event(Event("tool", text=command, tool=name))
            turn.tools[name] += 1
            CLOCK.offset += seconds / len(step["tools"])
            time.sleep(0.15)
        wait = step.get("hold")
        if wait:  # keep the working screen up until it has been captured
            deadline = time.time() + 20
            while wait not in recorder.frame and time.time() < deadline:
                time.sleep(0.05)
            time.sleep(0.3)
        tokens = step["usage"]
        usage = Usage(tokens[0], tokens[1], tokens[2], step["cost"])
        on_event(Event("turn_end", usage=usage))
        turn.usage.add(usage)
        turn.message = step["message"]
        return turn

    return run_turn


def write_ledger(project: Path) -> None:
    directory = project / ".raddle" / "campaigns" / "square-batch-1"
    directory.mkdir(parents=True)
    baseline = {"median_ns": BASELINE_NS, "repeat": 3, "scope": "end_to_end"}
    rows = [
        {
            "event": "forge-campaign",
            "record": {"campaign_id": "external-square", "baseline": baseline},
        },
        {
            "event": "forge-experiment",
            "record": {"experiment_id": "batch-square", "status": "pending"},
        },
        {
            "event": "forge-experiment",
            "record": {
                "experiment_id": "batch-square",
                "status": "accepted",
                "accepted": True,
                "rejection_reason": None,
                "benchmark": {"median_ns": CANDIDATE_NS},
            },
        },
        {"event": "forge-artifact", "record": {"experiment_id": "batch-square"}},
    ]
    (directory / "forge.jsonl").write_text(
        "\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8"
    )


def prepare_project(project: Path, base: Path) -> None:
    """A repository with a remote and one change, so the pull request is offered."""
    git = ["git", "-c", "user.name=demo", "-c", "user.email=demo@example.invalid"]
    remote = base / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=project, check=True)
    (project / "README.md").write_text("external workload\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=project, check=True)
    subprocess.run([*git, "commit", "-q", "-m", "init"], cwd=project, check=True)
    subprocess.run(
        ["git", "remote", "add", "origin", str(remote)], cwd=project, check=True
    )
    source = project / "src" / "external_workload"
    source.mkdir(parents=True)
    (source / "candidate.py").write_text("# accepted candidate\n", encoding="utf-8")


def install_fake_agent(base: Path) -> None:
    binary = base / "bin"
    binary.mkdir()
    for name in ("claude", "gh"):
        script = binary / name
        script.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        script.chmod(script.stat().st_mode | stat.S_IXUSR)
    os.environ["PATH"] = f"{binary}{os.pathsep}{os.environ['PATH']}"


def spans(row: list[tuple[str, str]]) -> list[list[str]]:
    """Join neighbouring cells with the same style into runs of text."""
    runs: list[list[str]] = []
    for char, attr in row:
        shown = char
        if runs and runs[-1][1] == attr:
            runs[-1][0] += shown
        else:
            runs.append([shown, attr])
    while runs and runs[-1][1] == "" and not runs[-1][0].strip():
        runs.pop()
    return runs


def record() -> dict[str, Any]:
    scenario = turns()
    base = Path(tempfile.mkdtemp(prefix="raddle-record-"))
    try:
        install_fake_agent(base)
        project = Path(REAL_PATH)
        shutil.rmtree(project.parent, ignore_errors=True)
        project.mkdir(parents=True)
        prepare_project(project, base)
        write_ledger(project)
        script = [
            ("Which agent runs the session?", "enter"),
            ("Run in this project?", "enter"),
            ("Install the Raddle skill", "enter"),
            ("What should Raddle measure?", "enter"),
            ("Which model should the agent use?", "down"),
            ("Which model should the agent use?", "enter"),
            ("How much effort", "down"),
            ("How much effort", "down"),
            ("How much effort", "down"),
            ("How much effort", "enter"),
            ("How should the session run?", "enter"),
            ("Check the plan before it starts", "enter"),
            ("Agent report · turn 1", "a"),
            ("Agent report · turn 2", "a"),
            ("Run another loop", "f"),
            ("End the session?", "y"),
            ("Session summary", "enter"),
        ]
        screen = Recorder(script)
        ui = Terminal(screen, __version__, now=CLOCK)
        runner = scripted_runner(scenario, screen)
        setattr(tui, "time", SimpleNamespace(time=CLOCK))  # noqa: B010
        original = tui.Session
        tui.Session = lambda *a, **k: original(*a, stamp=STAMP, **k)  # type: ignore[assignment,misc]
        try:
            code = tui.run(project, ui, agent="claude", runner=runner)
        finally:
            tui.Session = original  # type: ignore[misc]
            setattr(tui, "time", time)  # noqa: B010
        if code != 0:
            raise SystemExit("the recorded session did not finish")
    finally:
        shutil.rmtree(base, ignore_errors=True)
        shutil.rmtree(Path(REAL_PATH).parent, ignore_errors=True)
    missing = [label for label, _, _ in SHOTS if label not in screen.shots]
    if missing:
        raise SystemExit(f"screens not reached: {missing}")
    frames = []
    for label, title, _ in SHOTS:
        rows = []
        for row in screen.shots[label]:
            line = "".join(c for c, _ in row).replace(REAL_PATH, SHOWN_PATH)
            rows.append(spans([(c, a) for c, (_, a) in zip(line, row, strict=True)]))
        text = "\n".join("".join(r[0] for r in row) for row in rows)
        if "/tmp" in text or "/private" in text or "/Users" in text:
            raise SystemExit("a private path reached a frame")
        frames.append({"id": label, "title": title, "rows": rows, "text": text})
    return {"version": 2, "cols": COLS, "rows": ROWS, "frames": frames}


def main() -> None:
    data = record()
    (MEDIA / "frames.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=0) + "\n", encoding="utf-8"
    )
    print(f"wrote docs/media/frames.json ({len(data['frames'])} screens)")


if __name__ == "__main__":
    main()
