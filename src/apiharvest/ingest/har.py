"""Read HAR 1.2 files (browser DevTools, Charles, Proxyman, mitmproxy export) into exchanges."""

from __future__ import annotations

import base64
import binascii
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast
from urllib.parse import parse_qsl, urlsplit


class HarError(ValueError):
    """The file is not a usable HAR capture."""


@dataclass(frozen=True, slots=True)
class Body:
    """A parsed JSON (or form) body. Wrapped so that a JSON ``null`` body is not ``None``."""

    value: object


@dataclass(frozen=True, slots=True)
class Exchange:
    """One request and its response."""

    method: str
    url: str
    scheme: str
    host: str
    port: int | None
    path: str
    query: tuple[tuple[str, str], ...]
    status: int
    request_headers: Mapping[str, str] = field(default_factory=dict[str, str])
    request_mime: str | None = None
    request_body: Body | None = None
    response_mime: str | None = None
    response_body: Body | None = None
    response_headers: Mapping[str, str] = field(default_factory=dict[str, str])
    resource_type: str | None = None  # Chromium's _resourceType: "xhr", "fetch", "document"...

    @property
    def origin(self) -> str:
        default = {"http": 80, "https": 443}.get(self.scheme)
        port = f":{self.port}" if self.port is not None and self.port != default else ""
        host = f"[{self.host}]" if ":" in self.host else self.host  # IPv6 literal
        return f"{self.scheme}://{host}{port}"


@dataclass(frozen=True, slots=True)
class Capture:
    exchanges: list[Exchange]
    skipped: int  # entries that could not be read (missing request/response, bad URL...)


def load_har(path: Path) -> Capture:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        raise HarError(f"file not found: {path}") from None
    except UnicodeDecodeError:
        raise HarError(f"{path} is not a text file") from None
    except OSError as exc:  # bad path syntax, folder instead of file, permissions...
        raise HarError(f"cannot read {path}: {exc.strerror or exc}") from None
    try:
        data: object = json.loads(text)
    except json.JSONDecodeError as exc:
        raise HarError(f"{path} is not valid JSON ({exc.msg}, line {exc.lineno})") from None
    return parse_har(data)


def parse_har(data: object) -> Capture:
    log = _as_dict(data).get("log")
    entries = _as_dict(log).get("entries")
    if not isinstance(entries, list):
        raise HarError("not a HAR file: missing log.entries")
    exchanges: list[Exchange] = []
    skipped = 0
    for entry in cast(list[object], entries):
        exchange = _parse_entry(entry)
        if exchange is None:
            skipped += 1
        else:
            exchanges.append(exchange)
    return Capture(exchanges, skipped)


def _parse_entry(entry: object) -> Exchange | None:
    request = _as_dict(_as_dict(entry).get("request"))
    response = _as_dict(_as_dict(entry).get("response"))
    method = request.get("method")
    url = request.get("url")
    if not isinstance(method, str) or not isinstance(url, str):
        return None
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None

    status = response.get("status")
    request_headers = _headers(request.get("headers"))

    post = _as_dict(request.get("postData"))
    request_mime = _mime(_str_or_none(post.get("mimeType")) or request_headers.get("content-type"))
    request_body = _request_body(post, request_mime)
    if (
        request_body is not None
        and request_mime != "application/x-www-form-urlencoded"
        and (request_mime is None or "json" not in request_mime)
    ):
        request_mime = "application/json"  # JSON sent as text/plain, or with no type at all

    content = _as_dict(response.get("content"))
    response_headers = _headers(response.get("headers"))
    response_mime = _mime(
        _str_or_none(content.get("mimeType")) or response_headers.get("content-type")
    )
    response_body = _json_body(_content_text(content), response_mime)
    if response_body is not None and (response_mime is None or "json" not in response_mime):
        response_mime = "application/json"

    return Exchange(
        method=method.upper(),
        url=url,
        scheme=parts.scheme,
        host=parts.hostname.lower(),
        port=port,
        path=parts.path or "/",
        query=tuple(parse_qsl(parts.query, keep_blank_values=True)),
        status=status if isinstance(status, int) else 0,
        request_headers=request_headers,
        request_mime=request_mime,
        request_body=request_body,
        response_mime=response_mime,
        response_body=response_body,
        response_headers=response_headers,
        resource_type=_str_or_none(_as_dict(entry).get("_resourceType")),
    )


def _request_body(post: dict[str, object], mime: str | None) -> Body | None:
    text = _str_or_none(post.get("text"))
    if mime == "application/x-www-form-urlencoded":
        if text is not None:
            pairs = parse_qsl(text, keep_blank_values=True)
        else:
            pairs = [
                (str(p.get("name", "")), str(p.get("value", "")))
                for p in map(_as_dict, _as_list(post.get("params")))
            ]
        return Body(_pairs_to_object(pairs)) if pairs else None
    return _json_body(text, mime)


def _json_body(text: str | None, mime: str | None) -> Body | None:
    if text is None:
        return None
    stripped = text.strip()
    if not stripped:
        return None
    looks_json = stripped[0] in "[{"
    if not looks_json and (mime is None or "json" not in mime):
        return None
    try:
        return Body(json.loads(stripped))
    except (ValueError, RecursionError):  # RecursionError: absurdly deep but valid JSON
        return None


def _content_text(content: dict[str, object]) -> str | None:
    text = _str_or_none(content.get("text"))
    if text is None or content.get("encoding") != "base64":
        return text
    try:
        return base64.b64decode(text).decode("utf-8", errors="replace")
    except (binascii.Error, ValueError):
        return None


def _pairs_to_object(pairs: list[tuple[str, str]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        previous = result.get(key)
        if previous is None:
            result[key] = value
        elif isinstance(previous, list):
            cast(list[str], previous).append(value)
        else:
            result[key] = [previous, value]
    return result


def _headers(raw: object) -> dict[str, str]:
    headers: dict[str, str] = {}
    for item in map(_as_dict, _as_list(raw)):
        name, value = item.get("name"), item.get("value")
        if isinstance(name, str) and isinstance(value, str):
            headers[name.lower()] = value
    return headers


def _mime(raw: str | None) -> str | None:
    if not raw:
        return None
    return raw.split(";", 1)[0].strip().lower() or None


def _as_dict(value: object) -> dict[str, object]:
    return cast(dict[str, object], value) if isinstance(value, dict) else {}


def _as_list(value: object) -> list[object]:
    return cast(list[object], value) if isinstance(value, list) else []


def _str_or_none(value: object) -> str | None:
    return value if isinstance(value, str) else None
