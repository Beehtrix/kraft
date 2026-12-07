"""`kind: builtin, ref: kraft.mr_rebase` -- `BuiltinAction`'s second member
(Kraft-3llig): which function `dispatch.dispatch_node` reaches, and with what;
and, dispatched for real, what it does on the `open_mr` re-entry path -- a
branch already pushed to origin, from a rejected review walking back through
`draft_merge_request` or a crashed `open` retried.

A sibling of test_dispatch.py, not a section inside it: that file is at its
allowlisted line-budget ceiling (dev/check_tests.py), which may shrink but
never grow.

`builtins.mr_rebase`'s own rebase/persist/report behaviour is
tests/test_builtins_rebase.py's. The default chain's own shape (rebase before
open, no restart on `merge_request_feedback`) is
tests/executor/test_default_chain.py's."""

import pytest
from support.harness import NO_SETUP_LAUNCH, commit_all, entry_of, git

from kraft import builtins as kraft_builtins
from kraft import store
from kraft.config import git_read
from kraft.executor import dispatch


async def _dispatch_one(it):
    node = it.chain.chain.nodes[0]
    return await dispatch.dispatch_node(
        it.database,
        it.run_dirs,
        node.steps[0].tasks[0],
        node,
        it.row(),
        it.repo,
        launch=NO_SETUP_LAUNCH,
    )


def _rebase_chain():
    raw = {"id": "rebase", "kind": "builtin", "ref": "kraft.mr_rebase"}
    return [{"id": "draft_merge_request", "kind": "exec", "steps": [{"id": "s", "tasks": [raw]}]}]


async def test_a_pushed_branch_is_not_force_rewritten_on_re_entry(item_on, run_dirs, repo):
    """`refresh_worktree_base`'s pushed-branch guard, reached for real through
    this binding: `draft_merge_request` re-entered with its branch already on
    origin (a rejected review walked back, or a crashed `open` retried) must
    not force-rewrite history a reviewer may already be reading."""
    it = await item_on(_rebase_chain(), repo=repo)
    worktree = await kraft_builtins.ensure_worktree(
        it.database,
        run_dirs,
        repo=str(repo),
        work_item_id=it.id,
        repo_entry=entry_of({"setup_command": ""}),
    )
    branch = store.branch_for(it.row())
    origin = run_dirs.base / "origin.git"
    git(repo, "init", "-q", "--bare", "-b", "main", str(origin))
    git(repo, "remote", "add", "origin", str(origin))
    git(repo, "push", "-q", "-u", "origin", "main")
    git(worktree, "push", "-q", "-u", "origin", branch)
    before = git_read(worktree, "rev-parse", "HEAD")
    before_base_ref = it.row()["base_ref"]
    # Origin's main moves again after the push -- something to rebase onto,
    # if the guard did not stop it.
    (repo / "moved.txt").write_text("moved on\n")
    commit_all(repo, "moved on")
    git(repo, "push", "-q", "origin", "main")

    node = it.chain.chain.nodes[0]
    status = await dispatch.dispatch_node(
        it.database,
        it.run_dirs,
        node.steps[0].tasks[0],
        node,
        it.row(),
        worktree,
        launch=NO_SETUP_LAUNCH,
    )

    assert status == "done"
    assert git_read(worktree, "rev-parse", "HEAD") == before
    assert it.row()["base_ref"] == before_base_ref


@pytest.mark.parametrize(
    ("declared", "bounce"),
    [(None, False), ({"restart_from": "draft_merge_request"}, True)],
    ids=["undeclared", "declared"],
)
async def test_a_builtin_mr_rebase_task_dispatches_to_the_rebase_builtin(
    item_on, monkeypatch, declared, bounce
):
    """`ref: kraft.mr_rebase` reaches `builtins.mr_rebase` -- not
    `_run_changed_test_scopes`, the only other `BuiltinAction` -- given the
    item's own repo/worktree/branch, and a bounce only when *this task's own
    node* declares `on_base_changed` (not whatever runs after it)."""
    calls = []

    async def fake_mr_rebase(db, run_dirs, **kw):
        calls.append(kw)
        return "done"

    monkeypatch.setattr(dispatch._builtins, "mr_rebase", fake_mr_rebase)
    raw = {"id": "rebase", "kind": "builtin", "ref": "kraft.mr_rebase"}
    node = {"id": "draft_merge_request", "kind": "exec", "steps": [{"id": "s", "tasks": [raw]}]}
    if declared:
        node["on_base_changed"] = declared
    it = await item_on([node])

    assert await _dispatch_one(it) == "done"
    [kw] = calls
    row = it.row()
    assert (kw["repo"], kw["worktree"], kw["branch"]) == (
        row["repo"],
        str(it.repo),
        store.branch_for(row),
    )
    assert kw["has_rebase_bounce"] is bounce
    # Kraft-3llig review fix 1: dropped entirely, a hanging rebase (a slow
    # hook, a smudge/LFS filter) would hold the worker slot forever -- must
    # reach builtins.mr_rebase even when unset (None, no cap resolved here).
    assert "time_cap" in kw


async def test_an_in_place_rebase_that_clashes_is_a_checkout_stop(item_on, monkeypatch):
    """Never a failure a fix loop retries into: the person's checkout is theirs."""
    from kraft import inplace
    from kraft.executor.context import CHECKOUT_REFUSED
    from kraft.templates.environment import WorkItemTarget

    async def clash(*_, **__):
        raise inplace.AutostashClash("your edits to f clash", ["f"], "5ca1ab1e")

    monkeypatch.setattr(inplace, "rebase", clash)
    target = WorkItemTarget.for_repository("sample", in_place=True)
    it = await item_on(_rebase_chain(), target=target)

    assert await _dispatch_one(it) == CHECKOUT_REFUSED
    stop = it.events("work_item_needs_human")[-1]["payload"]
    assert (stop["kind"], stop["facts"]) == ("checkout", {"paths": ["f"], "stash": "5ca1ab1e"})
    assert [s["status"] for s in it.sessions()] == ["config_error"]
