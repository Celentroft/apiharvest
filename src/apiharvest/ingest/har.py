"""Read HAR 1.2 files (browser DevTools, Charles, Proxyman, mitmproxy export) into exchanges."""

from __future__ import annotations

import base64
import binascii
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import cast
from urllib.parse import parse_qsl, urlsplit

from apiharvest.ingest.formats import add_field, decode, multipart, sse_event
from apiharvest.patterns import FileData

_SOCKET_IO = re.compile(r"^4[0-9]*(?:/[^,]*,)?[0-9]*(?=\[)")  # '42["event",{...}]'
_MAX_MESSAGES = 500  # per connection: enough to learn every message shape
_ENOUGH_REQUESTS = 20  # below this, a capture without any cookie is unremarkable
# Values a page hands to its scripts: <meta name="csrf-token" content="..."> and hidden inputs.
_TAG = re.compile(r"<(meta|input)\b([^<>]*)>", re.IGNORECASE)
_ATTRIBUTE = re.compile(r"""([a-zA-Z_:-]+)\s*=\s*(?:"([^"]*)"|'([^']*)')""")
_MAX_PAGE_CHARS = 3_000_000
_MAX_SENT_CHARS = 100_000  # a request body kept as it was sent
_MAX_SHOWN_CHARS = 4000  # the start of an answer that is not data (HTML, plain text)
_MIN_PAGE_VALUE = 8


class HarError(ValueError):
    """The file is not a usable HAR capture."""


@dataclass(frozen=True, slots=True)
class Body:
    """A parsed JSON (or form) body. Wrapped so that a JSON ``null`` body is not ``None``."""

    value: object


@dataclass(frozen=True, slots=True)
class Message:
    """One WebSocket frame."""

    sent: bool  # by the client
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
    messages: tuple[Message, ...] | None = None  # WebSocket frames
    protocol: str = "http"  # "http", "ws", "jsonp", "graphql" or "jsonrpc"
    operation: str | None = None  # GraphQL operation or JSON-RPC method
    order: int = 0  # position in its capture
    capture: int = 0  # which file, when several are merged
    started: float | None = None  # seconds since the epoch
    duration: float = 0.0  # seconds
    set_cookies: tuple[tuple[str, str], ...] = ()
    page_values: tuple[tuple[str, str, str], ...] = ()  # ("meta" | "input", name, value)
    # For the traffic view only: what was on the wire, before any parsing.
    request_text: str | None = None
    response_text: str | None = None  # text answers that hold no data
    response_size: int = 0
    set_cookie_lines: tuple[str, ...] = ()  # with their attributes
    sequence: int | None = None  # place in an apiharvest recording, stable while it runs

    @property
    def origin(self) -> str:
        default = {"http": 80, "https": 443, "ws": 80, "wss": 443}.get(self.scheme)
        port = f":{self.port}" if self.port is not None and self.port != default else ""
        host = f"[{self.host}]" if ":" in self.host else self.host  # IPv6 literal
        return f"{self.scheme}://{host}{port}"


@dataclass(frozen=True, slots=True)
class Capture:
    exchanges: list[Exchange]
    skipped: int  # entries that could not be read (missing request/response, bad URL...)

    @property
    def without_credentials(self) -> bool:
        """A Chromium export with no cookie or Authorization header anywhere.

        Chrome's default "sanitized" export removes them, so authentication cannot be seen.
        """
        if len(self.exchanges) < _ENOUGH_REQUESTS:
            return False
        if not any(e.resource_type for e in self.exchanges):
            return False
        return not any(
            "cookie" in e.request_headers
            or "authorization" in e.request_headers
            or "set-cookie" in e.response_headers
            for e in self.exchanges
        )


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
    for order, entry in enumerate(cast(list[object], entries)):
        exchange = _parse_entry(entry)
        if exchange is None:
            skipped += 1
        else:
            exchanges.append(replace(exchange, order=order))
    return Capture(exchanges, skipped)


