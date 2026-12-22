"""Value classifiers shared by path templating and schema inference."""

from __future__ import annotations

import ipaddress
import re
from itertools import pairwise

_INT = re.compile(r"^\d+$")
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE)
_HEX = re.compile(r"^[0-9a-f]{8,}$", re.IGNORECASE)
_PREFIXED = re.compile(r"^[a-z]{2,10}_[A-Za-z0-9]{6,}$")  # Stripe-style: cus_N1x8a2Bc
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TOKEN = re.compile(r"^[A-Za-z0-9_-]{16,}$")
_SECRET = re.compile(r"^[A-Za-z0-9._~+/=%-]{20,}$")  # base64, url-encoded, dotted tokens
_JWT = re.compile(r"^[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*$")
_LETTERS = re.compile(r"^[A-Za-z]{16,}$")
_DIGIT = re.compile(r"\d")
_ALPHA = re.compile(r"[A-Za-z]")

_DATE_TIME = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?$"
)
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")
_URI = re.compile(r"^https?://\S+$")
_TIME = re.compile(r"^\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?$")
_IPV4 = re.compile(r"^((25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}(25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)$")


def id_kind(segment: str) -> str | None:
    """Return the kind of identifier ``segment`` looks like, or ``None`` for a plain word.

    Anything classified here is treated as a captured value: it becomes a path parameter
    or a map key and never appears literally in the output.
    """
    if _INT.match(segment):
        return "integer"
    if _UUID.match(segment):
        return "uuid"
    if _DATE.match(segment):
        return "date"
    if _EMAIL.match(segment):
        return "email"
    if _JWT.match(segment):
        return "jwt"
    if _LETTERS.match(segment) and _is_random_case(segment):
        return "token"
    if _DIGIT.search(segment) is None or _ALPHA.search(segment) is None:
        return None
    if _HEX.match(segment):
        return "hex"
    if _PREFIXED.match(segment):
        return "prefixed"
    if _TOKEN.match(segment) or _SECRET.match(segment):
        return "token"
    return None


def _is_random_case(word: str) -> bool:
    """``aBcDeFgHiJkLmNoP`` (random) vs ``getUserProfileSettings`` (camelCase)."""
    changes = sum(a.isupper() != b.isupper() for a, b in pairwise(word))
    return changes >= len(word) / 3


def string_format(value: str) -> str | None:
    """Return the JSON Schema ``format`` a string matches, if any."""
    if _DATE_TIME.match(value):
        return "date-time"
    if _DATE.match(value):
        return "date"
    if _UUID.match(value):
        return "uuid"
    if _EMAIL.match(value):
        return "email"
    if _URI.match(value):
        return "uri"
    if _TIME.match(value):
        return "time"
    if _IPV4.match(value):
        return "ipv4"
    if ":" in value and _is_ipv6(value):
        return "ipv6"
    return None


def _is_ipv6(value: str) -> bool:
    try:
        ipaddress.IPv6Address(value)
    except ValueError:
        return False
    return True
