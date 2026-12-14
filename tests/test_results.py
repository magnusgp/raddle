"""Result records, the ledger reader, stats, names, the CLI and build identity."""

from __future__ import annotations

import importlib.metadata
import json
import time
from pathlib import Path
from typing import Any

import pytest
from pytest import MonkeyPatch

from raddle import buildinfo, results, stats
from raddle.buildinfo import Build
from raddle.cli import main
from raddle.forge import BenchmarkResult, ForgeCampaign, ForgeContract
from raddle.ledger import find_campaigns, summarize
from raddle.sessions import Saved, last_resumable, list_sessions, picker_label
from raddle.workloads import Item, fallback_name, session_name, useful_name

# --- the reported failure ---------------------------------------------------
#
# An agent reported an accepted candidate and a ledger at
# .raddle/campaigns/loop1/forge.jsonl. The terminal showed no campaign and said
# the code was unchanged. These tests write that ledger with the real Forge
# writer, on a disposable workload, and read it back.


def forge_ledger(
    base: Path,
    baseline: dict[str, Any],
    candidate: dict[str, Any],
    *,
    event: str = "forge-experiment",
    score: float = 0.05,
) -> Path:
    source = base / "candidate.py"
    source.write_text("def run(n):\n    return n * n\n")
    ledger = base / ".raddle" / "campaigns" / "loop1" / "forge.jsonl"
    contract = ForgeContract(
        "loop1",
        {"revision": "abc1234"},
        {"case": "square-100000"},
        {"id": "exact"},
        3,
    )
    campaign = ForgeCampaign(
        ledger,
        contract,
        baseline_id="reference",
        baseline_score=15.0,
        baseline_evidence=baseline,
        profile_evidence={},
        event=event,
    )
    campaign.evaluate(
        candidate_source=source,
        source_store=ledger.parent / "candidates",
        experiment_id="e1",
        parent_experiment="reference",
        metadata={},
        build=lambda path: (object(), {}),
        validate=lambda _: {"status": "matched"},
        benchmark=lambda _: BenchmarkResult(candidate, score),
    )
    return ledger


@pytest.mark.parametrize(
    ("baseline", "candidate", "speedup"),
    [
        # What the old reader accepted.
        (
            {"median_ns": 15_000_000, "repeat": 5, "scope": "end_to_end"},
            {"median_ns": 60_000},
            250.0,
        ),
        # Float nanoseconds. The old reader dropped the whole campaign.
        (
            {"median_ns": 15_000_000.0, "repeat": 5, "scope": "end_to_end"},
            {"median_ns": 60_000.5},
            15_000_000.0 / 60_000.5,
        ),
        # Seconds or milliseconds, as a workload may record them.
        (
            {"median_s": 0.015, "repeat": 5, "scope": "end_to_end"},
            {"median_s": 0.00006},
            250.0,
        ),
        (
            {"median_ms": 15.0, "repeat": 5, "scope": "end_to_end"},
            {"median_ms": 0.06},
            250.0,
        ),
    ],
)
def test_ledger_with_any_timing_unit_is_summarized_without_an_artifact(
    tmp_path: Path, baseline: dict[str, Any], candidate: dict[str, Any], speedup: float
) -> None:
    ledger = forge_ledger(tmp_path, baseline, candidate)
    summary = summarize(ledger)
    assert summary is not None, "the campaign must not disappear"
    assert summary.artifact is False  # no packaging was needed
    assert summary.timed and summary.best is not None
    assert summary.speedup == pytest.approx(speedup)
    assert summary.reference == "abc1234" and summary.best.checked
    found = find_campaigns(tmp_path, since=0)
    assert [c.campaign_id for c in found] == ["loop1"]


def test_ledger_without_workload_timings_falls_back_to_forge_scores(
    tmp_path: Path,
) -> None:
    ledger = forge_ledger(tmp_path, {"note": "timings kept elsewhere"}, {"x": 1})
    summary = summarize(ledger)
    assert summary is not None and not summary.timed
    assert summary.speedup == pytest.approx(15.0 / 0.05)
    result = results.from_campaign("loop", summary, ["a.py"])
    assert result.baseline == "score 15" and result.candidate == "score 0.05"
    assert result.state == results.IMPROVED and result.adoption == results.ADOPTED


