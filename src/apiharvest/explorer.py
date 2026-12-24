"""The full-screen explorer: endpoints on the left, one endpoint in detail on the right."""

from __future__ import annotations

import json
from typing import ClassVar, cast

import yaml
from rich.align import Align
from rich.console import Group, RenderableType
from rich.panel import Panel
from rich.syntax import Syntax
from rich.text import Text
from textual import events, on
from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.theme import Theme
from textual.widgets import Footer, Input, OptionList, Static, TabbedContent, TabPane, Tree
from textual.widgets.option_list import Option
from textual.widgets.tree import TreeNode

from apiharvest import __version__, ui
from apiharvest.emit.chains import chains, key_of, sequence
from apiharvest.emit.report import returns_label
from apiharvest.emit.snippets import example, snippet
from apiharvest.infer.calls import Call
from apiharvest.traffic import TrafficView, route_of

type Json = dict[str, object]

THEME = Theme(
    name="apiharvest",
    primary="#f59e0b",
    secondary="#56b6f7",
    accent="#fb923c",
    foreground="#e6edf3",
    background="#0c1014",
    surface="#12171e",
    panel="#1a212b",
    success="#3fb950",
    warning="#d29922",
    error="#f85149",
    dark=True,
)
_OPEN_DEPTH = 3
_MAX_DEPTH = 8
_FRAME_SECONDS = 1 / 30
_WIPE_FRAMES = 22  # the logo sweeping in
_STEP_FRAMES = 5  # between two step lines
_HOLD_FRAMES = 16
_EXAMPLE_LINES = 60
_OWN_GROUP = frozenset({"graphql", "jsonrpc", "websocket"})  # worth a header even alone
_CODE_BACKGROUND = "#0c1014"
_ROUTE_ACTIONS = frozenset({"search", "leave_search", "move", "tab", "language", "copy"})


def filter_endpoints(endpoints: list[Json], query: str) -> list[int]:
    """Indexes of the endpoints matching every word of ``query`` (method, path, name, type)."""
    words = query.lower().split()
    found: list[int] = []
    for index, endpoint in enumerate(endpoints):
        haystack = " ".join((
            str(endpoint["method"]),
            str(endpoint["path"]),
            str(endpoint["operationId"]),
            str(endpoint.get("protocol", "")),
            returns_label(cast(list[Json], endpoint["responses"])),
            " ".join(cast(list[str], endpoint["security"])),
        )).lower()  # fmt: skip
        if all(word in haystack for word in words):
            found.append(index)
    return found


def grouped(endpoints: list[Json], indexes: list[int]) -> list[tuple[str, list[int]]]:
    """Endpoints by tag. Tags with a single route are gathered under ``other``."""
    groups: dict[str, list[int]] = {}
    for index in indexes:
        groups.setdefault(str(endpoints[index]["tag"]), []).append(index)
    named = [(t, v) for t, v in groups.items() if len(v) > 1 or t in _OWN_GROUP]
    kept = {tag for tag, _ in named}
    rest = sorted(i for tag, v in groups.items() if tag not in kept for i in v)
    if rest:
        named.append(("other" if named else "routes", rest))
    return named


