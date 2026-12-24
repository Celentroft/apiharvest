"""``apiharvest verify``: call the generated client's reads against the live site.

Only ``GET`` requests are sent, one after the other. For each endpoint: does it still answer,
and does the answer still have the shape the capture showed? Results name fields, never values.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, cast

import httpx

from apiharvest.emit.sdk import Read, client_and_reads
from apiharvest.emit.typesig import ref_name
from apiharvest.ingest.har import Exchange

type Json = dict[str, object]

OK, CHANGED, FAILED, SKIPPED = "ok", "changed", "failed", "skipped"
# A GET should never change anything. Some do: those are not tried.
_ACTS = re.compile(
    r"(^|[/_.-])(log-?out|sign-?out|delete|destroy|remove|revoke|unsubscribe|disconnect|"
    r"deactivate|reset|cancel|purge)([/_.-]|$)",
    re.IGNORECASE,
)
_MAX_ITEMS = 20
_MAX_DEPTH = 6
_MAX_PROBLEMS = 4


@dataclass(frozen=True, slots=True)
class Check:
    operation: str
    call: str
    outcome: str  # "ok" | "changed" | "failed" | "skipped"
    detail: str = ""
    status: int | None = None
    seconds: float = 0.0

    def as_dict(self) -> Json:
        return cast(Json, asdict(self))


@dataclass(slots=True)
class Session:
    """What the capture held to prove who is asking."""

    cookies: dict[str, str] = field(default_factory=dict[str, str])
    token: str | None = None
    headers: dict[str, str] = field(default_factory=dict[str, str])
    api_keys: dict[str, tuple[str, str]] = field(default_factory=dict[str, tuple[str, str]])

    @property
    def empty(self) -> bool:
        return not (self.cookies or self.token or self.headers or self.api_keys)


def base_url(report: Json) -> str:
    hosts = cast(list[str], cast(Json, report["summary"])["hosts"])
    return next((h for h in hosts if h.startswith("http")), "")


def session_from(exchanges: Sequence[Exchange], report: Json) -> Session:
    """The cookies and tokens the site's own host had at the end of the capture."""
    base = base_url(report)
    keys = {
        str(s["name"]).lower(): (str(s["name"]), str(s["in"]))
        for s in cast(list[Json], report["auth"])
        if s["type"] == "apiKey" and s.get("in") in ("header", "query")
    }
    session = Session()
    for exchange in sorted(exchanges, key=lambda e: (e.capture, e.started or 0.0, e.order)):
        if exchange.origin != base:
            continue
        sent = {name.lower(): value for name, value in exchange.request_headers.items()}
        for pair in sent.get("cookie", "").split(";"):
            name, equals, value = pair.strip().partition("=")
            if equals:
                session.cookies[name] = value
        for name, value in exchange.set_cookies:  # the answer is newer than the request
            if value:
                session.cookies[name] = value
            else:
                session.cookies.pop(name, None)
        authorization = sent.get("authorization")
        if authorization:
            word, _, credential = authorization.partition(" ")
            if word.lower() == "bearer":
                session.token = credential.strip()
            else:
                session.headers["Authorization"] = authorization
        query = dict(exchange.query)
        for lowered, (wire, place) in keys.items():
            value = sent.get(lowered) if place == "header" else query.get(wire)
            if value:
                session.api_keys[wire] = (place, value)
    return session


def plan(report: Json) -> tuple[str, list[Read], list[Check]]:
    """The client's source, the reads to try, and those left alone (with why)."""
    source, reads = client_and_reads(report)
    wanted: list[Read] = []
    skipped: list[Check] = []
    for read in reads:
        why = ""
        if _ACTS.search(read.path):
            why = "its name says it changes something"
        elif read.streams:
            why = "a stream that never ends"
        elif not read.alone:
            why = "needs an argument nothing in the capture gives"
        if why:
            skipped.append(Check(read.operation, read.method, SKIPPED, why))
        else:
            wanted.append(read)
    return source, wanted, skipped


class SessionError(Exception):
    """The session file is not one the client can use for this site."""


class SignInError(Exception):
    """The fresh sign-in ``verify`` was asked to do did not work."""


def verify(
    report: Json,
    session: Session,
    *,
    credentials: dict[str, object] | None = None,
    session_file: Path | None = None,
    delay: float = 0.5,
    limit: int = 50,
    progress: Callable[[Check], None] = lambda _: None,
) -> list[Check]:
    """Run the reads of the generated client with ``session``.

    With ``credentials``, the client first signs in by itself: the one write that is sent.
    """
    source, wanted, checks = plan(report)
    client = connect(source, session, credentials=credentials, session_file=session_file)
    client._sign_in = None  # from here on, nothing may write
    statuses: list[int] = []

    def seen(response: httpx.Response) -> None:
        statuses.append(response.status_code)

    hooks = client.http.event_hooks
    hooks["request"].append(_only_reads)  # whatever the client decides to do
    hooks["response"].append(seen)
    client.http.event_hooks = hooks

    responses = _responses(report)
    schemas = {
        name: cast(Json, entry["schema"])
        for name, entry in cast(dict[str, Json], report["schemas"]).items()
    }
    with client:
        for index, read in enumerate(wanted):
            if index >= limit:
                check = Check(read.operation, read.method, SKIPPED, f"over --limit {limit}")
            else:
                if index:
                    time.sleep(delay)
                statuses.clear()
                check = _try(client, read, responses.get(read.operation), schemas, statuses)
            checks.append(check)
            progress(check)
    return checks


