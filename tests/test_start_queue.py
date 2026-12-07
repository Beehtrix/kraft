"""The start queue: queued items start, earliest first, as slots free."""

import asyncio
import dataclasses
import json
import os
from functools import partial
from pathlib import Path

import pytest
from support.api import (
    _blocked_after,
    _cancel_task,
    _force_node,
    _hold_storage,
    _in_state,
    _paused,
    _poll_events,
    _post_default,
    _set_status,
    _status_of,
    _take_lock,
)
from support.api import (
    _orchestrator_db as _db,
)
from support.api import (
    _queue_tick as _tick,
)
from support.harness import IN_PLACE, v1_named_chain
from support.pidfile import dead_pid, this_pid
from support.sessions import _adopted

from kraft import ids, start_queue, storage, store

DOORS = json.loads((Path(__file__).parent / "api" / "lifecycle_doors.json").read_text())


@pytest.fixture
def stopped(client, repo):
    """An item stopped at `implementation`. Made before `board` fills the only
    slot: an autostart create on a full board would be queued itself."""
    wid = _post_default(client, repo)
    _poll_events(client, wid, "gate_requested")
    _force_node(wid, "implementation", "needs_human")
    return wid


@pytest.fixture
def board(client, repo):
    """A one-slot board with that slot taken, and the app's own poller stopped
    so only the ticks a test makes move the queue. Yields the busy item's id."""
    client.portal.call(client.app.state.queue_task.cancel)
    busy = _post_default(client, repo)
    _poll_events(client, busy, "gate_requested")
    _set_status(busy, "active")
    client.app.state.policy = dataclasses.replace(client.app.state.policy, max_concurrent=1)
    return busy


def test_the_queue_starts_the_earliest_item_when_a_slot_frees(client, repo, board):
    first = _paused(client, repo, chain_template="default")
    second = _paused(client, repo, chain_template="default")
    for wid in (first, second):
        assert client.post(f"/api/work-items/{wid}/resume", json={}).json()["status"] == "queued"

    assert _tick(client) == []
    assert (_status_of(client, first), _status_of(client, second)) == ("queued", "queued")

    _set_status(board, "paused")
    assert _tick(client) == [first]
    assert _status_of(client, second) == "queued"
    _poll_events(client, first, "work_item_resumed")


def test_queued_request_kept_while_claimed(client, stopped, board, monkeypatch):
    """A pass while an update holds the moment starts nothing, and the saved
    request stays queued for the restarted server (a 503 raised inside the
    replay would have dropped it as refused)."""
    from kraft import when_free

    wid = stopped
    r = client.post(f"/api/work-items/{wid}/retry", json={"steer": "keep it"})
    assert r.json()["status"] == "queued"
    _set_status(board, "paused")
    monkeypatch.setattr(when_free, "_claimed", True)

    assert _tick(client) == []

    assert _status_of(client, wid) == "queued"
    with _db() as c:
        saved = json.loads(
            c.execute("SELECT queued_request FROM work_items WHERE id = ?", (wid,)).fetchone()[0]
        )
    assert saved["body"] == {"steer": "keep it"}

    monkeypatch.setattr(when_free, "_claimed", False)
    assert _tick(client) == [wid]


def test_a_start_makes_the_saved_request_again(client, stopped, board):
    """The verb, its body and the caller are what was asked, not defaults."""
    wid = stopped
    r = client.post(
        f"/api/work-items/{wid}/retry",
        json={"steer": "keep the header"},
        headers={"x-kraft-client": "mcp"},
    )
    assert r.json()["status"] == "queued"
    with _db() as c:
        saved = json.loads(
            c.execute("SELECT queued_request FROM work_items WHERE id = ?", (wid,)).fetchone()[0]
        )
    assert (saved["verb"], saved["body"], saved["headers"]) == (
        "retry",
        {"steer": "keep the header"},
        {"x-kraft-client": "mcp"},
    )

    _set_status(board, "paused")
    assert _tick(client) == [wid]

    _poll_events(client, wid, "work_item_retried")
    events = client.get(f"/api/work-items/{wid}/events").json()
    assert [e["payload"]["steer"] for e in events if e["type"] == "work_item_retried"] == [
        "keep the header"
    ]


