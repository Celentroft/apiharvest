"""``record``: the pure parts, then a real headless browser against a local site."""

from __future__ import annotations

import json
import os
import secrets
import sys
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast

import pytest
from typer.testing import CliRunner

from apiharvest.cli import app
from apiharvest.ingest.har import load_har
from apiharvest.live import record as record_module
from apiharvest.live.record import RecordError, Traffic, blank, find_browser, record, write_har

PASSWORD = secrets.token_urlsafe(12)  # the fake site's, new on every run

PAGE = """<!doctype html><meta name="csrf-token" content="tok-123456789"><script>
const send = (url, type, body) =>
  fetch(url, {method: 'POST', headers: {'Content-Type': type}, body});
(async () => {
  await send('/api/login', 'application/json', JSON.stringify({user: {password: '@PASSWORD@'}}));
  await send('/api/form', 'application/x-www-form-urlencoded', 'email=a&password=@PASSWORD@');
  const items = await (await fetch('/api/old')).json();
  await (await fetch('/api/items/' + items[0].id)).json();
  window.open('/popup');
})();
</script>"""
POPUP = "<script>fetch('/api/popup').then(r => r.json()).then(() => fetch('/done'))</script>"


@pytest.mark.parametrize(
    ("body", "content_type", "expected"),
    [
        ('{"a": {"password": "x1"}, "b": 2}', "application/json", '{"a": {"password": "REDACTED"}, "b": 2}'),
        ('{"q":1}', "application/json", '{"q":1}'),
        ("u=a&user_pwd=x1", "application/x-www-form-urlencoded", "u=a&user_pwd=REDACTED"),
        (
            '--B\r\nContent-Disposition: form-data; name="password"\r\n\r\nx1\r\n--B--\r\n',
            "multipart/form-data; boundary=B",
            '--B\r\nContent-Disposition: form-data; name="password"\r\n\r\nREDACTED\r\n--B--\r\n',
        ),
    ],
)  # fmt: skip
def test_passwords_are_blanked(body: str, content_type: str, expected: str) -> None:
    assert blank(body, content_type) == expected


def test_events_become_har_entries() -> None:
    traffic = Traffic()
    request = {"method": "GET", "url": "https://s.test/a?password=x1", "headers": {}}
    events: list[tuple[str, dict[str, object]]] = [
        ("requestWillBeSentExtraInfo", {"headers": {"Cookie": "sid=1", ":authority": "s.test"}}),
        ("requestWillBeSent", {"request": request, "type": "Fetch", "wallTime": 10.0,
                               "timestamp": 1.0}),
        ("responseReceivedExtraInfo", {"headers": {"set-cookie": "a=1\nb=2"}}),
        ("responseReceived", {"type": "Fetch", "response": {"status": 200, "mimeType": "x/y"}}),
        ("loadingFinished", {"timestamp": 1.5}),
    ]  # fmt: skip
    for name, params in events:
        traffic.event("s", f"Network.{name}", {"requestId": "1", **params})

    entry = cast("dict[str, Any]", traffic.entries()[0])
    assert entry["time"] == 500.0
    assert entry["request"]["url"] == "https://s.test/a?password=REDACTED"
    assert entry["request"]["headers"] == [{"name": "Cookie", "value": "sid=1"}]
    assert [h["value"] for h in entry["response"]["headers"]] == ["a=1", "b=2"]