def connect(
    source: str,
    session: Session,
    *,
    credentials: dict[str, object] | None = None,
    session_file: Path | None = None,
) -> Any:
    """A ``Client`` of the generated ``source``, with that session or signed in afresh."""
    namespace: dict[str, Any] = {"__name__": "apiharvest_client"}
    exec(compile(source, "client.py", "exec"), namespace)  # our generator's own output
    try:
        client = namespace["Client"](
            cookies=session.cookies or None,
            token=session.token,
            headers=session.headers or None,
            session_file=str(session_file) if session_file else None,
            timeout=20.0,
        )
    except namespace["SignedOut"] as exc:
        raise SessionError(str(exc)) from None
    client.api_keys.update(session.api_keys)
    if credentials is not None:
        _sign_in(client, credentials)
    return client


def acts(operation: str) -> bool:
    """A ``GET`` whose path says it changes something: ``/logout``, ``/items/delete``."""
    return _ACTS.search(operation.partition(" ")[2]) is not None


def _sign_in(client: Any, credentials: dict[str, object]) -> None:
    try:
        client.sign_in(**credentials)
    except httpx.HTTPStatusError as exc:
        response = exc.response
        raise SignInError(f"{response.status_code} {response.reason_phrase}") from None
    except httpx.HTTPError as exc:
        raise SignInError(type(exc).__name__) from None
    except (RuntimeError, LookupError) as exc:
        raise SignInError(str(exc)) from None


class _Write(Exception):
    pass


def _only_reads(request: httpx.Request) -> None:
    if request.method != "GET":
        raise _Write


def _try(
    client: Any,
    read: Read,
    schema: Json | None,
    schemas: dict[str, Json],
    statuses: list[int],
) -> Check:
    start = time.perf_counter()

    def result(outcome: str, detail: str = "") -> Check:
        status = statuses[-1] if statuses else None
        seconds = round(time.perf_counter() - start, 3)
        return Check(read.operation, read.method, outcome, detail, status, seconds)

    try:
        answer = getattr(client, read.method)()
    except _Write:
        return result(SKIPPED, "it would send a write first")
    except httpx.HTTPStatusError as exc:
        code = exc.response.status_code
        hint = " (session expired? record again)" if code in (401, 403, 419) else ""
        return result(FAILED, f"{code} {exc.response.reason_phrase}{hint}")
    except LookupError as exc:
        if isinstance(exc, RuntimeError):  # the client's SignedOut
            return result(FAILED, "answered a page, not JSON (signed out?)")
        return result(SKIPPED, "nothing to read its argument from right now")
    except httpx.HTTPError as exc:
        return result(FAILED, type(exc).__name__)
    except RuntimeError:
        return result(FAILED, "answered a page, not JSON (signed out?)")
    except Exception as exc:  # the report is the point: one broken call must not stop it
        return result(FAILED, type(exc).__name__)
    problems = drift(schema, answer, schemas) if schema is not None else []
    if problems:
        return result(CHANGED, "; ".join(problems[:_MAX_PROBLEMS]))
    return result(OK)


def _responses(report: Json) -> dict[str, Json]:
    """Schema of the JSON each endpoint answered with."""
    found: dict[str, Json] = {}
    for endpoint in cast(list[Json], report["endpoints"]):
        for response in cast(list[Json], endpoint["responses"]):
            status = cast(int, response["status"])
            mime = str(response.get("mime"))  # JSON lines are read one by one, not compared
            if 200 <= status < 300 and "schema" in response and mime.endswith("json"):
                found[f"{endpoint['method']} {endpoint['path']}"] = cast(Json, response["schema"])
                break
    return found


_KINDS: dict[type, str] = {
    dict: "object",
    list: "array",
    str: "string",
    bool: "boolean",
    int: "number",
    float: "number",
}


def drift(
    schema: Json, value: object, schemas: dict[str, Json], where: str = "", depth: int = 0
) -> list[str]:
    """How ``value`` differs from what was captured: missing fields and other types.

    Lenient on purpose: ``null``, new fields and numbers of either kind are not differences.
    """
    name = ref_name(schema)
    if name is not None:
        schema = schemas.get(name, {})
    if value is None or depth > _MAX_DEPTH:
        return []
    members = cast("list[Json] | None", schema.get("anyOf") or schema.get("oneOf"))
    if members:
        options = [m for m in members if m.get("type") != "null"]
        found = [drift(m, value, schemas, where, depth + 1) for m in options]
        return [] if not found or [] in found else found[0]
    declared = schema.get("type")
    kinds = cast(list[str], declared if isinstance(declared, list) else [declared])
    expected = {"number" if k == "integer" else k for k in kinds if k and k != "null"}
    got = _KINDS.get(type(value), "")
    if expected and got not in expected:
        return [f"{where or 'answer'}: {' or '.join(sorted(expected))} expected, got {got}"]
    problems: list[str] = []
    if isinstance(value, dict):
        fields = cast(Json, value)
        properties = cast(dict[str, Json], schema.get("properties", {}))
        for key in cast(list[str], schema.get("required", [])):
            if key not in fields:
                problems.append(f"{where}.{key} is gone" if where else f"{key} is gone")
        for key, sub in properties.items():
            if key in fields:
                path = f"{where}.{key}" if where else key
                problems += drift(sub, fields[key], schemas, path, depth + 1)
    elif isinstance(value, list):
        items = cast(Json, schema.get("items", {}))
        for item in cast(list[object], value)[:_MAX_ITEMS]:
            problems += drift(items, item, schemas, f"{where}[]", depth + 1)
    return list(dict.fromkeys(problems))
