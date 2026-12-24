"""Terminal look of apiharvest.

Colors are fixed hex values, so every terminal shows the same palette instead of mapping
"green" or "magenta" to its own theme. Rich lowers them to 256 or 16 colors where needed,
and drops them for ``NO_COLOR`` or when the output is not a terminal. No dim or italic
styles: classic Windows consoles ignore them.

Glyphs come in three sets: modern terminals, classic Windows console windows (their fonts
lack ✓, braille spinners and rounded corners) and plain ASCII. ``APIHARVEST_GLYPHS`` forces one.
"""

from __future__ import annotations

import io
import os
import re
import sys
import time
from collections.abc import Callable, Generator, Iterable, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from rich import box
from rich.box import Box
from rich.console import Console, Group, RenderableType
from rich.padding import Padding
from rich.panel import Panel
from rich.status import Status
from rich.table import Table
from rich.text import Text
from rich.tree import Tree

from apiharvest import __version__
from apiharvest.diff import NOT_SEEN
from apiharvest.emit.chains import chains
from apiharvest.emit.report import returns_label
from apiharvest.emit.typesig import ref_name, short_type

type Json = dict[str, object]

# -- palette ---------------------------------------------------------------------------------
# Mid-tone colors: readable on dark and light backgrounds alike.

BRAND = ("#f6c453", "#f08a24", "#e8505b")  # wheat to coral: the harvest
ACCENT = "#f08a24"
MUTED = "#8b949e"
FAINT = "#6e7681"
BORDER = "#545d68"
PARAM = "#ff9e64"
TYPE = "#56b6f2"
LITERAL = "#e0af68"
FORMAT = "#b392f0"
GOOD = "#3fb950"
INFO = "#58a6ff"
WARN = "#d29922"
BAD = "#f85149"
INK = "#0d1117"  # text on colored badges
STRONG = "#f0f6fc"  # headline text on the explorer's dark background
METHOD_COLORS = {
    "GET": GOOD,
    "POST": WARN,
    "PUT": INFO,
    "PATCH": "#a371f7",
    "DELETE": BAD,
    "WS": "#39c5cf",
}
# Small labelled tags next to schema fields, like the ones in the launch video.
BADGES = {
    "format": (FORMAT, "#221c33"),
    "enum": (LITERAL, "#2b2415"),
    "union": (INFO, "#13233a"),
    "optional": (ACCENT, "#2e1f12"),
}
_SHORT_METHODS = {"DELETE": "DEL", "OPTIONS": "OPT"}
_PARAM = re.compile(r"(\{[^}]+\})")
_MAX_TREE_DEPTH = 6
_MAX_QUIET_HOSTS = 3  # hosts without API calls listed before "+ N more"

# -- glyphs ----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Glyphs:
    name: str
    ok: str
    fail: str
    arrow: str
    kept: str
    other: str
    bar: str
    rest: str
    prompt: str
    sep: str
    more: str
    spinner: str
    box: Box
    logo: bool
    tee: str = "├─"
    corner: str = "└─"
    back: str = "←"


FANCY = Glyphs("fancy", "✓", "✗", "→", "●", "○", "━", "─", "›", "·", "…", "dots", box.ROUNDED, True)
# Only WGL4 characters: present in Consolas and Lucida Console, the classic console fonts.
SAFE = Glyphs("safe", "√", "x", "→", "●", "○", "█", "░", "›", "·", "…", "point", box.SQUARE, True)
ASCII = Glyphs(
    "ascii",
    "+",
    "x",
    "->",
    "*",
    "o",
    "#",
    ".",
    ">",
    "|",
    "...",
    "line",
    box.ASCII,
    False,
    "|-",
    "`-",
    "<-",
)
PROFILES = {g.name: g for g in (FANCY, SAFE, ASCII)}


class _Settings:
    glyphs: Glyphs = FANCY


settings = _Settings()


def g() -> Glyphs:
    return settings.glyphs


