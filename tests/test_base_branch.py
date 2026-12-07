"""An item that names its base branch (Kraft-v9gbi): its worktree starts from
that branch, rebases onto it, and a base change is movement on it -- never on
the repository's default branch, which is what every item used before."""

import subprocess
import sys
from pathlib import Path

import pytest
from support import worktree as wtree
from support.harness import commit_all, entry_of, git, make_repo, own_files, v1_chain, write

from kraft import builtins as kraft_builtins
from kraft.config import base_ignore_args, git_read
from kraft.templates.environment import WorkItemTarget

_ONE_NODE = [
    {"id": "n", "kind": "exec", "tasks": [{"id": "t", "kind": "subprocess", "command": "true"}]}
]
#: A node that rebases itself (R11E-06): an `mr_rebase` task, and a span to
#: restart when that moves the base.
_REBASE = {"id": "rebase", "kind": "builtin", "ref": "kraft.mr_rebase"}
_RESTART = {"on_base_changed": {"restart_from": "m"}}


def _land(other, branch, name):
    """Commit `name` on `branch` in `other` and push it to origin; the new tip."""
    git(other, "checkout", "-q", branch)
    write(other, name, f"landed on {branch}\n")
    head = commit_all(other, f"{branch}: {name}")
    git(other, "push", "-q", "origin", branch)
    return head


@pytest.fixture
def origin(tmp_path):
    """`repo` (on `main`) pushed to a bare origin that also has `release`,
    which carries `release.txt` that `main` does not; plus `other`, a second
    clone through which commits land on origin but not in `repo`."""
    bare = tmp_path / "origin.git"
    git(tmp_path, "init", "--bare", "-q", "-b", "main", str(bare))
    repo = make_repo(tmp_path)
    git(repo, "remote", "add", "origin", str(bare))
    git(repo, "push", "-q", "-u", "origin", "main")
    other = tmp_path / "other"
    git(tmp_path, "clone", "-q", str(bare), str(other))
    git(other, "checkout", "-q", "-b", "release")
    _land(other, "release", "release.txt")
    return repo, other


def _item_on(database, repo, base_branch):
    target = WorkItemTarget.for_repository("target", base_branch=base_branch)
    chain = v1_chain(_ONE_NODE, repo=repo, target=target)
    return wtree.make_item(database, repo, materialized_chain=chain.to_json())


async def test_an_items_worktree_starts_from_its_base_branch(
    database, run_dirs, origin, monkeypatch
):
    """The fork point, and the ignore rules its attachments commit under."""
    repo, other = origin
    release = git_read(other, "rev-parse", "origin/release")
    committed_under = []
    monkeypatch.setattr(
        kraft_builtins, "_copy_attachments", lambda *args: committed_under.append(args[-1])
    )

    await _item_on(database, repo, "release")
    worktree = await wtree.ensure(database, run_dirs, repo)

    assert wtree.base_ref(database) == release
    assert (worktree / "release.txt").is_file()
    assert committed_under == ["release"]


_REFUSED = {
    "empty": "",
    "an-option": "-x",
    "a-range": "a..b",
    "a-reflog-expression": "@{upstream}",
    "at-alone": "@",
    "head": "HEAD",
    "a-space": "a b",
    "a-newline": "a\nb",
    "a-control-character": "a\x01b",
    "a-delete": "a\x7fb",
    "a-tilde": "a~1",
    "a-caret": "a^",
    "a-colon": "a:b",
    "a-question-mark": "a?",
    "a-star": "a*",
    "a-bracket": "a[b",
    "a-backslash": "a\\b",
    "a-leading-slash": "/a",
    "a-trailing-slash": "a/",
    "a-double-slash": "a//b",
    "a-trailing-dot": "a.",
    "a-component-starting-with-a-dot": "a/.b",
    "a-lock-component": "a.lock/b",
    "a-trailing-lock": "a.lock",
}
_ACCEPTED = {"plain": "release", "nested": "release/1.2", "dashes-and-dots": "v1.2-rc.1"}


def _git_accepts(name):
    """`git check-ref-format --branch`, the rules the model mirrors."""
    return (
        subprocess.run(
            ["git", "check-ref-format", "--branch", name], capture_output=True
        ).returncode
        == 0
    )


