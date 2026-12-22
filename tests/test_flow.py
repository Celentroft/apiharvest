"""Call chains: where each request value was read from, and what the outputs say about it."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import pytest
from typer.testing import CliRunner

from apiharvest.cli import app
from apiharvest.emit.chains import chains, sequence
from tests.conftest import entry, write_har

BASE = "https://api.test"


def call(method: str, path: str, **kwargs: Any) -> dict[str, object]:
    """An entry without timestamps: calls happen one after the other, in list order."""
    result = entry(method, path if "://" in path else BASE + path, **kwargs)
    del result["startedDateTime"]
    return result


def report(tmp_path: Path, *entries: dict[str, object]) -> dict[str, Any]:
    return run_json(write_har(tmp_path / "c.har", *entries))


def run_json(*hars: Path) -> dict[str, Any]:
    arguments = ["-q", "report", *map(str, hars), "-f", "json"]
    result = CliRunner().invoke(app, arguments)
    assert result.exit_code == 0, result.output
    return cast("dict[str, Any]", json.loads(result.stdout))


def needs(found: dict[str, Any]) -> dict[str, list[tuple[str, str, str, str]]]:
    return {
        f"{e['method']} {e['path']}": [
            (n["in"], n["name"], n["from"], n["take"]) for n in e["needs"]
        ]
        for e in found["endpoints"]
        if e["needs"]
    }


def test_an_id_read_from_a_list_is_traced(tmp_path: Path) -> None:
    found = report(
        tmp_path,
        call("GET", "/users", response=[{"id": 931001, "name": "a"}]),
        call("GET", "/users/931001", response={"id": 931001, "name": "a"}),
    )
    assert needs(found) == {"GET /users/{user_id}": [("path", "user_id", "GET /users", "[].id")]}


def test_a_value_the_client_already_had_is_not_a_chain(tmp_path: Path) -> None:
    found = report(
        tmp_path,
        call("GET", "/search?ref=ab12cd34ef", response={"items": []}),
        call("GET", "/history", response={"last_ref": "ab12cd34ef"}),
        call("GET", "/search?ref=ab12cd34ef", response={"items": []}),
    )
    assert needs(found) == {}


def test_small_numbers_need_matching_names(tmp_path: Path) -> None:
    found = report(
        tmp_path,
        call("GET", "/stats", response={"count": 2, "posts": 7}),
        call("GET", "/posts", response=[{"id": 3}]),
        call("GET", "/comments?page=2", response=[]),
        call("GET", "/comments?postId=3", response=[]),
    )
    assert needs(found) == {"GET /comments": [("query", "postId", "GET /posts", "[].id")]}


def test_a_request_sent_before_the_answer_arrived_cannot_use_it(tmp_path: Path) -> None:
    first = entry("GET", f"{BASE}/session", response={"key": "k9f2m4q8w1e7r3t5y6u2"})
    second = entry("GET", f"{BASE}/data?k=k9f2m4q8w1e7r3t5y6u2", response={})
    first["startedDateTime"] = second["startedDateTime"] = "2026-12-22T10:00:00.000Z"
    first["time"] = second["time"] = 400
    assert needs(report(tmp_path, first, second)) == {}

    second["startedDateTime"] = "2026-12-22T10:00:01.000Z"
    assert "GET /data" in needs(report(tmp_path, first, second))


def test_tokens_come_from_pages_headers_and_cookies(tmp_path: Path) -> None:
    meta = "Zm9vYmFyYmF6cXV4MTIzNDU2Nzg5MA"
    page = call(
        "GET",
        "/app",
        response_text=f'<meta name="csrf-token" content="{meta}">',
        response_mime="text/html",
    )
    page["_resourceType"] = "document"
    login = call("POST", "/login", request={"user": "a"}, response={"ok": True})
    cast("dict[str, Any]", login["response"])["headers"] = [
        {"name": "Set-Cookie", "value": "xsrf=c00kie5ecretvalue123456; Path=/"}
    ]
    write = call(
        "POST",
        "/things",
        request={"name": "n"},
        response={"ok": True},
        headers={"X-CSRF-Token": meta, "X-XSRF-Token": "c00kie5ecretvalue123456"},
    )
    found = needs(report(tmp_path, page, login, write))["POST /things"]
    assert found == [
        ("header", "x-csrf-token", "GET https://api.test/app", "meta csrf-token"),
        ("header", "x-xsrf-token", "POST /login", "cookie xsrf"),
    ]


def test_endpoints_never_wait_for_each_other(tmp_path: Path) -> None:
    found = report(
        tmp_path,
        call("GET", "/a", response={"token_a": "aaaaaaaaaaaaaaaaaaaaaaaa1"}),
        call(
            "GET",
            "/b?t=aaaaaaaaaaaaaaaaaaaaaaaa1",
            response={"token_b": "bbbbbbbbbbbbbbbbbbbbbbbb2"},
        ),
        call("GET", "/a?t=bbbbbbbbbbbbbbbbbbbbbbbb2", response={}),
    )
    assert len(needs(found)) == 1


def test_sequence_lists_the_calls_in_order(tmp_path: Path) -> None:
    found = report(
        tmp_path,
        call("GET", "/shops", response=[{"id": 700001}]),
        call("GET", "/shops/700001/orders", response=[{"id": 800001}]),
        call("GET", "/orders/800001", response={"id": 800001}),
    )
    endpoints = found["endpoints"]
    order = next(e for e in endpoints if e["path"] == "/orders/{order_id}")
    assert [e["path"] for e in sequence(order, endpoints)] == [
        "/shops",
        "/shops/{shop_id}/orders",
    ]
    assert [(c.source, c.take) for c in chains(endpoints)] == [
        ("GET /shops", "[].id"),
        ("GET /shops/{shop_id}/orders", "[].id"),
    ]


def test_several_captures_are_merged(tmp_path: Path) -> None:
    one = write_har(tmp_path / "1.har", call("GET", "/users", response=[{"id": 931001}]))
    two = write_har(tmp_path / "2.har", call("GET", "/users/931001", response={"id": 931001}))
    found = run_json(one, two)
    assert found["capture"] == "1.har + 1 more"
    assert found["summary"]["endpoints"] == 2
    assert "GET /users/{user_id}" in needs(found)


def test_no_captured_value_reaches_any_output(tmp_path: Path) -> None:
    secrets_seen = ["931001", "tok_9f8e7d6c5b4a39281706", "csrfVALUE0123456789abcdef"]
    har = write_har(
        tmp_path / "c.har",
        call(
            "GET",
            "/app",
            response_text=f'<meta name="csrf-token" content="{secrets_seen[2]}">',
            response_mime="text/html",
        ),
        call("POST", "/login", request={"u": "x"}, response={"access_token": secrets_seen[1]}),
        call(
            "GET",
            "/users",
            response=[{"id": 931001}],
            headers={"Authorization": f"Bearer {secrets_seen[1]}"},
        ),
        call(
            "POST",
            "/users/931001/notes",
            request={"owner": 931001},
            response={"ok": True},
            headers={
                "Authorization": f"Bearer {secrets_seen[1]}",
                "X-CSRF-Token": secrets_seen[2],
                "Referer": f"{BASE}/users/931001?t={secrets_seen[1]}",
            },
        ),
    )
    runner = CliRunner()
    commands = [["report", "-f", "json"], ["report", "-f", "md"], ["spec"], ["sdk"], ["inspect"]]
    for command in commands:
        result = runner.invoke(app, ["-q", command[0], str(har), *command[1:]])
        assert result.exit_code == 0, result.output
        assert not [v for v in secrets_seen if v in result.stdout], command


def test_replay_headers_hold_no_data(tmp_path: Path) -> None:
    headers = {
        "Accept": "application/json, text/plain, */*",
        "X-Requested-With": "XMLHttpRequest",
        "Referer": f"{BASE}/account/jane-doe?mail=jane@example.com",
        "User-Agent": "Mozilla/5.0 (secret build)",
        "X-Customer": "jane-doe",
        "X-Api-Version": "1",
    }
    found = report(tmp_path, call("GET", "/me", response={}, headers=headers))
    assert found["endpoints"][0]["replayHeaders"] == {
        "Accept": "application/json, text/plain, */*",
        "X-Requested-With": "XMLHttpRequest",
        "Referer": "https://api.test/",
        "x-api-version": "1",
    }


def test_the_spec_links_responses_to_the_requests_they_feed(tmp_path: Path) -> None:
    har = write_har(
        tmp_path / "c.har",
        call("GET", "/users", response=[{"id": 931001}]),
        call("GET", "/users/931001", response={"id": 931001}),
    )
    result = CliRunner().invoke(app, ["-q", "spec", str(har), "-f", "json"])
    spec = json.loads(result.stdout)
    link = spec["paths"]["/users"]["get"]["responses"]["200"]["links"]["get_user"]
    assert link == {
        "operationId": "get_user",
        "parameters": {"path.user_id": "$response.body#/0/id"},
    }
    assert spec["paths"]["/users/{user_id}"]["get"]["x-needs"][0]["from"] == "GET /users"


def test_snippets_of_a_write_do_not_fetch_a_target(tmp_path: Path) -> None:
    from apiharvest.emit.snippets import snippet  # noqa: PLC0415

    found = report(
        tmp_path,
        call("GET", "/users", response=[{"id": 931001}]),
        call("GET", "/users/931001", response={"id": 931001}),
        call("DELETE", "/users/931001", response={}),
    )
    by_method = {(e["method"], e["path"]): e for e in found["endpoints"]}
    read = snippet(by_method["GET", "/users/{user_id}"], found, "python")
    assert 'user_id = httpx.get("https://api.test/users").json()[0]["id"]' in read
    write = snippet(by_method["DELETE", "/users/{user_id}"], found, "python")
    assert "# user_id: from GET /users -> [].id" in write
    assert "httpx.get" not in write


@pytest.mark.parametrize(
    ("document", "kept"),
    [
        ("query Me { me { name } }", True),
        ("query Me { user(id: 42) { name } }", False),
        ('query Me { user(login: "jane") { name } }', False),
        ("query Me { account(number: 7) { total } }", False),
    ],
)
def test_graphql_documents_with_values_written_in_them_are_dropped(
    tmp_path: Path, document: str, kept: bool
) -> None:
    har = write_har(
        tmp_path / "c.har",
        call("POST", "/graphql", request={"query": document}, response={"data": {"me": {}}}),
    )
    runner = CliRunner()
    assert (document in runner.invoke(app, ["-q", "sdk", str(har)]).stdout) is kept
    assert document not in runner.invoke(app, ["-q", "sdk", str(har), "--no-enums"]).stdout
