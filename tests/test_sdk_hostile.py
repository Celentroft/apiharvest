"""A capture is untrusted input: nothing in it may become code in the generated client."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from apiharvest.emit.openapi import to_openapi
from apiharvest.emit.report import CaptureInfo, build_report
from apiharvest.emit.sdk import to_sdk
from apiharvest.ingest.filter import choose
from apiharvest.ingest.har import load_har
from apiharvest.model import build_model
from tests.conftest import entry, write_har

PAYLOADS = [
    '""";PWN();"""',
    '"""\nPWN()\n"""',
    "{PWN()}",
    "}PWN(){",
    "{}",
    "{",
    "}",
    '"); PWN(); ("',
    "\\",
    '\\"""',
    'ends with quotes""',
    '""""',
    "\x00\nPWN()",
]


def _client_for(tmp_path: Path, *entries: dict[str, object]) -> str:
    capture = load_har(write_har(tmp_path / "hostile.har", *entries))
    selection = choose(capture.exchanges, [], True)
    model = build_model(selection.exchanges, context=capture.exchanges)
    document = to_openapi(model)
    info = CaptureInfo("hostile.har", len(capture.exchanges), 0, tuple(selection.others))
    return to_sdk(build_report(model, document, info))


def _assert_inert(source: str) -> None:
    tree = ast.parse(source)  # a payload that breaks the syntax fails here
    compile(source, "client.py", "exec")
    for node in ast.walk(tree):
        assert not (isinstance(node, ast.Name) and node.id == "PWN"), "payload became code"
        assert not (isinstance(node, ast.Attribute) and node.attr == "PWN"), "payload became code"


@pytest.mark.parametrize("payload", PAYLOADS)
def test_hostile_text_stays_text(payload: str, tmp_path: Path) -> None:
    base = "https://s.test"
    source = _client_for(
        tmp_path,
        entry("GET", f"{base}/a/{payload}/b", response={"id": 1}),
        entry("GET", f"{base}/a/{payload}{{x}}", response={"id": 1}),
        entry("GET", f"{base}/q?{payload}=1&k={payload}", response={payload: payload, "id": 2}),
        entry(
            "POST",
            f"{base}/p",
            request={payload: payload, "kind": payload},
            response={"type": payload, "v": [payload]},
            headers={"X-Api-Key": payload, "X-Custom": payload},
        ),
        entry(
            "POST",
            f"{base}/graphql",
            request={"query": f"query Q {{ a(x: {payload}) {payload}", "variables": {payload: 1}},
            response={"data": {"a": 1}},
        ),
        entry(
            "POST",
            f"{base}/rpc",
            request={"jsonrpc": "2.0", "id": 1, "method": payload, "params": {payload: 1}},
            response={"jsonrpc": "2.0", "id": 1, "result": {payload: 1}},
        ),
    )
    _assert_inert(source)


def test_route_starting_with_a_digit(tmp_path: Path) -> None:
    _assert_inert(_client_for(tmp_path, entry("GET", "https://s.test/2fa", response={"a": 1})))


@pytest.mark.parametrize("name", ["token", "timeout", "cookies", "base_url", "self"])
def test_key_named_like_a_client_argument(name: str, tmp_path: Path) -> None:
    key = "k9f3b1c7a5e2d8406b9f3b1c7a5e2d840"
    _assert_inert(
        _client_for(
            tmp_path,
            entry("GET", f"https://s.test/a?{name}={key}", response={"id": 1}),
            entry("GET", "https://s.test/b", headers={f"X-{name}": key}, response={"id": 1}),
        )
    )


@pytest.mark.parametrize("payload", PAYLOADS)
def test_hostile_websocket_route_stays_text(payload: str, tmp_path: Path) -> None:
    socket = entry("GET", f"wss://s.test/live/{payload}", status=101)
    socket["_resourceType"] = "websocket"
    socket["_webSocketMessages"] = [{"type": "send", "opcode": 1, "data": "{}", "time": 1}]
    source = _client_for(tmp_path, socket, entry("GET", "https://s.test/a", response={"id": 1}))
    _assert_inert(source)
