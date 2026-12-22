"""Command line: ``explore``, ``inspect``, ``show``, ``sdk``, ``spec`` and ``report``."""

from __future__ import annotations

import io
import json
import os
import re
import sys
from collections import Counter
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Annotated, NoReturn, cast
from urllib.parse import urlsplit

import typer
from rich.console import Console, RenderableType

from apiharvest import __version__, ui
from apiharvest.emit.openapi import dump, to_openapi
from apiharvest.emit.report import CaptureInfo, build_report, render
from apiharvest.emit.sdk import to_sdk
from apiharvest.infer.paths import DEFAULT_THRESHOLD, split_path
from apiharvest.infer.schema import InferOptions
from apiharvest.ingest.filter import Selection, choose
from apiharvest.ingest.har import Capture, Exchange, HarError, load_har, merge
from apiharvest.model import ApiModel, build_model

app = typer.Typer(
    help="Reverse-engineer web APIs from browser captures (HAR): routes, schemas, auth, OpenAPI.",
    no_args_is_help=True,
    add_completion=False,
    rich_markup_mode="rich",
)
out = Console(highlight=False)
err = Console(stderr=True, highlight=False)


class SpecFormat(StrEnum):
    yaml = "yaml"
    json = "json"


class ReportFormat(StrEnum):
    text = "text"
    markdown = "markdown"
    md = "md"
    json = "json"
    ndjson = "ndjson"


CaptureArg = Annotated[
    list[Path],
    typer.Argument(
        metavar="CAPTURE...",
        help="HAR files from DevTools, Charles, Proxyman or mitmproxy. Several captures of the"
        " same site are merged.",
    ),
]
HostOpt = Annotated[
    list[str] | None,
    typer.Option(
        "--host", "-H", help="Keep only these hosts. Wildcards: [cyan]'*.example.com'[/]."
    ),
]
AllHostsOpt = Annotated[
    bool, typer.Option("--all-hosts", "-A", help="Keep every host (default: the busiest API host).")
]
TemplateOpt = Annotated[
    list[str] | None,
    typer.Option(
        "--template",
        "-t",
        help="Force a route ([cyan]'/repos/{owner}/{repo}'[/])"
        " or a prefix ([cyan]'/{owner}/{repo}/**'[/]).",
    ),
]
ThresholdOpt = Annotated[
    int,
    typer.Option(
        "--param-threshold",
        min=0,
        help="Same-shape sibling words needed to turn a segment into a parameter. 0 = never.",
    ),
]
EnumsOpt = Annotated[
    bool,
    typer.Option(help="Detect enums and tagged unions (vocabulary words only, never ids)."),
]
OutputOpt = Annotated[
    Path | None, typer.Option("--output", "-o", help="Write here instead of stdout.")
]
SvgOpt = Annotated[
    Path | None,
    typer.Option("--svg", help="Also save this view as an SVG image (README, issues, slides)."),
]


class _State:
    quiet = False


state = _State()


@dataclass(frozen=True, slots=True)
class Analysis:
    name: str
    capture: Capture
    selection: Selection
    model: ApiModel

    def report(self, enums: bool = True) -> dict[str, object]:
        return self.build(enums=enums)[1]

    def build(self, enums: bool = True) -> tuple[dict[str, object], dict[str, object]]:
        """The OpenAPI document and the report made from it."""
        document = to_openapi(self.model, options=InferOptions(enums=enums))
        info = CaptureInfo(
            name=self.name,
            requests=len(self.capture.exchanges),
            skipped=self.capture.skipped,
            other_hosts=tuple(self.selection.others),
            without_credentials=self.capture.without_credentials,
        )
        return document, build_report(self.model, document, info)


def _interactive() -> bool:
    return out.is_terminal and sys.stdin.isatty()


def _version(value: bool) -> None:
    if value:
        out.print(f"apiharvest {__version__}")
        raise typer.Exit


