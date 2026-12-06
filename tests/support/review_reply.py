"""Helpers from `tests/test_review_reply.py`, shared with the
test files that import them."""

from __future__ import annotations

from kraft import store
from support.harness import git, make_repo

GATE = "review"


NODES = [
    {
        "id": "implementation",
        "kind": "exec",
        "tasks": [{"id": "a", "kind": "agent", "harness": "fake", "prompt": "Fix it."}],
    },
    {"id": GATE, "kind": "gate"},
]


async def _item(item_on, run_dirs, chain=NODES):
    """An item at a pending gate, with a real git repo standing in for its
    worktree (`review_reply.run` reads it through `read_only`).

    `.engineering/` is gitignored, matching every real Kraft repo (CLAUDE.md):
    otherwise every launch's own session-summary write -- required of every
    agent, `read_only` or not -- would read as a worktree change on its own.
    """
    it = await item_on(chain, GATE, status="needs_human")
    worktree = make_repo(run_dirs.worktrees, name=it.id)
    (worktree / ".gitignore").write_text(".engineering/\n")
    git(worktree, "add", ".gitignore")
    git(worktree, "commit", "-qm", "ignore .engineering")
    return it


async def _published_unanswered_thread(it, *, body="why a list?"):
    tid = await it.database.write(
        lambda c: store.create_thread(c, wid=it.id, gate=GATE, anchor_sha="deadbeef", body=body)
    )
    await it.database.write(
        lambda c: store.submit_review(
            c,
            wid=it.id,
            gate=GATE,
            outcome="comment",
            summary=None,
            head_sha="deadbeef",
            base_sha="deadbeef",
        )
    )
    return tid
