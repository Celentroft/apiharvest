"""Value classifiers shared by path templating and schema inference."""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import pairwise
from typing import cast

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


# Fields whose values name a thing: "id", "_id", "uuid", "report_id", "reportId".
_ID_FIELD = re.compile(r"^(_?id|uuid|guid)$|_(id|uuid)$|[a-z0-9](Id|ID)$")
_NAME_FIELDS = frozenset({"slug", "login", "username", "handle"})
_VERSION_WORD = re.compile(r"^v\d+$", re.IGNORECASE)
_MAX_VISITED = 20_000  # values read per document


@dataclass(frozen=True, slots=True)
class Known:
    """Values the traffic itself calls identifiers: data, even when they read like words."""

    ids: frozenset[str] = frozenset()  # held by an id field, with a digit: "rep_81"
    names: frozenset[str] = frozenset()  # slugs and user names: data only after a collection


def known_values(documents: Iterable[object]) -> Known:
    """Read the identifiers out of bodies and query strings (``{name: value}``)."""
    ids: set[str] = set()
    names: set[str] = set()
    for document in documents:
        stack: list[tuple[str, object]] = [("", document)]
        visited = 0
        while stack and visited < _MAX_VISITED:
            field, value = stack.pop()
            visited += 1
            if isinstance(value, dict):
                stack.extend((str(k), v) for k, v in cast(dict[object, object], value).items())
            elif isinstance(value, list):
                stack.extend((field, v) for v in cast(list[object], value))
            elif isinstance(value, str) and len(value) >= 2:
                if field in _NAME_FIELDS:
                    names.add(value)
                elif (
                    _ID_FIELD.search(field)
                    and _DIGIT.search(value)
                    and not _VERSION_WORD.match(value)
                ):
                    ids.add(value)
    return Known(frozenset(ids), frozenset(names))


_LONG_NUMBER = re.compile(r"\d{5,}")
_DIGITS = re.compile(r"\d+")
_KEY_SHAPE_MIN = 4  # keys sharing one digit pattern before they read as data


def data_keys(keys: list[str], ids: frozenset[str] = frozenset()) -> set[str]:
    """Object keys that are captured values rather than field names.

    A field name never reaches the output when it holds data: an id or token (``"1042"``,
    ``"item-1000000000001"``), a path or sentence (``"assets/img"``), a namespaced
    id (``"packs:promo-22"``), or one of many keys that differ only by a number
    (``"slot_1"`` ... ``"slot_12"``).
    """
    found = {k for k in keys if k in ids or _is_data_key(k)}
    shapes: dict[str, list[str]] = {}
    for key in keys:
        if _DIGITS.search(key):
            shapes.setdefault(_DIGITS.sub("#", key), []).append(key)
    for group in shapes.values():
        if len(group) >= _KEY_SHAPE_MIN:
            found.update(group)
    return found


def _is_data_key(key: str) -> bool:
    if not key or id_kind(key) is not None:
        return True
    if any(c in key for c in "/\\ \t") or _LONG_NUMBER.search(key):
        return True
    return ":" in key and _DIGIT.search(key) is not None


def _is_random_case(word: str) -> bool:
    """``aBcDeFgHiJkLmNoP`` (random) vs ``getUserProfileSettings`` (camelCase)."""
    changes = sum(a.isupper() != b.isupper() for a, b in pairwise(word))
    return changes >= len(word) / 3


class FileData(str):
    """Stands for an uploaded file in a multipart body: its content is never kept."""


def string_format(value: str) -> str | None:
    """Return the JSON Schema ``format`` a string matches, if any."""
    if isinstance(value, FileData):
        return "binary"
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
