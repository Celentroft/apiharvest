"""The traffic view: captured values on screen, secrets masked, links between calls."""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from rich.text import Text
from textual.widgets import Input, OptionList, Tree

from apiharvest.cli import app as cli
from apiharvest.emit.openapi import to_openapi
from apiharvest.emit.report import CaptureInfo, build_report
from apiharvest.explorer import Explorer
from apiharvest.infer.calls import build_calls
from apiharvest.ingest.filter import choose
from apiharvest.ingest.har import load_har, parse_har
from apiharvest.model import build_model
from apiharvest.traffic import (
    TrafficView,
    ValueScreen,
    cut,
    decoded,
    is_secret,
    mask,
    route_of,
    title_of,
)
from tests.conftest import entry, har

SHOP = Path("examples/shop.har")
LOGIN, CART, ORDERS = 4, 8, 9


def _explorer(path: Path = SHOP) -> Explorer:
    capture = load_har(path)
    model = build_model(choose(capture.exchanges).exchanges, context=capture.exchanges)
    document = to_openapi(model)
    info = CaptureInfo(path.name, len(capture.exchanges), capture.skipped, ())
    report = build_report(model, document, info)
    calls = build_calls(capture.exchanges)
    return Explorer(report, document, calls=calls, traffic=True, animate=False)


def _drive(steps: Callable[[Explorer, TrafficView, Any], Awaitable[None]]) -> None:
    async def run() -> None:
        app = _explorer()
        async with app.run_test(size=(150, 60)) as pilot:
            await pilot.pause(0.2)
            await steps(app, app.query_one(TrafficView), pilot)

    asyncio.run(run())


def _lines(view: TrafficView, tab: str) -> list[str]:
    """What the lines of a tab read, opened or not."""
    found: list[str] = []
    stack = [view.query_one(f"#{tab}-tree", Tree).root]
    while stack:
        node = stack.pop()
        found.append(str(node.label))
        stack.extend(reversed(node.children))
    return found


def _line(view: TrafficView, tab: str, start: str) -> str:
    return next(line for line in _lines(view, tab) if line.startswith(start))


def _rows(view: TrafficView) -> list[str]:
    options = view.query_one("#calls", OptionList)
    return [str(options.get_option_at_index(i).prompt) for i in range(options.option_count)]


def test_values_are_cut_masked_and_decoded() -> None:
    assert cut("short") == "short"
    assert cut("a\n  b") == "a b"
    long = cut("x" * 500, 40)
    assert len(long) <= 40
    assert long.endswith("… (500 chars)")
    assert is_secret("access_token")
    assert is_secret("x-csrf-token")
    assert not is_secret("author")
    assert not is_secret("cookie lang", "en")
    assert is_secret("cookie anything", "a-long-session-value")
    assert mask("token", "abcdefghijklmnop") == "abcd•••• (16 chars)"
    typed = "x" * 24
    assert "x" not in mask("password", typed)  # not even its first letters

    encoded = base64.b64encode(json.dumps({"os": "Windows"}).encode()).decode()
    assert json.loads(decoded(encoded) or "") == {"os": "Windows"}
    assert decoded("%7B%22a%22%3A1%7D") == '{\n  "a": 1\n}'
    assert decoded("just-a-long-enough-identifier") is None
    assert decoded("12345678901234567890") is None


def test_a_call_shows_what_it_sent_received_and_changed() -> None:
    async def steps(app: Explorer, view: TrafficView, pilot: Any) -> None:
        view.select(LOGIN)
        await pilot.pause()
        assert "ada@shop.example" in _line(view, "data", "email")
        assert "demo-" not in _line(view, "data", "access_token")
        assert "→ #5 #6 #7 +4" in _line(view, "data", "access_token")
        assert "← #1" in _line(view, "data", "x-csrf-token")
        assert "changed" in _line(view, "data", "~ sid")
        screen = app.export_screenshot().replace("&#160;", " ")
        assert "sign-in" in screen
        assert "uses data of #1" in screen

        await pilot.press("m")  # secrets, on demand
        await pilot.pause()
        assert "demo-access-token-of-ada-0001" in _line(view, "data", "access_token")

    _drive(steps)


def test_only_requests_that_matter_are_listed() -> None:
    async def steps(app: Explorer, view: TrafficView, pilot: Any) -> None:
        assert not any("app.js" in row for row in _rows(view))
        assert any("later" in row for row in _rows(view))  # one group per thing the user did
        await pilot.press("a")
        await pilot.pause()
        assert any("app.js" in row for row in _rows(view))

    _drive(steps)


def test_a_value_is_found_wherever_it_was_sent() -> None:
    async def steps(app: Explorer, view: TrafficView, pilot: Any) -> None:
        await pilot.press("slash", *"cart_90b1c7e2")
        await pilot.pause()
        rows = [row for row in _rows(view) if "/api/" in row]
        assert len(rows) == 2
        await pilot.press("escape")
        await pilot.pause()
        assert view.query_one("#call-search", Input).value == ""
        assert len(_rows(view)) > 10

    _drive(steps)


def test_links_lead_to_the_other_call() -> None:
    async def steps(app: Explorer, view: TrafficView, pilot: Any) -> None:
        view.select(ORDERS)
        await pilot.press("4")
        await pilot.pause()
        trace = _lines(view, "trace")
        assert any(line.startswith("body cart_id") and f"#{CART}" in line for line in trace)
        assert any("x-signature" in line and "a new one on each call" in line for line in trace)
        tree = view.query_one("#trace-tree", Tree)
        tree.focus()
        tree.move_cursor(tree.root.children[0].children[0])  # the bearer token
        await pilot.press("enter")
        await pilot.pause()
        assert view.current == LOGIN

    _drive(steps)


