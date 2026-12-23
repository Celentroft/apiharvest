"""Generate a typed Python client that runs: one method per endpoint, chains wired.

The client holds no captured value. An id is read from the endpoint that gave it in the
capture, a token from the page or the response that handed it out.
"""

from __future__ import annotations

import ast
import json
import keyword
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import cast
from urllib.parse import urlsplit

from apiharvest import __version__
from apiharvest.emit.chains import shapes_result
from apiharvest.emit.sdk_runtime import ONE_TIME, RESUMES, RUNTIME, SESSION
from apiharvest.emit.signin import code_field, second_step_field, sign_in_rank
from apiharvest.emit.typesig import ref_name
from apiharvest.infer.flow import ANY, ITEM
from apiharvest.infer.paging import NESTED_CONTAINERS
from apiharvest.ingest.filter import PASSWORD_FIELD
from apiharvest.naming import snake

type Json = dict[str, object]

_RESERVED_TYPES = frozenset({
    "Any", "Callable", "Client", "Concatenate", "Iterator", "Literal", "NotRequired", "ParamSpec",
    "SignedOut", "TypeVar", "TypedDict", "functools", "httpx", "os", "quote", "re",
})  # fmt: skip
_RESERVED_METHODS = frozenset({"close", "http", "token", "api_keys", "sign_in"})
# The first line of a method's docstring: what it calls.
_TITLE = re.compile(r"^(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS) /")
# Names a method body already uses; the second set belongs to the page iterators.
_RESERVED_ARGS = frozenset({"self", "cls", "payload", "inner", "result", "json"})
_ITERATOR_LOCALS = frozenset({"items", "max_pages", "position", "previous", "result"})
_PLACEHOLDER = re.compile(r"\{([^}]+)\}")
_ITEM_FIELDS = ("data", "items", "results", "records", "nodes", "edges", "hits", "list")
_CURSOR_FIELDS = (
    "next_cursor", "next_page_token", "end_cursor", "after_cursor", "next_token",
    "continuation_token", "continuation", "cursor", "next",
)  # fmt: skip
_JSON_MIMES = ("json", "x-ndjson", "jsonlines")
_CREDENTIAL = re.compile(r"token|csrf|xsrf|nonce|secret|signature|auth|session|api_?key", re.I)
_WIDTH = 96


def to_sdk(report: Json, names: dict[str, str] | None = None) -> str:
    """The source of the client module. ``names``: those of ``kept_names()``, to keep."""
    return _Generator(report, names).module()


def kept_names(source: str) -> dict[str, str]:
    """The method names of a client written earlier, by what each calls ("GET /users").

    Code that uses that client keeps working when it is generated again, renames made by hand
    included. Raises ``SyntaxError`` when the file cannot be read.
    """
    found: dict[str, str] = {}
    for node in ast.parse(source).body:
        if not isinstance(node, ast.ClassDef) or node.name != "Client":
            continue
        for method in node.body:
            if not isinstance(method, ast.FunctionDef) or method.name.startswith("_"):
                continue
            title = (ast.get_docstring(method) or "").partition("\n")[0].strip()
            if _TITLE.match(title):
                found[title] = method.name
    return found


@dataclass(frozen=True, slots=True)
class Read:
    """A ``GET`` of the generated client, and whether it can be called with no argument."""

    operation: str  # "GET /users/{user_id}"
    path: str
    method: str  # name in the client
    alone: bool
    streams: bool


def client_and_reads(report: Json) -> tuple[str, list[Read]]:
    """The client's source, with the reads ``verify`` may try."""
    generator = _Generator(report)
    return generator.module(), generator.reads()


@dataclass(frozen=True, slots=True)
class SignInField:
    """One argument of the client's ``sign_in()``."""

    name: str
    secret: bool  # the password
    required: bool  # the caller has to give it


@dataclass(frozen=True, slots=True)
class SignIn:
    operation: str  # "POST /api/login"
    fields: list[SignInField]
    one_time: tuple[str, str] | None = None  # sign_in()'s arguments for a one-time code


@dataclass(frozen=True, slots=True)
class Tool:
    """A method of the client, described for an AI agent."""

    name: str
    operation: str  # "GET /users/{user_id}"
    description: str
    schema: Json  # JSON Schema of the arguments
    writes: bool


def tools_of(report: Json) -> list[Tool]:
    """The client's methods as agent tools: everything but signing in and streams."""
    return _Generator(report).tools()


def sign_in_of(report: Json) -> SignIn | None:
    """How the generated client signs in, when the capture shows it."""
    generator = _Generator(report)
    key = generator.signing_in
    if key is None:
        return None
    first, second = generator.sign_in_arguments()
    fields = [
        SignInField(a.name, bool(PASSWORD_FIELD.search(a.wire)), a.required and default is None)
        for a, default in [*first, *second]
    ]
    return SignIn(key, fields, generator.one_time_names())


@dataclass(slots=True)
class _Argument:
    name: str  # Python name
    wire: str  # name on the wire
    where: str  # "path" | "query" | "header" | "body"
    kind: str  # type annotation
    required: bool
    need: Json | None = None  # filled by the client when omitted
    hint: Json | None = None  # where to find it, left to the caller
    mirror: str | None = None  # argument holding the same value

    @property
    def optional(self) -> bool:
        return self.need is not None or self.mirror is not None or not self.required

    @property
    def signature(self) -> str:
        if self.optional:
            optional = self.kind if self.kind.endswith("None") else f"{self.kind} | None"
            return f"{self.name}: {'Any' if self.kind == 'Any' else optional} = None"
        return f"{self.name}: {self.kind}"