@app.callback()
def main(
    version: Annotated[
        bool, typer.Option("--version", callback=_version, is_eager=True, help="Show version.")
    ] = False,
    quiet: Annotated[
        bool, typer.Option("--quiet", "-q", help="Results only: no banner, progress or notes.")
    ] = False,
) -> None:
    """Reverse-engineer web APIs from browser captures (HAR).

    Colors follow [cyan]NO_COLOR[/] / [cyan]FORCE_COLOR[/]. Glyphs adapt to the terminal;
    force a set with [cyan]APIHARVEST_GLYPHS=fancy|safe|ascii[/].
    """
    _force_utf8()
    ui.configure(err)
    state.quiet = quiet


@app.command()
def explore(
    capture: CaptureArg,
    host: HostOpt = None,
    all_hosts: AllHostsOpt = False,
    template: TemplateOpt = None,
    param_threshold: ThresholdOpt = DEFAULT_THRESHOLD,
    enums: EnumsOpt = True,
    animate: Annotated[
        bool, typer.Option(help="Opening animation. Off with [cyan]NO_COLOR[/] too.")
    ] = True,
) -> None:
    """Full-screen explorer: browse endpoints, schemas and ready-made client code."""
    if not _interactive():
        _fail("explore needs an interactive terminal. Use inspect, show or report instead.")
    with _pipeline() as pipe:
        analysis = _analyze(pipe, capture, host, all_hosts, template, param_threshold)
        document, report = pipe.run(
            "schemas",
            "inferring schemas",
            lambda: analysis.build(enums=enums),
            lambda built: _describe(built[1]),
        )
    # Textual is slow to import: only this command pays for it.
    from apiharvest.explorer import explore as run_explorer  # noqa: PLC0415

    run_explorer(report, document, animate=animate and "NO_COLOR" not in os.environ)


@app.command()
def inspect(
    capture: CaptureArg,
    host: HostOpt = None,
    all_hosts: AllHostsOpt = False,
    template: TemplateOpt = None,
    param_threshold: ThresholdOpt = DEFAULT_THRESHOLD,
    enums: EnumsOpt = True,
    svg: SvgOpt = None,
) -> None:
    """Overview of a capture: hosts, endpoints, statuses, return types."""
    if not state.quiet and all(path.is_file() for path in capture):
        out.print(ui.header(out.width))
    with _pipeline() as pipe:
        analysis = _analyze(pipe, capture, host, all_hosts, template, param_threshold)
        report = pipe.run(
            "schemas", "inferring schemas", lambda: analysis.report(enums=enums), _describe
        )
    _note_hosts(analysis)
    total = Counter(e.host for e in analysis.capture.exchanges)
    endpoints = cast(list[dict[str, object]], report["endpoints"])
    tip = prefix_tip(analysis.model.paths) if not template else None

    def view() -> list[RenderableType]:
        linked = ui.chains_block(endpoints)
        return [
            ui.summary_panel(report),
            ui.hosts_block(total, analysis.selection.api_per_host, analysis.selection.hosts),
            ui.endpoints_block(endpoints),
            *([linked] if linked else []),
            ui.next_steps([p.name for p in capture], analysis.model.operations[0].key, tip),
        ]

    for renderable in view():
        out.print(renderable)
    if svg is not None:
        with ui.glyph_set(ui.FANCY):
            frames = [ui.header(), pipe.renderable(), *view()]
        _save_svg(frames, svg, f"apiharvest inspect {analysis.name}")


