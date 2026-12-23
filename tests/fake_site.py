"""A fake shop for the sign-in tests: a JSON login, and a form login with a cookie."""

from __future__ import annotations

import json
import secrets
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

EMAIL = "tester@example.test"


@dataclass
class Site:
    """Two ways in: a JSON login handing out a token, and an HTML form setting a cookie."""

    password: str = field(default_factory=lambda: secrets.token_urlsafe(12))
    port: int = 0
    tokens: set[str] = field(default_factory=set[str])
    sessions: set[str] = field(default_factory=set[str])
    form_token: str = field(default_factory=lambda: secrets.token_hex(20))
    sign_ins: int = 0
    notes: list[str] = field(default_factory=list[str])
    seen: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def expire(self) -> None:
        self.tokens.clear()
        self.sessions.clear()
        self.form_token = secrets.token_hex(20)  # a stale one is refused


class _Handler(BaseHTTPRequestHandler):
    site: Site

    def log_message(self, format: str, *args: object) -> None:
        pass

    def _reply(self, status: int, body: bytes, mime: str, **headers: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, value: object, status: int = 200) -> None:
        self._reply(status, json.dumps(value).encode(), "application/json")

    def _has_token(self) -> bool:
        return self.headers.get("authorization", "")[7:] in self.site.tokens

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        self.site.seen.append(("GET", path))
        if path == "/login":
            page = f'<form><input type="hidden" name="_token" value="{self.site.form_token}">'
            return self._reply(200, page.encode(), "text/html")
        if path == "/api/orders":
            sid = SimpleCookie(self.headers.get("cookie", "")).get("sid")
            if sid is None or sid.value not in self.site.sessions:
                return self._reply(302, b"", "text/html", Location="/login")
            return self._json([{"id": "ord_a1b2c3d4", "total": 3}])
        if path == "/api/admin":
            return self._json({"error": "never for you"}, 401)
        if not self._has_token():
            return self._json({"error": "sign in"}, 401)
        if path == "/api/me":
            return self._json({"id": "usr_1a2b3c4d", "name": "Someone"})
        return self._json({"error": "gone"}, 404)

    def do_POST(self) -> None:
        path = urlsplit(self.path).path
        raw = self.rfile.read(int(self.headers.get("content-length", 0))).decode()
        self.site.seen.append(("POST", path))
        if path == "/session":
            form = {k: v[0] for k, v in parse_qs(raw).items()}
            if form.get("_token") != self.site.form_token:
                return self._reply(419, b"expired", "text/html")
            if form.get("password") != self.site.password:
                return self._reply(302, b"", "text/html", Location="/login")
            self.site.sign_ins += 1
            sid = secrets.token_hex(24)
            self.site.sessions.add(sid)
            cookie = f"sid={sid}; Path=/; HttpOnly"
            return self._reply(302, b"", "text/html", Location="/home", Set_Cookie=cookie)
        if path == "/portal/login":  # answers 200 with a page that says "login"
            self.site.sign_ins += 1
            sid = secrets.token_hex(24)
            self.site.sessions.add(sid)
            page = b"<p>Welcome. Last login: today.</p>"
            return self._reply(200, page, "text/html", Set_Cookie=f"sid={sid}; Path=/")
        body = json.loads(raw or "{}")
        if path == "/api/login":
            if body.get("password") != self.site.password:
                return self._json({"error": "wrong"}, 401)
            self.site.sign_ins += 1
            token = secrets.token_hex(24)
            self.site.tokens.add(token)
            return self._json({"access_token": token})
        if not self._has_token():
            return self._json({"error": "sign in"}, 401)
        self.site.notes.append(str(body.get("text")))
        return self._json({"saved": True})


def serve_site() -> Iterator[Site]:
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
