"""Stopped sessions whose processes are left running: at startup, the
process groups of in-place sessions a stopped server never finished killing
(`reattach.reap_stopped`), and an adopted session a person stopped that
ignores the interrupt. A sibling of test_reattach.py, which is at its line
budget."""

from __future__ import annotations

import asyncio
import subprocess

import psutil
import pytest
from support.harness import IN_PLACE, v1_named_chain
from support.reattach import IMPLEMENT, _child

from kraft import store
from kraft.worker import reattach


async def test_start_up_stops_what_a_pause_left_running_and_nothing_else(
    item_on, run_dirs, database
):
    """A server stopped between a pause's write and its kill leaves the
    agent running in the checkout, however long it stays down. Never touched:
    a pid now someone else's, a pid leading no group of its own, and a
    worktree item's session, which holds no checkout."""
    chain = v1_named_chain(run_dirs.base / "t")
    it = await item_on(chain, "implementation", target=IN_PLACE)
    other = await item_on(chain, "implementation", wid="w2")
    left, long_ago, reused, follower, worktree = (
        subprocess.Popen(["sleep", "30"], start_new_session=n != 3) for n in range(5)
    )
    for item, sid, child, off in (
        (it, "s1", left, 0.0),
        (it, "s2", long_ago, 0.0),
        (it, "s3", reused, 0.5),
        (it, "s4", follower, 0.0),
        (other, "s1", worktree, 0.0),
    ):
        started = psutil.Process(child.pid).create_time() + off
        await item.session(sid, "implementation.main.implement", running=(child.pid, started))
    await database.write(lambda c: store.pause_work_item(c, it.id, ["s1", "s2", "s3", "s4"]))
    await database.write(lambda c: store.pause_work_item(c, other.id, ["s1"]))
    await database.write(
        lambda c: c.execute(
            "UPDATE worker_sessions SET exited_at = '2020-01-01T00:00:00+00:00' WHERE id = 's2'"
        )
    )

    try:
        assert await reattach.reap_stopped(database, grace=0.5) == sorted([left.pid, long_ago.pid])
        assert left.wait(timeout=5) is not None and long_ago.wait(timeout=5) is not None
        for child in (reused, follower, worktree):
            assert child.poll() is None, "a process Kraft cannot say it launched was signalled"
    finally:
        for child in (left, long_ago, reused, follower, worktree):
            child.kill()
            child.wait()


@pytest.mark.parametrize("runner", [None, "m1"], ids=["local", "remote-left-to-deliver"])
async def test_an_adopted_session_a_person_stopped_is_killed_if_it_ignores_the_interrupt(
    item, database, runner
):
    """A door's stop writes the row paused and SIGINTs the group. A launched
    session then gets `run_task`'s SIGTERM and SIGKILL; an adopted one gets
    the same from `_adopt`, or one that ignores SIGINT keeps the worktree, and
    every door waiting for its exit, until it ends by itself. Not a remote
    one: its pid is the stand-in, alive until the result is delivered.

    The SIGINT waits for the shell's word that its trap is set: one that
    lands first kills the shell, and the remote row's adoption ends with it."""
    argv = ["sh", "-c", "trap '' INT; echo trapped; sleep 60"]
    with _child(argv, stdout=subprocess.PIPE, text=True) as (proc, pst):
        assert proc.stdout.readline() == "trapped\n"
        await item.session("s1", IMPLEMENT, running=(proc.pid, pst))
        await database.write(
            lambda c: c.execute("UPDATE worker_sessions SET runner = ? WHERE id = 's1'", (runner,))
        )
        adopt = asyncio.create_task(
            reattach._adopt(
                database, "s1", proc.pid, work_item_id="w1", poll_s=0.01, progress_s=0.05
            )
        )
        await database.write(lambda c: store.pause_work_item(c, "w1", ["s1"]))
        reattach.interrupt_group(proc.pid, started=pst)
        if runner:
            await asyncio.sleep(0.5)
            assert not adopt.done() and proc.poll() is None
            proc.kill()
        await asyncio.wait_for(adopt, 15)
        assert proc.poll() is not None
    assert item.sessions()[0]["status"] == "paused"
