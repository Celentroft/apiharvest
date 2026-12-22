"""Render an :class:`ApiModel` as an OpenAPI 3.1 document.

Captured values are kept out of the output: no examples, no header values, no bodies.
Path segments and object keys that look like ids, emails or tokens are templated. The
only observed strings that can appear are vocabulary-like enum values and union tags
(``--no-enums`` removes them).

Object schemas are hoisted into ``components/schemas`` with names taken from the routes
(``GET /users/{user_id}`` -> ``User``); identical shapes share one component.
"""

from __future__ import annotations

import json
import re
from dataclasses import replace
from http import HTTPStatus
from typing import cast

import yaml

from apiharvest import __version__
from apiharvest.infer.flow import ANY, ITEM
from apiharvest.infer.paths import split_path, template_params
from apiharvest.infer.schema import DEFAULT_OPTIONS, InferOptions, Schema, without_enums
from apiharvest.model import ApiModel, Operation
from apiharvest.naming import pascal, singular, snake

_VERBS = {"POST": "create", "PUT": "replace", "PATCH": "update", "DELETE": "delete"}
_SKIP_SEGMENTS = re.compile(r"^(api|rest|v\d+(\.\d+)*|\d{1,2})$", re.IGNORECASE)
REF_PREFIX = "#/components/schemas/"


def to_openapi(
    model: ApiModel,
    *,
    title: str | None = None,
    version: str = "1.0.0",
    options: InferOptions = DEFAULT_OPTIONS,
    components: bool = True,
) -> dict[str, object]:
    options = replace(options, ids=model.ids)
    registry = Components(enabled=components)
    paths: dict[str, dict[str, object]] = {}
    used_ids: set[str] = set()
    tags: dict[str, None] = {}
    multi_host = len(model.servers) > 1
    # Name schemas from the most telling routes first: ``GET /users/{id}`` gets ``User``,
    # list items and other variants then reuse it or get a suffix. Output keeps route order.
    rendered: dict[str, dict[str, object]] = {}
    # /market next to /market/{market_id} is a listing even when it returns an object.
    collections = frozenset(t.rsplit("/", 1)[0] for t in model.paths if t.endswith("}"))
    for operation in sorted(model.operations, key=_naming_priority):
        rendered[operation.key] = _operation(
            operation, options, used_ids, registry, operation.template in collections
        )
    sockets: dict[str, dict[str, object]] = {}  # OpenAPI has no WebSocket: an extension
    for operation in model.operations:
        tags[_tag(operation)] = None
        if operation.protocol == "ws":
            sockets[operation.template] = {
                "ws": rendered[operation.key],
                "servers": [{"url": origin} for origin in operation.origins],
            }
            continue
        item = paths.setdefault(operation.template, {})
        item[operation.method.lower()] = rendered[operation.key]
        if multi_host:
            servers = cast(list[dict[str, str]], item.setdefault("servers", []))
            for origin in operation.origins:
                if {"url": origin} not in servers:
                    servers.append({"url": origin})

    _describe_chains(model, rendered)
    host = model.servers[0].split("://", 1)[-1] if model.servers else "captured"
    document: dict[str, object] = {
        "openapi": "3.1.0",
        "info": {
            "title": title or f"{host} API",
            "version": version,
            "description": (
                f"Inferred by apiharvest {__version__} from {model.requests} captured "
                "requests. Review before relying on it: only observed behaviour is described."
            ),
        },
        "servers": [{"url": url} for url in model.servers if not url.startswith("ws")],
        "tags": [{"name": t} for t in tags],
        "paths": paths,
    }
    if sockets:
        document["x-websockets"] = sockets
    component_section: dict[str, object] = {}
    if registry.schemas:
        component_section["schemas"] = registry.schemas
    if model.auth:
        component_section["securitySchemes"] = {
            scheme_id: scheme.openapi() for scheme_id, scheme in model.auth.items()
        }
    if component_section:
        document["components"] = component_section
    return document


def _tag(op: Operation) -> str:
    if op.protocol == "ws":
        return "websocket"
    if op.protocol in ("graphql", "jsonrpc"):
        return op.protocol
    return tag_for(op.route)


