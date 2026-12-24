import json
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from apiharvest import __version__
from apiharvest.cli import app
from tests.conftest import entry, write_har

runner = CliRunner()
ENV = {"COLUMNS": "160", "NO_COLOR": "1"}


def invoke(*args: str):  # type: ignore[no-untyped-def]
    return runner.invoke(app, list(args), env=ENV)


@pytest.fixture
def capture(tmp_path: Path) -> Path:
    return write_har(
        tmp_path / "capture.har",
        entry("GET", "https://api.a.test/users/1", response={"id": 1, "role": "admin"}),
        entry("GET", "https://api.a.test/users/2", response={"id": 2, "role": "user"}),
        entry(
            "POST",
            "https://api.a.test/users",
            status=201,
            request={"name": "x"},
            response={"id": 3},
        ),
        entry("GET", "https://cdn.b.test/x", response={"ok": True}),
        entry("GET", "https://api.a.test/logo.png", response_mime="image/png"),
    )


def test_version() -> None:
    result = invoke("--version")
    assert result.exit_code == 0
    assert __version__ in result.output


def test_inspect(capture: Path) -> None:
    result = invoke("inspect", str(capture))
    assert result.exit_code == 0, result.output
    for text in (
        "api.a.test API",
        "/users/{user_id}",
        "cdn.b.test",
        "endpoints",
        "apiharvest show",
    ):
        assert text in result.stdout
    assert "API calls also seen on cdn.b.test" in result.stderr


def test_show_one_endpoint(capture: Path) -> None:
    result = invoke("show", str(capture), "GET /users/{user_id}")
    assert result.exit_code == 0, result.output
    assert "Get user" in result.stdout
    assert "user_id" in result.stdout
    assert "role" in result.stdout


def test_show_partial_match_lists_several(capture: Path) -> None:
    result = invoke("show", str(capture), "users")
    assert result.exit_code == 0
    assert "Get user" in result.stdout
    assert "Create user" in result.stdout


def test_show_unknown_endpoint(capture: Path) -> None:
    result = invoke("show", str(capture), "DELETE /nope")
    assert result.exit_code == 1
    assert "no endpoint matches" in result.stderr
    assert "GET /users/{user_id}" in result.stderr


def test_spec_to_stdout_is_yaml(capture: Path) -> None:
    result = invoke("spec", str(capture))
    assert result.exit_code == 0, result.output
    document = yaml.safe_load(result.stdout)
    assert list(document["paths"]) == ["/users", "/users/{user_id}"]
    assert "2 operations" in result.stderr


def test_spec_to_json_file(capture: Path, tmp_path: Path) -> None:
    out = tmp_path / "openapi.json"
    result = invoke("spec", str(capture), "-o", str(out))
    assert result.exit_code == 0, result.output
    assert json.loads(out.read_text(encoding="utf-8"))["openapi"] == "3.1.0"


def test_spec_all_hosts(capture: Path) -> None:
    result = invoke("spec", str(capture), "--all-hosts", "-f", "json")
    assert result.exit_code == 0
    assert "/x" in json.loads(result.stdout)["paths"]


def test_spec_inline_and_no_enums(capture: Path) -> None:
    result = invoke("spec", str(capture), "--inline", "--no-enums", "-f", "json")
    document = json.loads(result.stdout)
    assert "schemas" not in document.get("components", {})
    assert "enum" not in result.stdout


@pytest.mark.parametrize(("fmt", "marker"), [("text", "ENDPOINTS"), ("markdown", "## Endpoints"),
                                             ("md", "## Endpoints"), ("json", '"endpoints"'),
                                             ("ndjson", '"kind": "summary"')])  # fmt: skip
def test_report_formats(capture: Path, fmt: str, marker: str) -> None:
    result = invoke("report", str(capture), "-f", fmt)
    assert result.exit_code == 0, result.output
    assert marker in result.stdout


def test_report_to_file(capture: Path, tmp_path: Path) -> None:
    out = tmp_path / "api.md"
    result = invoke("report", str(capture), "-f", "md", "-o", str(out))
    assert result.exit_code == 0
    assert out.read_text(encoding="utf-8").startswith("# api.a.test API")


def test_missing_file(tmp_path: Path) -> None:
    result = invoke("spec", str(tmp_path / "nope.har"))
    assert result.exit_code == 1
    assert "file not found" in result.stderr


def test_no_api_calls(capture: Path) -> None:
    result = invoke("inspect", str(capture), "--host", "nothing.test")
    assert result.exit_code == 1
    assert "no API calls matching --host" in result.stderr


def test_bad_template(capture: Path) -> None:
    result = invoke("spec", str(capture), "-t", "/a/{x}/{x}")
    assert result.exit_code == 2
    assert "duplicate parameter" in result.stderr


