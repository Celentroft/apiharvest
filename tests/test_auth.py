from apiharvest.infer.auth import analyze
from apiharvest.ingest.har import parse_har
from tests.conftest import entry, har

JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOjF9.c2lnbmF0dXJl"


def auth_of(url: str, headers: dict[str, str]):  # type: ignore[no-untyped-def]
    (e,) = parse_har(har(entry("GET", url, response={}, headers=headers))).exchanges
    return analyze(e)


def test_bearer_jwt() -> None:
    result = auth_of("https://e.com/x", {"Authorization": f"Bearer {JWT}"})
    (scheme,) = result.schemes
    assert scheme.openapi() == {"type": "http", "scheme": "bearer", "bearerFormat": "JWT"}


def test_basic() -> None:
    (scheme,) = auth_of("https://e.com/x", {"Authorization": "Basic dTpw"}).schemes
    assert scheme.openapi() == {"type": "http", "scheme": "basic"}


def test_api_key_header_and_custom_headers() -> None:
    result = auth_of(
        "https://e.com/x",
        {
            "X-Api-Key": "s3cr3t",
            "X-Client-Version": "4.2",
            "X-Client-Data": "noise",
            "Accept": "*/*",
        },
    )
    assert [s.openapi() for s in result.schemes] == [
        {"type": "apiKey", "in": "header", "name": "x-api-key"}
    ]
    assert result.header_params == ["x-client-version"]


def test_secret_query_params_are_auth_not_parameters() -> None:
    result = auth_of(
        "https://e.com/x?x-algolia-api-key=abc123&q=hello&key=AIzaSyA1b2C3d4E5f6G7h8", {}
    )
    assert result.secret_query == {"x-algolia-api-key", "key"}


def test_plain_key_param_is_not_a_secret() -> None:
    assert auth_of("https://e.com/x?key=name", {}).secret_query == set()


def test_session_cookie_names_only() -> None:
    result = auth_of("https://e.com/x", {"Cookie": "theme=dark; sessionid=abc; _ga=1"})
    assert [s.name for s in result.schemes] == ["sessionid"]
    assert "abc" not in repr(result)