def _describe_chains(model: ApiModel, rendered: dict[str, dict[str, object]]) -> None:
    """``x-needs`` on the endpoint that takes a value, OpenAPI ``links`` on the one giving it."""
    for consumer, needs in model.needs.items():
        target = rendered[consumer]
        target["x-needs"] = [
            {
                "in": need.location,
                "name": need.name,
                "from": need.source.label,
                "take": need.source.take,
                "seen": need.seen,
                "calls": need.calls,
            }
            for need in needs
        ]
        for need in needs:
            pointer = _pointer(need.source.path)
            producer = rendered.get(need.source.operation or "")
            in_link = need.location in ("path", "query", "header")
            if producer is None or need.source.kind != "json" or not in_link or pointer is None:
                continue
            responses = cast(dict[str, dict[str, object]], producer["responses"])
            success = next((r for s, r in responses.items() if s.startswith("2")), None)
            if success is None:
                continue
            links = cast(dict[str, dict[str, object]], success.setdefault("links", {}))
            operation_name = str(target["operationId"])
            link = links.setdefault(operation_name, {"operationId": operation_name})
            parameters = cast(dict[str, str], link.setdefault("parameters", {}))
            parameters[f"{need.location}.{need.name}"] = f"$response.body#{pointer}"


def _pointer(path: tuple[str, ...]) -> str | None:
    """A JSON pointer to the first matching value, or ``None`` when a key is data."""
    if ANY in path:
        return None
    parts = ["0" if p == ITEM else p.replace("~", "~0").replace("/", "~1") for p in path]
    return "".join(f"/{p}" for p in parts)


def _naming_priority(op: Operation) -> int:
    on_item = op.template.endswith("}")
    if op.method == "GET":
        return 0 if on_item else 1
    return 2


def dump(document: dict[str, object], fmt: str) -> str:
    if fmt == "json":
        return json.dumps(document, indent=2, ensure_ascii=False) + "\n"
    return yaml.safe_dump(document, sort_keys=False, allow_unicode=True, width=100)


# -- naming ------------------------------------------------------------------------------


def _words(template: str) -> list[str]:
    words = [
        snake(s)
        for s in split_path(template)
        if not s.startswith("{") and not _SKIP_SEGMENTS.match(s)
    ]
    return [w for w in words if w]


def operation_id(method: str, template: str, returns_array: bool = False) -> str:
    segments = split_path(template)
    on_item = bool(segments) and segments[-1].startswith("{")
    words = _words(template) or ["root"]
    if method == "GET":
        listing = returns_array and not on_item
        verb = "list" if listing else "get"
        last = words[-1] if listing else singular(words[-1])
    else:
        verb = _VERBS.get(method, method.lower())
        last = singular(words[-1])
    return "_".join([verb, *(singular(w) for w in words[:-1]), last])


def resource_name(template: str) -> str:
    """``/v1/order-items/{id}`` -> ``OrderItem``."""
    words = _words(template)
    return pascal(singular(words[-1])) if words else "Root"


def tag_for(template: str) -> str:
    words = _words(template)
    return words[0] if words else "root"


def summary_for(op_id: str) -> str:
    text = re.sub(r"_\d+$", "", op_id).replace("_", " ")
    return text[:1].upper() + text[1:]


# -- components ----------------------------------------------------------------------------


