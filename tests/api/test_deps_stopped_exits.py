"""`deps.refuse_while_a_stopped_session_exits`: what a door does about a
session a restart adopted and something then stopped, still exiting."""

from __future__ import annotations

import asyncio

import pytest
from fastapi import HTTPException
from support.api import _cancel_task, _paused, _spawn_never_returning
from support.sessions import _adopted


@pytest.mark.parametrize(
    ("status", "hook_point", "exits_in", "refused"),
    [
        ("paused", "gate_review", 0.05, False),
        ("paused", "gate_review", None, True),
        ("running", "gate_review", None, False),
        ("done", "escalation", None, True),
    ],
    ids=["exits-within-the-wait", "still-exiting", "not-stopped", "an-escalations-cleanup"],
)
def test_a_door_waits_for_a_stopped_sessions_exit_and_refuses_only_one_still_at_it(
    client, repo, monkeypatch, status, hook_point, exits_in, refused
):
    """Its adopted task still closes, syncs and sweeps once the process ends:
    a door waits for it, and refuses (starting nothing) only while it is
    still at it after the wait. A session nothing stopped is not its to wait
    for. An escalation's is: its self-retry runs as the item's own task, not
    in the adopted one."""
    from kraft import ids
    from kraft.api import deps

    monkeypatch.setattr(deps, "STOPPED_EXIT_S", 0.5)
    wid = _paused(client, repo, chain_template="default")
    st = client.app.state

    async def check() -> bool:
        exit_path = asyncio.sleep(exits_in) if exits_in else None
        task = await _adopted(
            client.app, wid, status=status, hook_point=hook_point, exit_path=exit_path
        )
        try:
            await deps.refuse_while_a_stopped_session_exits(st, wid)
        except HTTPException as exc:
            assert exc.status_code == 409 and "still finishing" in exc.detail
            return True
        finally:
            done = task.done()
            await _cancel_task(client.app, ids.qualified(wid, "x1"))
        assert done or exits_in is None
        return False

    assert client.portal.call(check) is refused


@pytest.mark.parametrize("exits", [True, False], ids=["exits-after-the-stop", "still-exiting"])
@pytest.mark.parametrize(
    ("door", "refused_as", "turn"),
    [
        ("gates/spec_approval/approve", "paused", False),
        ("retry", "needs_human", False),
        ("retry", "needs_human", True),
    ],
    ids=["approve", "retry", "retry-over-a-strangers-turn"],
)
def test_a_door_that_stops_a_session_waits_for_its_exit(
    client, repo, monkeypatch, door, refused_as, turn, exits
):
    """A door's own stop (an approval's; a retry's of a reviewer a restart left
    running) is followed by the wait: the stopped session's adopted task
    finishes only once it is signalled, and the door goes on after it. Still
    finishing, the door refuses with its stop standing (an approval's leaves
    the item paused, a retry's as it was) and nothing decided."""
    from support.skip import _at_spec_approval

    from kraft import ids
    from kraft.api import deps
    from kraft.api.routes import lifecycle

    monkeypatch.setattr(deps, "STOPPED_EXIT_S", 0.5)
    wid = _at_spec_approval(client, repo)
    signalled = client.portal.call(asyncio.Event)
    monkeypatch.setattr(lifecycle, "_terminate", lambda pid, **_: exits and signalled.set())
    client.portal.call(
        lambda: _adopted(client.app, wid, status="running", exit_path=signalled.wait())
    )
    if turn:
        # A stranger's escalation turn, live under the item's own walk task: the
        # retry stops it and cancels that walk before it waits, so a refusal
        # leaves no walk running.
        client.portal.call(
            lambda: _adopted(
                client.app,
                wid,
                "esc",
                status="running",
                hook_point="escalation",
                exit_path=signalled.wait(),
            )
        )
        client.portal.call(_spawn_never_returning, client.app, wid)
    # Registered above through the real one: only the door's own walk is closed.
    monkeypatch.setattr(deps, "spawn", lambda app, w, coro: deps.discard(coro))

    try:
        r = client.post(f"/api/work-items/{wid}/{door}", json={})
        walk_left = deps.task_is_live(client.app, wid)
    finally:
        client.portal.call(_cancel_task, client.app, ids.qualified(wid, "x1"))
        client.portal.call(_cancel_task, client.app, ids.qualified(wid, "esc"))
        client.portal.call(_cancel_task, client.app, wid)

    types = [e["type"] for e in client.get(f"/api/work-items/{wid}/events").json()]
    assert "worker_session_paused" in types
    if exits:
        assert r.status_code == 200, r.text
    else:
        assert r.status_code == 409 and "still finishing" in r.text, r.text
        assert not {"gate_approved", "gate_superseded"} & set(types)
        assert client.get(f"/api/work-items/{wid}").json()["status"] == refused_as
        assert not walk_left
