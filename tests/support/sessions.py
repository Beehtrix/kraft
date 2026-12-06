"""Helpers from `tests/store/test_sessions.py`, shared with the
test files that import them."""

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
