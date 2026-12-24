"""Documentation and media stay tied to the release and to the session screens."""

import json
import re
from pathlib import Path

from raddle import __version__

ROOT = Path(__file__).resolve().parents[1]
MEDIA = ROOT / "docs" / "media"
# Raddle is on PyPI. uv picks a Python that satisfies requires-python.
QUICKSTART = "uv tool install raddle\nraddle\n"


def test_readme_quickstart_matches_the_release() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert f"```sh\n{QUICKSTART}```" in readme
    assert "git+https" not in readme.split("## Quickstart")[1].split("```")[1]
    guide = (ROOT / "docs/guides/accelerate.md").read_text(encoding="utf-8")
    assert QUICKSTART in "\n".join(line.strip() for line in guide.splitlines()) + "\n"


def test_readme_order_and_prompts() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    order = [
        readme.index(marker)
        for marker in (
            "## Quickstart",
            "docs/media/raddle-run.svg",
            "## Try the runnable example",
        )
    ]
    assert order == sorted(order)
    assert readme.index("\n\n") < order[0]
    assert "Ask your agent" not in readme


def test_readme_states_the_problem_and_features_before_the_quickstart() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    top = readme.split("## Quickstart")[0]
    assert "it is hard to know whether the new version" in top
    assert 4 <= len(re.findall(r"^- ", top, re.MULTILINE)) <= 6


def test_animation_is_drawn_from_the_recorded_screens() -> None:
    data = json.loads((MEDIA / "frames.json").read_text("utf-8"))
    assert [frame["id"] for frame in data["frames"]] == [
        "review",
        "target",
        "working",
        "plan",
        "final",
        "summary",
    ]
    svg = (MEDIA / "raddle-run.svg").read_text("utf-8")
    for frame in data["frames"]:
        assert len(frame["rows"]) == data["rows"]
        assert frame["title"] in svg
        assert "".join(text for text, _ in frame["rows"][0]).startswith(" raddle")
    summary = data["frames"][-1]["text"]
    assert "235.0× faster" in summary and summary.index("Speedup") < summary.index(
        "Tokens"
    )
    assert "Create a pull request" in summary


def test_media_has_no_private_details_and_a_static_view() -> None:
    private = re.compile(
        r"/Users/|/private/|/tmp/|/home/|claude-501|magnus|@[a-z0-9.-]+\.[a-z]+"
    )
    for name in ("frames.json", "agent-turns.json", "raddle-run.svg"):
        assert not private.search((MEDIA / name).read_text("utf-8")), name
    svg = (MEDIA / "raddle-run.svg").read_text("utf-8")
    assert "prefers-reduced-motion" in svg and "<desc" in svg
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "## Raddle in action" in readme
    for tag in re.findall(r"<img [^>]*>", readme):
        assert 'alt="' in tag and 'alt=""' not in tag, tag


def test_community_files_exist() -> None:
    for name in (
        "LICENSE",
        "CONTRIBUTING.md",
        "CODE_OF_CONDUCT.md",
        "SECURITY.md",
        "SUPPORT.md",
        "CITATION.cff",
        ".github/CODEOWNERS",
        ".github/ISSUE_TEMPLATE/bug.yml",
        ".github/ISSUE_TEMPLATE/feature.yml",
        ".github/workflows/release.yml",
        ".github/workflows/scorecard.yml",
    ):
        assert (ROOT / name).is_file(), name
    assert f"version: {__version__}" in (ROOT / "CITATION.cff").read_text("utf-8")


def test_public_docs_name_no_private_repository() -> None:
    for path in [ROOT / "README.md", *(ROOT / "docs").rglob("*.md")]:
        assert "raddle-platform" not in path.read_text("utf-8"), path
