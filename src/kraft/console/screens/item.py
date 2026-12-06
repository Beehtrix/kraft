"""The Item (spec §7.2): one work item's header, its stop banner, where it
stands on its chain, and its tabs. A pane of the frame's switcher, not a
pushed screen, so the prompt and the top line stay; Esc goes back."""

from __future__ import annotations

import asyncio
import os
import time
from functools import partial
from itertools import zip_longest
from typing import ClassVar

from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical
from textual.content import Content
from textual.widgets import ContentSwitcher, RichLog, Static

from kraft import answers, client, logs, render
from kraft.console import acts, words
from kraft.console.dialogs import Reject, reject_asks
from kraft.console.pulse import Working, spins
from kraft.console.screens import View
from kraft.console.screens.board import bar_of, chain_line, place_tone
from kraft.console.screens.item_chain import ChainPane, ChainTab
from kraft.console.screens.item_menu import MenuActions
from kraft.console.words import status_words, usd

#: The Item's tabs, in `[` and `]` order, with their names.
TABS = (
    ("overview", "Overview"),
    ("chain", "Chain"),
    ("activity", "Activity"),
    ("log", "Log"),
    ("diff", "Diff"),
)
#: How many events the Activity reads at a time, newest first.
PAGE = 50
#: A `before_seq` past every event: SQLite's largest integer.
NEWEST = 2**63 - 1
#: What the view says once its item is gone (spec §7.2).
GONE = "This item no longer exists. Esc goes back."
#: A diff line's colour by how it starts, the first match winning: git's file
#: headers muted, so the change outweighs them; the web's add and delete
#: colours; the hunk colour.
DIFF_STYLE = (
    ("+++", "kraft-muted"),
    ("---", "kraft-muted"),
    ("diff --git", "kraft-muted"),
    ("index ", "kraft-muted"),
    ("+", "success"),
    ("-", "error"),
    ("@@", "kraft-info"),
)
#: Diff lines one draw writes before it lets the loop run: a full-size diff
#: (~40k lines) written at once holds every key for over a second.
DIFF_PART = 500
#: How long the node an approve moved the item to stays lit.
LIT_S = 1.5
#: A failed item's Overview, after its keys: where to read what happened.
LOG_POINTER = "The Log tab holds the session it failed in."


def redraw_key(row: dict) -> tuple:
    """What a changed row must differ in for the item to read again."""
    return (row.get("updated_at"), tuple(row.get("actions") or ()), row.get("display_status"))


