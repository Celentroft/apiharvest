"""Keep the API calls of a capture and drop the noise (assets, preflights, failed requests)."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from fnmatch import fnmatchcase
from typing import cast

from apiharvest.ingest.formats import is_binary_api_mime
from apiharvest.ingest.har import Exchange

# OPTIONS is a CORS preflight in browser captures; anything else is not valid in OpenAPI.
API_METHODS = frozenset({"GET", "PUT", "POST", "DELETE", "PATCH", "HEAD", "TRACE"})

STATIC_EXTENSIONS = (
    ".js", ".mjs", ".css", ".map", ".html", ".htm",
    ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".avif", ".ico",
    ".woff", ".woff2", ".ttf", ".otf", ".eot",
    ".mp3", ".mp4", ".webm", ".m3u8", ".ts", ".wasm", ".wav", ".ogg", ".flac", ".aac", ".m4a",
    ".mov", ".pdf", ".zip", ".bmp", ".tif", ".tiff", ".webmanifest",
)  # fmt: skip


_NOT_API_TYPES = frozenset({
    "document", "stylesheet", "script", "font", "manifest", "media", "texttrack",
    "preflight", "csp_violation_report",
    "ping",  # navigator.sendBeacon: analytics and RUM, not part of the API
})  # fmt: skip
_JSONP_PARAMS = frozenset({"callback", "jsonp", "jsoncallback", "cb"})
_DEV_SOCKET = re.compile(r"(_next/webpack-hmr|sockjs-node|__vite|/__webpack|livereload)")
_NOT_API_MIMES = ("application/speculationrules", "text/css", "text/javascript")
_FORM_MIMES = ("application/x-www-form-urlencoded", "multipart/")
_PASSWORD_FIELD = re.compile(r"passw|passcode|^pwd$|^pass$|\[(pwd|pass)\]", re.IGNORECASE)


def is_api_call(exchange: Exchange) -> bool:
    if exchange.protocol == "ws":
        # Dev-server reload sockets carry nothing about the product's API.
        return bool(exchange.messages) and not _DEV_SOCKET.search(exchange.path)
    if exchange.protocol == "jsonp":
        return exchange.method in API_METHODS and any(
            name.lower() in _JSONP_PARAMS for name, _ in exchange.query
        )
    if exchange.method not in API_METHODS or exchange.status == 0:
        return False
    if _is_sign_in(exchange):
        return True
    if exchange.resource_type in _NOT_API_TYPES:
        return False
    if exchange.path.lower().endswith(STATIC_EXTENSIONS):
        return False
    mime = exchange.response_mime or ""
    if mime.startswith(_NOT_API_MIMES):
        return False
    if _looks_like_fetch(exchange) and exchange.status < 400 and is_binary_api_mime(mime):
        return True  # protobuf, gRPC-web, MessagePack: the body is not text, the call is real
    if (
        exchange.resource_type in ("xhr", "fetch")
        and mime.startswith("text/html")
        and 200 <= exchange.status < 300
    ):
        return True  # HTML fragment loaded by a script: /pull/10/partials/links
    if (
        exchange.response_body is not None
        or exchange.request_body is not None
        or exchange.status == 204
    ):
        return True
    # Bodyless answers to fetch/XHR calls: 304 revalidations, JSON bodies the browser did not
    # keep. Media streams and protobuf blobs fetched by players stay out.
    return (
        _looks_like_fetch(exchange)
        and exchange.status < 400
        and (exchange.status in (204, 304) or not mime or "json" in mime)
    )


def _is_sign_in(exchange: Exchange) -> bool:
    """A classic HTML sign-in: a form post that answers a page, which a client still needs."""
    fields: object = exchange.request_body.value if exchange.request_body else None
    return (
        exchange.method == "POST"
        and 200 <= exchange.status < 400
        and (exchange.request_mime or "").startswith(_FORM_MIMES)
        and isinstance(fields, dict)
        and any(_PASSWORD_FIELD.search(name) for name in cast(dict[str, object], fields))
    )


def _looks_like_fetch(exchange: Exchange) -> bool:
    if exchange.resource_type in ("xhr", "fetch"):
        return True
    return "json" in exchange.request_headers.get("accept", "")


# Hosts that only receive analytics, error reports or session replays. Kept conservative:
# words like "stats" or "events" are real APIs too often (stats.nba.com).
_TELEMETRY_LABEL = re.compile(r"^(collector|telemetry|analytics|rum|beacons?|pixel)(-[a-z0-9]+)?$")
_TELEMETRY_DOMAINS = (
    "google-analytics.com", "googletagmanager.com", "doubleclick.net", "googlesyndication.com",
    "segment.io", "segment.com", "mixpanel.com", "amplitude.com", "hotjar.com", "hotjar.io",
    "sentry.io", "datadoghq.com", "datadoghq.eu", "clarity.ms", "facebook.net", "nr-data.net",
    "newrelic.com", "posthog.com", "fullstory.com", "heapanalytics.com", "bugsnag.com",
    "logrocket.io", "cloudflareinsights.com", "plausible.io", "appsflyer.com", "adjust.com",
)  # fmt: skip


def is_telemetry_host(host: str) -> bool:
    host = host.lower()
    if any(host == d or host.endswith("." + d) for d in _TELEMETRY_DOMAINS):
        return True
    labels = host.split(".")
    return len(labels) > 2 and _TELEMETRY_LABEL.match(labels[0]) is not None


def host_matches(host: str, patterns: Iterable[str]) -> bool:
    """``patterns`` accept shell wildcards: ``*.example.com``."""
    return any(fnmatchcase(host, pattern.lower()) for pattern in patterns)


def select(exchanges: Iterable[Exchange], hosts: Sequence[str] = ()) -> list[Exchange]:
    return [e for e in exchanges if is_api_call(e) and (not hosts or host_matches(e.host, hosts))]


def _domain(host: str) -> str:
    return ".".join(host.split(".")[-2:])


def _first_segment(path: str) -> str:
    return next((s for s in path.split("/") if s), "")


def _under_api_roots(exchanges: Sequence[Exchange], api: Sequence[Exchange]) -> list[Exchange]:
    """Non-JSON calls that live under an API prefix: image redirects, file downloads, streams.

    A prefix counts as an API root when JSON calls of the same host use it at least twice
    (``/api/art/<hash>/250`` answering 302 next to ``/api/market`` answering JSON).
    """
    roots = Counter((e.host, _first_segment(e.path)) for e in api)
    kept = {id(e) for e in api}
    extra: list[Exchange] = []
    for e in exchanges:
        if (
            id(e) in kept
            or roots[(e.host, _first_segment(e.path))] < 2
            or not _first_segment(e.path)
        ):
            continue
        if e.protocol == "ws" or e.method not in API_METHODS:
            continue
        if e.path.lower().endswith(STATIC_EXTENSIONS):
            continue
        if e.resource_type == "document" or (
            200 <= e.status < 300 and (e.response_mime or "").startswith("text/html")
        ):
            continue
        if e.status == 0 and e.resource_type not in ("fetch", "xhr", "eventsource"):
            continue  # status 0 is a pending stream only for script-initiated calls
        extra.append(e)
    return extra


@dataclass(frozen=True, slots=True)
class Selection:
    exchanges: list[Exchange]
    hosts: list[str]  # hosts kept, most API calls first
    others: list[str]  # hosts with API calls that were left out
    api_per_host: Counter[str]


def choose(
    exchanges: Sequence[Exchange], hosts: Sequence[str] = (), all_hosts: bool = False
) -> Selection:
    """Pick the API calls to model.

    ``hosts`` given: keep those. ``all_hosts``: keep every host. Otherwise keep the host with
    the most API calls, so analytics and CDN calls don't pollute the spec.
    """
    api = select(exchanges)
    api += _under_api_roots(exchanges, api)
    if not hosts:
        # Analytics beacons look like API calls when the capture has no resource types
        # (Firefox, Charles, mitmproxy exports). Name such a host with --host to keep it.
        product = [e for e in api if not is_telemetry_host(e.host)]
        api = product or api
    per_host = Counter(e.host for e in api)
    ranked = [host for host, _ in per_host.most_common()]
    if hosts:
        kept = [h for h in ranked if host_matches(h, hosts)]
    elif all_hosts:
        kept = ranked
    else:
        kept = ranked[:1]
    if kept and not hosts and not all_hosts:
        # Sockets usually live on a sibling (ws.shop.com next to api.shop.com): keep them.
        domain = _domain(kept[0])
        siblings = {e.host for e in api if e.protocol == "ws" and _domain(e.host) == domain}
        kept += [h for h in ranked if h in siblings and h not in kept]
    kept_set = set(kept)
    return Selection(
        exchanges=[e for e in api if e.host in kept_set],
        hosts=kept,
        others=[h for h in ranked if h not in kept_set],
        api_per_host=per_host,
    )
