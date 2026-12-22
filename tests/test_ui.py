from pathlib import Path

import pytest
from rich.console import Console

from apiharvest import ui

# Glyph sets must render in the classic Windows console fonts (Consolas, Lucida Console):
# WGL4 characters only, besides ASCII.
WGL4_EXTRA = set("●○█░›·…→√∙▄▀▌▐■□─│┌┐└┘├┤┬┴┼—")


def _console(encoding: str = "utf-8") -> Console:
    class _Stream:
        def __init__(self) -> None:
            self.encoding = encoding

        def write(self, text: str) -> int:
            return len(text)

        def flush(self) -> None:
            pass

    return Console(file=_Stream(), legacy_windows=False)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("environ", "platform", "encoding", "expected"),
    [
        ({}, "linux", "utf-8", "fancy"),
        ({}, "darwin", "utf-8", "fancy"),
        ({"WT_SESSION": "x"}, "win32", "utf-8", "fancy"),
        ({"TERM_PROGRAM": "vscode"}, "win32", "utf-8", "fancy"),
        ({}, "win32", "utf-8", "safe"),
        ({}, "linux", "ascii", "ascii"),
        ({"APIHARVEST_GLYPHS": "ascii"}, "linux", "utf-8", "ascii"),
        ({"APIHARVEST_GLYPHS": "SAFE"}, "darwin", "utf-8", "safe"),
    ],
)
def test_glyph_detection(
    environ: dict[str, str], platform: str, encoding: str, expected: str
) -> None:
    assert ui.detect(_console(encoding), environ, platform).name == expected


def test_safe_glyphs_exist_in_classic_console_fonts() -> None:
    safe = ui.SAFE
    chars = "".join(
        [
            safe.ok,
            safe.fail,
            safe.arrow,
            safe.kept,
            safe.other,
            safe.bar,
            safe.rest,
            safe.prompt,
            safe.sep,
            safe.more,
            *ui._LOGO,
        ]
    )  # pyright: ignore[reportPrivateUsage]
    assert {c for c in chars if ord(c) > 127} <= WGL4_EXTRA
    assert all(ord(c) < 128 for c in "".join([ui.ASCII.ok, ui.ASCII.bar, ui.ASCII.prompt]))


def test_gradient_runs_from_first_to_last_color() -> None:
    text = ui.gradient("abc", ("#000000", "#ffffff"), style="")
    colors = [str(span.style).strip() for span in text.spans]
    assert colors == ["#000000", "#808080", "#ffffff"]


def test_glyph_set_is_temporary() -> None:
    before = ui.g()
    with ui.glyph_set(ui.ASCII):
        assert ui.g() is ui.ASCII
    assert ui.g() is before


def test_pipeline_records_steps_without_live_output() -> None:
    console = _console()
    with ui.Pipeline(console, live=False) as pipe:
        value = pipe.run("read", "reading", lambda: 42, lambda v: f"{v} things")
    assert value == 42
    assert [(s.name, s.detail) for s in pipe.steps] == [("read", "42 things")]


def test_save_svg_fits_content(tmp_path: Path) -> None:
    target = tmp_path / "x.svg"
    ui.save_svg([ui.header(), ui.method_badge("GET")], target, "demo")
    assert target.read_text(encoding="utf-8").startswith("<svg")
