"""Signing in with a one-time code: the client computes it, asks for it, and renews with it."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import struct
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from apiharvest.cli import app
from apiharvest.emit.signin import second_step_field, sign_in_rank
from tests.conftest import entry, write_har
from tests.test_sessions import client_module

runner = CliRunner()
EMAIL = "tester@example.test"
SECRET = base64.b32encode(b"1234567890" * 2).decode()  # the key of RFC 6238's test vectors


def totp(at: float) -> str:
    digest = hmac.new(base64.b32decode(SECRET), struct.pack(">Q", int(at) // 30), hashlib.sha1)
    raw = digest.digest()
    offset = raw[-1] & 15
    return f"{(struct.unpack('>I', raw[offset : offset + 4])[0] & 0x7FFFFFFF) % 1_000_000:06d}"


@dataclass
class Site:
    password: str = field(default_factory=lambda: secrets.token_urlsafe(12))
    port: int = 0
    pending: set[str] = field(default_factory=set[str])
    tokens: set[str] = field(default_factory=set[str])
    seen: list[str] = field(default_factory=list[str])

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"


class _Handler(BaseHTTPRequestHandler):
    site: Site

    def log_message(self, format: str, *args: object) -> None:
        pass

    def _json(self, value: object, status: int = 200) -> None:
        body = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _token(self) -> None:
        token = secrets.token_hex(24)
        self.site.tokens.add(token)
        self._json({"access_token": token})

    def do_GET(self) -> None:
        self.site.seen.append(f"GET {self.path}")
        if self.headers.get("authorization", "")[7:] not in self.site.tokens:
            return self._json({"error": "sign in"}, 401)
        return self._json({"id": "usr_1a2b3c4d", "name": "Someone"})

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or "{}")
        self.site.seen.append(f"POST {self.path}")
        right_code = body.get("code", body.get("otp")) in {totp(time.time() + d) for d in (-30, 0)}
        if self.path == "/api/login/otp":
            if body.get("mfa_token") not in self.site.pending or not right_code:
                return self._json({"error": "bad code"}, 401)
            return self._token()
        if body.get("password") != self.site.password:
            return self._json({"error": "wrong"}, 401)
        if self.path == "/api/auth/token":  # password and code in one go
            return self._token() if right_code else self._json({"error": "bad code"}, 401)
        pending = secrets.token_hex(24)
        self.site.pending.add(pending)
        return self._json({"mfa_token": pending})


@pytest.fixture
def site() -> Iterator[Site]:
    state = Site()
    server = ThreadingHTTPServer(("127.0.0.1", 0), type("H", (_Handler,), {"site": state}))
    state.port = server.server_port
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield state
    finally:
        server.shutdown()


def _ordered(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    for second, item in enumerate(entries):
        item["startedDateTime"] = f"2026-12-22T00:00:{second:02d}.000Z"
    return entries


def two_steps(site: Site, path: Path) -> Path:
    pending, token = secrets.token_hex(24), secrets.token_hex(24)
    bearer = {"Authorization": f"Bearer {token}"}
    return write_har(path, *_ordered([
        entry("POST", f"{site.base}/api/login",
              request={"email": EMAIL, "password": "REDACTED"}, response={"mfa_token": pending}),
        entry("POST", f"{site.base}/api/login/otp",
              request={"mfa_token": pending, "code": "123456"}, response={"access_token": token}),
        entry("GET", f"{site.base}/api/me", headers=bearer,
              response={"id": "usr_1a2b3c4d", "name": "Someone"}),
    ]))  # fmt: skip


def one_step(site: Site, path: Path) -> Path:
    token = secrets.token_hex(24)
    bearer = {"Authorization": f"Bearer {token}"}
    return write_har(path, *_ordered([
        entry("POST", f"{site.base}/api/auth/token",
              request={"email": EMAIL, "password": "REDACTED", "otp": "123456"},
              response={"access_token": token}),
        entry("GET", f"{site.base}/api/me", headers=bearer,
              response={"id": "usr_1a2b3c4d", "name": "Someone"}),
    ]))  # fmt: skip


@pytest.mark.parametrize("capture", [two_steps, one_step])
def test_the_client_computes_the_code_and_renews_with_it(
    capture: Any, site: Site, tmp_path: Path
) -> None:
    api = client_module(capture(site, tmp_path / "t.har"), tmp_path)
    with api.Client() as client:
        client.sign_in(email=EMAIL, password=site.password, totp_secret=SECRET)
        assert client.get_me()["name"] == "Someone"
        site.tokens.clear()  # the session runs out
        assert client.get_me()["name"] == "Someone"
    assert sum(line.startswith("POST") for line in site.seen) == (4 if capture is two_steps else 2)
    source = (
        (tmp_path / "client.py").read_text("utf-8") if (tmp_path / "client.py").exists() else ""
    )
    assert SECRET not in source and "123456" not in source


def test_the_code_can_be_typed_and_is_asked_for_when_missing(site: Site, tmp_path: Path) -> None:
    api = client_module(two_steps(site, tmp_path / "t.har"), tmp_path)
    typed: list[str] = []

    def ask() -> str:
        typed.append(totp(time.time()))
        return typed[-1]

    with api.Client() as client:
        client.sign_in(email=EMAIL, password=site.password, code=ask)
        assert client.get_me()["name"] == "Someone" and len(typed) == 1
    with api.Client() as client, pytest.raises(api.SignedOut, match="one-time code"):
        client.sign_in(email=EMAIL, password=site.password)


def test_the_code_matches_the_rfc(
    site: Site, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = client_module(two_steps(site, tmp_path / "t.har"), tmp_path)
    monkeypatch.setattr(api.time, "time", lambda: 59.0)
    assert api._totp(SECRET) == "287082"
    assert api._totp(SECRET.lower()) == "287082"


def test_verify_signs_in_with_the_secret(site: Site, tmp_path: Path) -> None:
    capture = two_steps(site, tmp_path / "t.har")
    args = ["verify", str(capture), "--sign-in", "--yes", "--delay", "0"]
    env = {"APIHARVEST_USERNAME": EMAIL, "APIHARVEST_PASSWORD": site.password, "NO_COLOR": "1"}
    missing = runner.invoke(app, args, env=env)
    assert missing.exit_code == 1 and "APIHARVEST_TOTP_SECRET" in missing.stderr
    done = runner.invoke(app, args, env={**env, "APIHARVEST_TOTP_SECRET": SECRET})
    assert done.exit_code == 0, done.output + done.stderr
    assert SECRET not in done.output + done.stderr and site.password not in done.output


@pytest.mark.parametrize(
    ("path", "fields", "expected"),
    [
        ("/api/login/otp", ["mfa_token", "code"], "code"),
        ("/api/2fa", ["totpCode"], "totpCode"),
        ("/api/auth/verify", ["code", "ticket"], "code"),
        ("/api/sessions", ["otp"], "otp"),
        ("/api/verify-email", ["code"], None),
        ("/api/2fa/enable", ["code"], None),
        ("/api/coupons", ["code"], None),
        ("/api/login/oauth", ["code", "state"], None),
    ],
)
def test_second_steps_are_recognised(path: str, fields: list[str], expected: str | None) -> None:
    assert second_step_field("POST", path, fields) == expected
    assert second_step_field("GET", path, fields) is None


def test_a_one_time_password_is_not_a_second_password() -> None:
    fields = ["email", "password", "one_time_password"]
    assert sign_in_rank("POST", "/login", fields, gives_token=True) > 0
