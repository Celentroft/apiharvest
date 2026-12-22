"""Recognise pagination: page numbers, offsets, cursors, ``Link: rel="next"`` headers."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from apiharvest.naming import snake

_PAGE = frozenset({"page", "page_number", "pagenumber", "p", "pg", "page_index"})
_SIZE = frozenset({
    "per_page", "perpage", "page_size", "pagesize", "limit", "size", "count", "hits_per_page",
    "take", "first", "last", "max_results", "top", "page_limit", "rows",
})  # fmt: skip
_OFFSET = frozenset({"offset", "skip", "start", "from", "page_offset"})
_CURSOR = frozenset({
    "cursor", "after", "before", "next_token", "page_token", "continuation",
    "continuation_token", "starting_after", "ending_before", "since_id", "max_id", "marker",
    "scroll_id", "next_cursor", "after_cursor", "end_cursor",
})  # fmt: skip
_RESPONSE = frozenset({
    "next", "next_cursor", "next_page", "next_page_token", "next_url", "has_more", "has_next",
    "has_next_page", "end_cursor", "nb_pages", "nb_hits", "total", "total_count", "total_pages",
    "total_results", "total_items", "page_count", "last_page", "current_page", "cursor",
    "page_info", "pagination", "links", "previous", "prev",
})  # fmt: skip
NESTED_CONTAINERS = frozenset({"meta", "pagination", "page_info", "links", "_links", "paging"})


@dataclass(frozen=True, slots=True)
class Pagination:
    style: str  # "cursor" | "offset" | "page" | "link-header" | "response"
    request_params: tuple[str, ...]
    response_fields: tuple[str, ...]

    def as_dict(self) -> dict[str, object]:
        result: dict[str, object] = {"style": self.style}
        if self.request_params:
            result["parameters"] = list(self.request_params)
        if self.response_fields:
            result["responseFields"] = list(self.response_fields)
        return result


def detect(
    query_names: Iterable[str], response_fields: Iterable[str], link_next: bool
) -> Pagination | None:
    names = list(query_names)

    def matching(group: frozenset[str]) -> list[str]:
        return [n for n in names if _normal(n) in group]

    fields = tuple(f for f in response_fields if _normal(f) in _RESPONSE)
    sizes = matching(_SIZE)
    for style, group in (("cursor", _CURSOR), ("offset", _OFFSET), ("page", _PAGE)):
        found = matching(group)
        if found:
            return Pagination(style, tuple(found + sizes), fields)
    if link_next:
        return Pagination("link-header", tuple(sizes), fields)
    has_next = any(_normal(f) in {"next", "next_cursor", "has_more", "next_page"} for f in fields)
    if has_next:
        return Pagination("response", tuple(sizes), fields)
    return None


def _normal(name: str) -> str:
    return snake(name.lstrip("_$"))
