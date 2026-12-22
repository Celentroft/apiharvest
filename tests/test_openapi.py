import json
from typing import Any

import pytest
from openapi_spec_validator import validate

from apiharvest.emit.openapi import operation_id, resource_name, to_openapi
from apiharvest.ingest.filter import select
from apiharvest.ingest.har import parse_har
from apiharvest.model import build_model
from tests.conftest import entry, har

BASE = "https://api.shop.test"


def spec_for(*entries: dict[str, object], components: bool = True, **kwargs: Any) -> dict[str, Any]:
    exchanges = select(parse_har(har(*entries)).exchanges)
    document: dict[str, Any] = to_openapi(build_model(exchanges, **kwargs), components=components)
    validate(document)  # every generated document must be valid OpenAPI 3.1
    return document


def resolve(document: dict[str, Any], schema: dict[str, Any]) -> dict[str, Any]:
    ref = schema.get("$ref")
    if ref:
        return document["components"]["schemas"][ref.rsplit("/", 1)[-1]]
    return schema


@pytest.fixture
def shop() -> dict[str, Any]:
    return spec_for(
        entry("GET", f"{BASE}/v1/products?page=1&sort=price", response=[{"id": 1, "price": 9.5}]),
        entry("GET", f"{BASE}/v1/products?page=2", response=[{"id": 2, "price": 3}]),
        entry("GET", f"{BASE}/v1/products/1", response={"id": 1, "price": 9.5, "tags": ["a"]}),
        entry("GET", f"{BASE}/v1/products/2", response={"id": 2, "price": 3, "tags": []}),
        entry("GET", f"{BASE}/v1/products/999", status=404, response={"error": "not found"}),
        entry("POST", f"{BASE}/v1/products", status=201, request={"price": 1},
              response={"id": 3, "price": 1}),
        entry("DELETE", f"{BASE}/v1/products/3", status=204),
        entry("GET", f"{BASE}/v1/me", response={"email": "dev@shop.test", "plan": "pro"},
              headers={"Authorization": "Bearer abc.def"}),
        entry("GET", f"{BASE}/v1/search?tag=a&tag=b", response={"hits": []},
              headers={"X-Client-Version": "4"}),
    )  # fmt: skip


def test_document_header(shop: dict[str, Any]) -> None:
    assert shop["openapi"] == "3.1.0"
    assert shop["servers"] == [{"url": BASE}]
    assert shop["info"]["title"] == "api.shop.test API"
    assert [t["name"] for t in shop["tags"]] == ["me", "products", "search"]


def test_paths_are_templated(shop: dict[str, Any]) -> None:
    assert list(shop["paths"]) == [
        "/v1/me",
        "/v1/products",
        "/v1/products/{product_id}",
        "/v1/search",
    ]
    assert list(shop["paths"]["/v1/products/{product_id}"]) == ["get", "delete"]


def test_operation_ids_and_summaries(shop: dict[str, Any]) -> None:
    ids = {
        (path, method): (op["operationId"], op["summary"])
        for path, item in shop["paths"].items()
        for method, op in item.items()
    }
    assert ids == {
        ("/v1/me", "get"): ("get_me", "Get me"),
        ("/v1/products", "get"): ("list_products", "List products"),
        ("/v1/products", "post"): ("create_product", "Create product"),
        ("/v1/products/{product_id}", "get"): ("get_product", "Get product"),
        ("/v1/products/{product_id}", "delete"): ("delete_product", "Delete product"),
        ("/v1/search", "get"): ("get_search", "Get search"),
    }


def test_path_parameter(shop: dict[str, Any]) -> None:
    (param,) = shop["paths"]["/v1/products/{product_id}"]["get"]["parameters"]
    assert param == {
        "name": "product_id",
        "in": "path",
        "required": True,
        "schema": {"type": "integer"},
    }


def test_query_and_header_parameters(shop: dict[str, Any]) -> None:
    params = {p["name"]: p for p in shop["paths"]["/v1/products"]["get"]["parameters"]}
    assert params["page"]["required"] is True
    assert params["page"]["schema"] == {"type": "integer"}
    assert params["sort"]["required"] is False
    search = {p["name"]: p for p in shop["paths"]["/v1/search"]["get"]["parameters"]}
    assert search["tag"]["schema"] == {"type": "array", "items": {"type": "string"}}
    assert search["x-client-version"]["in"] == "header"