@app.command()
def show(
    capture: CaptureArg,
    endpoint: Annotated[
        str, typer.Argument(help="'GET /users/{user_id}', or any part of it: 'users', 'POST'.")
    ],
    host: HostOpt = None,
    all_hosts: AllHostsOpt = False,
    template: TemplateOpt = None,
    param_threshold: ThresholdOpt = DEFAULT_THRESHOLD,
    enums: EnumsOpt = True,
    svg: SvgOpt = None,
) -> None:
    """Details of matching endpoints: parameters, body and response schemas as trees."""
    with _pipeline() as pipe:
        analysis = _analyze(pipe, capture, host, all_hosts, template, param_threshold)
        matches = analysis.model.find(endpoint)
        if not matches:
            known = "\n".join(f"    {op.key}" for op in analysis.model.operations[:15])
            _fail(f"no endpoint matches {endpoint!r}. Known endpoints:\n{known}")
        report = pipe.run(
            "schemas", "inferring schemas", lambda: analysis.report(enums=enums), _describe
        )
    _note_hosts(analysis)
    endpoints = {
        f"{e['method']} {e['path']}": e for e in cast(list[dict[str, object]], report["endpoints"])
    }
    schemas = cast(dict[str, dict[str, object]], report["schemas"])
    resolved = {name: cast(dict[str, object], s["schema"]) for name, s in schemas.items()}

    def view() -> list[RenderableType]:
        panels = [ui.endpoint_detail(endpoints[op.key], resolved) for op in matches[:10]]
        if len(matches) > 10:
            panels.append(ui.hint(f"{len(matches) - 10} more match; narrow the query"))
        return panels

    out.print()
    for renderable in view():
        out.print(renderable)
    if svg is not None:
        with ui.glyph_set(ui.FANCY):
            frames = [pipe.renderable(), *view()]
        _save_svg(frames, svg, f"apiharvest show {analysis.name}")


@app.command()
def sdk(
    capture: CaptureArg,
    output: OutputOpt = None,
    host: HostOpt = None,
    all_hosts: AllHostsOpt = False,
    template: TemplateOpt = None,
    param_threshold: ThresholdOpt = DEFAULT_THRESHOLD,
    enums: EnumsOpt = True,
) -> None:
    """Write a Python client that runs: one method per endpoint, call chains wired.

    The client needs httpx and Python 3.11+. It holds no value from the capture.
    """
    with _pipeline() as pipe:
        analysis = _analyze(pipe, capture, host, all_hosts, template, param_threshold)
        source = pipe.run(
            "client",
            "writing the Python client",
            lambda: to_sdk(analysis.report(enums=enums)),
            lambda s: f"{s.count(chr(10)):,} lines of Python",
        )
    _note_hosts(analysis)
    _emit(source, output)
    if output and not state.quiet:
        err.print(ui.success(f"client {ui.g().arrow} {output}  (pip install httpx)"))


@app.command()
def spec(
    capture: CaptureArg,
    output: OutputOpt = None,
    fmt: Annotated[
        SpecFormat | None,
        typer.Option("--format", "-f", help="Default: from the -o extension, else yaml."),
    ] = None,
    host: HostOpt = None,
    all_hosts: AllHostsOpt = False,
    template: TemplateOpt = None,
    title: Annotated[str | None, typer.Option(help="API title in the spec.")] = None,
    param_threshold: ThresholdOpt = DEFAULT_THRESHOLD,
    enums: EnumsOpt = True,
    inline: Annotated[bool, typer.Option(help="Inline schemas instead of components.")] = False,
) -> None:
    """Write an OpenAPI 3.1 spec (YAML or JSON)."""
    with _pipeline() as pipe:
        analysis = _analyze(pipe, capture, host, all_hosts, template, param_threshold)
        document = pipe.run(
            "spec",
            "writing OpenAPI 3.1",
            lambda: to_openapi(
                analysis.model,
                title=title,
                options=InferOptions(enums=enums),
                components=not inline,
            ),
            lambda d: f"{len(cast(dict[str, object], d['paths']))} paths, OpenAPI 3.1",
        )
    _note_hosts(analysis)
    chosen = fmt or (
        SpecFormat.json if output and output.suffix.lower() == ".json" else SpecFormat.yaml
    )
    _emit(dump(document, chosen.value), output)
    model = analysis.model
    components = cast(dict[str, dict[str, object]], document.get("components", {}))
    if not state.quiet:
        g = ui.g()
        err.print(
            ui.success(
                f"{len(model.operations)} operations {g.sep} {len(model.paths)} paths {g.sep} "
                f"{len(components.get('schemas', {}))} schemas {g.sep} "
                f"from {model.requests} API calls" + (f"  {g.arrow} {output}" if output else "")
            )
        )


