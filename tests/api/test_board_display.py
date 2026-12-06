import itertools
import json
from pathlib import Path

import pytest
from support.api import _in_state, _orchestrator_db, _take_lock
from support.pidfile import dead_pid, this_pid

from kraft.api.routes.board import display_status
from kraft.vocab import FAILURE_KINDS, DisplayStatus, StopKind, WorkItemStatus

S = WorkItemStatus
DOORS = json.loads((Path(__file__).parent / "lifecycle_doors.json").read_text())


def row(status, archived=False):
    return {"archived_at": "t" if archived else None, "status": status.value}


# Hard-coded on purpose: reading TRAITS here would test the table against itself.
BADGE = {
    S.ACTIVE: DisplayStatus.RUNNING,
    S.WAITING: DisplayStatus.WAITING,
    S.RATE_LIMITED: DisplayStatus.WAITING,
    S.QUEUED: DisplayStatus.QUEUED,
    S.BLOCKED: DisplayStatus.BLOCKED,
    S.PAUSED: DisplayStatus.PAUSED,
    S.COMPLETED: DisplayStatus.DONE,
    S.ABANDONED: DisplayStatus.CANCELLED,
}


@pytest.mark.parametrize("status", list(BADGE), ids=lambda s: s.value)
def test_a_status_other_than_needs_human_shows_its_badge(status):
    assert display_status(row(status), None, False, None) == BADGE[status]


def test_the_badge_table_covers_every_status_but_needs_human():
    assert set(BADGE) == set(S) - {S.NEEDS_HUMAN}


def _expected(kind, escalated, gate):
    if gate:
        return DisplayStatus.NEEDS_YOU
    if escalated:
        return DisplayStatus.ESCALATED
    return DisplayStatus.FAILED if kind in FAILURE_KINDS else DisplayStatus.NEEDS_YOU


@pytest.mark.parametrize(
    ("kind", "escalated", "gate"),
    list(itertools.product([*StopKind, None, "a_future_kind"], [False, True], [None, "plan"])),
)
def test_a_needs_human_badge_follows_gate_then_escalation_then_kind(kind, escalated, gate):
    got = display_status(row(S.NEEDS_HUMAN), kind, escalated, gate)
    assert got == _expected(kind, escalated, gate)


def test_archived_wins_and_every_badge_is_reachable():
    assert (
        display_status(row(S.COMPLETED, archived=True), None, False, None) == DisplayStatus.ARCHIVED
    )
    seen = {display_status(row(s), None, False, None) for s in S}
    seen |= {
        display_status(row(S.NEEDS_HUMAN), k, e, g)
        for k in (None, StopKind.INFRA)
        for e in (False, True)
        for g in (None, "p")
    }
    seen.add(DisplayStatus.ARCHIVED)
    seen.add(display_status(row(S.PAUSED), None, False, None, taken_over=True))
    assert seen == set(DisplayStatus)


@pytest.mark.parametrize(
    ("taker", "live"), [(this_pid, True), (dead_pid, False)], ids=["live", "dead"]
)
def test_a_takeover_shows_on_the_list_and_the_detail(client, repo, taker, live):
    """A live lock reads `taken_over`, with when it started and no doors; a lock
    whose CLI is gone reads as the stored stop. Neither read releases it."""
    client.portal.call(client.app.state.queue_task.cancel)  # its tick would release a dead lock
    wid = _in_state(client, repo, DOORS["states"]["failed_agent"])
    before = client.get(f"/api/work-items/{wid}").json()
    with _orchestrator_db() as c, c:
        _take_lock(c, wid, taker())
    with _orchestrator_db() as c:
        lock = "SELECT takeover_pid, takeover_started_at FROM work_items WHERE id = ?"
        _pid, since = c.execute(lock, (wid,)).fetchone()

    listed = next(i for i in client.get("/api/work-items").json()["items"] if i["id"] == wid)
    detail = client.get(f"/api/work-items/{wid}").json()

    want = (
        ("taken_over", {"since": since}, [])
        if live
        else (before["display_status"], None, before["actions"])
    )
    for got in (listed, detail):
        assert (got["display_status"], got["takeover"], got["actions"]) == want
    with _orchestrator_db() as c:
        assert c.execute(lock, (wid,)).fetchone() == (_pid, since)  # the reads wrote nothing