def detect(
    console: Console, environ: Mapping[str, str] | None = None, platform: str | None = None
) -> Glyphs:
    env = os.environ if environ is None else environ
    forced = env.get("APIHARVEST_GLYPHS", "").lower()
    if forced in PROFILES:
        return PROFILES[forced]
    if not console.encoding.lower().replace("-", "").startswith("utf"):
        return ASCII
    if console.legacy_windows:
        return SAFE
    if (platform or sys.platform) == "win32" and not ("WT_SESSION" in env or "TERM_PROGRAM" in env):
        return SAFE  # cmd.exe / powershell.exe in a classic console window
    return FANCY


def configure(console: Console) -> Glyphs:
    settings.glyphs = detect(console)
    return settings.glyphs


@contextmanager
def glyph_set(glyphs: Glyphs) -> Generator[None]:
    previous = settings.glyphs
    settings.glyphs = glyphs
    try:
        yield
    finally:
        settings.glyphs = previous


# -- building blocks -------------------------------------------------------------------------


def gradient(text: str, colors: tuple[str, ...] = BRAND, style: str = "bold") -> Text:
    result = Text()
    last = max(len(text) - 1, 1)
    for i, char in enumerate(text):
        result.append(char, style=f"{style} {_mix(colors, i / last)}")
    return result


def _mix(colors: tuple[str, ...], position: float) -> str:
    if len(colors) == 1:
        return colors[0]
    scaled = position * (len(colors) - 1)
    i = min(int(scaled), len(colors) - 2)
    fraction = scaled - i
    start, end = _rgb(colors[i]), _rgb(colors[i + 1])
    return "#" + "".join(
        f"{round(a + (b - a) * fraction):02x}" for a, b in zip(start, end, strict=True)
    )


def _rgb(color: str) -> tuple[int, int, int]:
    value = color.lstrip("#")
    return int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16)


_LOGO = (
    "▄▀█ █▀█ █ █ █ ▄▀█ █▀█ █ █ █▀▀ █▀ ▀█▀",
    "█▀█ █▀▀ █ █▀█ █▀█ █▀▄ ▀▄▀ ██▄ ▄█  █ ",
)
TAGLINE = "reverse-engineer web APIs from browser captures"
NO_CREDENTIALS = (
    "No cookie or Authorization header in this capture, so authentication cannot be detected. "
    "Chrome removes them by default: in DevTools settings > Network, enable 'Allow to generate "
    "HAR with sensitive data', then export with sensitive data. Keep that file private."
)
_PIXELS = {" ": (False, False), "▀": (True, False), "▄": (False, True), "█": (True, True)}
BIG_LOGO_WIDTH = 2 * len(_LOGO[0])
_SHINE = "#ffe8c2"
_SHINE_WIDTH = 6


def big_logo(reveal: float = 1.0) -> list[Text]:
    """The logo with every half-block pixel blown up to a full cell, four rows high.

    ``reveal`` below 1 draws only the left part, with a bright leading edge (animation).
    """
    visible = round(BIG_LOGO_WIDTH * max(0.0, min(reveal, 1.0)))
    rows: list[Text] = []
    for line in _LOGO:
        for half in (0, 1):
            pixels = "".join("██" if _PIXELS[c][half] else "  " for c in line)
            row = gradient(pixels[:visible])
            if visible < BIG_LOGO_WIDTH:
                row.stylize(f"bold {_SHINE}", max(0, visible - _SHINE_WIDTH), visible)
                row.append(" " * (BIG_LOGO_WIDTH - visible))
            rows.append(row)
    return rows


