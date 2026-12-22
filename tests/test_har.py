import base64
import json
from pathlib import Path

import pytest

from apiharvest.ingest.filter import host_matches, select
from apiharvest.ingest.har import HarError, load_har, parse_har
from tests.conftest import entry, har


def test_parses_url_parts_and_bodies() -> None:
    capture = parse_har(
        har(entry("post", "https://API.example.com:8443/v1/items?a=1&a=2&b=", status=201,
                  request={"name": "x"}, response={"id": 1}))
    )  # fmt: skip
    (e,) = capture.exchanges
    assert (e.method, e.host, e.port, e.path) == ("POST", "api.example.com", 8443, "/v1/items")
    assert e.query == (("a", "1"), ("a", "2"), ("b", ""))
    assert e.origin == "https://api.example.com:8443"
    assert e.request_body is not None
    assert e.request_body.value == {"name": "x"}
    assert e.response_body is not None
    assert e.response_body.value == {"id": 1}
    assert e.status == 201


def test_default_port_is_hidden_in_origin() -> None:
    (e,) = parse_har(har(entry("GET", "https://example.com:443/x", response={}))).exchanges
    assert e.origin == "https://example.com"


def test_json_null_body_is_kept() -> None:
    (e,) = parse_har(har(entry("GET", "https://e.com/x", response=None))).exchanges
    assert e.response_body is not None
    assert e.response_body.value is None


def test_base64_content_is_decoded() -> None:
    item = entry("GET", "https://e.com/x")
    content = item["response"]["content"]  # type: ignore[index]
    content["text"] = base64.b64encode(b'{"ok": true}').decode()
    content["encoding"] = "base64"
    (e,) = parse_har(har(item)).exchanges
    assert e.response_body is not None
    assert e.response_body.value == {"ok": True}


def test_json_served_as_text_is_detected() -> None:
    item = entry("GET", "https://e.com/x", response_text='[{"a": 1}]', response_mime="text/plain")
    (e,) = parse_har(har(item)).exchanges
    assert e.response_mime == "application/json"
    assert e.response_body is not None


def test_html_is_not_a_json_body() -> None:
    item = entry("GET", "https://e.com/", response_text="<html></html>", response_mime="text/html")
    (e,) = parse_har(har(item)).exchanges
    assert e.response_body is None


def test_invalid_json_body_is_ignored() -> None:
    item = entry("GET", "https://e.com/x", response_text="{nope")
    (e,) = parse_har(har(item)).exchanges
    assert e.response_body is None


def test_form_body_becomes_an_object() -> None:
    item = entry("POST", "https://e.com/login", response={})
    item["request"]["postData"] = {  # type: ignore[index]
        "mimeType": "application/x-www-form-urlencoded; charset=UTF-8",
        "text": "user=a&tag=x&tag=y",
    }
    (e,) = parse_har(har(item)).exchanges
    assert e.request_mime == "application/x-www-form-urlencoded"
    assert e.request_body is not None
    assert e.request_body.value == {"user": "a", "tag": ["x", "y"]}


def test_form_params_without_text() -> None:
    item = entry("POST", "https://e.com/login", response={})
    item["request"]["postData"] = {  # type: ignore[index]
        "mimeType": "application/x-www-form-urlencoded",
        "params": [{"name": "user", "value": "a"}],
    }
    (e,) = parse_har(har(item)).exchanges
    assert e.request_body is not None
    assert e.request_body.value == {"user": "a"}


def test_headers_are_lowercased() -> None:
    item = entry("GET", "https://e.com/x", response={}, headers={"X-Api-Key": "k"})
    (e,) = parse_har(har(item)).exchanges
    assert e.request_headers == {"x-api-key": "k"}


def test_broken_entries_are_skipped() -> None:
    capture = parse_har(
        har(
            entry("GET", "https://e.com/ok", response={}),
            {"request": {"method": "GET"}},
            entry("GET", "data:image/png;base64,AAAA"),
            entry("GET", "https://e.com:99999/bad-port"),
            "not an entry",  # type: ignore[arg-type]
        )
    )
    assert len(capture.exchanges) == 1
    assert capture.skipped == 4


@pytest.mark.parametrize("data", [{}, {"log": {}}, {"log": {"entries": {}}}, [], "x"])
def test_not_a_har(data: object) -> None:
    with pytest.raises(HarError, match=r"log\.entries"):
        parse_har(data)


def test_load_har_errors(tmp_path: Path) -> None:
    with pytest.raises(HarError, match="not found"):
        load_har(tmp_path / "missing.har")
    bad = tmp_path / "bad.har"
    bad.write_text("{", encoding="utf-8")
    with pytest.raises(HarError, match="not valid JSON"):
        load_har(bad)


def test_load_har_accepts_bom(tmp_path: Path) -> None:
    path = tmp_path / "bom.har"
    path.write_text("\ufeff" + json.dumps(har(entry("GET", "https://e.com/x", response={}))),
                    encoding="utf-8")  # fmt: skip
    assert len(load_har(path).exchanges) == 1


def test_select_drops_noise() -> None:
    capture = parse_har(
        har(
            entry("GET", "https://e.com/api/users", response=[]),
            entry("OPTIONS", "https://e.com/api/users", response={}),
            entry(
                "GET", "https://e.com/app.js", response_text="x", response_mime="text/javascript"
            ),
            entry("GET", "https://e.com/data.json.map", response={}),
            entry("GET", "https://e.com/blocked", status=0, response={}),
            entry("DELETE", "https://e.com/api/users/1", status=204),
            entry("GET", "https://e.com/page", response_text="<p>", response_mime="text/html"),
            entry("POST", "https://e.com/api/track", request={"e": 1}, status=202),
        )
    )
    kept = [(e.method, e.path) for e in select(capture.exchanges)]
    assert kept == [("GET", "/api/users"), ("DELETE", "/api/users/1"), ("POST", "/api/track")]


def test_host_filter_supports_wildcards() -> None:
    assert host_matches("api.example.com", ["*.example.com"])
    assert host_matches("api.example.com", ["API.EXAMPLE.COM"])
    assert not host_matches("example.org", ["*.example.com"])


def test_json_request_sent_as_text_plain_is_json() -> None:
    item = entry(
        "POST", "https://e.com/x", request={"a": 1}, request_mime="text/plain", response={}
    )
    (e,) = parse_har(har(item)).exchanges
    assert e.request_mime == "application/json"


def test_ipv6_origin_keeps_brackets() -> None:
    (e,) = parse_har(har(entry("GET", "http://[::1]:8080/api/x", response={}))).exchanges
    assert e.origin == "http://[::1]:8080"


def test_absurdly_deep_json_is_skipped_not_fatal() -> None:
    item = entry("GET", "https://e.com/x", response_text="[" * 100_000 + "]" * 100_000)
    (e,) = parse_har(har(item)).exchanges
    assert e.response_body is None


def test_resource_type_and_response_headers() -> None:
    item = entry("GET", "https://e.com/x", response={})
    item["_resourceType"] = "fetch"
    item["response"]["headers"] = [{"name": "Link", "value": '<u>; rel="next"'}]  # type: ignore[index]
    (e,) = parse_har(har(item)).exchanges
    assert e.resource_type == "fetch"
    assert e.response_headers["link"] == '<u>; rel="next"'


def test_unreadable_path_is_a_clean_error(tmp_path: Path) -> None:
    with pytest.raises(HarError, match="cannot read"):
        load_har(tmp_path)  # a folder, not a file
