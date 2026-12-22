"""Readable type notation for JSON Schemas, TypeScript-flavoured.

``{"type": "array", "items": {"$ref": "#/components/schemas/User"}}`` -> ``User[]``
"""

from __future__ import annotations

import json
from typing import cast

from apiharvest.emit.openapi import REF_PREFIX

type Schema = dict[str, object]

_INLINE_MAX_FIELDS = 3


def ref_name(schema: Schema) -> str | None:
    ref = schema.get("$ref")
    if isinstance(ref, str) and ref.startswith(REF_PREFIX):
        return ref[len(REF_PREFIX) :]
    return None


def type_of(schema: object, indent: str = "") -> str:
    """Full notation; objects span several lines, indented with ``indent``."""
    if not isinstance(schema, dict) or not schema:
        return "any"
    s = cast(Schema, schema)
    name = ref_name(s)
    if name is not None:
        return name
    if "const" in s:
        return json.dumps(s["const"], ensure_ascii=False)
    for combinator in ("oneOf", "anyOf"):
        members = s.get(combinator)
        if isinstance(members, list):
            return " | ".join(type_of(m, indent) for m in cast(list[object], members))
    enum = s.get("enum")
    if isinstance(enum, list):
        return " | ".join(json.dumps(v, ensure_ascii=False) for v in cast(list[object], enum))
    kinds = s.get("type")
    if isinstance(kinds, list):
        parts = [type_of({**s, "type": k}, indent) for k in cast(list[str], kinds)]
        return " | ".join(parts)
    if kinds == "array":
        inner = type_of(s.get("items"), indent)
        return f"({inner})[]" if " | " in inner else f"{inner}[]"
    if kinds == "object":
        return _object(s, indent)
    if isinstance(kinds, str):
        fmt = s.get("format")
        return f"{kinds}<{fmt}>" if isinstance(fmt, str) else kinds
    return "any"


def short_type(schema: object) -> str:
    """One line, for tables: objects with many fields collapse to ``{…}``."""
    text = type_of(schema)
    if "\n" in text:
        return "{…}"
    return text


def _object(s: Schema, indent: str) -> str:
    extra = s.get("additionalProperties")
    properties = s.get("properties")
    if not isinstance(properties, dict) or not properties:
        if isinstance(extra, dict):
            return f"Record<string, {type_of(cast(Schema, extra), indent)}>"
        return "object"
    fields = cast(dict[str, object], properties)
    required = set(cast(list[str], s.get("required", [])))
    rendered = [
        (f"{_key(k)}{'' if k in required else '?'}", type_of(v, indent + "  "))
        for k, v in fields.items()
    ]
    if len(rendered) <= _INLINE_MAX_FIELDS and all("\n" not in t for _, t in rendered):
        inline = "{ " + ", ".join(f"{k}: {t}" for k, t in rendered) + " }"
        if len(inline) <= 60:
            return inline
    inner = indent + "  "
    lines = [f"{inner}{k}: {t}" for k, t in rendered]
    return "{\n" + "\n".join(lines) + f"\n{indent}}}"


def _key(key: str) -> str:
    return key if key.replace("_", "a").isalnum() and not key[:1].isdigit() else json.dumps(key)
