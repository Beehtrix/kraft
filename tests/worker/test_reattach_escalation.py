"""`kraft.worker.reattach`: an escalation turn that ended across a restart is
consumed from its own `escalation_message` on, as a live turn's consumer reads
it, so what that message carries -- the branch tips of a merge node the turn
ran on -- is compared before its self-retry is acted on."""

from __future__ import annotations

import pytest
from support import worktree as wtree
from support.item_walk import MERGE_POLICY, approve, commits_a_fix, merge_chain
from support.reattach import DEAD, _held_open, _result
from support.sessions import W1

from kraft import events, store
from kraft.executor import gates, walk
from kraft.worker import reattach


@pytest.mark.parametrize(
    ("commits", "start", "reopened"),
    [(True, 0, ["review"]), (False, 2, [])],
    ids=["committed", "changed-nothing"],
)
async def test_a_reattached_turn_on_a_merge_node_is_held_when_it_committed(
    item_on, database, run_dirs, repo, monkeypatch, commits, start, reopened
):
    """The server restarted while an escalation turn ran on `merge`, and the
    turn committed, then asked to retry `merge`. Read from past its own
    message, the tips it recorded were never compared, and the retry pushed
    and merged the commit with no person seeing it: it is held at `feedback`
    with `review` reopened, and the retry starts there. A turn that changed
    nothing retries `merge` as asked."""
    walk_calls = []

    async def fake_walk_run(database, run_dirs, **kw):
        walk_calls.append(kw)
        return "completed"

    async def fake_refresh(worktree, repo, branch, **_kw):
        return None

    monkeypatch.setattr("kraft.executor.walk.run", fake_walk_run)
    monkeypatch.setattr(gates._builtins, "refresh_worktree_base", fake_refresh)
    it = await item_on(merge_chain(on_merge_rejected=MERGE_POLICY))
    await approve(it, "review")
    await database.write(lambda c: store.enter_node(c, it.id, "merge"))
    await database.write(
        lambda c: store.mark_needs_human(c, it.id, "merge", "merge failed", kind="failed")
    )
    await wtree.ensure(database, run_dirs, repo)
    seen = walk.merge_node_tips(database, it.id, it.row(), it.worktree)
    message = {"session_id": "s1", "message": "help", "auto": True, "merge_node": seen}
    await database.write(lambda c: events.append(c, it.id, "escalation_message", message))
    if commits:
        await commits_a_fix(it)(it.row())
    retry = {"node_id": "merge", "key": None, "gate_key": None, "steer": "fixed it"}
    await database.write(lambda c: events.append(c, it.id, "work_item_self_retry_requested", retry))
    (run_dirs.results / "s1.json").write_text('{"status": "done"}')
    await it.session("s1", "escalation", running=(2_000_000_000, 123.0))

    _summary, adopted = await reattach.reattach(database, run_dirs, grace_retry_delay_s=0)
    for task in adopted.values():
        await task

    assert [w["start_index"] for w in walk_calls] == [start]
    assert [e["payload"]["gate"] for e in it.events("gate_reopened")] == reopened