def _node_gone(wid, monkeypatch):
    with _db() as c, c:
        c.execute("UPDATE work_items SET current_node_id = 'gone' WHERE id = ?", (wid,))


def _door_raises(wid, monkeypatch):
    from kraft.api.routes import lifecycle

    async def boom(*_):
        raise RuntimeError("boom")

    monkeypatch.setattr(lifecycle, "_retry", boom)


@pytest.mark.parametrize(
    ("breaks", "why", "detail"),
    [(_node_gone, "refused", "no current node"), (_door_raises, "failed", "RuntimeError: boom")],
    ids=["refused", "failed"],
)
def test_a_start_the_door_now_refuses_puts_the_item_back_and_says_why(
    client, repo, stopped, board, monkeypatch, breaks, why, detail
):
    """Refused or failed, the item is back where it came from with the reason
    in its timeline, and the steer it was asked with, and the pass goes on to
    the next queued item."""
    wid = stopped
    queued = client.post(f"/api/work-items/{wid}/retry", json={"steer": "keep it"})
    assert queued.json()["status"] == "queued"
    after = _paused(client, repo, chain_template="default")
    assert client.post(f"/api/work-items/{after}/resume", json={}).json()["status"] == "queued"
    breaks(wid, monkeypatch)

    _set_status(board, "paused")
    assert _tick(client) == [after]

    assert _status_of(client, wid) == "needs_human"
    last = client.get(f"/api/work-items/{wid}/events").json()[-1]
    assert last["type"] == "work_item_dequeued"
    assert last["payload"]["why"] == why
    assert detail in last["payload"]["detail"]
    assert last["payload"]["detail"].endswith(
        "; the queued retry was dropped, with its steer: keep it"
    )


@pytest.mark.parametrize(
    ("verb", "stop"),
    [
        ("resume", "resume claimed this item but could not start a walk"),
        ("start", "a queued start claimed this item but could not start a walk"),
    ],
    ids=["resume", "start"],
)
def test_a_start_that_fails_after_its_claim_reports_the_stop_it_left(
    client, repo, board, monkeypatch, verb, stop
):
    """The door's bracket stopped the item, saying which start it was. The
    event names that status, which an open board shows, not the one the item
    was queued from."""
    import sqlite3

    from kraft import store

    wid = _paused(client, repo, chain_template="default")
    with _db() as c, c:
        c.row_factory = sqlite3.Row
        assert store.queue_work_item(
            c, wid, verb=verb, body={}, headers={}, from_statuses=["paused"]
        )

    def boom(*_):
        raise RuntimeError("boom")

    monkeypatch.setattr(store, "take_steer", boom)  # resume reads it after its claim

    _set_status(board, "paused")
    assert _tick(client) == []

    assert _status_of(client, wid) == "needs_human"
    evts = client.get(f"/api/work-items/{wid}/events").json()
    assert (evts[-1]["type"], evts[-1]["payload"]["to"]) == ("work_item_dequeued", "needs_human")
    [stopped] = [e for e in evts if e["type"] == "work_item_needs_human"]
    assert stopped["payload"]["reason"].startswith(stop)


def test_an_autostart_filed_on_a_full_board_starts_when_a_slot_frees(client, repo, board):
    wid = _post_default(client, repo)
    assert _status_of(client, wid) == "queued"

    _set_status(board, "paused")
    assert _tick(client) == [wid]
    _poll_events(client, wid, "work_item_resumed")


