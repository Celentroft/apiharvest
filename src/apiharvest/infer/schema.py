"""Infer a JSON Schema (OpenAPI 3.1 dialect) from example values.

A :class:`Shape` accumulates every value seen at one position of a document: which JSON
types occurred, how often each object key was present, which string formats matched,
bounded per-string counts for enum detection, and per-discriminator sub-shapes for tagged
unions (``{"type": "card", ...} | {"type": "bank", ...}``). Shapes merge, so samples can be
folded in any order and the result does not depend on it.

Privacy: the only observed strings that can reach a schema are enum values and union
tags, and only when they look like vocabulary (``open``, ``IN_PROGRESS``): no digits, no
ids, emails or tokens. ``InferOptions(enums=False)`` turns both off.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field, replace
from typing import cast

from apiharvest.naming import snake
from apiharvest.patterns import id_kind, string_format

MAX_TRACKED_STRINGS = 64
MAX_VARIANTS = 16
MAX_DEPTH = 64
INT32_MAX = 2**31 - 1

_TYPE_ORDER = ("object", "array", "string", "integer", "number", "boolean")
_VOCABULARY = re.compile(r"^[A-Za-z][A-Za-z_.:-]{0,39}$")
_INT = re.compile(r"^-?(0|[1-9]\d*)$")
_FLOAT = re.compile(r"^-?\d+\.\d+$")
DISCRIMINATORS = ("type", "kind", "object", "__typename", "@type", "resourceType", "event")
# Field names that usually hold a closed set of values.
_ENUM_NAME = re.compile(
    r"(^|_)(status|state|type|kind|role|level|category|mode|sort|order|order_by|sort_by|"
    r"direction|dir|plan|tier|currency|lang|language|locale|format|visibility|gender|"
    r"priority|severity|method|action|source|channel|platform|device|scope|unit|interval|"
    r"period|variant|theme|reason|stage|phase|object|event)$"
)

type Schema = dict[str, object]


@dataclass(frozen=True, slots=True)
class InferOptions:
    enums: bool = True  # enum values and union tags (vocabulary words only, see module doc)
    max_enum: int = 12  # most distinct values an enum may have


DEFAULT_OPTIONS = InferOptions()


@dataclass(slots=True)
class Shape:
    count: int = 0
    types: Counter[str] = field(default_factory=Counter[str])
    strings: Counter[str] = field(default_factory=Counter[str])
    strings_overflow: bool = False
    fmt: str | None = None
    big_ints: bool = False
    properties: dict[str, Shape] = field(default_factory=dict[str, "Shape"])
    objects: int = 0
    items: Shape | None = None
    # discriminator key -> tag value -> shape of the objects carrying that tag
    variants: dict[str, dict[str, Shape]] = field(default_factory=dict[str, dict[str, "Shape"]])
    variants_overflow: set[str] = field(default_factory=set[str])

    def add(self, value: object, depth: int = 0, *, track_variants: bool = True) -> None:
        self.count += 1
        if depth > MAX_DEPTH and isinstance(value, (list, dict)):
            # Pathologically deep documents: record the type, stop descending.
            self.types["array" if isinstance(value, list) else "object"] += 1
            return
        if value is None:
            self.types["null"] += 1
        elif isinstance(value, bool):
            self.types["boolean"] += 1
        elif isinstance(value, int):
            self.types["integer"] += 1
            self.big_ints = self.big_ints or abs(value) > INT32_MAX
        elif isinstance(value, float):
            self.types["number"] += 1
        elif isinstance(value, str):
            self._add_string(value)
        elif isinstance(value, list):
            self.types["array"] += 1
            items = self.items if self.items is not None else Shape()
            for item in cast(list[object], value):
                items.add(item, depth + 1)
            self.items = items
        elif isinstance(value, dict):
            self._add_object(cast(dict[object, object], value), depth, track_variants)

    def merge(self, other: Shape) -> None:
        had_strings = self.types["string"] > 0
        self.count += other.count
        self.types.update(other.types)
        self.big_ints = self.big_ints or other.big_ints
        if other.types["string"]:
            if not had_strings:
                self.fmt = other.fmt
            elif self.fmt != other.fmt:
                self.fmt = None
            self._track_strings(other.strings, other.strings_overflow)
        self.objects += other.objects
        _merge_shapes(self.properties, other.properties)
        if other.items is not None:
            if self.items is None:
                self.items = Shape()
            self.items.merge(other.items)
        self.variants_overflow |= other.variants_overflow
        for key, tags in other.variants.items():
            if key not in self.variants_overflow:
                _merge_shapes(self.variants.setdefault(key, {}), tags)
                self._cap_variants(key)

    def to_schema(self, options: InferOptions = DEFAULT_OPTIONS, name: str | None = None) -> Schema:
        kinds = [t for t in _TYPE_ORDER if self.types[t]]
        if "integer" in kinds and "number" in kinds:
            kinds.remove("integer")
        nullable = self.types["null"] > 0
        if not kinds:
            return {"type": "null"} if nullable else {}
        schemas = [self._schema_for(kind, options, name) for kind in kinds]
        if len(schemas) == 1:
            return _nullable(schemas[0]) if nullable else schemas[0]
        if nullable:
            schemas.append({"type": "null"})
        return {"anyOf": schemas}

    # -- accumulation ------------------------------------------------------------------

    def _add_string(self, value: str) -> None:
        self.types["string"] += 1
        found = string_format(value)
        if self.types["string"] == 1:
            self.fmt = found
        elif self.fmt != found:
            self.fmt = None
        self._track_strings(Counter({value: 1}), overflow=False)

    def _add_object(self, value: dict[object, object], depth: int, track_variants: bool) -> None:
        self.types["object"] += 1
        self.objects += 1
        for key, item in value.items():
            self.properties.setdefault(str(key), Shape()).add(item, depth + 1)
        if not track_variants:
            return
        for key in DISCRIMINATORS:
            tag = value.get(key)
            if isinstance(tag, str):
                if key not in self.variants_overflow and _is_vocabulary(tag):
                    variant = self.variants.setdefault(key, {}).setdefault(tag, Shape())
                    variant.add(value, depth, track_variants=False)
                    self._cap_variants(key)
                break

    def _track_strings(self, values: Counter[str], overflow: bool) -> None:
        if self.strings_overflow:
            return
        self.strings.update(values)
        if overflow or len(self.strings) > MAX_TRACKED_STRINGS:
            self.strings_overflow = True
            self.strings = Counter()

    def _cap_variants(self, key: str) -> None:
        if len(self.variants.get(key, {})) > MAX_VARIANTS:
            self.variants.pop(key, None)
            self.variants_overflow.add(key)

    # -- rendering ---------------------------------------------------------------------

    def _schema_for(self, kind: str, options: InferOptions, name: str | None) -> Schema:
        if kind == "object":
            return self._object_schema(options)
        if kind == "array":
            items = self.items
            return {
                "type": "array",
                "items": items.to_schema(options, name) if items and items.count else {},
            }
        if kind == "string":
            schema: Schema = {"type": "string"}
            if self.fmt is not None:
                schema["format"] = self.fmt
            elif self._is_enum(options, name):
                schema["enum"] = sorted(self.strings)
            return schema
        if kind == "integer" and self.big_ints:
            return {"type": "integer", "format": "int64"}
        return {"type": kind}

    def _object_schema(self, options: InferOptions) -> Schema:
        keys = list(self.properties)
        if keys and all(id_kind(k) is not None for k in keys):
            # Keys are identifiers, emails or tokens ({"1042": {...}}): a map, not a record.
            # Emitting them as property names would leak captured values.
            values = Shape()
            for shape in self.properties.values():
                values.merge(shape)
            return {"type": "object", "additionalProperties": values.to_schema(options)}
        union = self._tagged_union(options)
        if union is not None:
            return union
        schema: Schema = {"type": "object"}
        if keys:
            schema["properties"] = {
                k: s.to_schema(options, name=k) for k, s in self.properties.items()
            }
            required = [k for k, s in self.properties.items() if s.count == self.objects]
            if required:
                schema["required"] = required
        return schema

    def _tagged_union(self, options: InferOptions) -> Schema | None:
        """``oneOf`` + ``discriminator`` when a tag field splits objects into distinct shapes."""
        if not options.enums:
            return None
        for key, tags in self.variants.items():
            present = self.properties.get(key)
            if len(tags) < 2 or present is None or present.count != self.objects:
                continue  # tag missing on some objects, or only one kind seen
            if len({frozenset(t.properties) for t in tags.values()}) < 2:
                continue  # every kind has the same fields: a plain enum is enough
            members: list[object] = []
            for tag in sorted(tags):
                member = tags[tag].plain_object_schema(options)
                properties = cast(dict[str, object], member["properties"])
                properties[key] = {"type": "string", "const": tag}
                members.append(member)
            return {"oneOf": members, "discriminator": {"propertyName": key}}
        return None

    def plain_object_schema(self, options: InferOptions) -> Schema:
        schema: Schema = {
            "type": "object",
            "properties": {k: s.to_schema(options, name=k) for k, s in self.properties.items()},
        }
        required = [k for k, s in self.properties.items() if s.count == self.objects]
        if required:
            schema["required"] = required
        return schema

    def _is_enum(self, options: InferOptions, name: str | None) -> bool:
        if not options.enums or self.strings_overflow:
            return False
        distinct = len(self.strings)
        if not 2 <= distinct <= options.max_enum:
            return False
        if not all(_is_vocabulary(v) for v in self.strings):
            return False
        seen = self.types["string"]
        if name is not None and _ENUM_NAME.search(snake(name)):
            return seen > distinct  # named like an enum: some repetition is enough
        # Anonymous field: demand strong repetition of every value.
        return seen >= 10 and min(self.strings.values()) >= 3


def _is_vocabulary(value: str) -> bool:
    """Enum-like words (``open``, ``IN_PROGRESS``), not ids, keys or names with digits."""
    return _VOCABULARY.match(value) is not None and id_kind(value) is None


def _nullable(schema: Schema) -> Schema:
    if "type" in schema:
        schema["type"] = [schema["type"], "null"]
        enum = schema.get("enum")
        if isinstance(enum, list):
            cast(list[object], enum).append(None)
        return schema
    return {"anyOf": [schema, {"type": "null"}]}


def _merge_shapes(into: dict[str, Shape], other: dict[str, Shape]) -> None:
    for key, shape in other.items():
        existing = into.get(key)
        if existing is None:
            existing = into[key] = Shape()
        existing.merge(shape)


def coerce_scalar(raw: str) -> object:
    """Type a path or query string the way an API most likely meant it."""
    if raw in ("true", "false"):
        return raw == "true"
    if _INT.match(raw):
        return int(raw)
    if _FLOAT.match(raw):
        return float(raw)
    return raw


def shape_of(*values: object) -> Shape:
    shape = Shape()
    for value in values:
        shape.add(value)
    return shape


def without_enums(options: InferOptions) -> InferOptions:
    return replace(options, enums=False)
