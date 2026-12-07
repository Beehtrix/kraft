"""`gates.follow_up`: Kraft's own agents at a stop, replayed once the checkout
they waited for frees (`store.queue_follow_up`)."""

from __future__ import annotations

import pytest
from support.executor_escalation import _taken_over
from support.executor_gates import _no_review, _requested, _review, _reviewed
from support.gates_feedback import _published_thread
from support.harness import NO_SETUP_LAUNCH

from kraft import store
from kraft.executor import gates as gates_module

_CHAIN = [
    {
        "id": "implementation",
        "kind": "exec",
        "tasks": [{"id": "build", "kind": "agent", "harness": "fake", "prompt": "implement"}],
    },
    {"id": "review", "kind": "gate", "reject_to": "implementation"},
]


@pytest.mark.parametrize(
    ("at_gate", "taken", "calls"),
    [
        (
            True,
            False,
            [("reply", "review"), ("review", "awaiting_gate"), ("escalate", "awaiting_gate")],
        ),
        (False, False, [("review", "needs_human"), ("escalate", "needs_human")]),
        # A person has the session open (`kraft item takeover`): no agent goes
        # into the worktree beside them, not even the reply.
        (True, True, []),
    ],
    ids=["at-a-gate", "stuck", "taken-over"],
)
async def test_a_follow_up_runs_what_the_walk_runs_where_it_stopped(
    item_on, monkeypatch, at_gate, taken, calls
):
    """At a gate: the reply agent for its unanswered threads, then its review.
    At a stop: the auto-escalation. Each checks for itself what is due."""
    it = await item_on(_CHAIN, "review" if at_gate else "implementation", status="needs_human")
    if at_gate:
        await it.database.write(lambda c: store.request_gate(c, it.id, "review", "review"))
        await _published_thread(it, gate="review", label="question")
    if taken:
        await _taken_over(it)
    seen = []

    async def reply(db, run_dirs, **kw):
        seen.append(("reply", kw["gate"]))

    def then(name):
        async def step(status, *a, **kw):
            seen.append((name, status))
            return status

        return step

    monkeypatch.setattr("kraft.review_reply.run", reply)
    monkeypatch.setattr(gates_module, "review_gates", then("review"))
    monkeypatch.setattr(gates_module, "auto_escalate_stuck", then("escalate"))

    await gates_module.follow_up(
        it.database, it.run_dirs, work_item_id=it.id, launch=NO_SETUP_LAUNCH
    )

    assert seen == calls


async def test_a_gate_review_stands_aside_while_its_follow_up_waits(item_on):
    """The reply queued for the checkout runs first, and the review after it:
    a reviewer now would run in the checkout ahead of the queued start."""
    it = await item_on(_CHAIN, "review", status="queued", auto_gate=True)
    await it.database.write(lambda c: store.request_gate(c, it.id, "review", "review"))
    await it.database.write(
        lambda c: c.execute("UPDATE work_items SET status = 'queued' WHERE id = ?", (it.id,))
    )

    status = await gates_module.review_gates(
        "awaiting_gate", it.database, it.run_dirs, work_item_id=it.id, launch=NO_SETUP_LAUNCH
    )

    assert status == "queued"


async def test_a_gate_review_stands_aside_while_a_person_has_the_session(item_on, monkeypatch):
    """`kraft item takeover`'s lock keeps the reviewer out: its `fixed` verdict
    would commit into the worktree beside the person. Armed and opted in, so
    only the lock stands between the gate and the patched reviewer."""
    _no_review(monkeypatch, "reached the reviewer while a person held the session")
    it = await item_on(_reviewed(), auto_gate=True)
    await _requested(it)
    await _taken_over(it)

    assert await _review(it) == "awaiting_gate"