def test_inspect_suggests_a_prefix_template(tmp_path: Path) -> None:
    capture = write_har(
        tmp_path / "repo.har",
        *(entry("GET", f"https://g.test/acme/shop/{p}", response={"ok": True, p: 1})
          for p in ("_sidebar", "tab_counts", "merge_box")),
    )  # fmt: skip
    result = invoke("inspect", str(capture))
    assert "-t '/{owner}/{repo}/**'" in result.stdout
    templated = invoke("inspect", str(capture), "-t", "/{owner}/{repo}/**")
    assert "/{owner}/{repo}/_sidebar" in templated.stdout
    assert "routes start with" not in templated.stdout


def test_svg_export_of_inspect_and_show(capture: Path, tmp_path: Path) -> None:
    image = tmp_path / "view.svg"
    result = invoke("inspect", str(capture), "--svg", str(image))
    assert result.exit_code == 0, result.output
    svg = image.read_text(encoding="utf-8")
    assert svg.startswith("<svg")
    assert "users" in svg
    assert "view saved" in result.stderr
    detail = tmp_path / "new folder" / "detail.svg"
    assert invoke("show", str(capture), "users", "--svg", str(detail)).exit_code == 0
    assert "Get&#160;user" in detail.read_text(encoding="utf-8")


def test_quiet_prints_results_only(capture: Path) -> None:
    result = invoke("-q", "spec", str(capture))
    assert result.exit_code == 0
    assert result.stderr == ""
    assert "openapi: 3.1.0" in result.stdout
    assert "reverse-engineer web APIs" not in invoke("-q", "inspect", str(capture)).stdout


def test_inspect_shows_banner_and_next_steps(capture: Path) -> None:
    result = invoke("inspect", str(capture))
    assert "reverse-engineer web APIs from browser captures" in result.stdout
    assert "apiharvest spec capture.har -o openapi.yaml" in result.stdout


def test_messages_keep_paths_and_commands_whole_outside_a_terminal(tmp_path: Path) -> None:
    for length in range(1, 60, 7):  # wherever the 80th column falls
        missing = tmp_path / ("x" * length) / "session.json"
        args = ["verify", "examples/jsonplaceholder.har", "--yes", "--session-file", str(missing)]
        result = invoke(*args)
        assert result.exit_code == 1
        assert f"no session file at {missing}: run apiharvest login\n" in result.stderr


@pytest.mark.parametrize("command", ["explore", "traffic"])
def test_explore_needs_an_interactive_terminal(command: str) -> None:
    result = invoke(command, "examples/jsonplaceholder.har")
    assert result.exit_code == 1
    assert "interactive terminal" in result.output + result.stderr


def test_explore_opens_the_explorer(monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[tuple[int, int, bool, bool]] = []

    def fake(
        report: dict[str, list[object]],
        document: object,
        *,
        calls: list[object],
        traffic: bool,
        animate: bool,
    ) -> None:
        opened.append((len(report["endpoints"]), len(calls), traffic, animate))

    monkeypatch.setattr("apiharvest.cli._interactive", lambda: True)
    monkeypatch.setattr("apiharvest.explorer.explore", fake)
    result = invoke("explore", "examples/jsonplaceholder.har", "--no-animate")
    assert result.exit_code == 0, result.output
    result = invoke("traffic", "examples/shop.har")
    assert result.exit_code == 0, result.output
    assert opened == [(13, 18, False, False), (9, 11, True, False)]


@pytest.mark.parametrize(("headers", "warned"), [({}, True), ({"Cookie": "s=1"}, False)])
def test_sanitized_chrome_export_is_reported(
    tmp_path: Path, headers: dict[str, str], warned: bool
) -> None:
    calls = [entry("GET", f"https://api.s.test/items/{i}", headers=headers, response={"id": i})
             for i in range(25)]  # fmt: skip
    for call in calls:
        call["_resourceType"] = "fetch"
    result = invoke("inspect", str(write_har(tmp_path / "c.har", *calls)))
    assert result.exit_code == 0, result.output
    assert ("cannot be detected" in " ".join((result.output + result.stderr).split())) is warned


def test_output_folders_are_created_and_write_errors_are_readable(
    capture: Path, tmp_path: Path
) -> None:
    nested = tmp_path / "out" / "client.py"
    assert invoke("-q", "sdk", str(capture), "-o", str(nested)).exit_code == 0
    assert nested.is_file()

    result = invoke("-q", "spec", str(capture), "-o", str(nested / "impossible.yaml"))
    assert result.exit_code == 1
    assert "cannot write" in result.output