def test_components_are_named_after_routes(shop: dict[str, Any]) -> None:
    schemas = shop["components"]["schemas"]
    get_product = shop["paths"]["/v1/products/{product_id}"]["get"]["responses"]
    ok = get_product["200"]["content"]["application/json"]["schema"]
    assert ok == {"$ref": "#/components/schemas/Product"}
    assert schemas["Product"]["properties"]["price"] == {"type": "number"}
    not_found = get_product["404"]["content"]["application/json"]["schema"]
    assert not_found == {"$ref": "#/components/schemas/Error"}
    listing = shop["paths"]["/v1/products"]["get"]["responses"]["200"]["content"]
    assert listing["application/json"]["schema"]["items"]["$ref"].startswith(
        "#/components/schemas/Product"
    )


def test_request_body(shop: dict[str, Any]) -> None:
    body = shop["paths"]["/v1/products"]["post"]["requestBody"]
    assert body["required"] is True
    schema = resolve(shop, body["content"]["application/json"]["schema"])
    assert schema["required"] == ["price"]


def test_no_content_response(shop: dict[str, Any]) -> None:
    deleted = shop["paths"]["/v1/products/{product_id}"]["delete"]["responses"]["204"]
    assert deleted == {"description": "No Content"}


def test_security_and_pagination(shop: dict[str, Any]) -> None:
    assert shop["components"]["securitySchemes"] == {
        "bearerAuth": {"type": "http", "scheme": "bearer"}
    }
    assert shop["paths"]["/v1/me"]["get"]["security"] == [{"bearerAuth": []}]
    assert "security" not in shop["paths"]["/v1/products"]["get"]
    assert shop["paths"]["/v1/products"]["get"]["x-pagination"] == {
        "style": "page",
        "parameters": ["page"],
    }


def test_no_captured_values_leak(shop: dict[str, Any]) -> None:
    text = repr(shop)
    for secret in ("dev@shop.test", "not found", "abc.def", "pro"):
        assert f"'{secret}'" not in text


def test_inline_mode_has_no_components() -> None:
    document = spec_for(entry("GET", f"{BASE}/a", response={"x": 1, "y": 2}), components=False)
    assert "components" not in document


def test_identical_shapes_share_a_component() -> None:
    document = spec_for(
        entry("GET", f"{BASE}/posts/1", response={"id": 1, "title": "a"}),
        entry(
            "PUT",
            f"{BASE}/posts/1",
            request={"title": "a", "id": 1},
            response={"title": "a", "id": 1},
        ),
    )
    assert list(document["components"]["schemas"]) == ["Post"]


def test_tagged_union_gets_discriminator_mapping() -> None:
    document = spec_for(
        entry("GET", f"{BASE}/feed", response=[
            {"type": "post", "id": 1, "text": "a"},
            {"type": "ad", "id": 2, "sponsor": "s"},
        ]),
    )  # fmt: skip
    feed = document["components"]["schemas"]
    union = (
        next(s for s in feed.values() if "oneOf" in s)
        if any("oneOf" in s for s in feed.values())
        else None
    )
    schema = (
        union
        or document["paths"]["/feed"]["get"]["responses"]["200"]["content"]["application/json"][
            "schema"
        ]["items"]
    )
    assert schema["discriminator"]["propertyName"] == "type"
    assert set(schema["discriminator"]["mapping"]) == {"post", "ad"}
    assert {"FeedPost", "FeedAd"} <= set(feed)


def test_path_params_never_become_enums() -> None:
    entries = [entry("GET", f"{BASE}/items/{n}", response={}) for n in ("red", "blue") * 5]
    document = spec_for(*entries, templates=["/items/{color}"])
    (param,) = document["paths"]["/items/{color}"]["get"]["parameters"]
    assert "enum" not in param["schema"]


