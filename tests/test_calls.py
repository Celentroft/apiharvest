"""What each call sent, got back and changed, and how calls feed each other."""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from apiharvest.emit import replay
from apiharvest.infer.calls import Call, build_calls
from apiharvest.ingest.har import load_har, parse_har
from tests.conftest import entry, har

SHOP = Path("examples/shop.har")
START = datetime(2026, 12, 1, tzinfo=UTC)
TOKEN = "demo-token-000000000001"


def at(
    seconds: float,
    call: dict[str, Any],
    *,
    took: float = 0.05,
    cookies: tuple[str, ...] = (),
    sequence: int | None = None,
) -> dict[str, Any]:
    """``call`` sent ``seconds`` after the start, answered with these ``Set-Cookie`` lines."""
    call["startedDateTime"] = (START + timedelta(seconds=seconds)).isoformat()
    call["time"] = took * 1000
    call["response"]["headers"] = [{"name": "Set-Cookie", "value": line} for line in cookies]
    if sequence is not None:
        call["_sequence"] = sequence
    return call


def get(path: str, **more: Any) -> dict[str, Any]:
    return entry("GET", f"https://s.test{path}", **{"response": {"ok": True}, **more})


def calls_of(*entries: dict[str, Any]) -> list[Call]:
    return build_calls(parse_har(har(*entries)).exchanges)


def changes(call: Call) -> list[tuple[str, str]]:
    return [(change.kind, change.name) for change in call.changes]


@pytest.fixture(scope="module")
def shop() -> dict[str, Call]:
    calls = build_calls(load_har(SHOP).exchanges)
    return {f"{c.exchange.method} {c.exchange.path}": c for c in calls}


def test_values_are_followed_from_one_call_to_the_next(shop: dict[str, Call]) -> None:
    order = shop["POST /api/v1/orders"]
    came = {s.place: (s.given.call, s.given.place) for s in order.uses if s.given}
    login, cart = shop["POST /api/v1/login"].number, shop["POST /api/v1/cart/items"].number
    assert came["header authorization"] == (login, "body access_token")
    assert came["header x-csrf-token"] == (shop["GET /"].number, "meta csrf-token")
    assert came["body cart_id"] == (cart, "body cart_id")
    assert came["cookie sid"] == (login, "cookie sid")
    assert order.sources == [shop["GET /"].number, login, cart]
    assert order.users == [shop["GET /api/v1/orders/ord_2026a118c4"].number]
    item = shop["POST /api/v1/cart/items"]
    product = next(s for s in item.uses if s.place == "body product_id")
    assert product.given is not None
    assert product.given.place == "body items[].id"


def test_values_no_answer_gave_say_how_they_behave(shop: dict[str, Call]) -> None:
    notes = {s.place: s.note for s in shop["GET /api/v1/products"].made}
    assert notes == {
        "header x-device-id": "the same in all 8 calls",
        "header x-signature": "a new one on each call",
    }


def test_a_timestamp_is_named(tmp_path: Path) -> None:
    millis = int(START.timestamp() * 1000) + 40
    (call,) = calls_of(at(0, get(f"/feed?ts={millis}")))
    assert [(s.place, s.note) for s in call.made] == [("query ts", "the time of the call")]


def test_an_answer_is_only_known_once_it_has_arrived() -> None:
    slow = at(0, get("/token", response={"token": TOKEN}), took=5)
    meanwhile = at(1, get("/a", headers={"X-Key": TOKEN}))
    after = at(6, get("/b", headers={"X-Key": TOKEN}))
    _, first, second = calls_of(slow, meanwhile, after)
    assert first.uses == []
    assert [s.place for s in first.made] == ["header x-key"]
    assert second.uses == []  # the page had it before the answer: the answer did not give it


def test_short_values_need_matching_names() -> None:
    listing = at(0, get("/users", response=[{"id": 7, "age": 42}]))
    user, page = at(1, get("/users/7")), at(2, get("/news?page=42"))
    _, first, second = calls_of(listing, user, page)
    assert [(s.place, s.given.place) for s in first.uses if s.given] == [("path", "body [].id")]
    assert second.uses == []


def test_a_redirect_gives_the_code_it_carries() -> None:
    redirect = at(0, get("/authorize", status=302))
    redirect["response"]["headers"] = [
        {"name": "Location", "value": f"https://s.test/back?code={TOKEN}"}
    ]
    exchange = at(1, entry("POST", "https://s.test/token", request={"code": TOKEN}, response={}))
    _, call = calls_of(redirect, exchange)
    assert [s.given.place for s in call.uses if s.given] == ["redirect code"]