@pytest.mark.parametrize("name", list(_REFUSED.values()), ids=list(_REFUSED))
def test_a_target_refuses_a_base_branch_git_would_refuse(name):
    """Kraft-j4adz: the model is the guard whatever door built the target --
    intake, a rehydrated snapshot, a retry fork, a script -- and it refuses
    what `git check-ref-format --branch` refuses, a leading `-` included."""
    with pytest.raises(ValueError, match="base branch"):
        WorkItemTarget.for_repository("target", base_branch=name)
    # Stricter than git on one: `--branch` reads `@` as the current branch,
    # which is no name an item could target.
    assert not _git_accepts(name) or name == "@", "git takes it, so the model must"


@pytest.mark.parametrize("name", list(_ACCEPTED.values()), ids=list(_ACCEPTED))
def test_a_target_takes_a_base_branch_git_would_take(name):
    assert _git_accepts(name)
    assert WorkItemTarget.for_repository("target", base_branch=name).base_branch == name


def test_a_rehydrated_target_is_checked_too():
    """A snapshot carries no exemption: the rules run on validation, not in
    the constructor helpers."""
    raw = WorkItemTarget.for_repository("target").model_dump(mode="json")
    with pytest.raises(ValueError, match="base branch"):
        WorkItemTarget.model_validate({**raw, "base_branch": "a..b"})


@pytest.mark.parametrize(
    "base_branch, lands_on, moves",
    [
        ("release", "release", True),
        # A default-branch commit is not this item's base moving.
        ("release", "main", False),
        # An item that names nothing is on the default branch, as before.
        (None, "main", True),
    ],
    ids=["its-base-moved", "only-the-default-moved", "no-base-named-default-moved"],
)
async def test_the_pre_mr_rebase_follows_the_items_base_branch(
    database, run_dirs, origin, base_branch, lands_on, moves
):
    """`mr_rebase` is the base-change detection a node's `on_base_changed`
    keys off: it moves `base_ref` exactly when the item's own base moved."""
    repo, other = origin
    await _item_on(database, repo, base_branch)
    worktree = await wtree.ensure(database, run_dirs, repo)
    before = wtree.base_ref(database)
    landed = _land(other, lands_on, "moved.txt")

    await kraft_builtins.mr_rebase(
        database,
        run_dirs,
        session_id="s1",
        work_item_id="w1",
        node_id="n",
        hook_point="on.mr.rebase",
        round=0,
        repo=str(repo),
        worktree=str(worktree),
        branch=wtree.branch(database),
    )

    assert wtree.base_ref(database) == (landed if moves else before)
    assert (worktree / "moved.txt").is_file() is moves


async def test_the_base_branch_names_the_items_own_repository_or_its_default(
    database, run_dirs, origin
):
    repo, _other = origin
    await _item_on(database, repo, "release")
    await wtree.make_item(database, repo, wid="legacy")

    assert await kraft_builtins.base_branch(database, "w1", repo) == "release"
    assert await kraft_builtins.base_branch(database, "legacy", repo) == "main"


@pytest.mark.parametrize("rule", [b"release-only/\n", b"caf\xe9-only/\n"], ids=["utf-8", "latin-1"])
def test_the_ignore_rules_come_from_the_items_base_branch(origin, rule):
    """A rule the base branch gained after the worktree was cut still binds
    it -- the base's, not `main`'s, which an item on `release` never merges
    into. Byte for byte (R11s-01): a rule naming a path that is not UTF-8
    still names that path, not one with a replacement character."""
    repo, other = origin
    git(other, "checkout", "-q", "release")
    (other / ".gitignore").write_bytes(rule)
    commit_all(other, "ignore release-only")
    git(other, "push", "-q", "origin", "release")
    git(repo, "fetch", "-q", "origin")

    with base_ignore_args(repo, "release") as args:
        rules = Path(args[1].split("=", 1)[1]).read_bytes()
    assert rules == rule
    with base_ignore_args(repo, "main") as args:
        assert args == []


