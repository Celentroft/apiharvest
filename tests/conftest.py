"""Helpers that build HAR documents in memory."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.fake_site import Site, serve_site

_UNSET = object()


def entry(
    method: str,
    url: str,
    *,
    status: int = 200,
    response: object = _UNSET,
    response_text: str | None = None,
    response_mime: str = "application/json",
    request: object = _UNSET,
    request_mime: str = "application/json",
    headers: dict[str, str] | None = None,
) -> dict[str, object]:
    content: dict[str, object] = {"size": 0, "mimeType": response_mime}
    if response is not _UNSET:
        content["text"] = json.dumps(response)
    elif response_text is not None:
        content["text"] = response_text
    req: dict[str, object] = {
        "method": method,
        "url": url,
        "httpVersion": "HTTP/1.1",
        "headers": [{"name": k, "value": v} for k, v in (headers or {}).items()],
        "queryString": [],
        "cookies": [],
        "headersSize": -1,
        "bodySize": -1,
    }
    if request is not _UNSET:
        req["postData"] = {"mimeType": request_mime, "text": json.dumps(request)}
    return {
        "startedDateTime": "2026-12-22T00:00:00.000Z",
        "time": 1,
        "request": req,
        "response": {
            "status": status,
            "statusText": "",
            "httpVersion": "HTTP/1.1",
            "headers": [],
            "cookies": [],
            "content": content,
            "redirectURL": "",
            "headersSize": -1,
            "bodySize": -1,
        },
        "cache": {},
        "timings": {"send": 0, "wait": 1, "receive": 0},
    }


def har(*entries: dict[str, object]) -> dict[str, object]:
    return {"log": {"version": "1.2", "creator": {"name": "tests", "version": "0"},
                    "entries": list(entries)}}  # fmt: skip


def write_har(path: Path, *entries: dict[str, object]) -> Path:
    path.write_text(json.dumps(har(*entries)), encoding="utf-8")
    return path


@pytest.fixture
def site() -> Iterator[Site]:
    yield from serve_site()