class _Generator:
    def __init__(self, report: Json, names: dict[str, str] | None = None) -> None:
        self.report = report
        self.endpoints = cast(list[Json], report["endpoints"])
        summary = cast(Json, report["summary"])
        hosts = cast(list[str], summary["hosts"])
        self.base = next((h for h in hosts if h.startswith("http")), "https://api.example.com")
        self.schemas = {
            name: cast(Json, entry["schema"])
            for name, entry in cast(dict[str, Json], report["schemas"]).items()
        }
        taken = set[str]()
        self.types = {name: _unique(_class_name(name), taken) for name in self.schemas}
        self.methods = self._method_names(names or {})
        self.used_names = set(self.methods.values())
        self.by_key = {f"{e['method']} {e['path']}": e for e in self.endpoints}
        self._auto: dict[str, bool] = {}
        self.documents: list[str] = []
        self.second_step: str | None = None
        self.code_wire: str | None = None
        self.signing_in = self._find_sign_in()
        self.second_step, self.code_wire = self._find_one_time()

    def _method_names(self, kept: dict[str, str]) -> dict[str, str]:
        """The names the caller's code already uses come first, new ones fill in around them."""
        titles = {f"{e['method']} {e['path']}": _title(e) for e in self.endpoints}
        # A parameter the new capture names differently is still the same route.
        shapes: dict[str, list[str]] = {}
        for title, name in kept.items():
            if title not in titles.values():
                shapes.setdefault(_shape_of(title), []).append(name)
        names: dict[str, str] = {}
        used = set(_RESERVED_METHODS)
        for key, title in titles.items():
            alike = shapes.get(_shape_of(title), [])
            name = kept.get(title) or (alike[0] if len(alike) == 1 else None)
            if name and name.isidentifier() and not keyword.iskeyword(name) and name not in used:
                names[key] = name
                used.add(name)
        for endpoint in self.endpoints:
            key = f"{endpoint['method']} {endpoint['path']}"
            if key not in names:
                names[key] = _unique(_identifier(str(endpoint["operationId"])), used)
        return names

    # -- module --------------------------------------------------------------------------

    def module(self) -> str:
        methods: list[str] = []
        skipped: list[str] = []
        for endpoint in self.endpoints:
            if endpoint.get("protocol") == "ws":
                skipped.append(str(endpoint["route"]))
                continue
            method = self._method(endpoint)
            key = f"{endpoint['method']} {endpoint['path']}"
            streams = _mime(endpoint) == "text/event-stream"
            if self.signing_in and key not in (self.signing_in, self.second_step) and not streams:
                method = ["    @_resumes", *method]
            methods += ["", *method]
            iterator = self._iterator(endpoint)
            if iterator:
                methods += ["", *iterator]
        types = self._types()
        runtime = RUNTIME.strip("\n")
        before: list[str] = []
        if self.signing_in:
            methods = ["", *self._sign_in_method(), *methods]
            # SignedOut and the other helpers stay at the end, the session methods in the class.
            inside, outside = runtime.split("\n\n\nclass SignedOut", 1)
            runtime = f"{inside}\n\n{SESSION.strip(chr(10))}\n\n\nclass SignedOut{outside}"
            before = ["", "", RESUMES.strip("\n")]
            if self.code_wire:
                runtime = f"{runtime}\n\n\n{ONE_TIME.strip(chr(10))}"
        body = "\n".join([*types, *before, "", "", *self._client(methods)])
        used = body + runtime
        extra = [n for n in ("Callable", "Iterator") if re.search(rf"\b{n}\b", used)]
        names = (
            "Any",
            "Concatenate",
            "Literal",
            "NotRequired",
            "ParamSpec",
            "TypeVar",
            "TypedDict",
        )
        typing = [name for name in names if re.search(rf"\b{name}\b", used)]
        head = self._docstring(skipped)
        modules = ["json", "os", "re"]
        if self.signing_in:
            modules.append("functools")
        if self.code_wire:
            modules += ["base64", "hashlib", "hmac", "struct", "time"]
        modules.sort()
        head += ["", "from __future__ import annotations", ""]
        head += [f"import {module}" for module in modules]
        if extra:
            head.append(f"from collections.abc import {', '.join(extra)}")
        head += [f"from typing import {', '.join(typing)}", "from urllib.parse import quote"]
        head += ["", "import httpx", "", f"BASE_URL = {_literal(self.base)}"]
        head.append('USER_AGENT = "apiharvest-client"')
        trusted = _literal(self._trusted_hosts())
        head.append(f"AUTH_HOSTS = frozenset[str]({trusted})  # other hosts given credentials")
        for document in self.documents:
            head += ["", document]
        source = "\n".join([*head, body, "", runtime, ""])
        return source + self._main()

    def reads(self) -> list[Read]:
        result: list[Read] = []
        for endpoint in self.endpoints:
            if endpoint["method"] != "GET" or endpoint.get("protocol") == "ws":
                continue
            key = f"{endpoint['method']} {endpoint['path']}"
            streams = _mime(endpoint) == "text/event-stream"
            alone = self._callable_alone(key)
            path = str(endpoint["path"])
            result.append(Read(key, path, self.methods[key], alone, streams))
        return result

    def tools(self) -> list[Tool]:
        found: list[Tool] = []
        for endpoint in self.endpoints:
            key = f"{endpoint['method']} {endpoint['path']}"
            streams = _mime(endpoint) == "text/event-stream"
            signing = key in (self.signing_in, self.second_step)
            if endpoint.get("protocol") == "ws" or streams or signing:
                continue
            properties: Json = {}
            required: list[str] = []
            notes: list[str] = []
            for argument in self._arguments(endpoint):
                properties[argument.name] = self._argument_schema(endpoint, argument)
                if not argument.optional:
                    required.append(argument.name)
                if argument.need is not None:
                    origin = self._origin_text(argument.need)
                    notes.append(f"{argument.name} is read from {origin} when omitted.")
                elif argument.hint is not None:
                    notes.append(f"{argument.name}: see {self._origin_text(argument.hint)}.")
            title = f"{endpoint['summary']}: {endpoint['method']} {endpoint['route']}"
            schema: Json = {"type": "object", "properties": properties, "required": required}
            description = " ".join([f"{title}.", *notes])
            writes = not _is_read(endpoint)
            found.append(Tool(self.methods[key], key, description, schema, writes))
        return found

    def _argument_schema(self, endpoint: Json, argument: _Argument) -> object:
        if argument.where == "body":
            body = cast(Json, endpoint["requestBody"])
            if not argument.wire:
                return self._inline(body["schema"], frozenset())
            if argument.wire == "query" and endpoint.get("protocol") == "graphql":
                return {"type": "string"}
            properties = cast(Json, self._resolve(body["schema"]).get("properties", {}))
            return self._inline(properties.get(argument.wire, {}), frozenset())
        for parameter in cast(list[Json], endpoint["parameters"]):
            if parameter["in"] == argument.where and parameter["name"] == argument.wire:
                return self._inline(parameter["schema"], frozenset())
        return {"type": "string"}

    def _inline(self, schema: object, seen: frozenset[str]) -> object:
        """``schema`` with its references written out; a type inside itself becomes ``{}``."""
        if isinstance(schema, list):
            return [self._inline(item, seen) for item in cast(list[object], schema)]
        if not isinstance(schema, dict):
            return schema
        s = cast(Json, schema)
        name = ref_name(s)
        if name is not None:
            if name in seen or len(seen) > 5:
                return {}
            return self._inline(self.schemas.get(name, {}), seen | {name})
        return {key: self._inline(value, seen) for key, value in s.items()}

    def _trusted_hosts(self) -> list[str]:
        """Hosts other than the site that the capture sent credentials to."""
        ours = urlsplit(self.base).hostname
        hosts = {
            urlsplit(host).hostname
            for endpoint in self.endpoints
            if endpoint["security"]
            for host in cast(list[str], endpoint["hosts"])[:1]
        }
        return sorted(h for h in hosts if h and h != ours)

    def _docstring(self, skipped: list[str]) -> list[str]:
        lines = [
            f'"""Python client for {_clean(str(self.report["title"]))}.',
            "",
            f"Generated by apiharvest {__version__} from a browser capture. It only knows what",
            "was observed: read it before relying on it, and respect the site's terms.",
            "",
            "Needs Python 3.11+ and httpx (pip install httpx).",
        ]
        if skipped:
            lines += ["", f"WebSocket channels are not generated: {_clean(', '.join(skipped))}."]
        return [*lines, '"""']

    def _main(self) -> str:
        """``python client.py`` calls one safe endpoint that needs no argument."""
        ready = [
            e
            for e in self.endpoints
            if self._callable_alone(f"{e['method']} {e['path']}") and _returns_data(e)
        ]
        if not ready:
            return ""

        def interest(endpoint: Json) -> tuple[bool, bool, int]:
            # A chain fed by a listing shows the point and is the least likely to come back empty.
            needs = cast(list[Json], endpoint["needs"])
            listed = [
                n for n in needs if self.methods.get(str(n["operation"]), "").startswith("list_")
            ]
            chained = any(n["in"] == "path" for n in listed)
            return chained, not needs, -len(str(endpoint["path"]))

        best = max(ready, key=interest)
        name = self.methods[f"{best['method']} {best['path']}"]
        return (
            '\n\nif __name__ == "__main__":\n'
            "    with Client() as client:\n"
            f"        result = client.{name}()\n"
            "        print(json.dumps(result, indent=2, ensure_ascii=False)[:2000])\n"
        )

    # -- types ---------------------------------------------------------------------------

    def _types(self) -> list[str]:
        lines: list[str] = []
        for name, schema in self.schemas.items():
            alias = self.types[name]
            properties = cast(Json, schema.get("properties", {}))
            required = set(cast(list[str], schema.get("required", [])))
            fields = {
                key: self._type(sub) if key in required else f"NotRequired[{self._type(sub)}]"
                for key, sub in properties.items()
            }
            if all(k.isidentifier() and not keyword.iskeyword(k) for k in fields):
                lines += ["", "", f"class {alias}(TypedDict):"]
                lines += [f"    {k}: {v}" for k, v in fields.items()] or ["    pass"]
            else:  # "@type", "content-type"... are not attribute names
                lines += ["", "", f"{alias} = TypedDict(", f'    "{alias}",', "    {"]
                lines += [f"        {_literal(k)}: {_literal(v)}," for k, v in fields.items()]
                lines += ["    },", ")"]
        return lines

    def _type(self, schema: object) -> str:
        if not isinstance(schema, dict):
            return "Any"
        s = cast(Json, schema)
        name = ref_name(s)
        if name is not None:
            return self.types.get(name, "Any")
        if "enum" in s:
            values = ", ".join(_literal(v) for v in cast(list[object], s["enum"]))
            return f"Literal[{values}]"
        if "const" in s:
            return f"Literal[{_literal(s['const'])}]"
        for combinator in ("oneOf", "anyOf"):
            members = s.get(combinator)
            if isinstance(members, list):
                return _union(self._type(m) for m in cast(list[object], members))
        kind = s.get("type")
        if isinstance(kind, list):
            return _union(self._type({**s, "type": k}) for k in cast(list[str], kind))
        if kind == "string":
            return "bytes" if s.get("format") == "binary" else "str"
        if kind == "array":
            return f"list[{self._type(s.get('items'))}]"
        if kind == "object":
            extra = s.get("additionalProperties")
            return f"dict[str, {self._type(extra)}]" if extra else "dict[str, Any]"
        simple = {"integer": "int", "number": "float", "boolean": "bool", "null": "None"}
        return simple.get(str(kind), "Any")

    # -- client --------------------------------------------------------------------------

    def _client(self, methods: list[str]) -> list[str]:
        auth = cast(list[Json], self.report["auth"])
        keys = [s for s in auth if s["type"] == "apiKey" and s.get("in") in ("header", "query")]
        basic = any(s.get("scheme") == "basic" for s in auth)
        lines = [
            "class Client:",
            '    """``token=``, ``cookies=`` or a ``session_file=`` for a signed-in session."""'
            if not self.signing_in
            else '    """``sign_in()`` once: the client signs back in by itself afterwards."""',
            "",
            "    def __init__(",
            "        self,",
            "        base_url: str = BASE_URL,",
            "        *,",
            "        token: str | None = None,",
        ]
        if basic:
            lines.append("        auth: tuple[str, str] | None = None,")
        taken = {"self", "base_url", "token", "auth", "headers", "cookies", "timeout"}
        taken.add("session_file")
        names = {str(s["name"]): _unique(_identifier(str(s["name"])), taken) for s in keys}
        lines += [f"        {python}: str | None = None," for python in names.values()]
        lines += [
            "        headers: dict[str, str] | None = None,",
            "        cookies: dict[str, str] | None = None,",
            "        session_file: str | None = None,",
            "        timeout: float = 30.0,",
            "    ) -> None:",
            "        self.http = httpx.Client(",
            "            base_url=base_url,",
            '            headers={"User-Agent": USER_AGENT, **(headers or {})},',
            "            cookies=cookies,",
            "            timeout=timeout,",
            "            follow_redirects=True,",
            "            event_hooks={",
            '                "request": [self._guard],',
            '                "response": [self._take_over_cookies],',
            "            },",
        ]
        if basic:
            lines.append("            auth=auth,")
        lines += [
            "        )",
            "        self.token = token",
            "        self.api_keys: dict[str, tuple[str, str]] = {}",
        ]
        for scheme in keys:
            wire, place = str(scheme["name"]), str(scheme["in"])
            python = names[wire]
            lines += [
                f"        if {python} is not None:",
                f"            self.api_keys[{_literal(wire)}] = ({_literal(place)}, {python})",
            ]
        lines += [
            "        self._seen: dict[str, Any] = {}  # latest result of each method",
            "        self._received: dict[str, str] = {}  # latest response headers",
            "        self._pages: dict[str, httpx.Response] = {}",
            "        self._session_file: str | None = None",
            "        self._saved: dict[str, Any] = {}  # what the session file holds",
            "        self._entering = False",
        ]
        if self.signing_in:
            lines += [
                "        self._sign_in: Callable[[], object] | None = None  # set by sign_in()",
                "        self._gave_up = False",
                "        if session_file is not None:",
                "            self._open(session_file)",
            ]
        else:
            lines += [
                "        if session_file is not None and not self._open(session_file):",
                '            host = f"{self.http.base_url.host} in {session_file}"',
                '            raise SignedOut(f"no session for {host}: run `apiharvest login`")',
            ]
        return [*lines, *methods]

    # -- signing in ----------------------------------------------------------------------

    def _find_sign_in(self) -> str | None:
        best: tuple[int, str] | None = None
        for endpoint in self.endpoints:
            body = cast(Json | None, endpoint["requestBody"])
            if body is None or endpoint.get("protocol") != "http":
                continue
            key = f"{endpoint['method']} {endpoint['path']}"
            fields = cast(Json, self._resolve(body["schema"]).get("properties", {}))
            rank = sign_in_rank(
                str(endpoint["method"]),
                str(endpoint["path"]),
                fields,
                gives_token=bool(self._token_sources(key)),
            )
            if rank and (best is None or rank > best[0]):
                best = rank, key
        return best[1] if best else None

    def _find_one_time(self) -> tuple[str | None, str | None]:
        """``(second request, code field)``: the code may also be part of the first one."""
        if self.signing_in is None:
            return None, None
        first = self.by_key[self.signing_in]
        found = code_field(str(first["path"]), self._body_fields(first))
        if found:
            return None, found
        for endpoint in self.endpoints:
            if endpoint.get("protocol") != "http" or endpoint is first:
                continue
            method, path = str(endpoint["method"]), str(endpoint["path"])
            found = second_step_field(method, path, self._body_fields(endpoint))
            if found:
                return f"{method} {path}", found
        return None, None

    def _body_fields(self, endpoint: Json) -> Json:
        body = cast(Json | None, endpoint["requestBody"])
        if body is None:
            return {}
        return cast(Json, self._resolve(body["schema"]).get("properties", {}))

    def sign_in_arguments(
        self,
    ) -> tuple[list[tuple[_Argument, str | None]], list[tuple[_Argument, str | None]]]:
        """What ``sign_in()`` asks for, for each request, with the default of fixed values."""

        def asked(key: str | None) -> list[tuple[_Argument, str | None]]:
            result: list[tuple[_Argument, str | None]] = []
            for argument in self._arguments(self.by_key[key]) if key else []:
                if argument.need is not None or argument.mirror is not None:
                    continue  # the method reads it by itself (a CSRF token...)
                if argument.where == "body" and argument.wire == self.code_wire:
                    continue  # computed or asked for when signing in
                only = re.fullmatch(r'Literal\[("[^"\\]*")\]', argument.kind)
                result.append((argument, only.group(1) if only else None))
            return result

        first = asked(self.signing_in)
        names = {argument.name for argument, _ in first}
        second = [(a, d) for a, d in asked(self.second_step) if a.required and a.name not in names]
        return first, second

    def one_time_names(self) -> tuple[str, str] | None:
        if not self.code_wire:
            return None
        first, second = self.sign_in_arguments()
        taken = {argument.name for argument, _ in [*first, *second]}
        return _unique("totp_secret", taken), _unique("code", taken)

    def _sign_in_method(self) -> list[str]:
        name = self.methods[str(self.signing_in)]
        first, second = self.sign_in_arguments()
        parts = ["self", "*"]
        for argument, default in [*first, *second]:
            parts.append(f"{argument.signature} = {default}" if default else argument.signature)
        one_time = self.one_time_names()
        if one_time:
            secret, code = one_time
            parts += [f"{secret}: str | None = None", f"{code}: Callable[[], str] | None = None"]
        keep = "session_file"
        while any(argument.name == keep for argument, _ in [*first, *second]):
            keep += "_"
        parts.append(f"{keep}: str | None = None")

        def call(key: str, asked: list[tuple[_Argument, str | None]]) -> str:
            passed = [f"{a.name}={a.name}" for a, _ in asked]
            for argument in self._arguments(self.by_key[key]):
                if one_time and argument.where == "body" and argument.wire == self.code_wire:
                    passed.append(f"{argument.name}=_one_time({one_time[0]}, {one_time[1]})")
            return f"self.{self.methods[key]}({', '.join(passed)})"

        if self.second_step:
            signing = [
                "",
                "        def steps() -> object:",
                f"            {call(str(self.signing_in), first)}",
                f"            return {call(self.second_step, second)}",
                "",
                "        self._sign_in = steps",
            ]
        else:
            signing = [f"        self._sign_in = lambda: {call(str(self.signing_in), first)}"]
        return [
            "    def sign_in(",
            *(f"        {part}," for part in parts),
            "    ) -> None:",
            '        """Sign in now, and again by itself whenever the session runs out.',
            "",
            f"        With ``{keep}=``, the session is kept in that file for the next runs.",
            f"        Calls {name}().",
            '        """',
            *signing,
            f"        self._resume({keep})",
        ]

    # -- methods -------------------------------------------------------------------------

    def _arguments(self, endpoint: Json) -> list[_Argument]:
        needs = cast(list[Json], endpoint["needs"])
        by_target = {(str(n["in"]), str(n["name"])): n for n in needs}
        used = set(_RESERVED_ARGS)
        arguments: list[_Argument] = []

        def add(wire: str, where: str, kind: str, required: bool, need: Json | None) -> None:
            name = _unique(_identifier(wire), used)
            arguments.append(_Argument(name, wire, where, kind, required, need))

        parameters = cast(list[Json], endpoint["parameters"])
        route = str(endpoint["route"])
        for wire in _PLACEHOLDER.findall(route):
            schema = next(
                (p["schema"] for p in parameters if p["in"] == "path" and p["name"] == wire), None
            )
            kind = self._type(schema) if schema else "str"
            add(wire, "path", kind, True, by_target.get(("path", wire)))
        secret = {str(s["name"]) for s in cast(list[Json], self.report["auth"]) if "name" in s}
        for p in parameters:
            wire, where = str(p["name"]), str(p["in"])
            if where == "path" or (where == "header" and wire in secret):
                continue
            need = by_target.get((where, wire))
            add(wire, where, self._type(p["schema"]), bool(p["required"]), need)
        known = {a.wire for a in arguments if a.where == "header"}
        for need in needs:
            if need["in"] == "header" and need["name"] not in known and need["name"] not in secret:
                add(str(need["name"]), "header", "str", True, need)
        arguments += self._body_arguments(endpoint, by_target, used)
        second = f"{endpoint['method']} {endpoint['path']}" == self.second_step
        _limit_chains(endpoint, arguments, self.signing_in if second else None)
        return arguments

    def _body_arguments(
        self, endpoint: Json, needs: dict[tuple[str, str], Json], used: set[str]
    ) -> list[_Argument]:
        body = cast(Json | None, endpoint["requestBody"])
        if body is None:
            return []
        protocol = endpoint.get("protocol")
        schema = self._resolve(body["schema"])
        properties = cast(Json, schema.get("properties", {}))
        required = set(cast(list[str], schema.get("required", [])))
        if protocol == "graphql":
            graphql = cast(Json, endpoint["graphql"] or {})
            wanted = [] if graphql.get("document") or graphql.get("persisted") else ["query"]
            wanted += ["variables"] if "variables" in properties else []
        elif protocol == "jsonrpc":
            wanted = ["params"] if "params" in properties else []
        else:
            wanted = list(properties)
        if not wanted and not properties and protocol == "http":
            need = needs.get(("body", ""))
            return [_Argument("body", "", "body", self._type(body["schema"]), True, need)]
        result: list[_Argument] = []
        for wire in wanted:
            name = _unique(_identifier(wire), used)
            kind = "Any" if wire == "params" else self._type(properties.get(wire, {}))
            if wire == "query" and protocol == "graphql":
                kind = "str"
            is_required = wire in required and not (protocol == "graphql" and wire == "variables")
            result.append(
                _Argument(name, wire, "body", kind, is_required, needs.get(("body", wire)))
            )
        return result

    def _method(self, endpoint: Json) -> list[str]:
        key = f"{endpoint['method']} {endpoint['path']}"
        name = self.methods[key]
        arguments = self._arguments(endpoint)
        streams = _mime(endpoint) == "text/event-stream"
        returns, kind = self._returns(endpoint)
        signature = self._signature(name, arguments, "Iterator[str]" if streams else returns)
        lines = [*signature, *self._doc(endpoint, arguments)]
        lines += self._resolve_needs(endpoint, arguments)
        named = kind == "json" and not streams
        call, setup = self._call(
            endpoint,
            arguments,
            lead=[_literal(name)] if named else [],
            trail=["redirects=False"] if kind == "location" and not streams else [],
        )
        lines += setup
        if streams:
            lines.append(f"        yield from self._stream({call})")
            return lines
        result = {
            "json": f"self._json({call})",
            "text": f"self._send({call}).text",
            "bytes": f"self._send({call}).content",
            "lines": f"_lines(self._send({call}).text)",
            "location": f'self._send({call}).headers.get("location", "")',
            "none": f"self._send({call})",
        }[kind]
        tokens = self._token_sources(key)
        if kind == "none":
            lines.append(f"        {result}")
        elif tokens and kind == "json":
            lines.append(f"        result = {result}")
            for path in tokens:
                lines.append(f"        self.token = _dig(result, {path}) or self.token")
            lines.append("        return result")
        else:
            lines.append(f"        return {result}")
        return lines

    def _signature(self, name: str, arguments: list[_Argument], returns: str) -> list[str]:
        positional = [a for a in arguments if a.where == "path"]
        keywords = [a for a in arguments if a.where != "path"]
        defaults = [a.optional for a in positional]
        if defaults != sorted(defaults):  # a required one after an optional one
            positional, keywords = [], arguments
        parts = ["self", *(a.signature for a in positional)]
        if keywords:
            parts += ["*", *(a.signature for a in keywords)]
        line = f"    def {name}({', '.join(parts)}) -> {returns}:"
        if len(line) <= _WIDTH:
            return [line]
        return [
            f"    def {name}(",
            *(f"        {_wrap_union(p)}," for p in parts),
            f"    ) -> {returns}:",
        ]

    def _doc(self, endpoint: Json, arguments: list[_Argument]) -> list[str]:
        title = _title(endpoint)
        notes: list[str] = []
        for argument in arguments:
            if argument.need is not None:
                notes.append(
                    f"{argument.name}: read from {self._origin_text(argument.need)} when omitted."
                )
            elif argument.hint is not None:
                notes.append(f"{argument.name}: see {self._origin_text(argument.hint)}.")
            elif argument.mirror is not None:
                notes.append(f"{argument.name}: same as {argument.mirror} when omitted.")
        named = {(a.where, a.wire) for a in arguments}
        for need in cast(list[Json], endpoint["needs"]):
            target = (str(need["in"]), str(need["name"]))
            if need["in"] == "bearer":
                notes.append(self._token_note(need))
            elif target not in named:
                notes.append(f"{need['name']} comes from {self._origin_text(need)}.")
        if not notes:
            return [f'        """{_clean(title)}"""']
        return [
            f'        """{_clean(title)}',
            "",
            *(f"        {_clean(n)}" for n in notes),
            '        """',
        ]

    def _token_note(self, need: Json) -> str:
        producer = self.methods.get(str(need["operation"]))
        if producer and need["kind"] == "json":
            if self._callable_alone(str(need["operation"])):
                return f"token: read from {producer}() when the client has none."
            return f"token: {producer}() gets one and the client keeps it, or pass token=."
        return f"token: found on {need['from']} ({need['take']}), pass token=."

    def _origin_text(self, need: Json) -> str:
        producer = self.methods.get(str(need["operation"]))
        if producer and need["kind"] == "json":
            return f"{producer}() {need['take']}"
        return f"{need['from']} ({need['take']})"

    def _resolve_needs(self, endpoint: Json, arguments: list[_Argument]) -> list[str]:
        lines: list[str] = []
        order = {"path": 0, "query": 1, "body": 2, "header": 3}
        for argument in sorted(arguments, key=lambda a: order[a.where]):
            if argument.need is not None:
                value = self._reader(argument.need, argument.name, arguments)
                if argument.need["kind"] != "json" and argument.kind in ("int", "float"):
                    value = f"{argument.kind}({value})"  # pages and headers give text
            elif argument.mirror is not None:
                value = argument.mirror
            else:
                continue
            lines += [
                f"        if {argument.name} is None:",
                f"            {argument.name} = {value}",
            ]
        for need in cast(list[Json], endpoint["needs"]):
            if need["in"] != "bearer" or need["kind"] != "json":
                continue
            if self._callable_alone(str(need["operation"])):
                value = self._reader(need, "token", arguments)
                lines += ["        if self.token is None:", f"            self.token = {value}"]
        return lines

    def _reader(self, need: Json, wanted: str, arguments: list[_Argument]) -> str:
        """The expression that reads the value ``need`` describes."""
        kind, path = str(need["kind"]), cast(list[str], need["path"])
        operation = str(need["operation"]) if need["operation"] else None
        producer = self.methods.get(operation) if operation else None
        if kind == "cookie":
            return f"self._cookie({_literal(path[-1])})"
        if producer and kind in ("json", "header"):
            alone = self._callable_alone(str(operation))
            keys = _path(path) if kind == "json" else _literal(path[-1])
            reader = "_from" if kind == "json" else "_header"
            flag = "" if alone else ", call=False"
            return f"self.{reader}({_literal(producer)}, {keys}, {_literal(wanted)}{flag})"
        source = str(need["from"]).split(" ", 1)[-1]
        parts = urlsplit(source) if "://" in source else None
        route = parts.path if parts else source
        if parts and f"{parts.scheme}://{parts.netloc}" != self.base:
            route = f"{parts.scheme}://{parts.netloc}{route}"
        have = {a.wire: a.name for a in arguments if a.where == "path"}
        if all(wire in have for wire in _PLACEHOLDER.findall(route)):
            page = _template(route, have)
        else:  # the site's home page carries the same tokens more often than not
            page = '"/"'
        return f"self._page({page}, {_literal(kind)}, {_literal(path[-1])})"

    def _token_sources(self, key: str) -> list[str]:
        """Paths of the token this endpoint hands out to others (a login, a refresh)."""
        found: list[str] = []
        for endpoint in self.endpoints:
            for need in cast(list[Json], endpoint["needs"]):
                if need["in"] == "bearer" and need["operation"] == key and need["kind"] == "json":
                    path = _path(cast(list[str], need["path"]))
                    if path not in found:
                        found.append(path)
        return found

    def _callable_alone(self, key: str) -> bool:
        """Safe to call without arguments: a GET whose required inputs can all be resolved."""
        if key not in self._auto:
            self._auto[key] = False  # breaks cycles
            endpoint = self.by_key.get(key)
            if endpoint is not None and endpoint["method"] == "GET":
                self._auto[key] = all(
                    not a.required or self._resolvable(a) for a in self._arguments(endpoint)
                )
        return self._auto[key]

    def _resolvable(self, argument: _Argument) -> bool:
        need = argument.need
        if need is None:
            return False
        if need["operation"] and need["kind"] in ("json", "header"):
            return self._callable_alone(str(need["operation"]))
        route = str(need["from"])
        return need["kind"] in ("meta", "input") or "{" not in route

    def _call(
        self, endpoint: Json, arguments: list[_Argument], *, lead: list[str], trail: list[str]
    ) -> tuple[str, list[str]]:
        """The arguments of ``_send`` (after ``lead``) and the lines that build them."""
        setup: list[str] = []
        route = str(endpoint["route"])
        hosts = cast(list[str], endpoint["hosts"])
        if hosts and hosts[0] != self.base:
            route = hosts[0] + route
        names = {a.wire: a.name for a in arguments if a.where == "path"}
        call = [*lead, _literal(str(endpoint["method"])), _template(route, names)]

        query = [a for a in arguments if a.where == "query"]
        if query:
            inline = ", ".join(f"{_literal(a.wire)}: {a.name}" for a in query)
            call.append("params={" + inline + "}")

        headers = dict(cast(dict[str, str], endpoint["replayHeaders"]))
        sent = [f"{_literal(k)}: {_literal(v)}" for k, v in headers.items()]
        sent += [f"{_literal(a.wire)}: {a.name}" for a in arguments if a.where == "header"]
        if sent:
            call.append("headers={" + ", ".join(sent) + "}")

        body = cast(Json | None, endpoint["requestBody"])
        if body is not None:
            setup, keyword_argument = self._payload(endpoint, arguments, str(body["mime"]))
            call += keyword_argument
        call += trail
        text = ", ".join(call)
        if len(text) > _WIDTH - 36:
            text = "\n" + "".join(f"            {_wrap(part)},\n" for part in call) + "        "
        return text, setup

    def _payload(
        self, endpoint: Json, arguments: list[_Argument], mime: str
    ) -> tuple[list[str], list[str]]:
        fields = [a for a in arguments if a.where == "body"]
        protocol = endpoint.get("protocol")
        if len(fields) == 1 and fields[0].wire == "" and protocol == "http":
            return [], ["json=body"]
        files = [a for a in fields if a.kind.startswith("bytes")]
        plain = [a for a in fields if a not in files]
        constants = self._constants(endpoint)
        always = [f"{_literal(k)}: {v}" for k, v in constants]
        always += [f"{_literal(a.wire)}: {a.name}" for a in plain if a.required]
        lines = ["        payload: dict[str, Any] = {" + ", ".join(always) + "}"]
        if len(lines[0]) > _WIDTH:
            lines = ["        payload: dict[str, Any] = {", *(f"            {p}," for p in always)]
            lines.append("        }")
        for argument in plain:
            if not argument.required:
                lines += [
                    f"        if {argument.name} is not None:",
                    f"            payload[{_literal(argument.wire)}] = {argument.name}",
                ]
        lines += self._nested(endpoint, arguments)
        if mime.startswith("multipart/"):
            listed = ", ".join(f"{_literal(a.wire)}: {a.name}" for a in files)
            extra = [f"files=_present({{{listed}}})"] if files else []
            return lines, ["data=payload", *extra]
        if mime == "application/x-www-form-urlencoded":
            return lines, ["data=payload"]
        if "Content-Type" in cast(dict[str, str], endpoint["replayHeaders"]):
            return lines, ["content=json.dumps(payload)"]
        return lines, ["json=payload"]

    def _constants(self, endpoint: Json) -> list[tuple[str, str]]:
        """Body fields fixed by the protocol: they name the operation."""
        protocol, name = endpoint.get("protocol"), str(endpoint.get("name"))
        if protocol == "jsonrpc":
            return [("jsonrpc", '"2.0"'), ("id", "1"), ("method", _literal(name))]
        if protocol != "graphql":
            return []
        graphql = cast(Json, endpoint["graphql"] or {})
        body = cast(Json, endpoint["requestBody"])
        properties = cast(Json, self._resolve(body["schema"]).get("properties", {}))
        result: list[tuple[str, str]] = []
        document = graphql.get("document")
        if isinstance(document, str):
            constant = f"QUERY_{snake(self.methods[f'POST {endpoint["path"]}']).upper()}"
            text = _encodable(document).replace("\x00", "")
            escaped = text.replace("\\", "\\\\").replace('"""', '\\"\\"\\"')
            # The last line break is escaped away: a quote ending the query stays inside.
            self.documents.append(f'{constant} = """\\\n{escaped}\\\n"""')
            result.append(("query", constant))
        elif graphql.get("persisted"):
            query = {"persistedQuery": {"version": 1, "sha256Hash": graphql["persisted"]}}
            result.append(("extensions", _literal(query)))
        if "operationName" in properties:
            result.append(("operationName", _literal(name)))
        return result

    def _nested(self, endpoint: Json, arguments: list[_Argument]) -> list[str]:
        """Chains into nested body objects (GraphQL variables...)."""
        lines: list[str] = []
        if not _is_read(endpoint):
            return lines
        roots = {a.wire for a in arguments if a.where == "body"}
        for need in cast(list[Json], endpoint["needs"]):
            parts = str(need["name"]).split(".")
            if need["in"] != "body" or len(parts) != 2 or ITEM in parts or ANY in parts:
                continue
            root, leaf = parts
            operation = str(need["operation"])
            if root not in roots or not self._callable_alone(operation):
                continue
            value = self._reader(need, leaf, arguments)
            lines += [
                f"        inner = payload.setdefault({_literal(root)}, {{}})",
                f"        if {_literal(leaf)} not in inner:",
                f"            inner[{_literal(leaf)}] = {value}",
            ]
        return lines

    def _returns(self, endpoint: Json) -> tuple[str, str]:
        """``(annotation, how to read the response)``."""
        for response in cast(list[Json], endpoint["responses"]):
            status = cast(int, response["status"])
            if not 200 <= status < 300 or "schema" not in response:
                continue
            mime = str(response.get("mime", ""))
            schema = cast(Json, response["schema"])
            if "ndjson" in mime or "jsonl" in mime:
                return "list[Any]", "lines"
            if any(m in mime for m in _JSON_MIMES):
                return self._type(schema), "json"
            if schema.get("format") == "binary":
                return "bytes", "bytes"
            return "str", "text"
        if any(r.get("redirect") for r in cast(list[Json], endpoint["responses"])):
            return "str", "location"
        return "None", "none"

    def _resolve(self, schema: object) -> Json:
        if not isinstance(schema, dict):
            return {}
        s = cast(Json, schema)
        name = ref_name(s)
        return self.schemas.get(name, {}) if name else s

    # -- pagination ----------------------------------------------------------------------

    def _iterator(self, endpoint: Json) -> list[str]:
        """``iter_x()``: every item, following the pagination that was observed."""
        pagination = cast(Json | None, endpoint["pagination"])
        if not pagination or endpoint["method"] != "GET" or _mime(endpoint) is None:
            return []
        style = str(pagination["style"])
        parameters = cast(list[str], pagination.get("parameters", []))
        response = next((r for r in cast(list[Json], endpoint["responses"]) if "schema" in r), None)
        if response is None or self._returns(endpoint)[1] != "json":
            return []
        schema = self._resolve(response["schema"])
        items = _items_field(schema)
        if items is None:
            return []
        arguments = self._arguments(endpoint)
        cursor = next((a for a in arguments if parameters and a.wire == parameters[0]), None)
        if cursor is None or style not in ("page", "offset", "cursor", "response"):
            return []
        pointer = None
        if style in ("cursor", "response"):
            pointer = _cursor_path(schema)
            if pointer is None:
                return []
        properties = cast(Json, schema.get("properties", {}))
        listing = properties.get(items[0]) if items else response["schema"]
        element = _element(self._type(listing))
        key = f"{endpoint['method']} {endpoint['path']}"
        name = self.methods[key]
        if any(a.name in _ITERATOR_LOCALS for a in arguments if a is not cursor):
            return []
        iterator = f"iter_{re.sub(r'^(list|get)_', '', name)}"
        if iterator in self.used_names:
            iterator = f"iter_{name}"
        self.used_names.add(iterator)
        others = [a for a in arguments if a is not cursor]
        parts = ["self", "*", *(a.signature for a in others), "max_pages: int = 100"]
        passed = "".join(f"{a.name}={a.name}, " for a in others)
        access = f"result{_subscript(items)}" if items else "result"
        line = f"    def {iterator}({', '.join(parts)}) -> Iterator[{element}]:"
        if len(line) <= _WIDTH:
            lines = [line]
        else:
            lines = [f"    def {iterator}(", *(f"        {p}," for p in parts)]
            lines.append(f"    ) -> Iterator[{element}]:")
        lines += [
            f'        """Every item of {name}(), one page after the other."""',
        ]
        start = {"page": "1", "offset": "0"}.get(style, "None")
        lines += [f"        position = {start}", "        previous = None"]
        lines += [
            "        for _ in range(max_pages):",
            f"            result = self.{name}({passed}{cursor.name}=position)",
            f"            items = {access}",
            "            if not items or items == previous:",
            "                return",
            "            yield from items",
            "            previous = items",
        ]
        if style == "page":
            lines.append("            position += 1")
        elif style == "offset":
            lines.append("            position += len(items)")
        else:
            lines += [
                f"            position = _dig(result, {_path(pointer or [])})",
                "            if not position:",
                "                return",
            ]
        return lines