def test_ledger_with_a_custom_experiment_event_is_still_read(tmp_path: Path) -> None:
    ledger = forge_ledger(
        tmp_path,
        {"median_ns": 1_000_000, "repeat": 3, "scope": "warm"},
        {"median_ns": 10_000},
        event="my-workload-experiment",
    )
    summary = summarize(ledger)
    assert summary is not None and summary.speedup == 100.0


def test_a_resume_marker_never_replaces_a_finished_experiment(tmp_path: Path) -> None:
    ledger = forge_ledger(
        tmp_path, {"median_ns": 1_000_000, "scope": "warm"}, {"median_ns": 10_000}
    )
    rows = ledger.read_text().splitlines()
    marker = {
        "event": "forge-experiment",
        "record": {"experiment_id": "e1", "status": "started", "resumed": True},
    }
    ledger.write_text("\n".join([*rows, json.dumps(marker)]) + "\n")
    summary = summarize(ledger)
    assert summary is not None and summary.speedup == 100.0


def test_session_window_uses_the_ledger_modification_time(tmp_path: Path) -> None:
    ledger = forge_ledger(
        tmp_path, {"median_ns": 1_000_000, "scope": "warm"}, {"median_ns": 10_000}
    )
    modified = ledger.stat().st_mtime
    assert find_campaigns(tmp_path, since=modified - 5)
    assert find_campaigns(tmp_path, since=modified + 5) == []
    nested = tmp_path / ".raddle" / "worktrees" / "w1"
    (nested / ".raddle" / "campaigns").mkdir(parents=True)
    forge_ledger(
        nested, {"median_ns": 2_000_000, "scope": "warm"}, {"median_ns": 20_000}
    )
    assert len(find_campaigns(tmp_path, since=0)) == 2  # worktrees are searched


# --- one result record ------------------------------------------------------


def test_every_view_reads_the_same_record() -> None:
    result = results.Result(
        "sleep-workload",
        results.IMPROVED,
        baseline="15.13 ms",
        candidate="64.4 µs",
        speedup=235.0,
        scope="end_to_end",
        checks="matched the reference before timing",
        validated=True,
        adoption=results.ADOPTED,
        campaign="c1",
    )
    terminal = "\n".join(f"{a} {b}" for a, b, _ in results.rows([result], ["a.py"]))
    body = results.pr_body([result], ["a.py"], Build("0.8.0"))
    report = results.report_markdown([result], ["a.py"], [], "", Build("0.8.0"))
    for text in (terminal, body, report):
        assert "15.13 ms" in text and "64.4 µs" in text
        assert "235.0× faster" in text
    again = results.Result.from_dict(result.to_dict())
    assert again == result
    assert results.Result.from_dict({"name": "x", "speedup": "fast", "repeat": True})


def test_agent_reported_numbers_are_labelled() -> None:
    block = {"baseline": "10 ms", "result": "1 ms", "speedup": 10, "checks": "ran it"}
    reported = results.from_agent("w", block)
    text = "\n".join(f"{a} {b}" for a, b, _ in results.rows([reported], []))
    assert "agent-reported" in text and "No benchmark record" in text
    assert "edger" not in text
    assert "No files changed in your project." in text
    assert results.validated([reported]) is False
    unknown = "\n".join(f"{a} {b}" for a, b, _ in results.rows([reported], None))
    assert "Cannot tell" in unknown and "unchanged" not in unknown


def test_attribution_depends_on_validation_evidence() -> None:
    sha = "1234567" + "0" * 33
    checked = results.Result("w", results.IMPROVED, validated=True)
    unchecked = results.Result("w", results.IMPROVED, source=results.AGENT)
    build = Build("0.8.0", sha)
    assert results.pr_footer([checked], build) == (
        "> Accelerated and checked with [Raddle](https://raddle.eu) v0.8.0 "
        f"([`1234567`](https://github.com/magnusgp/raddle/commit/{sha}))."
    )
    assert results.pr_footer([unchecked], build).startswith("> Prepared with [Raddle]")
    assert results.pr_footer([checked], Build("0.8.0")) == (
        "> Accelerated and checked with [Raddle](https://raddle.eu) v0.8.0."
    )


# --- stats ------------------------------------------------------------------


