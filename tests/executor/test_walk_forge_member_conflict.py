"""A workspace member's conflict at a forge task's own forced rebase -- the CI
wait's and the merge's (Kraft-4rz3o): the session ends `conflict` and raises
nothing, so the walk reads the member from its log and hands it to the
node's conflict handler as it does a member's pre-MR rebase conflict
(Kraft-uf9ul, tests/executor/test_door_conflict.py). The forge adapter runs
for real against a `FakeForge`; git is real."""

import pytest
from support.base_change import _with_handler
from support.harness import entry_of, git
from support.member_conflict import _BOTH, _IN_THE_MEMBER, _workspace_at
from support.workspace import repositories

from kraft import executor, store
from kraft import policy as _policy
from kraft.adapters import forge
from kraft.config import git_read


class _Pushes(forge.FakeForge):
    """A `FakeForge` that keeps each push's `(repo folder, head)`."""

    async def push(self, *, repo, branch):
        await super().push(repo=repo, branch=branch)
        self.heads.append((repo.name, git(repo, "rev-parse", branch)))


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
    ],
    ids=[
        "the-ci-wait",
        "the-merge",
        "the-ci-wait-handler-fails",
        "the-merge-handler-fails",
        "no-handler",
        "no-handler-nothing-rebased",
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

    async def resolve(_row):
        _IN_THE_MEMBER[handler][0](it, member)
        # A forge reads the rebased head as mergeable again.
        fake.mergeable, fake.merge_detail = True, ""

    script.real = {"sync"}
    script.effects = {"resolve": resolve}
    script.plan = {"resolve": [_IN_THE_MEMBER[handler][1] if handler else "done"]}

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

    status = "completed" if stop is None else "needs_human"
    assert (ended, it.status()) == (status, status)
    if handler is not None:
        note = script.steers["resolve"][0].take()
        assert "workspace member repos/pkg, not in the root" in note
        assert f"checked out at {member} on branch {branch}" in note
        assert "own base origin/develop" in note
        assert "in the member: calc.py, notes.txt" in note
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
    named = stop != "nothing-rebased"
    assert ("repos/pkg/calc.py" in payload["reason"]) is named
    assert "repos/pkg onto origin/develop" in payload["reason"]
    assert payload.get("facts") == (stop if named else None)
    assert it.row()["stop_kind"] == "conflict"
