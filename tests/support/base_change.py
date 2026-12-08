"""Chains and worktree states the `on_base_changed` tests share: a node that
rebases, its conflict handler, an upstream that moves and a staged conflict
(tests/executor/test_base_change.py, tests/executor/test_door_conflict.py)."""

import shlex
import subprocess

from support.harness import commit_all, v1_node


def _sub(task_id):
    return {"id": task_id, "kind": "subprocess", "command": shlex.join(["true"])}


def _sync(target="mr.sync"):
    return {"id": "sync", "kind": "forge", "target": target}


def _chain(sync="mr.sync", **rebase_fields):
    """verify (with a fix loop) -> rebase (sync, a forge task on `sync`, then
    open) -> publish."""
    steps = [{"id": "sync", "tasks": [_sync(sync)]}, {"id": "open", "tasks": [_sub("open")]}]
    return [
        v1_node("verify", tasks=[_sub("check")], fix_loop={"tasks": [_sub("fix")]}),
        v1_node("rebase", steps=steps, **rebase_fields),
        v1_node("publish", tasks=[_sub("publish")]),
    ]


def _with_handler():
    return {
        "on_base_changed": {
            "restart_from": "verify",
            "on_conflict": {"tasks": [_sub("resolve")]},
        }
    }


async def _upstream_moves(it) -> str:
    """A commit lands on the repo the worktree was cut from; its sha."""
    (it.repo / "upstream.txt").write_text("landed upstream\n")
    return commit_all(it.repo, "landed upstream")


def _unmerge(repo, path, ours, theirs):
    """Stage `path` as a real git conflict (unmerged stages 2/3), the way an
    aborted merge or rebase leaves it -- no actual merge needed."""
    (repo / path).write_text(ours)

    def _blob(content):
        return subprocess.run(
            ["git", "hash-object", "-w", "--stdin"],
            cwd=repo,
            input=content,
            capture_output=True,
            text=True,
        ).stdout.strip()

    index_info = f"100644 {_blob(ours)} 2\t{path}\n100644 {_blob(theirs)} 3\t{path}\n"
    subprocess.run(
        ["git", "update-index", "--index-info"], cwd=repo, input=index_info, text=True, check=True
    )


def _gated(*gates, **rebase_fields):
    """`_chain` with approvable gates (`review`, unless named) between `verify`
    and `rebase`, inside the span a restart from `verify` reruns."""
    verify, rebase, publish = _chain(**rebase_fields)
    return [verify, *(v1_node(g, "gate") for g in gates or ("review",)), rebase, publish]


async def _prepared(it):
    """The worktree cut and its base recorded, as the walk that stopped at the
    door left them."""
    from kraft import builtins

    await builtins.ensure_worktree(
        it.database, it.run_dirs, repo=str(it.repo), work_item_id=it.id, repo_entry=None
    )