def receipt(
    folder: Path,
    stamp: str,
    name: str,
    items: list[results.Result],
    updated: float,
    session: str = "conv",
) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    data = {
        "schema": 2,
        "name": name,
        "agent": "claude",
        "agent_session": session,
        "state": "finished",
        "updated_epoch": updated,
        "results": [r.to_dict() for r in items],
    }
    (folder / f"{stamp}.json").write_text(json.dumps(data))


def result(
    name: str, base: str, cand: str, speed: float, **extra: Any
) -> results.Result:
    return results.Result(
        name,
        results.IMPROVED,
        baseline=base,
        candidate=cand,
        speedup=speed,
        scope=extra.pop("scope", "end_to_end"),
        checks="matched the reference before timing",
        validated=True,
        adoption=results.ADOPTED,
        **extra,
    )


def test_stats_group_only_comparable_measurements(tmp_path: Path) -> None:
    folder = tmp_path / ".raddle" / "sessions"
    now = time.time()
    case_a, case_b = '{"case":"a"}', '{"case":"b"}'
    receipt(
        folder,
        "s1",
        "first-run",
        [result("sleep", "10 ms", "1 ms", 10.0, case=case_a, campaign="c1")],
        now - 300,
    )
    receipt(
        folder,
        "s2",
        "second-run",
        [result("sleep", "11 ms", "2 ms", 5.5, case=case_a, campaign="c2")],
        now - 200,
    )
    # Same campaign again, as a resumed session would show it: counted once.
    receipt(
        folder,
        "s3",
        "resumed",
        [result("sleep", "11 ms", "2 ms", 5.5, case=case_a, campaign="c2")],
        now - 100,
    )
    # Other timing scope, other inputs: separate groups.
    receipt(
        folder,
        "s4",
        "warm-run",
        [
            result(
                "sleep", "9 ms", "3 ms", 3.0, case=case_a, scope="warm", campaign="c4"
            )
        ],
        now - 50,
    )
    receipt(
        folder,
        "s5",
        "big-input",
        [result("sleep", "90 ms", "9 ms", 10.0, case=case_b, campaign="c5")],
        now - 10,
    )
    groups = stats.collect(tmp_path)
    assert len(groups) == 3
    shared = next(g for g in groups if g.scope == "end_to_end" and g.case == case_a)
    assert [m.session for m in shared.items] == ["second-run", "first-run"]
    text = stats.text(tmp_path)
    assert text.count("sleep · end_to_end") == 2 and "sleep · warm" in text
    assert "inputs " in text  # same name and scope, other inputs, told apart
    assert "15.0×" not in text and "55.0×" not in text  # nothing is multiplied
    assert "Raddle does not combine rows" in text
    for column in ("Baseline", "Result", "Speedup", "Checks", "Adoption"):
        assert column in text


def test_stats_work_without_an_artifact_and_with_old_receipts(tmp_path: Path) -> None:
    folder = tmp_path / ".raddle" / "sessions"
    folder.mkdir(parents=True)
    (folder / "old.json").write_text(
        json.dumps(
            {
                "agent": "claude",
                "agent_session": "x",
                "workload": "the sleep workload",
                "campaigns": [
                    {
                        "campaign_id": "sq",
                        "timing_scope": "end_to_end",
                        "baseline_median_ns": 1_000_000,
                        "experiments": [{"accepted": True, "median_ns": 4000}],
                        "speedup": 250.0,
                        "artifact": False,
                    }
                ],
            }
        )
    )
    text = stats.text(tmp_path)
    assert "sleep-workload · end_to_end" in text and "250.0× faster" in text
    assert "1.00 ms" in text and "4.0 µs" in text
    assert "No saved results" in stats.text(tmp_path / "elsewhere")


# --- names ------------------------------------------------------------------


def test_session_names_come_from_the_workload_and_fall_back_deterministically() -> None:
    assert fallback_name("the sleep workload") == "sleep-workload"
    assert fallback_name("uv run python bench_square.py --n 5") == "bench-square"
    assert fallback_name("") == "workload"
    assert session_name([Item("sleep loop")], "", "20261211T1") == "sleep-loop"
    assert session_name([Item("a b"), Item("c")], "", "x") == "a-b-plus-1"
    assert session_name([], "", "20261211T150000Z") == "session-20261211"
    assert useful_name("Square Loop Speedup!") == "square-loop-speedup"
    for empty in ("", "workload", "Session", "report", None, 7, "!!"):
        assert useful_name(empty) == ""