def _limit_chains(endpoint: Json, arguments: list[_Argument], sign_in: str | None) -> None:
    """Decide which inputs the client may fill by itself.

    A call that writes never picks its own target: ``delete_post()`` must not delete whatever
    comes first in a list. Credentials (CSRF tokens, nonces) are filled in all calls.
    """
    paths = {
        _source_of(a.need): a for a in arguments if a.where == "path" and a.need is not None
    }  # fmt: skip
    for argument in arguments:
        if argument.where == "query" and (
            argument.kind == "bool" or shapes_result(argument.wire, endpoint)
        ):
            argument.required = False
        need = argument.need
        if need is None:
            continue
        if sign_in and need["operation"] == sign_in:
            continue  # what the password answered goes into the next step of signing in
        twin = paths.get(_source_of(need)) if argument.where in ("body", "query") else None
        if twin is not None and snake(argument.wire) in ("id", snake(twin.wire)):
            argument.mirror, argument.need = twin.name, None
        elif (
            not argument.required
            or not (_is_read(endpoint) or _is_credential(argument, need))
            or (_page_unknown(need) and not _is_credential(argument, need))
        ):
            argument.hint, argument.need = need, None


def _source_of(need: Json) -> tuple[object, ...]:
    return (need["from"], need["kind"], *cast(list[str], need["path"]))