def header(width: int | None = None) -> RenderableType:
    if not g().logo:
        lines = [
            Text.assemble(("apiharvest", f"bold {ACCENT}"), (f"  v{__version__}", MUTED)),
            Text(TAGLINE, style=MUTED),
        ]
    elif width is not None and width < BIG_LOGO_WIDTH + 4:
        lines = [gradient(row) for row in _LOGO]
        lines[1].append(f"   v{__version__}", style=MUTED)
        lines.append(Text(TAGLINE, style=MUTED))
    else:
        lines = big_logo()
        lines.append(Text.assemble((TAGLINE, MUTED), (f"   v{__version__}", FAINT)))
    return _pad(Group(*lines), (1, 0, 1, 2))


def section_title(title: str, count: int | None = None) -> Text:
    text = Text.assemble(("  "), (title.upper(), f"bold {ACCENT}"))
    if count is not None:
        text.append(f"  {count:,}", style=MUTED)
    return text


def method_badge(method: str) -> Text:
    color = METHOD_COLORS.get(method, MUTED)
    return Text(f" {method:^6} ", style=f"bold {INK} on {color}")


def badge(method: str) -> Text:
    """The method as a colored label, all of one width."""
    color = METHOD_COLORS.get(method, MUTED)
    return Text(f"{_SHORT_METHODS.get(method, method):^7}", style=f"bold {INK} on {color}")


def fit_path(path: str, width: int) -> str:
    """Shorten a path in the middle: the first and last segments say the most."""
    if len(path) <= width:
        return path
    segments = path.split("/")[1:]
    if len(segments) > 2:
        head, tail = segments[0], segments[-1]
        for segment in reversed(segments[1:-1]):
            longer = f"{segment}/{tail}"
            if len(head) + len(longer) + 4 > width:
                break
            tail = longer
        short = f"/{head}/…/{tail}"
        if len(short) <= width:
            return short
    keep = max(width - 1, 2)
    return f"{path[: keep // 2]}…{path[len(path) - (keep - keep // 2) :]}"


def path_text(template: str) -> Text:
    text = Text()
    for part in _PARAM.split(template):
        if _PARAM.fullmatch(part):
            text.append(part, style=f"bold {PARAM}")
        else:
            text.append(part, style="bold")
    return text


def status_style(status: int) -> str:
    if status < 300:
        return GOOD
    if status < 400:
        return INFO
    if status < 500:
        return WARN
    return f"bold {BAD}"


def statuses_text(statuses: Iterable[int]) -> Text:
    text = Text()
    for i, status in enumerate(statuses):
        if i:
            text.append(" ")
        text.append(str(status), style=status_style(status))
    return text


def type_text(type_string: str) -> Text:
    text = Text(type_string, style=LITERAL if '"' in type_string else TYPE)
    text.highlight_regex(r"<[^>]+>", FORMAT)
    text.highlight_regex(r"\bnull\b", FAINT)
    return text


def _pad(renderable: RenderableType, pad: tuple[int, int, int, int]) -> Padding:
    """Padding without trailing spaces up to the terminal width."""
    return Padding(renderable, pad, expand=False)


def check_line(
    operation: str, outcome: str, status: int | None, seconds: float, detail: str
) -> Text:
    """One endpoint of ``verify``: mark, route, status, time, then what is wrong."""
    mark, style = {
        "ok": (g().ok, GOOD),
        "changed": ("~", LITERAL),
        "failed": (g().fail, BAD),
        "skipped": ("-", MUTED),
    }[outcome]
    text = Text.assemble((f"  {mark} ", f"bold {style}"))
    text.append_text(route_text(operation))
    if status is not None:
        text.append(f"  {status}", style=status_style(status))
        text.append(f"  {seconds:.2f}s", style=FAINT)
    if detail:
        text.append(f"\n      {detail}", style=MUTED if outcome == "skipped" else style)
    return text


def check_summary(counts: Mapping[str, int]) -> Text:
    text = Text("\n  ")
    labels = (
        ("ok", "ok", GOOD),
        ("changed", "changed", LITERAL),
        ("failed", "failed", BAD),
        ("skipped", "not tried", MUTED),
    )
    for index, (key, label, style) in enumerate(labels):
        if index:
            text.append(f" {g().sep} ", style=FAINT)
        count = counts.get(key, 0)
        text.append(f"{count} {label}", style=f"bold {style}" if count else FAINT)
    return text


