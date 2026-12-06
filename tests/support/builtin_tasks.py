"""Helpers from `tests/test_builtins.py`, shared with the
test files that import them."""

from pathlib import Path

from kraft.config import git_read
from support import worktree as wtree
from support.harness import commit_all, write


async def _item_behind_main(database, run_dirs, repo):
    """An item worktree with a commit of its own, behind a `main` that moved,
    so a refresh would rebase. Returns `(worktree, branch, gitdir)`."""
    write(repo, "first.txt", "first\n")
    commit_all(repo, "first")
    await wtree.make_item(database, repo)
    worktree = await wtree.ensure(database, run_dirs, repo)
    write(worktree, "work.txt", "work\n")
    commit_all(worktree, "worktree work")
    write(repo, "moved.txt", "moved on\n")
    commit_all(repo, "moved on")
    gitdir = Path(git_read(worktree, "rev-parse", "--absolute-git-dir"))
    return worktree, wtree.branch(database), gitdir


def _plant_head(worktree: Path, ref: str) -> None:
    """A worker pointing its worktree's HEAD at one of the operator's branches."""
    Path(git_read(worktree, "rev-parse", "--absolute-git-dir"), "HEAD").write_text(f"ref: {ref}\n")