def test_record_command_never_overwrites_a_capture(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    entry: dict[str, object] = {"request": {}, "response": {}}
    visited: list[str] = []

    def browse(url: str, **_: object) -> list[dict[str, object]]:
        visited.append(url)
        return [entry]

    monkeypatch.setattr(record_module, "record", browse)
    monkeypatch.chdir(tmp_path)
    for _ in range(2):
        result = CliRunner().invoke(app, ["record", "shop.test"])
        assert result.exit_code == 0, result.output
    assert visited == ["https://shop.test"] * 2
    assert sorted(p.name for p in Path("captures").iterdir()) == [
        ".gitignore",
        "shop.test-2.har",
        "shop.test.har",
    ]
    assert Path("captures/.gitignore").read_text("utf-8") == "*\n"  # never committed
    assert CliRunner().invoke(app, ["record", "ftp://shop.test"]).exit_code == 2


@dataclass
class Site:
    done: threading.Event = field(default_factory=threading.Event)


class _Handler(BaseHTTPRequestHandler):
    site: Site

    def log_message(self, format: str, *args: object) -> None:
        pass

    def do_GET(self) -> None:
        if self.path == "/":
            return self._reply(200, PAGE.replace("@PASSWORD@", PASSWORD), "text/html")
        if self.path == "/popup":
            return self._reply(200, POPUP, "text/html")
        if self.path == "/done":
            self.site.done.set()
            return self._reply(204, "", "text/plain")
        if self.path == "/api/old":
            return self._reply(302, "", "text/plain", Location="/api/items")
        value: object = [{"id": "item_a1b2c3d4"}] if self.path == "/api/items" else {"ok": True}
        return self._reply(200, json.dumps(value), "application/json")

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers.get("content-length", 0)))
        cookie = {"Set-Cookie": "sid=s3ss10n; Path=/; HttpOnly"} if "login" in self.path else {}
        return self._reply(200, "{}", "application/json", **cookie)

    def _reply(self, status: int, body: str, mime: str, **headers: str) -> None:
        self.send_response(status)
        for name, value in {"Content-Type": mime, **headers}.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body.encode())))
        self.end_headers()
        self.wfile.write(body.encode())


@pytest.fixture
def site() -> Iterator[tuple[Site, str]]:
    state = Site()
    handler = type("Handler", (_Handler,), {"site": state})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield state, f"http://127.0.0.1:{server.server_port}/"
    finally:
        server.shutdown()
        server.server_close()


def test_the_port_file_may_still_be_held_by_the_browser(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    answers: list[str | OSError] = [FileNotFoundError(), PermissionError(), "92", "92\n/devtools/x"]

    def read(*_: object, **__: object) -> str:
        answer = answers.pop(0)
        if isinstance(answer, OSError):
            raise answer
        return answer

    class Running:
        def poll(self) -> None:
            return None

    monkeypatch.setattr(Path, "read_text", read)
    endpoint = record_module._endpoint(cast(Any, Running()), str(tmp_path))
    assert endpoint == "ws://127.0.0.1:92/devtools/x"
    assert answers == []


@pytest.mark.parametrize("ending", ["stop", "ctrl-c"])
def test_a_real_browser_session_is_recorded(
    ending: str, site: tuple[Site, str], tmp_path: Path
) -> None:
    try:
        find_browser()
    except RecordError as exc:
        pytest.skip(str(exc))
    state, base = site
    deadline, finished = time.monotonic() + 60, list[float]()

    def over() -> bool:
        if state.done.is_set() and not finished:
            finished.append(time.monotonic())
        return bool(finished and time.monotonic() - finished[0] > 1) or time.monotonic() > deadline

    def interrupt(_: int) -> None:
        if ending == "ctrl-c" and over():
            raise KeyboardInterrupt

    extra = ["--disable-popup-blocking"]
    if sys.platform == "linux" and os.environ.get("CI"):
        extra.append("--no-sandbox")
    stop = over if ending == "stop" else lambda: False
    entries = record(base, headless=True, stop=stop, progress=interrupt, extra_args=extra)
    assert state.done.is_set(), "the page did not finish its session"
    write_har(entries, tmp_path / "site.har")

    exchanges = load_har(tmp_path / "site.har").exchanges
    by_path = {e.path: e for e in exchanges}
    assert {"/api/login", "/api/form", "/api/old", "/api/items", "/api/popup"} <= set(by_path)
    assert by_path["/api/old"].status == 302
    detail = by_path["/api/items/item_a1b2c3d4"]
    assert detail.response_body is not None and detail.response_body.value == {"ok": True}
    assert "sid=s3ss10n" in detail.request_headers["cookie"]  # the session is in the capture
    # The fake page embeds the password in its script; what matters is what was *sent*.
    sent = json.dumps([e["request"] for e in entries])
    assert PASSWORD not in sent and sent.count("REDACTED") == 2
