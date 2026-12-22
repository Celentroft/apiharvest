"""The generated client, used against a real (local) server.

A small shop: a page with a CSRF token, a login that hands out a bearer token, lists that give
ids, and a write. The traffic of a session is recorded as a HAR, the client is generated from
it, then run against the same server with a new token and new ids.
"""

from __future__ import annotations

import json
import secrets
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from typer.testing import CliRunner

from apiharvest.cli import app
from tests.conftest import entry, write_har

PASSWORD = secrets.token_urlsafe(12)  # the fake server's, new on every run
EMAIL = "a@b.test"


@dataclass
class Shop:
    """The server's state: every run of the fixture starts with fresh secrets and ids."""

    csrf: str = field(default_factory=lambda: secrets.token_hex(16))
    token: str = field(default_factory=lambda: secrets.token_hex(24))
    first_project: int = 7
    log: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])

    def renew(self) -> None:
        self.csrf, self.token = secrets.token_hex(16), secrets.token_hex(24)
        self.first_project = 40
        self.log.clear()


class _Handler(BaseHTTPRequestHandler):
    shop: Shop

    def log_message(self, format: str, *args: object) -> None:
        pass

    def do_GET(self) -> None:
        parts = urlsplit(self.path)
        self.shop.log.append(("GET", self.path))
        if parts.path in ("/", "/app"):
            page = f'<html><meta name="csrf-token" content="{self.shop.csrf}"></html>'
            return self._reply(200, page.encode(), "text/html")
        if not self._signed_in():
            return None
        first = self.shop.first_project
        if parts.path == "/api/projects":
            return self._json([{"id": first, "name": "alpha"}, {"id": first + 1, "name": "beta"}])
        if parts.path == f"/api/projects/{first}" or parts.path == f"/api/projects/{first + 1}":
            return self._json({"id": int(parts.path.rsplit("/", 1)[1]), "open": True})
        if parts.path == "/api/activity":
            page = int(parse_qs(parts.query).get("page", ["1"])[0])
            rows = [{"at": page * 10 + i, "kind": "edit"} for i in range(2)] if page <= 3 else []
            return self._json({"items": rows, "page": page})
        return self._json({"error": "not found"}, 404)

    def do_POST(self) -> None:
        self.shop.log.append(("POST", self.path))
        length = int(self.headers.get("content-length", 0))
        body = cast(dict[str, Any], json.loads(self.rfile.read(length) or b"{}"))
        if self.path == "/api/login":
            if body.get("password") != PASSWORD:
                return self._json({"error": "wrong password"}, 403)
            return self._json({"access_token": self.shop.token, "expires_in": 3600})
        if not self._signed_in():
            return None
        if self.headers.get("x-csrf-token") != self.shop.csrf:
            return self._json({"error": "csrf"}, 419)
        return self._json({"created": True, "title": body["title"]}, 201)

    def _signed_in(self) -> bool:
        # Like many real sites: without this header the API answers with an error page.
        if self.headers.get("x-requested-with") != "XMLHttpRequest":
            self._reply(400, b"<html>not for you</html>", "text/html")
            return False
        if self.headers.get("authorization") != f"Bearer {self.shop.token}":
            self._json({"error": "sign in"}, 401)
            return False
        return True

    def _json(self, value: object, status: int = 200) -> None:
        self._reply(status, json.dumps(value).encode(), "application/json")

    def _reply(self, status: int, body: bytes, mime: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def shop() -> Iterator[tuple[Shop, str]]:
    state = Shop()
    handler = type("Handler", (_Handler,), {"shop": state})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield state, f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()


def record(state: Shop, base: str, path: Path) -> Path:
    """Browse the shop as its front end would, and save the traffic."""
    entries: list[dict[str, object]] = []

    def keep(response: httpx.Response) -> None:
        response.read()
        request = response.request
        entries.append({
            "request": {
                "method": request.method,
                "url": str(request.url),
                "headers": [{"name": k, "value": v} for k, v in request.headers.items()],
                "postData": {"mimeType": "application/json", "text": request.content.decode()}
                if request.content
                else None,
            },
            "response": {
                "status": response.status_code,
                "headers": [{"name": k, "value": v} for k, v in response.headers.items()],
                "content": {"mimeType": response.headers["content-type"], "text": response.text},
            },
            "_resourceType": "document" if request.url.path == "/app" else "fetch",
        })  # fmt: skip

    ajax = {"X-Requested-With": "XMLHttpRequest", "Accept": "application/json"}
    with httpx.Client(base_url=base, event_hooks={"response": [keep]}) as browser:
        browser.get("/app")
        login = browser.post("/api/login", json={"email": EMAIL, "password": PASSWORD})
        ajax["Authorization"] = f"Bearer {login.json()['access_token']}"
        browser.get("/api/projects", headers=ajax)
        for project in (state.first_project, state.first_project + 1):
            browser.get(f"/api/projects/{project}", headers=ajax)
        browser.get("/api/activity?page=1", headers=ajax)
        browser.get("/api/activity?page=2", headers=ajax)
        browser.post(
            f"/api/projects/{state.first_project}/tasks",
            json={"title": "write the docs"},
            headers={**ajax, "x-csrf-token": state.csrf},
        )
    return write_har(path, *entries)


def generate(har: Path) -> tuple[str, dict[str, Any]]:
    result = CliRunner().invoke(app, ["-q", "sdk", str(har)])
    assert result.exit_code == 0, result.output
    namespace: dict[str, Any] = {"__name__": "generated_client"}
    exec(compile(result.stdout, "client.py", "exec"), namespace)
    return result.stdout, namespace


def test_generated_client_logs_in_and_follows_the_chains(
    shop: tuple[Shop, str], tmp_path: Path
) -> None:
    state, base = shop
    har = record(state, base, tmp_path / "shop.har")
    old_secrets = (state.csrf, state.token, EMAIL, PASSWORD)
    state.renew()  # the recorded token, CSRF token and ids are now all wrong

    source, client_module = generate(har)

    assert not [s for s in old_secrets if s in source], "captured values must not be written"
    with client_module["Client"](base) as client:
        client.create_login(email=EMAIL, password=PASSWORD)  # keeps the token
        assert client.get_project()["id"] == 40  # listed first, then asked for
        assert client.create_project_task(project_id=41, title="ship") == {
            "created": True,
            "title": "ship",
        }  # the CSRF token was read from the home page
        assert [row["at"] for row in client.iter_activity()] == [10, 11, 20, 21, 30, 31]
    assert ("POST", "/api/projects/41/tasks") in state.log


def test_a_write_never_picks_its_target(shop: tuple[Shop, str], tmp_path: Path) -> None:
    state, base = shop
    _, client_module = generate(record(state, base, tmp_path / "shop.har"))

    with client_module["Client"](base) as client, pytest.raises(TypeError, match="project_id"):
        client.create_project_task(title="no project given")


def test_without_a_token_the_client_says_so(shop: tuple[Shop, str], tmp_path: Path) -> None:
    state, base = shop
    _, client_module = generate(record(state, base, tmp_path / "shop.har"))

    with client_module["Client"](base) as client, pytest.raises(httpx.HTTPStatusError) as error:
        client.list_projects()
    assert error.value.response.status_code == 401


BASE = "https://api.test"


def _call(method: str, path: str, **kwargs: Any) -> dict[str, object]:
    result = entry(method, BASE + path, **kwargs)
    del result["startedDateTime"]  # one call after the other, in list order
    cast("dict[str, Any]", result)["_resourceType"] = "fetch"
    return result


def _with_text(found: dict[str, object], mime: str, text: str) -> dict[str, object]:
    cast("dict[str, Any]", found)["request"]["postData"] = {"mimeType": mime, "text": text}
    return found


def _mixed_traffic() -> list[dict[str, object]]:
    query = "query Repo($n: Int) { repository(n: $n) { name } }"
    redirect = _call("GET", "/api/go", status=302, response_text="", response_mime="text/html")
    cast("dict[str, Any]", redirect)["response"]["headers"] = [
        {"name": "Location", "value": "/elsewhere"}
    ]
    basic = {"Authorization": "Basic dXNlcjpwYXNz"}
    return [
        _call(
            "POST",
            "/graphql",
            request={"query": query, "operationName": "Repo", "variables": {"n": 1}},
            response={"data": {"repository": {"name": "x"}}},
        ),
        _call(
            "POST",
            "/rpc",
            request={"jsonrpc": "2.0", "id": 1, "method": "eth_call", "params": [1]},
            response={"jsonrpc": "2.0", "id": 1, "result": "0x1"},
        ),
        _with_text(
            _call("POST", "/form", response={"ok": True}),
            "application/x-www-form-urlencoded",
            "name=a&size=2",
        ),
        _call(
            "GET",
            "/feed",
            response={"items": [{"n": 1}], "next_cursor": "c2VjcmV0LWN1cnNvci0wMDE"},
        ),
        _call(
            "GET",
            "/feed?cursor=c2VjcmV0LWN1cnNvci0wMDE",
            response={"items": [{"n": 2}], "next_cursor": None},
        ),
        _call("GET", "/rows?offset=0&limit=2", response={"data": [{"n": 1}, {"n": 2}]}),
        _call("GET", "/rows?offset=2&limit=2", response={"data": [{"n": 3}]}),
        redirect,
        _call("GET", "/api/fragment", response_text="<li>a</li>", response_mime="text/html"),
        _call(
            "GET",
            "/events",
            response_text='data: {"n": 1}\n\n',
            response_mime="text/event-stream",
        ),
        _call("GET", "/api/search?api_key=k1&q=a", response={"hits": []}),
        _call("GET", "/api/private", response={"ok": True}, headers=basic),
    ]


def _answer(request: httpx.Request) -> httpx.Response:
    path, query = request.url.path, request.url.params
    if path == "/feed":
        last = query.get("cursor") == "next"
        return httpx.Response(
            200, json={"items": [{"n": 2 if last else 1}], "next_cursor": None if last else "next"}
        )
    if path == "/rows":
        start = int(query.get("offset", 0))
        return httpx.Response(
            200, json={"data": [{"n": n} for n in range(start, min(start + 2, 5))]}
        )
    if path == "/api/go":
        return httpx.Response(302, headers={"Location": "/elsewhere"})
    if path == "/events":
        return httpx.Response(200, text='data: {"n": 1}\n\n')
    if path == "/api/fragment":
        return httpx.Response(200, text="<li>a</li>")
    return httpx.Response(200, json={"ok": True})


def test_every_kind_of_traffic_gives_a_working_client(tmp_path: Path) -> None:
    source, client_module = generate(write_har(tmp_path / "mixed.har", *_mixed_traffic()))
    sent: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        request.read()
        sent.append(request)
        return _answer(request)

    client = client_module["Client"](BASE, api_key="k2", auth=("user", "pass"))
    client.http = httpx.Client(
        base_url=BASE, transport=httpx.MockTransport(handle), auth=("user", "pass")
    )
    client.repo(variables={"n": 3})
    assert json.loads(sent[-1].content)["operationName"] == "Repo"
    assert "repository(n: $n)" in json.loads(sent[-1].content)["query"]
    client.eth_call(params=[2])
    assert json.loads(sent[-1].content) == {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "eth_call",
        "params": [2],
    }
    client.create_form(name="b", size="3")
    assert sent[-1].content == b"name=b&size=3"
    assert [row["n"] for row in client.iter_feed()] == [1, 2]
    assert [row["n"] for row in client.iter_row()] == [0, 1, 2, 3, 4]
    assert client.get_go() == "/elsewhere"
    assert client.get_fragment() == "<li>a</li>"
    assert next(client.get_event()) == 'data: {"n": 1}'
    client.get_search(q="z")
    assert dict(sent[-1].url.params) == {"q": "z", "api_key": "k2"}
    assert "k1" not in source and "dXNlcjpwYXNz" not in source


# -- a classic site: HTML sign-in form, session cookie renewed on every answer ---------------


@dataclass
class Office:
    token: str = field(default_factory=lambda: secrets.token_hex(16))
    session: str = field(default_factory=lambda: secrets.token_hex(16))

    def renew(self) -> None:
        self.token, self.session = secrets.token_hex(16), secrets.token_hex(16)


class _FormHandler(BaseHTTPRequestHandler):
    office: Office

    def log_message(self, format: str, *args: object) -> None:
        pass

    def do_GET(self) -> None:
        if self.path == "/login":
            form = f'<form><input type="hidden" name="_token" value="{self.office.token}"></form>'
            return self._reply(200, form, "text/html")
        if self.headers.get("cookie") != f"sid={self.office.session}":
            return self._reply(302, "", "text/html", Location="/login")
        self.office.session = secrets.token_hex(16)  # as Laravel does
        cookie = f"sid={self.office.session}; Path=/"
        if self.path == "/home":
            page = f'<meta name="csrf-token" content="{self.office.token}">'
            return self._reply(200, page, "text/html", **{"Set-Cookie": cookie})
        if self.headers.get("x-csrf-token") != self.office.token:
            return self._reply(419, "{}", "application/json")
        rows: object = [{"id": "rep_8f3a91c2", "total": 3}, {"id": "rep_b07d24e9", "total": 4}]
        if self.path != "/api/reports":
            rows = {"id": self.path.rsplit("/", 1)[1], "lines": []}
        return self._reply(200, json.dumps(rows), "application/json", **{"Set-Cookie": cookie})

    def do_POST(self) -> None:
        length = int(self.headers.get("content-length", 0))
        form = {k: v[0] for k, v in parse_qs(self.rfile.read(length).decode()).items()}
        if form.get("_token") != self.office.token or form.get("password") != PASSWORD:
            return self._reply(302, "", "text/html", Location="/login")
        cookie = f"sid={self.office.session}; Path=/"
        return self._reply(302, "", "text/html", Location="/home", **{"Set-Cookie": cookie})

    def _reply(self, status: int, body: str, mime: str, **headers: str) -> None:
        self.send_response(status)
        for name, value in {"Content-Type": mime, **headers}.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body.encode())))
        self.end_headers()
        self.wfile.write(body.encode())