class Item(ChainTab, MenuActions, View):
    label = "Item"
    BINDINGS: ClassVar[list[BindingType]] = [
        # Long content scrolls by keys: the view keeps the focus (spec §6).
        Binding("down,j", "scroll('down')", "down", show=False),
        Binding("up,k", "scroll('up')", "up", show=False),
        Binding("pagedown", "scroll('page_down')", "page down", show=False),
        Binding("pageup", "scroll('page_up')", "page up", show=False),
        Binding("home", "scroll('home')", "top", show=False),
        Binding("end", "scroll('end')", "end", show=False),
        Binding(
            "left_curly_bracket,shift+left_square_bracket",
            "diff_file(-1)",
            "previous file",
            show=False,
            key_display="{",
        ),
        Binding(
            "right_curly_bracket,shift+right_square_bracket",
            "diff_file(1)",
            "next file",
            show=False,
            key_display="}",
        ),
        # Arrows and Tab are what people try first; the brackets stay. One
        # footer entry (←'s); →'s blank key_display keeps `?` from listing it twice.
        # ← closes an open node and switches tabs otherwise: two bindings, so
        # the footer and `?` name the one that acts.
        Binding("left", "left", "tabs", key_display="←→"),
        Binding("left", "close_node", "close", show=False),
        Binding("right", "tab(1)", "tabs", show=False, key_display=" "),
        Binding("left_square_bracket", "tab(-1)", "tabs", show=False),
        Binding("right_square_bracket", "tab(1)", "tabs", show=False),
        Binding("shift+tab", "tab(-1)", "tabs", show=False),
        Binding("tab", "tab(1)", "tabs", show=False),
        Binding("a", "approve", "approve"),
        Binding("r", "reject", "reject"),
        *acts.P_KEYS,
        Binding("t", "retry", "retry"),
        Binding("s", "session", "session"),
        # On the Chain tab: a node opens, then a session's log opens.
        Binding("enter", "open", "open"),
        Binding("escape", "close_node", "close"),
        Binding("m", "menu", "menu"),
    ]

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.work_item_id: str | None = None
        #: The detail read (`get_work_item(full=True)`); None until it answers.
        self.item: dict | None = None
        self.tab = TABS[0][0]
        self.crumb = "Board"
        #: The gate whose document the Overview shows, and that document's
        #: digest and the head the item showed with it: approve sends the
        #: digest of what was read (spec §7.2), and at the final review the head.
        self.read_gate: str | None = None
        self.digest: str | None = None
        self.head: str | None = None
        #: `(updated_at, actions)` of the last read: a live event that leaves
        #: them alone reads nothing.
        self._key: tuple | None = None
        #: The diff payload last drawn in full: read again unchanged, it is kept as drawn.
        self._diff_drawn: dict | None = None
        #: The item answered 404: nothing is read until `open` shows another.
        self._dead = False
        #: What the Overview draws, kept for when its pane is shown.
        self._lines: list[str | Text] = []
        #: The Activity's events, newest first, and whether older ones remain.
        self.events: list[dict] = []
        self.more = False
        #: The session the Log shows; None picks as `kraft view logs -f` does.
        self.session_id: str | None = None
        #: `(id, gate)` just approved, until a read shows the item past it.
        self._approved: tuple[str, str] | None = None
        #: The chain's new place drawn lit, for `LIT_S` after that read.
        self._lit = False
        self._init_chain()

    def compose(self) -> ComposeResult:
        with Vertical(id="item-head"):
            with Horizontal(id="item-top"):
                yield Static(id="item-title")
                yield Static(id="item-where")
            with Horizontal(id="item-state"):
                yield Static(id="item-status")
                yield Static(id="item-spent")
            yield Working(id="item-work")
            yield Static(id="item-banner")
            yield Static(id="item-chain")
            yield Static(id="item-tabs")
        with ContentSwitcher(initial=self.tab, id="item-panes"):
            # Focus stays with the view, which scrolls these by its keys.
            overview = RichLog(id="overview", wrap=True, min_width=1)
            overview.can_focus = False
            yield overview
            chain_pane = ChainPane(id="chain", wrap=True, min_width=1)
            chain_pane.can_focus = False
            yield chain_pane
            activity = RichLog(id="activity", wrap=True, min_width=1)
            activity.can_focus = False
            yield activity
            log = RichLog(id="log", wrap=True, min_width=1, max_lines=2000)
            log.can_focus = False
            yield log
            diff = RichLog(id="diff", wrap=True, min_width=1)
            diff.can_focus = False
            yield diff
        yield Static(Content(GONE), id="item-gone")

    def on_mount(self) -> None:
        self.query_one("#item-gone").display = False
        # The tabs' keys, on the panel's edge beside them.
        self._sync_edge()
        self.app.pulse.add(self._chain_beat)

    def open(self, work_item_id: str) -> None:
        """Show `work_item_id`, on the Overview, read afresh."""
        # The read still answering for the item shown before must not draw it.
        for group in ("read", "tab", "older", "log"):
            self.workers.cancel_group(self, group)
        self.work_item_id, self.item, self._key = work_item_id, None, None
        self._dead, self._approved = False, None
        # Where it was opened from: the top view showing, never a guess.
        from kraft.console.screens import VIEWS  # defined after this module loads

        self.crumb = VIEWS[self.app._last_top].label
        self.read_gate = self.digest = self.head = None
        self.events, self.more = [], False
        self._lines = []
        self.session_id = None
        self._reset_chain()
        self._sync_edge()
        self._diff_drawn = None
        self.query_one("#item-gone").display = False
        self.query_one("#item-title", Static).update(Content(f"{self.crumb} › {work_item_id[:8]}"))
        for part in ("#item-where", "#item-status", "#item-spent", "#item-chain"):
            self.query_one(part, Static).update("")
        self.query_one("#item-banner").display = False
        self.query_one("#item-work", Working).show_item(None)
        for pane in self.query("#item-panes > RichLog").results(RichLog):
            pane.clear()
        self.show_tab(TABS[0][0])
        # After the next refresh: a pane just shown has no width until it is
        # laid out, and a RichLog wraps what it is given then at one cell.
        self.call_after_refresh(self._read)

    def show_tab(self, tab: str) -> None:
        """Switch to `tab`, reading what it shows afresh."""
        self.tab = tab
        self.query_one("#item-panes", ContentSwitcher).current = tab
        self._draw_tabs()
        self._sync_edge()
        self.refresh_bindings()
        # An older page asked for before the tab was left must not land on the
        # list this visit rereads: its boundary is gone.
        self.workers.cancel_group(self, "older")
        if tab == "diff":  # a visit always draws afresh
            self._diff_drawn = None
        if self.work_item_id is not None and not self._dead:
            work = {
                "chain": (self._chain_first, "tab"),
                "activity": (self._activity_first, "tab"),
                "diff": (self._diff, "tab"),
                "log": (self._follow, "log"),
            }.get(tab)
            if work:
                self.call_after_refresh(self._start, tab, *work)
            else:  # a pane written while hidden wraps at one cell: draw it shown
                self.call_after_refresh(self._write_overview)
        if tab != "log" or self._dead:  # a log nobody sees is not followed
            self.workers.cancel_group(self, "log")

    def _now(self) -> float:
        return time.time()

    def _shown(self, tab: str) -> bool:
        """Whether `tab`'s pane is on screen: a RichLog written while it is not
        has no width and wraps what it is given at one cell (ruling 15)."""
        return self.display and self.tab == tab

    def _start(self, tab: str, work, group: str) -> None:
        # After the refresh, a key or a view change may have moved on.
        if self._shown(tab) and not self._dead:
            self.run_worker(work, group=group, exclusive=True)

    def on_show(self) -> None:
        # Hidden (another view, or a terminal too small), the panes were not
        # drawn and the Log was let go: draw and follow again.
        if self.work_item_id is not None and not self._dead:
            self.show_tab(self.tab)

    def on_hide(self) -> None:
        self.workers.cancel_group(self, "log")

    def _read(self) -> None:
        # Exclusive: a read still answering for an older state is dropped.
        self.run_worker(self._read_now, group="read", exclusive=True)

    def rows_changed(self, rows: list[dict], events: list[dict]) -> None:
        # A hidden Item still hears every event: it reads nothing then.
        if not self.display or self.work_item_id is None or self._dead:
            return
        if self.tab in ("activity", "chain"):
            mine = [e for e in events if e.get("work_item_id") == self.work_item_id]
            # A reread (no events) or a line of this item's: read what is newer.
            if mine or not events:
                newer = self._activity_newer if self.tab == "activity" else self._chain_newer
                self.run_worker(newer, group="tab", exclusive=True)
        row = next((r for r in rows if r["id"] == self.work_item_id), None)
        key = redraw_key(row) if row else None
        if events and key == self._key:
            return
        self._read()
        if self.tab == "diff":  # a commit landed, or the worktree went
            self.run_worker(self._diff, group="tab", exclusive=True)

    async def _read_now(self) -> None:
        try:
            item = await client.get_work_item(self.work_item_id, full=True)
        except client.ClientError as exc:
            if exc.kind == client.Failure.NOT_FOUND:
                self._gone()
            else:
                self.app.notify_refusal(exc)
            return
        if item.get("id") != self.work_item_id:  # an answer for another item
            return
        self.item = item
        self._key = redraw_key(item)
        if self._approved and self._approved != (item["id"], item.get("pending_gate")):
            self._approved = None
            self._light()
        self._draw_head(item)
        try:
            await self._overview(item)
        except client.ClientError as exc:
            # One copy of the error, not one per failed read.
            self._lines = [client.reason_of(str(exc))]
            self._write_overview()
        self._write_chain()
        self.refresh_bindings()
        # A Log opened before this read had no session to pick; now it has.
        if self._shown("log") and self.session_id is None and not self._dead:
            self.run_worker(self._follow, group="log", exclusive=True)

    def _gone(self) -> None:
        """Archived or abandoned while open (spec §7.2): say so; nothing acts."""
        # Further events read nothing for an item that is not there.
        self.item, self._dead = None, True
        for group in ("tab", "older", "log"):
            self.workers.cancel_group(self, group)
        self.query_one("#item-gone").display = True
        self.query_one("#item-panes").display = False
        self.refresh_bindings()

    def _draw_head(self, item: dict) -> None:
        self.query_one("#item-panes").display = True
        title = " ".join((item.get("title") or "").split())
        self.query_one("#item-title", Static).update(
            Content.assemble((f"{self.crumb} › ", "$kraft-muted"), f"{item['id'][:8]}  ", title)
        )
        repo = os.path.basename((item.get("repo") or "").rstrip("/"))
        self.query_one("#item-where", Static).update(
            Content.styled(f"{repo} · {words.chain_of(item)}", "$kraft-muted")
        )
        now = time.time()
        colour = bar_of(item)
        # A running item's working line says where it is, with its time and spend.
        where = "" if spins(item) else f" · {words.reason_tail(item, now)}"
        self.query_one("#item-status", Static).update(
            Content.assemble(("● ", colour), (status_words(item), colour), (where, "$kraft-muted"))
        )
        cap = item.get("budget_cap") or {}
        money = ""
        if cap.get("spent_usd") is not None:
            of = f" of {usd(cap['cap_usd'])}" if cap.get("cap_usd") is not None else ""
            money = f"{usd(cap['spent_usd'])}{of} · "
        age = words.ago(item.get("updated_at"), now).removesuffix(" ago")
        self.query_one("#item-spent", Static).update(Content.styled(money + age, "$kraft-muted"))
        self.query_one("#item-work", Working).show_item(item)
        said = words.banner_line(item)
        banner = self.query_one("#item-banner", Static)
        banner.display = said is not None
        if said is not None:
            tone = "$error" if item.get("display_status") == "failed" else "$warning"
            banner.update(Content.assemble(("▌ ", tone), said))
        self._draw_chain()

    def _draw_chain(self) -> None:
        # The frame's width: this view fills it, and may not be laid out yet.
        if self.item is not None:
            marks = words.chain_marks(self.item)
            chain = self.query_one("#item-chain")
            # Inside the header's panel: its own width once laid out.
            width = chain.content_region.width or self.app.size.width - 4
            line = chain_line(marks, width, lit=self._lit, tone=place_tone(self.item))
            self.query_one("#item-chain", Static).update(line)

    def _light(self) -> None:
        """Deciding (D2): the node an approve moved the item to, in the accent
        for a moment; one highlight, drawn with the read that shows it."""
        self._lit = True
        self.query_one("#item-chain").add_class("-lit")
        self.set_timer(LIT_S, self._unlight)

    def _unlight(self) -> None:
        self._lit = False
        self.query_one("#item-chain").remove_class("-lit")
        self._draw_chain()

    def on_resize(self) -> None:
        self._draw_chain()

    def _draw_tabs(self) -> None:
        parts: list[str | tuple[str, str]] = []
        for key, name in TABS:
            # The tab shown is a pill in the accent, as the top line's view is.
            pill = "bold $background on $kraft-accent" if key == self.tab else "$kraft-muted"
            parts += [(f" {name} ", pill), " "]
        self.query_one("#item-tabs", Static).update(Content.assemble(*parts))

    async def _overview(self, item: dict) -> None:
        """With a gate pending, its document, whole and scrollable, and why
        approve waits; else where the item stands. Then every node."""
        # Nothing is read until the document answers: approve stays shut for
        # the length of the reads, and never offers the last version's digest.
        self.read_gate = self.digest = self.head = None
        self.refresh_bindings()
        lines: list[str | Text] = []
        stop = item.get("stop") or {}
        gate = item.get("pending_gate")
        muted = self.app.theme_variables["kraft-muted"]
        if item.get("display_status") == "needs_you" and stop.get("kind") == "gate" and gate:
            doors = item.get("actions") or []
            if "approve" not in doors and (waits := await acts.approve_waits(item["id"])):
                lines.append(Text(waits, style=self.app.theme_variables["warning"]))
            try:
                document = await client.artifact(item["id"])
            except client.ClientError as exc:
                if exc.kind != client.Failure.NOT_FOUND:
                    raise
                document = None
            if document is None:
                lines.append(Text("This gate has no document.", style=muted))
                self.digest = None
            else:
                lines += (document.get("content") or "").splitlines()
                if warning := render.artifact_truncated(document):
                    lines += ["", Text(warning, style=self.app.theme_variables["warning"])]
                self.digest = document.get("digest")
            # From the item rendered, not the document: the route that carries
            # the document 404s with none, and the final review is still decided.
            self.head = item.get("review_head")
            self.read_gate = gate
        else:
            lines += self._stopped(item)
        self._lines = lines
        self._write_overview()

    def _stopped(self, item: dict) -> list[str]:
        """Where an item with no gate pending stands, and the way on: an
        agent's question whole, the keys that move it on (`acts.way_on`, the
        peek's own sentences), and for a failed one where its session is. A
        stop's reason is the banner's and the status line's, not repeated here."""
        banner = words.banner_of(item)
        # No banner: the header's status line already says where it stands.
        asks = banner is not None and banner["kind"] == "question"
        said = ["The agent asks:", banner["text"]] if banner and asks else []
        way = acts.way_on(item)
        if item.get("display_status") == "failed" and item.get("worker_sessions"):
            way.append(LOG_POINTER)
        return said + ([""] if said and way else []) + way

    def _write_overview(self) -> None:
        """Draw the Overview's lines, once its pane is on screen: kept until
        then, and drawn again when the tab or the view is shown."""
        if not self._shown("overview"):
            return
        log = self.query_one("#overview", RichLog)
        scrolled = log.scroll_y
        log.clear()
        for line in self._lines:
            # From the top: a document opens at its start, not its end.
            log.write(line, scroll_end=False)
        # A live read redraws it: the reader stays where they were.
        log.scroll_to(y=scrolled, animate=False, immediate=True)

    async def _activity_first(self) -> None:
        """The newest page of the item's events (spec §7.2)."""
        page = await self._events(limit=PAGE, before_seq=NEWEST)
        if page is not None:
            self.events, self.more = page[::-1], len(page) == PAGE
            self._draw_activity()

    async def _activity_older(self) -> None:
        """The page before the oldest shown: End at the bottom asks for it."""
        if not self.events:
            return
        since = self.events[-1]["seq"]
        page = await self._events(limit=PAGE, before_seq=since)
        # The first page may have been reread meanwhile: its boundary moved.
        if page is not None and self.events and self.events[-1]["seq"] == since:
            self.events += page[::-1]
            self.more = len(page) == PAGE
            self._draw_activity()
            self.query_one("#activity", RichLog).scroll_end(animate=False)

    async def _activity_newer(self) -> None:
        if not self.events:
            await self._activity_first()
            return
        page = await self._events(after_seq=self.events[0]["seq"])
        if page:
            self.events = page[::-1] + self.events
            self._draw_activity()

    async def _events(self, **since) -> list[dict] | None:
        asked = self.work_item_id
        try:
            page = await client.events(asked, **since)
            # An answer for an item no longer open is dropped.
            return page if asked == self.work_item_id else None
        except client.ClientError as exc:
            if exc.kind == client.Failure.NOT_FOUND:
                self._gone()
            else:
                self.app.notify_refusal(exc)
            return None

    def _draw_activity(self) -> None:
        """One line an event, newest first, as the web's Activity words them;
        the quiet set (bookkeeping) left out."""
        if not self._shown("activity"):  # drawn again by the next visit
            return
        log = self.query_one("#activity", RichLog)
        scrolled = log.scroll_y
        muted = self.app.theme_variables["kraft-muted"]
        now = time.time()
        nodes = ((self.item or {}).get("chain_definition") or {}).get("nodes")
        log.clear()
        # Newest first: the event before one in time is the next one down.
        for event, before in zip_longest(self.events, self.events[1:]):
            if (line := words.event_line(event, nodes, before)) is not None:
                age = words.event_age(event.get("created_at"), now).rjust(7)
                log.write(Text.assemble((age, muted), "  ", line), scroll_end=False)
        if self.more:
            log.write(Text("End loads earlier events.", style=muted), scroll_end=False)
        log.scroll_to(y=scrolled, animate=False, immediate=True)

    async def _diff(self) -> None:
        """Spec §7.2: what has landed on the branch first, under its head, then
        uncommitted work, then the trailer every diff view ends with (4.3), in
        the web's add and delete colours. A gone worktree is the server's own
        words."""
        log = self.query_one("#diff", RichLog)
        try:
            payload = await client.diff(self.work_item_id)
        except client.ClientError as exc:
            if self._shown("diff"):
                self._diff_drawn = None
                log.clear()
                log.write(client.reason_of(str(exc)))
            return
        if payload == self._diff_drawn and self._shown("diff"):
            return  # a row change that left the diff as it was: no clear, scroll kept
        colour = self.app.theme_variables
        muted, warn = colour["kraft-muted"], colour["warning"]
        lines: list[Text] = []
        if payload.get("base_ref") is None:
            lines.append(Text(render.NO_BASELINE, style=muted))
        else:
            landed = (payload.get("landed") or {}).get("diff") or ""
            if landed:
                lines.append(Text(render.landed_head(payload), style=muted))
                lines += [self._diff_line(line) for line in landed.splitlines()]
                lines += [Text(""), Text(render.UNCOMMITTED_HEAD, style=muted)]
            body = [self._diff_line(line) for line in (payload.get("diff") or "").splitlines()]
            empty = render.NOTHING_UNCOMMITTED if landed else render.NO_CHANGES
            lines += body or [Text(empty, style=muted)]
        how = {"": "", "dim": muted, "warn": warn}
        lines += [Text(line, style=how[kind]) for line, kind in render.diff_trailer(payload)]
        if not self._shown("diff"):  # drawn again by the next visit
            return
        scrolled = log.scroll_y
        self._diff_drawn = None
        log.clear()
        for start in range(0, len(lines), DIFF_PART):
            if start:
                await asyncio.sleep(0)
                if not self._shown("diff"):  # left mid-draw: the next visit draws it again
                    return
            for line in lines[start : start + DIFF_PART]:
                log.write(line, scroll_end=False)
            log.scroll_to(y=scrolled, animate=False, immediate=True)
        self._diff_drawn = payload

    def _diff_line(self, line: str) -> Text:
        style = next((style for start, style in DIFF_STYLE if line.startswith(start)), "")
        return Text(line, style=self.app.theme_variables.get(style, style))

    def _sessions(self) -> list[dict]:
        """The item's sessions, newest first."""
        return list(reversed((self.item or {}).get("worker_sessions") or []))

    async def _follow(self) -> None:
        """The Log (spec §7.2): the session picked, else the newest, followed
        to its end; while the reader is scrolled up, writes leave them there."""
        log = self.query_one("#log", RichLog)
        log.clear()
        sessions = self._sessions()
        session = next((s for s in sessions if s["id"] == self.session_id), None)
        passed_over = None
        if session is None and self.item is not None:
            session, passed_over = logs.pick_session(self.item, follow=True)
        muted = self.app.theme_variables["kraft-muted"]
        if session is None:
            log.write(Text("No session has run yet.", style=muted))
            return
        self.session_id = session["id"]
        k = next(n for n, s in enumerate(sessions, 1) if s["id"] == session["id"])
        head = f"{session['hook_point']} · {session['status']} · session {k} of {len(sessions)}"
        heads = [Text(head, style=f"bold {muted}")]
        heads += [Text(passed_over, style=muted)] if passed_over else []
        for line in [*heads, Text("waiting for output", style=muted)]:
            log.write(line)
        fresh = True
        try:
            async for entry in client.stream_log(self.work_item_id, session["id"]):
                if fresh:  # the placeholder goes once output comes
                    log.clear()
                    for line in heads:
                        log.write(line)
                    fresh = False
                # As `kraft view logs` reads a line: its summary, else its text.
                text = str(entry.get("summary") or entry.get("text") or "")
                log.write(text, scroll_end=log.is_vertical_scroll_end)
        except client.ClientError as exc:
            log.write(client.reason_of(str(exc)))
            return
        log.write(Text("session ended", style=muted), scroll_end=log.is_vertical_scroll_end)

    def action_session(self) -> None:
        """`s` on the Log: the next older session, round to the newest."""
        ids = [s["id"] for s in self._sessions()]
        at = ids.index(self.session_id) if self.session_id in ids else -1
        self.session_id = ids[(at + 1) % len(ids)]
        self.run_worker(self._follow, group="log", exclusive=True)

    def _pane(self) -> RichLog:
        return self.query_one(f"#{self.tab}", RichLog)

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action == "approve":
            # Elsewhere it shows the Overview; there, only once the document
            # it approves has been read (its digest).
            item = self.item
            return acts.opens(action, item) and (
                self.tab != "overview" or self.read_gate == item.get("pending_gate")
            )
        if action in acts.DOORS:
            return acts.opens(action, self.item, parameters)
        if action == "menu":
            return bool(self._menu_entries())
        if action == "session":
            return self.tab == "log" and len(self._sessions()) > 1
        if action == "diff_file":
            return self.tab == "diff" and not self._dead
        if (chain_says := self.check_chain_action(action)) is not None:
            return chain_says
        return True

    def back(self) -> bool:
        """`q` on the Chain tab closes an open node before it leaves the item."""
        if self.tab == "chain" and self.chain_open:
            self._close_node()
            return True
        return False

    def action_scroll(self, how: str) -> None:
        if self.tab == "chain" and how in ("up", "down", "home", "end"):
            self._move_cursor(how)
            return
        if how == "end" and self.tab == "activity" and self.more:
            # Its own group: a live line arriving meanwhile must not cancel it.
            self.run_worker(self._activity_older, group="older", exclusive=True)
        getattr(self._pane(), f"scroll_{how}")(animate=False)

    def action_diff_file(self, step: int) -> None:
        """`{` and `}` on the Diff: the previous or next file's drawn header."""
        log = self.query_one("#diff", RichLog)
        # RichLog wraps long lines: payload line numbers are not scroll rows.
        rows = [n for n, line in enumerate(log.lines) if line.text.startswith("diff --git ")]
        if step < 0:
            rows.reverse()
        target = next((row for row in rows if (row - log.scroll_y) * step > 0), None)
        if target is not None:
            log.scroll_to(y=target, animate=False, immediate=True)

    def on_click(self, event: events.Click) -> None:
        """A click on a tab's name opens it."""
        if event.widget is None or event.widget.id != "item-tabs":
            return
        start = 0
        for key, name in TABS:
            start += len(name) + 3  # " Name " and the space after it
            if event.x < start:
                self.show_tab(key)
                return

    def action_tab(self, step: int) -> None:
        keys = [key for key, _ in TABS]
        self.show_tab(keys[(keys.index(self.tab) + step) % len(keys)])

    def action_approve(self) -> None:
        """Spec §6: from another tab, `a` shows the Overview first."""
        if self.tab != "overview":
            self.show_tab("overview")
        elif item := self.item:
            digest, head = self.digest, self.head
            # Shut until the next read answers: a second `a` would approve twice.
            self.read_gate = self.digest = self.head = None
            self.refresh_bindings()
            self.run_worker(partial(self._approve, item, digest, head), group="act")

    async def _approve(self, item: dict, digest: str | None, head: str | None) -> None:
        gate = item["pending_gate"]
        if await acts.act(
            self.app,
            client.approve_gate(gate, item["id"], digest, head),
            answers.item_action(f"approved {gate} on {{id}}"),
            decided=True,
        ):
            # The read that shows the item past this gate lights where it went.
            self._approved = (item["id"], gate)

    def action_reject(self) -> None:
        if item := self.item:
            self.run_worker(
                partial(acts.reject, self.app, item, self._reject_dialog(item)), group="act"
            )

    def _reject_dialog(self, item: dict) -> Reject | None:
        """The note with where the work goes back to: the exec nodes before
        the gate, its fix target chosen. None (the plain note, the server's
        own target) when the target is not one of them."""
        nodes = (item.get("chain_definition") or {}).get("nodes") or []
        gate = item.get("pending_gate")
        at = next((k for k, node in enumerate(nodes) if node.get("id") == gate), 0)
        before = [node["id"] for node in nodes[:at] if node.get("kind") != "gate"]
        to = (item.get("fix_target") or {}).get("node")
        if to not in before:
            return None
        return Reject(
            f"Request changes: {words.gate_name(nodes, gate or '')} · {item['id'][:8]}",
            [reject_asks(to)],
            nodes=before,
            to=to,
        )

    def action_pause_or_resume(self, _word: str = "") -> None:
        if item := self.item:
            self.run_worker(partial(acts.pause_or_resume, self.app, item), group="act")

    def action_retry(self) -> None:
        if item := self.item:
            self.run_worker(partial(acts.retry, self.app, item), group="act")
