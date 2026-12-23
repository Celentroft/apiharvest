"""``apiharvest login``: sign in by hand once, keep the session for the generated client.

Two-factor codes, CAPTCHAs, "sign in with..." buttons: whatever the site asks, a person does it
in the browser. What is kept is what the client needs to be that person: cookies and tokens.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import cast

from apiharvest.ingest.har import Exchange, HarError, parse_har
from apiharvest.live.view import analyse

type Json = dict[str, object]


def session_document(entries: list[Json], cookies: list[Json]) -> Json:
    """The session file of the client, from the traffic and the browser's cookie jar."""
    try:
        exchanges = parse_har({"log": {"entries": entries}}).exchanges
    except HarError:
        exchanges = []
    exchanges = sorted(exchanges, key=lambda e: (e.started or 0.0, e.order))
    hosts: set[str] = set()
    tokens: dict[str, str] = {}
    for exchange in exchanges:
        sent = {name.lower(): value for name, value in exchange.request_headers.items()}
        if "cookie" in sent or "authorization" in sent:
            hosts.add(exchange.host)
        word, _, credential = sent.get("authorization", "").partition(" ")
        if word.lower() == "bearer" and credential.strip():
            tokens[exchange.host] = credential.strip()
    api_keys = _api_keys(entries, exchanges)
    jar = [kept for cookie in cookies if (kept := _cookie(cookie)) is not None]
    return {
        "hosts": sorted(hosts | set(api_keys)),
        "cookies": jar or _sent_cookies(exchanges),
        "tokens": tokens,
        "api_keys": api_keys,
    }


def is_empty(session: Json) -> bool:
    return not (session["cookies"] or session["tokens"] or session["api_keys"])


def write_session(session: Json, path: Path) -> None:
    """Readable by its owner only: it is a signed-in session."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as file:
        json.dump(session, file)


def _cookie(cookie: Json) -> list[str] | None:
    """A cookie of the browser as ``[name, value, domain, path]``; ``None`` once expired."""
    expires = cookie.get("expires")
    if isinstance(expires, (int, float)) and 0 < expires < time.time():
        return None
    domain = str(cookie.get("domain", ""))
    if "." not in domain.strip(".") and ":" not in domain:
        domain = f"{domain}.local"  # how Python's cookie jar names a host without a dot
    return [str(cookie.get("name", "")), str(cookie.get("value", "")), domain,
            str(cookie.get("path", "/"))]  # fmt: skip


def _sent_cookies(exchanges: list[Exchange]) -> list[list[str]]:
    """When the browser gave no jar: the cookies the requests carried."""
    found: dict[tuple[str, str], str] = {}
    for exchange in exchanges:
        sent = {name.lower(): value for name, value in exchange.request_headers.items()}
        for pair in sent.get("cookie", "").split(";"):
            name, equals, value = pair.strip().partition("=")
            if equals:
                found[(exchange.host, name)] = value
    return [
        [name, value, host if "." in host else f"{host}.local", "/"]
        for (host, name), value in found.items()
    ]


def _api_keys(entries: list[Json], exchanges: list[Exchange]) -> dict[str, dict[str, list[str]]]:
    """Keys the site sends in a header or the query, by host."""
    analysed = analyse(parse_har({"log": {"entries": entries}}), "login")
    if analysed is None:
        return {}
    schemes = [
        (str(s["name"]), str(s["in"]))
        for s in cast(list[Json], analysed[0]["auth"])
        if s["type"] == "apiKey" and s.get("in") in ("header", "query")
    ]
    found: dict[str, dict[str, list[str]]] = {}
    for exchange in exchanges:
        sent = {name.lower(): value for name, value in exchange.request_headers.items()}
        query = dict(exchange.query)
        for name, place in schemes:
            value = sent.get(name.lower()) if place == "header" else query.get(name)
            if value:
                found.setdefault(exchange.host, {})[name] = [place, value]
    return found
