from typing import cast

import pytest

from apiharvest.ingest.filter import choose, is_telemetry_host, select
from apiharvest.ingest.har import parse_har
from tests.conftest import entry, har


def fetch(method: str, url: str, **kwargs: object) -> dict[str, object]:
    item = entry(method, url, **kwargs)  # type: ignore[arg-type]
    item["_resourceType"] = "fetch"
    return item


def test_bodyless_fetch_revalidation_is_kept() -> None:
    capture = parse_har(har(fetch("GET", "https://e.com/api/me", status=304, response_mime="")))
    assert len(select(capture.exchanges)) == 1


def test_media_streams_are_dropped() -> None:
    item = fetch("POST", "https://v.e.com/videoplayback", response_mime="application/vnd.yt-ump")
    assert select(parse_har(har(item)).exchanges) == []


def test_non_openapi_methods_are_dropped() -> None:
    capture = parse_har(har(entry("PROPFIND", "https://e.com/dav", response={})))
    assert select(capture.exchanges) == []


def test_choose_keeps_busiest_host_by_default() -> None:
    capture = parse_har(
        har(
            entry("GET", "https://api.e.com/a", response={}),
            entry("GET", "https://api.e.com/b", response={}),
            entry("GET", "https://stats.t.com/c", response={}),
        )
    )
    picked = choose(capture.exchanges)
    assert picked.hosts == ["api.e.com"]
    assert picked.others == ["stats.t.com"]
    assert len(picked.exchanges) == 2
    assert choose(capture.exchanges, all_hosts=True).hosts == ["api.e.com", "stats.t.com"]
    assert choose(capture.exchanges, hosts=["stats.*"]).hosts == ["stats.t.com"]


def test_non_json_calls_under_an_api_prefix_are_kept() -> None:
    exchanges = parse_har(har(
        entry("GET", "https://s.test/api/market", response={"a": 1}),
        entry("GET", "https://s.test/api/sets", response={"b": 1}),
        entry("GET", "https://s.test/api/art/abc/250", status=302, response_mime="text/html"),
        entry("GET", "https://s.test/brand/logo.webp", response_mime="image/webp"),
        entry("GET", "https://s.test/_next/chunk.js", response_mime="application/javascript"),
    )).exchanges  # fmt: skip
    kept = {e.path for e in choose(exchanges).exchanges}
    assert kept == {"/api/market", "/api/sets", "/api/art/abc/250"}


def _typed(item: dict[str, object], resource_type: str) -> dict[str, object]:
    item["_resourceType"] = resource_type
    return item


def test_beacons_speculation_rules_and_html_fragments() -> None:
    exchanges = parse_har(har(
        _typed(entry("POST", "https://c.test/collect", status=204, request={"e": 1}), "ping"),
        _typed(entry("GET", "https://c.test/assets/a.json", response={"prefetch": []},
                     response_mime="application/speculationrules+json"), "other"),
        _typed(entry("GET", "https://c.test/pull/1/partials/links", response_text="<div>",
                     response_mime="text/html"), "fetch"),
        _typed(entry("GET", "https://c.test/pull/1", response_text="<html>",
                     response_mime="text/html"), "document"),
    )).exchanges  # fmt: skip
    assert [e.path for e in select(exchanges)] == ["/pull/1/partials/links"]


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("collector.github.com", True),
        ("www.google-analytics.com", True),
        ("o123.ingest.sentry.io", True),
        ("rum-eu.example.com", True),
        ("api.github.com", False),
        ("stats.nba.com", False),
        ("events.example.com", False),
        ("analytics.com", False),
    ],
)
def test_telemetry_hosts(host: str, expected: bool) -> None:
    assert is_telemetry_host(host) is expected


def test_beacons_without_resource_types_do_not_win_the_main_host() -> None:
    beacons = [entry("POST", "https://collector.shop.test/c", status=204, request={"e": i})
               for i in range(5)]  # fmt: skip
    api = [entry("GET", f"https://api.shop.test/items/{i}", response={"id": i}) for i in range(2)]
    exchanges = parse_har(har(*beacons, *api)).exchanges
    assert choose(exchanges).hosts == ["api.shop.test"]
    assert choose(exchanges, ["collector.shop.test"]).hosts == ["collector.shop.test"]


def test_a_sign_in_form_is_kept_though_it_answers_a_page() -> None:
    def form(path: str, body: str, status: int = 302) -> dict[str, object]:
        item = entry("POST", "https://s.test" + path, status=status, response_mime="text/html")
        request = cast("dict[str, object]", item["request"])
        request["postData"] = {"mimeType": "application/x-www-form-urlencoded", "text": body}
        return _typed(item, "document")

    exchanges = parse_har(har(
        form("/session", "_token=abc&user%5Bpassword%5D=x"),
        form("/login", "email=a&pwd=x"),
        form("/search", "q=shoes"),
        form("/refused", "password=x", status=403),
    )).exchanges  # fmt: skip
    assert [e.path for e in select(exchanges)] == ["/session", "/login"]
