"""Helpers from `tests/adapters/forge/test_run_review.py`, shared with the
test files that import them."""

from __future__ import annotations

from support.forge_run_chain import _multi_repo_item, _with_origin
from support.harness import commit_all, write


async def _both_halves_changed(item_on, database, run_dirs, tmp_path, halves=("pkg", "root")):
    """A workspace item whose `halves` (the member `repos/pkg`, the root) changed,
    so each opens a merge request and the review wait reads those."""
    it, worktree, branch = await _multi_repo_item(item_on, database, run_dirs, tmp_path, "ignore")
    _with_origin(tmp_path, it, worktree)
    for where, name in ((worktree / "repos" / "pkg", "pkg"), (worktree, "root")):
        if name in halves:
            write(where, f"{name}.txt", "x\n")
            commit_all(where)
    return it, worktree, branch
