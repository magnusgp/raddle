"""Install the bundled provider-neutral acceleration skill into a local project."""

import json
import os
import re
import shutil
import subprocess  # nosec B404 # intentional native runtime/probe execution
import sys
from importlib.resources import files
from importlib.resources.abc import Traversable
from pathlib import Path


def project_root(start: Path) -> Path:
    for path in (start.resolve(), *start.resolve().parents):
        if any(
            (path / marker).exists()
            for marker in (".git", "pyproject.toml", "package.json")
        ):
            return path
    raise ValueError("project root is ambiguous; pass --target PROJECT_ROOT")


def init(target: Path | None, agent: str | None, dry_run: bool = False) -> str:
    root = project_root(Path.cwd()) if target is None else target.resolve()
    if not root.is_dir():
        raise ValueError(f"target is not a directory: {root}")
    if agent is None:
        codex = (root / ".agents").exists() or (root / ".codex").exists()
        claude = (root / ".claude").exists()
        if codex and claude:
            raise ValueError(
                "agent target is ambiguous; pass --agent codex or --agent claude"
            )
        agent = "claude" if claude else "codex"
    if agent not in ("codex", "claude"):
        raise ValueError("supported runtimes: codex, claude")
    folder = (
        root
        / (".agents" if agent == "codex" else ".claude")
        / "skills"
        / "raddle-accelerate"
    )
    source = files("raddle").joinpath("skills", "raddle-accelerate")

    def resources(directory: Traversable, prefix: str = "") -> dict[str, bytes]:
        result: dict[str, bytes] = {}
        for entry in sorted(directory.iterdir(), key=lambda item: item.name):
            name = prefix + entry.name
            if entry.is_dir():
                result.update(resources(entry, name + "/"))
            else:
                result[name] = entry.read_bytes()
        return result

    contents = resources(source)
    for name in contents:
        path = folder / name
        if any(part.is_symlink() for part in (path, *path.parents) if part != root):
            raise ValueError(f"refusing to install through a symlink: {path}")
        if any(part.exists() and not part.is_dir() for part in path.parents):
            raise ValueError(f"refusing to replace an installed directory: {path}")
    conflicts = [
        folder / name
        for name, content in contents.items()
        if (folder / name).exists()
        and (not (folder / name).is_file() or (folder / name).read_bytes() != content)
    ]
    if conflicts:
        raise ValueError(
            "refusing to overwrite modified file(s): " + ", ".join(map(str, conflicts))
        )
    written = []
    for name, content in contents.items():
        path = folder / name
        if not path.exists():
            written.append(path)
            if not dry_run:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)
    action = "Would write" if dry_run else "Wrote"
    details = (
        "\n".join(f"{action}: {path}" for path in written)
        or f"Already installed: {folder}"
    )
    return (
        f"{details}\n\n"
        "Next: trace one workload and approve its target before profiling.\n"
        "Review the acceleration plan before candidate work in an isolated worktree.\n"
        "Source and data stay in your environment; no upload to Raddle is required.\n"
        f"\nOptional kickoff prompt:\n{contents['KICKOFF.md'].decode('utf-8')}"
    )


# Runtime configuration stays in the runtime; this file stores launch overrides only.
def config_path(root: Path) -> Path:
    path = root / ".raddle" / "agent.json"
    if any(p.is_symlink() for p in (path, *path.parents) if p != root):
        raise ValueError("refusing agent configuration through a symlink")
    return path


def discover() -> list[str]:
    return [name for name in ("codex", "claude") if shutil.which(name)]


