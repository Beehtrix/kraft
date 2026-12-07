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
from support.dispatch import _dispatch_one
from support.harness import IN_PLACE, NO_SETUP_LAUNCH, commit_all, entry_of, git

from kraft import builtins as kraft_builtins
from kraft import events, inplace, store
from kraft.config import git_read
from kraft.executor import dispatch
from kraft.vocab import ChainEvent, GateEvent


def _rebase_chain():
    raw = {"id": "rebase", "kind": "builtin", "ref": "kraft.mr_rebase"}
    return [{"id": "draft_merge_request", "kind": "exec", "steps": [{"id": "s", "tasks": [raw]}]}]


_COMPLETED = (ChainEvent.NODE_COMPLETED, {"node_id": "draft_merge_request"})
_REJECTED = (
    GateEvent.REJECTED,
    {"gate": "final_review", "note": "rebase", "node": "implementation", "by": "human"},
)
_ANOTHER_COMPLETED = (ChainEvent.NODE_COMPLETED, {"node_id": "implementation"})


async def _pushed_item(item_on, run_dirs, repo, in_place: bool):
    """An item whose branch holds a commit of its own and is pushed to
    origin, then origin's main moves on: `(item, folder, branch)`, the folder
    `mr_rebase` runs in (the worktree, or in place the person's checkout, on
    `main`)."""
    origin = run_dirs.base / "origin.git"
    git(repo, "init", "-q", "--bare", "-b", "main", str(origin))
    git(repo, "remote", "add", "origin", str(origin))
    git(repo, "push", "-q", "-u", "origin", "main")
    if in_place:
        it = await item_on(_rebase_chain(), repo=repo, target=IN_PLACE)
        await inplace.prepare(it.database, run_dirs, it.row(), base="main")
        folder = repo
        git(repo, "checkout", "-q", store.branch_for(it.row()))
    else:
        it = await item_on(_rebase_chain(), repo=repo)
        folder = await kraft_builtins.ensure_worktree(
            it.database,
            run_dirs,
            repo=str(repo),
            work_item_id=it.id,
            repo_entry=entry_of({"setup_command": ""}),
        )
    branch = store.branch_for(it.row())
    (folder / "work.txt").write_text("the item's work\n")
    commit_all(folder, "the item's work")
    git(folder, "push", "-q", "origin", branch)
    # Origin's main moves on after the push: something to rebase onto, if the
    # guard does not stop it. Pushed from a branch of its own, so the person's
    # `main` stays where it was.
    git(repo, "checkout", "-q", "-b", "upstream", "main")
    (repo / "moved.txt").write_text("moved on\n")
    commit_all(repo, "moved on")
    git(repo, "push", "-q", "origin", "upstream:main")
    git(repo, "checkout", "-q", "main")
    git(repo, "branch", "-q", "-D", "upstream")
    return it, folder, branch


@pytest.mark.parametrize(
    ("history", "in_place", "rebased"),
    [
        ((), False, False),
        ((_REJECTED,), False, False),
        ((_COMPLETED, _REJECTED), False, True),
        ((_COMPLETED, _REJECTED, _ANOTHER_COMPLETED), False, True),
        ((_COMPLETED, _REJECTED, _COMPLETED), False, False),
        ((_COMPLETED, _REJECTED), True, True),
    ],
    ids=[
        "crashed-retry",
        "never-completed-after-an-earlier-rejection",
        "after-a-gate-rejection",
        "another-node-completed-since",
        "rejection-already-run",
        "in-place-after-a-gate-rejection",
    ],
)
async def test_a_pushed_branch_is_rebased_on_re_entry_only_after_a_gate_rejection(
    item_on, run_dirs, repo, history, in_place, rebased
):
    """`refresh_worktree_base`'s pushed-branch guard, reached for real through
    this binding. `draft_merge_request` re-entered with its branch already on
    origin after any gate rejection since the node last completed (a rejected
    review walking back, whichever node it re-entered at) rebases onto origin's
    moved main, in place too, and persists it as `base_ref` (Kraft-79qf5);
    `_push`'s lease guards a person's commits. With no such rejection it does
    not force-rewrite the branch: a crashed `open` retried, a node that never
    completed (its first run crashed after the push), or a rejection whose
    re-run already went through."""
    it, folder, branch = await _pushed_item(item_on, run_dirs, repo, in_place)
    before = git_read(repo, "rev-parse", branch)
    before_base_ref = it.row()["base_ref"]
    for kind, payload in history:
        await it.database.write(lambda c, k=kind, p=payload: events.append(c, it.id, k, p))

    node = it.chain.chain.nodes[0]
    status = await dispatch.dispatch_node(
        it.database,
        it.run_dirs,
        node.steps[0].tasks[0],
        node,
        it.row(),
        folder,
        launch=NO_SETUP_LAUNCH,
    )

    assert status == "done"
    main = git_read(repo, "rev-parse", "refs/remotes/origin/main")
    if rebased:
        assert git_read(repo, "rev-parse", f"{branch}~1") == main
        assert git_read(repo, "log", "-1", "--format=%s", branch) == "the item's work"
        assert git_read(repo, "show", f"{branch}:work.txt") == "the item's work"
        assert it.row()["base_ref"] == main
    else:
        assert git_read(repo, "rev-parse", branch) == before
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


async def test_a_retrys_forced_refresh_rebases_the_pushed_branch(item_on, run_dirs, repo):
    """Kraft-fa14l: the retry door's `refresh_base(..., force=True)`, for a
    conflict stop the walk would lend the resolver, rebases a branch already
    pushed onto origin's moved main, for real; the unforced refresh skips it."""
    from types import SimpleNamespace

    from kraft.api.routes import lifecycle

    it, folder, branch = await _pushed_item(item_on, run_dirs, repo, in_place=False)
    state = SimpleNamespace(db=it.database, run_dirs=run_dirs, tasks={}, policy=None)
    request = SimpleNamespace(app=SimpleNamespace(state=state))
    before = git_read(repo, "rev-parse", branch)
    node = "draft_merge_request"

    assert await lifecycle.refresh_base(request, it.id, it.row(), node) is None
    assert git_read(repo, "rev-parse", branch) == before
    main = await lifecycle.refresh_base(request, it.id, it.row(), node, force=True)

    assert main == git_read(repo, "rev-parse", "refs/remotes/origin/main")
    assert git_read(repo, "rev-parse", f"{branch}~1") == main
    assert git_read(repo, "show", f"{branch}:work.txt") == "the item's work"
