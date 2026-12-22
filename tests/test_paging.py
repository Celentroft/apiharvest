import pytest

from apiharvest.infer.paging import detect


@pytest.mark.parametrize(
    ("query", "fields", "style", "params"),
    [
        (["page", "per_page"], [], "page", ("page", "per_page")),
        (["offset", "limit", "q"], [], "offset", ("offset", "limit")),
        (["cursor"], ["next_cursor"], "cursor", ("cursor",)),
        (["starting_after", "limit"], ["has_more"], "cursor", ("starting_after", "limit")),
        (["hitsPerPage", "page"], ["nbPages"], "page", ("page", "hitsPerPage")),
        (["$skip", "$top"], [], "offset", ("$skip", "$top")),
    ],
)
def test_request_styles(
    query: list[str], fields: list[str], style: str, params: tuple[str, ...]
) -> None:
    result = detect(query, fields, link_next=False)
    assert result is not None
    assert result.style == style
    assert result.request_params == params


def test_link_header() -> None:
    result = detect(["per_page"], [], link_next=True)
    assert result is not None and result.style == "link-header"


def test_response_only() -> None:
    result = detect([], ["data", "next", "total"], link_next=False)
    assert result is not None
    assert result.style == "response"
    assert result.response_fields == ("next", "total")


def test_no_pagination() -> None:
    assert detect(["q"], ["data", "total"], link_next=False) is None
