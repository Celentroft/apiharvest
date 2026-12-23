"""``apiharvest diff``: what changed in an API between two captures.

A change is *breaking* when code written against the first capture can stop working with the
second. Results name endpoints and fields, never captured values.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import cast

from apiharvest.emit.typesig import ref_name

type Json = dict[str, object]

NOT_SEEN = "not seen in the new capture"
_MAX_DEPTH = 8
_MAX_LISTED = 6
_PLACEHOLDER = re.compile(r"\{[^}]+\}")


@dataclass(frozen=True, slots=True)
class Change:
    operation: str  # "GET /users/{user_id}"
    breaking: bool
    what: str

    def as_dict(self) -> Json:
        return cast(Json, asdict(self))


def compare(old: Json, new: Json) -> list[Change]:
    """Changes from the report ``old`` to the report ``new``, endpoint by endpoint."""
    before, after = _endpoints(old), _endpoints(new)
    pairs = [(key, key) for key in before if key in after]
    lost = [key for key in before if key not in after]
    found = [key for key in after if key not in before]
    # /sets/rap in one capture, /sets/{set_id} in the other: the same endpoint.
    for key in list(lost):
        twin = next((other for other in found if _same_route(key, other)), None)
        if twin is not None:
            pairs.append((key, twin))
            lost.remove(key)
            found.remove(twin)

    changes: list[Change] = []
    old_schemas, new_schemas = _schemas(old), _schemas(new)
    signed = not _anonymous(old) and not _anonymous(new)
    for first, second in pairs:
        walker = _Walker(old_schemas, new_schemas, second, changes)
        walker.endpoint(before[first], after[second], auth=signed)
        walker.close()
    changes += [Change(key, False, NOT_SEEN) for key in lost]
    changes += [Change(key, False, "new endpoint") for key in found]
    broken = {c.operation for c in changes if c.breaking}
    # Endpoints that break come first, each with its breaking changes on top.
    return sorted(changes, key=lambda c: (c.operation not in broken, c.operation, not c.breaking))


def _endpoints(report: Json) -> dict[str, Json]:
    return {f"{e['method']} {e['path']}": e for e in cast(list[Json], report["endpoints"])}


def _schemas(report: Json) -> dict[str, Json]:
    entries = cast(dict[str, Json], report["schemas"])
    return {name: cast(Json, entry["schema"]) for name, entry in entries.items()}


def _anonymous(report: Json) -> bool:
    return bool(cast(Json, report["summary"]).get("withoutCredentials"))


def _same_route(first: str, second: str) -> bool:
    def pattern(key: str) -> str:
        return "[^/]+".join(re.escape(part) for part in _PLACEHOLDER.split(key))

    return bool(re.fullmatch(pattern(first), second) or re.fullmatch(pattern(second), first))


def _successes(endpoint: Json) -> list[Json]:
    responses = cast(list[Json], endpoint["responses"])
    return [r for r in responses if 200 <= cast(int, r["status"]) < 400]


class _Walker:
    def __init__(
        self, old: dict[str, Json], new: dict[str, Json], operation: str, changes: list[Change]
    ) -> None:
        self.old, self.new = old, new
        self.operation = operation
        self.changes = changes
        self.dropped: list[str] = []  # request fields the site's own page no longer sends

    def close(self) -> None:
        if not self.dropped:
            return
        listed = ", ".join(self.dropped[:_MAX_LISTED])
        more = len(self.dropped) - _MAX_LISTED
        tail = f" and {more} more" if more > 0 else ""
        self.add(f"no longer sends {listed}{tail}", breaking=False)

    def add(self, what: str, *, breaking: bool) -> None:
        change = Change(self.operation, breaking, what)
        if change not in self.changes:
            self.changes.append(change)

    def endpoint(self, before: Json, after: Json, *, auth: bool) -> None:
        was, now = _successes(before), _successes(after)
        if was and not now:
            codes = ", ".join(str(r["status"]) for r in cast(list[Json], after["responses"]))
            self.add(f"no longer succeeds (answers {codes})", breaking=True)
        answer = next((r for r in was if "schema" in r), None)
        other = next((r for r in now if "schema" in r), None)
        if answer and other:
            self.schema(answer["schema"], other["schema"], "", sent=False)
        self.request(before, after)
        if auth and before["security"] != after["security"] and after["security"]:
            self.add("signs requests differently", breaking=True)

    def request(self, before: Json, after: Json) -> None:
        old = {(p["in"], p["name"]): p for p in cast(list[Json], before["parameters"])}
        for p in cast(list[Json], after["parameters"]):
            if p["in"] != "path" and p["required"] and (p["in"], p["name"]) not in old:
                self.add(f"now needs the {p['in']} parameter {p['name']}", breaking=True)
        sent = cast(Json | None, before["requestBody"])
        wanted = cast(Json | None, after["requestBody"])
        if sent and wanted:
            self.schema(sent["schema"], wanted["schema"], "body", sent=True)
        elif wanted and not sent:
            self.add("now sends a body", breaking=True)

    def schema(self, old: object, new: object, where: str, *, sent: bool, depth: int = 0) -> None:
        """``sent``: a request (new demands break), else an answer (lost fields break)."""
        if depth > _MAX_DEPTH:
            return
        first, second = _flat(old, self.old), _flat(new, self.new)
        label = where or "answer"
        if first.types and second.types and not second.types <= first.types:
            was, now = (" or ".join(sorted(t)) for t in (first.types, second.types))
            self.add(f"{label}: {was} became {now}", breaking=True)
            return

        def path(key: str) -> str:
            return f"{where}.{key}" if where else key

        if "object" in second.types:
            for key in first.properties:
                if key in second.properties:
                    continue
                if sent:
                    self.dropped.append(path(key))
                elif key in first.required:
                    self.add(f"{path(key)} is gone", breaking=True)
        for key, sub in second.properties.items():
            if key in first.properties:
                if not sent and key in first.required and key not in second.required:
                    self.add(f"{path(key)} can now be missing", breaking=False)
                self.schema(first.properties[key], sub, path(key), sent=sent, depth=depth + 1)
            elif "object" in first.types:
                if sent and key in second.required:
                    self.add(f"{path(key)} is now sent: the site may require it", breaking=True)
                else:
                    self.add(f"{path(key)} is new", breaking=False)
        if first.items is not None and second.items is not None:
            self.schema(first.items, second.items, f"{where}[]", sent=sent, depth=depth + 1)


@dataclass(slots=True)
class _Flat:
    """A schema with its ``$ref`` followed and its alternatives merged."""

    types: set[str]
    properties: dict[str, object]
    required: set[str]
    items: object = None


def _flat(schema: object, schemas: dict[str, Json], depth: int = 0) -> _Flat:
    flat = _Flat(set(), {}, set())
    if not isinstance(schema, dict) or depth > _MAX_DEPTH:
        return flat
    s = cast(Json, schema)
    name = ref_name(s)
    if name is not None:
        return _flat(schemas.get(name, {}), schemas, depth + 1)
    members = cast("list[object] | None", s.get("anyOf") or s.get("oneOf"))
    if members:
        parts = [p for p in (_flat(m, schemas, depth + 1) for m in members) if p.types]
        for part in parts:
            flat.types |= part.types
            flat.properties.update(part.properties)
            flat.items = flat.items if flat.items is not None else part.items
        objects = [p.required for p in parts if "object" in p.types]
        flat.required = (
            {key for key in objects[0] if all(key in o for o in objects)} if objects else set()
        )
        return flat
    declared = s.get("type")
    kinds = cast(list[str], declared if isinstance(declared, list) else [declared])
    flat.types = {"number" if k == "integer" else k for k in kinds if k and k != "null"}
    flat.properties = dict(cast(Json, s.get("properties", {})))
    flat.required = set(cast(list[str], s.get("required", [])))
    flat.items = s.get("items")
    return flat
