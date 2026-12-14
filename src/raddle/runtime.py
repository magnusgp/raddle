"""Headless turns for supported coding agents.

The guided session runs one agent turn at a time. A turn ends at an approval
gate, the user answers in Raddle, and the next turn resumes the same session.
Each runtime reports structured events. Raddle reads those events and never
inspects credentials.
"""

from __future__ import annotations

import functools
import json
import re
import shutil
import subprocess  # nosec B404 # argv arrays only, no shell
import threading
from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from raddle.permission import Bridge

# Tools the Claude Code agent may use without a prompt. Everything else is denied
# in headless mode, and the agent must work with what remains.
CLAUDE_ALLOWED_TOOLS = (
    "Read",
    "Glob",
    "Grep",
    "Edit",
    "Write",
    "Skill",
    "Bash(uv:*)",
    "Bash(git:*)",
    "Bash(raddle:*)",
    "Bash(python:*)",
    "Bash(python3:*)",
    "Bash(ls:*)",
    "Bash(cat:*)",
    "Bash(mkdir:*)",
    "Bash(cp:*)",
    "Bash(shasum:*)",
)


@dataclass
class Usage:
    """Token counts reported by the runtime. Unreported values stay zero."""

    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    cost_usd: float | None = None

    def add(self, other: Usage) -> None:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cached_tokens += other.cached_tokens
        if other.cost_usd is not None:
            self.cost_usd = (self.cost_usd or 0.0) + other.cost_usd

    @property
    def total(self) -> int:
        return self.input_tokens + self.output_tokens + self.cached_tokens


@dataclass(frozen=True)
class Event:
    kind: str  # session | mode | message | tool | turn_end
    text: str = ""
    tool: str = ""
    session_id: str = ""
    usage: Usage | None = None


@dataclass
class Turn:
    """Everything one agent turn reported."""

    session_id: str = ""
    message: str = ""
    usage: Usage = field(default_factory=Usage)
    tools: Counter[str] = field(default_factory=Counter)
    ok: bool = True
    error: str = ""
    mode: str = ""  # the permission mode that the provider reported, if any