class Splash(ModalScreen[None]):
    """The opening: the logo sweeps in, then what was found, step by step. Any key skips."""

    def __init__(self, steps: list[tuple[str, str]]) -> None:
        super().__init__(id="splash-screen")
        self._steps = steps
        self._frame = 0
        self._last = _WIPE_FRAMES + _STEP_FRAMES * len(steps) + _HOLD_FRAMES

    def compose(self) -> ComposeResult:
        yield Static(id="splash")

    def on_mount(self) -> None:
        self._timer = self.set_interval(_FRAME_SECONDS, self._tick)
        self._draw()

    def _tick(self) -> None:
        self._frame += 1
        if self._frame >= self._last:
            self._skip()
        else:
            self._draw()

    def _draw(self) -> None:
        progress = min(1.0, self._frame / _WIPE_FRAMES)
        wide = self.size.width == 0 or self.size.width >= ui.BIG_LOGO_WIDTH + 4
        logo = ui.big_logo(progress) if wide else [ui.gradient("APIHARVEST")]
        done = max(0, (self._frame - _WIPE_FRAMES) // _STEP_FRAMES + 1) if progress >= 1 else 0
        steps = Text()
        for position, (name, detail) in enumerate(self._steps):
            if position < done:
                steps.append(f"{ui.g().ok} ", style=f"bold {ui.GOOD}")
                steps.append(f"{name:<9}", style=f"bold {ui.STRONG}")
                steps.append(f"{detail}\n", style=ui.STRONG)
            else:
                steps.append("\n")
        tagline = Text(ui.TAGLINE if progress >= 1 else " ", style=ui.MUTED)
        content = Group(
            *(Align.center(row) for row in logo),
            Text(),
            Align.center(tagline),
            Text(),
            Align.center(steps),
        )
        self.query_one("#splash", Static).update(content)

    def _skip(self) -> None:
        self._timer.stop()
        if self.is_current:
            self.dismiss()

    def on_key(self, event: events.Key) -> None:
        event.stop()
        self._skip()

    def on_click(self) -> None:
        self._skip()


class Stats(Static):
    """The counters in the top bar, counting up when the explorer opens."""

    def __init__(self, values: list[tuple[str, int]], *, animate: bool) -> None:
        super().__init__(id="stats")
        self._values = values
        self._progress = 0.0 if animate else 1.0

    def on_mount(self) -> None:
        self._draw()

    def set(self, values: list[tuple[str, int]]) -> None:
        self._values = values
        self._draw()

    def start(self) -> None:
        if self._progress < 1:
            self._timer = self.set_interval(_FRAME_SECONDS, self._tick)

    def _tick(self) -> None:
        self._progress = min(1.0, self._progress + 0.045)
        if self._progress >= 1:
            self._timer.stop()
        self._draw()

    def _draw(self) -> None:
        eased = 1 - (1 - self._progress) ** 3
        text = Text()
        for label, value in self._values:
            text.append(f" {round(value * eased):>3}", style=f"bold {ui.STRONG}")
            text.append(f" {label}  ", style=ui.MUTED)
        self.update(text)


class Explorer(App[None]):
    """Browse an analysed capture."""

    TITLE = "apiharvest"
    CSS_PATH = "explorer.tcss"
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("slash", "search", "search", key_display="/"),
        Binding("escape", "leave_search", "back", show=False),
        Binding("j", "move(1)", "down", show=False),
        Binding("k", "move(-1)", "up", show=False),
        Binding("1", "tab('response')", "response"),
        Binding("2", "tab('request')", "request"),
        Binding("3", "tab('code')", "code"),
        Binding("4", "tab('spec')", "spec"),
        Binding("5", "tab('flow')", "flow"),
        Binding("l", "language", "python/curl"),
        Binding("c", "copy", "copy"),
        Binding("t", "traffic", "traffic"),
        Binding("t", "routes", "routes"),
        Binding("q", "quit", "quit"),
    ]

    def __init__(
        self,
        report: Json,
        document: Json,
        *,
        calls: list[Call] | None = None,
        traffic: bool = False,
        animate: bool = True,
    ) -> None:
        super().__init__()
        self._animate = animate
        self._calls = calls
        self._in_traffic = traffic  # which of the two views is on screen
        self._current: int | None = None
        self._language = "python"
        self._shown = 0  # endpoints revealed so far by the opening animation
        self._load(report, document)

    def _load(self, report: Json, document: Json) -> None:
        self._report = report
        self._document = document
        self._endpoints = cast(list[Json], report["endpoints"])
        self._schemas = {
            name: cast(Json, entry["schema"])
            for name, entry in cast(dict[str, Json], report["schemas"]).items()
        }
        self._auth = {str(s["id"]): str(s["label"]) for s in cast(list[Json], report["auth"])}
        self._visible: list[int] = list(range(len(self._endpoints)))

    # -- layout ------------------------------------------------------------------------

    def _counters(self) -> list[tuple[str, int]]:
        summary = cast(Json, self._report["summary"])
        return [
            ("requests", cast(int, summary["requests"])),
            ("API calls", cast(int, summary["apiCalls"])),
            ("endpoints", cast(int, summary["endpoints"])),
            ("schemas", len(self._schemas)),
        ]

    def compose(self) -> ComposeResult:
        with Horizontal(id="bar"):
            yield Static(self._brand(), id="brand")
            yield Stats(self._counters(), animate=self._animate)
        if self._calls is not None:
            yield TrafficView()
        with Horizontal(id="main"):
            with Vertical(id="side"):
                yield Input(placeholder="/ to search", id="search")
                yield OptionList(id="endpoints")
            with Vertical(id="detail"):
                yield Static(id="head")
                with TabbedContent(id="tabs"):
                    with TabPane("1 Response", id="response"), VerticalScroll():
                        yield Tree[None]("response", id="response-tree")
                        yield Static(id="example")
                    with TabPane("2 Request", id="request"), VerticalScroll():
                        yield Static(id="request-info")
                        yield Tree[None]("body", id="body-tree")
                    with TabPane("3 Code", id="code"), VerticalScroll():
                        yield Static(id="code-view")
                    with TabPane("4 Spec", id="spec"), VerticalScroll():
                        yield Static(id="spec-view")
                    with TabPane("5 Flow", id="flow"), VerticalScroll():
                        yield Static(id="flow-view")
        yield Footer()

    def on_mount(self) -> None:
        self.register_theme(THEME)
        self.theme = THEME.name
        for selector in ("#response-tree", "#body-tree"):
            tree = self._tree(selector)
            tree.show_root = False
            tree.guide_depth = 3
        side = self.query_one("#side")
        side.border_title = "endpoints"
        side.border_subtitle = ", ".join(self._report_hosts())
        self.query_one("#endpoints", OptionList).focus()
        if self._animate:
            self.push_screen(Splash(self._steps()), self._enter)
        else:
            self._fill(self._visible)
            self._warn()
        if self._calls is not None:
            self.query_one(TrafficView).update_calls(self._calls)
            self._swap(traffic=self._in_traffic)
        self._opened()

    def _opened(self) -> None:
        """For explorers that keep going after the first draw."""

    def _warn(self) -> None:
        if cast(Json, self._report["summary"]).get("withoutCredentials"):
            self.notify(ui.NO_CREDENTIALS, title="auth not visible", severity="warning", timeout=12)

    def _enter(self, _: None = None) -> None:
        """After the splash: counters run and routes drop in a few at a time."""
        self._warn()
        self.query_one(Stats).start()
        step = max(1, len(self._endpoints) // 18)
        self._reveal_timer = self.set_interval(_FRAME_SECONDS, lambda: self._reveal(step))

    def _steps(self) -> list[tuple[str, str]]:
        summary = cast(Json, self._report["summary"])
        hosts = ", ".join(self._report_hosts())
        return [
            ("read", f"{summary['requests']:,} requests"),
            ("filter", f"{summary['apiCalls']:,} API calls on {hosts}"),
            ("routes", f"{summary['endpoints']:,} endpoints on {summary['paths']:,} paths"),
            ("schemas", f"{len(self._schemas):,} schemas"),
        ]

    def _tree(self, selector: str) -> Tree[None]:
        return cast("Tree[None]", self.query_one(selector))

    def _report_hosts(self) -> list[str]:
        hosts = cast(list[str], cast(Json, self._report["summary"])["hosts"])
        names = [h.split("://", 1)[-1] for h in hosts]
        return names[:2] + ([f"+{len(names) - 2}"] if len(names) > 2 else [])

    def _brand(self) -> Text:
        text = Text(" ")
        text.append_text(ui.gradient("APIHARVEST"))
        text.append(f" v{__version__}", style=ui.FAINT)
        capture = str(self._report["capture"])
        text.append(f"   {capture}", style=ui.MUTED)
        return text

    # -- the list ----------------------------------------------------------------------

    def _reveal(self, step: int) -> None:
        self._shown = min(len(self._visible), self._shown + step)
        self._fill(self._visible[: self._shown])
        if self._shown >= len(self._visible):
            self._reveal_timer.stop()

    def _fill(self, indexes: list[int]) -> None:
        options = self.query_one("#endpoints", OptionList)
        highlighted = self._current
        options.clear_options()
        for position, (tag, members) in enumerate(grouped(self._endpoints, indexes)):
            title = Text("\n" if position else "")
            title.append(f" {tag.upper()}", style=f"bold {ui.ACCENT}")
            title.append(f"  {len(members)}", style=ui.FAINT)
            options.add_option(Option(title, disabled=True))
            for index in members:
                options.add_option(Option(self._row(self._endpoints[index]), id=str(index)))
        if not indexes:
            options.add_option(Option(Text(" no match", style=ui.FAINT), disabled=True))
            return
        first = grouped(self._endpoints, indexes)[0][1][0]
        target = highlighted if highlighted in indexes else first
        options.highlighted = options.get_option_index(str(target))

    def _row(self, endpoint: Json) -> Text:
        row = Text(no_wrap=True, overflow="ellipsis")
        row.append_text(ui.badge(str(endpoint["method"])))
        row.append(" ")
        row.append_text(ui.path_text(ui.fit_path(str(endpoint["path"]), self._path_width())))
        if endpoint["security"]:
            row.append(f" {ui.g().kept}", style=ui.WARN)  # needs authentication
        if endpoint["needs"]:
            row.append(f" {ui.g().back}", style=ui.ACCENT)  # takes a value from elsewhere
        return row

    def _path_width(self) -> int:
        """Room left for a path in a list row, next to the badge and the auth dot."""
        width = self.query_one("#endpoints", OptionList).scrollable_content_region.width
        return max(width - 13, 12) if width else 46

    def on_resize(self) -> None:
        if self._shown or not self._animate:
            self.call_after_refresh(self._fill, self._visible)

    @on(OptionList.OptionHighlighted, "#endpoints")
    def _highlighted(self, event: OptionList.OptionHighlighted) -> None:
        if event.option.id is not None:
            self._show(int(event.option.id))

    # -- the detail --------------------------------------------------------------------

    def _show(self, index: int) -> None:
        if index == self._current:
            return
        self._current = index
        endpoint = self._endpoints[index]
        self.query_one("#head", Static).update(self._head(endpoint))
        self._response(endpoint)
        self._request(endpoint)
        self._code(endpoint)
        self._spec(endpoint)
        self._flow(endpoint)
        if self._animate:
            tabs = self.query_one("#tabs", TabbedContent)
            tabs.styles.opacity = 0.0
            tabs.styles.animate("opacity", 1.0, duration=0.25)

    def _head(self, endpoint: Json) -> RenderableType:
        first = Text()
        first.append_text(ui.badge(str(endpoint["method"])))
        first.append(" ")
        first.append_text(ui.path_text(str(endpoint["path"])))
        calls = cast(int, endpoint["calls"])
        second = Text(f"{endpoint['summary']}", style=ui.STRONG)
        second.append(f"   {calls} call{'s' * (calls != 1)}", style=ui.MUTED)
        chips = Text()
        for scheme in cast(list[str], endpoint["security"]):
            label = self._auth.get(scheme, scheme)
            chips.append(f" {label} ", style=f"{ui.WARN} on #2b2415")
            chips.append(" ")
        pagination = cast(Json | None, endpoint["pagination"])
        if pagination:
            chips.append(f" paged {pagination['style']} ", style=f"{ui.ACCENT} on #2e1f12")
            chips.append(" ")
        protocol = str(endpoint.get("protocol", "http"))
        if protocol != "http":
            chips.append(f" {protocol} ", style=f"{ui.INFO} on #13233a")
            chips.append(" ")
        messages = cast(Json | None, endpoint.get("messages"))
        counted = ""
        if messages:
            counted = f"{messages['sent']} sent, {messages['received']} received"
        elif endpoint.get("events"):
            counted = f"{endpoint['events']} events"
        if counted:
            chips.append(f" {counted} ", style=f"{ui.MUTED} on #1a212b")
        before = len(sequence(endpoint, self._endpoints))
        if before:
            calls_first = f" needs {before} call{'s' * (before != 1)} first "
            chips.append(calls_first, style=f"{ui.GOOD} on #12261a")
        elif endpoint["needs"]:
            chips.append(" needs a page token ", style=f"{ui.GOOD} on #12261a")
        lines = [first, second]
        if chips:
            lines.append(chips)
        return Group(*lines)

    def _response(self, endpoint: Json) -> None:
        tree = self._tree("#response-tree")
        tree.clear()
        responses = cast(list[Json], endpoint["responses"])
        if not responses:
            tree.root.add_leaf(Text("no response was captured", style=ui.FAINT))
        for response in responses:
            status = cast(int, response["status"])
            label = Text(f"{status} ", style=f"bold {ui.status_style(status)}")
            label.append(f"{response['description']}  ", style=ui.MUTED)
            label.append(f"seen {response['count']}x  ", style=ui.FAINT)
            if "type" in response:
                label.append(f"{response.get('mime', '')}  ", style=ui.FAINT)
                label.append_text(ui.type_text(str(response["type"])))
            schema = response.get("schema")
            if ui.schema_children(schema, self._schemas, frozenset()):
                node = tree.root.add(label, expand=True)
                self._grow(node, schema, 1, frozenset())
            else:
                tree.root.add_leaf(label)
        tree.root.expand()
        self._example(responses)

    def _example(self, responses: list[Json]) -> None:
        """A JSON body with the shape of the success response, made of placeholders."""
        view = self.query_one("#example", Static)
        for response in responses:
            mime = str(response.get("mime", ""))
            if "schema" not in response or not ("json" in mime or mime == "text/event-stream"):
                continue
            value = example(response["schema"], self._schemas, every_field=True)
            if not isinstance(value, (dict, list)) or not value:
                continue
            lines = json.dumps(value, indent=2).splitlines()
            if len(lines) > _EXAMPLE_LINES:
                lines = [*lines[:_EXAMPLE_LINES], ui.g().more]
            view.display = True
            view.update(
                Panel(
                    _highlight("\n".join(lines), "json"),
                    title=Text(f" example {response['status']} ", style=f"bold {ui.ACCENT}"),
                    title_align="left",
                    subtitle=Text(
                        " placeholders, t shows the real data "
                        if self._calls is not None
                        else " placeholders, not captured data ",
                        style=ui.FAINT,
                    ),
                    subtitle_align="right",
                    box=ui.g().box,
                    border_style=ui.BORDER,
                )
            )
            return
        view.display = False

    def _request(self, endpoint: Json) -> None:
        parameters = cast(list[Json], endpoint["parameters"])
        info = Text()
        for parameter in parameters:
            info.append(f"  {parameter['in']!s:<7}", style=ui.MUTED)
            info.append_text(
                ui.node_label(
                    str(parameter["name"]), parameter["schema"], bool(parameter["required"])
                )
            )
            info.append("\n")
        body = cast(Json | None, endpoint["requestBody"])
        if body is not None:
            info.append(f"\n  body  {body['mime']}  ", style=ui.MUTED)
            info.append_text(ui.type_text(str(body["type"])))
        if not parameters and body is None:
            info.append("  nothing to send: no parameters and no body", style=ui.FAINT)
        self.query_one("#request-info", Static).update(info)
        tree = self._tree("#body-tree")
        tree.clear()
        tree.display = body is not None
        if body is not None:
            self._grow(tree.root, body["schema"], 0, frozenset())
            tree.root.expand()

    def _grow(self, node: TreeNode[None], schema: object, depth: int, seen: frozenset[str]) -> None:
        if depth >= _MAX_DEPTH:
            return
        for label, sub, opened in ui.schema_children(schema, self._schemas, seen):
            if ui.schema_children(sub, self._schemas, opened):
                child = node.add(label, expand=depth < _OPEN_DEPTH)
                self._grow(child, sub, depth + 1, opened)
            else:
                node.add_leaf(label)

    def _snippet(self) -> str:
        assert self._current is not None
        return snippet(self._endpoints[self._current], self._report, self._language)

    def _code(self, endpoint: Json) -> None:
        code = snippet(endpoint, self._report, self._language)
        lexer = "python" if self._language == "python" else "bash"
        title = Text(f"  {self._language}", style=f"bold {ui.ACCENT}")
        title.append("   l switches language, c copies", style=ui.FAINT)
        self.query_one("#code-view", Static).update(Group(title, Text(), _highlight(code, lexer)))

    def _operation(self, endpoint: Json) -> Json:
        key = "x-websockets" if endpoint.get("protocol") == "ws" else "paths"
        paths = cast(dict[str, Json], self._document[key])
        method = str(endpoint["method"]).lower()
        return {str(endpoint["path"]): {method: paths[str(endpoint["path"])][method]}}

    def _spec(self, endpoint: Json) -> None:
        operation = json.loads(json.dumps(self._operation(endpoint)))
        text = yaml.safe_dump(operation, sort_keys=False, width=100)
        self.query_one("#spec-view", Static).update(_highlight(text, "yaml"))

    def _flow(self, endpoint: Json) -> None:
        """What to call before this endpoint, and what its own answer is good for."""
        steps = [*sequence(endpoint, self._endpoints), endpoint]
        numbers = {key_of(e): n for n, e in enumerate(steps, 1)}
        text = Text("\n  TO CALL IT\n", style=f"bold {ui.ACCENT}")
        if len(steps) == 1 and not endpoint["needs"]:
            text.append("\n  call it directly: no value comes from another response\n", ui.MUTED)
        else:
            for number, step in enumerate(steps, 1):
                text.append(f"\n  {number:>2}  ", style=f"bold {ui.STRONG}")
                text.append_text(ui.route_text(key_of(step)))
                if step is endpoint:
                    text.append("   you are here", style=f"bold {ui.ACCENT}")
                text.append("\n")
                for need in cast(list[Json], step["needs"]):
                    text.append(f"        {need['name']}", style=f"bold {ui.PARAM}")
                    text.append(f"  {ui.g().back}  ", style=ui.MUTED)
                    text.append(str(need["take"]), style=ui.TYPE)
                    number_of = numbers.get(str(need["operation"]))
                    if number_of:
                        text.append(f"  of step {number_of}\n", style=ui.MUTED)
                    else:
                        text.append("  of ", style=ui.MUTED)
                        text.append_text(ui.source_text(str(need["from"])))
                        text.append("\n")

        key = key_of(endpoint)
        feeds = [c for c in chains(self._endpoints) if c.source == key]
        if feeds:
            text.append("\n  WHAT IT FEEDS\n", style=f"bold {ui.ACCENT}")
            for chain in feeds:
                text.append(f"\n  {chain.take}\n", style=ui.TYPE)
                for position, (name, consumer) in enumerate(chain.into):
                    last = position == len(chain.into) - 1
                    branch = ui.g().corner if last else ui.g().tee
                    text.append(f"    {branch}{ui.g().arrow} ", style=ui.FAINT)
                    text.append(f"{name}  ", style=f"bold {ui.PARAM}")
                    text.append_text(ui.route_text(consumer))
                    text.append("\n")
        self.query_one("#flow-view", Static).update(text)

    # -- routes and traffic --------------------------------------------------------------

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action in ("traffic", "routes"):
            return self._calls is not None and self._in_traffic == (action == "routes")
        # The traffic view has its own meaning for these keys.
        return not (self._in_traffic and action in _ROUTE_ACTIONS)

    def _swap(self, *, traffic: bool) -> None:
        self._in_traffic = traffic
        self.query_one("#main").display = not traffic
        self.query_one(TrafficView).display = traffic
        self.query_one("#calls" if traffic else "#endpoints", OptionList).focus()
        self.refresh_bindings()

    def action_traffic(self) -> None:
        """From a route to its latest call."""
        view = self.query_one(TrafficView)
        self._swap(traffic=True)
        for call in reversed(self._calls or []):
            if self._current is not None and self._current == route_of(
                self._endpoints, call.exchange
            ):
                view.select(call.number)
                return

    def action_routes(self) -> None:
        """From a call to its route."""
        number = self.query_one(TrafficView).current
        call = next((c for c in self._calls or [] if c.number == number), None)
        route = route_of(self._endpoints, call.exchange) if call is not None else None
        self._swap(traffic=False)
        if route is not None and route in self._visible:
            options = self.query_one("#endpoints", OptionList)
            options.highlighted = options.get_option_index(str(route))

    # -- actions -----------------------------------------------------------------------

    def action_search(self) -> None:
        self.query_one("#search", Input).focus()

    def action_leave_search(self) -> None:
        search = self.query_one("#search", Input)
        if search.value:
            search.value = ""
        self.query_one("#endpoints", OptionList).focus()

    @on(Input.Changed, "#search")
    def _searched(self, event: Input.Changed) -> None:
        self._visible = filter_endpoints(self._endpoints, event.value)
        self._shown = len(self._visible)
        if self._animate:
            self._reveal_timer.stop()
        self._fill(self._visible)

    @on(Input.Submitted, "#search")
    def _submitted(self) -> None:
        self.query_one("#endpoints", OptionList).focus()

    def action_move(self, step: int) -> None:
        options = self.query_one("#endpoints", OptionList)
        if step > 0:
            options.action_cursor_down()
        else:
            options.action_cursor_up()

    def action_tab(self, name: str) -> None:
        self.query_one("#tabs", TabbedContent).active = name

    def action_language(self) -> None:
        self._language = "curl" if self._language == "python" else "python"
        if self._current is not None:
            self._code(self._endpoints[self._current])
        self.action_tab("code")

    def action_copy(self) -> None:
        if self._current is None:
            return
        endpoint = self._endpoints[self._current]
        active = self.query_one("#tabs", TabbedContent).active
        if active == "spec":
            text, what = (
                yaml.safe_dump(json.loads(json.dumps(self._operation(endpoint))), sort_keys=False),
                "spec",
            )
        elif active in ("code", "flow"):
            text, what = self._snippet(), f"{self._language} snippet"
        else:
            text, what = f"{endpoint['method']} {endpoint['path']}", "route"
        self.copy_to_clipboard(text)
        self.notify(f"{what} copied", timeout=2)


def _highlight(code: str, lexer: str) -> Syntax:
    return Syntax(
        code.rstrip("\n"),
        lexer,
        theme="github-dark",
        background_color=_CODE_BACKGROUND,
        word_wrap=True,
        padding=(0, 2),
    )


def explore(
    report: Json,
    document: Json,
    *,
    calls: list[Call] | None = None,
    traffic: bool = False,
    animate: bool = True,
) -> None:
    Explorer(report, document, calls=calls, traffic=traffic, animate=animate).run()