def test_an_item_that_loses_the_slot_keeps_its_place(client, repo, board):
    """Taken by the scheduler, then the slot went to someone else: queued
    again, at the time it first joined."""
    first = _paused(client, repo, chain_template="default")
    second = _paused(client, repo, chain_template="default")
    for wid in (first, second):
        client.post(f"/api/work-items/{wid}/resume", json={})

    # The board is still full: the door's claim finds no slot.
    started = client.portal.call(partial(start_queue._start_one, client.app, first))

    assert started is False
    assert _status_of(client, first) == "queued"
    with _db() as c:
        order = [
            r[0]
            for r in c.execute(
                "SELECT id FROM work_items WHERE status = 'queued' "
                "ORDER BY json_extract(queued_request, '$.at'), id"
            )
        ]
    assert order == [first, second]


@pytest.mark.parametrize(
    ("claimed", "left"),
    [
        pytest.param(False, "queued", id="before the door's claim"),
        pytest.param(True, "active", id="after it: the restart resumes the item"),
    ],
)
def test_a_start_cancelled_by_a_shutdown_goes_back_in_the_queue_in_its_place(
    client, repo, board, monkeypatch, claimed, left
):
    """Kraft-1zhnj: the scheduler is cancelled inside the door. The request it
    took is not lost with it, and the cancellation still ends the scheduler."""
    from kraft.api.routes import lifecycle

    first = _paused(client, repo, chain_template="default")
    second = _paused(client, repo, chain_template="default")
    for wid in (first, second):
        client.post(f"/api/work-items/{wid}/resume", json={"steer": "go left"})

    async def shut_down(wid, *_):
        if claimed:
            _set_status(wid, "active")
        raise asyncio.CancelledError

    monkeypatch.setattr(lifecycle, "resume_work_item", shut_down)

    async def start():
        try:
            return await start_queue._start_one(client.app, first)
        except asyncio.CancelledError:
            return "cancelled"

    assert client.portal.call(start) == "cancelled"
    assert _status_of(client, first) == left
    with _db() as c:
        held = c.execute(
            "SELECT id, json_extract(queued_request, '$.body.steer') FROM work_items "
            "WHERE status = 'queued' ORDER BY json_extract(queued_request, '$.at'), id"
        ).fetchall()
    assert held == ([] if claimed else [(first, "go left")]) + [(second, "go left")]


async def test_a_start_put_back_by_a_shutdown_still_says_who_has_the_checkout(
    item_on, run_dirs, database
):
    from kraft import store

    chain = v1_named_chain(run_dirs.base / "t")
    await item_on(chain, wid="a", target=IN_PLACE)
    b = await item_on(chain, wid="b", target=IN_PLACE)
    await database.write(lambda c: store.pause_work_item(c, "b", []))
    saved = {"verb": "resume", "body": {}, "headers": {}, "from": "paused", "at": "2026-01-01"}

    await database.write(lambda c: start_queue._requeue(c, "b", saved))

    assert b.events("work_item_queued")[-1]["payload"]["held_by"] == "a"


def test_the_rebuilt_request_names_the_app_and_the_caller(client):
    request = start_queue._request(client.app, {"x-kraft-session-id": "s1"})
    assert request.app is client.app
    assert request.headers.get("x-kraft-session-id") == "s1"
    assert request.headers.get("x-kraft-client") is None


@pytest.fixture
def quiet(client):
    """The app's own poller stopped, so only a test's ticks move anything."""
    client.portal.call(client.app.state.queue_task.cancel)


def test_a_blocked_item_starts_once_what_it_comes_after_completes(client, repo, quiet):
    dep, wid = _blocked_after(client, repo)

    assert _tick(client) == []
    assert _status_of(client, wid) == "blocked"

    _set_status(dep, "completed")
    assert _tick(client) == [wid]
    _poll_events(client, wid, "work_item_resumed")
    types = [e["type"] for e in client.get(f"/api/work-items/{wid}/events").json()]
    assert types.index("work_item_unblocked") < types.index("work_item_resumed")