@app.command()
def report(
    capture: CaptureArg,
    fmt: Annotated[
        ReportFormat, typer.Option("--format", "-f", help="Report format.")
    ] = ReportFormat.text,
    output: OutputOpt = None,
    host: HostOpt = None,
    all_hosts: AllHostsOpt = False,
    template: TemplateOpt = None,
    param_threshold: ThresholdOpt = DEFAULT_THRESHOLD,
    enums: EnumsOpt = True,
) -> None:
    """Readable report: [cyan]text[/], [cyan]markdown[/], [cyan]json[/] or [cyan]ndjson[/].

    ndjson writes one JSON object per line (summary, endpoints, schemas), ready for jq.
    """
    name = "markdown" if fmt is ReportFormat.md else fmt.value
    with _pipeline() as pipe:
        analysis = _analyze(pipe, capture, host, all_hosts, template, param_threshold)
        text = pipe.run(
            "report",
            f"rendering {name}",
            lambda: render(analysis.report(enums=enums), name),
            lambda t: f"{name}, {len(t.encode('utf-8')) / 1024:,.1f} KB",
        )
    _note_hosts(analysis)
    _emit(text, output)
    if output and not state.quiet:
        err.print(ui.success(f"{name} report {ui.g().arrow} {output}"))


@app.command()
def record(
    url: Annotated[str, typer.Argument(metavar="URL", help="Site to browse.")],
    output: Annotated[
        Path | None, typer.Option("--output", "-o", help="Default: captures/<host>.har.")
    ] = None,
    browser: Annotated[
        str | None,
        typer.Option(help="Chrome, Edge, Chromium or Brave. Env: [cyan]APIHARVEST_BROWSER[/]."),
    ] = None,
) -> None:
    """Browse a site in a separate browser window and save the capture. No DevTools needed.

    The window has an empty profile: sign in there, use the site, then close it (or Ctrl+C).
    The capture holds your session: typed passwords are blanked, cookies and tokens are not.
    """
    # The browser and its protocol are only needed here.
    from apiharvest.live.record import RecordError, write_har  # noqa: PLC0415
    from apiharvest.live.record import record as record_session  # noqa: PLC0415

    address = url if "://" in url else f"https://{url}"
    host = urlsplit(address).hostname
    if urlsplit(address).scheme not in ("http", "https") or not host:
        _fail(f"{url!r} is not a web address", code=2)
    path = output or _free_path(Path("captures"), host)
    sep = ui.g().sep
    err.print(
        ui.note(
            "a separate browser window opens, with an empty profile. Sign in and use the site, "
            "then close the window."
        )
    )
    try:
        with err.status(
            "starting the browser", spinner=ui.g().spinner, spinner_style=ui.ACCENT
        ) as status:
            entries = record_session(
                address,
                browser=browser,
                progress=lambda n: status.update(
                    f"recording {sep} {n:,} requests {sep} close the window to finish"
                ),
            )
    except RecordError as exc:
        _fail(str(exc))
    if not entries:
        _fail("nothing was recorded")
    try:
        write_har(entries, path)
        if output is None and not (path.parent / ".gitignore").exists():
            (path.parent / ".gitignore").write_text("*\n", encoding="utf-8")  # never committed
    except OSError as exc:
        _fail(f"cannot write {path}: {exc.strerror or exc}")
    err.print(ui.success(f"{len(entries):,} requests {ui.g().arrow} {path}"))
    err.print(ui.note("this file holds your session: do not share or commit it"))
    name = f'"{path}"' if " " in str(path) else str(path)
    for command in ("inspect", "sdk", "verify"):
        err.print(ui.hint(f"apiharvest {command} {name}"))


