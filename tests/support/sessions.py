"""Helpers from `tests/store/test_sessions.py`, shared with the
test files that import them."""

import asyncio

from kraft import store

W1 = {"work_item_id": "w1"}


def _session(database, sid, *, wid="w1", node_id="verify", hook_point="on.test.run", **kw):
    """One `create_session` through the real writer. Defaults: work item w1,
    node verify, hook point on.test.run, paths derived from `sid`; `kw` is any
    other `create_session` argument (round, head_sha, thread, command, ...)."""
    return database.write(
        lambda c: store.create_session(
            c,
            id=sid,
            work_item_id=wid,
            node_id=node_id,
            hook_point=hook_point,
            log_path=f"/l/{sid}",
            result_path=f"/r/{sid}",
            **kw,
        )
    )


def _exit(database, sid, status, *args, **kw):
    return database.write(lambda c: store.session_exited(c, sid, status, *args, **kw, **W1))


def _reusable(database, node_id="verify", hook_point="on.test.run", sha="sha-a"):
    return database.read(lambda c: store.reusable_session(c, "w1", node_id, hook_point, 0, sha))


async def _adopted(
    app,
    wid,
    session_id="x1",
    *,
    status="paused",
    hook_point="gate_review",
    node_id="spec_approval",
    exit_path=None,
):
    """A session of `wid` a restart adopted, its row `status` (`paused`: a door
    stopped it) and its adopted task, keyed as `startup` keys one, running
    `exit_path` (never finishing, by default). Returns the task; undo it with
    `_cancel_task(app, ids.qualified(wid, session_id))` (support.api)."""
    from kraft import ids

    await app.state.db.write(
        lambda c: c.execute(
            "INSERT INTO worker_sessions (id, work_item_id, node_id, hook_point, log_path, "
            "result_path, status, created_at) VALUES (?, ?, ?, ?, "
            "'x', 'x', ?, datetime('now'))",
            (session_id, wid, node_id, hook_point, status),
        )
    )
    task = asyncio.ensure_future(exit_path or asyncio.Event().wait())
    app.state.tasks[ids.qualified(wid, session_id)] = task
    return task