def test_duplicate_operation_ids_get_suffixes() -> None:
    document = spec_for(
        entry("GET", f"{BASE}/v1/users", response={}),
        entry("GET", f"{BASE}/v2/users", response={}),
    )
    ids = [item["get"]["operationId"] for item in document["paths"].values()]
    assert ids == ["get_user", "get_user_2"]


def test_multiple_hosts_get_path_level_servers() -> None:
    document = spec_for(
        entry("GET", "https://a.test/ping", response={}),
        entry("GET", "https://b.test/pong", response={}),
    )
    assert document["paths"]["/ping"]["servers"] == [{"url": "https://a.test"}]
    assert document["paths"]["/pong"]["servers"] == [{"url": "https://b.test"}]


@pytest.mark.parametrize(
    ("method", "template", "array", "expected"),
    [
        ("GET", "/", False, "get_root"),
        ("GET", "/api/v1/order-items", True, "list_order_items"),
        ("GET", "/users/{user_id}/posts", True, "list_user_posts"),
        ("PATCH", "/users/{user_id}", False, "update_user"),
        ("PUT", "/users/{user_id}", False, "replace_user"),
        ("HEAD", "/health", False, "head_health"),
        ("GET", "/1/indexes/{id}/query", False, "get_index_query"),
    ],
)
def test_operation_id(method: str, template: str, array: bool, expected: str) -> None:
    assert operation_id(method, template, array) == expected


def test_resource_name() -> None:
    assert resource_name("/v1/order-items/{id}") == "OrderItem"
    assert resource_name("/") == "Root"


def test_redirects_listing_names_and_open_streams() -> None:
    redirect: Any = entry(
        "GET", "https://r.test/api/art/abc/250", status=302, response_mime="text/html"
    )
    redirect["response"]["headers"].append({"name": "Location", "value": "https://cdn.test/x.png"})
    model = build_model(parse_har(har(
        entry("GET", "https://r.test/api/market", response={"open": True, "count": 3}),
        entry("GET", "https://r.test/api/market/1", response={"id": 1, "price": 2}),
        entry("GET", "https://r.test/api/market/2", response={"id": 2, "price": 3}),
        entry("GET", "https://r.test/api/events", status=0),
        redirect,
    )).exchanges)  # fmt: skip
    document: Any = to_openapi(model)
    listing = document["paths"]["/api/market"]["get"]
    assert listing["operationId"] == "list_market"
    schema = listing["responses"]["200"]["content"]["application/json"]["schema"]
    assert schema == {"$ref": "#/components/schemas/ListMarketResponse"}
    art_path = next(path for path in document["paths"] if path.startswith("/api/art/"))
    art = document["paths"][art_path]["get"]["responses"]["302"]
    assert "Location" in art["headers"]
    events = document["paths"]["/api/events"]["get"]["responses"]
    assert events == {"default": {"description": "No response captured"}}
    validate(document)


def test_cached_304_body_is_modelled_as_200_and_html_as_text() -> None:
    fragment = entry(
        "GET", "https://h.test/partials/links", response_text="<div>", response_mime="text/html"
    )
    fragment["_resourceType"] = "fetch"
    model = build_model(select(parse_har(har(
        entry("GET", "https://h.test/notifications/indicator", status=304, response={"unread": 2}),
        fragment,
    )).exchanges))  # fmt: skip
    document: Any = to_openapi(model)
    cached = document["paths"]["/notifications/indicator"]["get"]["responses"]
    assert list(cached) == ["200"]
    html = document["paths"]["/partials/links"]["get"]["responses"]["200"]["content"]
    assert html == {"text/html": {"schema": {"type": "string"}}}


def test_short_ids_are_never_written() -> None:
    base = "https://api.test/api"
    exchanges = parse_har(har(
        entry("GET", f"{base}/reports", response={"items": [{"id": "rep_81"}],
                                                  "totals": {"rep_81": 3}}),
        entry("GET", f"{base}/reports/rep_81", response={"id": "rep_81", "lines": []}),
    )).exchanges  # fmt: skip
    model = build_model(exchanges)
    assert "/api/reports/{report_id}" in model.paths
    assert "rep_81" not in json.dumps(to_openapi(model))