def _is_read(endpoint: Json) -> bool:
    if endpoint["method"] == "GET":
        return True
    graphql = cast(Json, endpoint.get("graphql") or {})
    document = graphql.get("document")
    return isinstance(document, str) and document.lstrip().startswith(("query", "{"))


def _page_unknown(need: Json) -> bool:
    """Read from a page like ``/shops/{shop_id}``: another page would give another value."""
    return need["kind"] in ("meta", "input") and "{" in str(need["from"])


def _is_credential(argument: _Argument, need: Json) -> bool:
    if argument.where == "header" or need["kind"] == "cookie":
        return True
    field = cast(list[str], need["path"])[-1]
    return bool(_CREDENTIAL.search(argument.wire) or _CREDENTIAL.search(field))


def _items_field(schema: Json) -> list[str] | None:
    """Where the list is in a page: ``[]`` for a bare array, ``["data"]``..."""
    if schema.get("type") == "array":
        return []
    properties = cast(Json, schema.get("properties", {}))
    arrays = [
        k
        for k, v in properties.items()
        if isinstance(v, dict) and cast(Json, v).get("type") == "array"
    ]
    for name in _ITEM_FIELDS:
        if name in arrays:
            return [name]
    return arrays[:1] or None


def _cursor_path(schema: Json) -> list[str] | None:
    """Where the next cursor is: a top-level field, or one inside ``meta``, ``paging``..."""
    properties = cast(Json, schema.get("properties", {}))
    containers: list[tuple[list[str], Json]] = [([], properties)]
    for name, sub in properties.items():
        if name.lower() in NESTED_CONTAINERS and isinstance(sub, dict):
            inner = cast(Json, sub).get("properties")
            if isinstance(inner, dict):
                containers.append(([name], cast(Json, inner)))
    for wanted in _CURSOR_FIELDS:
        for prefix, fields in containers:
            for name in fields:
                if snake(name) == wanted:
                    return [*prefix, name]
    return None