@pytest.fixture
def office() -> Iterator[tuple[Office, str]]:
    state = Office()
    handler = type("Handler", (_FormHandler,), {"office": state})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield state, f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()


def record_office(state: Office, base: str, path: Path) -> Path:
    entries: list[dict[str, object]] = []

    def keep(response: httpx.Response) -> None:
        response.read()
        request = response.request
        mime = response.headers["content-type"]
        entries.append({
            "request": {
                "method": request.method,
                "url": str(request.url),
                "headers": [{"name": k, "value": v} for k, v in request.headers.items()],
                "postData": {"mimeType": request.headers["content-type"],
                             "text": request.content.decode()} if request.content else None,
            },
            "response": {
                "status": response.status_code,
                "headers": [{"name": k, "value": v} for k, v in response.headers.items()],
                "content": {"mimeType": mime, "text": response.text},
            },
            "_resourceType": "fetch" if request.url.path.startswith("/api/") else "document",
        })  # fmt: skip

    with httpx.Client(base_url=base, event_hooks={"response": [keep]}) as browser:
        browser.get("/login")
        browser.post("/session", data={"_token": state.token, "password": PASSWORD})
        browser.get("/home")
        ajax = {"X-CSRF-Token": state.token, "Accept": "application/json"}
        for url in ("/api/reports", "/api/reports/rep_8f3a91c2", "/api/reports/rep_b07d24e9"):
            browser.get(url, headers=ajax)
    return write_har(path, *entries)


def test_a_form_sign_in_keeps_the_session(office: tuple[Office, str], tmp_path: Path) -> None:
    state, base = office
    har = record_office(state, base, tmp_path / "office.har")
    old_secrets = (state.token, state.session, PASSWORD)
    state.renew()

    source, client_module = generate(har)

    assert not [s for s in old_secrets if s in source]
    with client_module["Client"](base) as client:
        with pytest.raises(LookupError, match="sign in first"):
            client.list_reports()
        assert client.create_session(password=PASSWORD) == "/home"  # reads _token by itself
        assert client.list_reports()[0]["id"] == "rep_8f3a91c2"  # the failed try was not cached
        assert client.get_report()["id"] == "rep_8f3a91c2"

    # A session taken from a browser: the site's new cookie must replace the one we passed.
    with client_module["Client"](base, cookies={"sid": state.session}) as client:
        client.list_reports()
        client.list_reports()
        assert client._cookie("sid") == state.session

    stale = client_module["Client"](base, cookies={"sid": "expired"})
    with stale as client, pytest.raises(LookupError, match="sign in first"):
        client.list_reports()