@app.command()
def verify(
    capture: CaptureArg,
    host: HostOpt = None,
    all_hosts: AllHostsOpt = False,
    template: TemplateOpt = None,
    param_threshold: ThresholdOpt = DEFAULT_THRESHOLD,
    session: Annotated[
        bool, typer.Option(help="Sign the calls with the cookies and tokens of the capture.")
    ] = True,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Send without asking.")] = False,
    delay: Annotated[float, typer.Option(min=0, help="Seconds between calls.")] = 0.5,
    limit: Annotated[int, typer.Option(min=1, help="Most endpoints to try.")] = 50,
    strict: Annotated[
        bool, typer.Option("--strict", help="Also exit 1 when an answer changed shape.")
    ] = False,
    output: Annotated[
        Path | None, typer.Option("--output", "-o", help="Also save the results as JSON.")
    ] = None,
) -> None:
    """Call the client's [cyan]GET[/] endpoints on the live site: does it still work?

    Says which calls answer, which fail and which answers changed shape since the capture.
    Writes are never sent. Exits 1 when a call fails, so it can run on a schedule.
    """
    from apiharvest.live import verify as live  # noqa: PLC0415 - httpx is only needed here

    with _pipeline() as pipe:
        analysis = _analyze(pipe, capture, host, all_hosts, template, param_threshold)
        report = pipe.run(
            "schemas",
            "inferring schemas",
            analysis.report,
            _describe,
        )
    _, reads, left = live.plan(report)
    if not reads:
        _fail("no GET endpoint can be called from this capture without arguments")
    proof = live.session_from(analysis.capture.exchanges, report) if session else live.Session()
    summary = cast(dict[str, object], report["summary"])
    target = ", ".join(cast(list[str], summary["hosts"]))
    signed = "without credentials" if proof.empty else "signed with the capture's session"
    if not (yes and state.quiet):
        err.print(
            ui.note(
                f"{min(len(reads), limit)} GET requests (plus those that fetch ids) to {target}, "
                f"{signed}. Writes are never sent."
            )
        )
    if not yes:
        if not _interactive():
            _fail("add --yes to send them")
        typer.confirm("  Send them?", abort=True, err=True)

    def show(check: live.Check) -> None:
        out.print(
            ui.check_line(check.operation, check.outcome, check.status, check.seconds, check.detail)
        )

    checks = live.verify(report, proof, delay=delay, limit=limit, progress=show)
    for check in checks[: len(left)]:
        show(check)
    counts = Counter(c.outcome for c in checks)
    out.print(ui.check_summary(counts))
    if output is not None:
        document = {"target": target, "checks": [c.as_dict() for c in checks]}
        _emit(json.dumps(document, indent=2) + "\n", output)
    if counts[live.FAILED] or (strict and counts[live.CHANGED]):
        raise typer.Exit(1)


# -- helpers -------------------------------------------------------------------------------


_NAMELESS_PREFIX = re.compile(r"^(api|rest|graphql|v\d+(\.\d+)*)$", re.IGNORECASE)


def prefix_tip(paths: list[str], minimum: int = 3) -> str | None:
    """Suggest a prefix template when many routes share two literal leading segments.

    ``/acme/shop/pull/{id}``, ``/acme/shop/_sidebar``, ... from one owner/repo capture
    cannot be templated from traffic alone: the user knows they are values.
    """
    groups: Counter[tuple[str, str]] = Counter()
    for path in paths:
        segments = split_path(path)
        if len(segments) > 2 and not any("{" in s for s in segments[:2]):
            groups[(segments[0], segments[1])] += 1
    for (first, second), count in groups.most_common(1):
        starting = [p for p in paths if split_path(p)[:1] == [first]]
        if count >= minimum and count == len(starting) and not _NAMELESS_PREFIX.match(first):
            return (
                f"{count} routes start with /{first}/{second}. If those are values, "
                f"template them: -t '/{{owner}}/{{repo}}/**'"
            )
    return None


def _free_path(folder: Path, host: str) -> Path:
    """``captures/shop.example.com.har``, then ``-2``, ``-3``: a capture is never overwritten."""
    name = re.sub(r"[^\w.-]+", "_", host)
    path, number = folder / f"{name}.har", 2
    while path.exists():
        path, number = folder / f"{name}-{number}.har", number + 1
    return path


def _pipeline() -> ui.Pipeline:
    return ui.Pipeline(err, live=err.is_terminal and not state.quiet)