def change_list(changes: Sequence[tuple[str, bool, str]]) -> Text:
    """``diff``: one block per endpoint; what breaks is marked and coloured."""
    text = Text()
    current = ""
    # A capture only shows what was browsed: endpoints it misses get one line in all.
    unseen = [operation for operation, _, what in changes if what == NOT_SEEN]
    for operation, breaking, what in changes:
        if what == NOT_SEEN:
            continue
        if operation != current:
            current = operation
            text.append("\n  ")
            text.append_text(route_text(operation))
        mark, style = (g().fail, BAD) if breaking else ("~", MUTED)
        text.append(f"\n      {mark} {what}", style=style)
    if unseen:
        text.append(f"\n\n  {len(unseen)} endpoints not seen in the new capture", style=MUTED)
    broken = sum(breaking for _, breaking, _ in changes)
    text.append("\n\n  ")
    text.append(f"{broken} breaking", style=f"bold {BAD}" if broken else f"bold {GOOD}")
    text.append(f" {g().sep} {len(changes) - broken - len(unseen)} other changes", style=FAINT)
    return text


def note(message: str) -> Text:
    return Text.assemble(("  note ", f"bold {INFO}"), (message, MUTED))


def success(message: str) -> Text:
    return Text.assemble((f"  {g().ok} ", f"bold {GOOD}"), message)


def error(message: str) -> Text:
    return Text.assemble((f"  {g().fail} error ", f"bold {BAD}"), message)


def hint(text: str) -> Text:
    return Text(f"  {text}", style=MUTED)


# -- live pipeline ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Step:
    name: str
    detail: str
    seconds: float


class Pipeline:
    """A spinner while each analysis step runs, then one line per finished step."""

    def __init__(self, console: Console, *, live: bool) -> None:
        self.console = console
        self.live = live
        self.steps: list[Step] = []
        self._status: Status | None = None

    def __enter__(self) -> Pipeline:
        if self.live:
            self._status = self.console.status("", spinner=g().spinner, spinner_style=ACCENT)
            self._status.start()
        return self

    def __exit__(self, *exc: object) -> None:
        if self._status is not None:
            self._status.stop()
            self._status = None

    def run[T](
        self, name: str, doing: str, work: Callable[[], T], describe: Callable[[T], str]
    ) -> T:
        if self._status is not None:
            self._status.update(Text.assemble((doing, "bold"), (g().more, MUTED)))
        start = time.perf_counter()
        result = work()
        step = Step(name, describe(result), time.perf_counter() - start)
        self.steps.append(step)
        if self.live:
            self.console.print(step_line(step))
        return result

    def renderable(self) -> RenderableType:
        return _pad(Group(*(step_line(s) for s in self.steps)), (0, 0, 1, 0))


def step_line(step: Step) -> Text:
    ms = step.seconds * 1000
    timing = f"{ms:,.0f} ms" if ms < 1000 else f"{step.seconds:.2f} s"
    return Text.assemble(
        (f"  {g().ok} ", f"bold {GOOD}"),
        (f"{step.name:<9}", "bold"),
        f"{step.detail:<46}",
        (f"{timing:>9}", FAINT),
    )


# -- inspect ---------------------------------------------------------------------------------


