"""Helpers from `tests/inplace/test_rebasing.py`, shared with the
test files that import them."""

from __future__ import annotations

from support.addons import with_origin
from support.harness import commit_all, git, write
from support.taking import _head, _on_branch, _prepared


async def _behind_origin(
    item_on, database, run_dirs, repo, *, main_writes="main.txt", base_tracks="f"
):
    """An in-place item with one commit of its own, and `origin/main` one
    commit past where the branch forked, writing `main_writes`; the person
    on `main` (at the item's base, not origin's newer one). The base tracks
    `f` and `base_tracks`."""
    write(repo, "f", "base\n")
    write(repo, base_tracks, "base\n")
    commit_all(repo, "f")
    with_origin(repo)
    it, branch = await _prepared(item_on, database, run_dirs, repo)
    _on_branch(repo, branch, "item.txt", "the item's\n")
    git(repo, "checkout", "-q", "-b", "upstream")
    write(repo, main_writes, "main's newer\n")
    commit_all(repo, "main moves")
    git(repo, "push", "-q", "origin", "upstream:main")
    git(repo, "checkout", "-q", "main")
    git(repo, "branch", "-q", "-D", "upstream")
    return it, branch


def _snapshot(repo) -> tuple:
    files = {p: (repo / p).read_bytes() for p in ("f", "calc.py", "mine.txt")}
    return _head(repo), git(repo, "rev-parse", "HEAD"), git(repo, "status", "--porcelain"), files
