"""A workspace work item's tasks: fan-out by repository and the policy each
repository runs under, and area setup before an area's test scope (Task 10).

Git is real (a root with one real submodule, `make_repo_with_submodule`); a
task's process is a spy wherever what it ran under is the question."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from support import worktree as wtree
from support.harness import NO_SETUP, commit_all, entry_of, make_repo, v1_chain, v1_task
from support.workspace import repositories, workspace_item

from kraft.executor import dispatch
from kraft.executor.context import LaunchContext
from kraft.policy import InstancePolicy, InstancePolicyInput, SandboxPolicy

_SANDBOX = SandboxPolicy(kind="docker", image="kraft/member:1")


def _policy(**override) -> InstancePolicy:
    base = InstancePolicy.from_input(InstancePolicyInput())
    return base.apply_template_override(override) if override else base


@pytest.fixture
def ran(monkeypatch):
    """Every subprocess task launch, as `(cwd, sandbox)`; each reports done."""
    calls: list[tuple[Path, dict | None]] = []

    async def run_task(db, run_dirs, *, cwd, sandbox=None, **_):
        calls.append((Path(cwd), sandbox))
        return "done"

    monkeypatch.setattr(dispatch._subprocess, "run_task", run_task)
    return calls


LAUNCH = LaunchContext(repo_entry=NO_SETUP, repositories={"ws": NO_SETUP, "pkg": NO_SETUP})


# ── fan-out (`task-may-explicitly-fan-out-by-repository`) ──


async def test_a_task_opting_in_runs_once_per_selected_repository_and_others_once(
    database, run_dirs, tmp_path, ran
):
    """Only `scope: each_repository` fans out -- once in each selected
    repository's own checkout, root first; a task that does not opt in runs
    once, in the assembled checkout (`workspace-tasks-have-an-assembled-
    checkout`)."""
    row, node, worktree = await workspace_item(
        database, run_dirs, tmp_path, [v1_task("each", scope="each_repository"), v1_task("once")]
    )
    each, once = node.tasks()

    assert (
        await dispatch.dispatch_node(database, run_dirs, each, node, row, worktree, launch=LAUNCH)
        == "done"
    )
    assert [cwd for cwd, _ in ran] == [worktree, worktree / "repos" / "pkg"]

    ran.clear()
    assert (
        await dispatch.dispatch_node(database, run_dirs, once, node, row, worktree, launch=LAUNCH)
        == "done"
    )
    assert [cwd for cwd, _ in ran] == [worktree]


async def test_a_fanned_out_run_is_told_its_repository_and_a_task_that_is_not_is_not(
    database, run_dirs, tmp_path, monkeypatch
):
    """A session records the repository it ran for (`worker_sessions.repository`),
    so a node's view can say where each run happened: the id of each selected
    repository, root first; no id for a task that runs once in the assembled
    checkout."""
    told: list[str | None] = []

    async def run_task(db, run_dirs, *, repository=None, **_):
        told.append(repository)
        return "done"

    monkeypatch.setattr(dispatch._subprocess, "run_task", run_task)
    row, node, worktree = await workspace_item(
        database, run_dirs, tmp_path, [v1_task("each", scope="each_repository"), v1_task("once")]
    )
    each, once = node.tasks()

    await dispatch.dispatch_node(database, run_dirs, each, node, row, worktree, launch=LAUNCH)
    assert told == ["ws", "pkg"]
    told.clear()
    await dispatch.dispatch_node(database, run_dirs, once, node, row, worktree, launch=LAUNCH)
    assert told == [None]


async def test_a_fanned_out_task_fails_when_any_repository_fails(
    database, run_dirs, tmp_path, monkeypatch
):
    statuses = iter(["done", "failed"])

    async def run_task(db, run_dirs, **_):
        return next(statuses)

    monkeypatch.setattr(dispatch._subprocess, "run_task", run_task)
    row, node, worktree = await workspace_item(
        database, run_dirs, tmp_path, [v1_task("each", scope="each_repository")]
    )
    (each,) = node.tasks()
    assert (
        await dispatch.dispatch_node(database, run_dirs, each, node, row, worktree, launch=LAUNCH)
        == "failed"
    )


async def test_each_repository_binds_its_own_task_and_the_checkout_binds_all(
    database, run_dirs, tmp_path, ran
):
    """Kraft-jc39p, at launch: a task fanned out to a member runs under that
    member's frozen policy, and the assembled checkout's task under the
    item's, the meet of them all. The sandbox is the one field that does not
    bind per repository: it wraps the whole item (Ruling 189), so the root's
    run is sandboxed by the member's too."""
    row, node, worktree = await workspace_item(
        database,
        run_dirs,
        tmp_path,
        [v1_task("each", scope="each_repository"), v1_task("once")],
        effective_policy=_policy(sandbox=_SANDBOX.model_dump()),
        repository_policies={"ws": _policy(), "pkg": _policy(sandbox=_SANDBOX.model_dump())},
    )
    each, once = node.tasks()
    # Sandboxed, a member is checked against the repository it came from.
    launch = LaunchContext(repo_entry=NO_SETUP, repositories=repositories(tmp_path, "pkg"))

    await dispatch.dispatch_node(database, run_dirs, each, node, row, worktree, launch=launch)
    await dispatch.dispatch_node(database, run_dirs, once, node, row, worktree, launch=launch)

    assert [sandbox for _, sandbox in ran] == [_SANDBOX.model_dump()] * 3