@pytest.mark.parametrize(
    ("node", "rebased"),
    [("spec", ["release"]), ("merge_request_feedback", ["release"])],
    ids=["onto-the-base", "before-a-node-that-only-declares-on_base_changed"],
)
@pytest.mark.parametrize("door, stopped", [("retry", "needs_human"), ("resume", "paused")])
def test_a_door_rebases_a_stopped_item_onto_its_base_branch(
    client, origin, monkeypatch, door, stopped, node, rebased
):
    """`/retry` and `/resume` rebase the worktree before the walk: onto the
    item's base branch, like every other rebase. Also before the default
    chain's `merge_request_feedback`, which declares `on_base_changed` but
    has no rebase of its own to leave it to (R11E-06; the self-retry test
    below has the node that does)."""
    from support.api import _force_node

    from kraft import executor

    repo, _other = origin
    bases = []

    async def refresh(*_args, base, **_kwargs):
        bases.append(base)

    async def walk(*_args, **_kwargs):
        return "completed"

    monkeypatch.setattr(kraft_builtins, "refresh_worktree_base", refresh)
    monkeypatch.setattr(executor, door if door == "retry" else "run", walk)
    r = client.post(
        "/api/work-items",
        json={"title": "t", "repo": str(repo), "autostart": False, "base_branch": "release"},
    )
    _force_node(r.json()["id"], node, stopped)

    assert client.post(f"/api/work-items/{r.json()['id']}/{door}", json={}).status_code == 200
    assert bases == rebased


@pytest.mark.parametrize(
    ("chain", "child", "rebased"),
    [
        (_ONE_NODE, False, ["release"]),
        ([{**_ONE_NODE[0], "id": "m"}, {**_ONE_NODE[0], **_RESTART}], False, ["release"]),
        (
            [{**_ONE_NODE[0], "id": "m"}, {**_ONE_NODE[0], **_RESTART, "tasks": [_REBASE]}],
            False,
            [],
        ),
        (_ONE_NODE, True, []),
    ],
    ids=[
        "onto-the-base",
        "before-a-node-that-only-declares-on_base_changed",
        "not-before-a-node-that-rebases-itself",
        "not-a-slices-child-which-stays-on-its-fork-commit",
    ],
)
async def test_an_escalations_self_retry_rebases_onto_the_items_base_branch(
    item_on, run_dirs, repo, monkeypatch, chain, child, rebased
):
    from kraft import events, store
    from kraft.executor import gates

    bases = []

    async def refresh(*_args, base, **_kwargs):
        bases.append(base)

    async def walk(*_args, **_kwargs):
        return "completed"

    monkeypatch.setattr(kraft_builtins, "refresh_worktree_base", refresh)
    # The module, not `kraft.executor.retry`, which the package rebinds to
    # the function.
    monkeypatch.setattr(sys.modules["kraft.executor.retry"], "retry", walk)
    target = WorkItemTarget.for_repository("target", base_branch="release")
    it = await item_on(chain, "n", target=target)
    if child:
        await it.database.write(
            lambda c: c.execute(
                "UPDATE work_items SET parent_id = 'p', slice_key = '1' WHERE id = ?", (it.id,)
            )
        )
    await it.database.write(
        lambda c: store.mark_needs_human(c, it.id, "n", "stuck", stuck=True, kind="stuck")
    )
    cursor = it.events()[-1]["seq"]
    request = {"node_id": "n", "key": None, "gate_key": None, "steer": None}
    await it.database.write(
        lambda c: events.append(c, it.id, "work_item_self_retry_requested", request)
    )

    await gates.resume_after_escalation(it.database, run_dirs, work_item_id=it.id, cursor=cursor)

    assert bases == rebased