def summary_panel(report: Json) -> RenderableType:
    summary = cast(Json, report["summary"])
    auth = cast(list[Json], report["auth"])
    stats = [
        ("requests", f"{cast(int, summary['requests']):,}", "bold"),
        ("API calls", f"{cast(int, summary['apiCalls']):,}", "bold"),
        ("endpoints", f"{cast(int, summary['endpoints']):,}", f"bold {ACCENT}"),
        ("paths", f"{cast(int, summary['paths']):,}", f"bold {TYPE}"),
        ("schemas", f"{len(cast(Json, report['schemas'])):,}", f"bold {FORMAT}"),
        ("auth", str(len(auth)) if auth else "—", f"bold {LITERAL}"),
    ]
    grid = Table.grid(padding=(0, 2))
    for _ in stats:
        grid.add_column(justify="center", min_width=9)
    grid.add_row(*(Text(value, style=style) for _, value, style in stats))
    grid.add_row(*(Text(label, style=MUTED) for label, _, _ in stats))
    hosts = ", ".join(cast(list[str], summary["hosts"]))
    panel = Panel(
        grid,
        title=Text.assemble(" ", (str(report["title"]), "bold"), " "),
        title_align="left",
        subtitle=Text(f" {hosts} ", style=MUTED),
        subtitle_align="right",
        box=g().box,
        border_style=ACCENT,
        padding=(1, 2),
        expand=False,
    )
    return _pad(panel, (0, 0, 1, 2))


def hosts_block(total: Mapping[str, int], api: Mapping[str, int], kept: Iterable[str]) -> Group:
    kept_set = set(kept)
    ranked = sorted(total.items(), key=lambda item: (-api.get(item[0], 0), -item[1], item[0]))
    busy = [(h, n) for h, n in ranked if api.get(h, 0)]
    quiet = [(h, n) for h, n in ranked if not api.get(h, 0)]
    top = max((api.get(h, 0) for h, _ in busy), default=1)
    grid = Table.grid(padding=(0, 2))
    grid.add_column()
    grid.add_column(no_wrap=True)
    grid.add_column(justify="right")
    grid.add_column(no_wrap=True)
    grid.add_column(justify="right")
    for host, count in busy + quiet[:_MAX_QUIET_HOSTS]:
        calls = api.get(host, 0)
        chosen = host in kept_set
        bar = Text()
        if calls:
            filled = max(1, round(calls / top * 20))
            bar.append(g().bar * filled, style=ACCENT if chosen else MUTED)
            bar.append(g().rest * (20 - filled), style=BORDER)
        else:
            bar.append(g().sep, style=FAINT)
        grid.add_row(
            Text(g().kept, style=GOOD) if chosen else Text(g().other, style=FAINT),
            Text(host, style="bold" if chosen else MUTED),
            Text(f"{count:,} req", style=MUTED),
            bar,
            Text(f"{calls:,} API" if calls else "", style="bold" if chosen else MUTED),
        )
    parts: list[RenderableType] = [section_title("Hosts", len(total)), _pad(grid, (1, 0, 0, 2))]
    hidden = len(quiet) - _MAX_QUIET_HOSTS
    if hidden > 0:
        parts.append(hint(f"  + {hidden} more hosts with no API calls (assets, CDNs, analytics)"))
    parts.append(Text())
    return Group(*parts)


def endpoints_block(endpoints: list[Json]) -> Group:
    table = Table(
        box=None,
        show_edge=False,
        pad_edge=False,
        header_style=FAINT,
        padding=(0, 1),
    )
    table.add_column("", no_wrap=True)
    table.add_column("path", no_wrap=True)
    table.add_column("calls", justify="right")
    table.add_column("status", no_wrap=True)
    table.add_column("returns", overflow="ellipsis", max_width=36, no_wrap=True)
    table.add_column("", no_wrap=True)
    previous_tag: object = None
    for e in endpoints:
        if e["tag"] != previous_tag:
            if previous_tag is not None:
                table.add_row()
            table.add_row("", Text(str(e["tag"]), style=f"bold {ACCENT}"))
            previous_tag = e["tag"]
        responses = cast(list[Json], e["responses"])
        table.add_row(
            method_badge(str(e["method"])),
            path_text(str(e["path"])),
            str(e["calls"]),
            statuses_text(cast(int, r["status"]) for r in responses),
            type_text(returns_label(responses)),
            _chips(e),
        )
    return Group(section_title("Endpoints", len(endpoints)), _pad(table, (1, 0, 1, 2)))


