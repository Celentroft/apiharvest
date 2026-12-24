"""Regenerate the README images, docs/*.png, all from the two bundled captures.

Run: uv run python scripts/screenshot.py [name ...]

Each screen is drawn as SVG, then turned into PNG by a headless browser: GitHub blocks the
font of an SVG, which breaks its borders. The browser fetches that font. ``verify`` also needs
the network: it sends the GET requests of the example client to jsonplaceholder.typicode.com,
a public API made for tests.
"""

import asyncio
import copy
import json
import math
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from rich.console import RenderableType
from rich.text import Text
from textual.pilot import Pilot
from textual.widgets import OptionList

from apiharvest import ui
from apiharvest.cli import app
from apiharvest.diff import compare
from apiharvest.emit.openapi import to_openapi
from apiharvest.emit.report import CaptureInfo, build_report
from apiharvest.explorer import Explorer
from apiharvest.infer.calls import build_calls
from apiharvest.ingest.filter import choose
from apiharvest.ingest.har import Capture, load_har, parse_har
from apiharvest.live import verify as live
from apiharvest.live.record import find_browser
from apiharvest.live.view import LiveExplorer
from apiharvest.model import build_model
from apiharvest.traffic import TrafficView

DOCS = Path("docs")
DRAFTS = Path(tempfile.mkdtemp(prefix="apiharvest-docs-"))
WIDTH = 1800  # pixels: twice the width of a README
FONT_URL = "https://cdnjs.cloudflare.com/ajax/libs/firacode/6.2.0/woff2/FiraCode-{}.woff2"
FONT = "text{font-family:Fira Code,monospace}" + "".join(
    f"@font-face{{font-family:Fira Code;font-weight:{weight};src:url({FONT_URL.format(name)})}}"
    for name, weight in (("Regular", 400), ("Bold", 700))
)
PUBLIC = "examples/jsonplaceholder.har"  # recorded on a public test API
SHOP = "examples/shop.har"  # an invented session: sign-in, tokens, cookies, signatures
SIGN_IN, ORDER = 4, 9  # calls of the shop


def opened(capture: Capture, name: str, *, traffic: bool = False) -> Explorer:
    report, document = described(capture, name)
    calls = build_calls(capture.exchanges)
    return Explorer(report, document, calls=calls, traffic=traffic, animate=False)


def described(capture: Capture, name: str) -> tuple[dict[str, Any], dict[str, Any]]:
    model = build_model(choose(capture.exchanges).exchanges, context=capture.exchanges)
    document = to_openapi(model)
    info = CaptureInfo(name, len(capture.exchanges), capture.skipped, ())
    return build_report(model, document, info), document


def typed(command: str) -> Text:
    return Text.assemble(("\n  $ ", f"bold {ui.ACCENT}"), (command, "bold"))


def draw(name: str, frames: list[RenderableType]) -> None:
    with ui.glyph_set(ui.FANCY):
        ui.save_svg(frames, DRAFTS / f"{name}.svg", f"apiharvest {name}")


# -- one function per image ------------------------------------------------------------------