def test_the_cookie_jar_is_replayed() -> None:
    both = {"Cookie": "sid=one; lang=en"}
    calls = calls_of(
        at(0, get("/"), cookies=("sid=one; HttpOnly", "lang=en; Path=/")),
        at(1, get("/same", headers=both), cookies=("lang=en",)),
        at(2, get("/login", headers=both), cookies=("sid=two; HttpOnly",)),
        at(3, get("/page", headers={"Cookie": "sid=two; lang=en; theme=dark"})),
        at(4, get("/out"), cookies=("sid=; Max-Age=0", "lang=x; Max-Age=60; Expires=Thu, 01 Jan 1970 00:00:00 GMT",
                                    "theme=; Expires=Thu, 01 Jan 1970 00:00:00 GMT")),
    )  # fmt: skip
    assert changes(calls[0]) == [("new", "sid"), ("new", "lang")]
    assert changes(calls[1]) == [("same", "lang")]
    assert calls[1].stored == []
    assert changes(calls[2]) == [("changed", "sid")]
    assert (calls[2].changes[0].before, calls[2].changes[0].after) == ("one", "two")
    assert changes(calls[3]) == [("page", "theme")]  # no answer set it: a script did
    # Max-Age wins over Expires.
    assert changes(calls[4]) == [("removed", "sid"), ("changed", "lang"), ("removed", "theme")]
    assert {n: (c.value, c.set_by) for n, c in calls[3].jar.items()} == {
        "sid": ("two", 3), "lang": ("en", 1), "theme": ("dark", None),
    }  # fmt: skip
    assert set(calls[4].jar) == {"lang"}


def test_a_cookie_sent_before_its_new_value_arrived_is_not_a_change() -> None:
    old, new = {"Cookie": "sid=one"}, {"Cookie": "sid=two"}
    calls = calls_of(
        at(0, get("/a", headers=old)),  # already signed in when the capture starts
        at(1, get("/renew", headers=old), cookies=("sid=two",)),
        at(1.01, get("/b", headers=old)),
        at(2, get("/c", headers=old)),
        at(3, get("/d", headers=new)),
    )
    assert [changes(c) for c in calls] == [[], [("changed", "sid")], [], [], []]


def test_cookies_written_by_the_page_show_in_a_recording() -> None:
    first, then = get("/"), get("/api", headers={"Cookie": "made=by-a-script"})
    recorded = calls_of(at(0, first, sequence=0), at(1, then, sequence=4))
    assert changes(recorded[1]) == [("page", "made")]
    assert [c.number for c in recorded] == [1, 5]  # numbers stay while slow calls come in


def test_several_cookie_lines_are_all_read() -> None:
    call = at(0, get("/"))
    call["request"]["headers"] = [{"name": "cookie", "value": v} for v in ("a=1", "b=2")]
    assert set(calls_of(call)[0].jar) == {"a", "b"}


# -- sending a call again ------------------------------------------------------------------


def test_replay_sends_exactly_what_was_captured(tmp_path: Path) -> None:
    body = {"name": 'it\'s "quoted"', "n": 1}
    call = entry("POST", "https://s.test/a?b=1&c=%20", request=body, response={},
                 headers={"Authorization": f"Bearer {TOKEN}", "Host": "s.test", ":path": "/a",
                          "Content-Length": "3"})  # fmt: skip
    (exchange,) = parse_har(har(call)).exchanges
    command = replay.curl(exchange)
    assert command.startswith("curl 'https://s.test/a?b=1&c=%20'")
    assert f"-H 'authorization: Bearer {TOKEN}'" in command
    assert "-X" not in command  # curl posts by itself when there is a body
    assert not any(word in command for word in ("host:", ":path", "content-length"))

    fake = tmp_path / "httpx.py"
    fake.write_text(
        "import json\n"
        "class R: status_code, text = 200, ''\n"
        "def request(method, url, headers=None, content=None):\n"
        "    print(json.dumps([method, url, headers, content.decode()]))\n"
        "    return R\n",
        encoding="utf-8",
    )
    (tmp_path / "call.py").write_text(replay.python(exchange), encoding="utf-8")
    done = subprocess.run(
        [sys.executable, "call.py"], cwd=tmp_path, capture_output=True, text=True, check=True
    )
    method, url, headers, content = json.loads(done.stdout.splitlines()[0])
    assert (method, url) == ("POST", "https://s.test/a?b=1&c=%20")
    assert headers == {"authorization": f"Bearer {TOKEN}"}
    assert json.loads(content) == body


def test_replay_names_the_method_when_curl_would_guess_wrong() -> None:
    calls = [entry("DELETE", "https://s.test/a"), entry("PUT", "https://s.test/a", request={})]
    first, second = parse_har(har(*calls)).exchanges
    assert "-X DELETE" in replay.curl(first)
    assert "-X PUT" in replay.curl(second)
    assert "--data-raw" in replay.curl(second)
