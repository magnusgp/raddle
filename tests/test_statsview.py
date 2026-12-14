"""The interactive stats view, driven through a scripted screen."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from scripted import ScriptedScreen

from raddle import statsview
from raddle.results import ADOPTED, AGENT, IMPROVED, NO_GAIN, Result
from raddle.sessions import Saved
from raddle.ui import Terminal

NAME = "parse-orders-from-the-nightly-export-batch"
CHECKS = "matched the reference on 3 inputs"
SCOPE = "whole parse call"


def _receipt(root: Path, stamp: str, name: str, when: float, *r: Result) -> None:
    folder = root / ".raddle" / "sessions"
    folder.mkdir(parents=True, exist_ok=True)
    data = {
        "name": name,
        "agent": "claude",
        "agent_session": "",
        "state": "done",
        "updated_epoch": when,
        "queue": [],
        "results": [x.to_dict() for x in r],
    }
    (folder / f"{stamp}.json").write_text(json.dumps(data), encoding="utf-8")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    _receipt(
        tmp_path,
        "20261101-100000",
        "first-pass",
        1_793_000_000,
        Result(
            NAME,
            IMPROVED,
            baseline="0.237 s",
            candidate="0.200 s",
            speedup=1.185,
            scope=SCOPE,
            checks=CHECKS,
            adoption=ADOPTED,
            source=AGENT,
        ),
    )
    _receipt(
        tmp_path,
        "20261201-100000",
        "second-look",
        1_795_000_000,
        Result(NAME, NO_GAIN, baseline="0.184 s", scope=SCOPE),
    )
    _receipt(
        tmp_path,
        "20261202-100000",
        "other-job",
        1_794_000_000,
        Result("sort-keys", NO_GAIN, baseline="1.0 s", scope="sort call"),
    )
    return tmp_path


def _run(
    root: Path,
    script: list[tuple[str, str]],
    size: tuple[int, int] = (140, 50),
    open_session: object = None,
) -> ScriptedScreen:
    screen = ScriptedScreen(script, size)
    statsview.view(Terminal(screen, "0.8.0"), root, open_session)  # type: ignore[arg-type]
    assert not screen.script
    return screen


def _pane(frame: str) -> str:
    """The main pane. The sidebar is 36 columns wide on wide screens."""
    if max(len(x) for x in frame.splitlines()) < 100:
        return frame
    return "\n".join(line[36:] for line in frame.splitlines())


def _flat(frame: str) -> str:
    return " ".join(_pane(frame).split())


def _detail(screen: ScriptedScreen) -> str:
    return next(f for f in reversed(screen.frames) if "Timing scope" in f)


def test_parse_times() -> None:
    assert statsview.seconds("0.237 s") == pytest.approx(0.237)
    assert statsview.seconds("237.0 ms") == pytest.approx(0.237)
    assert statsview.seconds("64.4 µs") == pytest.approx(64.4e-6)
    assert statsview.seconds("2.5 min") == pytest.approx(150)
    assert statsview.seconds("score 12") is None
    assert statsview.seconds("") is None


def test_picker_search_and_selection_kept(repo: Path) -> None:
    screen = _run(
        repo,
        [
            ("Results by workload", "down"),
            ("sort-keys", "up"),
            ("Search:", "enter"),
            ("Timing scope", "esc"),
            ("Search:", "s"),
            ("Search: s_", "o"),
            ("Search: so_", "r"),
            ("Search: sor_", "esc"),
            ("Search: _", "esc"),
        ],
    )
    first = screen.frames[0]
    assert "▸ parse-orders" in first and "sort-keys" in first
    assert "2 runs" in first and "1 run" in first
    assert "1 run" in first.split("sort-keys")[1]
    narrowed = next(f for f in screen.frames if "Search: sor_" in f)
    assert "sort-keys" in narrowed and "parse-orders" not in narrowed
    # Esc from the detail returned to the picker on the same workload.
    back = [f for f in screen.frames if "Search: _" in f]
    assert any("▸ parse-orders" in f for f in back)


def test_detail_shows_each_kind_of_run(repo: Path) -> None:
    screen = _run(
        repo,
        [("Results by workload", "enter"), ("Timing scope", "esc"), ("Search", "esc")],
    )
    text = _detail(screen)
    flat = _flat(text)
    assert NAME in flat and f"Timing scope: {SCOPE}" in flat
    for needle in ("0.237 s", "0.200 s", "1.19×", "agent-reported", "0.184 s"):
        assert needle in flat
    assert "No candidate measured" in flat
    assert f"Checks: {CHECKS}" in flat
    assert "Evidence: agent-reported" in flat
    lines = _pane(text).splitlines()
    bars = [ln for ln in lines if "█" in ln]
    assert len(bars) == 2 and "0.237 s" in bars[0] and "0.200 s" in bars[1]
    assert bars[0].count("█") > bars[1].count("█")
    base_only = [ln for ln in lines if "0.184 s. No candidate" in ln]
    assert base_only and "█" not in base_only[0]
    assert flat.count("× faster") == 1


def test_long_text_is_wrapped_not_cut(tmp_path: Path) -> None:
    long = "matched the reference on every one of the " + "very long input " * 8
    _receipt(
        tmp_path,
        "a",
        "s",
        1_793_000_000,
        Result(
            "w" * 20 + "-" + "name-part " * 10,
            IMPROVED,
            baseline="1 s",
            candidate="0.5 s",
            speedup=2.0,
            checks=long,
        ),
    )
    screen = _run(
        tmp_path,
        [("Results by", "enter"), ("Timing scope", "esc"), ("Search", "esc")],
        (70, 60),
    )
    flat = _flat(_detail(screen))
    assert long.strip() in flat
    assert "name-part" in flat
    assert "…" not in _detail(screen).split("Runs")[0]


def test_narrow_pane_uses_text(repo: Path) -> None:
    screen = _run(
        repo,
        [("Results by workload", "enter"), ("Timing scope", "esc"), ("Search", "esc")],
        (70, 60),
    )
    text = _detail(screen)
    assert "█" not in text
    assert "before 0.237 s → after 0.200 s, 1.19× faster (agent-reported)" in _flat(
        text
    )


def test_enter_opens_the_session(repo: Path) -> None:
    opened: list[Saved] = []
    _run(
        repo,
        [
            ("Results by workload", "enter"),
            ("Enter open session summary", "down"),
            ("▸ 2026-1", "enter"),
            ("Timing scope", "esc"),
            ("Search", "esc"),
        ],
        open_session=opened.append,
    )
    assert [s.stamp for s in opened] == ["20261101-100000"]
    assert opened[0].name == "first-pass"


def test_no_open_hint_without_callback(repo: Path) -> None:
    screen = _run(
        repo,
        [("Results by workload", "enter"), ("Timing scope", "esc"), ("Search", "esc")],
    )
    assert "open session summary" not in _detail(screen)


def test_history_plot_needs_two_comparable_runs(repo: Path) -> None:
    _receipt(
        repo,
        "20261203-100000",
        "third",
        1_796_000_000,
        Result(
            NAME,
            IMPROVED,
            baseline="0.2 s",
            candidate="0.1 s",
            speedup=2.0,
            scope=SCOPE,
            source=AGENT,
        ),
    )
    screen = _run(
        repo,
        [("Results by workload", "enter"), ("Timing scope", "esc"), ("Search", "esc")],
    )
    text = _pane(_detail(screen))
    assert "Speedup over time" in text
    glyphs = next(ln for ln in text.splitlines() if "Speedup over time" in ln)
    assert set(glyphs.split("  ")[-1]) <= set("▁▂▃▄▅▆▇█")


def test_empty_state(tmp_path: Path) -> None:
    screen = _run(tmp_path, [("No saved results yet", "esc")])
    assert "Run `raddle start` to measure a workload." in _flat(screen.frames[0])
    assert "Back" in screen.frames[0]


def test_no_ledger_wording(repo: Path) -> None:
    screen = _run(
        repo,
        [("Results by workload", "enter"), ("Timing scope", "esc"), ("Search", "esc")],
    )
    assert not any("edger" in f for f in screen.frames)
