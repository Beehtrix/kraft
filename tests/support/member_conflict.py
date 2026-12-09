"""A workspace item whose member's rebase conflicts, and what a conflict
handler does in the member: the `on_conflict` tests for a member's conflict at
the door (tests/executor/test_door_conflict.py) and at a forge task's own
rebase (tests/executor/test_walk_forge_member_conflict.py) share them."""

import contextlib
import json
import subprocess
from pathlib import Path

from kraft import store
from support.base_change import _chain
from support.harness import Item, commit_all, git, v1_node, write
from support.workspace import workspace_item


def _paused_on_its_conflict(_it, member):
    with contextlib.suppress(subprocess.CalledProcessError):
        git(member, "rebase", "origin/develop")


def _one_file_resolved(it, member):
    _paused_on_its_conflict(it, member)
    git(member, "checkout", "--theirs", "calc.py")
    git(member, "add", "calc.py")


def _rebased(_it, member):
    git(member, "rebase", "-q", "-X", "theirs", "origin/develop")


def _rebased_then_detached(it, member):
    _rebased(it, member)
    git(member, "checkout", "-q", "--detach", "HEAD")


def _rebased_with_the_root_detached(it, member):
    _rebased(it, member)
    git(it.worktree, "checkout", "-q", "--detach", "HEAD")


def _rebased_with_the_roots_index_locked(it, member):
    _rebased(it, member)
    gitdir = Path(git(it.worktree, "rev-parse", "--absolute-git-dir"))
    (gitdir / "index.lock").write_text("")


def _reset_to_the_base(_it, member):
    git(member, "reset", "-q", "--hard", "origin/develop")


def _rebased_dropping_a_commit(it, member):
    _rebased(it, member)
    git(member, "reset", "-q", "--hard", "HEAD~1")


def _reset_then_recommitted_empty(_it, member):
    """The item's messages kept, their changes gone."""
    old = git(member, "rev-list", "--reverse", "origin/develop..HEAD").split()
    _reset_to_the_base(_it, member)
    for sha in old:
        git(member, "commit", "-q", "--allow-empty", "-C", sha)


def _the_member_then_the_root(it, member):
    """The member's conflict; run again, the root's, onto the root's `main`."""
    if git(member, "rev-list", "-1", "HEAD..origin/develop"):
        _rebased(it, member)
    else:
        git(it.worktree, "rebase", "-q", "-X", "theirs", "main")


def _rebased_as_develop_moves_again(it, member):
    """A resolution a further move of the member's base undoes at once."""
    _rebased(it, member)
    origin = Path(git(member, "remote", "get-url", "origin"))
    write(origin, "calc.py", "theirs again\n")
    commit_all(origin, "the member's develop moves again")


def _rebased_as_its_base_is_gone(it, member):
    """A resolution, then a rebase that fails other than by conflict."""
    _rebased(it, member)
    hook = Path(git(it.worktree, "rev-parse", "--git-common-dir")) / "hooks" / "pre-rebase"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)


async def _asks(it, _member):
    _, _, result = await it.session(
        "s-ask", "rebase.on_base_changed.on_conflict.main.resolve", "needs_context"
    )
    Path(result).write_text(json.dumps({"status": "needs_context", "question": "Still wanted?"}))


#: What the conflict handler does in the member, and the status it reports.
_IN_THE_MEMBER = {
    "resolves": (_rebased, "done"),
    "fails": (lambda _it, _m: None, "failed"),
    "rebases-but-reports-failed": (_rebased, "failed"),
    "leaves-it-paused": (_paused_on_its_conflict, "done"),
    "resolves-one-file-of-two": (_one_file_resolved, "done"),
    "leaves-it-off-its-branch": (_rebased_then_detached, "done"),
    "does-not-rebase": (lambda _it, _m: None, "done"),
    "resets-it-to-the-base": (_reset_to_the_base, "done"),
    "drops-a-commit": (_rebased_dropping_a_commit, "done"),
    "recommits-its-messages-empty": (_reset_then_recommitted_empty, "done"),
    "leaves-the-root-off-its-branch": (_rebased_with_the_root_detached, "done"),
    "leaves-the-roots-index-locked": (_rebased_with_the_roots_index_locked, "done"),
    "asks": (_asks, "needs_context"),
    "resolves-then-the-root": (_the_member_then_the_root, "done"),
    "resolves-as-the-base-goes": (_rebased_as_its_base_is_gone, "done"),
    "resolves-as-its-base-moves-again": (_rebased_as_develop_moves_again, "done"),
}

#: The stop's facts when the handler resolved none of the member's files.
_BOTH = {"resolved": [], "unresolved": ["repos/pkg/calc.py", "repos/pkg/notes.txt"]}


async def _workspace_at(database, run_dirs, tmp_path, fields, sync="mr.sync", gates=()):
    """A workspace item on `_chain(sync, **fields)`, with the gates `gates`
    straight after `rebase`, standing at `rebase`: its member `repos/pkg`,
    whose own base is `develop`, changed `calc.py` and `notes.txt` on the
    item's branch, then added `lib.py`, its pointer committed in the root; and
    the member's `develop` changed both files too. Returns the item and the
    member's checkout."""
    verify, rebase, publish = _chain(sync, **fields)
    nodes = [verify, rebase, *(v1_node(g, "gate") for g in gates), publish]
    row, _, root = await workspace_item(database, run_dirs, tmp_path, [], nodes=nodes)
    member, origin = root / "repos" / "pkg", tmp_path / "pkg"
    git(origin, "checkout", "-qb", "develop")
    git(tmp_path / "pkg-connected", "fetch", "-q", "origin")
    git(tmp_path / "pkg-connected", "remote", "set-head", "origin", "develop")
    write(member, "calc.py", "ours\n")
    write(member, "notes.txt", "ours\n")
    commit_all(member, "member change")
    write(member, "lib.py", "x = 1\n")
    commit_all(member, "the member adds lib.py")
    git(root, "add", "repos/pkg")
    git(root, "commit", "-qm", "wip: uncommitted work from t")
    write(origin, "calc.py", "theirs\n")
    write(origin, "notes.txt", "theirs\n")
    commit_all(origin, "the member's develop moves")
    await database.write(lambda c: store.load_chain(c, row["id"], "rebase"))
    await database.write(lambda c: store.enter_node(c, row["id"], "rebase"))
    chain = store.materialized_chain_of(row)
    return Item(database, run_dirs, row["id"], chain, Path(row["repo"])), member
