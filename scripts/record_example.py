"""Record examples/jsonplaceholder.har from the public JSONPlaceholder API.

Run: uv run python scripts/record_example.py
Adds a few typical browser-noise entries so the capture looks like a DevTools export.
"""

from __future__ import annotations

import json
import time
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

BASE = "https://jsonplaceholder.typicode.com"
OUT = Path(__file__).resolve().parent.parent / "examples" / "jsonplaceholder.har"

CALLS: list[tuple[str, str, object]] = [
    ("GET", "/posts?_limit=5", None),
    ("GET", "/posts/1", None),
    ("GET", "/posts/2", None),
    ("GET", "/posts/1/comments", None),
    ("GET", "/comments?postId=2", None),
    ("GET", "/users", None),
    ("GET", "/users/1", None),
    ("GET", "/users/3", None),
    ("GET", "/users/1/todos", None),
    ("GET", "/todos?userId=2&completed=false", None),
    ("GET", "/albums/1/photos?_limit=3", None),
    ("POST", "/posts", {"title": "hello", "body": "first post", "userId": 1}),
    ("PUT", "/posts/1", {"id": 1, "title": "edited", "body": "new body", "userId": 1}),
    ("PATCH", "/posts/1", {"title": "patched"}),
    ("DELETE", "/posts/1", None),
]

NOISE = [
    ("GET", "https://jsonplaceholder.typicode.com/main.js", "text/javascript", "console.log(1)"),
    ("GET", "https://jsonplaceholder.typicode.com/style.css", "text/css", "body{}"),
    ("GET", "https://fonts.example-cdn.test/inter.woff2", "font/woff2", ""),
]


def har_entry(method: str, url: str, status: int, req_body: str | None, res_mime: str,
              res_text: str, elapsed_ms: float) -> dict[str, object]:  # fmt: skip
    request: dict[str, object] = {
        "method": method,
        "url": url,
        "httpVersion": "HTTP/1.1",
        "headers": [{"name": "Accept", "value": "application/json"}],
        "queryString": [],
        "cookies": [],
        "headersSize": -1,
        "bodySize": len(req_body or ""),
    }
    if req_body is not None:
        request["postData"] = {"mimeType": "application/json; charset=UTF-8", "text": req_body}
    return {
        "startedDateTime": datetime.now(UTC).isoformat(timespec="milliseconds"),
        "time": round(elapsed_ms, 1),
        "request": request,
        "response": {
            "status": status,
            "statusText": "",
            "httpVersion": "HTTP/1.1",
            "headers": [{"name": "Content-Type", "value": res_mime}],
            "cookies": [],
            "content": {"size": len(res_text), "mimeType": res_mime, "text": res_text},
            "redirectURL": "",
            "headersSize": -1,
            "bodySize": len(res_text),
        },
        "cache": {},
        "timings": {"send": 0, "wait": round(elapsed_ms, 1), "receive": 0},
    }


def main() -> None:
    entries: list[dict[str, object]] = []
    for method, path, body in CALLS:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(BASE + path, data=data, method=method)
        req.add_header("Accept", "application/json")
        req.add_header("User-Agent", "apiharvest-example-recorder")
        if data is not None:
            req.add_header("Content-Type", "application/json; charset=UTF-8")
        start = time.perf_counter()
        with urllib.request.urlopen(req, timeout=20) as res:
            text = res.read().decode("utf-8")
            mime = res.headers.get("Content-Type", "application/json")
            entries.append(har_entry(method, BASE + path, res.status,
                                     data.decode() if data else None, mime, text,
                                     (time.perf_counter() - start) * 1000))  # fmt: skip
    for method, url, mime, text in NOISE:
        entries.append(har_entry(method, url, 200, None, mime, text, 5))
    document = {
        "log": {
            "version": "1.2",
            "creator": {"name": "apiharvest example recorder", "version": "1"},
            "entries": entries,
        }
    }
    OUT.write_text(json.dumps(document, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"wrote {len(entries)} entries to {OUT}")


if __name__ == "__main__":
    main()
