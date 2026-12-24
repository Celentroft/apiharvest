"""Command line: ``explore``, ``inspect``, ``show``, ``sdk``, ``spec`` and ``report``."""

from __future__ import annotations

import contextlib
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
from rich.text import Text

from apiharvest import __version__, ui
from apiharvest.diff import compare
from apiharvest.emit.openapi import dump, to_openapi
from apiharvest.emit.report import CaptureInfo, build_report, render
from apiharvest.emit.sdk import kept_names, sign_in_of, to_sdk, tools_of
from apiharvest.infer.calls import build_calls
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
BrowserOpt = Annotated[
    str | None,
    typer.Option(help="Chrome, Edge, Chromium or Brave. Env: [cyan]APIHARVEST_BROWSER[/]."),
]
SessionFileOpt = Annotated[
    Path | None,
    typer.Option("--session-file", help="Use the session [cyan]apiharvest login[/] saved."),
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
    options = (host, all_hosts, template, param_threshold, enums)
    _browse(capture, *options, animate=animate and "NO_COLOR" not in os.environ)


@app.command()
def traffic(
    capture: CaptureArg,
    host: HostOpt = None,
    all_hosts: AllHostsOpt = False,
    template: TemplateOpt = None,
    param_threshold: ThresholdOpt = DEFAULT_THRESHOLD,
    enums: EnumsOpt = True,
) -> None:
    """Every call with its real data: what it sent, got back, changed in the cookies.

    Follows each value from the answer that gave it to the calls that reuse it. Values are only
    shown on screen; passwords, tokens and cookies stay masked until you press [cyan]m[/].
    """
    if not _interactive():
        _fail("traffic needs an interactive terminal. Use inspect, show or report instead.")
    _browse(capture, host, all_hosts, template, param_threshold, enums, traffic=True)


def _browse(
    capture: list[Path],
    host: list[str] | None,
    all_hosts: bool,
    template: list[str] | None,
    param_threshold: int,
    enums: bool,
    *,
    traffic: bool = False,
    animate: bool = False,
) -> None:
    """The full-screen views of a capture, starting on its routes or on its traffic."""
    with _pipeline() as pipe:
        analysis = _analyze(pipe, capture, host, all_hosts, template, param_threshold)
        document, report = pipe.run(
            "schemas",
            "inferring schemas",
            lambda: analysis.build(enums=enums),
            lambda built: _describe(built[1]),
        )
        calls = build_calls(analysis.capture.exchanges)
    # Textual is slow to import: only these commands pay for it.
    from apiharvest.explorer import explore as run_explorer  # noqa: PLC0415

    run_explorer(report, document, calls=calls, traffic=traffic, animate=animate)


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
    keep_names: Annotated[
        bool, typer.Option(help="Keep the method names of the client being replaced.")
    ] = True,
) -> None:
    """Write a Python client that runs: one method per endpoint, call chains wired.

    The client needs httpx and Python 3.11+. It holds no value from the capture. Written again
    over an earlier one, it keeps the names your code already calls, your renames included.
    """
    before = _names_of(output) if keep_names and output else {}
    with _pipeline() as pipe:
        analysis = _analyze(pipe, capture, host, all_hosts, template, param_threshold)
        source = pipe.run(
            "client",
            "writing the Python client",
            lambda: to_sdk(analysis.report(enums=enums), before),
            lambda s: f"{s.count(chr(10)):,} lines of Python",
        )
    _note_hosts(analysis)
    _emit(source, output)
    if output and not state.quiet:
        _say(ui.success(f"client {ui.g().arrow} {output}  (pip install httpx)"))
        if before:
            _say(ui.note(_names_change(before, kept_names(source))))


def _names_of(path: Path) -> dict[str, str]:
    """The method names of the client apiharvest wrote at ``path``, to keep them."""
    try:
        source = path.read_text(encoding="utf-8")
        return kept_names(source) if "Generated by apiharvest" in source else {}
    except FileNotFoundError:
        return {}
    except (OSError, SyntaxError, ValueError):
        _say(ui.note(f"cannot read the method names of {path}: writing new ones"))
        return {}