def test_old_receipts_get_a_name_and_the_stable_id_stays(tmp_path: Path) -> None:
    folder = tmp_path / ".raddle" / "sessions"
    folder.mkdir(parents=True)
    (folder / "20261201T100000Z.json").write_text(
        json.dumps({"agent": "codex", "agent_session": "t", "workload": "sleep it"})
    )
    (folder / "broken.json").write_text("{")
    saved = list_sessions(tmp_path)
    assert [s.stamp for s in saved] == ["20261201T100000Z"]
    assert saved[0].name == "sleep" and saved[0].resumable
    assert picker_label(saved[0]).startswith("sleep ")
    assert isinstance(saved[0], Saved) and last_resumable(tmp_path) == saved[0]


# --- the command line -------------------------------------------------------


def test_legacy_commands_get_a_clear_answer(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["init"]) == 2
    assert "`raddle init` is gone. Run `raddle`" in capsys.readouterr().err
    assert main(["start", "--resume"]) == 2
    assert "raddle resume --last" in capsys.readouterr().err


def test_help_stats_and_the_bare_command_work_without_a_terminal(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["help"]) == 0
    out = capsys.readouterr().out
    for command in ("raddle start", "raddle resume --last", "raddle stats", "issues"):
        assert command in out
    with pytest.raises(SystemExit) as stop:
        main(["--help"])
    assert stop.value.code == 0 and "raddle resume --last" in capsys.readouterr().out
    assert main(["stats", "--target", str(tmp_path)]) == 0
    assert "No saved results" in capsys.readouterr().out
    assert main(["--target", str(tmp_path)]) == 0
    assert "needs an interactive terminal" in capsys.readouterr().out
    assert main(["resume", "--target", str(tmp_path)]) == 1
    assert "No session to resume" in capsys.readouterr().err


# --- build identity ---------------------------------------------------------


def test_build_identity_comes_from_the_install_record(monkeypatch: MonkeyPatch) -> None:
    sha = "ab" * 20
    record = json.dumps({"vcs_info": {"vcs": "git", "commit_id": sha}})

    class Distribution:
        def read_text(self, name: str) -> str:
            assert name == "direct_url.json"
            return record

    monkeypatch.setattr(importlib.metadata, "distribution", lambda _: Distribution())
    build = buildinfo.current()
    assert build.revision == sha and build.short == "abababa"
    assert buildinfo.link(build).endswith(f"/commit/{sha}))")
    assert Build.from_dict({"version": "1", "revision": "not-a-sha"}) == Build("1")
    assert Build.from_dict("x") is None


def test_an_unknown_revision_is_left_out(monkeypatch: MonkeyPatch) -> None:
    class Distribution:
        def read_text(self, name: str) -> None:
            return None

    monkeypatch.setattr(importlib.metadata, "distribution", lambda _: Distribution())
    monkeypatch.setattr(buildinfo, "_checkout_revision", lambda: "")
    build = buildinfo.current()
    assert build.revision == ""
    assert buildinfo.link(build) == "[Raddle](https://raddle.eu) v" + build.version
    assert buildinfo.plain(build) == "Raddle v" + build.version


def test_benchmarked_results_come_first_and_gaps_are_named() -> None:
    reported = results.from_agent(
        "reported", {"baseline": "10 ms", "result": "1 ms", "speedup": 10}
    )
    measured = results.Result(
        "measured",
        results.IMPROVED,
        baseline="2.00 ms",
        candidate="1.00 ms",
        speedup=2.0,
        validated=True,
        campaign="c",
        ledger=".raddle/campaigns/c/forge.jsonl",
    )
    empty = results.Result("empty", results.UNMEASURED)
    shown = results.rows([empty, reported, measured], [])
    names = [value for label, value, _ in shown if label == "Workload"]
    assert names == ["measured", "reported", "empty"]
    text = "\n".join(f"{a} {b}" for a, b, _ in shown)
    assert "No comparable timing recorded" in text
    assert "Benchmark record" in text and "agent-reported" in text
    assert "edger" not in text
    assert "edger" not in results.report_markdown(
        [empty, reported, measured], [], [], "", Build("0.9.0")
    )