def _element(annotation: str) -> str:
    if annotation.startswith("list[") and annotation.endswith("]"):
        return annotation[5:-1]
    return "Any"


def _returns_data(endpoint: Json) -> bool:
    mime = _mime(endpoint)
    return mime is not None and "json" in mime


def _mime(endpoint: Json) -> str | None:
    for response in cast(list[Json], endpoint["responses"]):
        if 200 <= cast(int, response["status"]) < 300 and "mime" in response:
            return str(response["mime"])
    return None


def _wrap_union(parameter: str) -> str:
    """``body: A | B | C`` over several lines when it does not fit."""
    name, separator, annotation = parameter.partition(": ")
    annotation, equals, default = annotation.partition(" = ")
    if len(parameter) <= _WIDTH - 8 or not separator or " | " not in annotation:
        return parameter
    if "[" in annotation:  # splitting inside brackets would read worse
        return parameter
    members = annotation.split(" | ")
    body = "".join(f"            {'| ' if i else ''}{m}\n" for i, m in enumerate(members))
    return f"{name}: (\n{body}        ){equals}{default}"


def _wrap(argument: str) -> str:
    """``headers={...}`` with one entry per line when it does not fit."""
    name, separator, entries = argument.partition("={")
    if len(argument) <= _WIDTH - 12 or not separator or not name.isidentifier():
        return argument
    split = re.split(r', (?="[^"]*": )', entries.removesuffix("}"))
    body = "".join(f"                {entry},\n" for entry in split)
    return f"{name}={{\n{body}            }}"


