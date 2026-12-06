"""Helpers from `tests/test_builtins_local_files.py`, shared with the
test files that import them."""

from support.harness import git


def _linked_worktree(repo, tmp_path, name="wt"):
    wt = tmp_path / name
    git(repo, "worktree", "add", "-q", str(wt), "-b", name)
    return wt
