from typing import Any

import pytest

from apiharvest.infer.schema import MAX_DEPTH, InferOptions, Shape, coerce_scalar, shape_of


def infer(*values: object, name: str | None = None, **options: Any) -> dict[str, Any]:
    return shape_of(*values).to_schema(InferOptions(**options), name=name)


def test_primitives() -> None:
    assert infer(1) == {"type": "integer"}
    assert infer(1.5) == {"type": "number"}
    assert infer(True) == {"type": "boolean"}
    assert infer("x") == {"type": "string"}
    assert infer(None) == {"type": "null"}
    assert infer() == {}


def test_bool_is_not_integer() -> None:
    assert infer(True, False) == {"type": "boolean"}


def test_integer_and_float_widen_to_number() -> None:
    assert infer(1, 2.5) == {"type": "number"}


def test_large_integers_are_int64() -> None:
    assert infer(1, 2**40) == {"type": "integer", "format": "int64"}


def test_nullable_uses_type_array() -> None:
    assert infer("a", None) == {"type": ["string", "null"]}


def test_mixed_types_use_any_of() -> None:
    assert infer(1, "a", None) == {
        "anyOf": [{"type": "string"}, {"type": "integer"}, {"type": "null"}]
    }


def test_required_is_keys_present_everywhere() -> None:
    schema = infer({"id": 1, "nick": "a"}, {"id": 2})
    assert schema == {
        "type": "object",
        "properties": {"id": {"type": "integer"}, "nick": {"type": "string"}},
        "required": ["id"],
    }


def test_null_value_still_counts_as_present() -> None:
    assert infer({"bio": None}, {"bio": "hi"})["required"] == ["bio"]


@pytest.mark.parametrize(
    ("value", "fmt"),
    [
        ("2026-12-22T01:31:00Z", "date-time"),
        ("2026-12-22T01:31:00.123+01:00", "date-time"),
        ("2026-12-22", "date"),
        ("01:31:00", "time"),
        ("3f2b8c1e-9d4a-4c5e-8f6a-1b2c3d4e5f60", "uuid"),
        ("dev@example.com", "email"),
        ("https://example.com/a?b=c", "uri"),
        ("192.168.1.20", "ipv4"),
        ("2001:db8::1", "ipv6"),
    ],
)
def test_string_formats(value: str, fmt: str) -> None:
    assert infer(value) == {"type": "string", "format": fmt}


def test_format_dropped_when_samples_disagree() -> None:
    assert infer("2026-12-22", "tomorrow") == {"type": "string"}
    assert infer("tomorrow", "2026-12-22") == {"type": "string"}


# -- enums -------------------------------------------------------------------------------


def test_enum_on_enum_like_field_name() -> None:
    values = ["open", "closed", "open"]
    assert infer(*values, name="status") == {"type": "string", "enum": ["closed", "open"]}
    assert infer(*values, name="orderStatus")["enum"] == ["closed", "open"]


def test_anonymous_field_needs_strong_repetition() -> None:
    assert "enum" not in infer("open", "closed", "open", "closed", "open")
    strong = ["open", "closed", "draft"] * 4
    assert infer(*strong) == {"type": "string", "enum": ["closed", "draft", "open"]}


def test_nullable_enum_includes_null() -> None:
    schema = infer("open", "closed", "open", None, name="state")
    assert schema == {"type": ["string", "null"], "enum": ["closed", "open", None]}


@pytest.mark.parametrize(
    "values",
    [
        ["open", "closed"],  # no repetition at all
        ["x"] * 6,  # one value: could be a repeated fetch, not an enum
        ["hello world", "bye world"] * 3,  # free text
        ["user1", "user2"] * 3,  # digits: identifiers, not vocabulary
        ["a@b.io", "c@d.io"] * 3,  # emails are formats, never enum values
        ["aB3dE5fG7hJ9kL1mN", "zY8xW6vU4tS2rQ0pO"] * 3,  # tokens
    ],
)
def test_no_enum(values: list[str]) -> None:
    assert "enum" not in infer(*values, name="type")


def test_enums_can_be_disabled() -> None:
    assert "enum" not in infer(*["a", "b"] * 5, name="status", enums=False)


def test_too_many_values_is_not_an_enum() -> None:
    values = [f"v{chr(97 + i)}" for i in range(20)] * 2
    assert "enum" not in infer(*values, name="status")


def test_string_overflow_disables_enum() -> None:
    shape = shape_of(*[f"v{i}" for i in range(100)])
    assert shape.strings_overflow
    assert shape.to_schema() == {"type": "string"}


# -- objects, arrays, maps, unions ---------------------------------------------------------


def test_arrays_merge_item_shapes() -> None:
    schema = infer([{"id": 1, "tag": "a"}, {"id": 2}], [])
    assert schema == {
        "type": "array",
        "items": {
            "type": "object",
            "properties": {"id": {"type": "integer"}, "tag": {"type": "string"}},
            "required": ["id"],
        },
    }


