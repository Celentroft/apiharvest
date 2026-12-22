"""Trace where request values come from: which earlier response each one was read from.

``GET /users/{user_id}`` is only usable once you know that ``user_id`` is the ``id`` of an item
returned by ``GET /users``. Values are compared in memory and dropped: only places are kept
(which endpoint, which field), so nothing captured reaches the output.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from typing import cast

from apiharvest.ingest.har import Exchange
from apiharvest.naming import singular, snake
from apiharvest.patterns import data_keys, id_kind

ITEM = "[]"  # any item of a list
ANY = "*"  # any entry of an object whose keys are data
_MAX_ITEMS = 100  # list items scanned per response
_MAX_LEAVES = 4000  # values scanned per body
_MAX_VALUE = 4096
_MAX_SOURCES = 8  # places remembered per value
# Headers the browser sets by itself: they never carry something read from a response.
_BROWSER_HEADERS = frozenset({
    "accept", "accept-encoding", "accept-language", "cache-control", "connection",
    "content-length", "content-type", "cookie", "dnt", "host", "origin", "pragma", "priority",
    "range", "referer", "te", "upgrade-insecure-requests", "user-agent",
})  # fmt: skip
_REFERENCE_SUFFIXES = ("id", "uuid", "slug", "key", "token", "cursor", "code", "hash", "ref")
_ID_FIELDS = frozenset({"id", "uuid", "slug", "key", "code", "_id"})
_GENERIC_CONTAINERS = frozenset({"data", "items", "results", "result", "nodes", "edges", "hits"})
_KIND_RANK = {"json": 0, "header": 1, "cookie": 2, "meta": 3, "input": 4}


@dataclass(frozen=True, slots=True)
class Source:
    """A place a value can be read from."""

    kind: str  # "json" | "header" | "cookie" | "meta" | "input"
    operation: str | None  # "GET /users" when it is an endpoint of the model
    origin: str  # "GET https://host/path" otherwise (a page, another host)
    path: tuple[str, ...]  # JSON path (ITEM and ANY for lists and maps), or the field name

    @property
    def label(self) -> str:
        return self.operation or self.origin

    @property
    def take(self) -> str:
        """``data[].id``, ``access_token``, ``meta csrf-token``."""
        if self.kind != "json":
            return f"{self.kind} {self.path[-1]}"
        text = ""
        for part in self.path:
            if part == ITEM:
                text += "[]"
            else:
                text += f".{part}" if text else part
        return text or "body"


@dataclass(frozen=True, slots=True)
class Need:
    """One input of an endpoint, and where its value was found before."""

    location: str  # "path" | "query" | "header" | "bearer" | "body"
    name: str  # parameter or header name; body fields as "a.b"
    source: Source
    seen: int  # calls where the value came from there
    calls: int  # calls that sent this input


@dataclass(frozen=True, slots=True)
class Call:
    """A request of the capture, with the endpoint it belongs to (``None``: not modelled)."""

    exchange: Exchange
    key: str | None = None
    params: tuple[tuple[str, str], ...] = ()
    label: str = ""  # how to name an unmodelled request, with its path templated


@dataclass(slots=True)
class _Ledger:
    produced: dict[str, list[Source]] = field(default_factory=dict[str, list[Source]])
    asked: set[str] = field(default_factory=set[str])  # sent before any response gave it
    totals: Counter[tuple[str, str, str]] = field(default_factory=Counter[tuple[str, str, str]])
    links: dict[tuple[str, str, str], Counter[Source]] = field(
        default_factory=dict[tuple[str, str, str], Counter[Source]]
    )
    weak: set[tuple[str, str, str]] = field(default_factory=set[tuple[str, str, str]])
    ids: frozenset[str] = frozenset()


def trace(calls: Sequence[Call], ids: frozenset[str] = frozenset()) -> dict[str, list[Need]]:
    """For each endpoint, the inputs whose values were read from an earlier response.

    ``ids``: identifiers that must not show up in a path when they are object keys.
    """
    ledger = _Ledger(ids=ids)
    for _, sending, call in sorted(_timeline(calls), key=lambda event: (event[0], event[1])):
        if sending:
            _send(ledger, call)
        else:
            _receive(ledger, call)

    needs: list[tuple[str, Need]] = []
    for target, sources in ledger.links.items():
        source, seen = min(
            sources.items(),
            key=lambda item: (-item[1], item[0].label.count("{"), _source_order(item[0])),
        )
        total = ledger.totals[target]
        if target in ledger.weak and seen * 2 < total:
            continue  # short values match by chance now and then: ask for a majority
        consumer, location, name = target
        needs.append((consumer, Need(location, name, source, seen, total)))
    return _without_cycles(needs)


def _timeline(calls: Sequence[Call]) -> Iterator[tuple[tuple[int, float], bool, Call]]:
    """``((capture, time), is_request, call)``: a response only exists once it has arrived."""
    for call in calls:
        e = call.exchange
        if e.started is None:
            start, end = float(2 * e.order), float(2 * e.order + 1)
        else:
            start, end = e.started, e.started + max(e.duration, 1e-6)
        yield (e.capture, start), True, call
        yield (e.capture, end), False, call


def _send(ledger: _Ledger, call: Call) -> None:
    exchange = call.exchange
    for location, name, value in _inputs(exchange, call.params, ledger.ids):
        strength = _strength(value)
        if strength is None:
            continue
        sources = ledger.produced.get(value)
        if sources is None and strength == "strong":
            ledger.asked.add(value)  # the client knew it already: not read from a response
        if call.key is None:
            continue
        target = (call.key, location, name)
        ledger.totals[target] += 1
        if not sources:
            continue
        best = _choose(sources, call.key, location, name, strength)
        if best is None:
            continue
        ledger.links.setdefault(target, Counter())[best] += 1
        if strength == "weak":
            ledger.weak.add(target)


def _choose(
    sources: list[Source], consumer: str, location: str, name: str, strength: str
) -> Source | None:
    """The most useful place a value came from.

    Matching names first, then a source that needs no argument itself (the client can call it
    alone), then the listing of that very resource, then JSON before headers and pages.
    """
    candidates = [s for s in sources if s.operation != consumer]
    if strength == "weak":
        if not (location == "path" or _is_reference(name)):
            return None
        candidates = [s for s in candidates if _related(name, consumer, s)]
    if not candidates:
        return None
    return min(
        candidates,
        key=lambda s: (
            not _related(name, consumer, s),
            s.label.count("{"),
            not (ITEM in s.path and s.path[-1] in _ID_FIELDS),
            _source_order(s),
        ),
    )


def _receive(ledger: _Ledger, call: Call) -> None:
    exchange = call.exchange
    inputs = _inputs(exchange, call.params, ledger.ids)
    own = {value for _, _, value in inputs}  # echoes teach nothing
    origin = "" if call.key else call.label or _describe(exchange, ledger.ids)

    def give(kind: str, path: tuple[str, ...], value: str) -> None:
        if value in own or value in ledger.asked or _strength(value) is None:
            return
        sources = ledger.produced.setdefault(value, [])
        source = Source(kind, call.key, origin, path)
        if source not in sources and len(sources) < _MAX_SOURCES:
            sources.append(source)

    if exchange.status >= 400:
        return
    if exchange.response_body is not None:
        for path, value in _leaves(exchange.response_body.value, ledger.ids):
            give("json", path, value)
    for name, value in exchange.response_headers.items():
        if name.startswith("x-") or name in ("authorization", "etag"):
            give("header", (name,), value)
    for name, value in exchange.set_cookies:
        give("cookie", (name,), value)
    for kind, name, value in exchange.page_values:
        give(kind, (name,), value)


def _inputs(
    exchange: Exchange, params: tuple[tuple[str, str], ...], ids: frozenset[str]
) -> Iterator[tuple[str, str, str]]:
    for name, value in params:
        yield "path", name, value
    for name, value in exchange.query:
        yield "query", name, value
    for name, value in exchange.request_headers.items():
        if name == "authorization":
            word, _, credential = value.partition(" ")
            if word.lower() == "bearer":
                yield "bearer", "Authorization", credential.strip()
        elif not (name in _BROWSER_HEADERS or name.startswith(("sec-", "if-", ":"))):
            yield "header", name, value
    if exchange.request_body is not None:
        for path, value in _leaves(exchange.request_body.value, ids):
            yield "body", ".".join(path), value


def _leaves(value: object, ids: frozenset[str]) -> Iterator[tuple[tuple[str, ...], str]]:
    """``(path, value)`` for every string and integer of a JSON document."""
    stack: list[tuple[tuple[str, ...], object]] = [((), value)]
    count = 0
    while stack and count < _MAX_LEAVES:
        path, node = stack.pop()
        if isinstance(node, dict):
            items = cast(dict[object, object], node)
            dynamic = data_keys([str(k) for k in items], ids)
            for key, child in reversed(list(items.items())):
                part = ANY if str(key) in dynamic else str(key)
                stack.append(((*path, part), child))
        elif isinstance(node, list):
            for child in reversed(cast(list[object], node)[:_MAX_ITEMS]):
                stack.append(((*path, ITEM), child))
        elif isinstance(node, str) or (isinstance(node, int) and not isinstance(node, bool)):
            count += 1
            yield path, str(node)


def _strength(value: str) -> str | None:
    """``strong``: cannot match by chance. ``weak``: needs matching names too."""
    if not 1 <= len(value) <= _MAX_VALUE or any(c.isspace() for c in value):
        return None
    if value.startswith(("http:", "https:", "/")):
        return None
    kind = id_kind(value)
    if kind == "date":
        return None
    if kind == "integer":
        return "strong" if len(value) >= 6 else "weak"
    if kind is not None or len(value) >= 20:
        return "strong"
    return "weak" if len(value) >= 2 else None


def _is_reference(name: str) -> bool:
    return snake(name.rsplit(".", 1)[-1]).endswith(_REFERENCE_SUFFIXES)


def _related(name: str, consumer: str, source: Source) -> bool:
    """Do the names agree? ``user_id`` goes with ``userId``, or the ``id`` of a user."""
    wanted = snake(name.rsplit(".", 1)[-1])
    path = [p for p in source.path if p not in (ITEM, ANY)]
    if not path:
        return False
    found = snake(path[-1])
    if found == wanted and wanted != "id":
        return True
    entity = wanted.removesuffix("_id") if wanted.endswith("_id") else wanted
    if wanted == "id":
        entity = _resource(consumer, name)
    if found == f"{entity}_id":
        return True
    if found not in _ID_FIELDS:
        return False
    owner = snake(path[-2]) if len(path) > 1 else ""
    if not owner or owner in _GENERIC_CONTAINERS:
        owner = _resource(source.label, None)
    return singular(owner) == entity


def _resource(key: str, param: str | None) -> str:
    """The word naming what a route is about: before ``{param}``, or its last literal."""
    template = key.split(" ", 1)[-1].split("#", 1)[0]
    segments = [s for s in template.split("/") if s]
    if param is not None and f"{{{param}}}" in segments:
        segments = segments[: segments.index(f"{{{param}}}")]
    literals = [s for s in segments if not s.startswith("{")]
    return snake(singular(literals[-1])) if literals else ""


def _source_order(source: Source) -> tuple[int, bool, int, str, tuple[str, ...]]:
    return (
        _KIND_RANK[source.kind],
        source.operation is None,
        len(source.path),
        source.label,
        source.path,
    )


def _describe(exchange: Exchange, ids: frozenset[str]) -> str:
    """A request outside the model (a page, another host), with ids taken out of its path."""
    segments = exchange.path.split("/")
    dynamic = data_keys([s for s in segments if s], ids)
    path = "/".join("{id}" if s in dynamic else s for s in segments)
    return f"{exchange.method} {exchange.origin}{path}"


def _without_cycles(needs: list[tuple[str, Need]]) -> dict[str, list[Need]]:
    """Drop the weakest links that would make two endpoints wait for each other."""
    result: dict[str, list[Need]] = {}
    edges: dict[str, set[str]] = {}

    def reaches(start: str, goal: str) -> bool:
        stack, seen = [start], set[str]()
        while stack:
            node = stack.pop()
            if node == goal:
                return True
            if node not in seen:
                seen.add(node)
                stack.extend(edges.get(node, ()))
        return False

    order = {"bearer": 0, "header": 1, "path": 2, "body": 3, "query": 4}
    for consumer, need in sorted(
        needs, key=lambda item: (-item[1].seen, order[item[1].location], item[0], item[1].name)
    ):
        producer = need.source.operation
        if producer is not None:
            if reaches(producer, consumer):
                continue
            edges.setdefault(consumer, set()).add(producer)
        result.setdefault(consumer, []).append(need)
    for found in result.values():
        found.sort(key=lambda n: (order[n.location], n.name))
    return result
