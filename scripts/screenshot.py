"""Regenerate the README images: docs/explore.svg, docs/inspect.svg and docs/show.svg.

Run: uv run python scripts/screenshot.py
"""

import asyncio
from pathlib import Path

from textual.widgets import OptionList

from apiharvest.cli import app
from apiharvest.emit.openapi import to_openapi
from apiharvest.emit.report import CaptureInfo, build_report
from apiharvest.explorer import Explorer
from apiharvest.ingest.filter import choose
from apiharvest.ingest.har import load_har
from apiharvest.model import build_model

EXAMPLE = "examples/jsonplaceholder.har"
FEATURED = "GET /users/{user_id}"


async def explorer_screenshot() -> None:
    capture = load_har(Path(EXAMPLE))
    model = build_model(choose(capture.exchanges).exchanges)
    document = to_openapi(model)
    info = CaptureInfo(Path(EXAMPLE).name, len(capture.exchanges), capture.skipped, ())
    report = build_report(model, document, info)
    explorer = Explorer(report, document, animate=False)
    async with explorer.run_test(size=(120, 36)) as pilot:
        index = [f"{e['method']} {e['path']}" for e in report["endpoints"]].index(FEATURED)
        options = explorer.query_one("#endpoints", OptionList)
        options.highlighted = options.get_option_index(str(index))
        await pilot.pause(0.5)
        explorer.save_screenshot(filename="explore.svg", path="docs")


for args in (
    ["inspect", EXAMPLE, "--svg", "docs/inspect.svg"],
    ["show", EXAMPLE, FEATURED, "--svg", "docs/show.svg"],
):
    app(["-q", *args], standalone_mode=False)
asyncio.run(explorer_screenshot())
print("wrote docs/explore.svg, docs/inspect.svg and docs/show.svg")