def test_an_escalation_waiting_behind_a_walk_starts_on_a_full_board(
    client, repo, stopped, board, monkeypatch
):
    """It runs beside the walk and takes no slot; the walk ahead of it still waits."""
    import sqlite3

    from kraft import store

    asked = []

    async def dispatch(*a, **kw):
        asked.append(kw["message"])
        return "done"

    monkeypatch.setattr("kraft.escalate.dispatch", dispatch)
    new = _paused(client, repo, chain_template="default")
    assert client.post(f"/api/work-items/{new}/resume", json={}).json()["status"] == "queued"
    with _db() as c, c:
        c.row_factory = sqlite3.Row
        assert store.queue_work_item(
            c,
            stopped,
            verb="escalate",
            body={"message": "look"},
            headers={},
            from_statuses=["needs_human"],
        )

    assert _tick(client) == [stopped]
    assert _status_of(client, new) == "queued"
    for _ in range(200):
        if asked:
            break
        client.portal.call(asyncio.sleep, 0.05)
    assert asked == ["look"]


def test_a_released_item_waits_in_the_queue_when_the_board_is_full(client, repo, board):
    dep, wid = _blocked_after(client, repo)
    _set_status(dep, "completed")

    assert _tick(client) == []

    assert _status_of(client, wid) == "queued"
    assert _status_of(client, board) == "active"


def test_a_blocked_item_is_put_back_when_what_it_comes_after_is_abandoned(client, repo, quiet):
    dep, wid = _blocked_after(client, repo)
    _set_status(dep, "abandoned")

    assert _tick(client) == []

    assert _status_of(client, wid) == "paused"
    last = client.get(f"/api/work-items/{wid}/events").json()[-1]
    assert (last["type"], last["payload"]["why"]) == ("work_item_dequeued", "dependency_abandoned")


def test_a_start_held_for_storage_keeps_its_place_and_lets_a_worktree_holder_past(
    client, repo, stopped, board
):
    new = _paused(client, repo, chain_template="default")
    for wid, verb in ((new, "resume"), (stopped, "retry")):
        assert client.post(f"/api/work-items/{wid}/{verb}", json={}).json()["status"] == "queued"
    _hold_storage(client)
    _set_status(board, "paused")

    assert _tick(client) == [stopped]
    assert _status_of(client, new) == "queued"


def test_starts_released_together_are_counted_as_each_one_starts(client, repo, board):
    """Space freed, three held starts released in one pass: each new worktree is
    counted before the next is asked, so only as many start as fit."""
    held = [_paused(client, repo, chain_template="default") for _ in range(3)]
    _hold_storage(client)
    for wid in held:
        assert client.post(f"/api/work-items/{wid}/resume", json={}).json()["status"] == "queued"
    st = client.app.state
    st.policy = dataclasses.replace(
        st.policy, max_concurrent=10, storage_limit_bytes=250, storage_quota_bytes=200
    )
    # Archiving freed it: 100 bytes left, one item of that size to go by.
    st.storage_usage = storage.Usage(
        "2026-01-01T00:00:00+00:00", 100, {"old": 100}, {"worktrees": 100}
    )
    _set_status(board, "paused")

    assert _tick(client) == held[:2]
    assert _status_of(client, held[2]) == "queued"


def test_removing_the_limit_releases_a_held_start(client, repo, board):
    new = _paused(client, repo, chain_template="default")
    _hold_storage(client)
    _set_status(board, "paused")
    assert client.post(f"/api/work-items/{new}/resume", json={}).json()["status"] == "queued"
    assert _tick(client) == []

    client.app.state.policy = dataclasses.replace(
        client.app.state.policy, storage_limit_bytes=None, storage_quota_bytes=None
    )

    assert _tick(client) == [new]


