"""``apiharvest mcp``: the captured API as the tools of an AI agent.

A Model Context Protocol server over stdin and stdout, one JSON message per line. Each tool is
a method of the generated client. Only reads are offered unless writes are allowed.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from typing import Any, cast

import httpx

from apiharvest import __version__
from apiharvest.emit.sdk import Tool
from apiharvest.live.verify import acts

type Json = dict[str, object]

# Newest first. The messages used here are the same in all of them.
PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
_MAX_TEXT = 60_000  # characters of one answer: an agent's context is not endless
_MAX_ERROR = 1_000
_MAX_NAME = 64


class Server:
    def __init__(self, tools: list[Tool], client: Any, *, allow_writes: bool = False) -> None:
        self.client = client
        self.tools: dict[str, Tool] = {}
        self.hidden = 0
        for tool in tools:
            writes = tool.writes or acts(tool.operation)
            if writes and not allow_writes:
                self.hidden += 1
                continue
            name, number = tool.name[:_MAX_NAME], 2
            while name in self.tools:
                name, number = f"{tool.name[: _MAX_NAME - 4]}_{number}", number + 1
            self.tools[name] = tool

    def serve(self, lines: Iterable[str], write: Callable[[str], None]) -> None:
        """Answer messages until the input ends."""
        for line in lines:
            if not line.strip():
                continue
            try:
                message = cast(object, json.loads(line))
            except ValueError:
                answer = _error(None, -32700, "not JSON")
            else:
                answer = self.handle(message)
            if answer is not None:
                write(json.dumps(answer, ensure_ascii=False) + "\n")

    def handle(self, message: object) -> Json | None:
        """The response to one message; ``None`` for a notification."""
        if not isinstance(message, dict):
            return _error(None, -32600, "not a request")
        request = cast(Json, message)
        if "id" not in request or "method" not in request:
            return None
        identifier, method = request["id"], str(request["method"])
        params = request.get("params")
        given = cast(Json, params) if isinstance(params, dict) else {}
        if method == "initialize":
            wanted = str(given.get("protocolVersion", ""))
            return _result(identifier, {
                "protocolVersion": wanted if wanted in PROTOCOLS else PROTOCOLS[0],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "apiharvest", "version": __version__},
            })  # fmt: skip
        if method == "ping":
            return _result(identifier, {})
        if method == "tools/list":
            return _result(identifier, {"tools": [self._listed(n) for n in self.tools]})
        if method == "tools/call":
            tool = self.tools.get(str(given.get("name")))
            if tool is None:
                return _error(identifier, -32602, f"unknown tool {given.get('name')!r}")
            arguments: object = given.get("arguments") or dict[str, object]()
            if not isinstance(arguments, dict):
                return _error(identifier, -32602, "arguments must be an object")
            return _result(identifier, self._call(tool, cast(Json, arguments)))
        return _error(identifier, -32601, f"unknown method {method}")

    def _listed(self, name: str) -> Json:
        tool = self.tools[name]
        return {
            "name": name,
            "description": tool.description,
            "inputSchema": tool.schema,
            "annotations": {"readOnlyHint": not tool.writes, "openWorldHint": True},
        }

    def _call(self, tool: Tool, arguments: Json) -> Json:
        try:
            result = getattr(self.client, tool.name)(**arguments)
        except httpx.HTTPStatusError as exc:
            response = exc.response
            body = response.text[:_MAX_ERROR]
            return _text(f"{response.status_code} {response.reason_phrase}\n{body}", failed=True)
        except httpx.HTTPError as exc:
            return _text(type(exc).__name__, failed=True)
        except Exception as exc:  # the agent gets the reason, the server keeps serving
            return _text(f"{type(exc).__name__}: {exc}"[:_MAX_ERROR], failed=True)
        if isinstance(result, bytes):
            return _text(f"{len(result):,} bytes of binary data")
        text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
        if len(text) > _MAX_TEXT:
            text = f"{text[:_MAX_TEXT]}\n[cut: {len(text):,} characters in all]"
        return _text(text)


def _text(text: str, *, failed: bool = False) -> Json:
    return {"content": [{"type": "text", "text": text}], "isError": failed}


def _result(identifier: object, result: Json) -> Json:
    return {"jsonrpc": "2.0", "id": identifier, "result": result}


def _error(identifier: object, code: int, message: str) -> Json:
    return {"jsonrpc": "2.0", "id": identifier, "error": {"code": code, "message": message}}