def _names_change(before: dict[str, str], after: dict[str, str]) -> str:
    old, new = set(before.values()), set(after.values())
    parts = [f"{len(old & new)} method names kept"]
    if new - old:
        parts.append(f"{len(new - old)} new")
    if old - new:
        gone = sorted(old - new)
        listed = ", ".join(gone[:5]) + (", ..." if len(gone) > 5 else "")
        parts.append(f"{len(gone)} gone: {listed}")
    return "; ".join(parts)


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
        _say(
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
        _say(ui.success(f"{name} report {ui.g().arrow} {output}"))


@app.command()
def record(
    url: Annotated[str, typer.Argument(metavar="URL", help="Site to browse.")],
    output: Annotated[
        Path | None, typer.Option("--output", "-o", help="Default: captures/<host>.har.")
    ] = None,
    browser: BrowserOpt = None,
    live: Annotated[
        bool | None,
        typer.Option(help="Full-screen view filling up as you browse. Default in a terminal."),
    ] = None,
) -> None:
    """Browse a site in a separate browser window and save the capture. No DevTools needed.

    The window has an empty profile: sign in there, use the site, then close it (or Ctrl+C).
    Routes, schemas and client code show up full screen while you browse.
    The capture holds your session: typed passwords are blanked, cookies and tokens are not.
    """
    # The browser and its protocol are only needed here.
    from apiharvest.live.record import RecordError, find_browser, write_har  # noqa: PLC0415
    from apiharvest.live.record import record as record_session  # noqa: PLC0415

    address, host = _address(url)
    path = output or _free_path(Path("captures"), host)

    def save(entries: list[dict[str, object]]) -> str:
        write_har(entries, path)
        if output is None:
            _keep_out_of_git(path.parent)
        return str(path)

    _say(
        ui.note(
            "a separate browser window opens, with an empty profile. Sign in and use the site, "
            "then close the window."
        )
    )
    if live is None:
        live = _interactive() and not state.quiet
    try:
        if live:
            find_browser(browser)  # say there is none before taking over the screen
            from apiharvest.live.view import LiveExplorer  # noqa: PLC0415 - Textual is slow

            screen = LiveExplorer(
                lambda watch, stop: record_session(
                    address, browser=browser, watch=watch, stop=stop
                ),
                save,
                name=path.name,
                site=host,
            )
            screen.run()
            if screen.error is not None:
                raise screen.error
            count = screen.entries
        else:
            sep = ui.g().sep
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
            count = len(entries)
            if entries:
                save(entries)
    except RecordError as exc:
        _fail(str(exc))
    except OSError as exc:
        _fail(f"cannot write {path}: {exc.strerror or exc}")
    if not count:
        _fail("nothing was recorded")
    _say(ui.success(f"{count:,} requests {ui.g().arrow} {path}"))
    _say(ui.note("this file holds your session: do not share or commit it"))
    name = f'"{path}"' if " " in str(path) else str(path)
    for command in ("traffic", "inspect", "sdk", "verify"):
        _say(ui.hint(f"apiharvest {command} {name}"))


@app.command()
def login(
    url: Annotated[str, typer.Argument(metavar="URL", help="The sign-in page of the site.")],
    output: Annotated[
        Path | None,
        typer.Option("--output", "-o", help="Default: captures/<host>.session.json."),
    ] = None,
    browser: BrowserOpt = None,
) -> None:
    """Sign in by hand once, and keep that session for the generated client.

    Two-factor codes, CAPTCHAs, "sign in with..." buttons: do them in the window that opens,
    then close it. Use the file with [cyan]Client(session_file=...)[/] or
    [cyan]verify --session-file[/]. Nothing else of the browsing is saved.
    """
    from apiharvest.live.record import RecordError  # noqa: PLC0415 - only needed here
    from apiharvest.live.record import record as record_session  # noqa: PLC0415
    from apiharvest.live.session import is_empty, session_document, write_session  # noqa: PLC0415

    address, host = _address(url)
    path = output or Path("captures") / f"{re.sub(r'[^\w.-]+', '_', host)}.session.json"
    _say(ui.note("sign in in the browser window, then close it."))
    jar: list[dict[str, object]] = []

    def keep(cookies: list[dict[str, object]]) -> None:
        jar[:] = cookies

    try:
        with err.status("waiting for you to sign in", spinner=ui.g().spinner):
            entries = record_session(address, browser=browser, cookies=keep)
        session = session_document(entries, jar)
        if is_empty(session):
            _fail("no cookie and no token: was anyone signed in?")
        write_session(session, path)
        if output is None:
            _keep_out_of_git(path.parent)
    except RecordError as exc:
        _fail(str(exc))
    except OSError as exc:
        _fail(f"cannot write {path}: {exc.strerror or exc}")
    _say(ui.success(f"session {ui.g().arrow} {path}"))
    _say(ui.note("this file is your session: do not share or commit it"))
    name = f'"{path}"' if " " in str(path) else str(path)
    _say(ui.hint(f"Client(session_file={str(path.as_posix())!r})"))
    _say(ui.hint(f"apiharvest verify capture.har --session-file {name}"))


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
    sign_in: Annotated[
        bool,
        typer.Option(
            "--sign-in",
            help="Sign in afresh instead, with [cyan]APIHARVEST_USERNAME[/] and "
            "[cyan]APIHARVEST_PASSWORD[/] (or typed when asked), and "
            "[cyan]APIHARVEST_TOTP_SECRET[/] for two-factor codes.",
        ),
    ] = False,
    session_file: SessionFileOpt = None,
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
    Writes are never sent, except the sign-in that [cyan]--sign-in[/] asks for.
    Exits 1 when a call fails, so it can run on a schedule.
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
    if session_file is not None and not session_file.is_file():
        _fail(f"no session file at {session_file}: run apiharvest login")
    credentials = _credentials(report) if sign_in else None
    captured = session and credentials is None and session_file is None
    proof = live.session_from(analysis.capture.exchanges, report) if captured else live.Session()
    summary = cast(dict[str, object], report["summary"])
    target = ", ".join(cast(list[str], summary["hosts"]))
    signed = "without credentials" if proof.empty else "signed with the capture's session"
    if session_file is not None:
        signed = f"with the session of {session_file.name}"
    writes = "Writes are never sent."
    if credentials is not None:
        signed = "after signing in"
        writes = "The sign-in is the only write sent."
    if not (yes and state.quiet):
        _say(
            ui.note(
                f"{min(len(reads), limit)} GET requests (plus those that fetch ids) to {target}, "
                f"{signed}. {writes}"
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

    try:
        checks = live.verify(
            report,
            proof,
            credentials=credentials,
            session_file=session_file,
            delay=delay,
            limit=limit,
            progress=show,
        )
    except live.SessionError as exc:
        _fail(str(exc))
    except live.SignInError as exc:
        _fail(f"sign-in failed: {exc}")
    for check in checks[: len(left)]:
        show(check)
    counts = Counter(c.outcome for c in checks)
    out.print(ui.check_summary(counts))
    if output is not None:
        document = {"target": target, "checks": [c.as_dict() for c in checks]}
        _emit(json.dumps(document, indent=2) + "\n", output)
    if counts[live.FAILED] or (strict and counts[live.CHANGED]):
        raise typer.Exit(1)


@app.command()
def mcp(
    capture: CaptureArg,
    host: HostOpt = None,
    all_hosts: AllHostsOpt = False,
    template: TemplateOpt = None,
    param_threshold: ThresholdOpt = DEFAULT_THRESHOLD,
    allow_writes: Annotated[
        bool,
        typer.Option("--allow-writes", help="Also offer the tools that change things."),
    ] = False,
    session: Annotated[
        bool, typer.Option(help="Sign the calls with the cookies and tokens of the capture.")
    ] = True,
    session_file: SessionFileOpt = None,
    sign_in: Annotated[
        bool,
        typer.Option(
            "--sign-in",
            help="Sign in instead, with [cyan]APIHARVEST_USERNAME[/] and "
            "[cyan]APIHARVEST_PASSWORD[/], and again whenever the session runs out.",
        ),
    ] = False,
) -> None:
    """Serve the captured API to an AI agent (Model Context Protocol, on stdin and stdout).

    Claude Code: [cyan]claude mcp add myapi -- apiharvest mcp capture.har[/]. Only reads are
    offered unless [cyan]--allow-writes[/] is given. What the site answers goes to the agent.
    """
    from apiharvest.live import verify as live  # noqa: PLC0415 - httpx is only needed here
    from apiharvest.live.mcp import Server  # noqa: PLC0415

    with _pipeline() as pipe:
        analysis = _analyze(pipe, capture, host, all_hosts, template, param_threshold)
        report = pipe.run("schemas", "inferring schemas", analysis.report, _describe)
    if session_file is not None and not session_file.is_file():
        _fail(f"no session file at {session_file}: run apiharvest login")
    # stdin carries the protocol: nothing can be typed, so the credentials come from the env.
    credentials = _credentials(report, ask=False) if sign_in else None
    captured = session and credentials is None and session_file is None
    proof = live.session_from(analysis.capture.exchanges, report) if captured else live.Session()
    try:
        client = live.connect(
            live.plan(report)[0], proof, credentials=credentials, session_file=session_file
        )
    except (live.SessionError, live.SignInError) as exc:
        _fail(str(exc))
    server = Server(tools_of(report), client, allow_writes=allow_writes)
    if not state.quiet:
        hidden = f"; {server.hidden} more with --allow-writes" if server.hidden else ""
        _say(ui.note(f"{len(server.tools)} tools over MCP{hidden}. Ctrl+C stops."))
    with contextlib.suppress(KeyboardInterrupt):
        server.serve((line.decode("utf-8", "replace") for line in sys.stdin.buffer), _send_line)


def _send_line(line: str) -> None:
    sys.stdout.buffer.write(line.encode("utf-8", "replace"))
    sys.stdout.buffer.flush()


@app.command()
def diff(
    old: Annotated[Path, typer.Argument(metavar="OLD", help="The earlier capture.")],
    new: Annotated[Path, typer.Argument(metavar="NEW", help="A later capture of the same site.")],
    host: HostOpt = None,
    all_hosts: AllHostsOpt = False,
    template: TemplateOpt = None,
    param_threshold: ThresholdOpt = DEFAULT_THRESHOLD,
    output: Annotated[
        Path | None, typer.Option("--output", "-o", help="Also save the changes as JSON.")
    ] = None,
) -> None:
    """What changed in the API between two captures, and what breaks.

    Breaking: a field that is gone or changed type, a request that needs something new, an
    endpoint that stopped succeeding. Exits 1 when there is one. Nothing is sent.
    """
    reports: list[dict[str, object]] = []
    for path in (old, new):
        with _pipeline() as pipe:
            analysis = _analyze(pipe, [path], host, all_hosts, template, param_threshold)
            reports.append(pipe.run("schemas", "inferring schemas", analysis.report, _describe))
    changes = compare(reports[0], reports[1])
    out.print(ui.change_list([(c.operation, c.breaking, c.what) for c in changes]))
    if output is not None:
        document = {"changes": [c.as_dict() for c in changes]}
        _emit(json.dumps(document, indent=2) + "\n", output)
    if any(c.breaking for c in changes):
        raise typer.Exit(1)


# -- helpers -------------------------------------------------------------------------------


def _credentials(report: dict[str, object], *, ask: bool = True) -> dict[str, object]:
    """What ``sign_in()`` needs, from the environment or typed. Never taken from the capture."""
    typed = ask and _interactive()
    found = sign_in_of(report)
    if found is None:
        _fail("this capture shows no sign-in: record one, starting from the sign-in page")
    others = [f for f in found.fields if f.required and not f.secret]
    if len(others) > 1:
        names = ", ".join(f.name for f in others)
        _fail(f"this sign-in needs {names}: call the client's sign_in() from your own script")
    asked = [("APIHARVEST_USERNAME", f) for f in others]
    asked += [("APIHARVEST_PASSWORD", f) for f in found.fields if f.secret]
    values: dict[str, object] = {}
    for variable, wanted in asked:
        value = os.environ.get(variable, "")
        if not value and typed:
            value = typer.prompt(f"  {wanted.name}", hide_input=wanted.secret, err=True)
        if not value:
            _fail(f"set {variable} (the {wanted.name} of your account)")
        values[wanted.name] = value
    if found.one_time:
        secret, code = found.one_time
        if os.environ.get("APIHARVEST_TOTP_SECRET"):
            values[secret] = os.environ["APIHARVEST_TOTP_SECRET"]
        elif typed:
            values[code] = lambda: str(typer.prompt("  one-time code", err=True))
        else:
            _fail("set APIHARVEST_TOTP_SECRET (the secret your authenticator app was given)")
    return values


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


def _address(url: str) -> tuple[str, str]:
    """``shop.example.com`` as the address to open and its host."""
    address = url if "://" in url else f"https://{url}"
    host = urlsplit(address).hostname
    if urlsplit(address).scheme not in ("http", "https") or not host:
        _fail(f"{url!r} is not a web address", code=2)
    return address, host


def _keep_out_of_git(folder: Path) -> None:
    """The captures folder ignores itself: it holds sessions."""
    if not (folder / ".gitignore").exists():
        (folder / ".gitignore").write_text("*\n", encoding="utf-8")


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
        _say(ui.note(ui.NO_CREDENTIALS))
    others = analysis.selection.others
    if others and not state.quiet:
        listed = ", ".join(others[:4]) + (f" {ui.g().more}" if len(others) > 4 else "")
        _say(
            ui.note(
                f"modelling {', '.join(analysis.selection.hosts)}; API calls also seen on "
                f"{listed}. Use --host or --all-hosts."
            )
        )


def _save_svg(frames: list[RenderableType], path: Path, title: str) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        ui.save_svg(frames, path, title)
    except OSError as exc:
        _fail(f"cannot write {path}: {exc.strerror or exc}")
    if not state.quiet:
        _say(ui.success(f"view saved {ui.g().arrow} {path}"))


def _load(captures: list[Path]) -> Capture:
    try:
        loaded = [load_har(path) for path in captures]
    except HarError as exc:
        _fail(str(exc))
    return loaded[0] if len(loaded) == 1 else merge(loaded)


def _say(line: Text) -> None:
    """A message. In a log or a pipe it stays on one line: paths and commands are kept whole."""
    err.print(line, soft_wrap=not err.is_terminal)


def _fail(message: str, code: int = 1) -> NoReturn:
    _say(ui.error(message))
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
