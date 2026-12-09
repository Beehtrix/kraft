"""A workspace member's conflict at a forge task's own forced rebase -- the CI
wait's and the merge's (Kraft-4rz3o): the session ends `conflict` and raises
nothing, so the walk reads the member from its log and hands it to the
node's conflict handler as it does a member's pre-MR rebase conflict
(Kraft-uf9ul, tests/executor/test_door_conflict.py). The forge adapter runs
for real against a `FakeForge`; git is real."""

import json
from pathlib import Path

import pytest
from support.base_change import _sub, _with_handler
from support.harness import commit_all, entry_of, git, v1_node, write
from support.member_conflict import _BOTH, _IN_THE_MEMBER, _workspace_at
from support.workspace import repositories

from kraft import executor, store
from kraft import policy as _policy
from kraft.adapters import forge
from kraft.config import git_read
from kraft.executor import walk
from kraft.templates.models import RecoveryPlan


class _Pushes(forge.FakeForge):
    """A `FakeForge` that keeps each push's `(repo folder, head)`."""

    async def push(self, *, repo, branch):
        await super().push(repo=repo, branch=branch)
        self.heads.append((repo.name, git(repo, "rev-parse", branch)))


#: A member line `forge.run` writes, and the rebase line it follows.
_FAILED = "rebase onto develop failed: CONFLICT (content)\n"
_NAMED = forge.run.CONFLICT_MEMBER_LINE + json.dumps(
    {"member": "repos/pkg", "base": "develop", "paths": ["calc.py"]}
)


@pytest.mark.parametrize(
    ("logs", "member"),
    [
        ([f"{_FAILED}{_NAMED}\n"], True),
        # Only the second conflicted task's rebase was a member's.
        ([_FAILED, f"{_FAILED}{_NAMED}\n"], True),
        ([f"{_FAILED}{forge.run.CONFLICT_MEMBER_LINE}{{not json\n"], False),
        ([f'{_FAILED}{forge.run.CONFLICT_MEMBER_LINE}{{"member": "repos/pkg"}}\n'], False),
    ],
    ids=["one-task", "the-second-of-two-tasks", "not-json", "a-field-missing"],
)
async def test_the_walk_reads_a_members_conflict_from_its_forge_tasks_log(
    item_on, caplog, logs, member
):
    """`walk._member_conflict` rebuilds the member's `RebaseConflict` from any
    conflicted task's log. A member line it cannot read hands the conflict to
    the root's handler, and says so in the log."""
    it = await item_on([v1_node("n", tasks=[_sub("a"), _sub("b")])])
    node = it.chain.chain.nodes[0]
    tasks = list(node.tasks())[: len(logs)]
    for i, (task, text) in enumerate(zip(tasks, logs, strict=True)):
        _, log, _ = await it.session(f"s{i}", task.path, "conflict")
        Path(log).parent.mkdir(parents=True, exist_ok=True)
        Path(log).write_text(text)

    found = walk._member_conflict(it.database, it.id, node, tasks, [])

    read = (found.member, found.base, found.paths) if found else None
    assert read == (("repos/pkg", "develop", ("calc.py",)) if member else None)
    assert ("names a member Kraft cannot read" in caplog.text) is not member


#: The library's rebase-conflict resolver a retry lends (`LaunchContext.rebase_conflict_handler`).
_RESOLVER = RecoveryPlan.model_validate({"tasks": [_sub("resolve")]})

_LOOP = {"fix_loop": {"tasks": [{"id": "fix", "kind": "subprocess", "command": "true"}]}}


