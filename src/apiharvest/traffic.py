"""The traffic view: every call with the data it sent and received, and where each value went.

This is the one place where captured values are shown. They are drawn on screen and copied when
asked, never written to a file. Passwords, tokens and cookies are masked until ``m`` is pressed.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import ClassVar, cast
from urllib.parse import unquote

from rich.console import Group, RenderableType
from rich.syntax import Syntax
from rich.text import Text
from textual import events, on
from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import Input, OptionList, Static, TabbedContent, TabPane, Tree
from textual.widgets.option_list import Option
from textual.widgets.tree import TreeNode

from apiharvest import ui
from apiharvest.emit import replay
from apiharvest.infer.calls import Call, CookieChange, Sent, sent_cookies
from apiharvest.infer.flow import BROWSER_HEADERS
from apiharvest.ingest.filter import PASSWORD_FIELD
from apiharvest.ingest.har import Exchange

type Json = dict[str, object]

_MAX_TEXT = 400  # characters of a value on its line, when there is room
_PAGE = 100  # items of a list or an object shown at once
_OPEN_NODES = 160  # opened without being asked
_OPEN_DEPTH = 3
_PAUSE = 1.5  # seconds without a call: the user did something else
_PREVIEW_KEYS = 3
_LONG = 12  # characters: a shorter secret is masked whole
_JWT = re.compile(r"^[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*$")
_BASE64 = re.compile(r"^[A-Za-z0-9+/_-]{16,}={0,2}$")
_SECRET = re.compile(
    r"passw|passcode|passphrase|pwd|secret|token|authorization|cookie|credential|api[-_]?key|"
    r"session|jwt|signature|csrf|xsrf|totp|(^|[-_.])(sid|otp|auth)$",
    re.IGNORECASE,
)
_PARAMETER = re.compile(r"\{[^}]+\}")
_COOKIE_KINDS = {
    "new": ("+", ui.GOOD, "set"),
    "changed": ("~", ui.WARN, "changed"),
    "removed": ("-", ui.BAD, "removed"),
    "same": ("=", ui.FAINT, "set again, same value"),
    "page": ("*", ui.INFO, "no answer set it: written by the page, or older than the capture"),
}


# -- showing a value -----------------------------------------------------------------------


def is_secret(name: str, value: str = "") -> bool:
    """``cookie sid`` names a cookie: any long one may be a session, ``lang=en`` is not."""
    if name.startswith("cookie "):
        return len(value) >= _LONG or is_secret(name.removeprefix("cookie "), value)
    return _SECRET.search(name) is not None or _JWT.match(value) is not None


def mask(name: str, value: str) -> str:
    """Enough of a secret to recognise it from one call to the next, not to use it."""
    dots = "****" if ui.g().name == "ascii" else "••••"
    if PASSWORD_FIELD.search(name) or len(value) < _LONG:
        return dots
    return f"{value[:4]}{dots} ({len(value):,} chars)"


def cut(value: str, limit: int = _MAX_TEXT) -> str:
    """One line of at most ``limit`` characters, saying how long the value really is."""
    line = " ".join(value.split()) if any(c in value for c in "\r\n\t") else value
    if len(line) <= limit:
        return line
    more = f"{ui.g().more} ({len(value):,} chars)"
    if limit < len(more) + 8:
        more = ui.g().more
    return line[: max(limit - len(more), 1)] + more


def decoded(value: str) -> str | None:
    """What a JWT, a base64 or a URL-encoded JSON value holds, indented."""
    if _JWT.match(value):
        parts = [_from_base64(part) for part in value.split(".")[:2]]
        if all(parts):
            return "\n".join(cast(list[str], parts))
    if _BASE64.match(value):
        return _from_base64(value)
    if value.startswith(("%7B", "%5B")):
        value = unquote(value)
    return _indented(value) if value.startswith(("{", "[")) else None


def _from_base64(value: str) -> str | None:
    try:
        raw = base64.urlsafe_b64decode(value.replace("+", "-").replace("/", "_") + "===")
        return _indented(raw.decode("utf-8"))
    except (binascii.Error, UnicodeDecodeError):
        return None


def _indented(text: str) -> str | None:
    try:
        document: object = json.loads(text)
    except (ValueError, RecursionError):
        return None
    if not isinstance(document, (dict, list)):
        return None
    return json.dumps(document, indent=2, ensure_ascii=False)


def size_text(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    return f"{size / 1024:.1f} kB" if size < 1024**2 else f"{size / 1024**2:.1f} MB"


def title_of(exchange: Exchange) -> str:
    """The path, with the operation a GraphQL or JSON-RPC body names."""
    fields = exchange.request_body.value if exchange.request_body else None
    if isinstance(fields, dict):
        named = cast(Json, fields)
        name = named.get("operationName") or (named.get("method") if "jsonrpc" in named else None)
        if isinstance(name, str) and name:
            return f"{exchange.path}#{name}"
    return exchange.path


def method_of(exchange: Exchange) -> str:
    return "WS" if exchange.protocol == "ws" else exchange.method


def route_of(endpoints: list[Json], exchange: Exchange) -> int | None:
    """The endpoint a call belongs to: the one with the fewest parameters that fits."""
    found: list[tuple[int, int]] = []
    for index, endpoint in enumerate(endpoints):
        if endpoint["method"] != method_of(exchange):
            continue
        route, _, operation = str(endpoint["path"]).partition("#")
        literals = [re.escape(part) for part in _PARAMETER.split(route.rstrip("/"))]
        if not re.fullmatch("[^/]+".join(literals), exchange.path.rstrip("/")):
            continue
        if operation and operation not in (exchange.request_text or exchange.url):
            continue
        found.append((len(literals), index))
    return min(found)[1] if found else None


def _holds(call: Call) -> str:
    """Everything a call carries, to search in."""
    e = call.exchange
    parts = [method_of(e), str(e.status), e.url, unquote(e.url), e.request_text or ""]
    parts += [f"{k}: {v}" for headers in (e.request_headers, e.response_headers)
              for k, v in headers.items()]  # fmt: skip
    parts += [*e.set_cookie_lines, e.response_text or ""]
    parts += [json.dumps(body.value, ensure_ascii=False, default=str)
              for body in (e.request_body, e.response_body) if body is not None]  # fmt: skip
    parts += [json.dumps(m.value, ensure_ascii=False, default=str) for m in e.messages or ()]
    return "\n".join(parts).lower()


def _numbers(numbers: list[int], limit: int = 3) -> str:
    shown = " ".join(f"#{n}" for n in numbers[:limit])
    return f"{shown} +{len(numbers) - limit}" if len(numbers) > limit else shown


def _app(widget: Widget) -> App[None]:
    return cast("App[None]", widget.app)  # pyright: ignore[reportUnknownMemberType]


# -- one value, whole ----------------------------------------------------------------------


class ValueScreen(ModalScreen[None]):
    """A value in full, and what it holds when it is encoded."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape,q,enter", "close", "close"),
        Binding("c", "copy", "copy"),
        Binding("m", "reveal", "show secret"),
    ]

    def __init__(self, name: str, value: str, *, hidden: bool) -> None:
        super().__init__(id="value-screen")
        self._field = name
        self._held = value
        self._hidden = hidden

    def compose(self) -> ComposeResult:
        with VerticalScroll(id="value-box"):
            yield Static(id="value-text")

    def on_mount(self) -> None:
        box = self.query_one("#value-box")
        box.border_title = self._field or "value"
        box.border_subtitle = f"{len(self._held):,} chars   c copies   esc closes"
        box.focus()
        self._draw()

    def _draw(self) -> None:
        parts: list[RenderableType] = []
        if self._hidden:
            parts.append(Text(mask(self._field, self._held), style=ui.STRONG))
            parts.append(Text("\nmasked: m shows it", style=ui.FAINT))
        else:
            inside = decoded(self._held)
            if inside is None or not self._held.startswith(("{", "[")):
                parts.append(Text(self._held, style=ui.STRONG, overflow="fold"))
            if inside is not None:
                parts.append(Text("\ndecoded\n", style=f"bold {ui.ACCENT}"))
                parts.append(
                    Syntax(inside, "json", theme="github-dark", background_color="#12171e",
                           word_wrap=True)
                )  # fmt: skip
        self.query_one("#value-text", Static).update(Group(*parts))

    def action_reveal(self) -> None:
        self._hidden = not self._hidden
        self._draw()

    def action_copy(self) -> None:
        _app(self).copy_to_clipboard(self._held)
        self.notify("value copied", timeout=2)

    def action_close(self) -> None:
        self.dismiss()


