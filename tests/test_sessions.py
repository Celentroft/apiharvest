"""The generated client signs in, and signs in again by itself when the session runs out."""

from __future__ import annotations

import secrets
import stat
import sys
import types
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from apiharvest.cli import app
from apiharvest.emit.signin import sign_in_rank
from tests.conftest import entry, write_har
from tests.fake_site import EMAIL, Site

runner = CliRunner()
ENV = {"COLUMNS": "160", "NO_COLOR": "1"}


def _in_order(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    for second, item in enumerate(entries):
        item["startedDateTime"] = f"2026-12-22T00:00:{second:02}.000Z"
    return entries


def token_capture(site: Site, path: Path) -> Path:
    token = secrets.token_hex(24)
    bearer = {"Authorization": f"Bearer {token}"}
    entries = [
        entry(
            "POST",
            f"{site.base}/api/login",
            request={"email": EMAIL, "password": "REDACTED"},
            response={"access_token": token},
        ),
        entry(
            "GET",
            f"{site.base}/api/me",
            response={"id": "usr_1a2b3c4d", "name": "Someone"},
            headers=bearer,
        ),
        entry("GET", f"{site.base}/api/admin", response={"ok": True}, headers=bearer),
        entry(
            "POST",
            f"{site.base}/api/notes",
            request={"text": "hello"},
            response={"saved": True},
            headers=bearer,
        ),
    ]
    return write_har(path, *_in_order(entries))


def form_capture(site: Site, path: Path) -> Path:
    csrf, sid = secrets.token_hex(20), secrets.token_hex(24)
    page = entry(
        "GET",
        f"{site.base}/login",
        response_mime="text/html",
        response_text=f'<input type="hidden" name="_token" value="{csrf}">',
    )
    sign: Any = entry("POST", f"{site.base}/session", status=302, request={})
    sign["request"]["postData"] = {
        "mimeType": "application/x-www-form-urlencoded",
        "text": f"_token={csrf}&email=a%40example.test&password=REDACTED",
    }
    sign["response"]["headers"] = [
        {"name": "Location", "value": "/home"},
        {"name": "Set-Cookie", "value": f"sid={sid}; Path=/"},
    ]
    sign["response"]["redirectURL"] = "/home"
    orders = entry(
        "GET",
        f"{site.base}/api/orders",
        response=[{"id": "ord_a1b2c3d4", "total": 3}],
        headers={"Cookie": f"sid={sid}"},
    )
    return write_har(path, *_in_order([page, sign, orders]))


def client_module(har: Path, tmp_path: Path) -> types.ModuleType:
    result = runner.invoke(app, ["-q", "sdk", str(har)], env=ENV)
    assert result.exit_code == 0, result.output
    module = types.ModuleType(f"client_{tmp_path.name}")
    sys.modules[module.__name__] = module
    exec(compile(result.stdout, "client.py", "exec"), module.__dict__)
    return module


def test_token_session_is_renewed_for_reads_and_writes(site: Site, tmp_path: Path) -> None:
    api = client_module(token_capture(site, tmp_path / "t.har"), tmp_path)
    with api.Client() as client:
        client.sign_in(email=EMAIL, password=site.password)
        assert client.get_me()["name"] == "Someone" and site.sign_ins == 1

        site.expire()
        assert client.get_me()["name"] == "Someone" and site.sign_ins == 2

        site.expire()
        client.create_note(text="once")
        assert site.sign_ins == 3 and site.notes == ["once"]  # repeated, never doubled


def test_no_loop_when_signing_in_does_not_help(site: Site, tmp_path: Path) -> None:
    api = client_module(token_capture(site, tmp_path / "t.har"), tmp_path)
    with api.Client() as client:
        client.sign_in(email=EMAIL, password=site.password)
        for _ in range(3):
            with pytest.raises(httpx.HTTPStatusError, match="401"):
                client.get_admin()
        assert site.sign_ins == 2  # one retry, then the refusal is believed
        client.get_me()
        site.expire()
        client.get_me()
        assert site.sign_ins == 3  # an answered call brings renewal back


def test_wrong_password_is_reported_once(site: Site, tmp_path: Path) -> None:
    api = client_module(token_capture(site, tmp_path / "t.har"), tmp_path)
    with api.Client() as client, pytest.raises(httpx.HTTPStatusError, match="401"):
        client.sign_in(email=EMAIL, password="nope")
    assert [path for _, path in site.seen] == ["/api/login"]


def test_session_file_spares_the_next_run_a_sign_in(site: Site, tmp_path: Path) -> None:
    api = client_module(token_capture(site, tmp_path / "t.har"), tmp_path)
    kept = tmp_path / "session.json"
    with api.Client() as client:
        client.sign_in(email=EMAIL, password=site.password, session_file=str(kept))
    assert site.password not in kept.read_text(encoding="utf-8")  # written at once
    if sys.platform != "win32":
        assert stat.S_IMODE(kept.stat().st_mode) == 0o600
    with api.Client() as client:
        client.sign_in(email=EMAIL, password=site.password, session_file=str(kept))
        client.get_me()
        assert site.sign_ins == 1
        site.expire()
        client.get_me()
        assert site.sign_ins == 2
    assert client.token in kept.read_text(encoding="utf-8")  # the new session is kept

    # A session belongs to one site: another base URL signs in instead of sending it,
    # and a file that was only opened is left as it is.
    elsewhere = f"http://localhost:{site.port}"
    before = kept.read_text(encoding="utf-8")
    with api.Client(elsewhere, session_file=str(kept)) as client:
        client.sign_in(email=EMAIL, password=site.password)
        client.get_me()
    assert kept.read_text(encoding="utf-8") == before
    site.sign_ins -= 1
    with api.Client(elsewhere) as client:
        client.sign_in(email=EMAIL, password=site.password, session_file=str(kept))
    assert site.sign_ins == 3


def test_form_sign_in_reads_a_fresh_csrf_token(site: Site, tmp_path: Path) -> None:
    api = client_module(form_capture(site, tmp_path / "f.har"), tmp_path)
    with api.Client() as client:
        client.sign_in(email=EMAIL, password=site.password)
        assert client.list_orders()[0]["total"] == 3 and site.sign_ins == 1
        site.expire()  # the API now bounces to the sign-in page
        assert client.list_orders()[0]["total"] == 3 and site.sign_ins == 2
    with api.Client() as client, pytest.raises(api.SignedOut, match="refused"):
        client.sign_in(email=EMAIL, password="nope")


def test_a_welcome_page_is_not_a_refusal(site: Site, tmp_path: Path) -> None:
    sign = entry(
        "POST",
        f"{site.base}/portal/login",
        request={"email": EMAIL, "password": "REDACTED"},
        response_mime="text/html",
        response_text="<p>Welcome</p>",
    )
    orders = entry("GET", f"{site.base}/api/orders", response=[{"id": "ord_a1b2c3d4", "total": 3}])
    api = client_module(write_har(tmp_path / "p.har", *_in_order([sign, orders])), tmp_path)
    with api.Client() as client:
        client.sign_in(email=EMAIL, password=site.password)
        assert client.list_orders()[0]["total"] == 3


def test_verify_signs_in_by_itself(site: Site, tmp_path: Path) -> None:
    har = token_capture(site, tmp_path / "t.har")
    env = {**ENV, "APIHARVEST_USERNAME": EMAIL, "APIHARVEST_PASSWORD": site.password}
    result = runner.invoke(app, ["verify", str(har), "--sign-in", "--yes", "--delay", "0"], env=env)
    assert "GET" in result.output and site.sign_ins == 1, result.output
    assert [method for method, _ in site.seen].count("POST") == 1  # the sign-in, nothing else
    assert site.password not in result.output and EMAIL not in result.output

    site.seen.clear()
    env["APIHARVEST_PASSWORD"] = "nope"
    refused = runner.invoke(app, ["verify", str(har), "--sign-in", "--yes"], env=env)
    assert refused.exit_code == 1 and "sign-in failed: 401" in refused.output
    assert [path for _, path in site.seen] == ["/api/login"]

    env["APIHARVEST_PASSWORD"] = ""
    missing = runner.invoke(app, ["verify", str(har), "--sign-in", "--yes"], env=env)
    assert missing.exit_code == 1 and "APIHARVEST_PASSWORD" in missing.output


def test_client_without_a_sign_in_is_unchanged(tmp_path: Path) -> None:
    har = write_har(
        tmp_path / "p.har", entry("GET", "https://api.example.com/api/me", response={"a": 1})
    )
    result = runner.invoke(app, ["-q", "sdk", str(har)], env=ENV)
    assert "sign_in" not in result.stdout and "_resumes" not in result.stdout


@pytest.mark.parametrize(
    ("path", "fields", "signs_in"),
    [
        ("/api/login", ["email", "password"], True),
        ("/session", ["_token", "email", "password"], True),
        ("/oauth/token", ["username", "password", "grant_type"], True),
        ("/api/register", ["email", "password"], False),
        ("/api/users", ["email", "password"], False),
        ("/auth/reset", ["token", "password"], False),
        ("/api/session", ["current_password", "email"], False),
        ("/api/login/check", ["password"], False),
        ("/api/login", ["password", "password_confirmation"], False),
    ],
)
def test_what_counts_as_signing_in(path: str, fields: list[str], signs_in: bool) -> None:
    assert bool(sign_in_rank("POST", path, fields, gives_token=False)) is signs_in