def banner() -> None:
    """The logo of the terminal, pixel by pixel, over three routes."""
    width, height, pixel, letter = 900, 264, 20, 8.4  # one 14px letter of the font
    rows = [row.plain for row in ui.big_logo() if row.plain.strip()]
    left, top = (width - ui.BIG_LOGO_WIDTH // 2 * pixel) // 2, 44
    logo = "".join(
        f"M{left + x // 2 * pixel} {top + y * pixel}h{pixel}v{pixel}h-{pixel}z"
        for y, row in enumerate(rows)
        for x in range(0, len(row), 2)  # a pixel is two characters wide
        if row[x] != " "
    )
    stops = "".join(
        f'<stop offset="{i / (len(ui.BRAND) - 1)}" stop-color="{color}"/>'
        for i, color in enumerate(ui.BRAND)
    )
    routes = (("GET", "/products/", "{product_id}"), ("POST", "/orders", ""))
    routes += (("GET", "/orders/", "{order_id}"),)
    badge, gap, between = 16, 9, 30
    sizes = [(len(m) * letter + badge, (len(p) + len(v)) * letter) for m, p, v in routes]
    x = (width - sum(a + gap + b for a, b in sizes) - between * (len(routes) - 1)) / 2
    chips = ""
    for (method, path, param), (tag, text) in zip(routes, sizes, strict=True):
        chips += (
            f'<rect x="{x:.1f}" y="198" width="{tag:.1f}" height="26" rx="5" '
            f'fill="{ui.METHOD_COLORS[method]}"/>'
            f'<text x="{x + badge / 2:.1f}" y="216" font-weight="700" fill="{ui.INK}">'
            f"{method}</text>"
            f'<text x="{x + tag + gap:.1f}" y="216" fill="{ui.STRONG}">{path}'
            f'<tspan fill="{ui.PARAM}">{param}</tspan></text>'
        )
        x += tag + gap + text + between
    (DRAFTS / "banner.svg").write_text(
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}">'
        f"<style>{FONT}</style>"
        f'<linearGradient id="g" gradientUnits="userSpaceOnUse" x1="{left}" x2="{width - left}">'
        f"{stops}</linearGradient>"
        f'<rect width="{width}" height="{height}" rx="14" fill="{ui.INK}"/>'
        f'<path d="{logo}" fill="url(#g)"/>'
        f'<text x="{width / 2}" y="163" font-size="18" text-anchor="middle" fill="{ui.MUTED}">'
        "Use the site. Get its API, and a client that runs.</text>"
        f'<g font-size="14">{chips}</g></svg>',
        encoding="utf-8",
    )


def inspect() -> None:
    app(["-q", "inspect", SHOP, "--svg", str(DRAFTS / "inspect.svg")], standalone_mode=False)


def show() -> None:
    args = ["-q", "show", PUBLIC, "GET /users/{user_id}", "--svg", str(DRAFTS / "show.svg")]
    app(args, standalone_mode=False)


async def _route(pilot: Pilot[None], explorer: Explorer, route: str, tab: str) -> None:
    keys = [f"{e['method']} {e['path']}" for e in explorer._endpoints]
    options = explorer.query_one("#endpoints", OptionList)
    options.highlighted = options.get_option_index(str(keys.index(route)))
    await pilot.press(tab)
    await pilot.pause(0.5)


async def explore() -> None:
    explorer = opened(load_har(Path(SHOP)), "shop.har")
    async with explorer.run_test(size=(132, 38)) as pilot:
        await _route(pilot, explorer, "GET /api/v1/products/{product_id}", "1")
        explorer.save_screenshot(filename="explore.svg", path=str(DRAFTS))


async def flow() -> None:
    explorer = opened(load_har(Path(PUBLIC)), "jsonplaceholder.har")
    async with explorer.run_test(size=(132, 36)) as pilot:
        await _route(pilot, explorer, "GET /users/{user_id}/todos", "3")
        explorer.save_screenshot(filename="flow.svg", path=str(DRAFTS))


async def traffic() -> None:
    explorer = opened(load_har(Path(SHOP)), "shop.har", traffic=True)
    async with explorer.run_test(size=(140, 38)) as pilot:
        await pilot.pause(0.5)
        view = explorer.query_one(TrafficView)
        view.select(SIGN_IN)
        await pilot.pause(0.5)
        explorer.save_screenshot(filename="traffic.svg", path=str(DRAFTS))
        view.select(ORDER)
        await pilot.press("4")
        await pilot.pause(0.5)
        explorer.save_screenshot(filename="trace.svg", path=str(DRAFTS))