def _template(route: str, names: dict[str, str]) -> str:
    """A URL literal, with ``{wire}`` placeholders replaced by quoted arguments.

    The route comes from the capture: everything else in it, braces included, stays text.
    """
    pieces = _PLACEHOLDER.split(route)  # text, wire, text, wire, ..., text
    if not any(wire in names for wire in pieces[1::2]):
        return _literal(route)
    parts: list[str] = []
    for index, piece in enumerate(pieces):
        if index % 2 and piece in names:
            parts.append(f"{{_segment({names[piece]})}}")
        else:
            text = f"{{{piece}}}" if index % 2 else piece
            parts.append(_literal(text)[1:-1].replace("{", "{{").replace("}", "}}"))
    return f'f"{"".join(parts)}"'


def _path(parts: list[str]) -> str:
    """``["data", "[]", "id"]`` as a Python list: ``["data", 0, "id"]``."""
    items = ["0" if p == ITEM else "None" if p == ANY else _literal(p) for p in parts]
    return "[" + ", ".join(items) + "]"


def _subscript(parts: list[str]) -> str:
    return "".join(f"[{_literal(p)}]" for p in parts)


def _union(kinds: Iterable[str]) -> str:
    unique = list(dict.fromkeys(kinds))
    if "Any" in unique:
        return "Any"
    if "float" in unique and "int" in unique:
        unique.remove("int")
    unique.sort(key=lambda k: k == "None")
    return " | ".join(unique) or "Any"


