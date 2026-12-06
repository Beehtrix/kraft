"""Helpers from `tests/inplace/test_taking.py`, shared with the
test files that import them."""

from __future__ import annotations

from kraft import inplace, store
from support.harness import IN_PLACE, commit_all, git, v1_named_chain, write


async def _prepared(item_on, database, run_dirs, repo):
    """An in-place item whose branch ref `prepare` made, the person still on `main`."""
    it = await item_on(v1_named_chain(run_dirs.base / "t"), wid="w1", target=IN_PLACE)
    await inplace.prepare(database, run_dirs, it.row(), base="main")
    return it, store.branch_for(it.row())


def _head(repo) -> str:
    return git(repo, "symbolic-ref", "HEAD")


def _on_branch(repo, branch, name, body) -> None:
    """One commit on `branch` writing `name`, the person back on `main` after."""
    git(repo, "checkout", "-q", branch)
    write(repo, name, body)
    commit_all(repo, f"item writes {name}")
    git(repo, "checkout", "-q", "main")


def _spec(tmp_path, name="docs/spec.md") -> dict:
    stored = write(tmp_path / "filed", "spec.md", "# Spec\n")
    return {"kind": "spec", "path": name, "source": str(stored)}
