"""Helpers from `tests/adapters/forge/test_run_merge_queue.py`, shared with the
test files that import them."""

from __future__ import annotations

from pathlib import Path

from kraft.adapters import forge
from support.harness import commit_all, git, write

BRANCH = "kraft/w1"


def _on_branch(repo: Path, *, upstream: str | None = None) -> str:
    """`repo` on the item's branch, one commit ahead of `main`, which adds
    `feature.txt`. With `upstream`, `main` has since committed that file too:
    `upstream.txt` rebases away cleanly, `feature.txt` conflicts. Returns the
    branch head before anything rebases it."""
    git(repo, "checkout", "-qb", BRANCH)
    write(repo, "feature.txt", "the item's change\n")
    head = commit_all(repo, "the item's change")
    if upstream:
        git(repo, "checkout", "-q", "main")
        write(repo, upstream, "landed on main meanwhile\n")
        commit_all(repo, "upstream moved")
        git(repo, "checkout", "-q", BRANCH)
    return head


async def _open(fake: forge.FakeForge, repo: Path) -> forge.FakeForge:
    await fake.open_mr(repo=repo, branch=BRANCH, base="main", title="t", body="b")
    return fake
