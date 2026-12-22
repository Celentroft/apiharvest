"""The intermediate API model. Every output (OpenAPI, reports, the terminal UI) reads from it."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from typing import cast

from apiharvest.infer.auth import AuthScheme, analyze, replay_headers
from apiharvest.infer.flow import Call, Need, trace
from apiharvest.infer.paging import NESTED_CONTAINERS, Pagination, detect
from apiharvest.infer.paths import DEFAULT_THRESHOLD, KeyInfo, PathTemplater
from apiharvest.infer.protocols import expand
from apiharvest.infer.schema import Shape, coerce_scalar
from apiharvest.ingest.har import Exchange
from apiharvest.patterns import Known, id_kind, known_values

METHOD_ORDER = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "TRACE", "WS")
EVENT_STREAM = "text/event-stream"
# A GraphQL document is app code, unless values are written into it: strings, long numbers, ids.
_LITERAL_DATA = re.compile(r'"|\d{4,}|(?:id|number)\w*\s*:\s*-?\d', re.IGNORECASE)
_QUERY_HASH = re.compile(r"^[0-9a-f]{64}$")


def pick(counter: Counter[str]) -> str | None:
    """Most frequent value, ties broken alphabetically: independent of capture order."""
    if not counter:
        return None
    return min(counter.items(), key=lambda item: (-item[1], item[0]))[0]


@dataclass(slots=True)
class Response:
    count: int = 0
    mimes: Counter[str] = field(default_factory=Counter[str])
    body: Shape | None = None
    link_next: bool = False
    binary: bool = False  # non-JSON payload (image, file, stream): documented as binary
    location: bool = False  # redirect with a Location header

    @property
    def mime(self) -> str | None:
        return pick(self.mimes)


@dataclass(slots=True)
class Operation:
    method: str
    template: str
    calls: int = 0
    origins: Counter[str] = field(default_factory=Counter[str])
    path_params: dict[str, Shape] = field(default_factory=dict[str, Shape])
    query: dict[str, Shape] = field(default_factory=dict[str, Shape])
    query_presence: Counter[str] = field(default_factory=Counter[str])
    query_repeated: set[str] = field(default_factory=set[str])
    headers: Counter[str] = field(default_factory=Counter[str])
    auth: Counter[str] = field(default_factory=Counter[str])  # scheme id -> calls using it
    body: Shape | None = None
    body_mimes: Counter[str] = field(default_factory=Counter[str])
    body_calls: int = 0
    responses: dict[int, Response] = field(default_factory=dict[int, Response])
    protocol: str = "http"  # "http", "ws", "graphql" or "jsonrpc"
    name: str | None = None  # GraphQL operation or JSON-RPC method
    sent: int = 0  # WebSocket frames
    received: int = 0
    events: int = 0  # server-sent events
    replay: dict[str, Counter[str]] = field(default_factory=dict[str, "Counter[str]"])
    document: str | None = None  # the GraphQL document, when it holds no literal value
    persisted: str | None = None  # hash of a persisted GraphQL query

    @property
    def replay_headers(self) -> dict[str, str]:
        """Headers sent with most calls, to send back when replaying them."""
        result: dict[str, str] = {}
        for name, values in self.replay.items():
            if values.total() * 2 >= self.calls and (value := pick(values)) is not None:
                result[name] = value
        return result

    @property
    def key(self) -> str:
        return f"{self.method} {self.template}"

    @property
    def route(self) -> str:
        """The URL path: the template without the GraphQL / JSON-RPC operation suffix."""
        return self.template.split("#", 1)[0]

    @property
    def body_mime(self) -> str | None:
        return pick(self.body_mimes)

    @property
    def success(self) -> Response | None:
        """The 2xx response with a body, if any (lowest status first)."""
        for status in sorted(self.responses):
            response = self.responses[status]
            if 200 <= status < 300 and response.body is not None:
                return response
        return None

    @property
    def pagination(self) -> Pagination | None:
        if self.method != "GET":
            return None
        fields: list[str] = []
        link_next = False
        for status, response in self.responses.items():
            if not 200 <= status < 300:
                continue
            link_next = link_next or response.link_next
            if response.body is not None:
                fields.extend(_top_level_fields(response.body))
        return detect(self.query, dict.fromkeys(fields), link_next)

    def add(self, exchange: Exchange, params: Iterable[tuple[str, str]]) -> list[AuthScheme]:
        self.calls += 1
        self.origins[exchange.origin] += 1
        for name, raw in params:
            self.path_params.setdefault(name, Shape()).add(coerce_scalar(raw))
        if exchange.protocol != "http":
            self.protocol = exchange.protocol
            self.name = exchange.operation
        if exchange.protocol == "graphql" and exchange.request_body is not None:
            self._remember_document(exchange.request_body.value)
        for name, value in replay_headers(exchange).items():
            self.replay.setdefault(name, Counter())[value] += 1

        auth = analyze(exchange)
        for scheme in {s.id: s for s in auth.schemes}.values():
            self.auth[scheme.id] += 1
        for header in auth.header_params:
            self.headers[header] += 1

        query = [(n, v) for n, v in exchange.query if n not in auth.secret_query]
        occurrences = Counter(name for name, _ in query)
        for name, raw in query:
            self.query.setdefault(name, Shape()).add(coerce_scalar(raw))
        for name, n in occurrences.items():
            self.query_presence[name] += 1
            if n > 1:
                self.query_repeated.add(name)

        if self.protocol == "ws":
            self._add_messages(exchange)
            return auth.schemes

        if exchange.request_body is not None:
            self.body_calls += 1
            self.body_mimes[exchange.request_mime or "application/json"] += 1
            if self.body is None:
                self.body = Shape()
            self.body.add(exchange.request_body.value)

        if exchange.status == 0:  # stream still open when the HAR was saved: no response yet
            return auth.schemes
        response = self.responses.setdefault(_status(exchange), Response())
        response.count += 1
        response.link_next = response.link_next or 'rel="next"' in exchange.response_headers.get(
            "link", ""
        )
        response.location = response.location or "location" in exchange.response_headers
        if exchange.response_body is not None:
            mime = exchange.response_mime or "application/json"
            response.mimes[mime] += 1
            if response.body is None:
                response.body = Shape()
            value = exchange.response_body.value
            if mime == EVENT_STREAM and isinstance(value, list):
                for event in cast(list[object], value):  # the schema describes one event
                    response.body.add(event)
                    self.events += 1
            else:
                response.body.add(value)
        elif _is_payload(exchange):
            response.mimes[exchange.response_mime or "application/octet-stream"] += 1
            response.binary = True
        return auth.schemes

    def _remember_document(self, payload: object) -> None:
        if not isinstance(payload, dict):
            return
        fields = cast(dict[str, object], payload)
        query = fields.get("query")
        if isinstance(query, str) and not _LITERAL_DATA.search(query):
            self.document = self.document or query
        extensions = fields.get("extensions")
        if isinstance(extensions, dict):
            persisted = cast(dict[str, object], extensions).get("persistedQuery")
            if isinstance(persisted, dict):
                digest = cast(dict[str, object], persisted).get("sha256Hash")
                if isinstance(digest, str) and _QUERY_HASH.match(digest):
                    self.persisted = digest

    def _add_messages(self, exchange: Exchange) -> None:
        """A WebSocket connection: the body is what the client sends, the 101 what it gets."""
        response = self.responses.setdefault(101, Response())
        response.count += 1
        for message in exchange.messages or ():
            if message.sent:
                self.sent += 1
                if self.body is None:
                    self.body = Shape()
                    self.body_mimes["application/json"] += 1
                    self.body_calls = self.calls
                self.body.add(message.value)
            else:
                self.received += 1
                if response.body is None:
                    response.body = Shape()
                    response.mimes["application/json"] += 1
                response.body.add(message.value)


@dataclass(slots=True)
class ApiModel:
    servers: list[str]
    operations: list[Operation]
    requests: int
    auth: dict[str, AuthScheme] = field(default_factory=dict[str, AuthScheme])
    unmatched: int = 0
    # endpoint key -> inputs whose values come from an earlier response
    needs: dict[str, list[Need]] = field(default_factory=dict[str, list[Need]])
    ids: frozenset[str] = frozenset()  # identifiers seen in bodies: never written as names

    @property
    def paths(self) -> list[str]:
        return list(dict.fromkeys(op.template for op in self.operations))

    def find(self, query: str) -> list[Operation]:
        """Operations whose ``METHOD /template`` contains ``query`` (case-insensitive)."""
        needle = query.strip().lower()
        exact = [op for op in self.operations if op.key.lower() == needle]
        return exact or [op for op in self.operations if needle in op.key.lower()]


def build_model(
    exchanges: Sequence[Exchange],
    *,
    threshold: int = DEFAULT_THRESHOLD,
    templates: Iterable[str] = (),
    context: Sequence[Exchange] = (),
) -> ApiModel:
    """Template paths per host (so two hosts never mix), then fold calls into operations."""
    calls = len(exchanges)
    modelled = {(e.capture, e.order) for e in exchanges}
    # Pages and other hosts are not endpoints, but values are read from them too.
    traced = [Call(e) for e in context if (e.capture, e.order) not in modelled]
    exchanges = expand(exchanges)
    template_list = list(templates)
    known = known_values(d for e in (*exchanges, *context) for d in _documents(e))
    by_host: dict[str, list[Exchange]] = {}
    for exchange in exchanges:
        by_host.setdefault(exchange.host, []).append(exchange)
    traced = [
        replace(call, label=_label(call.exchange, by_host, threshold, template_list, known))
        for call in traced
    ]
    templaters = {
        host: PathTemplater(
            ((e.path, response_keys(e)) for e in group),
            threshold=threshold,
            templates=template_list,
            known=known,
        )
        for host, group in by_host.items()
    }

    operations: dict[tuple[str, str], Operation] = {}
    servers: Counter[str] = Counter()
    schemes: dict[str, AuthScheme] = {}
    unmatched = 0
    for exchange in exchanges:
        resolved = templaters[exchange.host].resolve(exchange.path)
        if resolved is None:
            unmatched += 1
            traced.append(Call(exchange))
            continue
        servers[exchange.origin] += 1
        method = "WS" if exchange.protocol == "ws" else exchange.method
        template = resolved.template
        if exchange.operation is not None:  # fragments are never sent: the URL stays right
            template = f"{template}#{exchange.operation}"
        key = (method, template)
        operation = operations.get(key)
        if operation is None:
            operation = operations[key] = Operation(method, template)
        for scheme in operation.add(exchange, resolved.params):
            schemes.setdefault(scheme.id, scheme)
        traced.append(Call(exchange, operation.key, tuple(resolved.params)))

    ordered = sorted(operations.values(), key=lambda op: (op.template, _method_rank(op.method)))
    return ApiModel(
        servers=[origin for origin, _ in servers.most_common()],
        operations=ordered,
        requests=calls,
        auth=dict(sorted(schemes.items())),
        unmatched=unmatched,
        needs=trace(traced, known.ids),
        ids=known.ids,
    )


def _label(
    exchange: Exchange,
    by_host: dict[str, list[Exchange]],
    threshold: int,
    templates: list[str],
    known: Known,
) -> str:
    """Name a page or another request, templating its path like the endpoints are."""
    # A prefix rule names leading values: apply it to the prefix page itself too.
    templates = templates + [t.removesuffix("/**") for t in templates if t.endswith("/**")]
    paths = [(e.path, None) for e in by_host.get(exchange.host, [])] + [(exchange.path, None)]
    templater = PathTemplater(paths, threshold=threshold, templates=templates, known=known)
    resolved = templater.resolve(exchange.path)
    return f"{exchange.method} {exchange.origin}{resolved.template}" if resolved else ""


def _documents(exchange: Exchange) -> Iterator[object]:
    """Everything a call carries that may name an identifier."""
    for body in (exchange.request_body, exchange.response_body):
        if body is not None:
            yield body.value
    for message in exchange.messages or ():
        yield message.value
    for name, value in exchange.query:
        yield {name: value}


def response_keys(exchange: Exchange) -> KeyInfo | None:
    """Type and top-level keys of a successful JSON response (item keys for arrays)."""
    if exchange.response_body is None or not 200 <= _status(exchange) < 300:
        return None
    value = exchange.response_body.value
    if isinstance(value, dict):
        keys = [str(k) for k in cast(dict[object, object], value)]
        if keys and all(id_kind(k) for k in keys):
            return ("map", frozenset())  # {"1042": ..., "1043": ...}: keys are data
        return ("object", frozenset(keys))
    if isinstance(value, list):
        item_keys: set[str] = set()
        for item in cast(list[object], value)[:5]:
            if isinstance(item, dict):
                item_keys.update(str(k) for k in cast(dict[object, object], item))
        return ("array", frozenset(item_keys))
    return (type(value).__name__, frozenset())


def _top_level_fields(body: Shape) -> list[str]:
    fields = list(body.properties)
    for name, shape in body.properties.items():
        if name.lower() in NESTED_CONTAINERS:
            fields.extend(shape.properties)
    return fields


def _status(exchange: Exchange) -> int:
    """A 304 that carries a body is the browser replaying its cached 200: model it as 200."""
    if exchange.status == 304 and exchange.response_body is not None:
        return 200
    return exchange.status


def _is_payload(exchange: Exchange) -> bool:
    mime = exchange.response_mime or ""
    return (
        200 <= exchange.status < 300
        and bool(mime)
        and "json" not in mime
        and not mime.startswith("x-unknown")
    )


def _method_rank(method: str) -> int:
    return METHOD_ORDER.index(method) if method in METHOD_ORDER else len(METHOD_ORDER)