def chains_block(endpoints: list[Json], limit: int = 8, fan_out: int = 4) -> Group | None:
    """Which response gives the values other endpoints ask for."""
    found = chains(endpoints)
    if not found:
        return None
    shown = [(chain, chain.into[:fan_out]) for chain in found[:limit]]
    width = max(len(name) for _, into in shown for name, _ in into)
    rows: list[RenderableType] = []
    for chain, into in shown:
        rows.append(Text.assemble(source_text(chain.source), "  ", (chain.take, TYPE)))
        hidden = len(chain.into) - len(into)
        for position, (name, consumer) in enumerate(into):
            last = position == len(into) - 1 and not hidden
            line = Text.assemble((f"  {g().corner if last else g().tee}{g().arrow} ", FAINT))
            line.append(f"{name:<{width}}  ", style=f"bold {PARAM}")
            line.append_text(route_text(consumer))
            rows.append(line)
        if hidden:
            rows.append(Text(f"  {g().corner}{g().arrow} +{hidden} more", style=MUTED))
    if len(found) > limit:
        rows.append(hint(f"{len(found) - limit} more values travel; see show"))
    total = sum(len(c.into) for c in found)
    return Group(section_title("Chains", total), _pad(Group(*rows), (1, 0, 1, 2)))


def source_text(source: str) -> Text:
    """``GET /users``, or a page: its host is dimmed so the route stands out."""
    method, _, rest = source.partition(" ")
    if "://" not in rest:
        return route_text(source)
    host, slash, path = rest.split("://", 1)[1].partition("/")
    text = Text.assemble((method, f"bold {METHOD_COLORS.get(method, MUTED)}"), " ")
    text.append(f"page {host}", style=MUTED)
    text.append_text(path_text(slash + path))
    return text


def route_text(route: str) -> Text:
    method, _, path = route.partition(" ")
    text = Text.assemble((f"{method:<6} ", f"bold {METHOD_COLORS.get(method, MUTED)}"))
    text.append_text(path_text(path))
    return text


def _chips(endpoint: Json) -> Text:
    text = Text()
    if endpoint["security"]:
        text.append("auth ", style=LITERAL)
    pagination = cast(Json | None, endpoint["pagination"])
    if pagination:
        text.append(f"paged{g().sep}{pagination['style']} ", style=TYPE)
    if endpoint["requestBody"]:
        text.append("body", style=MUTED)
    return text


def next_steps(captures: list[str], first: str, tip: str | None) -> Group:
    name = " ".join(f'"{c}"' if " " in c else c for c in captures)
    commands = [
        (f"apiharvest explore {name}", "browse everything, full screen"),
        (f'apiharvest show {name} "{first}"', "one endpoint in detail"),
        (f"apiharvest sdk {name} -o client.py", "Python client that runs"),
        (f"apiharvest verify {name}", "call it on the live site"),
        (f"apiharvest spec {name} -o openapi.yaml", "OpenAPI 3.1 spec"),
        (f"apiharvest report {name} -f md -o API.md", "readable report"),
    ]
    grid = Table.grid(padding=(0, 2))
    for _ in range(3):
        grid.add_column(no_wrap=True)
    for command, what in commands:
        grid.add_row(
            Text(g().prompt, style=f"bold {ACCENT}"), Text(command), Text(what, style=MUTED)
        )
    parts: list[RenderableType] = [section_title("Next"), _pad(grid, (1, 0, 0, 2))]
    if tip:
        parts.append(_pad(Text.assemble(("tip ", f"bold {LITERAL}"), tip), (1, 0, 0, 2)))
    parts.append(Text())
    return Group(*parts)


# -- show ------------------------------------------------------------------------------------


