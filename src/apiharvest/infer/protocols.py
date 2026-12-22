"""Split single-URL protocols into one call per operation.

GraphQL and JSON-RPC send everything to one URL, so routes say nothing: the operation name in
the body does. Each call gets ``protocol`` and ``operation`` set, batches become several calls,
and GraphQL requests sent as GET query strings are turned into bodies.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import replace
from typing import cast

from apiharvest.ingest.har import Body, Exchange

_DOCUMENT = re.compile(r"^\s*(?:#[^\n]*\n\s*)*(query\b|mutation\b|subscription\b|fragment\b|\{)")
_NAMED = re.compile(r"\b(?:query|mutation|subscription)\s+([_A-Za-z][_0-9A-Za-z]*)")
_ROOT_FIELD = re.compile(r"\{\s*(?:\w+\s*:\s*)?([_A-Za-z]\w*)")
_NAME = re.compile(r"^[_A-Za-z][_0-9A-Za-z]{0,79}$")
_METHOD = re.compile(r"^[A-Za-z_$][\w.$:/-]{0,79}$")
# Names are code identifiers. These shapes are data instead and never reach the output.
_DATA_LIKE = re.compile(r"\d{5,}|[0-9a-fA-F]{24,}")
_GRAPHQL_QUERY_PARAMS = ("query", "operationName", "variables", "extensions")


def expand(exchanges: Sequence[Exchange]) -> list[Exchange]:
    """One entry per GraphQL operation or JSON-RPC call; other exchanges unchanged."""
    result: list[Exchange] = []
    for exchange in exchanges:
        if exchange.protocol != "http":
            result.append(exchange)
            continue
        result.extend(_graphql(exchange) or _jsonrpc(exchange) or [exchange])
    return result


def _graphql(exchange: Exchange) -> list[Exchange]:
    graphql_path = "graphql" in exchange.path.lower() or exchange.path.lower().endswith("/gql")
    if exchange.method == "GET":
        payload = _from_query(exchange) if graphql_path else None
        if payload is None:
            return []
        rest = tuple((n, v) for n, v in exchange.query if n not in _GRAPHQL_QUERY_PARAMS)
        return [_operation_call(replace(exchange, query=rest), payload, exchange.response_body)]
    if exchange.request_body is None:
        return []
    value = exchange.request_body.value
    batch = cast(list[object], value) if isinstance(value, list) else [value]
    if not batch or not all(_is_graphql(item, graphql_path) for item in batch):
        return []
    return [
        _operation_call(exchange, cast(dict[str, object], item), answer)
        for item, answer in zip(batch, _answers(exchange, len(batch)), strict=True)
    ]


def _is_graphql(item: object, graphql_path: bool) -> bool:
    if not isinstance(item, dict):
        return False
    payload = cast(dict[str, object], item)
    query = payload.get("query")
    if isinstance(query, str):
        return _DOCUMENT.match(query) is not None
    extensions = payload.get("extensions")  # persisted queries carry only a hash
    if isinstance(extensions, dict) and "persistedQuery" in cast(dict[str, object], extensions):
        return True
    return graphql_path and isinstance(payload.get("operationName"), str)


def _from_query(exchange: Exchange) -> dict[str, object] | None:
    params = dict(exchange.query)
    payload: dict[str, object] = {}
    for name in ("query", "operationName"):
        if params.get(name):
            payload[name] = params[name]
    for name in ("variables", "extensions"):
        try:
            payload[name] = json.loads(params[name])
        except (KeyError, ValueError, RecursionError):
            continue
    return payload if _is_graphql(payload, True) else None


def _operation_call(
    exchange: Exchange, payload: dict[str, object], answer: Body | None
) -> Exchange:
    return replace(
        exchange,
        protocol="graphql",
        operation=graphql_name(payload),
        request_body=Body(payload),
        request_mime="application/json",
        response_body=answer,
    )


def graphql_name(payload: dict[str, object]) -> str:
    """``operationName``, else the name in the document, else its first root field."""
    query = payload.get("query")
    document = query if isinstance(query, str) else ""
    candidates = [payload.get("operationName")]
    named = _NAMED.search(document)
    root = _ROOT_FIELD.search(document)
    candidates.append(named.group(1) if named else None)
    candidates.append(root.group(1) if root else None)
    for name in candidates:
        if isinstance(name, str) and _NAME.match(name) and not _DATA_LIKE.search(name):
            return name
    return "persisted" if not document else "anonymous"


def _jsonrpc(exchange: Exchange) -> list[Exchange]:
    if exchange.method != "POST" or exchange.request_body is None:
        return []
    value = exchange.request_body.value
    batch = cast(list[object], value) if isinstance(value, list) else [value]
    calls: list[dict[str, object]] = []
    for item in batch:
        if not isinstance(item, dict):
            return []
        call = cast(dict[str, object], item)
        method = call.get("method")
        if "jsonrpc" not in call or not isinstance(method, str):
            return []
        calls.append(call)
    if not calls:
        return []
    answers = _answers(exchange, len(calls), [c.get("id") for c in calls])
    return [
        replace(
            exchange,
            protocol="jsonrpc",
            operation=_method_name(str(call["method"])),
            request_body=Body(call),
            response_body=answer,
        )
        for call, answer in zip(calls, answers, strict=True)
    ]


def _method_name(method: str) -> str:
    return method if _METHOD.match(method) and not _DATA_LIKE.search(method) else "unknown"


def _answers(exchange: Exchange, count: int, ids: list[object] | None = None) -> list[Body | None]:
    """The response of each call of a batch: matched by ``id`` when possible, else by order."""
    body = exchange.response_body
    if body is None:
        return [None] * count
    value = body.value
    if not isinstance(value, list):
        return [body] if count == 1 else [None] * count
    items = cast(list[object], value)
    by_id: dict[str, object] = {}
    for item in items:
        if isinstance(item, dict) and "id" in item:
            by_id[repr(cast(dict[str, object], item)["id"])] = cast(object, item)
    result: list[Body | None] = []
    for index in range(count):
        key = repr(ids[index]) if ids else ""
        if key in by_id:
            result.append(Body(by_id[key]))
        else:
            result.append(Body(items[index]) if index < len(items) else None)
    return result