def test_lines_fit_a_tab_opened_for_the_first_time() -> None:
    async def run() -> None:
        app = _explorer()
        async with app.run_test(size=(110, 40)) as pilot:
            await pilot.pause(0.2)
            view = app.query_one(TrafficView)
            view.select(ORDERS)
            await pilot.press("4")
            await pilot.pause(0.2)
            tree = view.query_one("#trace-tree", Tree)
            leaves = [n for section in tree.root.children for n in section.children]
            room = tree.scrollable_content_region.width - 3 * 2  # two levels of guides
            assert all(Text.from_markup(str(n.label)).cell_len <= room for n in leaves)
            assert any(str(n.label).endswith("…") for n in leaves)

    asyncio.run(run())


def test_a_long_value_opens_in_full() -> None:
    async def steps(app: Explorer, view: TrafficView, pilot: Any) -> None:
        view.select(7)
        await pilot.pause()
        assert "… (237 chars)" in _line(view, "data", "description")
        tree = view.query_one("#data-tree", Tree)
        body = tree.root.children[1].children[0]
        tree.focus()
        tree.move_cursor(next(n for n in body.children if str(n.label).startswith("description")))
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, ValueScreen)
        await pilot.press("escape")
        await pilot.pause()
        assert not isinstance(app.screen, ValueScreen)

    _drive(steps)


def test_a_closed_list_is_filled_when_opened() -> None:
    async def steps(app: Explorer, view: TrafficView, pilot: Any) -> None:
        view.select(6)
        await pilot.pause()
        items = view.query_one("#data-tree", Tree).root.children[1].children[0].children[0]
        second = items.children[1]
        assert "Linen notebook" in str(second.label)  # its first fields, while closed
        assert not second.children
        second.expand()
        await pilot.pause()
        assert [str(n.label).split()[0] for n in second.children][:2] == ["id", "name"]

    _drive(steps)


def test_long_lists_come_a_page_at_a_time(tmp_path: Path) -> None:
    path = tmp_path / "long.har"
    call = entry("GET", "https://s.test/api/n", response={"n": list(range(230))})
    path.write_text(json.dumps(har(call)), encoding="utf-8")

    async def run() -> None:
        app = _explorer(path)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.2)
            tree = app.query_one(TrafficView).query_one("#data-tree", Tree)
            numbers = tree.root.children[1].children[0].children[0]
            numbers.expand()
            await pilot.pause()
            assert len(numbers.children) == 101
            assert "130 more" in str(numbers.children[-1].label)
            tree.focus()
            tree.move_cursor(numbers.children[-1])
            await pilot.press("enter")
            await pilot.pause()
            assert len(numbers.children) == 201

    asyncio.run(run())


def test_the_two_views_lead_to_each_other(monkeypatch: pytest.MonkeyPatch) -> None:
    async def steps(app: Explorer, view: TrafficView, pilot: Any) -> None:
        copied: list[str] = []
        monkeypatch.setattr(app, "copy_to_clipboard", copied.append)
        view.select(CART)
        await pilot.press("c", "p")
        assert copied[0].startswith("curl https://shop.example/api/v1/cart/items")
        assert "demo-access-token-of-ada-0001" in copied[0]
        compile(copied[1], "copied", "exec")

        await pilot.press("t")
        await pilot.pause()
        assert not view.display
        route = app.query_one("#endpoints", OptionList).highlighted_option
        assert route is not None
        assert "/api/v1/cart/items" in str(route.prompt)
        await pilot.press("3")  # keys have their meaning of this view again
        await pilot.press("t")
        await pilot.pause()
        assert view.display
        assert view.current == CART

    _drive(steps)


def test_a_call_finds_its_most_precise_route() -> None:
    endpoints: list[dict[str, object]] = [
        {"method": "GET", "path": "/users/{user_id}"},
        {"method": "GET", "path": "/users/me"},
        {"method": "POST", "path": "/graphql#Me"},
        {"method": "POST", "path": "/graphql#Cart"},
    ]
    calls = [
        entry("GET", "https://s.test/users/me"),
        entry("GET", "https://s.test/users/12"),
        entry("POST", "https://s.test/graphql", request={"operationName": "Cart", "query": "query Cart { id }"}),
        entry("GET", "https://s.test/users/12/orders"),
    ]  # fmt: skip
    exchanges = parse_har(har(*calls)).exchanges
    assert [route_of(endpoints, e) for e in exchanges] == [1, 0, 3, None]
    assert title_of(exchanges[2]) == "/graphql#Cart"


def test_captured_values_stay_out_of_the_documents(tmp_path: Path) -> None:
    """The view shows them; what the other commands write still does not hold them."""
    for command, name in (("spec", "o.yaml"), ("sdk", "c.py"), ("report", "r.md")):
        output = tmp_path / name
        cli(["-q", command, str(SHOP), "-o", str(output)], standalone_mode=False)
        text = output.read_text(encoding="utf-8")
        for value in ("demo-access", "demo-csrf", "demo-device", "ada@", "Oak tray", "cart_90b1"):
            assert value not in text, (command, value)
