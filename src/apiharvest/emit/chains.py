"""Read the chains of a report: what to call first, and what a response feeds."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import cast

from apiharvest.naming import snake

type Json = dict[str, object]

_MAX_DEPTH = 6
# Query parameters a caller may leave out: paging, sorting, shaping.
_SHAPING = frozenset({
    "after", "before", "count", "cursor", "expand", "fields", "include", "lang", "limit",
    "locale", "offset", "order", "order_by", "page", "page_size", "per_page", "size", "skip",
    "sort", "sort_by", "take",
})  # fmt: skip


def shapes_result(name: str, endpoint: Json) -> bool:
    """Does this query parameter only shape the answer? Then generated code can leave it out."""
    pagination = cast(Json | None, endpoint.get("pagination")) or {}
    paging = cast(list[str], pagination.get("parameters", []))
    return name in paging or snake(name).strip("_") in _SHAPING


def key_of(endpoint: Json) -> str:
    return f"{endpoint['method']} {endpoint['path']}"


def sequence(endpoint: Json, endpoints: list[Json]) -> list[Json]:
    """The endpoints to call before this one, in calling order."""
    by_key = {key_of(e): e for e in endpoints}
    order: list[str] = []

    def visit(current: Json, depth: int) -> None:
        for need in cast(list[Json], current["needs"]):
            operation = cast("str | None", need["operation"])
            if operation in by_key and operation not in order and depth < _MAX_DEPTH:
                visit(by_key[operation], depth + 1)
                if operation not in order:
                    order.append(operation)

    visit(endpoint, 0)
    return [by_key[k] for k in order]


@dataclass(slots=True)
class Chain:
    """One value: where it is read, and every input it goes into."""

    source: str  # "GET /users", or the page it was on
    take: str
    into: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])  # name, endpoint


def chains(endpoints: list[Json]) -> list[Chain]:
    """Every value that travels from a response to a request, the busiest first."""
    found: dict[tuple[str, str], Chain] = {}
    for endpoint in endpoints:
        for need in cast(list[Json], endpoint["needs"]):
            source, take = str(need["from"]), str(need["take"])
            chain = found.setdefault((source, take), Chain(source, take))
            chain.into.append((str(need["name"]), key_of(endpoint)))
    return sorted(found.values(), key=lambda c: (-len(c.into), c.source, c.take))