async def test_a_fanned_out_run_reads_its_own_repositorys_entry(database, run_dirs, tmp_path, ran):
    """A member's run is configured by the member's `repos.yaml` entry, never
    the root's. Its live sandbox wraps the whole item (Ruling 189), the
    root's run included."""
    row, node, worktree = await workspace_item(
        database, run_dirs, tmp_path, [v1_task("each", scope="each_repository")]
    )
    connected = str(repositories(tmp_path, "pkg")["pkg"].path)
    live = {"kind": "docker", "image": "member:live"}
    member = entry_of({"path": connected, "setup_command": "", "sandbox": live})
    launch = LaunchContext(repo_entry=NO_SETUP, repositories={"ws": NO_SETUP, "pkg": member})
    (each,) = node.tasks()

    await dispatch.dispatch_node(database, run_dirs, each, node, row, worktree, launch=launch)

    assert [sandbox for _, sandbox in ran] == [member.sandbox.model_dump()] * 2


# ── areas (`repository-area-can-declare-setup-and-test-scopes`) ──

_AREAS = {
    "setup_command": "",
    "test_scopes": [{"paths": ["src/**"], "command": "just test"}],
    "areas": {
        "python_api": {
            "paths": ["services/api/**"],
            "setup": "uv sync",
            "verification": {
                "test_scopes": [{"paths": ["services/api/**"], "command": "just test-api"}]
            },
        },
        "java_worker": {
            "paths": ["services/worker/**"],
            "setup": "./gradlew classes",
            "verification": {
                "test_scopes": [{"paths": ["services/worker/**"], "command": "./gradlew test"}]
            },
        },
    },
}


@pytest.fixture
def commands(monkeypatch):
    """Every command a verification task ran, in order; each reports done."""
    calls: list[list[str]] = []

    async def run_task(db, run_dirs, *, cmd, **_):
        calls.append(list(cmd))
        return "done"

    monkeypatch.setattr(dispatch._subprocess, "run_task", run_task)
    return calls


async def test_a_changed_path_in_an_area_runs_its_setup_then_its_scope(
    database, run_dirs, tmp_path, commands
):
    """An area's test scopes join the repository's in one table, selected by
    changed paths the same way; before an area's scope runs, its setup runs
    (`selected-test-scope-activates-its-area-setup`). No area is ever chosen
    at intake, so this one is "unexpected" in the requirement's sense, and is
    still set up and tested (`unexpected-area-changes-are-tested`); the area
    nothing changed is neither."""
    repo = make_repo(tmp_path)
    chain = v1_chain(
        [
            {
                "id": "v",
                "kind": "exec",
                "tasks": [
                    {"id": "t", "kind": "builtin", "ref": "kraft.verify_changed_test_scopes"}
                ],
            }
        ],
        repo=repo,
    )
    await wtree.make_item(database, repo, materialized_chain=chain.to_json())
    worktree = await wtree.ensure(database, run_dirs, repo)
    (worktree / "services" / "api").mkdir(parents=True)
    (worktree / "services" / "api" / "app.py").write_text("x = 1\n")
    commit_all(worktree, "touch the api area")
    row = database.read(lambda c: c.execute("SELECT * FROM work_items").fetchone())
    node = chain.chain.nodes[0]

    status = await dispatch.dispatch_node(
        database,
        run_dirs,
        next(iter(node.tasks())),
        node,
        row,
        worktree,
        launch=LaunchContext(repo_entry=entry_of(_AREAS)),
    )

    assert status == "done"
    assert commands == [["uv", "sync"], ["just", "test-api"]]
    # The round's picks are recorded before any of it ran: the setup ahead of its scope.
    picked = database.read(
        lambda c: c.execute(
            "SELECT payload FROM events WHERE type = 'test_scopes_selected'"
        ).fetchall()
    )
    assert [json.loads(r["payload"]) for r in picked] == [
        {
            "node_id": "v",
            "hook_point": "v.main.t",
            "repository": None,
            "round": 0,
            "commands": ["uv sync", "just test-api"],
            "targeted": {},
            "full_reason": None,
        }
    ]