def merge(captures: list[Capture]) -> Capture:
    """Several captures of one site: more calls seen means fewer guesses."""
    exchanges = [
        replace(exchange, capture=index)
        for index, capture in enumerate(captures)
        for exchange in capture.exchanges
    ]
    return Capture(exchanges, sum(c.skipped for c in captures))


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
    if parts.scheme not in ("http", "https", "ws", "wss") or not parts.hostname:
        return None

    status = response.get("status")
    request_headers = _headers(request.get("headers"))

    post = _as_dict(request.get("postData"))
    content_type = _str_or_none(post.get("mimeType")) or request_headers.get("content-type")
    request_mime = _mime(content_type)
    request_body = _request_body(post, request_mime, content_type or "")
    if request_body is not None and not _keeps_mime(request_mime):
        request_mime = "application/json"  # JSON sent as text/plain, or with no type at all

    content = _as_dict(response.get("content"))
    response_headers = _headers(response.get("headers"))
    page_values: tuple[tuple[str, str, str], ...] = ()
    response_mime = _mime(
        _str_or_none(content.get("mimeType")) or response_headers.get("content-type")
    )
    text = _content_text(content)
    decoded = decode(text, response_mime)
    if decoded is None and text is not None and response_mime == "text/html":
        page_values = _page_values(text)
    raw = _as_dict(entry)
    events = _event_messages(raw.get("_eventSourceMessages"))
    response_body = Body(decoded.value) if decoded is not None else None
    protocol = "http"
    if decoded is not None:
        response_mime = decoded.mime
        protocol = "jsonp" if decoded.jsonp else "http"
    elif events:
        response_body, response_mime = Body(events), "text/event-stream"

    sent_text = _str_or_none(post.get("text"))
    shown = None
    if response_body is None and text and (response_mime or "").startswith("text/"):
        shown = text[:_MAX_SHOWN_CHARS]
    size = content.get("size")
    if not isinstance(size, int) or size <= 0:
        size = len(text or "")
    sequence = raw.get("_sequence")

    messages = _messages(raw.get("_webSocketMessages"))
    if messages is not None or parts.scheme in ("ws", "wss"):
        protocol = "ws"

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
        resource_type=_str_or_none(raw.get("_resourceType")),
        messages=messages,
        protocol=protocol,
        started=_started(raw.get("startedDateTime")),
        duration=_seconds(raw.get("time")),
        set_cookies=_set_cookies(response),
        page_values=page_values,
        request_text=sent_text[:_MAX_SENT_CHARS] if sent_text else None,
        response_text=shown,
        response_size=size,
        set_cookie_lines=_set_cookie_lines(response),
        sequence=sequence if isinstance(sequence, int) else None,
    )


def _started(value: object) -> float | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value).timestamp()
    except (ValueError, OverflowError, OSError):
        return None


def _seconds(milliseconds: object) -> float:
    if isinstance(milliseconds, (int, float)) and milliseconds > 0:
        return milliseconds / 1000
    return 0.0


def _set_cookies(response: dict[str, object]) -> tuple[tuple[str, str], ...]:
    """Every cookie a response sets (there can be several ``Set-Cookie`` headers)."""
    found: dict[str, str] = {}
    for line in _set_cookie_lines(response):
        cookie, separator, content = line.split(";", 1)[0].partition("=")
        if separator:
            found[cookie.strip()] = content.strip()
    for item in map(_as_dict, _as_list(response.get("cookies"))):
        name, value = item.get("name"), item.get("value")
        if isinstance(name, str) and isinstance(value, str):
            found.setdefault(name, value)
    return tuple(found.items())


def _set_cookie_lines(response: dict[str, object]) -> tuple[str, ...]:
    lines: list[str] = []
    for item in map(_as_dict, _as_list(response.get("headers"))):
        name, value = item.get("name"), item.get("value")
        if isinstance(name, str) and isinstance(value, str) and name.lower() == "set-cookie":
            lines.extend(line for line in value.split("\n") if line)
    return tuple(lines)