def endpoint_detail(endpoint: Json, schemas: Mapping[str, Json]) -> RenderableType:
    title = Text.assemble(
        " ", method_badge(str(endpoint["method"])), " ", path_text(str(endpoint["path"])), " "
    )
    calls = cast(int, endpoint["calls"])
    sep = (f"  {g().sep}  ", FAINT)
    meta = Text.assemble(
        (str(endpoint["summary"]), "bold"),
        sep,
        (f"{calls} call{'s' if calls != 1 else ''}", ""),
        sep,
        ("tag ", MUTED),
        (str(endpoint["tag"]), ACCENT),
        sep,
        (", ".join(cast(list[str], endpoint["hosts"])), MUTED),
    )
    parts: list[RenderableType] = [meta]

    parameters = cast(list[Json], endpoint["parameters"])
    if parameters:
        table = Table(box=None, header_style=FAINT, show_edge=False, pad_edge=False)
        for column in ("name", "in", "type", ""):
            table.add_column(column, no_wrap=True)
        for p in parameters:
            table.add_row(
                Text(str(p["name"]), style=f"bold {PARAM}" if p["in"] == "path" else "bold"),
                Text(str(p["in"]), style=MUTED),
                type_text(str(p["type"])),
                Text("required", style="bold") if p["required"] else Text("optional", style=FAINT),
            )
        parts += [_label("Parameters"), _pad(table, (0, 0, 0, 2))]

    needs = cast(list[Json], endpoint["needs"])
    if needs:
        table = Table.grid(padding=(0, 2))
        for _ in range(4):
            table.add_column(no_wrap=True)
        for need in needs:
            table.add_row(
                Text(str(need["name"]), style=f"bold {PARAM}"),
                Text.assemble((f"{g().back} ", MUTED), source_text(str(need["from"]))),
                Text(str(need["take"]), style=TYPE),
                Text(f"{need['seen']}/{need['calls']} calls", style=FAINT),
            )
        parts += [_label("Needs first"), _pad(table, (0, 0, 0, 2))]

    body = cast(Json | None, endpoint["requestBody"])
    if body is not None:
        extra = f"{body['mime']}  {g().sep}  {'required' if body['required'] else 'optional'}"
        parts += [
            _label("Request body", extra),
            _pad(schema_tree(body["schema"], schemas), (0, 0, 0, 2)),
        ]

    parts.append(_label("Responses"))
    for r in cast(list[Json], endpoint["responses"]):
        status = cast(int, r["status"])
        head = Text.assemble(
            (f"{status} ", f"bold {status_style(status)}"),
            (str(r["description"]), status_style(status)),
            (f"   seen {r['count']}x", FAINT),
        )
        if r.get("redirect"):
            head.append(f"   {g().arrow} Location", style=MUTED)
        if "schema" in r:
            head.append(f"   {r['mime']}", style=MUTED)
            parts += [
                _pad(head, (0, 0, 0, 2)),
                _pad(schema_tree(r["schema"], schemas), (0, 0, 0, 4)),
            ]
        else:
            parts.append(_pad(head, (0, 0, 0, 2)))

    pagination = cast(Json | None, endpoint["pagination"])
    if pagination:
        line = Text.assemble((str(pagination["style"]), f"bold {TYPE}"))
        for key in ("parameters", "responseFields"):
            values = cast(list[str], pagination.get(key, []))
            if values:
                line.append(f"   {key} ", style=MUTED)
                line.append(", ".join(values), style="bold")
        parts += [_label("Pagination"), _pad(line, (0, 0, 0, 2))]
    security = cast(list[str], endpoint["security"])
    if security:
        parts += [_label("Auth"), _pad(Text(", ".join(security), style=LITERAL), (0, 0, 0, 2))]
    panel = Panel(
        Group(*parts),
        title=title,
        title_align="left",
        box=g().box,
        border_style=METHOD_COLORS.get(str(endpoint["method"]), BORDER),
        padding=(1, 2),
        expand=False,
    )
    return _pad(panel, (0, 0, 1, 2))