def runtime_help(agent: str) -> str:
    binary = shutil.which(agent)
    if binary is None:
        raise ValueError(
            f"{agent} is unavailable; install it and authenticate separately"
        )
    try:
        result = subprocess.run(  # nosec B603 # fixed flags, argv list, no shell
            [binary, "--help"], capture_output=True, text=True, timeout=10, check=True
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError(f"cannot inspect {agent}; run {agent} --help") from error
    return result.stdout


def models(agent: str) -> dict[str, list[str]]:
    """Read Codex's own cached catalog; never invent model identifiers."""
    if agent != "codex":
        return {}
    home = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex")))
    try:
        catalog = json.loads((home / "models_cache.json").read_text())
        return {
            item["slug"]: [
                level["effort"] for level in item["supported_reasoning_levels"]
            ]
            for item in catalog["models"]
            if item.get("visibility") == "list"
        }
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def validate_config(config: object, *, capabilities: bool = True) -> dict[str, str]:
    if not isinstance(config, dict) or set(config) != {
        "agent",
        "backend",
        "model",
        "effort",
    }:
        raise ValueError(
            "invalid .raddle/agent.json; review or delete it, then run raddle"
        )
    if any(not isinstance(value, str) for value in config.values()):
        raise ValueError("agent configuration values must be strings")
    result: dict[str, str] = dict(config)
    agent, backend, model, effort = (
        result[k] for k in ("agent", "backend", "model", "effort")
    )
    if agent not in ("codex", "claude"):
        raise ValueError("supported runtimes: codex, claude")
    if backend != "default":
        raise ValueError(
            f"{agent}/{backend} is unsupported in v0.10.0; configure your runtime "
            "backend separately and select default to inherit it"
        )
    if model and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,199}", model) is None:
        raise ValueError(
            "invalid model identifier; secrets and options are not allowed"
        )
    if effort not in ("", "low", "medium", "high", "xhigh", "max"):
        raise ValueError("supported effort overrides: low, medium, high, xhigh, max")
    if capabilities:
        help_text = runtime_help(agent)
        if model and ("--model" not in help_text or model not in models(agent)):
            raise ValueError(
                "model is not verified by the runtime catalog; select runtime default. "
                "Claude overrides and uncatalogued provider models are unsupported"
            )
        if effort:
            if agent == "codex":
                if (
                    "--config" not in help_text
                    or not model
                    or effort not in models(agent).get(model, [])
                ):
                    raise ValueError(
                        "Codex effort requires a supporting catalogued model"
                    )
            elif "--effort" not in help_text:
                raise ValueError("this Claude runtime does not support --effort")
    return result


def read_config(root: Path, *, capabilities: bool = True) -> dict[str, str]:
    try:
        data = json.loads(config_path(root).read_text())
    except (OSError, ValueError) as error:
        raise ValueError(
            "agent configuration unavailable; run raddle to choose an agent"
        ) from error
    return validate_config(data, capabilities=capabilities)


def launch_command(root: Path, config: dict[str, str]) -> list[str]:
    config = validate_config(config)
    agent = config["agent"]
    binary = shutil.which(agent)
    if binary is None:
        raise ValueError("configured runtime disappeared from PATH; run raddle doctor")
    folder = (
        root
        / (".agents" if agent == "codex" else ".claude")
        / "skills/raddle-accelerate"
    )
    if not (folder / "SKILL.md").is_file():
        raise ValueError("Raddle skill missing; run raddle to install it")
    prompt = (folder / "KICKOFF.md").read_text(encoding="utf-8")
    command = [binary]
    if config["model"]:
        command += ["--model", config["model"]]
    if config["effort"]:
        command += (
            ["--config", "model_reasoning_effort=" + json.dumps(config["effort"])]
            if agent == "codex"
            else ["--effort", config["effort"]]
        )
    return [*command, prompt]


def start(root: Path, dry_run: bool = False) -> int:
    command = launch_command(root, read_config(root))
    if dry_run:
        print(json.dumps({"cwd": str(root), "argv": command}, indent=2))
        return 0
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise ValueError(
            "raddle start requires an interactive terminal; use --dry-run to inspect"
        )
    return subprocess.call(command, cwd=root)  # nosec B603 # verified argv, no shell