def _page_values(html: str) -> tuple[tuple[str, str, str], ...]:
    result: list[tuple[str, str, str]] = []
    for tag in _TAG.finditer(html[:_MAX_PAGE_CHARS]):
        attributes = {
            name.lower(): double or single
            for name, double, single in _ATTRIBUTE.findall(tag.group(2))
        }
        if tag.group(1).lower() == "meta":
            kind, key, value = "meta", attributes.get("name"), attributes.get("content")
        elif attributes.get("type", "").lower() == "hidden":
            kind, key, value = "input", attributes.get("name"), attributes.get("value")
        else:
            continue
        if key and value and len(value) >= _MIN_PAGE_VALUE:
            result.append((kind, key, value))
    return tuple(result)


def _keeps_mime(mime: str | None) -> bool:
    if mime is None:
        return False
    return (
        "json" in mime
        or "xml" in mime
        or mime.startswith(("application/x-www-form-urlencoded", "multipart/"))
    )


def _request_body(post: dict[str, object], mime: str | None, content_type: str) -> Body | None:
    text = _str_or_none(post.get("text"))
    params = [_as_dict(p) for p in _as_list(post.get("params"))]
    if mime == "application/x-www-form-urlencoded":
        if text is not None:
            pairs = parse_qsl(text, keep_blank_values=True)
        else:
            pairs = [(str(p.get("name", "")), str(p.get("value", ""))) for p in params]
        return Body(_pairs_to_object(pairs)) if pairs else None
    if mime is not None and mime.startswith("multipart/"):
        fields: dict[str, object] | None
        if text is not None:
            fields = multipart(text, content_type)
        else:
            fields = {}
            for p in params:
                data = FileData() if "fileName" in p else str(p.get("value", ""))
                add_field(fields, str(p.get("name", "")), data)
        return Body(fields) if fields else None
    decoded = decode(text, mime)
    return Body(decoded.value) if decoded is not None else None


def _messages(raw: object) -> tuple[Message, ...] | None:
    """Chromium's ``_webSocketMessages``: text frames, socket.io framing removed."""
    if not isinstance(raw, list):
        return None
    result: list[Message] = []
    for item in map(_as_dict, cast(list[object], raw)[:_MAX_MESSAGES]):
        data = _str_or_none(item.get("data"))
        if data is None or item.get("opcode", 1) != 1:
            continue  # binary frames, pings, pongs
        value = _frame_value(data)
        if value is not None:
            result.append(Message(sent=item.get("type") == "send", value=value))
    return tuple(result)


def _frame_value(data: str) -> object:
    """A frame as a value, or ``None`` for keep-alives."""
    framed = _SOCKET_IO.match(data)
    if framed:
        data = data[framed.end() :]
    stripped = data.strip()
    if not stripped or stripped.isdigit():
        return None  # keep-alives ("2", "3")
    if stripped[0] not in "[{":
        return stripped
    try:
        value: object = json.loads(stripped)
    except (ValueError, RecursionError):
        return stripped
    if framed and isinstance(value, list):
        items = cast(list[object], value)
        if items and isinstance(items[0], str):
            args = items[1] if len(items) == 2 else items[1:]
            return cast(object, {"event": items[0], "data": args})
    return cast(object, value)


def _event_messages(raw: object) -> list[object]:
    """Chromium's ``_eventSourceMessages`` (event streams whose body was not saved)."""
    result: list[object] = []
    for item in map(_as_dict, _as_list(raw)):
        data = _str_or_none(item.get("data"))
        if data is not None:
            result.append(sse_event(_str_or_none(item.get("eventName")) or "", data))
    return result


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
        add_field(result, key, value)
    return result


def _headers(raw: object) -> dict[str, str]:
    headers: dict[str, str] = {}
    for item in map(_as_dict, _as_list(raw)):
        name, value = item.get("name"), item.get("value")
        if isinstance(name, str) and isinstance(value, str):
            key = name.lower()
            if key == "cookie" and key in headers:  # HTTP/2 may send one line per cookie
                value = f"{headers[key]}; {value}"
            headers[key] = value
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
