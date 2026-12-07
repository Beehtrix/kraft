"""Forge nodes walked through the executor: the back half of a chain
(open_mr -> mr_checks -> merge -> post_merge_watch), multi-repo items, the
CI fix loop, and the merge-time conflict rebase. `forge.run.resolve` answers
a `FakeForge`; git is real."""

from __future__ import annotations

import shlex
from pathlib import Path

import pytest
from support.forge_run_chain import RED, _multi_repo_item, _run_task, _with_origin
from support.harness import (
    ALLOW_FILE,
    NO_SETUP,
    commit_all,
    connect_repo,
    entry_of,
    git,
    isolated_bd,
    own_files,
    v1_resolved,
    write,
)
from support.workspace import workspace_item

from kraft import builtins as _builtins
from kraft import events, executor, policy, store
from kraft.adapters import forge

from .nodes import back_half, forge_node

ON_A_FORGE = entry_of({"setup_command": "", "forge": "github"})


def _policy(tmp_path, text: str):
    path = tmp_path / "policy.yaml"
    path.write_text(text)
    return policy.load_policy(path)


@pytest.fixture
def walk(database, run_dirs, monkeypatch):
    """`await walk(fake, item, entry=ON_A_FORGE, policy=None)`: `executor.run`
    on `item` with `resolve` answering `fake`. Returns the run's status."""

    async def go(fake, it, *, entry=ON_A_FORGE, pol=None):
        monkeypatch.setattr(forge.run, "resolve", lambda name: fake)
        return await executor.run(
            database,
            run_dirs,
            work_item_id=it.id,
            policy=pol,
            launch=executor.LaunchContext(repo_entry=entry),
        )

    return go