@pytest.mark.parametrize(
    ("lost", "left", "queued"),
    [
        ("checkout", [], True),
        ("shutdown", None, True),
        ("shutdown-after-its-session", "running", False),
    ],
    ids=["checkout", "shutdown", "shutdown-after-its-session"],
)
def test_a_spawned_replay_is_started_only_once_it_holds_its_session(
    client, repo, quiet, monkeypatch, lost, left, queued
):
    """An escalation's door returns before its session is written. Its
    checkout taken meanwhile, it is queued again in its place; the server
    shutting down meanwhile, it goes back in its place and no agent starts.
    Once its session is written it has started: a shutdown then asks for it
    no second time."""
    import sqlite3

    from kraft import executor, store

    working = _in_state(client, repo, DOORS["states"]["running"], in_place=True, title="A")
    wid = _in_state(client, repo, DOORS["states"]["failed"], in_place=True)
    later = _in_state(client, repo, DOORS["states"]["paused"], in_place=True)
    with _db() as c, c:
        c.row_factory = sqlite3.Row
        for item, verb, body, came in (
            (wid, "escalate", {"message": "look"}, "needs_human"),
            (later, "resume", {}, "paused"),
        ):
            assert store.queue_work_item(
                c, item, verb=verb, body=body, headers={}, from_statuses=[came], held_by=working
            )
        [at] = c.execute("SELECT queued_request FROM work_items WHERE id = ?", (wid,)).fetchone()
    _set_status(working, "paused")
    reached = asyncio.Event()

    async def before_the_session(row):
        if lost == "checkout":
            _set_status(working, "active")
            return
        if lost == "shutdown-after-its-session":
            store.replay_claimed()  # as `run_task` says once the session is written
        reached.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(executor, "restore_pins", before_the_session)

    async def tick():
        ticking = asyncio.ensure_future(start_queue.tick(client.app))
        if lost == "checkout":
            return await ticking
        await reached.wait()
        ticking.cancel()
        await asyncio.gather(ticking, return_exceptions=True)
        await asyncio.sleep(0)
        work = client.app.state.tasks.get(wid)
        return "running" if work is not None and not work.done() else work

    assert client.portal.call(tick) == left
    with _db() as c:
        held = c.execute(
            "SELECT id, queued_request FROM work_items WHERE status = 'queued' "
            "ORDER BY json_extract(queued_request, '$.at'), id"
        ).fetchall()
    assert [i for i, _ in held] == ([wid, later] if queued else [later])
    if queued:
        assert json.loads(held[0][1])["at"] == json.loads(at)["at"]


@pytest.mark.parametrize(
    ("verb", "body", "runs_on"),
    [
        ("escalate", {"message": "look"}, ("kraft.escalate", "_record_message")),
        ("self_retry", None, ("kraft.executor.retry", "retry")),
        ("escalate", {"message": "look"}, ("kraft.executor", "restore_pins")),
    ],
    ids=["escalate", "self_retry", "never-claims"],
)
def test_a_spawned_replay_counts_as_started_once_it_holds_its_claim(
    client, repo, quiet, monkeypatch, verb, body, runs_on
):
    """Its session written, or its claim made: started, while its work runs
    on. The queue does not wait out an agent's whole turn, nor, for one stuck
    before its session, longer than `_CLAIM_WAIT_S`."""
    import importlib
    import sqlite3

    from kraft import events, store

    working = _in_state(client, repo, DOORS["states"]["running"], in_place=True, title="A")
    wid = _in_state(client, repo, DOORS["states"]["failed"], in_place=True)
    with _db() as c, c:
        c.row_factory = sqlite3.Row
        if body is None:
            body = {"cursor": events.read_after(c, 0, wid)[-1]["seq"]}
            events.append(
                c,
                wid,
                "work_item_self_retry_requested",
                {"node_id": "implementation", "key": None, "gate_key": None, "steer": "s"},
            )
        assert store.queue_work_item(
            c, wid, verb=verb, body=body, headers={}, from_statuses=["needs_human"]
        )
    _set_status(working, "paused")

    async def runs_on_and_on(*a, **kw):
        await asyncio.Event().wait()

    monkeypatch.setattr(importlib.import_module(runs_on[0]), runs_on[1], runs_on_and_on)
    monkeypatch.setattr(start_queue, "_CLAIM_WAIT_S", 0.5)

    async def tick():
        return await asyncio.wait_for(start_queue.tick(client.app), 10)

    assert client.portal.call(tick) == [wid]