class Components:
    """Hoists object schemas into named components, deduplicating identical shapes."""

    def __init__(self, enabled: bool = True) -> None:
        self.enabled = enabled
        self.schemas: dict[str, Schema] = {}
        self._names: dict[str, str] = {}  # canonical JSON -> component name

    def hoist(
        self, schema: Schema, name: str, top: bool = True, fallback: str | None = None
    ) -> Schema:
        """``fallback`` names the schema when ``name`` is taken by a different shape."""
        if not self.enabled:
            return schema
        schema = self._hoist_children(schema, name)
        properties = schema.get("properties")
        is_record = schema.get("type") == "object" and isinstance(properties, dict)
        if is_record and (top or len(cast(dict[str, object], properties)) >= 2):
            return {"$ref": REF_PREFIX + self._register(schema, name, fallback)}
        return schema

    def _hoist_children(self, schema: Schema, name: str) -> Schema:
        result = dict(schema)
        properties = result.get("properties")
        if isinstance(properties, dict):
            result["properties"] = {
                key: self._child(cast(Schema, sub), name, key)
                for key, sub in cast(dict[str, object], properties).items()
            }
        items = result.get("items")
        if isinstance(items, dict):
            result["items"] = self.hoist(cast(Schema, items), singular(name), top=True)
        extra = result.get("additionalProperties")
        if isinstance(extra, dict):
            result["additionalProperties"] = self.hoist(cast(Schema, extra), f"{name}Entry")
        for combinator in ("anyOf", "oneOf"):
            members = result.get(combinator)
            if isinstance(members, list):
                result[combinator] = self._members(
                    result, combinator, cast(list[Schema], members), name
                )
        return result

    def _child(self, schema: Schema, parent: str, key: str) -> Schema:
        if schema.get("type") == "array":
            return self.hoist(schema, parent + pascal(singular(snake(key))), top=False)
        return self.hoist(schema, parent + pascal(snake(key)), top=False)

    def _members(
        self, owner: Schema, combinator: str, members: list[Schema], name: str
    ) -> list[Schema]:
        discriminator = owner.get("discriminator")
        key = (
            cast(dict[str, str], discriminator).get("propertyName")
            if isinstance(discriminator, dict)
            else None
        )
        hoisted: list[Schema] = []
        mapping: dict[str, str] = {}
        for member in members:
            tag = _const_tag(member, key)
            member_name = name + pascal(snake(tag)) if tag else name
            ref = self.hoist(member, member_name, top=True)
            hoisted.append(ref)
            if tag and "$ref" in ref:
                mapping[tag] = cast(str, ref["$ref"])
        if combinator == "oneOf" and key and mapping:
            owner["discriminator"] = {"propertyName": key, "mapping": mapping}
        return hoisted

    def _register(self, schema: Schema, name: str, fallback: str | None = None) -> str:
        canonical = json.dumps(_canonical(schema), sort_keys=True)
        existing = self._names.get(canonical)
        # One-field shapes ({"ok": true}) coincide by chance: sharing a name would mislead.
        if existing is not None and len(cast(dict[str, object], schema.get("properties", {}))) != 1:
            return existing
        if name in self.schemas and self.schemas[name] == schema:
            return name
        if name in self.schemas and fallback and fallback not in self.schemas:
            name = fallback  # GetMarketResponse reads better than Market2
        candidate, n = name, 2
        while candidate in self.schemas:
            candidate, n = f"{name}{n}", n + 1
        self.schemas[candidate] = schema
        self._names[canonical] = candidate
        return candidate


def _canonical(value: object) -> object:
    """Same shape, same JSON: key order and ``required`` order don't matter."""
    if isinstance(value, dict):
        items = cast(dict[str, object], value).items()
        return {
            k: sorted(cast(list[str], v)) if k == "required" else _canonical(v) for k, v in items
        }
    if isinstance(value, list):
        return [_canonical(v) for v in cast(list[object], value)]
    return value


def _const_tag(member: Schema, key: str | None) -> str | None:
    if key is None:
        return None
    properties = member.get("properties")
    if not isinstance(properties, dict):
        return None
    tag_schema = cast(dict[str, object], properties).get(key)
    if isinstance(tag_schema, dict):
        const = cast(dict[str, object], tag_schema).get("const")
        if isinstance(const, str):
            return const
    return None


# -- operations ------------------------------------------------------------------------------