class _RecordingForge(forge.FakeForge):
    """Records the cwd each `open_mr` ran in."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.cwds: list[Path] = []

    async def open_mr(self, *, repo, branch, base, title, body, meta=None, check_clean=True):
        self.cwds.append(Path(repo))
        return await super().open_mr(
            repo=repo,
            branch=branch,
            base=base,
            title=title,
            body=body,
            meta=meta,
            check_clean=check_clean,
        )


@pytest.mark.parametrize(
    "ci, entry, expected, opened, merged",
    [
        # open_mr -> ci_poll -> merge. This whole stretch was builtin:noop.
        ({"ci_states": ["success"]}, ON_A_FORGE, "completed", True, [1]),
        # The repo's forge has to reach the node: without it every node of a
        # `backend: auto` chain fails on a repo whose forge is recorded fine.
        (
            {"ci_states": ["success"]},
            entry_of({"setup_command": "", "forge": "gitlab"}),
            "completed",
            True,
            [1],
        ),
        # The one that matters: a failed pipeline must never reach merge.
        ({"ci_states": ["failed"], "ci_failed_jobs": RED}, ON_A_FORGE, "needs_human", True, []),
        # A repo Kraft holds no forge for: `auto` fails the node rather than
        # guessing a CLI.
        ({"ci_states": ["success"]}, NO_SETUP, "needs_human", False, []),
    ],
    ids=["green-github", "green-gitlab", "red-pipeline-stops-before-merge", "no-forge-recorded"],
)
async def test_the_back_half_walks_to_merge_only_on_a_green_pipeline(
    walk, item_on, ci, entry, expected, opened, merged
):
    fake = _RecordingForge(**ci)

    assert await walk(fake, await item_on(back_half()), entry=entry) == expected

    assert bool(fake.opened) is opened
    assert fake.merged == merged
    # `glab mr create` uses the *current branch* of its cwd. Run from the main
    # repo, that is whatever the human has checked out -- not kraft/<id>.
    assert all("worktrees" in str(cwd) for cwd in fake.cwds), fake.cwds


async def test_an_implementation_that_committed_nothing_stops_before_any_merge_request(
    walk, item_on, database, run_dirs, repo, tmp_path
):
    """Kraft-vz8e: the worker committed nothing, `open_mr` opened an empty
    MR anyway, and `mr_checks` waited out its cap on CI that never ran. The
    item stops at `open_mr` for a human, naming why, with nothing opened."""
    git(tmp_path, "clone", "--bare", "-q", str(repo), str(tmp_path / "o.git"))
    git(repo, "remote", "add", "origin", str(tmp_path / "o.git"))
    it = await item_on([forge_node("open_mr", "mr.open_draft"), forge_node("mr_checks", "mr.ci")])
    await _builtins.ensure_worktree(
        database, run_dirs, repo=str(repo), work_item_id=it.id, repo_entry=NO_SETUP
    )
    fake = forge.FakeForge(ci_states=["success"])

    assert await walk(fake, it) == "needs_human"

    assert not fake.opened and not fake.pushed
    assert not it.sessions("mr_checks"), "mr_checks must never wait on an empty merge request"
    (stop,) = it.events("work_item_needs_human")
    assert stop["payload"]["node_id"] == "open_mr"
    assert "has no commits beyond origin/main" in stop["payload"]["reason"]


async def test_the_executor_hands_the_task_s_resolved_wait_to_the_forge(walk, item_on, monkeypatch):
    """A task's `wait:` reaches `run_task` resolved (`ForgeTask.wait_bounds`):
    the authored timeout and initial interval, and the default maximum it
    left unsaid. Read off the adapter call rather than inferred."""
    from kraft.templates.models import WaitBounds

    fake = forge.FakeForge(ci_states=["pending", "success"])
    seen: list[dict] = []
    real = forge.run_task

    async def spy(*a, **kw):
        seen.append(kw)
        return await real(*a, **kw)

    monkeypatch.setattr("kraft.executor.dispatch._forge.run_task", spy)
    chain = back_half(wait={"timeout": "5m", "polling": {"initial_interval": "30s"}})

    assert await walk(fake, await item_on(chain)) == "waiting"

    assert fake.opened and fake.merged == [], "a pipeline still pending must not reach merge"
    ci = next(kw for kw in seen if kw["handler"] == "ci_poll")
    assert ci["wait"] == WaitBounds.from_seconds(timeout=300, initial=30, maximum=300)
    opened = next(kw for kw in seen if kw["handler"] == "open_mr")
    assert opened["wait"] is None, "opening a draft is not a wait"


async def test_post_merge_watch_delays_completion_and_bead_close_until_it_runs(
    bd, database, run_dirs, repo, tmp_path, monkeypatch
):
    """Kraft-43kw: `work_item_completed` and the bead close land after
    `post_merge_watch`'s own `node_completed`, not after `merge`'s. The item
    commits a change first: a bead closes only on one (Kraft-iaou3)."""
    fake = forge.FakeForge(ci_states=["success"])
    monkeypatch.setattr(forge.run, "resolve", lambda name: fake)
    tracker = isolated_bd(tmp_path)
    edit = "echo '# x' >> calc.py && git commit -qam edit"
    implement = {
        "id": "implementation",
        "kind": "exec",
        "tasks": [{"id": "edit", "kind": "subprocess", "command": f"sh -c {shlex.quote(edit)}"}],
    }
    forge_half = [
        forge_node("open_mr", "mr.open_draft"),
        forge_node("mr_checks", "mr.ci"),
        forge_node("merge", "mr.merge"),
        forge_node("post_merge_watch", "mr.post_merge_ci"),
    ]
    wid = await executor.intake(
        database,
        run_dirs,
        title="watch after merge",
        repo=str(repo),
        chain=v1_resolved([implement, *forge_half]),
        bd_cwd=str(tracker),
    )

    result = await executor.run(
        database,
        run_dirs,
        work_item_id=wid,
        bd_cwd=str(tracker),
        launch=executor.LaunchContext(repo_entry=ON_A_FORGE),
    )

    assert result == "completed"
    it_row = database.read(
        lambda c: c.execute("SELECT * FROM work_items WHERE id = ?", (wid,)).fetchone()
    )
    assert it_row["status"] == "completed"
    evts = database.read(lambda c: events.read_after(c, 0, wid))
    nodes = [e["payload"]["node_id"] for e in evts if e["type"] == "node_completed"]
    assert nodes == ["implementation", "open_mr", "mr_checks", "merge", "post_merge_watch"]
    assert evts[-1]["type"] == "work_item_completed"
    assert bd.status(it_row["bead_id"], cwd=tracker) == "closed"


async def test_ci_fix_loop_stops_for_waiting_on_the_repairs_re_measure(walk, item_on, tmp_path):
    """`recover_node`'s re-measure calls `on.ci.poll` again, and a repaired
    head's pipeline being merely `pending` is the *routine* case: a
    metadata-only repair touches nothing CI runs against. Handing WAITING to
    the fix-cycle machinery would spend a paid fix cycle on a pipeline that
    has not even settled. The repair and fix are `true` stand-ins."""
    node = forge_node("mr_checks", "mr.ci")
    node["on_failure"] = {"tasks": [{"id": "repair", "kind": "subprocess", "command": "true"}]}
    node["fix_loop"] = {"tasks": [{"id": "fix", "kind": "subprocess", "command": "true"}]}
    fake = forge.FakeForge(ci_states=["failed", "pending"], ci_failed_jobs=RED * 2)
    pol = _policy(
        tmp_path,
        "loops:\n  mr_checks.fix_loop: { attempts: 3, wall_clock_s: 3600 }\n"
        "default: { attempts: 3, wall_clock_s: 3600 }\n",
    )
    it = await item_on([node])

    assert await walk(fake, it, pol=pol) == "waiting"

    assert not it.events("fix_cycle_started"), "a paid fix cycle on an unsettled pipeline"
    assert it.status() == "waiting"


async def test_ci_poll_stops_for_a_human_on_a_real_rebase_conflict(
    walk, item_on, database, run_dirs, repo, tmp_path, monkeypatch
):
    """The worktree's branch and origin each edit the same line of `calc.py`,
    so `ci_poll`'s forced rebase itself conflicts -- the fixture shape
    `test_refresh_worktree_base_raises_and_aborts_on_conflict` pins for
    `refresh_worktree_base` alone, driven through the whole node. With no
    `fix_loop`/`on_failure`, `walk_node` stops for a human; `base_ref` is
    never touched. The node declares no `on_base_changed.on_conflict`, so the
    conflict is an ordinary task failure (`rebase-conflict-requires-explicit-
    handler`; the handler's own path is tests/executor/test_base_change.py)."""
    monkeypatch.delenv("KRAFT_FAKE_AGENT", raising=False)
    write(repo, ".gitignore", ".engineering/\n")
    commit_all(repo, "gitignore .engineering")
    verify = {
        "id": "verify",
        "kind": "exec",
        "tasks": [{"id": "suite", "kind": "subprocess", "command": "true"}],
    }
    it = await item_on([verify, forge_node("mr_checks", "mr.ci")])
    worktree = await _builtins.ensure_worktree(
        database, run_dirs, repo=str(repo), work_item_id=it.id, repo_entry=NO_SETUP
    )
    original_base = it.row()["base_ref"]
    write(worktree, "calc.py", "def add(a, b):\n    return a - b - 1  # bug: should be +\n")
    commit_all(worktree)
    write(repo, "calc.py", "def add(a, b):\n    return a - b - 2  # bug: should be +\n")
    commit_all(repo)
    fake = forge.FakeForge(ci_states=["success"], mergeable=False, merge_detail="conflict")
    # Kraft-lpdd: about the rebase's own stop, not the auto-escalate trigger.
    pol = _policy(
        tmp_path, "default: { attempts: 3, wall_clock_s: 3600 }\nauto_escalate_stuck: false\n"
    )

    assert await walk(fake, it, pol=pol) == "needs_human"

    assert it.row()["base_ref"] == original_base, "a real conflict must never move base_ref"
    # The stop reason names the task's kind; the detail is in the session log.
    (session,) = [
        s for s in it.sessions("mr_checks") if s["hook_point"] == "mr_checks.main.mr_checks"
    ]
    log = Path(session["log_path"]).read_text().lower()
    assert "rebase" in log and "failed" in log


@pytest.mark.parametrize("handler", ["mr.ci", "mr.merge"])
async def test_planted_operation_state_at_a_conflict_rebase_stops_for_a_person(
    walk, item_on, database, run_dirs, repo, tmp_path, monkeypatch, handler
):
    """Kraft-xngty: the forced rebase a conflict gets refuses a worktree
    holding a planted `rebase-merge/`. That refusal is no conflict, so no fix
    loop runs in that worktree: the item stops for a person, naming it."""
    monkeypatch.delenv("KRAFT_FAKE_AGENT", raising=False)
    node = forge_node("mr_checks", handler)
    node["fix_loop"] = {"tasks": [{"id": "fix", "kind": "subprocess", "command": "true"}]}
    it = await item_on([node])
    worktree = await _builtins.ensure_worktree(
        database, run_dirs, repo=str(repo), work_item_id=it.id, repo_entry=NO_SETUP
    )
    write(worktree, "calc.py", "one\n")
    commit_all(worktree)
    write(repo, "calc.py", "two\n")
    commit_all(repo)
    gitdir = git(worktree, "rev-parse", "--absolute-git-dir")
    (Path(gitdir) / "rebase-merge").mkdir()
    fake = forge.FakeForge(ci_states=["success"], mergeable=False, merge_detail="conflict")
    branch = store.branch_for(it.row())
    await fake.open_mr(repo=worktree, branch=branch, base="main", title="t", body="b")
    pol = _policy(tmp_path, "default: { attempts: 3, wall_clock_s: 3600 }\n")

    assert await walk(fake, it, pol=pol) == "needs_human"

    assert [s["status"] for s in it.sessions("mr_checks")] == ["config_error"]
    assert not it.events("fix_cycle_started")


async def test_merge_completes_the_merge_after_a_rebase_when_no_bounce_is_configured(
    walk, item_on, database, run_dirs, repo, monkeypatch
):
    """The forced rebase at `merge` reports a bare "done" without calling
    `forge.merge` only when this node's own chain entry carries
    `rebase_bounce_to` (`test_merge_rebases_a_conflict_away_before_calling_merge`).
    A chain with no such node -- every V1 chain -- must still call
    `forge.merge` once the rebased head is confirmed green, or the walk sails
    on to completion with the branch never merged (code-review)."""
    monkeypatch.delenv("KRAFT_FAKE_AGENT", raising=False)
    write(repo, ".gitignore", ".engineering/\n")
    commit_all(repo, "gitignore .engineering")

    class ResolvesAfterRebase(forge.FakeForge):
        async def push(self, *, repo, branch):
            await super().push(repo=repo, branch=branch)
            # The conflict-rebase's own push is the second one: a real forge
            # sees the rebased head as mergeable again by the next read.
            if len(self.pushed) >= 2:
                self.mergeable = True

    fake = ResolvesAfterRebase(ci_states=["success"], mergeable=False, merge_detail="conflict")
    it = await item_on([forge_node("open_mr", "mr.open_draft"), forge_node("merge", "mr.merge")])
    await _builtins.ensure_worktree(
        database, run_dirs, repo=str(repo), work_item_id=it.id, repo_entry=NO_SETUP
    )
    # Origin moves in a way the branch does not touch: the forced rebase is clean.
    write(repo, "moved.txt", "moved on\n")
    commit_all(repo, "moved on upstream")

    assert await walk(fake, it) == "completed"

    assert fake.merged == [1], "a rebase with no configured bounce must still land the merge"


# --- multi-repo items ------------------------------------------------------------


@pytest.mark.parametrize(
    "member_forge, expected",
    [("gitlab", {"glab": {"pkg"}, "gh": {"root"}}), (None, {"gh": {"pkg", "root"}})],
    ids=["own-forge", "none-recorded-uses-the-roots"],
)
async def test_each_member_talks_to_its_own_forge(
    item_on, database, run_dirs, tmp_path, monkeypatch, member_forge, expected
):
    it, worktree, branch = await _multi_repo_item(item_on, database, run_dirs, tmp_path, "ignore")
    _with_origin(tmp_path, it, worktree)
    config = tmp_path / "config"
    config.mkdir()
    monkeypatch.setenv("KRAFT_CONFIG_DIR", str(config))
    connect_repo(
        tmp_path / "pkg-connected", id="pkg", **({"forge": member_forge} if member_forge else {})
    )
    for repo in (worktree / "repos" / "pkg", worktree):
        write(repo, "new.txt", "x\n")
        commit_all(repo)
    backends: dict[str, _RecordingForge] = {}
    monkeypatch.setattr(
        forge.run, "resolve", lambda name: backends.setdefault(name, _RecordingForge())
    )

    await forge.run_task(
        database,
        run_dirs,
        session_id="s1",
        work_item_id=it.id,
        node_id="open_mr",
        hook_point="on.open_mr",
        handler="open_mr",
        backend="auto",
        repo_forge="github",
        repo=worktree,
        branch=branch,
        title="t",
    )

    reached = {
        n: {"pkg" if c.name == "pkg" else "root" for c in b.cwds} for n, b in backends.items()
    }
    assert reached == expected


async def test_an_item_filed_before_workspaces_reaches_its_forge(
    database, run_dirs, tmp_path, monkeypatch
):
    """Its members come from the `submodules` column, named by the item's id,
    which run_task's own read of the item has to carry."""
    task = {"id": "t", "kind": "subprocess", "command": "true"}
    row, _, worktree = await workspace_item(database, run_dirs, tmp_path, [task], legacy=True)
    config = tmp_path / "config"
    config.mkdir()
    monkeypatch.setenv("KRAFT_CONFIG_DIR", str(config))
    write(worktree / "repos" / "pkg", "new.txt", "x\n")
    commit_all(worktree / "repos" / "pkg")
    backends: dict[str, _RecordingForge] = {}
    monkeypatch.setattr(
        forge.run, "resolve", lambda name: backends.setdefault(name, _RecordingForge())
    )

    await forge.run_task(
        database,
        run_dirs,
        session_id="s1",
        work_item_id=row["id"],
        node_id="open_mr",
        hook_point="on.open_mr",
        handler="open_mr",
        backend="auto",
        repo_forge="github",
        repo=worktree,
        branch=store.branch_for(row),
        title="t",
    )

    assert set(backends) == {"gh"}


@pytest.mark.parametrize("policy_name", ["bump", "ignore"])
async def test_run_task_opens_a_merge_request_per_repo_deepest_first(
    item_on, database, run_dirs, tmp_path, monkeypatch, policy_name
):
    """Root goes through the ordinary loop too, deepest submodule first, when
    it has source changes of its own -- whatever the pointer policy, which
    governs only a pointer-only root (`workspace-root-code-change-gets-a-root-
    merge-request`; the next test)."""
    it, worktree, branch = await _multi_repo_item(
        item_on, database, run_dirs, tmp_path, policy_name
    )
    _with_origin(tmp_path, it, worktree)
    # Both halves change: a member with nothing beyond its base opens no
    # merge request at all (Kraft-vz8e).
    write(worktree / "repos" / "pkg", "new.txt", "x\n")
    commit_all(worktree / "repos" / "pkg")
    write(worktree, "root-change.txt", "x\n")
    commit_all(worktree, "root change")
    fake = _RecordingForge(ci_states=["success"])

    assert await _run_task(database, run_dirs, it, worktree, branch, fake, monkeypatch) == "done"

    repos = database.read(lambda c: store.repos_for(c, it.id))
    assert fake.cwds == [worktree / "repos" / "pkg", worktree], "submodule first, root last"
    assert [r["role"] for r in repos] == ["submodule", "root"]
    assert repos[0]["state"] == "open"
    # Kraft-mjsf: every repo's own merge request is recorded on its row, in
    # the order they were opened, not left to an event with no repo on it.
    assert [r["mr_ref"] for r in repos] == [
        {"number": 1, "url": "http://fake.forge/1"},
        {"number": 2, "url": "http://fake.forge/2"},
    ]


async def test_root_with_no_changes_of_its_own_never_opens_a_merge_request(
    item_on, database, run_dirs, tmp_path, monkeypatch
):
    """A root whose only change is the member's new pointer has no source to
    review: its pointer follows the root-pointer policy instead."""
    it, worktree, branch = await _multi_repo_item(item_on, database, run_dirs, tmp_path, "bump")
    _with_origin(tmp_path, it, worktree)
    write(worktree / "repos" / "pkg", "new.txt", "x\n")
    commit_all(worktree / "repos" / "pkg")  # the agent's half: submodule only
    git(worktree, "commit", "-q", "-am", "the pointer, committed in root too")
    fake = forge.FakeForge(ci_states=["success"])

    await _run_task(database, run_dirs, it, worktree, branch, fake, monkeypatch)

    assert len(fake.opened) == 1, "the submodule only"
    repos = database.read(lambda c: store.repos_for(c, it.id))
    assert next(r for r in repos if r["role"] == "root")["state"] == "pending"


async def test_a_workspace_item_that_changed_nothing_opens_no_merge_request(
    item_on, database, run_dirs, tmp_path, monkeypatch
):
    """Kraft-vz8e for a workspace: its one member is untouched (so skipped,
    Kraft-j14jn) and the root has no source, so there is nothing to publish.
    `open_mr` stops as a `config_error` naming why, with nothing opened."""
    it, worktree, branch = await _multi_repo_item(item_on, database, run_dirs, tmp_path, "bump")
    _with_origin(tmp_path, it, worktree)
    fake = forge.FakeForge(ci_states=["success"])

    status = await _run_task(database, run_dirs, it, worktree, branch, fake, monkeypatch)

    assert status == "config_error" and not fake.opened
    log = own_files(run_dirs, "s1").log.read_text()
    assert log.startswith("refusing to open a merge request") and "no selected repository" in log


async def test_run_task_is_unchanged_for_a_single_repo_item(
    item_on, database, run_dirs, repo, monkeypatch
):
    """The regression the multi-repo loop is not allowed to cause."""
    it = await item_on(back_half())
    fake = forge.FakeForge(ci_states=["success"])

    assert await _run_task(database, run_dirs, it, repo, "kraft/w1", fake, monkeypatch) == "done"

    assert len(fake.opened) == 1


@pytest.mark.parametrize("check_clean", [True, False], ids=["worktree", "in-place"])
async def test_open_mr_hands_the_forge_its_clean_check(run_forge, check_clean):
    """Dispatch decides it (an in-place checkout is the person's); the node
    carries it to the forge unchanged."""
    fake = forge.FakeForge()

    assert await run_forge(fake, "open_mr", "x7", check_clean=check_clean) == ("done", "done")

    assert fake.opened_check_clean == {1: check_clean}


@pytest.mark.parametrize(
    ("bounce", "expected"),
    [(True, "done"), (False, "waiting")],
    ids=["a-declared-restart-re-verifies-it", "undeclared-it-waits-for-the-rebased-heads-ci"],
)
async def test_a_ci_poll_conflict_rebase_is_never_a_green_check(
    item_on, database, run_dirs, repo, monkeypatch, bounce, expected
):
    """Kraft-tx0dz, for a single-repo item: `ci_poll` rebasing a conflict
    away has read no pipeline for the rebased head. Its moved `base_ref`
    restarts a declared span, which checks it again; with no restart
    declared, the node itself waits and reads that head's CI next time."""
    it = await item_on(back_half(), repo=repo)

    async def rebased(*_, **__):
        return "0ddba11"

    monkeypatch.setattr(forge.run._builtins, "mr_rebase_forced", rebased)
    fake = forge.FakeForge(ci_states=["success"], mergeable=False, merge_detail="conflict")
    await fake.open_mr(repo=repo, branch="kraft/w1", base="main", title="t", body="b")

    status = await _run_task(
        database,
        run_dirs,
        it,
        repo,
        "kraft/w1",
        fake,
        monkeypatch,
        handler="ci_poll",
        has_rebase_bounce=bounce,
    )

    assert status == expected
    base_ref = database.read(
        lambda c: c.execute("SELECT base_ref FROM work_items WHERE id = ?", (it.id,)).fetchone()
    )["base_ref"]
    assert base_ref == "0ddba11", "the rebase ran and moved the base"


async def test_merge_does_not_treat_a_rebased_submodule_as_landed_in_a_multi_repo_item(
    item_on, database, run_dirs, tmp_path, monkeypatch
):
    """`_run_one`'s conflict-rebase shortcut reports "rebased", not "merged",
    for a target it only rebased (guaranteed a re-verify via
    `has_rebase_bounce`). `run_task`'s per-target loop must stop right there --
    no `merge_state='merged'` for that row, no later targets, and no root
    pointer bump (which would push root pointing at a branch nothing merged)."""
    it, worktree, branch = await _multi_repo_item(item_on, database, run_dirs, tmp_path, "bump")
    # A member with an MR to merge has changed: an untouched one is never a
    # target at all (Kraft-j14jn).
    write(worktree / "repos" / "pkg", "new.txt", "x\n")
    commit_all(worktree / "repos" / "pkg")
    calls: list[Path] = []

    async def fake_run_one(*args, **kwargs):
        calls.append(kwargs["repo"])
        return "rebased away, not merged\n", "rebased", None, None

    monkeypatch.setattr(forge.run, "_run_one", fake_run_one)
    fake = forge.FakeForge(ci_states=["success"])

    status = await _run_task(
        database,
        run_dirs,
        it,
        worktree,
        branch,
        fake,
        monkeypatch,
        handler="merge",
        has_rebase_bounce=True,
    )

    assert status == "done", "a guaranteed bounce still reports 'done' to the walk"
    assert len(calls) == 1, "must stop right after the rebased target, never reach root"
    repos = database.read(lambda c: store.repos_for(c, it.id))
    assert all(r["state"] != "merged" for r in repos), "a rebased target is not a merged one"
    assert fake.merged == []


async def test_the_shape_that_broke_on_9d0ab38ff3c9439b90506df0f6966660(
    walk, item_on, database, run_dirs, tmp_path
):
    """A work item whose entire deliverable is inside a submodule, root told
    not to bump its pointer: the submodule gets its own merge request and the
    root gets none. The standing regression test for the real occurrence."""
    it, worktree, _ = await _multi_repo_item(
        item_on, database, run_dirs, tmp_path, "ignore", sub="repos/packages"
    )
    write(worktree / "repos" / "packages", "metrics.py", "ATTRS = 6\n")
    commit_all(worktree / "repos" / "packages")
    fake = forge.FakeForge(ci_states=["success"])

    assert await walk(fake, it) == "completed"

    assert fake.merged == [1], "only the submodule's MR, never a root one"
    rows = database.read(lambda c: store.repos_for(c, it.id))
    repos = {r["role"]: r["state"] for r in rows}
    assert repos == {"submodule": "merged", "root": "pending"}, "ignore: root untouched, as asked"
    # Kraft-mjsf: merging records a new state, and keeps the merge request.
    assert {r["role"]: r["mr_ref"] for r in rows} == {
        "submodule": {"number": 1, "url": "http://fake.forge/1"},
        "root": None,
    }


async def test_a_member_changed_without_being_selected_stops_publication(
    item_on, database, run_dirs, tmp_path, monkeypatch
):
    """Typed membership replaces the old submodule scan: a submodule the
    agent changed that the item never selected has no branch and no merge
    request, so publishing must refuse rather than drop the change -- even
    when root itself has nothing to publish."""
    it, worktree, branch = await _multi_repo_item(
        item_on, database, run_dirs, tmp_path, "ignore", select=False
    )
    sub = worktree / "repos" / "pkg"
    git(worktree, *ALLOW_FILE, "submodule", "update", "--init", "repos/pkg")
    write(sub, "new.txt", "x\n")
    commit_all(sub)
    fake = forge.FakeForge(ci_states=["success"])

    assert await _run_task(database, run_dirs, it, worktree, branch, fake, monkeypatch) == "failed"
    assert fake.opened == {}
