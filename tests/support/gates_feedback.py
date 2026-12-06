"""Helpers from `tests/executor/test_gates_feedback.py`, shared with the
test files that import them."""

from __future__ import annotations

from kraft import store
from kraft.executor.context import LaunchContext
from support.harness import entry_of

NO_SETUP = LaunchContext(repo_entry=entry_of({"setup_command": ""}))


async def _published_thread(it, *, gate, label, body="fix this"):
    """A thread filed and published against `gate` -- `store.submit_review`
    stamps `record_review`'s draft comment with a `review_id`, which is what
    `store.unanswered` requires to count it at all (a draft is invisible to
    every reader but its own author)."""
    tid = await it.database.write(
        lambda c: store.create_thread(
            c, wid=it.id, gate=gate, anchor_sha="h", body=body, label=label
        )
    )
    await it.database.write(
        lambda c: store.submit_review(
            c, wid=it.id, gate=gate, outcome="comment", summary=None, head_sha="h", base_sha="h"
        )
    )
    return tid
