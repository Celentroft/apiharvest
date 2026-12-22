import asyncio
from typing import Any

import pytest
from textual.widgets import OptionList, Static, TabbedContent

from apiharvest import ui
from apiharvest.emit.openapi import to_openapi
from apiharvest.emit.report import CaptureInfo, build_report
from apiharvest.emit.snippets import example, snippet
from apiharvest.explorer import Explorer, Splash, filter_endpoints, fit_path, grouped
from apiharvest.ingest.filter import select
from apiharvest.ingest.har import parse_har
from apiharvest.model import build_model
from tests.conftest import entry, har


@pytest.fixture
def built() -> tuple[Any, Any]:
    token = {"Authorization": "Bearer aaaaaaaaaaaaaaaa"}
    exchanges = parse_har(har(
        entry("GET", "https://api.s.test/users/1", headers=token,
              response={"id": 1, "email": "a@s.test", "tag": None}),
        entry("GET", "https://api.s.test/users/2", headers=token,
              response={"id": 2, "email": "b@s.test", "tag": "x"}),
        entry("GET", "https://api.s.test/users/2/orders", response=[{"total": 1.5}]),
        entry("POST", "https://api.s.test/login", request={"email": "a@s.test", "password": "hunter2"},
              response={"ok": True}),
        entry("POST", "https://api.s.test/graphql", request={"query": "{ me { id } }"},
              response={"data": {"me": {"id": 1}}}),
    ))  # fmt: skip
    model = build_model(select(exchanges.exchanges))
    document = to_openapi(model)
    report = build_report(model, document, CaptureInfo("t.har", 5, 0, ()))
    return report, document


def test_snippets_compile_and_hold_no_captured_value(built: tuple[Any, Any]) -> None:
    report, _ = built
    for endpoint in report["endpoints"]:
        code = snippet(endpoint, report, "python")
        compile(code, endpoint["path"], "exec")
        for text in (code, snippet(endpoint, report, "curl")):
            assert "a@s.test" not in text
            assert "hunter2" not in text
            assert "aaaaaaaaaaaaaaaa" not in text


def test_snippet_uses_the_auth_scheme_and_operation_name(built: tuple[Any, Any]) -> None:
    report, _ = built
    by_path = {e["path"]: e for e in report["endpoints"]}
    assert "os.environ['TOKEN']" in snippet(by_path["/users/{user_id}"], report, "python")
    assert "Bearer $TOKEN" in snippet(by_path["/users/{user_id}"], report, "curl")
    assert "paste the me document" in snippet(by_path["/graphql#me"], report, "python")
    with pytest.raises(ValueError, match="unknown language"):
        snippet(by_path["/login"], report, "cobol")


def test_example_shows_required_fields_or_every_field() -> None:
    schema = {
        "type": "object",
        "properties": {"a": {"type": "integer"}, "b": {"type": ["string", "null"]}},
        "required": ["a"],
    }
    assert example(schema, {}) == {"a": 0}
    assert example(schema, {}, every_field=True) == {"a": 0, "b": "string"}


def test_filtering_and_grouping(built: tuple[Any, Any]) -> None:
    endpoints = built[0]["endpoints"]
    paths = [e["path"] for e in endpoints]
    assert [paths[i] for i in filter_endpoints(endpoints, "post log")] == ["/login"]
    assert filter_endpoints(endpoints, "nothing-like-this") == []
    groups = dict(grouped(endpoints, list(range(len(endpoints)))))
    assert [paths[i] for i in groups["other"]] == ["/login"]
    assert [paths[i] for i in groups["graphql"]] == ["/graphql#me"]
    assert len(groups["users"]) == 2


def test_long_paths_keep_both_ends() -> None:
    path = "/{owner}/{repo}/pull/{pull_id}/page_data/diffstat"
    assert fit_path(path, 80) == path
    assert fit_path(path, 36) == "/{owner}/…/page_data/diffstat"
    assert len(fit_path(path, 14)) == 14


def test_explorer_browses_searches_and_switches(built: tuple[Any, Any]) -> None:
    report, document = built

    async def drive() -> None:
        app = Explorer(report, document, animate=False)
        async with app.run_test(size=(130, 36)) as pilot:
            options = app.query_one("#endpoints", OptionList)
            for index in range(len(report["endpoints"])):
                options.highlighted = options.get_option_index(str(index))
                await pilot.pause()
            await pilot.press("3", "l")
            await pilot.pause()
            assert app.query_one("#tabs", TabbedContent).active == "code"
            await pilot.press("c", "4", "c", "1", "c", "j", "k")
            await pilot.press("slash", *"login")
            await pilot.pause()
            assert options.get_option_index(str(filter_endpoints(report["endpoints"], "login")[0]))
            await pilot.press("escape", "q")

    asyncio.run(drive())


def test_opening_animation_ends_and_can_be_skipped(built: tuple[Any, Any]) -> None:
    report, document = built

    async def drive(skip: bool) -> None:
        app = Explorer(report, document, animate=True)
        async with app.run_test(size=(60, 20)) as pilot:
            await pilot.pause(0.3)
            assert isinstance(app.screen, Splash)
            if skip:
                await pilot.press("x")
            await pilot.pause(0.5 if skip else 3.5)
            assert not isinstance(app.screen, Splash)
            assert app.query_one("#endpoints", OptionList).option_count > 0
            assert app.query_one("#head", Static)

    asyncio.run(drive(skip=True))
    asyncio.run(drive(skip=False))


def test_big_logo_wipes_in_from_the_left() -> None:
    empty, half, full = ui.big_logo(0), ui.big_logo(0.5), ui.big_logo(1)
    assert len(full) == 4
    assert {len(row) for row in (*empty, *half, *full)} == {ui.BIG_LOGO_WIDTH}
    assert empty[0].plain.strip() == ""
    assert full[1].plain.count("█") > half[1].plain.count("█") > 0
