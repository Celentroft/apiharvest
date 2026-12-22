"""Find how requests authenticate, and which custom headers an API expects.

Only names and schemes are kept (``Authorization: Bearer``, header ``x-api-key``, cookie
``session``). Secret values are read to classify them and then dropped.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from apiharvest.ingest.har import Exchange
from apiharvest.patterns import id_kind

_SECRET_NAME = re.compile(
    r"(api[-_]?key|apikey|access[-_]?token|auth[-_]?token|id[-_]?token|client[-_]?secret|"
    r"^token$|^auth$|^key$|^sig$|^signature$|session[-_]?token)",
    re.IGNORECASE,
)
_SESSION_COOKIE = re.compile(r"(session|sess|sid|token|auth|jwt)", re.IGNORECASE)
_JWT = re.compile(r"^[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*$")
_IGNORED_HEADERS = re.compile(
    r"^(x-client-data|x-browser-.*|x-forwarded-.*|x-datadog-.*|x-b3-.*|x-amzn-trace-id|"
    r"x-newrelic-id|x-request-id|x-requested-with|x-real-ip|x-chrome-.*|x-goog-.*-bin)$"
)
_EXTRA_HEADERS = frozenset({"api-version", "accept-version"})
_MIME_LIST = re.compile(r"^[\w.+*-]+/[\w.+*-]+(\s*[;,]\s*[\w.+*-]+(/[\w.+*-]+|=[\w.-]+)?)*$")
_ORIGIN = re.compile(r"^https?://[\w.-]+(:\d+)?")
_CONSTANTS = frozenset({"true", "false", "1", "0", "xmlhttprequest", "fetch", "json"})
_BROWSER_ONLY = frozenset({
    "accept-encoding", "accept-language", "authorization", "cache-control", "connection",
    "content-length", "cookie", "dnt", "host", "pragma", "priority", "te",
    "upgrade-insecure-requests", "user-agent",
})  # fmt: skip


@dataclass(frozen=True, slots=True)
class AuthScheme:
    id: str  # key in components.securitySchemes
    kind: str  # "bearer" | "basic" | "apiKey"
    location: str  # "header" | "query" | "cookie"
    name: str  # header, query parameter or cookie name
    bearer_format: str | None = None

    def openapi(self) -> dict[str, object]:
        if self.kind == "bearer":
            scheme: dict[str, object] = {"type": "http", "scheme": "bearer"}
            if self.bearer_format:
                scheme["bearerFormat"] = self.bearer_format
            return scheme
        if self.kind == "basic":
            return {"type": "http", "scheme": "basic"}
        return {"type": "apiKey", "in": self.location, "name": self.name}

    @property
    def label(self) -> str:
        if self.kind in ("bearer", "basic"):
            return f"{self.kind.title()} token" if self.kind == "bearer" else "Basic auth"
        return f"API key in {self.location} '{self.name}'"


@dataclass(slots=True)
class RequestAuth:
    schemes: list[AuthScheme] = field(default_factory=list[AuthScheme])
    secret_query: set[str] = field(default_factory=set[str])  # query params that carry secrets
    header_params: list[str] = field(default_factory=list[str])  # custom, non-secret headers


def replay_headers(exchange: Exchange) -> dict[str, str]:
    """Headers a client should send back, limited to values that cannot hold data.

    Sites often answer HTML instead of JSON without ``Accept`` or ``X-Requested-With``.
    """
    result: dict[str, str] = {}
    for name, value in exchange.request_headers.items():
        replayed = _replayed(name, value, exchange.request_body is not None)
        if replayed is not None:
            result[replayed[0]] = replayed[1]
    return result


def _replayed(name: str, value: str, has_body: bool) -> tuple[str, str] | None:
    if name == "accept":
        useful = value != "*/*" and len(value) <= 200 and _MIME_LIST.match(value)
        return ("Accept", value) if useful else None
    if name == "x-requested-with":
        return ("X-Requested-With", value) if value == "XMLHttpRequest" else None
    if name == "content-type":
        plain = has_body and value.lower().startswith("text/plain")
        return ("Content-Type", "text/plain;charset=UTF-8") if plain else None
    if name in ("origin", "referer"):
        found = _ORIGIN.match(value)  # the site, never the page: paths can hold data
        if found is None:
            return None
        return (name.title(), found.group() + ("/" if name == "referer" else ""))
    if name in _BROWSER_ONLY or name.startswith(("sec-", ":")) or _SECRET_NAME.search(name):
        return None
    return (name, value) if value.lower() in _CONSTANTS else None


def analyze(exchange: Exchange) -> RequestAuth:
    result = RequestAuth()
    headers = exchange.request_headers

    authorization = headers.get("authorization", "").strip()
    if authorization:
        scheme_word, _, credential = authorization.partition(" ")
        word = scheme_word.lower()
        if word == "bearer":
            fmt = "JWT" if _JWT.match(credential.strip()) else None
            result.schemes.append(
                AuthScheme("bearerAuth", "bearer", "header", "Authorization", fmt)
            )
        elif word == "basic":
            result.schemes.append(AuthScheme("basicAuth", "basic", "header", "Authorization"))
        else:
            result.schemes.append(
                AuthScheme("authorizationHeader", "apiKey", "header", "Authorization")
            )

    for name in headers:
        if name in ("authorization", "cookie"):
            continue
        if _SECRET_NAME.search(name):
            result.schemes.append(AuthScheme(_scheme_id("header", name), "apiKey", "header", name))
        elif (name.startswith("x-") and not _IGNORED_HEADERS.match(name)) or name in _EXTRA_HEADERS:
            result.header_params.append(name)

    for name, value in exchange.query:
        if _SECRET_NAME.search(name) and (name.lower() != "key" or _looks_secret(value)):
            result.secret_query.add(name)
            result.schemes.append(AuthScheme(_scheme_id("query", name), "apiKey", "query", name))

    for cookie in _cookie_names(headers.get("cookie", "")):
        if _SESSION_COOKIE.search(cookie):
            result.schemes.append(
                AuthScheme(_scheme_id("cookie", cookie), "apiKey", "cookie", cookie)
            )
    return result


def _looks_secret(value: str) -> bool:
    return len(value) >= 16 or id_kind(value) is not None


def _cookie_names(cookie_header: str) -> list[str]:
    names: list[str] = []
    for part in cookie_header.split(";"):
        name = part.split("=", 1)[0].strip()
        if name:
            names.append(name)
    return names


def _scheme_id(location: str, name: str) -> str:
    words = re.split(r"[^A-Za-z0-9]+", name)
    camel = "".join(w[:1].upper() + w[1:].lower() for w in words if w)
    return f"{location}{camel}"
