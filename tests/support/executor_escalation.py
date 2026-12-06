"""Helpers from `tests/executor/test_escalation.py`, shared with the
test files that import them."""

import os

import psutil

from kraft import store


async def _taken_over(it):
    # A person holds the item's session open, as this test's own live process.
    await it.database.write(
        lambda c: store.take_takeover_lock(
            c,
            it.id,
            pid=os.getpid(),
            pid_start=psutil.Process().create_time(),
            session_id="U",
            resumed_from=None,
            branch="b",
            tip="t",
        )
    )
