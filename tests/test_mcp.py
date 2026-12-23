"""``apiharvest mcp``: the captured API as agent tools, spoken over the protocol."""

from __future__ import annotations

import json
import secrets
import subprocess
import sys
from pathlib import Path
from typing import Any

from apiharvest.emit.sdk import Tool
from apiharvest.live.mcp import Server
from tests.conftest import entry, write_har
from tests.fake_site import Site


def _talk(args: list[str], *messages: dict[str, Any]) -> tuple[list[dict[str, Any]], str]:
    lines = "".join(json.dumps(m) + "\n" for m in messages) + "not json\n"
    done = subprocess.run(
        [sys.executable, "-m", "apiharvest", "mcp", *args],
        input=lines, capture_output=True, text=True, encoding="utf-8", timeout=60, check=True,
    )  # fmt: skip
    return [json.loads(line) for line in done.stdout.splitlines()], done.stderr


def _request(number: int, method: str, **params: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": number, "method": method, "params": params}


def _capture(site: Site, path: Path, token: str) -> Path:
    bearer = {"Authorization": f"Bearer {token}"}
    return write_har(
        path,
        entry("GET", f"{site.base}/api/me", headers=bearer,
              response={"id": "usr_1a2b3c4d", "name": "Someone"}),
        entry("GET", f"{site.base}/api/admin", headers=bearer, status=200, response={"ok": True}),
        entry("GET", f"{site.base}/api/logout", headers=bearer, response={"ok": True}),
        entry("POST", f"{site.base}/api/notes", headers=bearer, request={"text": "hello"},
              response={"saved": True}),
    )  # fmt: skip


def test_an_agent_lists_and_calls_the_reads(site: Site, tmp_path: Path) -> None:
    token = secrets.token_hex(24)
    site.tokens.add(token)
    capture = _capture(site, tmp_path / "c.har", token)
    answers, log = _talk(
        [str(capture)],
        _request(1, "initialize", protocolVersion="2025-06-18", capabilities={}),
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        _request(2, "tools/list"),
        _request(3, "tools/call", name="get_me", arguments={}),
        _request(4, "tools/call", name="list_nothing", arguments={}),
        _request(5, "tools/call", name="create_note", arguments={"text": "x"}),
        _request(6, "nope"),
    )
    by_id = {a["id"]: a for a in answers}
    assert by_id[1]["result"]["protocolVersion"] == "2025-06-18"
    tools = {t["name"]: t for t in by_id[2]["result"]["tools"]}
    assert "get_me" in tools and tools["get_me"]["annotations"]["readOnlyHint"]
    # Writes, and a GET that signs out, are not offered.
    assert not any("note" in name or "logout" in name for name in tools), tools
    assert token not in json.dumps(by_id[2])
    me = by_id[3]["result"]
    assert not me["isError"] and json.loads(me["content"][0]["text"])["name"] == "Someone"
    assert by_id[4]["error"]["code"] == -32602
    assert by_id[5]["error"]["code"] == -32602 and site.notes == []
    assert by_id[6]["error"]["code"] == -32601
    assert answers[-1]["error"]["code"] == -32700
    assert "--allow-writes" in log and token not in log


def test_a_refused_call_says_why(site: Site, tmp_path: Path) -> None:
    capture = _capture(site, tmp_path / "c.har", secrets.token_hex(24))  # an expired token
    answers, _ = _talk([str(capture)], _request(1, "tools/call", name="get_me", arguments={}))
    result = answers[0]["result"]
    assert result["isError"] and result["content"][0]["text"].startswith("401 ")


def test_writes_are_offered_only_when_allowed(site: Site, tmp_path: Path) -> None:
    token = secrets.token_hex(24)
    site.tokens.add(token)
    capture = _capture(site, tmp_path / "c.har", token)
    answers, _ = _talk([str(capture), "--allow-writes"], _request(1, "tools/list"))
    tools = {t["name"]: t for t in answers[0]["result"]["tools"]}
    write = next(t for name, t in tools.items() if "note" in name)
    assert not write["annotations"]["readOnlyHint"]
    assert write["inputSchema"]["properties"]["text"]["type"] == "string"
    assert write["inputSchema"]["required"] == ["text"]
    answers, _ = _talk(
        [str(capture), "--allow-writes"],
        _request(1, "tools/call", name=write["name"], arguments={"text": "from an agent"}),
    )
    assert not answers[0]["result"]["isError"] and site.notes == ["from an agent"]


def test_an_error_is_an_answer_not_a_crash() -> None:
    class Client:
        def boom(self) -> None:
            raise LookupError("call list_things(...) first")

    server = Server([Tool("boom", "GET /boom", "d", {"type": "object"}, False)], Client())
    answer = server.handle(_request(1, "tools/call", name="boom"))
    assert answer is not None
    result: Any = answer["result"]
    assert result["isError"] and "list_things" in result["content"][0]["text"]
    assert server.handle({"jsonrpc": "2.0", "method": "notifications/cancelled"}) is None
    assert server.handle([1]) is not None