def _describe(report: dict[str, object]) -> str:
    schemes = cast(list[dict[str, object]], report["auth"])
    auth = ", ".join(str(s["label"]) for s in schemes) if schemes else "no auth"
    return f"{len(cast(dict[str, object], report['schemas']))} schemas, {auth}"


def _size(paths: list[Path]) -> str:
    try:
        size = sum(path.stat().st_size for path in paths)
    except OSError:
        return "?"
    return f"{size / 1024:,.0f} KB" if size < 1024**2 else f"{size / 1024**2:,.1f} MB"


def _analyze(
    pipe: ui.Pipeline,
    captures: list[Path],
    hosts: list[str] | None,
    all_hosts: bool,
    templates: list[str] | None,
    threshold: int,
) -> Analysis:
    more = f" + {len(captures) - 1} more" if len(captures) > 1 else ""
    name = captures[0].name + more
    loaded = pipe.run(
        "read",
        f"reading {name}",
        lambda: _load(captures),
        lambda c: f"{len(c.exchanges):,} requests, {_size(captures)}",
    )
    selection = pipe.run(
        "filter",
        "keeping API calls",
        lambda: choose(loaded.exchanges, hosts or [], all_hosts),
        lambda s: f"{len(s.exchanges):,} API calls on {', '.join(s.hosts) or 'no host'}",
    )
    if not selection.exchanges:
        hint = " matching --host" if hosts else ""
        _fail(
            f"no API calls{hint} in {name} ({len(loaded.exchanges)} requests).\n"
            "apiharvest keeps fetch/XHR calls and requests with JSON or form bodies. "
            "Was the site server-rendered, or DevTools opened after the page loaded?"
        )
    model = pipe.run(
        "routes",
        "templating routes",
        lambda: _build(selection, loaded.exchanges, threshold, templates),
        lambda m: f"{len(m.operations)} endpoints on {len(m.paths)} paths",
    )
    return Analysis(name, loaded, selection, model)


def _build(
    selection: Selection, context: list[Exchange], threshold: int, templates: list[str] | None
) -> ApiModel:
    try:
        return build_model(
            selection.exchanges,
            threshold=threshold,
            templates=templates or [],
            context=context,
        )
    except ValueError as exc:
        _fail(str(exc), code=2)


def _note_hosts(analysis: Analysis) -> None:
    if analysis.capture.without_credentials and not state.quiet:
        err.print(ui.note(ui.NO_CREDENTIALS))
    others = analysis.selection.others
    if others and not state.quiet:
        listed = ", ".join(others[:4]) + (f" {ui.g().more}" if len(others) > 4 else "")
        err.print(
            ui.note(
                f"modelling {', '.join(analysis.selection.hosts)}; API calls also seen on "
                f"{listed}. Use --host or --all-hosts."
            )
        )


def _save_svg(frames: list[RenderableType], path: Path, title: str) -> None:
    try:
        ui.save_svg(frames, path, title)
    except OSError as exc:
        _fail(f"cannot write {path}: {exc.strerror or exc}")
    if not state.quiet:
        err.print(ui.success(f"view saved {ui.g().arrow} {path}"))


def _load(captures: list[Path]) -> Capture:
    try:
        loaded = [load_har(path) for path in captures]
    except HarError as exc:
        _fail(str(exc))
    return loaded[0] if len(loaded) == 1 else merge(loaded)


def _fail(message: str, code: int = 1) -> NoReturn:
    err.print(ui.error(message))
    raise typer.Exit(code)


def _force_utf8() -> None:
    """Windows pipes default to a legacy code page: specs and symbols need UTF-8."""
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper) and stream.encoding.lower() not in (
            "utf-8",
            "utf8",
        ):
            stream.reconfigure(encoding="utf-8")


def _emit(text: str, output: Path | None) -> None:
    if output is not None:
        try:
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(text, encoding="utf-8")
        except OSError as exc:
            _fail(f"cannot write {output}: {exc.strerror or exc}")
        return
    sys.stdout.write(text)
    sys.stdout.flush()
