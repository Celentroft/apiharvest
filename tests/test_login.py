"""``apiharvest login``: a session signed in by hand, used by the generated client."""

from __future__ import annotations

import json
import secrets
import stat
import sys
import time
from pathlib import Path

import pytest
from typer.testing import CliRunner

from apiharvest.cli import app
from apiharvest.live import record as record_module
from apiharvest.live.session import is_empty, session_document, write_session
from tests.conftest import entry, write_har
from tests.fake_site import Site
from tests.test_sessions import client_module

runner = CliRunner()
ENV = {"COLUMNS": "160", "NO_COLOR": "1"}


def _browsed(site: Site, sid: str) -> list[dict[str, object]]:
    return [
        entry("GET", f"{site.base}/api/orders", headers={"Cookie": f"sid={sid}"},
              response=[{"id": "ord_a1b2c3d4", "total": 3}]),
    ]  # fmt: skip


def _signed_in(site: Site) -> str:
    sid = secrets.token_hex(24)
    site.sessions.add(sid)
    return sid


def test_the_session_holds_cookies_and_tokens_by_host() -> None:
    seen = [
        entry("GET", "https://api.s.test/me", headers={"Authorization": "Bearer old"},
              response={"a": 1}),
        entry("GET", "https://api.s.test/me", headers={"Authorization": "Bearer new"},
              response={"a": 1}),
    ]  # fmt: skip
    jar: list[dict[str, object]] = [
        {"name": "sid", "value": "v1", "domain": ".s.test", "path": "/", "expires": -1},
        {"name": "old", "value": "v2", "domain": "s.test", "path": "/", "expires": 1000},
        {"name": "dev", "value": "v3", "domain": "localhost", "path": "/",
         "expires": time.time() + 600},
    ]  # fmt: skip
    session = session_document(seen, jar)
    assert session["tokens"] == {"api.s.test": "new"}
    assert session["hosts"] == ["api.s.test"]
    assert session["cookies"] == [
        ["sid", "v1", ".s.test", "/"],
        ["dev", "v3", "localhost.local", "/"],
    ]
    assert not is_empty(session)
    assert is_empty(session_document([], []))


def test_the_client_uses_the_session_and_nothing_leaks_elsewhere(
    site: Site, tmp_path: Path
) -> None:
    sid = _signed_in(site)
    capture = write_har(tmp_path / "s.har", *_browsed(site, "recorded-earlier"))
    api = client_module(capture, tmp_path)
    kept = tmp_path / "session.json"
    write_session(session_document(_browsed(site, sid), []), kept)
    if sys.platform != "win32":
        assert stat.S_IMODE(kept.stat().st_mode) == 0o600
    with api.Client(session_file=str(kept)) as client:
        assert client.list_orders()[0]["total"] == 3
    with pytest.raises(api.SignedOut, match="apiharvest login"):
        api.Client(f"http://localhost:{site.port}", session_file=str(kept))
    with pytest.raises(api.SignedOut, match="apiharvest login"):
        api.Client(session_file=str(tmp_path / "missing.json"))


def test_verify_with_a_session_file(site: Site, tmp_path: Path) -> None:
    capture = write_har(tmp_path / "s.har", *_browsed(site, "expired-long-ago"))
    kept = tmp_path / "session.json"
    write_session(session_document(_browsed(site, _signed_in(site)), []), kept)
    args = ["verify", str(capture), "--yes", "--delay", "0"]
    stale = runner.invoke(app, args, env=ENV)
    assert stale.exit_code == 1, stale.output
    fresh = runner.invoke(app, [*args, "--session-file", str(kept)], env=ENV)
    assert fresh.exit_code == 0, fresh.output
    assert "1 ok" in fresh.output and "session.json" in fresh.stderr
    missing = runner.invoke(app, [*args, "--session-file", str(tmp_path / "no.json")], env=ENV)
    assert missing.exit_code == 1 and "apiharvest login" in missing.stderr


def test_login_command_keeps_only_the_session(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def browse(url: str, *, cookies: object, **_: object) -> list[dict[str, object]]:
        cookies([{"name": "sid", "value": "s3cr3t", "domain": "shop.test", "path": "/"}])  # type: ignore[operator]
        return []

    monkeypatch.setattr(record_module, "record", browse)
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["login", "shop.test"], env=ENV)
    assert result.exit_code == 0, result.output
    assert "s3cr3t" not in result.output
    saved = json.loads(Path("captures/shop.test.session.json").read_text("utf-8"))
    assert saved["cookies"] == [["sid", "s3cr3t", "shop.test", "/"]]
    assert sorted(p.name for p in Path("captures").iterdir()) == [
        ".gitignore",
        "shop.test.session.json",
    ]