@pytest.mark.parametrize(
    ("state", "verb", "body", "started", "why"),
    [
        ("gate", "reply", {"gate": "spec_approval"}, True, None),
        ("failed", "follow_up", {}, False, "refused"),
        ("failed", "self_retry", {"cursor": 0}, False, "refused"),
    ],
    ids=["reply", "follow_up", "self_retry"],
)
def test_a_replay_beside_a_walk_already_running_is_not_waited_on(
    client, repo, quiet, state, verb, body, started, why
):
    """A reply's door spawns nothing beside a live auto-review (its threads
    wait for the next comment), and the queue does not wait out that walk.
    Kraft's own replays that cannot spawn are refused, not failed."""
    import sqlite3

    from kraft import store

    wid = _in_state(client, repo, DOORS["states"][state], in_place=True)
    with _db() as c, c:
        c.row_factory = sqlite3.Row
        assert store.queue_work_item(
            c, wid, verb=verb, body=body, headers={}, from_statuses=["needs_human"]
        )

    async def tick():
        client.app.state.tasks[wid] = asyncio.get_running_loop().create_future()
        return await asyncio.wait_for(start_queue.tick(client.app), 10)

    assert client.portal.call(tick) == ([wid] if started else [])
    dequeued = [
        e["payload"]["why"]
        for e in client.get(f"/api/work-items/{wid}/events").json()
        if e["type"] == "work_item_dequeued"
    ]
    assert dequeued == ([why] if why else [])


def _family(client, repo, *, children: tuple[str, ...], parent_status="waiting"):
    """A parent at a forked group and a child per status in `children`, written
    straight into the database: the transient states a real fork passes through."""
    import sqlite3
    from contextlib import closing

    from kraft import store

    parent = _paused(client, repo, chain_template="default")
    kids = [_paused(client, repo, chain_template="default") for _ in children]
    state = store.GroupState(group="slices", phase="forked", generation=1)
    with closing(sqlite3.connect(Path(os.environ["KRAFT_RUN_DIR"]) / "orchestrator.db")) as c, c:
        c.execute(
            "UPDATE work_items SET status = ?, stop_kind = 'slices', group_state = ? WHERE id = ?",
            (parent_status, state.to_json(), parent),
        )
        for key, (kid, status) in enumerate(zip(kids, children, strict=True), 1):
            c.execute(
                "UPDATE work_items SET parent_id = ?, slice_generation = 1, slice_key = ?, "
                "status = ? WHERE id = ?",
                (parent, key, status, kid),
            )
    return parent, kids


def _release(client) -> list[str]:
    from kraft.executor import slices

    return client.portal.call(partial(slices.release_ready_parents, client.app))


def test_a_ready_parent_waits_for_a_free_slot(client, repo, board):
    """Every child has ended, but every slot is busy: the parent stays waiting,
    holding no slot, and takes one only when one frees."""
    parent, _ = _family(client, repo, children=("completed", "abandoned"))

    assert _release(client) == []
    assert _status_of(client, parent) == "waiting"

    _set_status(board, "paused")
    assert _release(client) == [parent]
    assert _status_of(client, parent) != "waiting"


def test_a_parent_with_a_child_still_running_is_not_released(client, repo):
    parent, _ = _family(client, repo, children=("completed", "needs_human"))

    assert _release(client) == []
    assert _status_of(client, parent) == "waiting"


