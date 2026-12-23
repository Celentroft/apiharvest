"""Regenerate the README images: docs/live.svg, traffic.svg, explore.svg, flow.svg...

Run: uv run python scripts/screenshot.py
"""

import asyncio
import json
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from textual.widgets import OptionList

from apiharvest.cli import app
from apiharvest.emit.openapi import to_openapi
from apiharvest.emit.report import CaptureInfo, build_report
from apiharvest.explorer import Explorer
from apiharvest.infer.calls import build_calls
from apiharvest.ingest.filter import choose
from apiharvest.ingest.har import load_har
from apiharvest.live.view import LiveExplorer
from apiharvest.model import build_model
from apiharvest.traffic import TrafficView

EXAMPLE = "examples/jsonplaceholder.har"
FEATURED = "GET /users/{user_id}"
CHAINED = "GET /users/{user_id}/todos"
SHOP = "examples/shop.har"
SIGN_IN = 4  # the call of the shop that sends, receives and changes the most


def opened(path: str, *, traffic: bool = False) -> tuple[Explorer, dict[str, Any]]:
    capture = load_har(Path(path))
    model = build_model(choose(capture.exchanges).exchanges, context=capture.exchanges)
    document = to_openapi(model)
    info = CaptureInfo(Path(path).name, len(capture.exchanges), capture.skipped, ())
    report = build_report(model, document, info)
    calls = build_calls(capture.exchanges)
    return Explorer(report, document, calls=calls, traffic=traffic, animate=False), report


async def traffic_screenshot() -> None:
    explorer, _ = opened(SHOP, traffic=True)
    async with explorer.run_test(size=(140, 38)) as pilot:
        await pilot.pause(0.5)
        explorer.query_one(TrafficView).select(SIGN_IN)
        await pilot.pause(0.5)
        explorer.save_screenshot(filename="traffic.svg", path="docs")


async def explorer_screenshot() -> None:
    explorer, report = opened(EXAMPLE)
    async with explorer.run_test(size=(132, 36)) as pilot:
        keys = [f"{e['method']} {e['path']}" for e in report["endpoints"]]
        options = explorer.query_one("#endpoints", OptionList)
        for endpoint, tab, name in ((FEATURED, "1", "explore.svg"), (CHAINED, "3", "flow.svg")):
            options.highlighted = options.get_option_index(str(keys.index(endpoint)))
            await pilot.press(tab)
            await pilot.pause(0.5)
            explorer.save_screenshot(filename=name, path="docs")


async def live_screenshot() -> None:
    """The screen of ``record``, caught while new routes come in."""
    entries = json.loads(Path(EXAMPLE).read_text(encoding="utf-8"))["log"]["entries"]
    more = threading.Event()

    def listen(
        watch: Callable[[list[dict[str, object]]], None], stop: Callable[[], bool]
    ) -> list[dict[str, object]]:
        watch(entries[: len(entries) // 2])
        more.wait()
        watch(entries)
        while not stop():
            time.sleep(0.1)
        return []

    site = "jsonplaceholder.typicode.com"
    screen = LiveExplorer(listen, lambda _: "", name=f"{site}.har", site=site)
    async with screen.run_test(size=(132, 36)) as pilot:
        await pilot.pause(7)  # the first routes are not marked as new any more
        more.set()
        await pilot.pause(2)
        screen.save_screenshot(filename="live.svg", path="docs")
        await pilot.press("q")


for args in (
    ["inspect", EXAMPLE, "--svg", "docs/inspect.svg"],
    ["show", EXAMPLE, FEATURED, "--svg", "docs/show.svg"],
):
    app(["-q", *args], standalone_mode=False)
asyncio.run(explorer_screenshot())
asyncio.run(traffic_screenshot())
asyncio.run(live_screenshot())
print("wrote docs/live.svg, traffic.svg, explore.svg, flow.svg, inspect.svg and show.svg")
