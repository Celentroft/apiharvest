"""``record``, full screen: the explorer fills up while the site is being browsed."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import ClassVar, cast

from rich.console import Group, RenderableType
from rich.text import Text
from textual import events, on
from textual.binding import Binding, BindingType
from textual.widgets import Input, OptionList, Static
from textual.widgets.option_list import Option

from apiharvest import ui
from apiharvest.emit.openapi import to_openapi
from apiharvest.emit.report import CaptureInfo, build_report
from apiharvest.emit.sdk import sign_in_of
from apiharvest.explorer import Explorer, Stats, filter_endpoints
from apiharvest.infer.calls import Call, build_calls
from apiharvest.ingest.filter import choose
from apiharvest.ingest.har import Capture, parse_har
from apiharvest.model import build_model
from apiharvest.traffic import TrafficView

type Json = dict[str, object]
type Listener = Callable[[Callable[[list[Json]], None], Callable[[], bool]], list[Json]]

_REFRESH_SECONDS = 0.5
_FRESH_SECONDS = 6.0  # how long a new route stays marked
_FEED_LINES = 5


def analyse(capture: Capture, name: str) -> tuple[Json, Json] | None:
    """``(report, document)`` of the traffic so far; ``None`` while no API call was seen."""
    selection = choose(capture.exchanges)
    if not selection.exchanges:
        return None
    model = build_model(selection.exchanges, context=capture.exchanges)
    document = to_openapi(model)
    info = CaptureInfo(
        name=name,
        requests=len(capture.exchanges),
        skipped=capture.skipped,
        other_hosts=tuple(selection.others),
        without_credentials=capture.without_credentials,
    )
    return build_report(model, document, info), document


def _empty(name: str) -> Json:
    summary: Json = {"requests": 0, "apiCalls": 0, "endpoints": 0, "paths": 0, "hosts": []}
    return {"capture": name, "summary": summary, "endpoints": [], "schemas": {}, "auth": []}


def _short(path: str) -> str:
    """``path`` as the top bar has room for it: from here, or just the file's name."""
    try:
        return Path(path).resolve().relative_to(Path.cwd()).as_posix()
    except (OSError, ValueError):
        return Path(path).name


def _key(endpoint: Json) -> str:
    return f"{endpoint['method']} {endpoint['path']}"


def _shape(endpoint: Json) -> str:
    """What the detail panel draws: a new call that changes nothing else does not redraw it."""
    return repr({k: v for k, v in endpoint.items() if k not in ("calls", "responses")}) + repr(
        [
            {k: v for k, v in r.items() if k != "count"}
            for r in cast(list[Json], endpoint["responses"])
        ]
    )