@pytest.mark.parametrize(
    ("cap", "siblings", "held"),
    [
        pytest.param(1, ("active", "queued"), True, id="cap-reached"),
        pytest.param(2, ("active", "queued"), False, id="cap-not-reached"),
        pytest.param(None, ("active", "queued"), False, id="no-cap"),
        pytest.param(1, ("needs_human", "queued"), False, id="a-stopped-sibling-runs-nothing"),
    ],
)
def test_max_concurrent_slices_holds_back_a_childs_start(client, repo, cap, siblings, held):
    _, kids = _family(client, repo, children=siblings)
    client.app.state.policy = dataclasses.replace(
        client.app.state.policy, max_concurrent_slices=cap
    )

    assert (
        client.portal.call(lambda: start_queue._held_by_siblings(client.app.state, kids[1])) is held
    )


@pytest.mark.parametrize(
    ("taker", "claimed", "released"),
    [(dead_pid, False, True), (this_pid, False, False), (dead_pid, True, False)],
    ids=["dead", "live", "claimed"],
)
def test_tick_releases_a_takeover_whose_cli_is_gone(
    client, repo, quiet, monkeypatch, taker, claimed, released
):
    """A lock whose CLI was killed is released by the tick, once, and says so;
    a running CLI's lock stays, and nothing is swept while an update holds."""
    from kraft import when_free

    wid = _in_state(client, repo, DOORS["states"]["failed_agent"])
    with _db() as c, c:
        _take_lock(c, wid, taker())
    monkeypatch.setattr(when_free, "_claimed", claimed)

    _tick(client)
    _tick(client)

    with _db() as c:
        held = c.execute("SELECT takeover_pid FROM work_items WHERE id = ?", (wid,)).fetchone()[0]
    ended = [
        e
        for e in client.get(f"/api/work-items/{wid}/events").json()
        if e["type"] == "takeover_ended"
    ]
    assert (held is None, len(ended)) == (released, int(released))


def test_a_takeover_sweep_that_fails_leaves_the_next_one_and_the_queue_going(
    client, repo, quiet, monkeypatch
):
    from kraft import takeover

    bad, good = (_in_state(client, repo, DOORS["states"]["failed_agent"]) for _ in "ab")
    with _db() as c, c:
        for wid in (bad, good):
            _take_lock(c, wid, dead_pid())
    real = takeover.held

    async def held(db, run_dirs, wid):
        if wid == bad:
            raise RuntimeError("boom")
        return await real(db, run_dirs, wid)

    monkeypatch.setattr(takeover, "held", held)

    assert _tick(client) == []

    with _db() as c:
        lock = "SELECT takeover_pid FROM work_items WHERE id = ?"
        assert [c.execute(lock, (w,)).fetchone()[0] is None for w in (bad, good)] == [False, True]


@pytest.mark.parametrize(
    "verb",
    ["retry", "resume", "continue", "start", "self_retry", "escalate", "follow_up", "reply"],
)
def test_a_queued_start_waits_while_a_stopped_session_of_its_item_leaves(
    client, repo, quiet, monkeypatch, verb
):
    """A replay (a walk, a retry, a reply agent) starts work in the worktree a stopped adopted
    session is still sweeping: the item keeps its place until that task has finished."""
    import sqlite3

    wid = _in_state(client, repo, DOORS["states"]["failed"])
    with _db() as c, c:
        c.row_factory = sqlite3.Row
        assert store.queue_work_item(
            c, wid, verb=verb, body={}, headers={}, from_statuses=["needs_human"], held_by=None
        )
    started = []

    async def replay(w, saved, request):
        started.append(saved["verb"])

    monkeypatch.setattr(start_queue, "_replay", replay)
    client.portal.call(lambda: _adopted(client.app, wid))
    try:
        assert _tick(client) == [] and started == []
        assert _status_of(client, wid) == "queued"
    finally:
        client.portal.call(_cancel_task, client.app, ids.qualified(wid, "x1"))
    assert _tick(client) == [wid] and started == [verb]