def _int(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _summary(tool: str, arguments: Mapping[str, Any]) -> str:
    for key in ("command", "file_path", "pattern", "path", "skill", "description"):
        value = arguments.get(key)
        if isinstance(value, str) and value:
            return value[:20_000]  # complete; the interface wraps and redacts it
    return ""


@dataclass(frozen=True)
class ToolOption:
    """One setting for what the agent may do without asking."""

    value: str
    label: str
    detail: str


@dataclass(frozen=True)
class Capabilities:
    """What the installed agent says it supports in ``--help``."""

    permission_modes: tuple[str, ...] = ()
    advisor: bool = False


@functools.cache
def capabilities(binary: str, name: str) -> Capabilities:
    """Read the installed agent's own help. Unreadable help means no support."""
    try:
        result = subprocess.run(  # nosec B603 # fixed flags, argv list, no shell
            [binary, "--help"], capture_output=True, text=True, timeout=15, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return Capabilities()
    text = result.stdout
    if name != "claude":
        return Capabilities()
    modes: tuple[str, ...] = ()
    start = text.find("--permission-mode")
    if start >= 0:
        chunk = " ".join(text[start : start + 500].split())
        match = re.search(r"choices: ([^)]*)\)", chunk)
        if match:
            modes = tuple(re.findall(r'"([A-Za-z]+)"', match.group(1)))
    return Capabilities(modes, "--advisor" in text)


CLAUDE_MODES = {
    "acceptEdits": ToolOption(
        "acceptEdits",
        "Accept edits, ask for other tools",
        "Claude edits files in this project. Anything outside the allowlist "
        "opens a dialog in Raddle.",
    ),
    "auto": ToolOption(
        "auto",
        "Claude Auto",
        "Claude decides which actions are safe. Raddle still shows every "
        "request that Claude passes on, and the allowlist still applies.",
    ),
}
CODEX_MODES = {
    "workspace-write": ToolOption(
        "workspace-write",
        "Workspace write",
        "Codex edits this project and runs commands in its sandbox. It never "
        "asks during a turn.",
    ),
    "read-only": ToolOption(
        "read-only",
        "Read only",
        "Codex reads this project and cannot change files. Use it to inspect and plan.",
    ),
}
DEFAULT_MODE = {"claude": "acceptEdits", "codex": "workspace-write"}


def tool_options(name: str, binary: str = "") -> list[ToolOption]:
    """The permission settings that this agent and the installed build support."""
    if name == "codex":
        return list(CODEX_MODES.values())
    found = capabilities(binary, name).permission_modes if binary else ()
    return [option for key, option in CLAUDE_MODES.items() if not found or key in found]


class Runtime:
    name = ""
    label = ""

    def __init__(
        self,
        binary: str,
        model: str = "",
        effort: str = "",
        tool_mode: str = "",
        advisor: str = "",
    ) -> None:
        self.binary = binary
        self.model = model
        self.effort = effort
        self.tool_mode = tool_mode or DEFAULT_MODE.get(self.name, "")
        self.advisor = advisor
        self.advisor_note = ""  # what to show when no Advisor is passed

    def command(self, session_id: str, extra: tuple[str, ...] = ()) -> list[str]:
        raise NotImplementedError

    def parse(self, line: str) -> list[Event]:
        raise NotImplementedError


class ClaudeRuntime(Runtime):
    name = "claude"
    label = "Claude Code"

    def command(self, session_id: str, extra: tuple[str, ...] = ()) -> list[str]:
        argv = [
            self.binary,
            "-p",
            "--output-format",
            "stream-json",
            "--verbose",
            "--permission-mode",
            self.tool_mode,
            "--allowedTools",
            ",".join(CLAUDE_ALLOWED_TOOLS),
        ]
        if session_id:
            argv += ["--resume", session_id]
        if self.model:
            argv += ["--model", self.model]
        if self.effort:
            argv += ["--effort", self.effort]
        if self.advisor:
            argv += ["--advisor", self.advisor]
        return argv + list(extra)

    def parse(self, line: str) -> list[Event]:
        data = _load(line)
        kind = data.get("type")
        if kind == "system" and data.get("subtype") == "init":
            started = [Event("session", session_id=str(data.get("session_id", "")))]
            mode = data.get("permissionMode")
            if isinstance(mode, str) and mode:
                started.append(Event("mode", text=mode))
            return started
        if kind == "assistant":
            events: list[Event] = []
            for block in data.get("message", {}).get("content", []):
                if block.get("type") == "tool_use":
                    arguments = block.get("input", {})
                    events.append(
                        Event(
                            "tool",
                            text=_summary(block.get("name", ""), arguments),
                            tool=str(block.get("name", "")),
                        )
                    )
                elif block.get("type") == "text":
                    events.append(Event("message", text=str(block.get("text", ""))))
            return events
        if kind == "result":
            raw = data.get("usage", {})
            cost = data.get("total_cost_usd")
            usage = Usage(
                input_tokens=_int(raw.get("input_tokens")),
                output_tokens=_int(raw.get("output_tokens")),
                cached_tokens=_int(raw.get("cache_read_input_tokens"))
                + _int(raw.get("cache_creation_input_tokens")),
                cost_usd=float(cost) if isinstance(cost, int | float) else None,
            )
            text = "" if data.get("is_error") else str(data.get("result", ""))
            error = str(data.get("result", "")) if data.get("is_error") else ""
            return [
                Event(
                    "turn_end",
                    text=text or error,
                    session_id=str(data.get("session_id", "")),
                    usage=usage,
                    tool="error" if data.get("is_error") else "",
                )
            ]
        return []


class CodexRuntime(Runtime):
    name = "codex"
    label = "Codex"

    def command(self, session_id: str, extra: tuple[str, ...] = ()) -> list[str]:
        argv = [self.binary, "exec"]
        if session_id:
            argv += ["resume"]
        argv += [
            "--json",
            "--skip-git-repo-check",
            "-c",
            f'sandbox_mode="{self.tool_mode}"',
            "-c",
            'approval_policy="never"',
        ]
        if self.model:
            argv += ["--model", self.model]
        if self.effort:
            argv += ["-c", f'model_reasoning_effort="{self.effort}"']
        if session_id:
            argv += [session_id]
        return [*argv, "-"]

    def parse(self, line: str) -> list[Event]:
        data = _load(line)
        kind = data.get("type")
        if kind == "thread.started":
            return [Event("session", session_id=str(data.get("thread_id", "")))]
        if kind == "item.started" and data.get("item", {}).get("type") == (
            "command_execution"
        ):
            return [
                Event("tool", text=str(data["item"].get("command", "")), tool="shell")
            ]
        if kind == "item.completed" and data.get("item", {}).get("type") == (
            "agent_message"
        ):
            return [Event("message", text=str(data["item"].get("text", "")))]
        if kind == "turn.completed":
            raw = data.get("usage", {})
            usage = Usage(
                input_tokens=_int(raw.get("input_tokens")),
                output_tokens=_int(raw.get("output_tokens")),
                cached_tokens=_int(raw.get("cached_input_tokens")),
            )
            return [Event("turn_end", usage=usage)]
        if kind in ("turn.failed", "error"):
            error = data.get("error", data.get("message", "agent turn failed"))
            text = error.get("message", "") if isinstance(error, dict) else str(error)
            return [Event("turn_end", text=text, tool="error")]
        return []


def _load(line: str) -> dict[str, Any]:
    try:
        data = json.loads(line)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


RUNTIMES: dict[str, type[Runtime]] = {"claude": ClaudeRuntime, "codex": CodexRuntime}


def available() -> list[str]:
    return [name for name in RUNTIMES if shutil.which(name)]


def build(
    name: str,
    model: str = "",
    effort: str = "",
    tool_mode: str = "",
    advisor: str = "",
) -> Runtime:
    binary = shutil.which(name)
    if name not in RUNTIMES or binary is None:
        raise ValueError(
            f"{name} is unavailable; install it and authenticate separately"
        )
    return RUNTIMES[name](binary, model, effort, tool_mode, advisor)


def run_turn(
    runtime: Runtime,
    root: Path,
    prompt: str,
    session_id: str,
    on_event: Callable[[Event], None],
    bridge: Bridge | None = None,
    cancel: threading.Event | None = None,
) -> Turn:
    """Run one turn. The prompt goes to stdin so it never appears in argv.

    With a bridge, Claude Code asks the Raddle terminal before it uses any tool
    outside the fixed allowlist. Setting ``cancel`` stops the turn.
    """
    turn = Turn(session_id=session_id)
    extra = tuple(bridge.arguments()) if bridge and runtime.name == "claude" else ()
    process = subprocess.Popen(  # nosec B603 # fixed argv, no shell
        runtime.command(session_id, extra),
        cwd=root,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    assert process.stdin is not None and process.stdout is not None  # nosec B101
    if cancel is not None:

        def stop() -> None:
            cancel.wait()
            process.terminate()

        threading.Thread(target=stop, daemon=True).start()
    try:
        process.stdin.write(prompt)
        process.stdin.close()
        messages: list[str] = []
        for line in _lines(process.stdout):
            for event in runtime.parse(line):
                on_event(event)
                if event.kind == "session" and event.session_id:
                    turn.session_id = event.session_id
                elif event.kind == "mode":
                    turn.mode = event.text
                elif event.kind == "message" and event.text.strip():
                    messages.append(event.text)
                elif event.kind == "tool":
                    turn.tools[event.tool] += 1
                elif event.kind == "turn_end":
                    if event.usage:
                        turn.usage.add(event.usage)
                    if event.session_id:
                        turn.session_id = event.session_id
                    if event.tool == "error":
                        turn.ok = False
                        turn.error = event.text
                    elif event.text.strip():
                        messages = [event.text]
        turn.message = messages[-1] if messages else ""
    except BaseException:
        process.terminate()
        raise
    finally:
        code = process.wait()
        stopped = cancel is not None and cancel.is_set()
        if cancel is not None:
            cancel.set()  # release the watcher thread
    if stopped and code != 0 and turn.ok:
        turn.ok = False
        turn.error = "Stopped."
        return turn
    if code != 0 and turn.ok:
        turn.ok = False
        turn.error = f"{runtime.label} exited with status {code}"
    if not turn.session_id and turn.ok:
        turn.ok = False
        turn.error = f"{runtime.label} did not report a session"
    return turn


def _lines(stream: Any) -> Iterator[str]:
    for line in stream:
        if line.strip():
            yield line
