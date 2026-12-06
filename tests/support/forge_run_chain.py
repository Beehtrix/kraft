"""Helpers from `tests/adapters/forge/test_run_chain.py`, shared with the
test files that import them."""

from __future__ import annotations

from pathlib import Path

from adapters.forge.nodes import back_half

from kraft import builtins as _builtins
from kraft import store
from kraft.adapters import forge
from support.harness import entry_of, git, make_repo_with_submodule
from support.workspace import workspace_target

#: A repo that needs no preparation, on a forge. A V1 forge task always runs on
#: `backend: auto`, which reads the forge off the repo entry.
NO_SETUP = entry_of({"setup_command": ""})


RED = [(forge.FailedJob("test", "failed", "script_failure"),)]


async def _multi_repo_item(
    item_on, database, run_dirs, tmp_path, policy_name, *, sub="repos/pkg", select=True
):
    """A root with one submodule at `sub`, filed as a workspace item selecting
    it (unless `select=False`) under root-pointer policy `policy_name`, its
    worktree cut. Returns `(item, worktree, branch)`."""
    root, _ = make_repo_with_submodule(tmp_path, submodule_path=sub)
    target = workspace_target({"pkg": sub} if select else {}, root_pointer_policy=policy_name)
    it = await item_on(back_half(), repo=root, target=target)
    worktree = await _builtins.ensure_worktree(
        database, run_dirs, repo=str(root), work_item_id=it.id, repo_entry=NO_SETUP
    )
    return it, worktree, store.branch_for(it.row())


async def _run_task(
    database, run_dirs, it, worktree, branch, fake, monkeypatch, handler="open_mr", **kw
):
    monkeypatch.setattr(forge.run, "resolve", lambda name: fake)
    return await forge.run_task(
        database,
        run_dirs,
        session_id="s1",
        work_item_id=it.id,
        node_id=handler,
        hook_point=f"on.{handler}",
        handler=handler,
        backend="fake",
        repo=worktree,
        branch=branch,
        title="t",
        **kw,
    )


def _with_origin(tmp_path, it, worktree):
    """Give the item's root an origin: root source changes are read against
    `origin/<default>`, so with none, root always reads as "no changes"."""
    origin = tmp_path / "origin.git"
    root = Path(it.repo)
    git(tmp_path, "clone", "--bare", "-q", str(root), str(origin))
    git(root, "remote", "add", "origin", str(origin))
    git(worktree, "fetch", "-q", "origin")
