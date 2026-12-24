"""``diff``: what changed between two captures of one API."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from apiharvest.cli import app
from apiharvest.diff import compare
from tests.conftest import entry, write_har

runner = CliRunner()
ENV = {"COLUMNS": "160", "NO_COLOR": "1"}
BASE = "https://api.example.com/api"


def _capture(path: Path, *, moved_on: bool) -> Path:
    me = {"id": "u_1a2b3c4d"} if moved_on else {"id": "u_1a2b3c4d", "name": "Quentin Doe"}
    price: object = "31337" if moved_on else 31337
    sent = {"title": "Hat", **({"currency": "EUR"} if moved_on else {})}
    entries = [
        entry("GET", f"{BASE}/me", response=me),
        entry("GET", f"{BASE}/items", response=[{"id": "item_a1b2c3d4", "price": price}]),
        entry("POST", f"{BASE}/items", request=sent, response={"ok": True}),
        entry("GET", f"{BASE}/stats", response={"total": 3}, status=401 if moved_on else 200),
    ]
    entries.append(entry("GET", f"{BASE}/{'health' if moved_on else 'legacy'}", response={"a": 1}))
    return write_har(path, *entries)


def test_what_breaks_and_what_does_not(tmp_path: Path) -> None:
    old = _capture(tmp_path / "old.har", moved_on=False)
    new = _capture(tmp_path / "new.har", moved_on=True)
    saved = tmp_path / "changes.json"
    result = runner.invoke(app, ["diff", str(old), str(new), "-o", str(saved)], env=ENV)
    assert result.exit_code == 1, result.output
    changes = {
        (c["operation"], c["what"]): c["breaking"]
        for c in json.loads(saved.read_text("utf-8"))["changes"]
    }
    assert changes[("GET /api/me", "name is gone")] is True
    assert changes[("GET /api/items", "[].price: number became string")] is True
    assert changes[("POST /api/items", "body.currency is now sent: the site may require it")]
    assert changes[("GET /api/stats", "no longer succeeds (answers 401)")] is True
    assert changes[("GET /api/legacy", "not seen in the new capture")] is False
    assert changes[("GET /api/health", "new endpoint")] is False
    assert "name is gone" in result.output and "4 breaking" in result.output
    report = result.output + saved.read_text("utf-8")
    assert "Quentin" not in report and "31337" not in report


def test_same_api_exits_zero(tmp_path: Path) -> None:
    old = _capture(tmp_path / "old.har", moved_on=False)
    result = runner.invoke(app, ["diff", str(old), str(old)], env=ENV)
    assert result.exit_code == 0, result.output
    assert "0 breaking" in result.output


def test_a_route_that_became_a_parameter_is_the_same_endpoint() -> None:
    def report(path: str) -> dict[str, object]:
        endpoint = {
            "method": "GET",
            "path": path,
            "parameters": [],
            "requestBody": None,
            "responses": [{"status": 200}],
            "security": [],
        }
        return {"endpoints": [endpoint], "schemas": {}, "summary": {}}

    assert compare(report("/sets/rap"), report("/sets/{set_id}")) == []
