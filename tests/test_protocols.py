import json
from typing import Any

import pytest
from openapi_spec_validator import validate

from apiharvest.emit.openapi import dump, to_openapi
from apiharvest.infer.protocols import expand, graphql_name
from apiharvest.ingest.filter import choose, select
from apiharvest.ingest.formats import decode, multipart
from apiharvest.ingest.har import parse_har
from apiharvest.model import build_model
from apiharvest.patterns import FileData
from tests.conftest import entry, har

GQL = "https://api.s.test/graphql"


def model_of(*entries: Any):  # type: ignore[no-untyped-def]
    return build_model(select(parse_har(har(*entries)).exchanges))


def test_graphql_splits_by_operation_and_batches() -> None:
    model = model_of(
        entry("POST", GQL, request={"query": "query GetUser { user { id } }"},
              response={"data": {"user": {"id": 1}}}),
        entry("POST", GQL, request=[{"query": "{ cart { n } }"}, {"operationName": "Pay",
              "query": "mutation Pay { pay }"}],
              response=[{"data": {"cart": {"n": 2}}}, {"data": {"pay": True}}]),
    )  # fmt: skip
    assert [op.key for op in model.operations] == [
        "POST /graphql#GetUser", "POST /graphql#Pay", "POST /graphql#cart",
    ]  # fmt: skip
    assert model.requests == 2
    document: Any = to_openapi(model)
    validate(document)
    assert document["paths"]["/graphql#Pay"]["post"]["x-graphql-operation"] == "Pay"


def test_graphql_over_get_and_data_like_names() -> None:
    exchanges = expand(parse_har(har(
        entry("GET", GQL + "?query=%7Bme%7Bid%7D%7D&variables=%7B%7D", response={"data": {}}),
    )).exchanges)  # fmt: skip
    assert exchanges[0].operation == "me"
    assert exchanges[0].query == ()
    assert graphql_name({"operationName": "u_8f14e45fceea167a5a36dedd4bea2543"}) == "persisted"


def test_jsonrpc_splits_by_method_and_matches_batch_ids() -> None:
    model = model_of(
        entry("POST", "https://api.s.test/rpc",
              request=[{"jsonrpc": "2.0", "id": 1, "method": "a_get"},
                       {"jsonrpc": "2.0", "id": 2, "method": "b_get"}],
              response=[{"jsonrpc": "2.0", "id": 2, "result": "text"},
                        {"jsonrpc": "2.0", "id": 1, "result": 5}]),
    )  # fmt: skip
    report: Any = to_openapi(model)
    first = model.operations[0]
    assert first.key == "POST /rpc#a_get"
    assert first.responses[200].body is not None
    assert first.responses[200].body.properties["result"].types["integer"] == 1
    validate(report)


def test_websocket_channel_is_modelled_and_kept_next_to_the_api_host() -> None:
    socket = entry("GET", "wss://ws.s.test/live", status=101)
    socket["_resourceType"] = "websocket"
    socket["_webSocketMessages"] = [
        {"type": "send", "opcode": 1, "data": json.dumps({"type": "sub", "id": 1})},
        {"type": "receive", "opcode": 1, "data": '42["price",{"v":3}]'},
        {"type": "receive", "opcode": 1, "data": "3"},
    ]
    exchanges = parse_har(har(entry("GET", "https://api.s.test/a", response={"x": 1}), socket))
    selection = choose(exchanges.exchanges)
    assert selection.hosts == ["api.s.test", "ws.s.test"]
    model = build_model(selection.exchanges)
    channel = next(op for op in model.operations if op.method == "WS")
    assert (channel.sent, channel.received) == (1, 1)
    document: Any = to_openapi(model)
    validate(document)
    assert "/live" not in document["paths"]
    assert "ws" in document["x-websockets"]["/live"]
    assert all(s["url"].startswith("https") for s in document["servers"])


def test_socket_values_never_reach_the_spec() -> None:
    socket = entry("GET", "wss://s.test/live", status=101)
    socket["_webSocketMessages"] = [
        {"type": "send", "opcode": 1, "data": json.dumps({"token": "SECRET-aaaa1111bbbb"})}
    ]
    assert "SECRET" not in dump(to_openapi(model_of(socket)), "json")


def test_event_stream_schema_describes_one_event() -> None:
    model = model_of(entry("GET", "https://s.test/events", response_mime="text/event-stream",
                           response_text='data: {"n": 1}\n\ndata: {"n": 2}\n\n'))  # fmt: skip
    op = model.operations[0]
    assert op.events == 2
    assert op.responses[200].body is not None
    assert op.responses[200].body.types["object"] == 2


@pytest.mark.parametrize(
    ("text", "mime", "expected"),
    [
        (')]}\',\n{"a": 1}', "application/json", {"a": 1}),
        ('{"a":1}\n{"a":2}', "application/x-ndjson", [{"a": 1}, {"a": 2}]),
        ('{"a":1}\n{"a":2}', "text/plain", [{"a": 1}, {"a": 2}]),
        ('cb({"a": 1});', "application/javascript", {"a": 1}),
        ("<r a='1'><i>x</i><i>y</i></r>", "application/xml", {"r": {"@a": "1", "i": ["x", "y"]}}),
        ("var x = 1;", "application/javascript", None),
        ("<!DOCTYPE r [<!ENTITY a 'b'>]><r>&a;</r>", "text/xml", None),
    ],
)
def test_decode(text: str, mime: str, expected: object) -> None:
    decoded = decode(text, mime)
    assert (decoded.value if decoded else None) == expected


def test_multipart_keeps_names_and_never_file_contents() -> None:
    body = ('--B\r\nContent-Disposition: form-data; name="t"\r\n\r\nhi\r\n'
            '--B\r\nContent-Disposition: form-data; name="f"; filename="me.png"\r\n\r\nDATA\r\n'
            "--B--\r\n")  # fmt: skip
    fields = multipart(body, "multipart/form-data; boundary=B")
    assert fields is not None
    assert fields["t"] == "hi"
    assert isinstance(fields["f"], FileData)
    assert fields["f"] == ""


def test_multipart_request_has_a_binary_field() -> None:
    model = model_of(entry("POST", "https://s.test/up", response={"ok": True}, request="x",
                           request_mime="multipart/form-data; boundary=B"))  # fmt: skip
    assert model.operations[0].body is None  # not a multipart payload: nothing invented


def test_protobuf_calls_are_kept() -> None:
    item = entry("GET", "https://s.test/sync", response_mime="application/x-protobuf")
    item["_resourceType"] = "fetch"
    assert [op.key for op in model_of(item).operations] == ["GET /sync"]