class LiveExplorer(Explorer):
    """The explorer, fed by a recording in progress.

    ``listen(watch, stop)`` records until the browser window is closed or ``stop()`` says so,
    calling ``watch`` with the entries so far; ``save`` writes the final ones and says where.
    """

    CSS_PATH = "../explorer.tcss"
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("f", "follow", "follow"),
        Binding("s", "stop", "stop"),
    ]

    def __init__(
        self, listen: Listener, save: Callable[[list[Json]], str], *, name: str, site: str
    ) -> None:
        super().__init__(_empty(name), {}, calls=[], animate=False)
        self._listener = listen
        self._save = save
        self._name = name
        self._site = site
        self._stopping = threading.Event()
        self._latest: list[Json] | None = None  # set by the recording thread
        self._analysing = False
        self._quit_after = False
        self._started = time.monotonic()
        self._blink = False
        self.following = True
        self.recording = True
        self.saved: str | None = None
        self.entries = 0
        self.error: Exception | None = None
        self._known: dict[str, float] = {}  # route -> when it first showed up
        self._marked: set[str] = set()
        self._feed: list[Text] = []
        self._told: set[str] = set()

    def _opened(self) -> None:
        side = self.query_one("#side")
        side.mount(Static(id="feed"))
        side.border_subtitle = self._site
        self.call_after_refresh(self._welcome)
        self.set_interval(_REFRESH_SECONDS, self._pulse)
        self.run_worker(self._record, thread=True, group="record", exit_on_error=False)

    # -- the recording thread ----------------------------------------------------------

    def _record(self) -> None:
        try:
            entries = self._listener(self._offer, self._stopping.is_set)
            path = self._save(entries) if entries else None
        except Exception as exc:  # shown here, and raised again by the command
            self.call_from_thread(self._failed, exc)
            return
        self.call_from_thread(self._recorded, entries, path)

    def _offer(self, entries: list[Json]) -> None:
        self._latest = entries

    def _failed(self, error: Exception) -> None:
        self.error = error
        self.recording = False
        self.exit()

    def _recorded(self, entries: list[Json], path: str | None) -> None:
        self.recording = False
        self.refresh_bindings()
        self.entries = len(entries)
        self.saved = path
        self._latest = entries or None
        self._pulse()
        if self._quit_after or path is None:
            self.exit()
        else:
            self.notify(f"saved to {path}. Browse the result, q quits.", title="recording done")

    # -- refreshing --------------------------------------------------------------------

    def _pulse(self) -> None:
        self._blink = not self._blink
        self.query_one("#brand", Static).update(self._brand())
        if self._latest is not None and not self._analysing:
            entries, self._latest = self._latest, None
            self._analysing = True
            work = partial(self._work, entries)
            self.run_worker(work, thread=True, group="analyse", exit_on_error=False)
        fresh = self._fresh()
        if fresh != self._marked:  # a mark has expired
            self._marked = fresh
            self._fill(self._visible)

    def _work(self, entries: list[Json]) -> None:
        calls: list[Call] | None = None
        result: tuple[Json, Json] | None = None
        try:
            capture = parse_har({"log": {"entries": entries}})
            calls = build_calls(capture.exchanges)
            result = analyse(capture, self._name)
        except Exception as exc:  # the next look may go through; the capture is not at risk
            self.call_from_thread(self._said, "analysis", f"could not read the traffic: {exc}")
        self.call_from_thread(self._apply, calls, result)

    def _apply(self, calls: list[Call] | None, result: tuple[Json, Json] | None) -> None:
        self._analysing = False
        if calls is not None:
            self._calls = calls
            self.query_one(TrafficView).update_calls(calls, follow=self.following)
        if result is None:
            return
        old = self._endpoints[self._current] if self._current is not None else None
        kept, shape = (_key(old), _shape(old)) if old else (None, "")
        self._load(*result)
        now = time.monotonic()
        new = [e for e in self._endpoints if _key(e) not in self._known]
        for endpoint in new:
            self._known[_key(endpoint)] = now
            self._add_to_feed(endpoint)
        self._marked = self._fresh()
        index = {_key(e): n for n, e in enumerate(self._endpoints)}
        target = index.get(kept) if kept else None
        if new and self.following:  # the latest one that has an answer to show
            shown = [e for e in new if any("schema" in r for r in cast(list[Json], e["responses"]))]
            target = index[_key((shown or new)[-1])]
        self.query_one(Stats).set(self._counters())
        query = self.query_one("#search", Input).value
        if query:
            self._visible = filter_endpoints(self._endpoints, query)
        # The list moved under the selection: point at the same route again.
        moved = target is None or index.get(kept or "") != target
        redraw = moved or _shape(self._endpoints[cast(int, target)]) != shape
        self._current = target
        self._fill(self._visible)
        if target is not None and target in self._visible:
            if redraw:
                self._current = None
                self._show(target)
            else:
                self.query_one("#head", Static).update(self._head(self._endpoints[target]))
        self._announce()

    def _announce(self) -> None:
        found = sign_in_of(self._report)
        if found is None:
            return
        extra = ", one-time code included" if found.one_time else ""
        self._said("sign-in", f"{found.operation}: the client will have sign_in(){extra}")

    def _said(self, about: str, message: str) -> None:
        if about not in self._told:
            self._told.add(about)
            self.notify(message, title=about, timeout=8)

    def _fresh(self) -> set[str]:
        now = time.monotonic()
        return {key for key, since in self._known.items() if now - since < _FRESH_SECONDS}

    # -- drawing -----------------------------------------------------------------------

    def _brand(self) -> Text:
        text = Text(" ")
        text.append_text(ui.gradient("APIHARVEST"))
        if self.recording:
            seconds = int(time.monotonic() - self._started)
            dot = ui.BAD if self._blink else ui.FAINT
            text.append("   ● ", style=f"bold {dot}")
            text.append("REC ", style=f"bold {ui.BAD}")
            text.append(f"{seconds // 60:02d}:{seconds % 60:02d}", style=ui.MUTED)
            text.append("   close the browser window to finish", style=ui.FAINT)
        else:
            text.append(f"   {ui.g().ok} ", style=f"bold {ui.GOOD}")
            text.append(f"saved {_short(self.saved)}" if self.saved else self._name, style=ui.MUTED)
        return text

    def _welcome(self) -> None:
        if self._endpoints:
            return
        wide = self.query_one("#detail").content_region.width >= ui.BIG_LOGO_WIDTH + 4
        logo: list[RenderableType] = list(ui.big_logo()) if wide else []
        text = Text("\nUse the site in the browser window.\n", style=f"bold {ui.STRONG}")
        text.append("Routes, schemas and code appear here as you go.\n", style=ui.MUTED)
        text.append("t shows every call instead, with the data it carries.\n", style=ui.MUTED)
        text.append("\nSign in on its sign-in page: the client then signs in by itself.", ui.FAINT)
        self.query_one("#head", Static).update(Group(Text(), *logo, text))
        self.query_one("#tabs").display = False

    def _fill(self, indexes: list[int]) -> None:
        if self._endpoints:
            self.query_one("#tabs").display = True
            super()._fill(indexes)
            return
        options = self.query_one("#endpoints", OptionList)
        options.clear_options()
        options.add_option(Option(Text(" waiting for API calls…", style=ui.FAINT), disabled=True))

    def _row(self, endpoint: Json) -> Text:
        row = super()._row(endpoint)
        if _key(endpoint) in self._marked:
            row.append(" ● new", style=f"bold {ui.GOOD}")
        return row

    def _path_width(self) -> int:
        return max(super()._path_width() - 6, 12)  # room for the "new" mark

    def _add_to_feed(self, endpoint: Json) -> None:
        line = Text(f" {datetime.now():%H:%M:%S}  ", style=ui.FAINT)
        line.append("+ ", style=f"bold {ui.GOOD}")
        line.append_text(ui.route_text(_key(endpoint)))
        line.no_wrap, line.overflow = True, "ellipsis"
        self._feed = [*self._feed, line][-_FEED_LINES:]
        self.query_one("#feed", Static).update(Group(*self._feed))

    # -- what the keys do --------------------------------------------------------------

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action in ("follow", "stop"):
            return self.recording
        return super().check_action(action, parameters)

    def action_follow(self) -> None:
        self.following = not self.following
        if self.following and self._calls:
            self.query_one(TrafficView).update_calls(self._calls, follow=True)
        self.notify(f"follow what is new: {'on' if self.following else 'off'}", timeout=2)

    def action_traffic(self) -> None:
        super().action_traffic()
        if self.following and self._calls:
            self.query_one(TrafficView).update_calls(self._calls, follow=True)

    def action_stop(self) -> None:
        if self.recording:
            self._stopping.set()
            self.notify("closing the browser and saving…", timeout=4)

    async def action_quit(self) -> None:
        if self.recording:
            self._quit_after = True
            self.action_stop()
        else:
            self.exit()

    def action_move(self, step: int) -> None:
        self.following = False
        super().action_move(step)

    def on_key(self, event: events.Key) -> None:
        if event.key in ("up", "down", "pageup", "pagedown", "home", "end", "j", "k", "g"):
            self.following = False

    @on(OptionList.OptionSelected, "#calls")
    @on(OptionList.OptionSelected, "#endpoints")
    def _picked(self) -> None:
        self.following = False

    def on_unmount(self) -> None:
        self._stopping.set()  # never leave the browser behind
