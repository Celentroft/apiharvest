"""``apiharvest record``: browse a site in a separate browser window and keep what it sends.

Talks the DevTools protocol to a browser that is already installed, with an empty profile made
for the occasion: no extension, no proxy, no certificate, none of the user's own cookies. The
capture is a HAR that holds the session (cookies, tokens); typed passwords are blanked.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import cast
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from websockets.exceptions import ConnectionClosed
from websockets.sync.client import ClientConnection, connect

from apiharvest import __version__
from apiharvest.ingest.filter import JSONP_PARAMS, PASSWORD_FIELD

type Json = dict[str, object]

BLANKED = "REDACTED"
# Their content is never read by apiharvest, and it makes captures huge.
_SKIPPED_BODIES = frozenset({"image", "media", "font", "stylesheet", "script", "manifest"})
_BUFFER = 100 * 1024 * 1024  # bodies the browser keeps until we ask for them
_START_TIMEOUT = 30.0
_FLUSH_TIMEOUT = 5.0
_WATCH_EVERY = 0.7  # seconds between two looks at a recording in progress
_COOKIES_EVERY = 1.0
_MULTIPART_PASSWORD = re.compile(
    r'(name="[^"]*(?:passw|passcode|passphrase|pwd)[^"]*"[^\n]*\r\n(?:[^\r\n]+\r\n)*\r\n)(.*?)(?=\r\n--)',
    re.IGNORECASE | re.DOTALL,
)


class RecordError(Exception):
    """No browser to record with, or it did not start."""


# -- finding a browser --------------------------------------------------------------------


def _candidates() -> list[str]:
    if sys.platform == "win32":
        roots = [os.environ.get(v) for v in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
        tails = (
            r"Google\Chrome\Application\chrome.exe",
            r"Microsoft\Edge\Application\msedge.exe",
            r"Chromium\Application\chrome.exe",
            r"BraveSoftware\Brave-Browser\Application\brave.exe",
        )
        return [os.path.join(root, tail) for tail in tails for root in roots if root]
    if sys.platform == "darwin":
        apps = ("Google Chrome", "Microsoft Edge", "Chromium", "Brave Browser")
        return [f"/Applications/{app}.app/Contents/MacOS/{app}" for app in apps]
    names = (
        "google-chrome",
        "google-chrome-stable",
        "chromium",
        "chromium-browser",
        "microsoft-edge",
        "brave-browser",
    )
    return [found for name in names if (found := shutil.which(name))]


def find_browser(explicit: str | None = None) -> str:
    """The browser to drive: the one asked for, else the first Chromium-based one installed."""
    wanted = explicit or os.environ.get("APIHARVEST_BROWSER")
    if wanted:
        found = shutil.which(wanted) or (wanted if Path(wanted).is_file() else None)
        if found is None:
            raise RecordError(f"no browser at {wanted!r}")
        return found
    for candidate in _candidates():
        if Path(candidate).is_file():
            return candidate
    raise RecordError(
        "no Chrome, Edge, Chromium or Brave found. Pass --browser PATH "
        "(Firefox and Safari are not supported)."
    )


# -- protocol events -> HAR ---------------------------------------------------------------


@dataclass(slots=True)
class _Hop:
    request: Json
    kind: str
    wall: float
    start: float
    end: float | None = None
    response: Json | None = None
    sent_headers: Json | None = None
    received_headers: Json | None = None
    post: str | None = None
    body: str = ""
    base64: bool = False
    messages: list[Json] = field(default_factory=list[Json])
    events: list[str] = field(default_factory=list[str])


@dataclass(slots=True)
class _Request:
    """One request id: several hops when it was redirected."""

    hops: list[_Hop] = field(default_factory=list[_Hop])
    # "Extra info" (the real headers, cookies included) may arrive before the request itself.
    sent: list[Json] = field(default_factory=list[Json])
    received: list[Json] = field(default_factory=list[Json])


class Traffic:
    """Collects ``Network.*`` events. Keys are ``(session, request id)``."""

    def __init__(self) -> None:
        self.requests: dict[tuple[str, str], _Request] = {}
        self.hops: list[_Hop] = []

    def event(self, session: str, method: str, params: Json) -> _Hop | None:
        """Take one event; return the hop whose response body should be fetched now."""
        request_id = str(params.get("requestId", ""))
        if not request_id:
            return None
        entry = self.requests.setdefault((session, request_id), _Request())
        last = entry.hops[-1] if entry.hops else None
        if method == "Network.requestWillBeSent":
            redirect = cast(Json | None, params.get("redirectResponse"))
            if redirect is not None and last is not None:
                last.response, last.end = redirect, _number(params.get("timestamp"))
            request = cast(Json, params["request"])
            hop = _Hop(
                request,
                str(params.get("type", "Other")).lower(),
                _number(params.get("wallTime")),
                _number(params.get("timestamp")),
                post=cast(str | None, request.get("postData")),
            )
            entry.hops.append(hop)
            self.hops.append(hop)
        elif method == "Network.requestWillBeSentExtraInfo":
            entry.sent.append(cast(Json, params.get("headers", {})))
        elif method == "Network.responseReceivedExtraInfo":
            entry.received.append(cast(Json, params.get("headers", {})))
        elif method == "Network.webSocketCreated":
            hop = _Hop({"method": "GET", "url": params.get("url", "")}, "websocket", 0.0, 0.0)
            entry.hops.append(hop)
            self.hops.append(hop)
        elif last is None:
            return None
        elif method == "Network.responseReceived":
            last.response = cast(Json, params["response"])
            last.kind = str(params.get("type", last.kind)).lower()
        elif method == "Network.loadingFinished":
            last.end = _number(params.get("timestamp"))
            if last.kind not in _SKIPPED_BODIES or _is_jsonp(last):
                return last
        elif method == "Network.eventSourceMessageReceived":
            last.events.append(str(params.get("data", "")))
        elif method == "Network.webSocketWillSendHandshakeRequest":
            sent = cast(Json, params.get("request", {}))
            last.request["headers"] = sent.get("headers", {})
            last.wall = _number(params.get("wallTime"))
            last.start = _number(params.get("timestamp"))
        elif method == "Network.webSocketHandshakeResponseReceived":
            last.response = cast(Json, params.get("response", {}))
        elif method in ("Network.webSocketFrameSent", "Network.webSocketFrameReceived"):
            frame = cast(Json, params.get("response", {}))
            last.messages.append({
                "type": "send" if method.endswith("Sent") else "receive",
                "time": last.wall + _number(params.get("timestamp")) - last.start,
                "opcode": frame.get("opcode", 1),
                "data": frame.get("payloadData", ""),
            })  # fmt: skip
        return None

    def entries(self) -> list[Json]:
        for request in self.requests.values():
            for index, hop in enumerate(request.hops):
                if index < len(request.sent):
                    hop.sent_headers = request.sent[index]
                if index < len(request.received):
                    hop.received_headers = request.received[index]
        return [
            {**_har_entry(hop), "_sequence": sequence}
            for sequence, hop in enumerate(self.hops)
            if hop.response is not None
            and str(hop.request.get("url", "")).startswith(("http:", "https:", "ws:", "wss:"))
        ]


def _is_jsonp(hop: _Hop) -> bool:
    """An API answer delivered as a script: its body matters."""
    query = urlsplit(str(hop.request.get("url", ""))).query
    return any(name.lower() in JSONP_PARAMS for name, _ in parse_qsl(query))


def _number(value: object) -> float:
    return float(value) if isinstance(value, (int, float)) else 0.0


def _headers(raw: object) -> list[Json]:
    """``{name: value}`` to HAR pairs. Repeated ``Set-Cookie`` lines come joined by ``\\n``."""
    return [
        {"name": name, "value": line}
        for name, value in cast(Json, raw or {}).items()
        if not name.startswith(":")
        for line in str(value).split("\n")
    ]


def _har_entry(hop: _Hop) -> Json:
    response = hop.response or {}
    headers = _headers(hop.sent_headers or hop.request.get("headers"))
    content_type = next(
        (str(h["value"]) for h in headers if str(h["name"]).lower() == "content-type"), ""
    )
    url = _blank_url(str(hop.request.get("url", "")))
    request: Json = {
        "method": hop.request.get("method", "GET"),
        "url": url,
        "httpVersion": "HTTP/1.1",
        "headers": headers,
        "queryString": [{"name": k, "value": v} for k, v in parse_qsl(urlsplit(url).query)],
    }
    if hop.post is not None:
        request["postData"] = {"mimeType": content_type, "text": blank(hop.post, content_type)}
    body, encoded = hop.body, hop.base64
    if hop.events and not body:  # a stream still open: rebuild what it sent
        body = "".join(f"data: {data}\n\n" for data in hop.events)
        encoded = False
    content: Json = {"mimeType": response.get("mimeType", ""), "text": body}
    if encoded:
        content["encoding"] = "base64"
    entry: Json = {
        "startedDateTime": datetime.fromtimestamp(hop.wall, UTC).isoformat(),
        "time": max(0.0, ((hop.end or hop.start) - hop.start) * 1000),
        "_resourceType": hop.kind,
        "request": request,
        "response": {
            "status": response.get("status", 0),
            "statusText": response.get("statusText", ""),
            "httpVersion": "HTTP/1.1",
            "headers": _headers(hop.received_headers or response.get("headers")),
            "content": content,
        },
    }
    if hop.kind == "websocket":
        entry["_webSocketMessages"] = list(hop.messages)  # the socket may still be talking
    return entry


# -- blanking passwords -------------------------------------------------------------------


def _blank_pairs(query: str) -> str:
    pairs = parse_qsl(query, keep_blank_values=True)
    if not any(PASSWORD_FIELD.search(name) for name, _ in pairs):
        return query
    return urlencode([(k, BLANKED if PASSWORD_FIELD.search(k) else v) for k, v in pairs])


def _blank_value(value: object) -> object:
    if isinstance(value, dict):
        return {
            k: BLANKED if isinstance(v, str) and PASSWORD_FIELD.search(k) else _blank_value(v)
            for k, v in cast(Json, value).items()
        }
    if isinstance(value, list):
        return [_blank_value(v) for v in cast(list[object], value)]
    return value


def _blank_url(url: str) -> str:
    parts = urlsplit(url)
    return urlunsplit(parts._replace(query=_blank_pairs(parts.query))) if parts.query else url


def blank(body: str, content_type: str) -> str:
    """A request body without the passwords typed into it: field names stay, values go."""
    if "multipart/" in content_type:
        return _MULTIPART_PASSWORD.sub(rf"\g<1>{BLANKED}", body)
    if body.lstrip().startswith(("{", "[")):
        try:
            document = cast(object, json.loads(body))
        except ValueError:
            return body
        cleaned = _blank_value(document)
        return body if cleaned == document else json.dumps(cleaned, ensure_ascii=False)
    if "x-www-form-urlencoded" in content_type:
        return _blank_pairs(body)
    return body


# -- driving the browser ------------------------------------------------------------------


class _Session:
    """One protocol connection: commands go out, events are fed to :class:`Traffic`."""

    def __init__(self, socket: ClientConnection, traffic: Traffic, url: str) -> None:
        self.socket = socket
        self.traffic = traffic
        self.url = url
        self.navigated = False
        self.pages: set[str] = set()
        self.waiting: dict[int, Callable[[Json], None]] = {}
        self.sent = 0
        self.changes = 0  # grows with every network event and body

    def send(
        self,
        method: str,
        params: Json | None = None,
        session: str | None = None,
        then: Callable[[Json], None] | None = None,
    ) -> None:
        self.sent += 1
        message: Json = {"id": self.sent, "method": method, "params": params or {}}
        if session:
            message["sessionId"] = session
        if then:
            self.waiting[self.sent] = then
        self.socket.send(json.dumps(message))

    def pump(self, timeout: float) -> None:
        try:
            message = cast(Json, json.loads(self.socket.recv(timeout=timeout)))
        except TimeoutError:
            return
        if "id" in message:
            then = self.waiting.pop(cast(int, message["id"]), None)
            if then:  # on an error (the resource is gone) the result is empty
                then(cast(Json, message.get("result", {})))
            return
        self._event(
            str(message.get("sessionId", "")),
            str(message.get("method", "")),
            cast(Json, message.get("params", {})),
        )

    def start(self) -> None:
        self.send(
            "Target.setAutoAttach",
            {"autoAttach": True, "waitForDebuggerOnStart": True, "flatten": True},
            then=lambda _: self.send("Target.getTargets", then=self._attach_open_page),
        )

    def _attach_open_page(self, result: Json) -> None:
        if self.pages:
            return
        for target in cast(list[Json], result.get("targetInfos", [])):
            if target.get("type") == "page":
                self.send(
                    "Target.attachToTarget", {"targetId": target["targetId"], "flatten": True}
                )
                return

    def _attached(self, params: Json) -> None:
        session = str(params["sessionId"])
        kind = str(cast(Json, params["targetInfo"]).get("type"))
        first = kind == "page" and not self.navigated
        if kind in ("page", "iframe") or kind.endswith("worker"):
            # The first page must be listening before it loads: a navigation sent right behind
            # ``enable`` can reach the new renderer first and lose the first requests.
            then: Callable[[Json], None] | None = None
            if first:
                self.navigated = True

                def navigate(_: Json) -> None:
                    self.send("Page.navigate", {"url": self.url}, session)

                then = navigate

            self.send(
                "Network.enable",
                {"maxTotalBufferSize": _BUFFER, "maxResourceBufferSize": _BUFFER // 2},
                session,
                then,
            )
        if kind in ("page", "iframe"):  # frames of other sites and workers are targets too
            self.send(
                "Target.setAutoAttach",
                {"autoAttach": True, "waitForDebuggerOnStart": True, "flatten": True},
                session,
            )
        if params.get("waitingForDebugger"):
            self.send("Runtime.runIfWaitingForDebugger", session=session)
        if kind == "page":
            self.pages.add(session)

    def _event(self, session: str, method: str, params: Json) -> None:
        if method == "Target.attachedToTarget":
            self._attached(params)
        elif method == "Target.detachedFromTarget":
            self.pages.discard(str(params.get("sessionId")))
        elif method.startswith("Network."):
            self.changes += 1
            hop = self.traffic.event(session, method, params)
            if method == "Network.requestWillBeSent":
                self._read_post(session, params)
            if hop is not None:
                self._read_body(session, str(params["requestId"]), hop)

    def _read_post(self, session: str, params: Json) -> None:
        request = cast(Json, params["request"])
        if not request.get("hasPostData") or "postData" in request:
            return
        hop = self.traffic.hops[-1]

        def keep(result: Json) -> None:
            if "postData" in result:
                hop.post = str(result["postData"])

        wanted: Json = {"requestId": params["requestId"]}
        self.send("Network.getRequestPostData", wanted, session, keep)

    def _read_body(self, session: str, request_id: str, hop: _Hop) -> None:
        def keep(result: Json) -> None:
            self.changes += 1
            hop.body = str(result.get("body", ""))
            hop.base64 = bool(result.get("base64Encoded"))
            if hop.base64 and "json" in str((hop.response or {}).get("mimeType", "")):
                hop.body = base64.b64decode(hop.body).decode("utf-8", "replace")
                hop.base64 = False

        self.send("Network.getResponseBody", {"requestId": request_id}, session, keep)

    def _ask_cookies(self, keep: Callable[[list[Json]], None]) -> None:
        def answer(result: Json) -> None:
            found = cast(list[Json], result.get("cookies", []))
            if found:  # a closing browser may answer with nothing
                keep(found)

        self.send("Storage.getCookies", then=answer)

    def run(
        self,
        stop: Callable[[], bool],
        progress: Callable[[int], None],
        watch: Callable[[list[Json]], None] | None = None,
        cookies: Callable[[list[Json]], None] | None = None,
    ) -> None:
        """Listen until the last tab is closed, ``stop()`` says so or Ctrl+C."""
        deadline = time.monotonic() + _START_TIMEOUT
        closed_at: float | None = None
        seen, watched, asked = 0, 0.0, 0.0
        try:
            while not stop():
                self.pump(0.2)
                progress(len(self.traffic.hops))
                now = time.monotonic()
                if watch and self.changes != seen and now - watched >= _WATCH_EVERY:
                    seen, watched = self.changes, now
                    watch(self.traffic.entries())
                if cookies and self.pages and now - asked >= _COOKIES_EVERY:
                    asked = now
                    self._ask_cookies(cookies)
                if self.pages:
                    closed_at = None
                elif self.navigated:
                    closed_at = closed_at or time.monotonic()
                    if time.monotonic() - closed_at > 1.0:
                        return
                elif time.monotonic() > deadline:
                    raise RecordError("the browser opened no page")
        except KeyboardInterrupt:
            pass
        if cookies:
            self._ask_cookies(cookies)
        deadline = time.monotonic() + _FLUSH_TIMEOUT
        while self.waiting and time.monotonic() < deadline:  # bodies still on their way
            self.pump(0.1)


def _launch(
    browser: str, profile: str, headless: bool, extra: Sequence[str]
) -> subprocess.Popen[bytes]:
    command = [
        browser,
        "--remote-debugging-port=0",
        f"--user-data-dir={profile}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-background-mode",
        *(["--headless=new", "--disable-gpu"] if headless else []),
        *extra,
        "about:blank",
    ]
    # Its own process group: Ctrl+C must stop the recording, not kill the browser under it.
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0
    return subprocess.Popen(
        command,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
        start_new_session=sys.platform != "win32",
    )


def _endpoint(process: subprocess.Popen[bytes], profile: str) -> str:
    """The browser writes its port and path here once it listens."""
    path = Path(profile) / "DevToolsActivePort"
    deadline = time.monotonic() + _START_TIMEOUT
    while time.monotonic() < deadline:
        try:
            lines = path.read_text(encoding="utf-8").split()
        except OSError:  # not there yet, or on Windows still held by the browser writing it
            lines = []
        if len(lines) == 2:
            return f"ws://127.0.0.1:{lines[0]}{lines[1]}"
        if process.poll() is not None:
            break
        time.sleep(0.05)
    raise RecordError("the browser did not start with remote debugging")


def record(
    url: str,
    *,
    browser: str | None = None,
    headless: bool = False,
    stop: Callable[[], bool] = lambda: False,
    progress: Callable[[int], None] = lambda _: None,
    watch: Callable[[list[Json]], None] | None = None,
    cookies: Callable[[list[Json]], None] | None = None,
    extra_args: Sequence[str] = (),
) -> list[Json]:
    """Open ``url``, listen until the window is closed, return the HAR entries.

    ``watch`` gets the entries so far while the recording runs, ``cookies`` the browser's
    cookie jar as it changes (cookies no request carried yet included).
    """
    executable = find_browser(browser)
    traffic = Traffic()
    with tempfile.TemporaryDirectory(prefix="apiharvest-", ignore_cleanup_errors=True) as profile:
        process = _launch(executable, profile, headless, extra_args)
        try:
            with connect(
                _endpoint(process, profile), max_size=None, compression=None, proxy=None
            ) as socket:
                session = _Session(socket, traffic, url)
                try:
                    session.start()
                    session.run(stop, progress, watch, cookies)
                    session.send("Browser.close")
                except ConnectionClosed:  # the browser was quit: keep what we have
                    pass
        finally:
            _shut(process)
    return traffic.entries()


def _shut(process: subprocess.Popen[bytes]) -> None:
    """Stop the browser we started, and wait so its profile can be deleted."""
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)
    time.sleep(0.3)  # child processes release their files a moment later


def write_har(entries: list[Json], path: Path) -> None:
    """Save the capture, readable by its owner only: it holds a session."""
    document = {
        "log": {
            "version": "1.2",
            "creator": {"name": "apiharvest", "version": __version__},
            "entries": entries,
        }
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as file:
        json.dump(document, file, ensure_ascii=False)