@pytest.mark.parametrize(
    ("target", "fields", "handler", "stop"),
    [
        ("mr.ci", _with_handler(), "resolves", None),
        ("mr.merge", _with_handler(), "resolves", None),
        ("mr.ci", _with_handler(), "fails", _BOTH),
        ("mr.merge", _with_handler(), "fails", _BOTH),
        # No handler declared: the conflict stop names the member's files.
        ("mr.ci", _LOOP, None, _BOTH),
        # A forced rebase that did not run in the member: no files, the member still named.
        ("mr.ci", _LOOP, None, "nothing-rebased"),
        # The merge's rebase was clean, and the forge still reads a conflict (Kraft-3stmj).
        ("mr.merge", _LOOP, None, "rebased-cleanly"),
        # With no fix loop it is a failed task's stop: only its cause names the member.
        ("mr.merge", {}, None, "rebased-cleanly"),
        # The only handler this ending reaches is a retry's lent resolver: one that moves
        # nothing resolves nothing.
        ("mr.merge", _LOOP, "does-not-rebase", "lent-rebased-cleanly"),
    ],
    ids=[
        "the-ci-wait",
        "the-merge",
        "the-ci-wait-handler-fails",
        "the-merge-handler-fails",
        "no-handler",
        "no-handler-nothing-rebased",
        "no-handler-the-merge-rebased-cleanly",
        "no-fix-loop-the-merge-rebased-cleanly",
        "a-lent-resolver-that-moves-nothing-the-merge-rebased-cleanly",
    ],
)
async def test_a_members_conflict_at_a_forge_tasks_rebase_goes_to_the_nodes_handler(
    database, run_dirs, tmp_path, script, monkeypatch, target, fields, handler, stop
):
    """The handler is briefed on the member -- its checkout, the item's branch
    there, its own base and its files -- and once it resolved it, the root
    points at the member's rebased head, the span restarts, and the rerun
    pushes that head (and merges it, at the merge). A handler that fails, or
    none, stops the item naming the member's files from the item's checkout."""
    it, member = await _workspace_at(database, run_dirs, tmp_path, fields, sync=target)
    branch = store.branch_for(it.row())
    fake = _Pushes(ci_states=["success"], mergeable=False, merge_detail="conflict")
    fake.heads = []
    await fake.open_mr(repo=member, branch=branch, base="develop", title="t", body="b")
    monkeypatch.setattr(forge.run, "resolve", lambda name: fake)
    if stop == "nothing-rebased":

        async def rebased_nothing(*_, **__):
            return None

        monkeypatch.setattr(forge.run._builtins, "mr_rebase_forced", rebased_nothing)
    clean = isinstance(stop, str) and stop.endswith("rebased-cleanly")
    if clean:

        async def already_on_its_base(worktree, *_, **__):
            git(worktree, "fetch", "-q", "origin")
            git(worktree, "rebase", "-q", "-X", "theirs", "origin/develop")
            return git(worktree, "rev-parse", "HEAD")

        monkeypatch.setattr(forge.run._builtins, "mr_rebase_forced", already_on_its_base)

    async def resolve(_row):
        _IN_THE_MEMBER[handler][0](it, member)
        # A forge reads the rebased head as mergeable again.
        fake.mergeable, fake.merge_detail = True, ""

    script.real = {"sync"}
    script.effects = {"resolve": resolve}
    script.plan = {"resolve": [_IN_THE_MEMBER[handler][1] if handler else "done"]}

    lent = stop == "lent-rebased-cleanly"
    ended = await executor.run_once(
        database,
        run_dirs,
        work_item_id=it.id,
        policy=_policy.Policy(loops={}, default=_policy.Cap(3, 3600), auto_escalate_stuck=False),
        launch=executor.LaunchContext(
            repo_entry=entry_of({"setup_command": "", "forge": "github"}),
            repositories=repositories(tmp_path, "pkg"),
            rebase_conflict_handler=(lambda _c, _r: _RESOLVER) if lent else None,
        ),
        conflict_fallback=lent,
    )

    status = "completed" if stop is None else "needs_human"
    assert (ended, it.status()) == (status, status)
    if handler is not None:
        note = script.steers["resolve"][0].take()
        assert "workspace member repos/pkg, not in the root" in note
        assert f"checked out at {member} on branch {branch}" in note
        assert "own base origin/develop" in note
        files = "(git named none)" if clean else "calc.py, notes.txt"
        assert f"in the member: {files}" in note
    if stop is None:
        [resolved] = it.events("rebase_conflict_resolved")
        assert resolved["payload"]["member"] == "repos/pkg"
        assert resolved["payload"]["files"] == _BOTH["unresolved"]
        head = git_read(member, "rev-parse", "HEAD")
        assert git_read(it.worktree, "rev-parse", "HEAD:repos/pkg") == head
        assert ("pkg", head) in fake.heads
        assert fake.merge_heads == ([head] if target == "mr.merge" else [])
        return
    assert not it.events("rebase_conflict_resolved")
    payload = it.events("work_item_needs_human")[-1]["payload"]
    named = stop != "nothing-rebased" and not clean
    assert ("repos/pkg/calc.py" in payload["reason"]) is named
    assert ("repos/pkg onto origin/develop" in payload["reason"]) is bool(fields)
    cause = "rebase onto develop was clean in workspace member repos/pkg, but the forge still"
    assert (cause in payload["reason"]) is clean
    assert ("finished without rebasing repos/pkg" in payload["reason"]) is lent
    nothing = {"resolved": [], "unresolved": []} if lent else None
    assert payload.get("facts") == (stop if named else nothing)
    assert it.row()["stop_kind"] == ("conflict" if fields else "failed")


async def test_a_workspace_roots_conflict_at_a_forge_tasks_rebase_stays_the_roots(
    database, run_dirs, tmp_path, script, monkeypatch
):
    """The negative of the member's: the workspace root's own forced rebase at
    the CI wait conflicts, its member mergeable. The root's log names no member,
    so the handler is briefed on the root's worktree, as before Kraft-4rz3o."""
    it, member = await _workspace_at(database, run_dirs, tmp_path, _with_handler(), sync="mr.ci")
    # The root's own origin, which the root's base and its source change are read against.
    git(tmp_path, "clone", "-q", "--bare", str(it.repo), str(tmp_path / "root-origin.git"))
    git(it.repo, "remote", "add", "origin", str(tmp_path / "root-origin.git"))
    write(it.worktree, "root.txt", "ours\n")
    commit_all(it.worktree, "the root changes root.txt")
    write(it.repo, "root.txt", "theirs\n")
    commit_all(it.repo, "the root's main changes it too")
    git(it.repo, "push", "-q", "origin", "main")

    class OnlyTheRoot(_Pushes):
        async def ci_status(self, *, repo, **kwargs):
            self.mergeable = repo == member
            return await super().ci_status(repo=repo, **kwargs)

    fake = OnlyTheRoot(ci_states=["success"], merge_detail="conflict")
    fake.heads = []
    monkeypatch.setattr(forge.run, "resolve", lambda name: fake)
    script.real = {"sync"}
    script.plan = {"resolve": ["failed"]}

    ended = await executor.run_once(
        database,
        run_dirs,
        work_item_id=it.id,
        policy=_policy.Policy(loops={}, default=_policy.Cap(3, 3600), auto_escalate_stuck=False),
        launch=executor.LaunchContext(
            repo_entry=entry_of({"setup_command": "", "forge": "github"}),
            repositories=repositories(tmp_path, "pkg"),
        ),
    )

    assert (ended, it.status()) == ("needs_human", "needs_human")
    note = script.steers["resolve"][0].take()
    assert "workspace member" not in note and str(it.worktree) in note
    reason = it.events("work_item_needs_human")[-1]["payload"]["reason"]
    assert "the conflict handler in node rebase could not resolve it" in reason
    assert "workspace member" not in reason
