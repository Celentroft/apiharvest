"""End to end on a real capture of JSONPlaceholder (examples/jsonplaceholder.har)."""

from pathlib import Path
from typing import Any

import yaml
from openapi_spec_validator import validate

from apiharvest.emit.openapi import dump, to_openapi
from apiharvest.ingest.filter import select
from apiharvest.ingest.har import load_har
from apiharvest.model import build_model

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"


def generate() -> dict[str, Any]:
    exchanges = select(load_har(EXAMPLES / "jsonplaceholder.har").exchanges)
    return to_openapi(build_model(exchanges))


def test_example_spec_is_valid_and_complete() -> None:
    document = generate()
    validate(document)
    assert list(document["paths"]) == [
        "/albums/{album_id}/photos",
        "/comments",
        "/posts",
        "/posts/{post_id}",
        "/posts/{post_id}/comments",
        "/todos",
        "/users",
        "/users/{user_id}",
        "/users/{user_id}/todos",
    ]
    assert list(document["paths"]["/posts/{post_id}"]) == ["get", "put", "patch", "delete"]
    user = document["paths"]["/users/{user_id}"]["get"]["responses"]["200"]
    assert user["content"]["application/json"]["schema"] == {"$ref": "#/components/schemas/User"}
    schemas = document["components"]["schemas"]
    assert schemas["User"]["properties"]["email"] == {"type": "string", "format": "email"}
    assert schemas["User"]["properties"]["address"] == {"$ref": "#/components/schemas/UserAddress"}
    assert {"Post", "Comment", "Todo", "Photo", "User", "UserAddressGeo"} <= set(schemas)


def test_committed_example_output_is_up_to_date() -> None:
    committed = (EXAMPLES / "jsonplaceholder.openapi.yaml").read_text(encoding="utf-8")
    assert yaml.safe_load(committed) == yaml.safe_load(dump(generate(), "yaml"))