def _class_name(name: str) -> str:
    """A schema name as a Python class: ``/2fa`` gives ``2faResponse``, which is not one."""
    if name in _RESERVED_TYPES:
        return f"{name}Model"
    return name if name.isidentifier() and not keyword.iskeyword(name) else f"Model{name}"


def _identifier(name: str) -> str:
    text = re.sub(r"\W+", "_", snake(name)).strip("_") or "value"
    if text[0].isdigit():
        text = f"p_{text}"
    return f"{text}_" if keyword.iskeyword(text) else text


def _unique(name: str, used: set[str]) -> str:
    candidate, n = name, 2
    while candidate in used:
        candidate, n = f"{name}_{n}", n + 1
    used.add(candidate)
    return candidate


def _literal(value: object) -> str:
    """A Python literal with double quotes."""
    if isinstance(value, str):
        return json.dumps(_encodable(value), ensure_ascii=False)
    if isinstance(value, dict):
        items = cast(Json, value).items()
        return "{" + ", ".join(f"{_literal(k)}: {_literal(v)}" for k, v in items) + "}"
    if isinstance(value, list):
        return "[" + ", ".join(_literal(v) for v in cast(list[object], value)) + "]"
    return repr(value)


def _encodable(text: str) -> str:
    """Without the lone surrogates JSON allows and a source file cannot hold."""
    return text.encode("utf-8", "replace").decode("utf-8")


def _title(endpoint: Json) -> str:
    title = f"{endpoint['method']} {endpoint['route']}"
    if endpoint.get("name"):
        title += f"  ({endpoint['name']})"
    return _clean(title).strip()


def _shape_of(title: str) -> str:
    """``title`` with its parameter names left out."""
    return re.sub(r"\{[^{}]*\}", "{}", title)


def _clean(text: str) -> str:
    """Safe inside a docstring: no quote, backslash or control character."""
    printable = "".join(c if c.isprintable() or c == "\n" else " " for c in text)
    return printable.replace("\\", "/").replace('"', "'")