@pytest.mark.parametrize(
    ("alive", "how"),
    [
        (True, "awaited"),
        (False, "awaited"),
        (True, "spawned"),
        (False, "spawned"),
        (True, "stopped"),
        (False, "hold-crashes"),
    ],
    ids=[
        "adopted",
        "resolved-from-file",
        "adopted-as-the-items-task",
        "resolved-from-file-as-the-items-task",
        "adopted-stopped-by-a-person",
        "resolved-from-file-whose-hold-crashes",
    ],
)
async def test_reattach_resumes_a_deferred_self_retry_left_by_an_escalation_turn(
    item, database, run_dirs, monkeypatch, alive, how
):
    """Kraft-atdbw: `lifecycle.retry_work_item` defers a self-retry from a live
    escalation session by writing `work_item_self_retry_requested`, because the
    caller's own session is still live. Its only consumer runs inside
    `escalate.dispatch`'s awaiting frame -- gone if the server restarts
    mid-turn. So `_adopt`'s tail (a live pid) and the resolved-from-file branch
    (the session exited while the server was down, the exact reported failure)
    must both pick the request back up, or the item sits needs_human and
    `auto_escalate_delay` dispatches a new paid turn on an already-fixed stop.
    The file branch runs it as a background task: `resume_after_escalation`
    awaits a whole `walk.run`, which must not block the server's startup.

    Given a `spawn` (startup's), the retry is handed to it, to run as the
    item's own task where a door sees its walk, and the adopted task does not
    run it: only the merge-node hold, first, so a refused hand-on still leaves
    the turn's commit held. An adopted one is handed on after its task's last
    ref sync. A turn a person stopped hands on no retry: its hold is all that
    runs, in the adopted task the door waits on. A hold that crashed at boot
    has stopped the item, and hands on nothing."""
    from kraft.executor import walk

    walk_calls, handed, holds, order = [], [], [], []
    real_hold, real_sync = walk.hold_after_escalation, reattach._sync_item_refs

    async def sync(*a):
        order.append("sync")
        return await real_sync(*a)

    monkeypatch.setattr(reattach, "_sync_item_refs", sync)

    async def hold(*a):
        holds.append(1)
        if how == "hold-crashes":
            raise ValueError("boom")
        return await real_hold(*a)

    monkeypatch.setattr(walk, "hold_after_escalation", hold)
    spawn = (
        (lambda wid, coro: order.append("spawn") or handed.append((wid, coro)))
        if how != "awaited"
        else None
    )

    async def fake_walk_run(database, run_dirs, **kw):
        walk_calls.append(kw)
        return "completed"

    async def fake_refresh(worktree, repo, branch, **_kw):
        return None

    monkeypatch.setattr("kraft.executor.walk.run", fake_walk_run)
    monkeypatch.setattr("kraft.builtins.refresh_worktree_base", fake_refresh)
    await database.write(
        lambda c: store.mark_needs_human(c, "w1", "implementation", "over budget", kind="budget")
    )
    await item.session("esc1", "escalation")
    await database.write(
        lambda c: events.append(
            c,
            "w1",
            "escalation_message",
            {"session_id": "esc1", "message": "please fix it", "auto": False},
        )
    )
    # As if the agent ran `kraft item retry` on itself mid-turn: exactly what
    # lifecycle.retry_work_item writes.
    await database.write(
        lambda c: events.append(
            c,
            "w1",
            "work_item_self_retry_requested",
            {
                "session_id": "esc1",
                "node_id": "implementation",
                "key": None,
                "gate_key": None,
                "steer": "fixed it",
                "seeded": False,
            },
        )
    )
    _result(run_dirs, "esc1")

    if alive:
        with _held_open() as (proc, pst):
            await database.write(lambda c: store.session_running(c, "esc1", proc.pid, pst, **W1))
            summary, adopted = await reattach.reattach(
                database, run_dirs, launch_factory=lambda repo: None, spawn=spawn
            )
            if how == "stopped":
                await database.write(lambda c: store.stop_escalation_session(c, "w1", "esc1"))
            proc.stdin.close()
            await adopted["w1-esc1"]
    else:
        await database.write(lambda c: store.session_running(c, "esc1", *DEAD, **W1))
        summary, adopted = await reattach.reattach(
            database, run_dirs, launch_factory=lambda repo: None, spawn=spawn
        )
        if how == "awaited":
            await adopted["w1-esc1"]

    assert (summary.adopted if alive else summary.resolved_from_file) == ["w1/esc1"]
    if how == "hold-crashes":
        # Stopped once, by the hold's own crash: a retry handed on would crash and stop it again.
        assert (walk_calls, handed, holds) == ([], [], [1])
        assert len(item.events("work_item_needs_human")) == 2
        return
    if how == "stopped":
        assert (walk_calls, handed, holds) == ([], [], [1])
        assert "work_item_retried" not in [e["type"] for e in item.events()]
        return
    if how == "spawned":
        assert walk_calls == [] and [wid for wid, _ in handed] == ["w1"]
        assert holds == [1], "the hold runs before the retry is handed on"
        if alive:
            assert order[-2:] == ["sync", "spawn"]
        await handed[0][1]
    assert [kw["steer"] for kw in walk_calls] == ["fixed it"]
    # Retried and re-entered -- not needs_human on the already-fixed stop.
    types = [e["type"] for e in item.events()]
    assert types.index("work_item_self_retry_requested") < types.index("work_item_retried")