def _label(title: str, extra: str = "") -> Text:
    text = Text.assemble("\n", (title.upper(), f"bold {MUTED}"))
    if extra:
        text.append(f"   {extra}", style=FAINT)
    return text


def schema_tree(schema: object, schemas: Mapping[str, Json]) -> Tree:
    tree = Tree(node_label(None, schema, required=True), guide_style=BORDER)
    _grow(tree, schema, schemas, depth=0, seen=frozenset())
    return tree


def node_label(name: str | None, schema: object, required: bool) -> Text:
    """``name?: type [badges]``, one line of a schema tree."""
    text = Text()
    if name is not None:
        text.append(name, style="bold")
        if not required:
            text.append("?", style=ACCENT)
        text.append(": ", style=FAINT)
    shown = short_type(schema)
    text.append_text(type_text(shown))
    for badge in _badges(schema, shown, required or name is None):
        foreground, background = BADGES[badge]
        text.append(" ")
        text.append(f" {badge} ", style=f"{foreground} on {background}")
    return text


def _badges(schema: object, shown: str, required: bool) -> list[str]:
    s = cast(Json, schema) if isinstance(schema, dict) else {}
    found: list[str] = []
    if "format" in s and s.get("type") == "string":
        found.append("format")
    if "enum" in s:
        found.append("enum")
    elif " | " in shown:
        found.append("union")
    if not required:
        found.append("optional")
    return found


def schema_children(
    schema: object, schemas: Mapping[str, Json], seen: frozenset[str]
) -> list[tuple[Text, object, frozenset[str]]]:
    """The lines under a schema node: ``(label, sub-schema, refs already open)``."""
    if not isinstance(schema, dict):
        return []
    s = cast(Json, schema)
    name = ref_name(s)
    if name is not None:
        if name in seen or name not in schemas:
            return []
        return schema_children(schemas[name], schemas, seen | {name})
    if s.get("type") == "array" or s.get("type") == ["array", "null"]:
        return schema_children(s.get("items"), schemas, seen)
    for combinator in ("oneOf", "anyOf"):
        members = s.get(combinator)
        if isinstance(members, list):
            return [
                (Text.assemble(("one of ", MUTED), type_text(short_type(m))), m, seen)
                for m in cast(list[object], members)
                if not _is_null(m)
            ]
    result: list[tuple[Text, object, frozenset[str]]] = []
    extra = s.get("additionalProperties")
    if isinstance(extra, dict):
        extra_schema = cast(Json, extra)
        result.append(
            (node_label("[key: string]", extra_schema, required=True), extra_schema, seen)
        )
    properties = s.get("properties")
    if isinstance(properties, dict):
        required = set(cast(list[str], s.get("required", [])))
        result += [
            (node_label(key, sub, key in required), sub, seen)
            for key, sub in cast(Json, properties).items()
        ]
    return result


def _grow(
    tree: Tree, schema: object, schemas: Mapping[str, Json], depth: int, seen: frozenset[str]
) -> None:
    if depth >= _MAX_TREE_DEPTH:
        return
    for label, sub, opened in schema_children(schema, schemas, seen):
        _grow(tree.add(label), sub, schemas, depth + 1, opened)


def _is_null(schema: object) -> bool:
    return isinstance(schema, dict) and cast(Json, schema).get("type") == "null"


# -- SVG export ------------------------------------------------------------------------------


def save_svg(renderables: list[RenderableType], path: Path, title: str) -> None:
    """Render to an SVG image, sized to the content, whatever the current terminal is."""
    probe = Console(width=240, file=io.StringIO(), force_terminal=True, color_system="truecolor")
    widest = max((probe.measure(r).maximum for r in renderables), default=80)
    console = Console(
        record=True,
        width=min(max(widest + 2, 80), 180),
        file=io.StringIO(),
        force_terminal=True,
        color_system="truecolor",
        legacy_windows=False,
    )
    for renderable in renderables:
        console.print(renderable)
    console.save_svg(str(path), title=title)
