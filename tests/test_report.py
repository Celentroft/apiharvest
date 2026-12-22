import json
from typing import Any

import pytest

from apiharvest.emit.openapi import to_openapi
from apiharvest.emit.report import CaptureInfo, build_report, render
from apiharvest.emit.typesig import short_type, type_of
from apiharvest.ingest.filter import select
from apiharvest.ingest.har import parse_har
from apiharvest.model import build_model
from tests.conftest import entry, har


@pytest.fixture
def report() -> dict[str, Any]:
    exchanges = select(parse_har(har(
        entry("GET", "https://api.t.test/items?page=1", response={"data": [{"id": 1}], "next": "x"},
              headers={"Authorization": "Bearer t"}),
        entry("POST", "https://api.t.test/items", status=201, request={"name": "a"}, response={"id": 2}),
    )).exchanges)  # fmt: skip
    model = build_model(exchanges)
    return build_report(model, to_openapi(model), CaptureInfo("cap.har", 5, 1, ("x.test",)))


def test_report_structure(report: dict[str, Any]) -> None:
    assert report["summary"] == {
        "requests": 5, "apiCalls": 2, "endpoints": 2, "paths": 1,
        "hosts": ["https://api.t.test"], "otherHosts": ["x.test"], "skippedEntries": 1, "withoutCredentials": False,
    }  # fmt: skip
    listing, create = report["endpoints"]
    assert listing["pagination"] == {
        "style": "page",
        "parameters": ["page"],
        "responseFields": ["next"],
    }
    assert listing["security"] == ["bearerAuth"]
    assert create["requestBody"]["mime"] == "application/json"
    assert report["auth"][0]["label"] == "Bearer token"


def test_json_round_trips(report: dict[str, Any]) -> None:
    assert json.loads(render(report, "json")) == report


def test_ndjson_has_one_object_per_line(report: dict[str, Any]) -> None:
    lines = [json.loads(line) for line in render(report, "ndjson").splitlines()]
    kinds = [line["kind"] for line in lines]
    assert kinds[0] == "summary"
    assert kinds.count("endpoint") == 2
    assert set(kinds[3:]) == {"schema"}


def test_markdown_sections(report: dict[str, Any]) -> None:
    text = render(report, "markdown")
    for marker in ("# api.t.test API", "## Endpoints", "## Authentication", "## Details",
                   "## Schemas", "```ts", "**Pagination** · page"):  # fmt: skip
        assert marker in text


def test_text_sections(report: dict[str, Any]) -> None:
    text = render(report, "text")
    for marker in ("ENDPOINTS", "DETAILS", "SCHEMAS", "Left out   x.test", "paging  page"):
        assert marker in text


def test_unknown_format(report: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="unknown format"):
        render(report, "xml")


@pytest.mark.parametrize(
    ("schema", "expected"),
    [
        ({}, "any"),
        ({"type": "string", "format": "email"}, "string<email>"),
        ({"type": ["integer", "null"]}, "integer | null"),
        ({"type": "string", "enum": ["a", "b"]}, '"a" | "b"'),
        ({"type": "array", "items": {"$ref": "#/components/schemas/User"}}, "User[]"),
        ({"type": "array", "items": {"type": ["string", "null"]}}, "(string | null)[]"),
        ({"type": "object", "additionalProperties": {"type": "integer"}}, "Record<string, integer>"),
        ({"type": "object", "properties": {"id": {"type": "integer"}, "n": {"type": "string"}},
          "required": ["id"]}, "{ id: integer, n?: string }"),
        ({"oneOf": [{"$ref": "#/components/schemas/A"}, {"$ref": "#/components/schemas/B"}]}, "A | B"),
    ],
)  # fmt: skip
def test_type_notation(schema: dict[str, Any], expected: str) -> None:
    assert type_of(schema) == expected


def test_big_objects_span_lines_and_shorten_in_tables() -> None:
    schema = {"type": "object", "properties": {k: {"type": "string"} for k in "abcde"}}
    assert type_of(schema).count("\n") == 6
    assert short_type(schema) == "{…}"