@pytest.mark.parametrize(
    ("error", "kind"),
    [
        (RuntimeError("could not fetch origin"), "infra"),
        # Kraft-fese8: a conflict rides into the retry as one, and stops as
        # one -- no library resolver for an escalation's own retry.
        (kraft_builtins.RebaseConflict("rebase failed for x", ("a.md",)), "conflict"),
    ],
    ids=["a-fetch-failure", "a-conflict"],
)
async def test_an_escalations_self_retry_that_cannot_rebase_stops_infra(
    item_on, run_dirs, repo, monkeypatch, error, kind
):
    """The self-retry's own `RuntimeError` catch (`executor.gates.resume_after_escalation`,
    distinct from `api.routes.lifecycle`'s `/resume`/`/retry` doors): a git
    failure here is outside the code too, so it is `infra`, not the generic
    `failed`. A rebase conflict is a `conflict` stop instead."""
    from kraft import events, store
    from kraft.executor import gates

    async def refresh(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(kraft_builtins, "refresh_worktree_base", refresh)
    it = await item_on(_ONE_NODE, "n")
    await it.database.write(
        lambda c: store.mark_needs_human(c, it.id, "n", "stuck", stuck=True, kind="stuck")
    )
    cursor = it.events()[-1]["seq"]
    request = {"node_id": "n", "key": None, "gate_key": None, "steer": None}
    await it.database.write(
        lambda c: events.append(c, it.id, "work_item_self_retry_requested", request)
    )

    result = await gates.resume_after_escalation(
        it.database, run_dirs, work_item_id=it.id, cursor=cursor
    )

    assert result == "needs_human"
    assert it.status() == "needs_human"
    assert it.row()["stop_kind"] == kind


async def test_the_straggler_sweep_runs_under_the_items_base_branch(item_on, tmp_path, monkeypatch):
    """The restore and the sweep after an agent task read the ignore rules of
    the item's base branch, the one its merge request lands on."""
    from support.harness import fake_harness_home

    from kraft.executor import LaunchContext, dispatch

    bases = []

    async def agent(_db, _rd, **_kw):
        return "done"

    async def commit_stragglers(_worktree, *, branch, base, message, mounts=(), identity=None):
        bases.append(("sweep", base))

    monkeypatch.setattr(dispatch._agent, "run_agent_task", agent)
    monkeypatch.setattr(
        dispatch._builtins, "restore_branch", lambda _w, _b, base: bases.append(("restore", base))
    )
    monkeypatch.setattr(dispatch._forge, "commit_stragglers", commit_stragglers)
    fake_harness_home(tmp_path, [sys.executable, "-c", ""])
    task = {"id": "t", "kind": "agent", "harness": "fake", "prompt": "do the work"}
    target = WorkItemTarget.for_repository("target", base_branch="release")
    it = await item_on([{"id": "n", "kind": "exec", "tasks": [task]}], target=target)
    node = it.chain.chain.nodes[0]

    status = await dispatch.dispatch_node(
        it.database,
        it.run_dirs,
        node.steps[0].tasks[0],
        node,
        it.row(),
        it.repo,
        launch=LaunchContext(repo_entry=entry_of({"setup_command": ""})),
    )

    assert status == "done"
    assert bases == [("restore", "release"), ("sweep", "release")]


@pytest.mark.parametrize("fetched_before", [False, True], ids=["never-fetched", "fetched-before"])
async def test_a_base_branch_gone_from_origin_is_a_stop_naming_it(
    database, run_dirs, origin, fetched_before
):
    """Kraft-wz6vz: an item can sit paused for days after intake checked its
    branch. If origin has since lost it, the worktree must not quietly fork
    from whatever the checkout has on it -- nor from a copy of a branch that
    no longer exists -- but stop and name the branch."""
    repo, other = origin
    if fetched_before:
        git(repo, "fetch", "-q", "origin", "release:refs/remotes/origin/release")
    git(other, "push", "-q", "origin", "--delete", "release")
    await _item_on(database, repo, "release")

    with pytest.raises(kraft_builtins.BaseBranchMissing, match="base branch 'release'"):
        await wtree.ensure(database, run_dirs, repo)

    assert not (run_dirs.worktrees / "w1").exists(), "nothing was cut from a wrong base"


async def test_the_pre_mr_rebase_onto_a_vanished_base_is_a_config_stop(database, run_dirs, origin):
    """A stop for a person, never a failure a fix loop would retry into."""
    repo, other = origin
    await _item_on(database, repo, "release")
    worktree = await wtree.ensure(database, run_dirs, repo)
    git(other, "push", "-q", "origin", "--delete", "release")

    status = await kraft_builtins.mr_rebase(
        database,
        run_dirs,
        session_id="s1",
        work_item_id="w1",
        node_id="n",
        hook_point="on.mr.rebase",
        round=0,
        repo=str(repo),
        worktree=str(worktree),
        branch=wtree.branch(database),
    )

    assert status == "config_error"
    assert "base branch 'release'" in own_files(run_dirs, "s1").log.read_text()


@pytest.mark.parametrize("on_item_branch", [False, True], ids=["on-main", "on-an-items-branch"])
def test_the_base_fallback_reads_the_default_branch_ref_not_head(repo, on_item_branch):
    """An item that named nothing, with no origin, starts from the checkout's
    `main` -- not from its HEAD, which an in-place item may have left on its
    own branch with unmerged work (base-prefers-the-default-branch-ref-over-head)."""
    import asyncio

    main = git_read(repo, "rev-parse", "main")
    if on_item_branch:
        git(repo, "checkout", "-q", "-b", "kraft/x")
        write(repo, "x.txt", "unmerged\n")
        commit_all(repo, "the item's work")

    assert asyncio.run(kraft_builtins.upstream_head(repo, "main")) == main
