"""Ready-to-edit client code for one endpoint: curl and Python.

Everything comes from names and inferred types: values are placeholders, never captured ones.
When a value was read from an earlier response, a GET snippet reads it the same way first.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import cast

from apiharvest.emit.chains import key_of, shapes_result
from apiharvest.emit.typesig import ref_name
from apiharvest.infer.flow import ANY, ITEM
from apiharvest.naming import snake

type Json = dict[str, object]

LANGUAGES = ("python", "curl")
_MAX_DEPTH = 5
_MAX_FIELDS = 12
_MAX_HOPS = 3  # calls made before the one being shown
_TAKEN_NAMES = frozenset({"os", "httpx", "response", "line", "json"})
_PARAM = re.compile(r"\{([^}]+)\}")
_FORMATS = {
    "email": "user@example.com",
    "date-time": "2026-01-01T00:00:00Z",
    "date": "2026-01-01",
    "time": "00:00:00",
    "uuid": "00000000-0000-0000-0000-000000000000",
    "uri": "https://example.com",
    "ipv4": "192.0.2.1",
    "ipv6": "2001:db8::1",
    "binary": "<file>",
}


def example(
    schema: object,
    schemas: Mapping[str, Json],
    *,
    every_field: bool = False,
    depth: int = 0,
    seen: frozenset[str] = frozenset(),
) -> object:
    """A placeholder value with the shape of ``schema``.

    Only required fields by default (what a request must send); ``every_field`` shows the
    whole shape.
    """

    def inner(sub: object, deeper: int = 0, opened: frozenset[str] = seen) -> object:
        return example(sub, schemas, every_field=every_field, depth=depth + deeper, seen=opened)

    if not isinstance(schema, dict):
        return None
    s = cast(Json, schema)
    name = ref_name(s)
    if name is not None:
        if name in seen or name not in schemas:
            return {}
        return inner(schemas[name], opened=seen | {name})
    if "const" in s:
        return s["const"]
    if "enum" in s:
        return cast(list[object], s["enum"])[0]
    for combinator in ("oneOf", "anyOf"):
        members = s.get(combinator)
        if isinstance(members, list):
            options = [m for m in cast(list[Json], members) if m.get("type") != "null"]
            return inner(options[0]) if options else None
    kind = s.get("type")
    if isinstance(kind, list):
        kind = next((k for k in cast(list[str], kind) if k != "null"), "null")
    if kind == "object":
        if depth >= _MAX_DEPTH:
            return {}
        properties = cast(Json, s.get("properties", {}))
        required = cast(list[str], s.get("required", []))
        keys = list(properties) if every_field else required or list(properties)
        return {k: inner(properties[k], deeper=1) for k in keys[:_MAX_FIELDS]}
    if kind == "array":
        item = inner(s.get("items"), deeper=1) if depth < _MAX_DEPTH else None
        return [] if item is None else [item]
    if kind == "string":
        return _FORMATS.get(str(s.get("format")), "string")
    return {"integer": 0, "number": 0.0, "boolean": True}.get(str(kind))


class _Request:
    """What any client needs to send this endpoint."""

    def __init__(self, endpoint: Json, report: Json) -> None:
        schemas = {
            name: cast(Json, entry["schema"])
            for name, entry in cast(dict[str, Json], report["schemas"]).items()
        }
        self.endpoint = endpoint
        self.replay = cast(dict[str, str], endpoint.get("replayHeaders") or {})
        self.method = str(endpoint["method"])
        self.protocol = str(endpoint.get("protocol", "http"))
        self.name = cast(str | None, endpoint.get("name"))
        hosts = cast(list[str], endpoint["hosts"])
        self.base = hosts[0] if hosts else "https://api.example.com"
        self.path = str(endpoint.get("route") or endpoint["path"])
        parameters = cast(list[Json], endpoint["parameters"])
        self.path_params = {
            # 1 rather than 0: ids usually start at 1
            str(p["name"]): example(p["schema"], schemas) or 1
            for p in parameters
            if p["in"] == "path"
        }
        self.query = {
            str(p["name"]): example(p["schema"], schemas)
            for p in parameters
            if p["in"] == "query" and p["required"] and not shapes_result(str(p["name"]), endpoint)
        }
        self.headers = {
            str(p["name"]): _env(str(p["name"]))
            for p in parameters
            if p["in"] == "header" and p["required"]
        }
        self.bearer = False
        self.basic = False
        self.cookies: list[str] = []
        self.key_headers: dict[str, str] = {}
        self.key_query: dict[str, str] = {}
        used = set(cast(list[str], endpoint["security"]))
        for scheme in cast(list[Json], report["auth"]):
            if scheme["id"] not in used:
                continue
            if scheme["type"] == "http":
                self.bearer = self.bearer or scheme.get("scheme") == "bearer"
                self.basic = self.basic or scheme.get("scheme") == "basic"
                continue
            name, location = str(scheme["name"]), scheme["in"]
            if location == "header":
                self.key_headers[name] = _env(name)
            elif location == "query":
                self.key_query[name] = _env(name)
            else:
                self.cookies.append(name)
        body = cast(Json | None, endpoint["requestBody"])
        self.body_mime = str(body["mime"]) if body else None
        self.body: object = example(body["schema"], schemas) if body else None
        _name_operation(self.body, self.protocol, self.name)
        responses = cast(list[Json], endpoint["responses"])
        self.streams = any(r.get("mime") == "text/event-stream" for r in responses)
        self.json_response = any("json" in str(r.get("mime", "")) for r in responses)


def _name_operation(body: object, protocol: str, name: str | None) -> None:
    """GraphQL and JSON-RPC bodies must say which operation they call."""
    if not isinstance(body, dict):
        return
    payload = cast(Json, body)
    if protocol == "graphql":
        payload["query"] = f"# paste the {name} document here"
        if "operationName" in payload:
            payload["operationName"] = name
    elif protocol == "jsonrpc":
        payload |= {"jsonrpc": "2.0", "method": name, "id": 1}


def _env(name: str) -> str:
    return re.sub(r"\W+", "_", snake(name)).strip("_").upper() or "VALUE"


def snippet(endpoint: Json, report: Json, language: str) -> str:
    request = _Request(endpoint, report)
    if language == "curl":
        return _curl(request)
    if language != "python":
        raise ValueError(f"unknown language {language!r}, expected {' or '.join(LANGUAGES)}")
    if request.protocol == "ws":
        return _python_socket(request)
    return _python(request, report)


def _curl(request: _Request) -> str:
    path = _PARAM.sub(lambda m: f"${_env(m.group(1))}", request.path)
    query = [f"{n}=${_env(n)}" for n in request.query]
    query += [f"{n}=${v}" for n, v in request.key_query.items()]
    url = request.base + path + ("?" + "&".join(query) if query else "")
    if request.protocol == "ws":
        return f'websocat "{url}"\n'
    lines = [f'curl -X {request.method} "{url}"']
    lines += [f"-H '{n}: {v}'" for n, v in request.replay.items()]
    if request.bearer:
        lines.append('-H "Authorization: Bearer $TOKEN"')
    if request.basic:
        lines.append('-u "$USERNAME:$PASSWORD"')
    lines += [f'-H "{n}: ${v}"' for n, v in (request.key_headers | request.headers).items()]
    lines += [f'-b "{n}=${_env(n)}"' for n in request.cookies]
    if request.streams:
        lines.append("--no-buffer")
    if request.body is not None and request.body_mime is not None:
        if request.body_mime.startswith("multipart/"):
            for key, value in cast(Json, request.body).items():
                if value == "<file>":
                    shown = "@file"
                else:
                    shown = value if isinstance(value, str) else json.dumps(value)
                lines.append(f"-F '{key}={shown}'")
        elif request.body_mime == "application/x-www-form-urlencoded":
            for key, value in cast(Json, request.body).items():
                lines.append(f"--data-urlencode '{key}={value}'")
        else:
            if "Content-Type" not in request.replay:
                lines.append(f'-H "Content-Type: {request.body_mime}"')
            lines.append("-d '" + json.dumps(request.body).replace("'", "'\\''") + "'")
    notes = [
        f"# {n['name']}: from {n['from']} -> {n['take']}\n"
        for n in cast(list[Json], request.endpoint["needs"])
    ]
    return "".join(notes) + " \\\n  ".join(lines) + "\n"


class _Code(str):
    """A variable name: written as is, not as a string literal."""


class _Prelude:
    """The calls that read the values the shown request needs."""

    def __init__(self, report: Json) -> None:
        self.report = report
        self.endpoints = {key_of(e): e for e in cast(list[Json], report["endpoints"])}
        self.lines: list[str] = []
        self.names = set(_TAKEN_NAMES)
        self.read: dict[tuple[object, ...], str] = {}

    def values_for(self, endpoint: Json, depth: int = 0) -> dict[tuple[str, str], str]:
        """Write what reads the inputs of ``endpoint``: ``(where, name) -> variable``."""
        result: dict[tuple[str, str], str] = {}
        for need in cast(list[Json], endpoint.get("needs") or []):
            where, name = str(need["in"]), str(need["name"])
            variable = self._read(endpoint, need, depth)
            if variable is None:
                self.lines.append(f"# {name}: from {need['from']} -> {need['take']}")
            else:
                result[where, name] = variable
        return result

    def _read(self, endpoint: Json, need: Json, depth: int) -> str | None:
        """Only reads are chained: a snippet that writes must not pick its own target."""
        producer = self.endpoints.get(str(need["operation"]))
        path = cast(list[str], need["path"])
        if (
            producer is None
            or endpoint["method"] != "GET"
            or producer["method"] != "GET"
            or need["kind"] != "json"
            or need["in"] == "bearer"
            or ANY in path
            or depth >= _MAX_HOPS
        ):
            return None
        source = (need["operation"], *path)
        if source not in self.read:
            values = self.values_for(producer, depth + 1)
            assignments, arguments = _arguments(_Request(producer, self.report), values, self)
            variable = self.name(str(need["name"]))
            steps = "".join("[0]" if p == ITEM else f"[{json.dumps(p)}]" for p in path)
            call = f"httpx.get({_join(arguments)}).json(){steps}"
            self.lines += [*assignments, f"{variable} = {call}"]
            self.read[source] = variable
        return self.read[source]

    def name(self, wanted: str) -> str:
        base = _env(wanted).lower()
        candidate, n = base, 2
        while candidate in self.names:
            candidate, n = f"{base}_{n}", n + 1
        self.names.add(candidate)
        return candidate


def _arguments(
    request: _Request, values: dict[tuple[str, str], str], prelude: _Prelude
) -> tuple[list[str], list[str]]:
    """``(placeholders to assign first, arguments of the httpx call)``."""
    assignments: list[str] = []
    names: dict[str, str] = {}
    for name, value in request.path_params.items():
        names[name] = values.get(("path", name)) or prelude.name(name)
        if ("path", name) not in values:
            assignments.append(f"{names[name]} = {_literal(value)}")
    path = _PARAM.sub(lambda m: f"{{{names.get(m.group(1), m.group(1))}}}", request.path)
    url = f'"{request.base}{path}"'
    arguments = [f"f{url}" if names else url]

    chained = {name: _Code(v) for (where, name), v in values.items() if where == "query"}
    params = [f'"{n}": {_literal(v)}' for n, v in (request.query | chained).items()]
    params += [f'"{n}": os.environ["{v}"]' for n, v in request.key_query.items()]
    if params:
        arguments.append("params={" + ", ".join(params) + "}")
    headers = [f'"{n}": {_literal(v)}' for n, v in request.replay.items()]
    read = {name: v for (where, name), v in values.items() if where == "header"}
    named = request.key_headers | request.headers
    headers += [f'"{n}": {read.get(n) or f'os.environ["{v}"]'}' for n, v in named.items()]
    if request.bearer:
        headers.insert(0, '"Authorization": f"Bearer {os.environ[\'TOKEN\']}"')
    if headers:
        arguments.append("headers={" + ", ".join(headers) + "}")
    if request.cookies:
        cookies = ", ".join(f'"{n}": os.environ["{_env(n)}"]' for n in request.cookies)
        arguments.append("cookies={" + cookies + "}")
    if request.basic:
        arguments.append('auth=(os.environ["USERNAME"], os.environ["PASSWORD"])')
    body = request.body
    if isinstance(body, dict):
        fields = {name: _Code(v) for (where, name), v in values.items() if where == "body"}
        body = cast(Json, body) | {k: v for k, v in fields.items() if k in cast(Json, body)}
    return assignments, arguments + _python_body(body, request.body_mime)


def _python(request: _Request, report: Json) -> str:
    prelude = _Prelude(report)
    values = prelude.values_for(request.endpoint)
    assignments, arguments = _arguments(request, values, prelude)
    lines: list[str] = []
    before = [*prelude.lines, *assignments]
    if before:
        lines += before if before[-1].startswith("#") else [*before, ""]
    method = request.method.lower()
    if request.streams:
        lines.append(f'with httpx.stream("{request.method}", {_join(arguments)}) as response:')
        lines += ["    for line in response.iter_lines():", "        print(line)"]
    else:
        lines.append(f"response = httpx.{method}({_join(arguments)})")
        if method in ("delete", "get", "head") and request.body is not None:
            lines[-1] = f'response = httpx.request("{request.method}", {_join(arguments)})'
        lines.append("response.raise_for_status()")
        lines.append("print(response.json())" if request.json_response else "print(response.text)")
    text = "\n".join(lines) + "\n"
    imports = "import os\n\nimport httpx\n\n" if "os.environ" in text else "import httpx\n\n"
    return imports + text


def _python_body(body: object, mime: str | None) -> list[str]:
    if body is None or mime is None:
        return []
    if mime.startswith("multipart/"):
        fields = cast(Json, body)
        data = {k: v for k, v in fields.items() if v != "<file>"}
        files = [f'"{k}": open("path/to/file", "rb")' for k, v in fields.items() if v == "<file>"]
        result = [f"data={_literal(data)}"] if data else []
        return [*result, "files={" + ", ".join(files) + "}"] if files else result
    keyword = "data" if mime == "application/x-www-form-urlencoded" else "json"
    return [f"{keyword}={_literal(body)}"]


def _python_socket(request: _Request) -> str:
    url = f'"{request.base}{request.path}"'
    lines = ["import asyncio", "import json", "", "import websockets", ""]
    for name, value in request.path_params.items():
        lines.append(f"{name} = {_literal(value)}")
    if request.path_params:
        url = "f" + url
    lines += ["", "async def main() -> None:", f"    async with websockets.connect({url}) as ws:"]
    if request.body is not None:
        lines.append(f"        await ws.send(json.dumps({_literal(request.body)}))")
    lines += ["        async for message in ws:", "            print(message)", ""]
    lines += ["", "asyncio.run(main())"]
    return "\n".join(lines) + "\n"


def _join(arguments: list[str]) -> str:
    """One line when it fits, else one argument per line."""
    flat = ", ".join(arguments)
    if len(flat) <= 72:
        return flat
    return "\n" + "".join(f"    {a},\n" for a in arguments)


def _literal(value: object) -> str:
    """A Python literal with double quotes (JSON spells ``true``/``null`` differently)."""
    if isinstance(value, _Code):
        return str(value)
    if isinstance(value, dict):
        items = cast(Json, value).items()
        return "{" + ", ".join(f"{json.dumps(k)}: {_literal(v)}" for k, v in items) + "}"
    if isinstance(value, list):
        return "[" + ", ".join(_literal(v) for v in cast(list[object], value)) + "]"
    return json.dumps(value) if isinstance(value, str) else repr(value)
