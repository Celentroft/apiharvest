"""Regenerate the README images: docs/inspect.svg and docs/show.svg.

Run: uv run python scripts/screenshot.py
"""

from apiharvest.cli import app

EXAMPLE = "examples/jsonplaceholder.har"

for args in (
    ["inspect", EXAMPLE, "--svg", "docs/inspect.svg"],
    ["show", EXAMPLE, "GET /users/{user_id}", "--svg", "docs/show.svg"],
):
    app(["-q", *args], standalone_mode=False)
print("wrote docs/inspect.svg and docs/show.svg")