# -- the view ------------------------------------------------------------------------------


def _children(name: str, value: object) -> list[tuple[str, str, object]]:
    """``(field, what the line starts with, value)`` for each part of a list or an object."""
    if isinstance(value, dict):
        return [(str(k), str(k), v) for k, v in cast(Json, value).items()]
    if isinstance(value, list):  # its items go by the name of the list
        return [(name, str(n), v) for n, v in enumerate(cast(list[object], value))]
    return []


@dataclass(slots=True)
class _Node:
    """What a line of a tree stands for."""

    name: str = ""
    value: object = None
    side: str = ""  # "sent" | "got": where to look for links
    goto: int | None = None  # the call it is linked to
    label: Text | None = None  # of a list or an object, without its preview
    loaded: bool = True
    start: int = 0  # first item shown under a "more" line


class TrafficView(Horizontal):
    """Calls on the left in the order they were sent, one call in detail on the right."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("slash", "search", "search", key_display="/"),
        Binding("escape", "leave_search", "back", show=False),
        Binding("j", "move(1)", "down", show=False),
        Binding("k", "move(-1)", "up", show=False),
        Binding("1", "tab('data')", "data"),
        Binding("2", "tab('headers')", "headers"),
        Binding("3", "tab('cookies')", "cookies"),
        Binding("4", "tab('trace')", "trace"),
        Binding("g", "jump", "go to"),
        Binding("m", "mask", "secrets"),
        Binding("a", "everything", "all"),
        Binding("c", "copy('curl')", "curl"),
        Binding("p", "copy('python')", "python"),
    ]

    def __init__(self) -> None:
        super().__init__(id="traffic")
        self._calls: dict[int, Call] = {}
        self._rows: list[tuple[int | None, str]] = []
        self._drawn: set[str] = set()
        self._seen = ""  # what the detail panel shows, to redraw it only when it changes
        self._linked: str = ""
        self._texts: dict[tuple[int, int, int], str] = {}  # what a call holds, for the search
        self._opened = 0
        self._width = 0
        self.current: int | None = None
        self.revealed = False
        self.everything = False

    def compose(self) -> ComposeResult:
        with Vertical(id="calls-side"):
            yield Input(placeholder="/ to search: a path, a field, any value", id="call-search")
            yield OptionList(id="calls")
        with Vertical(id="call-detail"):
            yield Static(id="call-head")
            with TabbedContent(id="call-tabs"):
                for number, name in enumerate(("Data", "Headers", "Cookies", "Trace"), 1):
                    with TabPane(f"{number} {name}", id=name.lower()):
                        yield Tree[_Node](name, id=f"{name.lower()}-tree")

    def on_mount(self) -> None:
        for name in ("data", "headers", "cookies", "trace"):
            tree = self._tree(name)
            tree.show_root = False
            tree.guide_depth = 3
        self.query_one("#calls-side").border_title = "traffic"
        self._fill()

    def _tree(self, name: str) -> Tree[_Node]:
        return cast("Tree[_Node]", self.query_one(f"#{name}-tree"))

    @property
    def _options(self) -> OptionList:
        return self.query_one("#calls", OptionList)

    # -- the list ----------------------------------------------------------------------

    def update_calls(self, calls: list[Call], *, follow: bool = False) -> None:
        self._calls = {call.number: call for call in calls}
        self._fill(follow=follow, stay=True)
        if self.current is not None:
            self._show(self.current)

    def _listed(self) -> list[Call]:
        words = self.query_one("#call-search", Input).value.lower().split()
        found: list[Call] = []
        for call in self._calls.values():
            useful = call.api or call.stored or call.feeds or call.sources
            if not (useful or self.everything or words):
                continue
            if words:
                key = (call.number, call.exchange.status, call.exchange.response_size)
                held = self._texts.get(key) or self._texts.setdefault(key, _holds(call))
                if not all(word in held for word in words):
                    continue
            found.append(call)
        return found

    def _fill(self, *, follow: bool = False, stay: bool = False) -> None:
        options, listed = self._options, self._listed()
        hosts = {c.exchange.host for c in listed if c.api}
        rows: list[tuple[int | None, Text]] = []
        before: Call | None = None
        for call in listed:
            if before is None or call.offset - before.offset > _PAUSE:
                rows.append((None, self._pause(before, call)))
            rows.append((call.number, self._row(call, len(hosts) > 1)))
            before = call
        plain = [(number, text.plain) for number, text in rows]
        known = len(self._rows)
        if not rows:
            options.clear_options()
            empty = " waiting for the first request…" if not self._calls else " no match"
            options.add_option(Option(Text(empty, style=ui.FAINT), disabled=True))
            self._rows = []
        elif known and plain[:known] == self._rows:
            options.add_options([self._option(*row) for row in rows[known:]])
            self._rows = plain
        else:
            place = options.scroll_y
            options.clear_options()
            options.add_options([self._option(*row) for row in rows])
            self._rows = plain
            if stay and not follow:
                self.call_after_refresh(options.scroll_to, y=place, animate=False)
        hidden = len(self._calls) - len(listed)
        side = self.query_one("#calls-side")
        side.border_subtitle = f"{len(listed)} calls" + (f", {hidden} hidden" if hidden else "")
        if listed:
            numbers = {c.number for c in listed}
            wanted = self.current if self.current in numbers and not follow else None
            self._highlight(wanted if wanted is not None else listed[-1 if follow else 0].number)

    def _option(self, number: int | None, text: Text) -> Option:
        return Option(text, id=None if number is None else str(number), disabled=number is None)

    def _highlight(self, number: int) -> None:
        self._options.highlighted = self._options.get_option_index(str(number))
        self._show(number)

    def _pause(self, before: Call | None, call: Call) -> Text:
        started = call.exchange.started
        clock = f"{datetime.fromtimestamp(started):%H:%M:%S}" if started is not None else "start"
        text = Text()
        text.append(f" {clock}", style=f"bold {ui.ACCENT}")
        if before is not None:
            text.append(f"  {call.offset - before.offset:,.1f} s later", style=ui.FAINT)
        return text

    def _row(self, call: Call, hosts: bool) -> Text:
        exchange = call.exchange
        row = Text(f"{call.number:>4} ", style=ui.FAINT, no_wrap=True, overflow="ellipsis")
        row.append_text(ui.badge(method_of(exchange)))
        row.append(f" {exchange.status or '...'!s:<4}", style=ui.status_style(exchange.status))
        width = self._options.scrollable_content_region.width or 60
        marks = Text()
        if call.sources:
            marks.append(f" {ui.g().back}{_numbers(call.sources, 1)}", style=ui.ACCENT)
        if call.stored:
            marks.append(f" {ui.g().kept}" + (" cookies" if width >= 60 else ""), style=ui.WARN)
        room = max(width - 18 - marks.cell_len, 12)
        title = title_of(exchange)
        if hosts or not call.api:
            title = f"{exchange.host}{title}"
        path = ui.fit_path(title, room)
        row.append(path, style=ui.STRONG if call.api else ui.FAINT)
        row.append_text(marks)
        return row

    def on_resize(self, event: events.Resize) -> None:
        """Lines are cut to the width: coming back to the view as it was redraws nothing."""
        if event.size.width not in (0, self._width):
            self._width = event.size.width
            self._rows, self._seen = [], ""
            self.call_after_refresh(self._resized)

    def _resized(self) -> None:
        self._fill()
        if self.current is not None:
            self._show(self.current)

    @on(OptionList.OptionHighlighted, "#calls")
    def _highlighted(self, event: OptionList.OptionHighlighted) -> None:
        latest = event.option_index == self._options.highlighted  # not one already left behind
        if latest and event.option.id is not None:
            self._show(int(event.option.id))

    @on(Input.Changed, "#call-search")
    def _searched(self) -> None:
        self._fill()

    @on(Input.Submitted, "#call-search")
    def _submitted(self) -> None:
        self._options.focus()

    # -- one call ----------------------------------------------------------------------

    def select(self, number: int) -> None:
        """Point at a call, even one the list was hiding."""
        if number not in self._calls:
            return
        if number not in {n for n, _ in self._rows}:
            self.query_one("#call-search", Input).value = ""
            self.everything = self.everything or number not in {c.number for c in self._listed()}
            self._fill()
        self._highlight(number)

    def _show(self, number: int) -> None:
        call = self._calls.get(number)
        if call is None:
            return
        e = call.exchange
        frames = len(e.messages or ())
        seen = repr((number, self.revealed, e.status, e.response_size, frames))
        linked = repr((number, e.duration, call.sources, call.users))
        if seen == self._seen and linked == self._linked:
            return
        moved = number != self.current
        self.current = number
        self.query_one("#call-head", Static).update(self._head(call))
        if seen == self._seen:  # only its links changed: what is being read stays as it is
            self._drawn.discard("trace")
        else:
            self._drawn.clear()
        self._seen, self._linked = seen, linked
        self._draw()
        if moved:
            for name in self._drawn:
                self._tree(name).scroll_home(animate=False)

    @on(TabbedContent.TabActivated, "#call-tabs")
    def _draw(self) -> None:
        """Fill the open tab, once per call."""
        name = self.query_one("#call-tabs", TabbedContent).active
        if self.current is None or not name or name in self._drawn:
            return
        self._drawn.add(name)
        tree, call = self._tree(name), self._calls[self.current]
        tree.clear()
        tree.cursor_line = -1
        self._opened = 0
        draw = {"data": self._data, "headers": self._headers, "cookies": self._cookies}
        draw.get(name, self._trace)(tree.root, call)
        tree.root.expand()

    def _head(self, call: Call) -> RenderableType:
        e = call.exchange
        first = Text()
        first.append(f"#{call.number} ", style=f"bold {ui.ACCENT}")
        first.append_text(ui.badge(method_of(e)))
        first.append(f" {title_of(e)}", style=f"bold {ui.STRONG}")
        second = Text()
        second.append(f"{e.status or 'no answer yet'}", style=f"bold {ui.status_style(e.status)}")
        details = [e.origin, f"{e.duration * 1000:,.0f} ms", size_text(e.response_size)]
        if e.started is not None:
            details.append(f"{datetime.fromtimestamp(e.started):%H:%M:%S}")
        second.append("   " + "   ".join(details), style=ui.MUTED)
        lines, room = [first, second], self.query_one("#call-head").content_region.width or 80
        chips = Text()
        for text, style in self._chips(call):
            if chips and chips.cell_len + len(text) + 2 > room:
                lines.append(chips)
                chips = Text()
            chips.append(f" {text} ", style=style)
            chips.append(" ")
        return Group(*lines, chips) if chips else Group(*lines)

    def _chips(self, call: Call) -> Iterator[tuple[str, str]]:
        """What the call does, in a few words."""
        body = call.exchange.request_body
        fields: object = body.value if body else None
        if isinstance(fields, dict) and any(map(PASSWORD_FIELD.search, cast(Json, fields))):
            yield "sign-in", f"{ui.INK} on {ui.WARN}"
        if call.sources:
            yield f"uses data of {_numbers(call.sources)}", f"{ui.ACCENT} on #2e1f12"
        if call.users:
            yield f"feeds {_numbers(call.users)}", f"{ui.GOOD} on #12261a"
        if call.stored:
            count = len(call.stored)
            yield f"changes {count} cookie{'s' * (count != 1)}", f"{ui.WARN} on #2b2415"
        if call.made:
            count = len(call.made)
            yield f"{count} value{'s' * (count != 1)} no answer gave", f"{ui.INFO} on #13233a"

    # -- drawing values ----------------------------------------------------------------

    def _shown(self, name: str, value: str, room: int) -> str:
        if self.revealed or not is_secret(name, value):
            return cut(value, room)
        word, _, credential = value.partition(" ")
        if name == "authorization" and credential:
            return f"{word} {mask(name, credential)}"
        return mask(name, value)

    def _room(self, node: TreeNode[_Node], before: int = 0) -> int:
        """Characters left on a line under ``node`` once ``before`` are written."""
        level = 1
        while node.parent is not None:
            node, level = node.parent, level + 1
        # A tab opened for the first time has no size yet: the others tell what it will be.
        trees = [node.tree, *(self._tree(name) for name in ("data", "headers", "cookies", "trace"))]
        width = next((w for t in trees if (w := t.scrollable_content_region.width)), 80)
        return min(max(width - 3 * level - before, 16), _MAX_TEXT)

    def _add(self, node: TreeNode[_Node], label: Text, data: _Node | None = None) -> None:
        """Add a line, cut to the width of the panel."""
        label.truncate(self._room(node), overflow="ellipsis")
        node.add_leaf(label, data)

    def _link(self, side: str, name: str, value: str) -> tuple[list[int], str]:
        """Calls that gave this value, or that reuse it."""
        assert self.current is not None
        call = self._calls[self.current]
        if side == "sent":
            if name == "authorization":
                value = value.partition(" ")[2] or value
            found = {s.given.call for s in call.uses
                     if s.given and s.name == name and s.value == value}  # fmt: skip
            return sorted(found), ui.g().back
        users = {number for number, s in call.feeds
                 if s.given and s.given.name == name and s.value == value}  # fmt: skip
        return sorted(users), ui.g().arrow

    def _leaf(self, node: TreeNode[_Node], name: str, value: object, side: str, key: str) -> None:
        """One scalar. ``name`` says what it is, ``key`` is what the line starts with."""
        text = value if isinstance(value, str) else json.dumps(value, default=str)
        numbers, arrow = self._link(side, name, text) if side else ([], "")
        link = f"  {arrow} {_numbers(numbers)}" if numbers else ""
        label = Text()
        label.append(f"{key}  " if key else "", style=ui.PARAM)
        if isinstance(value, str):
            hidden = not self.revealed and is_secret(name, value)
            room = self._room(node, label.cell_len + len(link))
            shown = self._shown(name, value, room) or '""'
            if len(shown) > room:  # a masked value: its length goes first
                shown = shown.split(" (")[0]
            label.append(shown, style=ui.WARN if hidden else ui.STRONG)
            if not hidden and len(value) > _PREVIEW_KEYS and decoded(value) is not None:
                label.append("  JSON inside", style=ui.FAINT)
        else:
            label.append(
                text, style=ui.LITERAL if value is None or isinstance(value, bool) else ui.TYPE
            )
        label.append(link, style=f"bold {ui.ACCENT}")
        self._add(node, label, _Node(name, text, side, numbers[0] if numbers else None))

    def _value(
        self, node: TreeNode[_Node], name: str, value: object, side: str, key: str, depth: int = 0
    ) -> None:
        """A JSON value: lists and objects are opened when asked, the first ones by themselves."""
        children = _children(name, value)
        if not children:
            self._leaf(node, name, value, side, key)
            return
        label = Text(key, style=ui.PARAM)
        label.append(f"  [{len(children)}]" if isinstance(value, list) else "", style=ui.TYPE)
        few = self._opened < _OPEN_NODES and len(children) <= _PAGE
        opened = few and depth < _OPEN_DEPTH
        data = _Node(name, cast(object, value), side, label=label, loaded=False)
        child = node.add(label, data, expand=opened)
        if opened:
            self._load(child, depth)
        else:
            child.set_label(self._previewed(child))

    def _previewed(self, node: TreeNode[_Node]) -> Text:
        """``guilds [12]  {id: 1, name: a, …}``, for a node that is closed."""
        assert node.data is not None
        assert node.data.label is not None
        value, text = node.data.value, node.data.label.copy()
        if isinstance(value, list):
            listed = cast(list[object], value)
            value = listed[0]
            if not isinstance(value, (dict, list)):
                text.append(f"  {self._sample(node.data.name, listed)}", style=ui.FAINT)
        if not isinstance(value, dict):
            return text
        items = list(cast(Json, value).items())
        parts: list[str] = []
        for name, item in items[:_PREVIEW_KEYS]:
            if isinstance(item, (dict, list)):
                parts.append(f"{name}: {ui.g().more}")
            else:
                raw = item if isinstance(item, str) else json.dumps(item, default=str)
                hidden = not self.revealed and is_secret(name, raw)
                parts.append(f"{name}: {mask(name, raw) if hidden else cut(raw, 18)}")
        if len(items) > _PREVIEW_KEYS:
            parts.append(ui.g().more)
        text.append(f"  {{{', '.join(parts)}}}", style=ui.FAINT)
        text.truncate(self._room(node) - 2, overflow="ellipsis")
        return text

    def _sample(self, name: str, values: list[object]) -> str:
        """The first values of a plain list: ``home, new, …``."""
        shown = [v if isinstance(v, str) else json.dumps(v, default=str) for v in values]
        few = [mask(name, v) if not self.revealed and is_secret(name, v) else cut(v, 18)
               for v in shown[:_PREVIEW_KEYS]]  # fmt: skip
        return ", ".join([*few, ui.g().more] if len(shown) > _PREVIEW_KEYS else few)

    def _load(self, node: TreeNode[_Node], depth: int, start: int = 0) -> None:
        """Add the children of a list or an object, a page at a time."""
        data = node.data
        assert data is not None
        data.loaded = True
        items = _children(data.name, data.value)
        shown = items[start : start + _PAGE]
        self._opened += len(shown)
        for position, (name, key, value) in enumerate(shown):
            first = position == 0 or name == key  # of a list, only the first item is opened
            self._value(node, name, value, data.side, key, depth + 1 if first else _OPEN_DEPTH)
        rest = len(items) - start - len(shown)
        if rest > 0:
            more = Text(f"{ui.g().more} {rest:,} more, enter shows them", style=ui.FAINT)
            node.add_leaf(more, _Node(start=start + _PAGE))

    @on(Tree.NodeExpanded)
    def _expanded(self, event: Tree.NodeExpanded[_Node]) -> None:
        data = event.node.data
        if data is not None and data.label is not None:
            event.node.set_label(data.label)
            if not data.loaded:
                self._load(event.node, _OPEN_DEPTH)

    @on(Tree.NodeCollapsed)
    def _collapsed(self, event: Tree.NodeCollapsed[_Node]) -> None:
        if event.node.data is not None and event.node.data.label is not None:
            event.node.set_label(self._previewed(event.node))

    @on(Tree.NodeSelected)
    def _selected(self, event: Tree.NodeSelected[_Node]) -> None:
        node, data = event.node, event.node.data
        if data is None or node.allow_expand:
            return
        if data.start and node.parent is not None:
            parent, start = node.parent, data.start
            node.remove()
            self._load(parent, _OPEN_DEPTH, start)
        elif isinstance(data.value, str) and data.side != "jump":
            hidden = not self.revealed and is_secret(data.name, data.value)
            screen = ValueScreen(data.name, data.value, hidden=hidden)
            _app(self).push_screen(screen)
        elif data.goto is not None:
            self.select(data.goto)

    def _section(self, root: TreeNode[_Node], title: str, detail: str = "") -> TreeNode[_Node]:
        label = Text()
        label.append(title, style=f"bold {ui.ACCENT}")
        label.append(f"  {detail}" if detail else "", style=ui.MUTED)
        return root.add(label, expand=True)

    def _note(self, node: TreeNode[_Node], text: str) -> None:
        node.add_leaf(Text(text, style=ui.FAINT))

    def _pairs(
        self, node: TreeNode[_Node], title: str, pairs: Iterable[tuple[str, str]], side: str,
        *, opened: bool = True,
    ) -> None:  # fmt: skip
        listed = list(pairs)
        if listed:
            label = Text(title, style=ui.MUTED)
            label.append(f"  {len(listed)}", style=ui.FAINT)
            group = node.add(label, expand=opened)
            for name, value in listed:
                self._leaf(group, name, value, side, name)

    # -- the tabs ----------------------------------------------------------------------

    def _data(self, root: TreeNode[_Node], call: Call) -> None:
        e = call.exchange
        sent = self._section(root, "SENT")
        self._pairs(sent, "query", e.query, "sent")
        self._pairs(sent, "headers", self._own_headers(e), "sent")
        self._cookie_pairs(sent, "cookies", sent_cookies(e))
        if e.request_body is not None:
            self._value(sent, "body", e.request_body.value, "sent", "body")
        elif e.request_text:
            self._leaf(sent, "body", e.request_text, "sent", "body")
        if not sent.children:
            self._note(sent, "nothing: no parameters and no body")

        if e.messages is not None:
            frames = self._section(root, "MESSAGES", f"{len(e.messages)}")
            for message in e.messages:
                way = ("sent", "sent") if message.sent else ("received", "got")
                self._value(frames, "message", message.value, way[1], way[0], _OPEN_DEPTH)
        else:
            mime = e.response_mime or ""
            got = self._section(root, "RECEIVED", f"{mime}  {size_text(e.response_size)}")
            if e.response_body is not None:
                self._value(got, "body", e.response_body.value, "got", "body")
            elif e.response_text:
                self._leaf(got, "body", e.response_text, "", "body")
            if location := e.response_headers.get("location"):
                self._leaf(got, "redirect", location, "", "redirects to")
            if not got.children:
                binary = e.response_size and mime
                self._note(got, "content not kept: it is not text" if binary else "no body")

        if call.changes:
            changed = self._section(root, "COOKIES CHANGED", f"{len(call.stored)}")
            for change in call.changes:
                self._change(changed, change)

    def _own_headers(self, exchange: Exchange) -> list[tuple[str, str]]:
        return [
            (name, value)
            for name, value in exchange.request_headers.items()
            if name in ("authorization", "content-type")
            or not (name in BROWSER_HEADERS or name.startswith(("sec-", "if-", ":")))
        ]

    def _cookie_pairs(
        self, node: TreeNode[_Node], title: str, cookies: list[tuple[str, str]]
    ) -> None:
        if not cookies:
            return
        label = Text(title, style=ui.MUTED)
        label.append(f"  {len(cookies)}", style=ui.FAINT)
        group = node.add(label, expand=False)
        for name, value in cookies:
            line = Text()
            line.append(f"{name}  ", style=ui.PARAM)
            self._append_cookie(line, name, value)
            numbers, arrow = self._link("sent", name, value)
            if numbers:
                line.append(f"  {arrow} {_numbers(numbers)}", style=f"bold {ui.ACCENT}")
            goto = numbers[0] if numbers else None
            self._add(group, line, _Node(f"cookie {name}", value, "sent", goto))

    def _append_cookie(self, line: Text, name: str, value: str) -> None:
        hidden = not self.revealed and is_secret(f"cookie {name}", value)
        shown = mask(name, value) if hidden else cut(value, 40)
        line.append(shown, style=ui.WARN if hidden else ui.STRONG)

    def _change(self, node: TreeNode[_Node], change: CookieChange) -> None:
        mark, color, words = _COOKIE_KINDS[change.kind]
        label = Text()
        label.append(f"{mark} ", style=f"bold {color}")
        label.append(f"{change.name}  ", style=ui.PARAM)
        if change.kind in ("changed", "page") and change.before is not None:
            self._append_cookie(label, change.name, change.before)
            label.append(f" {ui.g().arrow} ", style=ui.MUTED)
        if change.after is not None:
            self._append_cookie(label, change.name, change.after)
            label.append("  ")
        label.append(words, style=color)
        self._append_attributes(node, label, change.attributes)
        value = change.after if change.after is not None else change.before
        self._add(node, label, _Node(f"cookie {change.name}", value or "", "got"))

    def _append_attributes(
        self, node: TreeNode[_Node], label: Text, attributes: Sequence[str]
    ) -> None:
        """``Path=/  HttpOnly``: the ones that fit whole, the Headers tab has the full line."""
        for text in attributes:
            if label.cell_len + len(text) + 2 > self._room(node):
                break
            label.append(f"  {text}", style=ui.FAINT)

    def _headers(self, root: TreeNode[_Node], call: Call) -> None:
        e = call.exchange
        got = [(n, v) for n, v in e.response_headers.items() if n != "set-cookie"]
        got += [("set-cookie", line) for line in e.set_cookie_lines]
        for title, headers in (("SENT", list(e.request_headers.items())), ("RECEIVED", got)):
            section = self._section(root, title, f"{len(headers)}")
            for name, value in headers:
                self._leaf(section, name, value, "", name)

    def _cookies(self, root: TreeNode[_Node], call: Call) -> None:
        if call.changes:
            section = self._section(root, "THIS CALL", f"{len(call.stored)} changed")
            for change in call.changes:
                self._change(section, change)
        jar = self._section(root, "THE JAR AFTER IT", f"{len(call.jar)} cookies")
        if not call.jar:
            self._note(jar, "empty: no cookie for this site so far")
        for name, cookie in sorted(call.jar.items()):
            label = Text()
            label.append(f"{name}  ", style=ui.PARAM)
            self._append_cookie(label, name, cookie.value)
            origin = f"set by #{cookie.set_by}" if cookie.set_by else "no captured answer set it"
            label.append(f"  {origin}", style=ui.ACCENT if cookie.set_by else ui.FAINT)
            self._append_attributes(jar, label, cookie.attributes)
            self._add(jar, label, _Node(f"cookie {name}", cookie.value, "got", cookie.set_by))

    def _trace(self, root: TreeNode[_Node], call: Call) -> None:
        came = self._section(root, "WHERE ITS VALUES COME FROM")
        for sent in sorted(call.uses, key=lambda s: s.place.startswith("cookie ")):
            assert sent.given is not None
            label = self._placed(sent)
            label.append(f"  {ui.g().back} ", style=ui.MUTED)
            self._append_call(label, sent.given.call, sent.given.place, ui.TYPE)
            self._add(came, label, _Node(sent.name, sent.value, "jump", sent.given.call))
        if not call.uses:
            self._note(came, "nowhere: no value it sends was in an earlier answer")

        if call.made:
            made = self._section(root, "NO ANSWER GAVE THESE", "made by the page, or typed")
            for sent in call.made:
                label = self._placed(sent)
                label.append(f"  {sent.note}", style=ui.INFO)
                self._add(made, label, _Node(sent.name, sent.value))

        fed = self._section(root, "WHO REUSES ITS ANSWER")
        for number, sent in call.feeds[:_PAGE]:
            assert sent.given is not None
            label = Text()
            label.append(sent.given.place, style=ui.TYPE)
            label.append(f"  {ui.g().arrow} ", style=ui.MUTED)
            self._append_call(label, number, sent.place, ui.PARAM)
            self._add(fed, label, _Node(sent.name, sent.value, "jump", number))
        if not call.feeds:
            self._note(fed, "no later call sends a value read here")

    def _placed(self, sent: Sent) -> Text:
        label = Text()
        label.append(f"{sent.place}  ", style=ui.PARAM)
        name = sent.place if sent.place.startswith("cookie ") else sent.name
        label.append(self._shown(name, sent.value, 32), style=ui.STRONG)
        return label

    def _append_call(self, label: Text, number: int, place: str, color: str) -> None:
        """``#4 body access_token  POST /login``: the call last, as it may not fit."""
        exchange = self._calls[number].exchange
        label.append(f"#{number} ", style=f"bold {ui.ACCENT}")
        label.append(place, style=color)
        label.append(f"  {method_of(exchange)} {title_of(exchange)}", style=ui.FAINT)

    # -- what the keys do --------------------------------------------------------------

    def action_search(self) -> None:
        self.query_one("#call-search", Input).focus()

    def action_leave_search(self) -> None:
        self.query_one("#call-search", Input).value = ""
        self._options.focus()

    def action_move(self, step: int) -> None:
        if step > 0:
            self._options.action_cursor_down()
        else:
            self._options.action_cursor_up()

    def action_tab(self, name: str) -> None:
        self.query_one("#call-tabs", TabbedContent).active = name

    def action_jump(self) -> None:
        """To the call the pointed value comes from, or goes to."""
        tree = self._tree(self.query_one("#call-tabs", TabbedContent).active)
        node = tree.cursor_node if tree.has_focus else None
        if node is not None and node.data is not None and node.data.goto is not None:
            self.select(node.data.goto)
        else:
            self.notify("point at a value followed by a call number", timeout=3)

    def action_mask(self) -> None:
        self.revealed = not self.revealed
        self.notify("secrets are shown" if self.revealed else "secrets are masked", timeout=2)
        if self.current is not None:
            self._show(self.current)

    def action_everything(self) -> None:
        self.everything = not self.everything
        self._fill()

    def action_copy(self, language: str) -> None:
        if self.current is None:
            return
        exchange = self._calls[self.current].exchange
        text = replay.curl(exchange) if language == "curl" else replay.python(exchange)
        _app(self).copy_to_clipboard(text)
        what = f"#{self.current} copied as {language}"
        self.notify(f"{what}, its cookies and tokens included", timeout=4)
