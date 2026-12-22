"""Decode payloads that are not plain JSON: NDJSON, event streams, JSONP, XML, multipart."""

from __future__ import annotations

import json
import re
from typing import cast
from xml.etree import ElementTree as ET

from apiharvest.patterns import FileData

# Anti-hijacking prefixes some APIs put in front of their JSON.
_XSSI = re.compile(r"^\s*(\)\]\}',?|for\s*\(\s*;\s*;\s*\)\s*;|while\s*\(\s*1\s*\)\s*;)\s*")
_JSONP = re.compile(r"^\s*(?:/\*.*?\*/\s*)?[A-Za-z_$][\w$.\[\]]*\s*\(\s*(.*)\)\s*;?\s*$", re.S)
_NDJSON_MIMES = ("ndjson", "jsonl", "json-seq", "json-lines", "jsonlines")
_PROTOBUF_HINTS = ("protobuf", "grpc", "msgpack", "thrift", "avro", "cbor", "flatbuffers")
_MAX_XML_DEPTH = 32
_BOUNDARY = re.compile(r'boundary="?([^";]+)"?', re.I)
_DISPOSITION_NAME = re.compile(r'\bname="((?:[^"\\]|\\.)*)"')
_DISPOSITION_FILE = re.compile(r"\bfilename\*?=")


class Decoded:
    """A decoded payload: its value and the mime type it should be modelled as."""

    __slots__ = ("jsonp", "mime", "value")

    def __init__(self, value: object, mime: str | None, *, jsonp: bool = False) -> None:
        self.value = value
        self.mime = mime
        self.jsonp = jsonp


def is_binary_api_mime(mime: str | None) -> bool:
    """Binary wire formats used by APIs (protobuf, gRPC-web, MessagePack...)."""
    return mime is not None and any(hint in mime for hint in _PROTOBUF_HINTS)


def decode(text: str | None, mime: str | None) -> Decoded | None:
    """Turn a response or request body into a value, or ``None`` when it is not data."""
    if text is None:
        return None
    stripped = _XSSI.sub("", text, count=1).strip()
    if not stripped:
        return None
    kind = mime or ""
    if "event-stream" in kind:
        events = _events(stripped)
        return Decoded(events, "text/event-stream") if events else None
    if any(hint in kind for hint in _NDJSON_MIMES):
        lines = _lines(stripped)
        return Decoded(lines, kind) if lines else None
    if _is_xml(kind):
        tree = _xml(stripped)
        return Decoded(tree, kind) if tree is not None else None
    if stripped[0] in "[{" or "json" in kind:
        try:
            value: object = json.loads(stripped)
        except (ValueError, RecursionError):  # RecursionError: absurdly deep but valid JSON
            lines = _lines(stripped)  # NDJSON served as text/plain or application/json
            return Decoded(lines, "application/x-ndjson") if len(lines) > 1 else None
        return Decoded(value, kind if "json" in kind else "application/json")
    if "javascript" in kind or kind == "text/plain":
        return _jsonp(stripped)
    return None


def _jsonp(text: str) -> Decoded | None:
    match = _JSONP.match(text)
    if match is None:
        return None
    try:
        value: object = json.loads(match.group(1).strip())
    except (ValueError, RecursionError):
        return None
    if not isinstance(value, (dict, list)):
        return None
    return Decoded(cast(object, value), "application/json", jsonp=True)


def _lines(text: str) -> list[object]:
    """One JSON object or array per line; anything else means this is not NDJSON."""
    result: list[object] = []
    for raw in text.splitlines():
        line = raw.strip().lstrip("\x1e")
        if not line:
            continue
        if line[0] not in "[{":
            return []
        try:
            result.append(json.loads(line))
        except (ValueError, RecursionError):
            return []
    return result


def _events(text: str) -> list[object]:
    """Server-sent events: one value per event, tagged with its name when it has one."""
    events: list[object] = []
    name = ""
    data: list[str] = []
    for line in [*text.splitlines(), ""]:
        if not line:
            if data:
                events.append(sse_event(name, "\n".join(data)))
            name, data = "", []
            continue
        field, _, value = line.partition(":")
        value = value.removeprefix(" ")
        if field == "event":
            name = value
        elif field == "data":
            data.append(value)
    return events


def sse_event(name: str, data: str) -> object:
    try:
        value: object = json.loads(data)
    except (ValueError, RecursionError):
        value = data
    if name and name != "message":
        return {"event": name, "data": value}
    return value


def _is_xml(mime: str) -> bool:
    if "svg" in mime or "xhtml" in mime:
        return False
    return mime in ("application/xml", "text/xml") or mime.endswith("+xml")


def _xml(text: str) -> object | None:
    if "<!DOCTYPE" in text[:2000].upper() or "<!ENTITY" in text:
        return None  # entity definitions are how XML bombs work: never expand them
    try:
        root = ET.fromstring(text)
    except (ET.ParseError, ValueError):
        return None
    return {_tag(root.tag): _element(root, 0)}


def _tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]  # drop the namespace


def _element(node: ET.Element, depth: int) -> object:
    children = list(node) if depth < _MAX_XML_DEPTH else []
    attributes = {f"@{_tag(k)}": v for k, v in node.attrib.items()}
    content = (node.text or "").strip()
    if not children and not attributes:
        return content
    result: dict[str, object] = dict(attributes)
    for child in children:
        key, value = _tag(child.tag), _element(child, depth + 1)
        if key not in result:
            result[key] = value
        elif isinstance(result[key], list):
            cast(list[object], result[key]).append(value)
        else:
            result[key] = [result[key], value]
    if content and not children:
        result["#text"] = content
    return result


def multipart(text: str, content_type: str) -> dict[str, object] | None:
    """Field names and types of a ``multipart/form-data`` body. File contents are dropped."""
    match = _BOUNDARY.search(content_type)
    boundary = match.group(1) if match else text.split("\n", 1)[0].strip().removeprefix("--")
    if not boundary:
        return None
    fields: dict[str, object] = {}
    for part in text.split("--" + boundary):
        head, separator, body = part.partition("\r\n\r\n")
        if not separator:
            head, separator, body = part.partition("\n\n")
        name = _DISPOSITION_NAME.search(head)
        if not separator or name is None:
            continue
        if _DISPOSITION_FILE.search(head):
            add_field(fields, name.group(1), FileData())
        else:
            add_field(fields, name.group(1), body.rstrip("\r\n"))
    return fields or None


def add_field(fields: dict[str, object], name: str, value: object) -> None:
    """Repeated form fields become lists."""
    previous = fields.get(name)
    if previous is None:
        fields[name] = value
    elif isinstance(previous, list):
        cast(list[object], previous).append(value)
    else:
        fields[name] = [previous, value]
