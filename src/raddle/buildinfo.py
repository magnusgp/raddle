"""Identity of the installed Raddle build: version and Git revision.

The revision comes from the install record when pip or uv installed Raddle from
a Git URL, or from the source checkout when Raddle runs from one. An unknown
revision stays empty. Nothing here guesses.
"""

from __future__ import annotations

import json
import re
import subprocess  # nosec B404 # argv arrays only, no shell
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path

from raddle import __version__

REPOSITORY = "magnusgp/raddle"
SITE = "https://raddle.eu"
_SHA = re.compile(r"[0-9a-f]{40}")


@dataclass(frozen=True)
class Build:
    version: str
    revision: str = ""  # full 40-character SHA, or empty when unknown

    @property
    def short(self) -> str:
        return self.revision[:7]

    def to_dict(self) -> dict[str, str]:
        return {"version": self.version, "revision": self.revision}

    @classmethod
    def from_dict(cls, data: object) -> Build | None:
        if not isinstance(data, dict):
            return None
        version = data.get("version")
        revision = data.get("revision", "")
        if not isinstance(version, str) or not version:
            return None
        if not isinstance(revision, str) or (revision and not _SHA.fullmatch(revision)):
            revision = ""
        return cls(version, revision)


def _install_record() -> str:
    try:
        text = metadata.distribution("raddle").read_text("direct_url.json")
        data = json.loads(text or "{}")
    except (metadata.PackageNotFoundError, ValueError, OSError):
        return ""
    commit = (data.get("vcs_info") or {}).get("commit_id", "")
    return commit if isinstance(commit, str) and _SHA.fullmatch(commit) else ""


def _checkout_revision() -> str:
    """The revision of the source checkout that this module was loaded from."""
    here = Path(__file__).resolve().parent
    root = here.parent.parent  # src/raddle -> checkout root
    pyproject = root / "pyproject.toml"
    try:
        if not pyproject.is_file() or 'name = "raddle"' not in pyproject.read_text(
            encoding="utf-8"
        ):
            return ""  # for example a virtual environment inside someone's repo
        top = subprocess.run(  # nosec B603 B607 # fixed argv, no shell
            ["git", "rev-parse", "--show-toplevel"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        ).stdout.strip()
        if Path(top).resolve() != root.resolve():
            return ""
        dirty = subprocess.run(  # nosec B603 B607 # fixed argv, no shell
            ["git", "status", "--porcelain", "--untracked-files=no"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        ).stdout.strip()
        if dirty:
            return ""  # the build is not the commit
        head = subprocess.run(  # nosec B603 B607 # fixed argv, no shell
            ["git", "rev-parse", "HEAD"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""
    return head if _SHA.fullmatch(head) else ""


def current() -> Build:
    return Build(__version__, _install_record() or _checkout_revision())


def link(build: Build) -> str:
    """The build as Markdown: ``[Raddle](site) vX.Y.Z ([`sha`](commit))``."""
    text = f"[Raddle]({SITE}) v{build.version}"
    if build.revision:
        text += (
            f" ([`{build.short}`](https://github.com/{REPOSITORY}/commit/"
            f"{build.revision}))"
        )
    return text


def plain(build: Build) -> str:
    text = f"Raddle v{build.version}"
    return text + (f" ({build.short})" if build.revision else "")
