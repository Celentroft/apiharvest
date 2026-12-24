"""``record``, full screen: routes show up while traffic arrives."""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable
from typing import Any

from textual.widgets import OptionList, Static

from apiharvest.ingest.har import parse_har
from apiharvest.live.view import LiveExplorer, analyse
from apiharvest.traffic import TrafficView
from tests.conftest import entry, har

FIRST = entry("GET", "https://api.s.test/users/1", response={"id": 1, "name": "a"})
THEN = entry("GET", "https://api.s.test/orders", response=[{"id": "ord_a1b2c3d4", "total": 2}])
LOGIN = entry(
    "POST",
    "https://api.s.test/login",
    request={"email": "a@s.test", "password": "REDACTED"},
    response={"ok": True},
)


class Traffic:
    """Stands for the recording: the test says what the browser saw, then closes it."""

    def __init__(self) -> None:
        self.more = threading.Event()
        self.close = threading.Event()
        self.saved: list[list[dict[str, object]]] = []

    def listen(
        self, watch: Callable[[list[dict[str, object]]], None], stop: Callable[[], bool]
    ) -> list[dict[str, object]]:
        watch([FIRST])
        while not (stop() or self.close.is_set() or self.more.is_set()):
            time.sleep(0.02)
        if self.more.is_set():
            watch([FIRST, THEN, LOGIN])
        while not (stop() or self.close.is_set()):
            time.sleep(0.02)
        return [FIRST, THEN, LOGIN]

    def save(self, entries: list[dict[str, object]]) -> str:
        self.saved.append(entries)
        return "captures/s.test.har"


async def _until(pilot: Any, ready: Callable[[], bool], seconds: float = 10) -> None:
    deadline = time.monotonic() + seconds
    while not ready():
        assert time.monotonic() < deadline, "the screen never got there"
        await pilot.pause(0.05)


def _routes(app: LiveExplorer) -> list[str]:
    options = app.query_one("#endpoints", OptionList)
    rows = [options.get_option_at_index(i) for i in range(options.option_count)]
    return [str(row.prompt) for row in rows if row.id is not None]


def test_nothing_to_show_before_an_api_call() -> None:
    assert analyse(parse_har(har()), "x.har") is None
    page = entry("GET", "https://s.test/", response_mime="text/html", response_text="<p>hi</p>")
    assert analyse(parse_har(har(page)), "x.har") is None


def test_routes_appear_while_recording_and_stay_after() -> None:
    traffic = Traffic()

    async def run() -> None:
        app = LiveExplorer(traffic.listen, traffic.save, name="s.test.har", site="s.test")
        async with app.run_test(size=(140, 40)) as pilot:
            await _until(pilot, lambda: len(_routes(app)) == 1)
            assert app.recording
            assert "/users/{user_id}" in _routes(app)[0]
            traffic.more.set()
            await _until(pilot, lambda: len(_routes(app)) == 3)
            assert any("/orders" in row and "new" in row for row in _routes(app))
            traffic.close.set()  # the browser window is closed: the explorer stays
            await _until(pilot, lambda: not app.recording)
            assert app.saved == "captures/s.test.har" and app.entries == 3
            assert "captures/s.test.har" in str(app.query_one("#brand", Static).visual)
            await pilot.press("q")
        assert not app.is_running

    asyncio.run(run())
    assert len(traffic.saved) == 1


def test_quitting_while_recording_stops_the_browser_and_saves() -> None:
    traffic = Traffic()

    async def run() -> None:
        app = LiveExplorer(traffic.listen, traffic.save, name="s.test.har", site="s.test")
        async with app.run_test(size=(140, 40)) as pilot:
            await _until(pilot, lambda: len(_routes(app)) == 1)
            await pilot.press("q")
            await _until(pilot, lambda: not app.is_running)
        assert app.saved == "captures/s.test.har"

    asyncio.run(run())
    assert len(traffic.saved) == 1


def test_a_browser_that_fails_is_reported() -> None:
    def listen(
        watch: Callable[[list[dict[str, object]]], None], stop: Callable[[], bool]
    ) -> list[dict[str, object]]:
        raise RuntimeError("no browser")

    async def run() -> None:
        app = LiveExplorer(listen, lambda _: "unused", name="x.har", site="s.test")
        async with app.run_test() as pilot:
            await _until(pilot, lambda: app.error is not None)

    asyncio.run(run())


def test_calls_are_followed_with_their_data() -> None:
    traffic = Traffic()

    async def run() -> None:
        app = LiveExplorer(traffic.listen, traffic.save, name="s.test.har", site="s.test")
        async with app.run_test(size=(140, 40)) as pilot:
            await _until(pilot, lambda: len(_routes(app)) == 1)
            await pilot.press("t")
            view = app.query_one(TrafficView)
            await _until(pilot, lambda: view.current == 1)
            traffic.more.set()
            await _until(pilot, lambda: view.current == 3)  # the newest one
            await pilot.press("k")
            assert view.current == 2
            assert not app.following
            traffic.close.set()
            await _until(pilot, lambda: not app.recording)
            await pilot.pause(0.3)
            assert view.current == 2  # what is being read stays there
            await pilot.press("t")
            await pilot.pause()
            assert not view.display
            assert app.check_action("traffic", ())
            assert not app.check_action("routes", ())

    asyncio.run(run())