def _operation(
    op: Operation,
    options: InferOptions,
    used_ids: set[str],
    registry: Components,
    collection: bool = False,
) -> dict[str, object]:
    success = op.success
    returns_array = (
        success is not None and success.body is not None and success.body.types["array"] > 0
    )
    if op.name is not None:
        base_id = snake(re.sub(r"\W+", "_", op.name)) or "operation"
    elif op.protocol == "ws":
        base_id = "_".join(["connect", *(_words(op.route) or ["socket"])])
    else:
        base_id = operation_id(op.method, op.route, returns_array or collection)
    op_id, n = base_id, 2
    while op_id in used_ids:
        op_id, n = f"{base_id}_{n}", n + 1
    used_ids.add(op_id)

    result: dict[str, object] = {
        "operationId": op_id,
        "summary": op.name or summary_for(op_id),
        "tags": [_tag(op)],
    }
    if op.name is not None:
        result[f"x-{op.protocol}-operation"] = op.name
    if op.document and options.enums:
        result["x-graphql-document"] = op.document
    if op.persisted:
        result["x-graphql-persisted"] = op.persisted
    if op.replay_headers:
        result["x-replay-headers"] = op.replay_headers
    if op.protocol == "ws":
        result["x-messages"] = {"sent": op.sent, "received": op.received}
    elif op.events:
        result["x-events"] = op.events
    parameters = _parameters(op, options)
    if parameters:
        result["parameters"] = parameters
    # Responses first: a PUT body identical to the resource is then named after it.
    responses = _responses(op, options, registry, pascal(op_id) + "Response")
    if op.body is not None:
        name = pascal(op_id) + "Request"
        if op.protocol == "ws":
            name = resource_name(op.route) + "ClientMessage"
        schema = registry.hoist(op.body.to_schema(options), name)
        result["requestBody"] = {
            "required": op.body_calls == op.calls,
            "content": {op.body_mime or "application/json": {"schema": schema}},
        }
    result["responses"] = responses
    security = _security(op)
    if security:
        result["security"] = security
    pagination = op.pagination
    if pagination is not None:
        result["x-pagination"] = pagination.as_dict()
    return result


def _parameters(op: Operation, options: InferOptions) -> list[dict[str, object]]:
    parameters: list[dict[str, object]] = []
    path_options = without_enums(options)  # ids seen a few times are not an enum
    for name in template_params(op.template):
        shape = op.path_params.get(name)
        parameters.append({
            "name": name,
            "in": "path",
            "required": True,
            "schema": shape.to_schema(path_options) if shape else {"type": "string"},
        })  # fmt: skip
    for name, shape in op.query.items():
        schema: Schema = shape.to_schema(options, name=name)
        if name in op.query_repeated:
            schema = {"type": "array", "items": schema}
        parameters.append({
            "name": name,
            "in": "query",
            "required": op.query_presence[name] == op.calls,
            "schema": schema,
        })  # fmt: skip
    for name, count in op.headers.items():
        parameters.append({
            "name": name,
            "in": "header",
            "required": count == op.calls,
            "schema": {"type": "string"},
        })  # fmt: skip
    return parameters


def _responses(
    op: Operation, options: InferOptions, registry: Components, fallback: str
) -> dict[str, object]:
    responses: dict[str, object] = {}
    if op.name is not None:  # GraphQL / JSON-RPC: the operation names the data, not the URL
        resource = pascal(snake(re.sub(r"\W+", "_", op.name)))
    else:
        resource = resource_name(op.route)
    if op.protocol == "ws":
        resource += "ServerMessage"
    for status in sorted(op.responses):
        response = op.responses[status]
        entry: dict[str, object] = {"description": _phrase(status)}
        if response.body is not None:
            error = status >= 400
            schema = registry.hoist(
                response.body.to_schema(options),
                "Error" if error else resource,
                fallback=None if error else fallback,
            )
            entry["content"] = {response.mime or "application/json": {"schema": schema}}
        elif response.binary:
            mime = response.mime or "application/octet-stream"
            payload: Schema = {"type": "string"}
            if not mime.startswith("text/"):
                payload["format"] = "binary"
            entry["content"] = {mime: {"schema": payload}}
        if response.location and 300 <= status < 400:
            entry["headers"] = {
                "Location": {"description": "Redirect target", "schema": {"type": "string"}}
            }
        responses[str(status)] = entry
    if not responses:  # e.g. a stream still open when the HAR was saved
        responses["default"] = {"description": "No response captured"}
    return responses


def _security(op: Operation) -> list[dict[str, list[str]]]:
    if not op.auth:
        return []
    requirements: list[dict[str, list[str]]] = [{scheme: []} for scheme in sorted(op.auth)]
    if max(op.auth.values()) < op.calls:
        requirements.append({})  # some calls went through without credentials
    return requirements


def _phrase(status: int) -> str:
    try:
        return HTTPStatus(status).phrase
    except ValueError:
        return f"HTTP {status}"