def test_empty_array_has_open_items() -> None:
    assert infer([]) == {"type": "array", "items": {}}


def test_identifier_keys_become_additional_properties() -> None:
    schema = infer({"1042": {"name": "a"}, "1043": {"name": "b", "x": 1}})
    assert schema == {
        "type": "object",
        "additionalProperties": {
            "type": "object",
            "properties": {"name": {"type": "string"}, "x": {"type": "integer"}},
            "required": ["name"],
        },
    }


@pytest.mark.parametrize(
    "document",
    [
        {"alice@example.com": {"role": "admin"}},
        {"507f1f77bcf86cd799439011": {"n": 1}},
        {"cus_N1x8a2BcQ": 1, "cus_Pq7z3MfT1": 2},
    ],
)
def test_captured_keys_never_become_property_names(document: dict[str, object]) -> None:
    schema = infer(document)
    assert "properties" not in schema
    assert "additionalProperties" in schema


def test_tagged_union_with_discriminator() -> None:
    events = [
        {"type": "message", "text": "hi", "user": 1},
        {"type": "reaction", "emoji": "x", "user": 2},
        {"type": "message", "text": "yo", "user": 3},
    ]
    schema = infer(*events)
    assert schema["discriminator"] == {"propertyName": "type"}
    message, reaction = schema["oneOf"]
    assert message["properties"]["type"] == {"type": "string", "const": "message"}
    assert set(message["required"]) == {"type", "text", "user"}
    assert reaction["properties"]["type"] == {"type": "string", "const": "reaction"}
    assert "emoji" in reaction["properties"]


def test_same_fields_for_every_tag_is_an_enum_not_a_union() -> None:
    items = [{"type": t, "id": i} for i, t in enumerate(["a", "b", "a", "b"])]
    schema = infer(*items)
    assert "oneOf" not in schema
    assert schema["properties"]["type"]["enum"] == ["a", "b"]


def test_no_union_when_enums_disabled() -> None:
    events = [{"kind": "a", "x": 1}, {"kind": "b", "y": 2}]
    assert "oneOf" not in infer(*events, enums=False)


def test_deep_documents_are_capped() -> None:
    deep: object = 1
    for _ in range(MAX_DEPTH + 20):
        deep = [deep]
    schema = infer(deep)
    assert schema["type"] == "array"


# -- merge ------------------------------------------------------------------------------


def test_merge_matches_sequential_adds() -> None:
    samples: list[object] = [
        {"id": 1, "when": "2026-12-22", "tags": ["a"], "kind": "x", "a": 1},
        {"id": 2, "when": None, "tags": [], "kind": "y", "b": 2},
        {"id": 3.5, "when": "2026-12-23", "extra": True, "kind": "x", "a": 3},
    ]
    sequential = shape_of(*samples)
    merged = Shape()
    for sample in reversed(samples):
        merged.merge(shape_of(sample))
    assert merged.to_schema() == sequential.to_schema()


def test_merge_into_empty_keeps_format() -> None:
    merged = Shape()
    merged.merge(shape_of("2026-12-22"))
    assert merged.to_schema() == {"type": "string", "format": "date"}


@pytest.mark.parametrize(
    ("raw", "value"),
    [("42", 42), ("-3", -3), ("1.5", 1.5), ("true", True), ("false", False), ("007", "007"),
     ("abc", "abc"), ("", "")],
)  # fmt: skip
def test_coerce_scalar(raw: str, value: object) -> None:
    assert coerce_scalar(raw) == value
    assert type(coerce_scalar(raw)) is type(value)


@pytest.mark.parametrize(
    "value",
    [
        {"total": 3, "item-1000000000001": 1, "item-1000000000002": 2},
        {"name": "x", "assets/screenshots": {"n": 1}, "src/app": {"n": 2}},
        {"ok": True, "packs:promo-22": 1},
        {"count": 1, **{f"slot_{i}": i for i in range(6)}},
    ],
)
def test_data_keys_never_become_property_names(value: dict[str, object]) -> None:
    schema = infer(value)
    fixed = set(schema.get("properties", {}))
    assert fixed <= {"total", "name", "ok", "count"}
    assert "additionalProperties" in schema


def test_mixed_object_keeps_fixed_fields_and_maps_the_rest() -> None:
    schema = infer({"total": 3, "item-1000000000001": {"n": 1}})
    assert schema["properties"] == {"total": {"type": "integer"}}
    assert schema["required"] == ["total"]
    assert schema["additionalProperties"]["properties"] == {"n": {"type": "integer"}}


def test_a_few_numbered_fields_stay_fields() -> None:
    schema = infer({"line1": "a", "line2": "b", "line3": "c", "og:title": "t"})
    assert set(schema["properties"]) == {"line1", "line2", "line3", "og:title"}
    assert "additionalProperties" not in schema
