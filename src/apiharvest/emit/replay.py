"""One captured call as a command that sends it again, exactly as it was: secrets included."""

from __future__ import annotations

import json
import shlex
from typing import cast
from urllib.parse import urlencode

from apiharvest.ingest.har import Exchange

# Worked out again by whatever sends the request.
_COMPUTED = frozenset({"host", "content-length", "connection", "accept-encoding"})


def _headers(exchange: Exchange) -> dict[str, str]:
    return {
        name: value
        for name, value in exchange.request_headers.items()
        if name not in _COMPUTED and not name.startswith(":")
    }


def _body(exchange: Exchange) -> str | None:
    if exchange.request_text is not None:
        return exchange.request_text
    if exchange.request_body is None:
        return None
    value = exchange.request_body.value  # the capture kept the fields, not the text
    if "form-urlencoded" in (exchange.request_mime or "") and isinstance(value, dict):
        return urlencode(cast(dict[str, object], value), doseq=True)
    return json.dumps(value, ensure_ascii=False)


def curl(exchange: Exchange) -> str:
    """For bash, zsh or Git Bash."""
    body = _body(exchange)
    parts = [f"curl {shlex.quote(exchange.url)}"]
    if exchange.method != ("GET" if body is None else "POST"):
        parts.append(f"-X {exchange.method}")
    parts += [f"-H {shlex.quote(f'{name}: {value}')}" for name, value in _headers(exchange).items()]
    if body is not None:
        parts.append(f"--data-raw {shlex.quote(body)}")
    return " \\\n  ".join(parts)


def python(exchange: Exchange) -> str:
    body = _body(exchange)
    lines = ["import httpx", "", "response = httpx.request(", f"    {exchange.method!r},"]
    lines.append(f"    {exchange.url!r},")
    headers = _headers(exchange)
    if headers:
        lines.append("    headers={")
        lines += [f"        {name!r}: {value!r}," for name, value in headers.items()]
        lines.append("    },")
    if body is not None:
        lines.append(f"    content={body!r}.encode(),")
    lines += [")", "print(response.status_code)", "print(response.text)"]
    return "\n".join(lines) + "\n"
