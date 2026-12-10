"""Ask the user in the Raddle terminal when the agent needs a permission.

Claude Code can hand every permission decision to an MCP tool. Raddle starts a
tiny MCP server (``python -m raddle.permission``) for each turn. The server
forwards each request over a private Unix socket to the terminal, waits for the
user's answer and returns it to Claude Code. Raddle never auto-approves.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import socket
import sys
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

TOOL = "approve"
SERVER = "raddle"
TOOL_REF = f"mcp__{SERVER}__{TOOL}"
_SOCKET_ENV = "RADDLE_PERMISSION_SOCKET"
_TOKEN_ENV = "RADDLE_PERMISSION_TOKEN"  # nosec B105 # env var name, not a secret


@dataclass(frozen=True)
class Request:
    """One permission question from the agent."""

    tool: str
    arguments: dict[str, Any]
    request_id: str = ""

    @property
    def detail(self) -> str:
        return _clean(self._detail())

    def _detail(self) -> str:
        for key in ("command", "file_path", "path", "url", "pattern", "description"):
            value = self.arguments.get(key)
            if isinstance(value, str) and value:
                return value
        return json.dumps(self.arguments, ensure_ascii=False, indent=2)


@dataclass(frozen=True)
class Decision:
    allow: bool
    message: str = ""


def _clean(text: str) -> str:
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", text)


Handler = Callable[[Request], Decision]


class Bridge:
    """The terminal side: a private socket that the MCP server connects to."""

    def __init__(self, handler: Handler) -> None:
        self._handler = handler
        self._token = secrets.token_hex(16)
        base = tempfile.gettempdir()
        if len(base) > 60:  # Unix socket paths are short on macOS
            base = "/tmp"  # nosec B108 # private 0700 directory made below
        self._dir = Path(tempfile.mkdtemp(prefix="rd-", dir=base))
        self._dir.chmod(0o700)
        self.path = str(self._dir / "p.sock")
        self._server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._server.bind(self.path)
        self._server.listen(4)
        self._closed = False
        self._thread = threading.Thread(target=self._accept, daemon=True)
        self._thread.start()

    def mcp_config(self) -> str:
        return json.dumps(
            {
                "mcpServers": {
                    SERVER: {
                        "command": sys.executable,
                        "args": ["-m", "raddle.permission"],
                        "env": {_SOCKET_ENV: self.path, _TOKEN_ENV: self._token},
                    }
                }
            }
        )

    def arguments(self) -> list[str]:
        return ["--mcp-config", self.mcp_config(), "--permission-prompt-tool", TOOL_REF]

    def close(self) -> None:
        self._closed = True
        try:
            self._server.close()
        finally:
            shutil.rmtree(self._dir, ignore_errors=True)

    def _accept(self) -> None:
        while not self._closed:
            try:
                connection, _ = self._server.accept()
            except OSError:
                return
            threading.Thread(
                target=self._serve, args=(connection,), daemon=True
            ).start()

    def _serve(self, connection: socket.socket) -> None:
        with connection, connection.makefile("rw", encoding="utf-8") as stream:
            try:
                message = json.loads(stream.readline())
                if not secrets.compare_digest(
                    str(message.get("token", "")), self._token
                ):
                    reply: dict[str, Any] = {"allow": False, "message": "Bad token."}
                else:
                    request = Request(
                        tool=str(message.get("tool", "")),
                        arguments=dict(message.get("input") or {}),
                        request_id=str(message.get("id", "")),
                    )
                    decision = self._handler(request)
                    reply = {"allow": decision.allow, "message": decision.message}
            except (ValueError, OSError, TypeError):
                reply = {
                    "allow": False,
                    "message": "Raddle could not read the request.",
                }
            try:
                stream.write(json.dumps(reply) + "\n")
                stream.flush()
            except OSError:
                return


# --- MCP server side (runs in a child process started by Claude Code) ---------


def _ask(arguments: dict[str, Any]) -> dict[str, Any]:
    path = os.environ.get(_SOCKET_ENV, "")
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.connect(path)
            stream = client.makefile("rw", encoding="utf-8")
            stream.write(
                json.dumps(
                    {
                        "token": os.environ.get(_TOKEN_ENV, ""),
                        "tool": arguments.get("tool_name", ""),
                        "input": arguments.get("input", {}),
                        "id": arguments.get("tool_use_id", ""),
                    }
                )
                + "\n"
            )
            stream.flush()
            reply = json.loads(stream.readline())
    except (OSError, ValueError):
        reply = {"allow": False, "message": "Raddle terminal is not reachable."}
    if reply.get("allow"):
        return {"behavior": "allow", "updatedInput": arguments.get("input", {})}
    return {
        "behavior": "deny",
        "message": str(reply.get("message") or "The user denied this action."),
    }


def handle(message: dict[str, Any]) -> dict[str, Any] | None:
    """Answer one JSON-RPC message. Notifications get no answer."""
    method = message.get("method")
    ident = message.get("id")
    if ident is None:
        return None
    result: dict[str, Any]
    if method == "initialize":
        params = message.get("params") or {}
        result = {
            "protocolVersion": params.get("protocolVersion", "2024-11-05"),
            "capabilities": {"tools": {}},
            "serverInfo": {"name": SERVER, "version": "1"},
        }
    elif method == "tools/list":
        result = {
            "tools": [
                {
                    "name": TOOL,
                    "description": "Ask the Raddle user to approve a tool call.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "tool_name": {"type": "string"},
                            "input": {"type": "object"},
                            "tool_use_id": {"type": "string"},
                        },
                        "required": ["tool_name", "input"],
                    },
                }
            ]
        }
    elif method == "tools/call":
        arguments = (message.get("params") or {}).get("arguments") or {}
        result = {"content": [{"type": "text", "text": json.dumps(_ask(arguments))}]}
    elif method == "ping":
        result = {}
    else:
        return {
            "jsonrpc": "2.0",
            "id": ident,
            "error": {"code": -32601, "message": "Method not found"},
        }
    return {"jsonrpc": "2.0", "id": ident, "result": result}


def serve(source: TextIO, sink: TextIO) -> None:
    for line in source:
        if not line.strip():
            continue
        try:
            reply = handle(json.loads(line))
        except ValueError:
            continue
        if reply is not None:
            sink.write(json.dumps(reply) + "\n")
            sink.flush()


if __name__ == "__main__":  # pragma: no cover - started by the agent
    serve(sys.stdin, sys.stdout)
