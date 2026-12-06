"""Helpers from `tests/executor/test_scopes.py`, shared with the
test files that import them."""

from kraft import executor, store
from kraft.executor import dispatch
from support.harness import commit_all, entry_of, git, write

_BUILTIN = {"id": "t", "kind": "builtin", "ref": "kraft.verify_changed_test_scopes"}


_FRONTEND = {"paths": ["frontend/**"], "command": "frontend-cmd"}


_BACKEND = {"paths": ["backend/**"], "command": "backend-cmd"}


def _verify(task=_BUILTIN, node_id="verify"):
    return [{"id": node_id, "kind": "exec", "tasks": [task]}]


async def _on_a_branch(item_on, repo):
    """An item on the builtin, its branch based at `repo`'s current HEAD."""
    it = await item_on(_verify())
    base = git(repo, "rev-parse", "HEAD")
    await it.database.write(lambda c: store.set_base_ref(c, it.id, base))
    return it


def _selected(it, round, scopes=(_FRONTEND, _BACKEND)):
    to_run, _ = dispatch._select_scopes(
        it.database,
        it.id,
        it.repo,
        "verify",
        "verify.main.t",
        round,
        entry_of({"test_scopes": list(scopes)}),
    )
    return [tuple(s["cmd"]) for s in to_run]


async def _dispatch(
    item_on,
    *,
    test_scopes,
    task=_BUILTIN,
    node_id="verify",
    wid="w1",
    test_command=None,
    changed: dict[str, str] | None = None,
    seed=None,
    round=0,
):
    """Dispatch the builtin once, on a repo whose own test scopes are
    `test_scopes`. Returns the status and the item.

    `changed` is a branch's one commit on top of its base: the base is pinned
    at the repo's HEAD, then each file is written and committed (`{}` pins the
    base and commits nothing). `seed(it)` runs after that, before the
    dispatch, at `round`."""
    it = await item_on(_verify(task, node_id), wid=wid)
    if changed is not None:
        base = git(it.repo, "rev-parse", "HEAD")
        await it.database.write(lambda c: store.set_base_ref(c, it.id, base))
        for name, body in changed.items():
            write(it.repo, name, body)
        if changed:
            commit_all(it.repo)
    if seed is not None:
        await seed(it)
    node = it.chain.chain.nodes[0]
    status = await dispatch.dispatch_node(
        it.database,
        it.run_dirs,
        node.steps[0].tasks[0],
        node,
        it.row(),
        it.repo,
        launch=executor.LaunchContext(
            repo_entry=entry_of(
                {"setup_command": "", "test_scopes": test_scopes, "test_command": test_command}
            ),
        ),
        round=round,
    )
    return status, it


_SRC = {"paths": ["src/**"], "command": "backend"}


_UI = {"paths": ["frontend/**"], "command": "frontend"}


async def _exited(it, rows, *, round=0):
    """Seed one exited session per `(sid, status, command, log text)` row, all
    at the builtin's own task path: one session per scope under one path."""
    for sid, status, command, log in rows:
        if log:
            (it.run_dirs.logs / f"{sid}.log").write_text(log)
        await it.session(
            sid, "verify.main.t", status, round=round, head_sha=f"sha-{round}", command=command
        )
