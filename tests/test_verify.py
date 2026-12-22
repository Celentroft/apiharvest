"""``verify``: the generated client's reads against a local site that has moved on."""

from __future__ import annotations

import json
import secrets
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from typer.testing import CliRunner

from apiharvest.cli import app
from apiharvest.live.verify import drift
from tests.conftest import entry, write_har

runner = CliRunner()
ENV = {"COLUMNS": "160", "NO_COLOR": "1"}


@dataclass
class Site:
    sid: str = field(default_factory=lambda: secrets.token_hex(16))
    token: str = field(default_factory=lambda: secrets.token_hex(24))
    port: int = 0
    # (server, method, path, credentials received)
    seen: list[tuple[str, str, str, str]] = field(default_factory=list[tuple[str, str, str, str]])

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def elsewhere(self) -> str:
        return f"http://localhost:{self.port}"  # same server, another host for the client


class _Handler(BaseHTTPRequestHandler):
    site: Site

    def log_message(self, format: str, *args: object) -> None:
        pass

    def _note(self, method: str) -> str:
        host = self.headers.get("host", "").split(":")[0]
        proof = f"{self.headers.get('cookie', '')} {self.headers.get('authorization', '')}"
        self.site.seen.append((host, method, self.path, proof.strip()))
        return host

    def do_GET(self) -> None:
        host = self._note("GET")
        if host == "localhost":
            return self._reply(200, {"public": True})
        if self.headers.get("authorization") != f"Bearer {self.site.token}":
            return self._reply(401, {"error": "sign in"})
        if f"sid={self.site.sid}" not in self.headers.get("cookie", ""):
            return self._reply(401, {"error": "sign in"})
        answers: dict[str, object] = {
            "/api/me": {"id": "u_1a2b3c4d", "name": "Someone"},
            "/api/items": [{"id": "item_a1b2c3d4", "price": 3}],
            "/api/items/item_a1b2c3d4": {"id": "item_a1b2c3d4", "title": "A"},
            "/api/stats": {"total": "3"},  # was {"count": 3}
        }
        if self.path == "/api/away":
            return self._reply(302, {}, Location=f"{self.site.elsewhere}/landing")
        if self.path in answers:
            return self._reply(200, answers[self.path])
        return self._reply(404, {"error": "gone"})

    def do_POST(self) -> None:
        self._note("POST")
        self._reply(200, {})

    def _reply(self, status: int, body: object, **headers: str) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        for name, value in {"Content-Type": "application/json", **headers}.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture
def site() -> Iterator[Site]:
    state = Site()
    handler = type("Handler", (_Handler,), {"site": state})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    state.port = server.server_port
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield state
    finally:
        server.shutdown()
        server.server_close()


def captured(site: Site, path: Path, *, extra: bool = True) -> Path:
    proof = {"Cookie": f"sid={site.sid}", "Authorization": f"Bearer {site.token}"}

    def get(route: str, response: object) -> dict[str, object]:
        return entry("GET", site.base + route, response=response, headers=proof)

    entries = [
        get("/api/me", {"id": "u_1a2b3c4d", "name": "Someone"}),
        get("/api/items", [{"id": "item_a1b2c3d4", "price": 3}]),
        get("/api/items/item_a1b2c3d4", {"id": "item_a1b2c3d4", "title": "A"}),
        entry("POST", f"{site.base}/api/items", request={"title": "B"}, response={}, headers=proof),
    ]
    if extra:
        entries += [
            get("/api/stats", {"count": 3}),
            get("/api/gone", {"ok": True}),
            get("/api/logout", {"ok": True}),
            get("/api/search?q=shoes", {"hits": []}),
            get("/api/away", {"public": True}),
            entry("GET", f"{site.elsewhere}/pub", response={"public": True}),
        ]
    for second, item in enumerate(entries):  # one after the other, as a browser does
        item["startedDateTime"] = f"2026-12-22T00:00:{second:02}.000Z"
    return write_har(path, *entries)


def test_what_still_works(site: Site, tmp_path: Path) -> None:
    har = captured(site, tmp_path / "site.har")
    result = runner.invoke(
        app,
        [
            "verify",
            str(har),
            "--all-hosts",
            "--yes",
            "--delay",
            "0",
            "-o",
            str(tmp_path / "v.json"),
        ],
        env=ENV,
    )
    assert result.exit_code == 1, result.output  # /api/gone failed
    checks = {
        c["operation"]: c for c in json.loads((tmp_path / "v.json").read_text("utf-8"))["checks"]
    }
    outcomes = {operation: c["outcome"] for operation, c in checks.items()}
    assert outcomes["GET /api/me"] == "ok"
    assert outcomes["GET /api/items"] == "ok"
    assert outcomes["GET /api/items/{item_id}"] == "ok"  # its id came from the list
    assert outcomes["GET /api/stats"] == "changed"
    assert "count is gone" in checks["GET /api/stats"]["detail"]
    assert outcomes["GET /api/gone"] == "failed" and checks["GET /api/gone"]["status"] == 404
    assert outcomes["GET /api/logout"] == "skipped"
    assert outcomes["GET /api/search"] == "skipped"
    assert "POST /api/items" not in outcomes

    methods = {method for _, method, _, _ in site.seen}
    paths = {path for _, _, path, _ in site.seen}
    assert methods == {"GET"} and "/api/logout" not in paths
    # The other host is called, but never handed the session: not directly, not by redirect.
    away = [(path, proof) for host, _, path, proof in site.seen if host == "localhost"]
    assert {path for path, _ in away} == {"/pub", "/landing"}
    assert all(proof == "" for _, proof in away)

    report = result.output + (tmp_path / "v.json").read_text("utf-8")
    assert site.sid not in report and site.token not in report


def test_all_good_exits_zero_and_nothing_is_sent_unasked(site: Site, tmp_path: Path) -> None:
    har = captured(site, tmp_path / "site.har", extra=False)
    asked = runner.invoke(app, ["verify", str(har)], env=ENV)
    assert asked.exit_code != 0 and "--yes" in asked.output and not site.seen

    result = runner.invoke(app, ["verify", str(har), "--yes", "--delay", "0"], env=ENV)
    assert result.exit_code == 0, result.output
    assert "3 ok" in result.output and "0 failed" in result.output


def test_without_the_session(site: Site, tmp_path: Path) -> None:
    har = captured(site, tmp_path / "site.har", extra=False)
    result = runner.invoke(
        app, ["verify", str(har), "--yes", "--delay", "0", "--no-session"], env=ENV
    )
    assert result.exit_code == 1
    assert "401" in result.output and "session expired?" in result.output
    assert all(proof == "" for _, _, _, proof in site.seen)


@pytest.mark.parametrize(
    ("schema", "value", "expected"),
    [
        ({"type": "integer"}, 1.5, []),
        ({"type": "integer"}, None, []),
        ({"type": "string"}, 3, ["answer: string expected, got number"]),
        ({"anyOf": [{"type": "string"}, {"type": "integer"}]}, 3, []),
        ({"type": "array", "items": {"$ref": "#/components/schemas/T"}}, [{}], ["[].a is gone"]),
        ({"type": "object", "properties": {"b": {"type": "string"}}}, {"b": 1, "new": 2},
         ["b: string expected, got number"]),
    ],
)  # fmt: skip
def test_drift(schema: dict[str, object], value: object, expected: list[str]) -> None:
    schemas: dict[str, dict[str, object]] = {
        "T": {"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"]}
    }
    assert drift(schema, value, schemas) == expected
