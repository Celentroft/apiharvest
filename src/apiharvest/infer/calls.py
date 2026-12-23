"""Every call of a capture as it happened, for the traffic view.

What a call changed in the cookie jar, which of the values it sent came from an earlier answer,
which ones no answer ever gave, and which later calls reuse its own. Captured values are held in
memory to be drawn on screen: nothing made here goes into a document.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qsl, unquote, urlsplit

from apiharvest.infer.flow import (
    ANY,
    BROWSER_HEADERS,
    ITEM,
    Source,
    is_reference,
    leaves,
    related,
    strength,
)
from apiharvest.ingest.filter import is_telemetry_host, select
from apiharvest.ingest.har import Exchange
from apiharvest.naming import singular

_MAX_PLACES = 8  # answers remembered per value
_NO_IDS: frozenset[str] = frozenset()
_DAY = 86_400


@dataclass(frozen=True, slots=True)
class Cookie:
    """A cookie in the jar."""

    value: str
    attributes: tuple[str, ...] = ()  # "HttpOnly", "Path=/", as the answer wrote them
    set_by: int | None = None  # the call that set it; None when no answer of the capture did


@dataclass(frozen=True, slots=True)
class CookieChange:
    kind: str  # "new" | "changed" | "removed" | "same" | "page" (no answer set it)
    name: str
    before: str | None
    after: str | None
    attributes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Given:
    """A place of an answer where a value was read."""

    call: int
    place: str  # "body data[].id", "cookie sid", "header x-token", "redirect code"
    name: str  # the field, cookie or header itself
    source: Source


@dataclass(frozen=True, slots=True)
class Sent:
    """A value a call sent."""

    place: str  # "path", "query cursor", "header x-csrf-token", "cookie sid", "body a.b"
    name: str
    value: str
    given: Given | None = None  # the earlier answer that held it
    note: str = ""  # what is known of a value no answer gave


@dataclass(slots=True)
class Call:
    number: int
    exchange: Exchange
    api: bool
    offset: float = 0.0  # seconds since the first call
    uses: list[Sent] = field(default_factory=list[Sent])
    made: list[Sent] = field(default_factory=list[Sent])  # no earlier answer holds these
    feeds: list[tuple[int, Sent]] = field(default_factory=list[tuple[int, Sent]])
    changes: list[CookieChange] = field(default_factory=list[CookieChange])
    jar: dict[str, Cookie] = field(default_factory=dict[str, Cookie])  # once answered

    @property
    def sources(self) -> list[int]:
        """Earlier calls whose answers this one needed, the session cookie aside."""
        found = {s.given.call for s in self.uses if s.given and not s.place.startswith("cookie ")}
        return sorted(found)

    @property
    def users(self) -> list[int]:
        return sorted({number for number, _ in self.feeds})

    @property
    def stored(self) -> list[CookieChange]:
        """What really changed in the jar: not the cookies set again to the same value."""
        return [c for c in self.changes if c.kind != "same"]


@dataclass(slots=True)
class _Run:
    """One capture, replayed in order."""

    given: dict[str, list[Given]] = field(default_factory=dict[str, list[Given]])
    known: set[str] = field(default_factory=set[str])  # sent before any answer held it
    jars: dict[str, dict[str, Cookie]] = field(default_factory=dict[str, dict[str, Cookie]])
    held: dict[tuple[str, str], set[str]] = field(default_factory=dict[tuple[str, str], set[str]])
    variants: dict[tuple[str, str], Counter[str]] = field(
        default_factory=dict[tuple[str, str], "Counter[str]"]
    )


def build_calls(exchanges: Sequence[Exchange]) -> list[Call]:
    """The calls in the order they were sent, linked to each other."""
    ordered = sorted(exchanges, key=lambda e: (e.capture, _start(e), e.order))
    api = {id(e) for e in select(ordered) if not is_telemetry_host(e.host)}
    captures = {e.capture for e in ordered}
    recorded = len(captures) == 1 and all(e.sequence is not None for e in ordered)
    calls = [
        Call(
            (exchange.sequence or 0) + 1 if recorded else position,
            exchange,
            id(exchange) in api,
        )
        for position, exchange in enumerate(ordered, 1)
    ]
    for capture in captures:
        _replay([c for c in calls if c.exchange.capture == capture])
    by_number = {c.number: c for c in calls}
    for call in calls:
        for sent in call.uses:
            if sent.given is not None and not sent.place.startswith("cookie "):
                by_number[sent.given.call].feeds.append((call.number, sent))
    return calls


def _start(exchange: Exchange) -> float:
    return float(exchange.order) if exchange.started is None else exchange.started


def _replay(calls: list[Call]) -> None:
    if not calls:
        return
    run, first = _Run(), _start(calls[0].exchange)
    # An answer only exists once it has arrived: calls sent meanwhile cannot have used it.
    events: list[tuple[float, int, Call]] = []
    for call in calls:
        start = _start(call.exchange)
        timed = call.exchange.started is not None
        call.offset = start - first if timed else 0.0
        events.append((start, 0, call))
        events.append((start + (max(call.exchange.duration, 1e-6) if timed else 0.5), 1, call))
    for _, answered, call in sorted(events, key=lambda e: (e[0], e[1], e[2].number)):
        if answered:
            _receive(run, call)
        else:
            _send(run, call)
    for call in calls:
        call.made = [_noted(run, call.exchange, sent) for sent in call.made]


# -- what a call sends ---------------------------------------------------------------------


def _send(run: _Run, call: Call) -> None:
    exchange = call.exchange
    _cookies_sent(run, call)
    consumer = f"{exchange.method} {exchange.path}"
    seen: set[tuple[str, str]] = set()
    for place, name, value in _inputs(exchange):
        found = strength(value)
        if found is None or (place, value) in seen:
            continue
        seen.add((place, value))
        variants = run.variants.setdefault((exchange.host, place), Counter())
        variants[value] += 1
        given = _choose(run.given.get(value, []), place, name, consumer, weak=found == "weak")
        if given is not None:
            call.uses.append(Sent(place, name, value, given))
        elif found == "strong" and value not in run.given:
            run.known.add(value)
            if place != "path" and exchange.protocol != "ws":
                call.made.append(Sent(place, name, value))


def _inputs(exchange: Exchange) -> Iterator[tuple[str, str, str]]:
    """``(place, name, value)`` of what a request carries, browser headers aside."""
    before = ""
    for segment in exchange.path.split("/"):
        if segment:
            yield "path", f"{singular(before)}_id", unquote(segment)
            before = segment
    for name, value in exchange.query:
        yield f"query {name}", name, value
    for name, value in exchange.request_headers.items():
        if name == "authorization":
            word, _, credential = value.partition(" ")
            yield "header authorization", name, (credential or word).strip()
        elif not (name in BROWSER_HEADERS or name.startswith(("sec-", "if-", ":"))):
            yield f"header {name}", name, value
    if exchange.request_body is not None:
        yield from _body_inputs(exchange.request_body.value, "body")
    for message in exchange.messages or ():
        if message.sent:
            yield from _body_inputs(message.value, "message")


def _body_inputs(value: object, where: str) -> Iterator[tuple[str, str, str]]:
    for path, leaf in leaves(value, _NO_IDS):
        yield f"{where} {_written(path)}".strip(), _last(path), leaf


def _choose(
    places: list[Given], place: str, name: str, consumer: str, *, weak: bool
) -> Given | None:
    """The answer a value was read from: matching names first, then the earliest."""
    if weak:  # short values match by chance: the names must agree
        if not (place == "path" or is_reference(name)):
            return None
        places = [g for g in places if related(name, consumer, g.source)]
    return min(places, key=lambda g: (not related(name, consumer, g.source), g.call), default=None)


def _noted(run: _Run, exchange: Exchange, sent: Sent) -> Sent:
    """Say how a value nobody gave behaves: that is what has to be worked out to replay it."""
    values = run.variants[(exchange.host, sent.place)]
    note = ""
    if _is_now(sent.value, exchange.started):
        note = "the time of the call"
    elif values.total() > 1 and len(values) == 1:
        note = f"the same in all {values.total()} calls"
    elif values.total() > 2 and len(values) == values.total():
        note = "a new one on each call"
    return Sent(sent.place, sent.name, sent.value, note=note)


def _is_now(value: str, started: float | None) -> bool:
    if started is None or not value.isdigit() or len(value) not in (10, 13):
        return False
    seconds = int(value) / (1000 if len(value) == 13 else 1)
    return abs(seconds - started) < _DAY


# -- what an answer gives ------------------------------------------------------------------


def _receive(run: _Run, call: Call) -> None:
    exchange = call.exchange
    _cookies_set(run, call)
    if exchange.status >= 400 or exchange.protocol == "ws":  # frames carry no time to order by
        return
    own = {value for _, _, value in _inputs(exchange)}  # an echo gives nothing
    label = f"{exchange.method} {exchange.path}"

    def give(kind: str, path: tuple[str, ...], place: str, value: str) -> None:
        if value in own or value in run.known or strength(value) is None:
            return
        places = run.given.setdefault(value, [])
        if len(places) < _MAX_PLACES:
            source = Source(kind, label, "", path)
            places.append(Given(call.number, place, _last(path), source))

    if exchange.response_body is not None:
        for path, value in leaves(exchange.response_body.value, _NO_IDS):
            give("json", path, f"body {_written(path)}".strip(), value)
    for name, value in exchange.response_headers.items():
        if name.startswith("x-") or name in ("authorization", "etag"):
            give("header", (name,), f"header {name}", value)
    for name, value in exchange.set_cookies:
        for form in dict.fromkeys((value, unquote(value))):  # XSRF-TOKEN is sent back decoded
            give("cookie", (name,), f"cookie {name}", form)
    location = exchange.response_headers.get("location", "")
    for name, value in _query(location):  # ?code=... of an OAuth redirect
        give("header", (name,), f"redirect {name}", value)
    for kind, name, value in exchange.page_values:
        give(kind, (name,), f"{kind} {name}", value)


def _query(url: str) -> list[tuple[str, str]]:
    try:
        parts = urlsplit(url)
    except ValueError:
        return []
    return parse_qsl(parts.query) + parse_qsl(parts.fragment)


def _written(path: tuple[str, ...]) -> str:
    text = ""
    for part in path:
        text += "[]" if part == ITEM else f".{part}" if text else part
    return text


def _last(path: tuple[str, ...]) -> str:
    return next((part for part in reversed(path) if part not in (ITEM, ANY)), "")


# -- the cookie jar ------------------------------------------------------------------------


def sent_cookies(exchange: Exchange) -> list[tuple[str, str]]:
    result: list[tuple[str, str]] = []
    for part in exchange.request_headers.get("cookie", "").split(";"):
        name, separator, value = part.partition("=")
        if separator and name.strip():
            result.append((name.strip(), value.strip()))
    return result


def _site(host: str) -> str:
    return ".".join(host.split(".")[-2:])


def _cookies_sent(run: _Run, call: Call) -> None:
    """Compare what the browser sends with the jar: a difference was made by the page itself."""
    cookies = sent_cookies(call.exchange)
    site = _site(call.exchange.host)
    if not cookies:
        if call.exchange.sequence is not None:  # our own browser starts with an empty jar
            run.jars.setdefault(site, {})
        return
    opening = site not in run.jars
    jar = run.jars.setdefault(site, {})
    for name, value in cookies:
        held, stored = run.held.setdefault((site, name), set()), jar.get(name)
        if stored is not None and stored.value == value:
            if stored.set_by is not None:
                source = Source("cookie", None, "", (name,))
                given = Given(stored.set_by, f"cookie {name}", name, source)
                call.uses.append(Sent(f"cookie {name}", name, value, given))
            continue
        if value in held:  # sent before the newest value had arrived
            continue
        if not opening:
            before = stored.value if stored else None
            call.changes.append(CookieChange("page", name, before, value))
        held.add(value)
        jar[name] = Cookie(value)
        run.known.add(value)
    call.jar = dict(jar)


def _cookies_set(run: _Run, call: Call) -> None:
    exchange = call.exchange
    lines = exchange.set_cookie_lines or tuple(f"{n}={v}" for n, v in exchange.set_cookies)
    site = _site(exchange.host)
    if lines:
        jar = run.jars.setdefault(site, {})
        for line in lines:
            _set_cookie(run, call, jar, line)
    call.jar = dict(run.jars.get(site, {}))


def _set_cookie(run: _Run, call: Call, jar: dict[str, Cookie], line: str) -> None:
    head, *rest = line.split(";")
    name, separator, value = (part.strip() for part in head.partition("="))
    if not separator or not name:
        return
    attributes = tuple(part.strip() for part in rest if part.strip())
    stored = jar.get(name)
    before = stored.value if stored else None
    if _expired(value, attributes, call.exchange.started):
        jar.pop(name, None)
        if stored is not None:
            call.changes.append(CookieChange("removed", name, before, None, attributes))
        return
    kind = "new" if before is None else "same" if before == value else "changed"
    call.changes.append(CookieChange(kind, name, before, value, attributes))
    if stored is None or kind == "changed" or stored.set_by is None:
        jar[name] = Cookie(value, attributes, call.number)
    run.held.setdefault((_site(call.exchange.host), name), set()).add(value)


def _expired(value: str, attributes: tuple[str, ...], started: float | None) -> bool:
    wanted = {k.strip().lower(): v.strip() for k, _, v in (a.partition("=") for a in attributes)}
    age = wanted.get("max-age")
    if age is not None:  # wins over Expires
        return age.startswith("-") or age == "0"
    if "expires" in wanted:
        try:
            until = parsedate_to_datetime(wanted["expires"])
        except (ValueError, TypeError):
            return not value
        now = datetime.fromtimestamp(started, UTC) if started is not None else datetime.now(UTC)
        return until.replace(tzinfo=until.tzinfo or UTC) <= now
    return False