async def record() -> None:
    """The screen of ``record``, caught while new routes come in."""
    entries = json.loads(Path(SHOP).read_text(encoding="utf-8"))["log"]["entries"]
    more = threading.Event()

    def listen(
        watch: Callable[[list[dict[str, object]]], None], stop: Callable[[], bool]
    ) -> list[dict[str, object]]:
        watch(entries[:6])
        more.wait()
        watch(entries[:-1])
        while not stop():
            time.sleep(0.1)
        return []

    screen = LiveExplorer(listen, lambda _: "", name="shop.example.har", site="shop.example")
    async with screen.run_test(size=(132, 36)) as pilot:
        await pilot.pause(7)  # the first routes are not marked as new any more
        more.set()
        await pilot.pause(2)
        screen.save_screenshot(filename="record.svg", path=str(DRAFTS))
        await pilot.press("q")


def verify() -> None:
    report, _ = described(load_har(Path(PUBLIC)), "jsonplaceholder.har")
    checks = live.verify(report, live.Session(), delay=0.2)
    counts = {k: sum(c.outcome == k for c in checks) for k in ("ok", "changed", "failed")}
    counts["skipped"] = len(checks) - sum(counts.values())
    with ui.glyph_set(ui.FANCY):
        lines = [
            ui.check_line(c.operation, c.outcome, c.status, c.seconds, c.detail) for c in checks
        ]
        frames: list[RenderableType] = [
            typed(f"apiharvest verify {PUBLIC}\n"),
            *lines,
            ui.check_summary(counts),
            Text(),
        ]
    draw("verify", frames)


def diff() -> None:
    """The shop, and the same shop after an invented update."""
    before = json.loads(Path(SHOP).read_text(encoding="utf-8"))
    after = copy.deepcopy(before)
    for entry in after["log"]["entries"]:
        content = entry["response"]["content"]
        path = entry["request"]["url"].removeprefix("https://shop.example")
        if path.startswith("/api/v1/products/"):
            product = json.loads(content["text"])
            product["price"] = str(product["price"])
            product["sku"] = product.pop("tags")[0]
            content["text"] = json.dumps(product)
        if path == "/api/v1/orders":
            sent = json.loads(entry["request"]["postData"]["text"])
            entry["request"]["postData"]["text"] = json.dumps({**sent, "payment_method": "card"})
    reports = [described(parse_har(har), "shop.har")[0] for har in (before, after)]
    changes = [(c.operation, c.breaking, c.what) for c in compare(*reports)]
    with ui.glyph_set(ui.FANCY):
        shown = ui.change_list(changes)
    draw("diff", [typed("apiharvest diff january.har today.har"), shown, Text()])


def to_png(draft: Path) -> None:
    box = re.search(r'viewBox="0 0 ([\d.]+) ([\d.]+)"', draft.read_text(encoding="utf-8"))
    assert box is not None
    width, height = float(box[1]), float(box[2])
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
        subprocess.run(
            [
                find_browser(),
                "--headless=new",
                "--hide-scrollbars",
                "--default-background-color=00000000",
                "--virtual-time-budget=8000",  # the time to load the font
                f"--user-data-dir={profile}",
                f"--force-device-scale-factor={WIDTH / width}",
                f"--window-size={math.ceil(width)},{math.ceil(height)}",
                f"--screenshot={(DOCS / draft.name).with_suffix('.png').resolve()}",
                draft.as_uri(),
            ],
            check=True,
            capture_output=True,
            timeout=90,
        )


IMAGES: dict[str, Callable[[], object]] = {
    f.__name__: f for f in (banner, record, traffic, explore, flow, inspect, show, verify, diff)
}

if __name__ == "__main__":
    for name in sys.argv[1:] or IMAGES:
        done = IMAGES[name]()
        if asyncio.iscoroutine(done):
            asyncio.run(done)
        print(f"drawn: {name}")
    with ThreadPoolExecutor(3) as pool:
        list(pool.map(to_png, sorted(DRAFTS.glob("*.svg"))))
    shutil.rmtree(DRAFTS)
