import subprocess
from pathlib import Path

import pytest
from support import worktree as wtree
from support.builtin_tasks import _item_behind_main, _plant_head
from support.harness import (
    NO_SETUP,
    commit_all,
    entry_of,
    git,
    isolated_bd,
    make_repo_with_engineering,
    make_repo_with_submodule,
    v1_chain,
    v1_resolved,
    write,
)
from support.workspace import workspace_item, workspace_target

from kraft import builtins as kraft_builtins
from kraft import store
from kraft.adapters.forge import git as forge_git
from kraft.config import git_read


async def test_worktree_preparation_creates_the_worktree_and_branch(database, run_dirs, repo):
    await wtree.make_item(database, repo)
    report = await wtree.prepare(database, run_dirs, repo)
    assert "worktree ready" in report
    worktree = run_dirs.worktrees / "w1"
    assert (worktree / "calc.py").is_file()
    branch = wtree.branch(database)
    assert branch == "kraft/t-w1"
    assert branch in git(repo, "branch", "--list", branch)
    # No session row stands in for the deleted node: preparation is
    # runtime work the walk does, not a task a chain dispatches.
    assert (
        database.read(lambda c: c.execute("SELECT COUNT(*) FROM worker_sessions").fetchone()[0])
        == 0
    )


async def test_worktree_preparation_copies_an_uncommitted_attachment(database, run_dirs, repo):
    plan = repo / ".engineering" / "plans" / "p.md"
    plan.parent.mkdir(parents=True)
    plan.write_text("# the plan\n")  # never committed

    await wtree.make_item(database, repo)
    report = await wtree.prepare(
        database,
        run_dirs,
        repo,
        attachments=[{"kind": "plan", "path": ".engineering/plans/p.md"}],
    )
    assert "worktree ready" in report
    copied = run_dirs.worktrees / "w1" / ".engineering" / "plans" / "p.md"
    assert copied.read_text() == "# the plan\n"


async def test_ensure_worktree_alone_copies_attachments_before_any_node_runs(
    database, run_dirs, repo
):
    """The chain's first node can be an agent task, so `plan`'s attached-spec
    fallback only works if the copy happened at `ensure_worktree` time. Prove it
    without going through the walk's own preparation at all."""
    spec = repo / ".engineering" / "specs" / "s.md"
    spec.parent.mkdir(parents=True)
    spec.write_text("# the spec\n")  # never committed

    await wtree.make_item(database, repo, chain_template="default")
    worktree = await wtree.ensure(
        database, run_dirs, repo, attachments=[{"kind": "spec", "path": ".engineering/specs/s.md"}]
    )
    copied = worktree / ".engineering" / "specs" / "s.md"
    assert copied.read_text() == "# the spec\n"


@pytest.mark.parametrize(
    "stored", ["other-worktree", "run-dir-spelled-otherwise", "older-run-dir-still-there"]
)
async def test_an_attachment_from_another_worktree_is_copied_from_its_source(
    tmp_path, database, run_dirs, repo, stored
):
    """Kraft-85wk's other half. The validator accepted a path that does not
    exist under `repo`, so the copy has to read the absolute `source` it stored.
    Reading `repo / path` here hits the `src.is_file()` guard and skips
    silently — a trimmed spec gate with no spec, which is worse than the 422
    this replaces. A stored copy whose row names a run folder since moved, or
    spelled another way, is found in the item's `filed/` by its name, as the
    board finds it: first, even while a copy is still at the old place."""
    if stored == "other-worktree":
        other = tmp_path / "other-wt"
        git(repo, "worktree", "add", "-q", str(other), "-b", "other")
        spec = other / ".engineering" / "specs" / "s.md"
        spec.parent.mkdir(parents=True)
        spec.write_text("# from the other worktree\n")
        source = str(spec)
    else:
        write(run_dirs.items / "w1" / "filed", "spec.md", "# from the other worktree\n")
        source = "/old/kraft/run/items/w1/filed/spec.md"
        if stored == "older-run-dir-still-there":
            source = str(write(tmp_path / "old-run" / "items" / "w1" / "filed", "spec.md", "x"))

    await wtree.make_item(database, repo)
    worktree = await wtree.ensure(
        database,
        run_dirs,
        repo,
        attachments=[{"kind": "spec", "path": ".engineering/specs/s.md", "source": source}],
    )
    copied = worktree / ".engineering" / "specs" / "s.md"
    assert copied.read_text() == "# from the other worktree\n"


async def test_a_missing_attachment_source_fails_loudly(tmp_path, database, run_dirs, repo):
    """After Kraft-eqgn the source is Kraft's own copy, so a missing file here
    means Kraft lost it. The gate it justified is already trimmed and cannot be
    put back, so continuing would run the item with a document it promised and
    does not have — silently, which is the bug this closes. The remedy it
    names is one the started item can take: put the copy back and retry, not
    abandon and re-file (Kraft-s7c04.29)."""
    await wtree.make_item(database, repo)
    stored = tmp_path / "run" / "items" / "w1" / "filed" / "spec.md"
    with pytest.raises(FileNotFoundError, match="missing from Kraft's storage") as raised:
        await wtree.ensure(
            database,
            run_dirs,
            repo,
            attachments=[
                {
                    "kind": "spec",
                    "path": ".engineering/specs/s.md",
                    "source": str(stored),
                }
            ],
        )
    assert f"put the spec back at {stored} and retry" in str(raised.value)
    assert "re-file" not in str(raised.value)
    # and before the worktree exists, which a retry would otherwise reuse as-is
    assert not (run_dirs.worktrees / "w1").exists()


def _porcelain(cwd):
    return git(cwd, "status", "--porcelain").splitlines()


def test_commit_paths_stages_and_commits_only_the_named_paths(repo):
    """The primitive on its own (Kraft-xwen). Named path committed, an unrelated
    dirty file untouched, and a second call with nothing left to stage is a
    no-op rather than git's "nothing to commit" failure."""
    (repo / "wanted.md").write_text("attached\n")
    (repo / "unrelated.py").write_text("an agent is mid-edit\n")

    kraft_builtins._commit_paths(repo, ["wanted.md"], "chore: attach spec for w1", "main")

    assert _porcelain(repo) == ["?? unrelated.py"]
    committed = subprocess.run(
        ["git", "show", "HEAD:wanted.md"], cwd=repo, capture_output=True, text=True, check=True
    ).stdout
    assert committed == "attached\n"
    head = git(repo, "rev-parse", "HEAD")

    kraft_builtins._commit_paths(repo, ["wanted.md"], "chore: attach spec for w1", "main")

    assert git(repo, "rev-parse", "HEAD") == head, "a second call made an empty commit"


async def test_an_attached_document_is_committed_in_the_worktree(database, run_dirs, repo):
    """Kraft-8iw6. An uncommitted attachment lands in the worktree as an
    untracked file that no agent changed and so no agent commits, and
    forge._assert_clean then refuses to open the merge request over it."""
    spec = repo / ".engineering" / "specs" / "s.md"
    spec.parent.mkdir(parents=True)
    spec.write_text("# never committed\n")

    await wtree.make_item(database, repo)
    worktree = await wtree.ensure(
        database, run_dirs, repo, attachments=[{"kind": "spec", "path": ".engineering/specs/s.md"}]
    )
    assert _porcelain(worktree) == []
    in_head = subprocess.run(
        ["git", "show", "HEAD:.engineering/specs/s.md"],
        cwd=worktree,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert in_head == "# never committed\n"


async def test_worktree_preparation_leaves_a_committed_attachment_alone(
    tmp_path, database, run_dirs
):
    repo = make_repo_with_engineering(tmp_path, {".engineering/plans/p.md": "# committed\n"})
    (repo / ".engineering" / "plans" / "p.md").write_text("# dirty working tree\n")

    await wtree.make_item(database, repo)
    await wtree.prepare(
        database,
        run_dirs,
        repo,
        attachments=[{"kind": "plan", "path": ".engineering/plans/p.md"}],
    )
    copied = run_dirs.worktrees / "w1" / ".engineering" / "plans" / "p.md"
    # git brought the committed version; the copy must not clobber it
    assert copied.read_text() == "# committed\n"


async def test_worktree_preparation_does_not_write_through_a_symlinked_attachment(
    tmp_path, database, run_dirs, repo
):
    """HEAD (what the fresh worktree is checked out from) can hold a symlink
    at the attachment path that the browser-supplied path never showed:
    validation only ever looked at the repo's working tree. A dangling
    symlink there must not become a write to wherever it points."""
    outside = tmp_path / "outside.txt"  # outside the repo entirely
    link = repo / ".engineering" / "plans" / "p.md"
    link.parent.mkdir(parents=True)
    link.symlink_to(outside)  # dangling: outside does not exist yet
    commit_all(repo, "add symlinked plan")
    # the working tree now diverges from HEAD: a real, validated file sits
    # where HEAD has the symlink
    link.unlink()
    link.write_text("# real plan\n")

    await wtree.make_item(database, repo)
    report = await wtree.prepare(
        database,
        run_dirs,
        repo,
        attachments=[{"kind": "plan", "path": ".engineering/plans/p.md"}],
    )
    assert "worktree ready" in report
    assert not outside.exists()


async def test_worktree_preparation_stamps_base_ref(database, run_dirs, repo):
    head = git(repo, "rev-parse", "HEAD")

    await wtree.make_item(database, repo)
    await wtree.prepare(database, run_dirs, repo)
    row = database.read(
        lambda c: c.execute("SELECT base_ref FROM work_items WHERE id='w1'").fetchone()
    )
    assert row["base_ref"] == head


async def test_worktree_preparation_does_not_restamp_on_reentry(database, run_dirs, repo):
    await wtree.make_item(database, repo)
    await wtree.prepare(database, run_dirs, repo)
    await database.write(lambda c: store.set_base_ref(c, "w1", "PINNED"))
    # second call: `ensure_worktree` returns early (the worktree already
    # exists) and re-pins nothing; preparation still re-runs and reports.
    report = await wtree.prepare(database, run_dirs, repo)
    assert "worktree ready" in report
    row = database.read(
        lambda c: c.execute("SELECT base_ref FROM work_items WHERE id='w1'").fetchone()
    )
    assert row["base_ref"] == "PINNED"


async def test_ensure_worktree_is_idempotent_and_pins_base_ref_once(database, run_dirs, repo):
    await wtree.make_item(database, repo)
    first = await wtree.ensure(database, run_dirs, repo)
    assert first.is_dir()
    pinned = wtree.base_ref(database)
    assert pinned

    # A second commit lands, then a second call: the pin must not move,
    # and the existing worktree must be reused rather than re-added
    # (git refuses to add a worktree at a path that already exists).
    write(repo, "second.txt", "x")
    commit_all(repo, "second")
    again = await wtree.ensure(database, run_dirs, repo)
    assert again == first
    assert wtree.base_ref(database) == pinned


async def test_ensure_worktree_reattaches_an_existing_branch(database, run_dirs, repo):
    """A rejected gate can leave the item's branch behind with no worktree.
    The next run must check that branch out, not fail on `-b` for a name in
    use."""
    await wtree.make_item(database, repo)
    wt = await wtree.ensure(database, run_dirs, repo)
    git(repo, "worktree", "remove", "--force", str(wt))

    again = await wtree.ensure(database, run_dirs, repo)
    assert again.is_dir()
    row = database.read(lambda c: c.execute("SELECT * FROM work_items WHERE id='w1'").fetchone())
    assert git_read(again, "rev-parse", "--abbrev-ref", "HEAD") == store.branch_for(row)


async def test_ensure_worktree_branch_is_a_title_slug(database, run_dirs, repo):
    """The branch on `main` after the merge has to say what was merged."""
    await database.write(
        lambda c: store.create_work_item(
            c,
            id="b63d95be41884b6e83a423c114a97ce3",
            bead_id="B",
            title="Readable merge records: branch slugs & GFM tables!",
            repo=str(repo),
            chain_template="quick-task",
            chain_definition="{}",
        )
    )
    wt = await kraft_builtins.ensure_worktree(
        database,
        run_dirs,
        repo=str(repo),
        work_item_id="b63d95be41884b6e83a423c114a97ce3",
        repo_entry=NO_SETUP,
    )
    expected = "kraft/readable-merge-records-branch-slugs-gfm-tables-b63d95be"
    assert git_read(wt, "rev-parse", "--abbrev-ref", "HEAD") == expected
    assert expected in git(repo, "branch", "--list", expected)


async def test_ensure_worktree_keeps_the_legacy_uuid_branch(database, run_dirs, repo):
    """No stranding: an item whose row predates the `branch` column keeps
    `kraft/<id>`, which is the branch its worktree and open MR already use."""
    await wtree.make_item(database, repo)
    await database.write(lambda c: c.execute("UPDATE work_items SET branch = NULL WHERE id='w1'"))
    wt = await wtree.ensure(database, run_dirs, repo)
    assert git_read(wt, "rev-parse", "--abbrev-ref", "HEAD") == "kraft/w1"


@pytest.mark.parametrize(
    ("setup_command", "raises"),
    [
        ("touch prepared.txt", None),
        ("", None),
        # No default and no fallback: Python is not a special case (Kraft-kji8w).
        (None, "setup_command"),
        # Kraft-s0w2l: the chain used to dispatch into a known-broken worktree.
        # `tr` so the stderr the message must carry is not in the command text.
        ("echo deliberate failure | tr a-z A-Z >&2; exit 3", "DELIBERATE FAILURE"),
    ],
    ids=[
        "declared-runs-in-the-worktree",
        "empty-runs-nothing",
        "undeclared-stops",
        "failing-raises-its-stderr",
    ],
)
async def test_ensure_worktree_runs_the_declared_setup_command(
    database, run_dirs, repo, setup_command, raises
):
    """The repo's `setup_command` runs in the new worktree; an undeclared one
    and a failing one both raise, naming why."""
    await wtree.make_item(database, repo)
    entry = entry_of({} if setup_command is None else {"setup_command": setup_command})
    if raises:
        with pytest.raises(RuntimeError, match=raises):
            await wtree.ensure(database, run_dirs, repo, repo_entry=entry)
        return
    wt = await wtree.ensure(database, run_dirs, repo, repo_entry=entry)
    assert wt.is_dir()
    assert (wt / "prepared.txt").exists() == ("touch" in setup_command)


async def test_a_failed_setup_leaves_no_worktree_so_retry_reruns_it(database, run_dirs, repo):
    """The regression that makes the whole fix real. ensure_worktree returns
    early when the directory exists, so a worktree left behind by a failed
    setup would make `kraft item retry` -- the only door back onto a stopped
    item -- skip setup entirely and dispatch into the broken environment."""
    await wtree.make_item(database, repo)
    with pytest.raises(RuntimeError):
        await wtree.ensure(
            database, run_dirs, repo, repo_entry=entry_of({"setup_command": "exit 1"})
        )
    assert not (run_dirs.worktrees / "w1").exists()

    wt = await wtree.ensure(
        database, run_dirs, repo, repo_entry=entry_of({"setup_command": "touch recovered.txt"})
    )
    assert (wt / "recovered.txt").exists()


async def test_ensure_worktree_pins_commit_identity_into_the_worktree(database, run_dirs, repo):
    """Kraft-cppp. A linked worktree must carry its own explicit identity, not
    rely on inheriting the repo's -- that is what left submodule commits
    authored `Kraft Agent <kraft@local>` on the real occurrence."""
    await wtree.make_item(database, repo)
    wt = await wtree.ensure(database, run_dirs, repo)
    assert git_read(wt, "config", "--local", "user.name") == "t"
    assert git_read(wt, "config", "--local", "user.email") == "t@t"


def _workspace_item(database, root, mounts):
    """Item w1 filed against `root` as a workspace target selecting `mounts`
    (member -> mount path): the frozen target is what `ensure_worktree` reads."""
    chain = v1_chain(_ONE_NODE, repo=root, target=workspace_target(mounts))
    return wtree.make_item(database, root, materialized_chain=chain.to_json())


_ONE_NODE = [
    {"id": "n", "kind": "exec", "tasks": [{"id": "t", "kind": "subprocess", "command": "true"}]}
]


def _members(sub):
    """`repositories` connecting member `pkg` at `sub`, as `LaunchContext` has them."""
    return {"pkg": entry_of({"id": "pkg", "path": str(sub)})}


async def test_a_workspace_item_assembles_its_selected_members_each_on_the_items_branch(
    tmp_path, database, run_dirs
):
    """`workspace-tasks-have-an-assembled-checkout` and `selected-repositories-
    get-corresponding-branches`: the item's checkout is the root with each
    selected member at its frozen mount path, and every selected repository
    -- members and the root -- is on the item's branch, one row each so the
    forge nodes know what to publish and in what order."""
    root, sub = make_repo_with_submodule(tmp_path)
    await _workspace_item(database, root, {"pkg": "repos/pkg"})

    worktree = await wtree.ensure(database, run_dirs, root, repositories=_members(sub))

    branch = wtree.branch(database)
    for checkout in (worktree, worktree / "repos" / "pkg"):
        assert git_read(checkout, "branch", "--show-current") == branch
    repos = database.read(lambda c: store.repos_for(c, "w1"))
    assert [(r["role"], r["path"]) for r in repos] == [
        ("submodule", str(worktree / "repos" / "pkg")),
        ("root", str(worktree)),
    ]


async def test_an_item_filed_before_workspaces_keeps_its_submodules_on_a_new_worktree(
    tmp_path, database, run_dirs
):
    """Kraft-zvqwl: an item keeps the checkout shape it was born with. Before
    Task 10 every item was materialized with a single-repository target and
    kept its submodules in the `work_items.submodules` column; a worktree
    rebuilt after the upgrade (a retry, a rejected gate re-entering) must still
    assemble them, each on the item's branch."""
    root, _sub = make_repo_with_submodule(tmp_path)
    await wtree.make_item(
        database,
        root,
        materialized_chain=v1_chain(_ONE_NODE, repo=root).to_json(),
        submodules=["repos/pkg"],
        root_merge_policy="bump",
    )

    worktree = await wtree.ensure(database, run_dirs, root)

    assert (worktree / "repos" / "pkg" / ".git").exists(), "the legacy submodule is initialized"
    assert git_read(worktree / "repos" / "pkg", "branch", "--show-current") == wtree.branch(
        database
    )
    repos = database.read(lambda c: store.repos_for(c, "w1"))
    assert [r["role"] for r in repos] == ["submodule", "root"]


async def test_a_single_repository_item_initializes_no_submodule(tmp_path, database, run_dirs):
    """Membership is the target's, never `.gitmodules`': a root filed as a
    plain repository gets no member checked out and no repository rows."""
    root, _sub = make_repo_with_submodule(tmp_path)
    await wtree.make_item(
        database, root, materialized_chain=v1_chain(_ONE_NODE, repo=root).to_json()
    )

    worktree = await wtree.ensure(database, run_dirs, root)

    assert not (worktree / "repos" / "pkg" / ".git").exists()
    assert database.read(lambda c: store.repos_for(c, "w1")) == []


async def test_ensure_worktree_never_runs_a_blanket_submodule_init(
    tmp_path, monkeypatch, database, run_dirs
):
    """Global constraint: only the selected members' mount paths, never every
    submodule in .gitmodules (design §3 step 2) -- and no `submodule` command
    at all: `update` would clone a member's gitdir under the root's worktree
    gitdir, and `init` copies the worktree's `.gitmodules` into the root
    repository's config (Kraft-ju36l)."""
    root, sub = make_repo_with_submodule(tmp_path)
    calls: list[list[str]] = []
    real_run = subprocess.run

    def spy(args, **kw):
        if "submodule" in args:
            calls.append(args)
        return real_run(args, **kw)

    monkeypatch.setattr(kraft_builtins.subprocess, "run", spy)

    await _workspace_item(database, root, {"pkg": "repos/pkg"})
    await wtree.ensure(database, run_dirs, root, repositories=_members(sub))
    assert calls == []


async def test_ensure_worktree_raises_when_git_fails(tmp_path, database, run_dirs):
    not_a_repo = tmp_path / "not-a-repo"
    not_a_repo.mkdir()

    await wtree.make_item(database, not_a_repo)
    with pytest.raises(RuntimeError, match="w1"):
        await wtree.ensure(database, run_dirs, not_a_repo)


async def test_the_worktree_and_the_forge_agree_on_the_branch(
    tmp_path, monkeypatch, repo, database, run_dirs
):
    """Kraft-nhps. Three places used to build `kraft/<uuid>` and none of them
    shared a line. They now read the one value written at intake, which is the
    only way two derivations of one string cannot drift."""
    from kraft import executor
    from kraft.api.routes import lifecycle
    from kraft.executor import dispatch

    tracker = isolated_bd(tmp_path)
    captured: dict = {}

    async def fake_forge_run_task(db_, run_dirs_, **kw):
        captured.update(kw)
        return "done"

    monkeypatch.setattr(dispatch._forge, "run_task", fake_forge_run_task)

    wid = await executor.intake(
        database,
        run_dirs,
        title="Teach probe_repo about worktrees",
        repo=str(repo),
        chain=v1_resolved(
            [
                {
                    "id": "open_mr",
                    "kind": "exec",
                    "tasks": [{"id": "open", "kind": "forge", "target": "mr.open_draft"}],
                }
            ]
        ),
        bd_cwd=str(tracker),
    )
    launch = executor.LaunchContext(repo_entry=NO_SETUP)
    # one node, no gate: the chain completes and closes its own bead in
    # `tracker`, which is why intake and run are handed the same one
    await executor.run(
        database,
        run_dirs,
        work_item_id=wid,
        bd_cwd=str(tracker),
        launch=launch,
    )
    row = database.read(
        lambda c: c.execute("SELECT * FROM work_items WHERE id = ?", (wid,)).fetchone()
    )
    branch = store.branch_for(row)
    assert branch == f"kraft/teach-probe-repo-about-worktrees-{wid[:8]}"
    # what git created
    assert git_read(run_dirs.worktrees / wid, "rev-parse", "--abbrev-ref", "HEAD") == branch
    # what the forge adapter was handed
    assert captured["branch"] == branch
    # and what abandon reclaims, with what a server killed mid-rebase set aside
    set_aside = kraft_builtins.set_aside_dir(run_dirs.worktrees / wid)
    set_aside.mkdir(parents=True)
    (set_aside / "uv.lock").write_text("left by a SIGKILL\n")
    removed = await lifecycle._remove_worktree(repo, run_dirs.worktrees / wid, branch, wid)
    assert removed["worktree_removed"]
    assert not set_aside.exists()
    assert git(repo, "branch", "--list", branch) == ""


@pytest.mark.parametrize("unset", ["user.name", "user.email"], ids=["no-name", "no-email"])
async def test_ensure_worktree_raises_when_the_repo_has_no_commit_identity(
    tmp_path, monkeypatch, database, run_dirs, repo, unset
):
    """Kraft-mxdx. A repo with no `user.email` (or `user.name`) anywhere in its
    config chain used to hit `fatal: unable to auto-detect email address` on
    the first commit a node attempted, well after `ensure_worktree` had already
    returned success — the agent then invented an identity to get unblocked.
    Fail here instead, at worktree creation, naming the missing key."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "empty-gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    git(repo, "config", "--unset", unset)
    await wtree.make_item(database, repo)
    with pytest.raises(RuntimeError, match=unset):
        await wtree.ensure(database, run_dirs, repo)


async def test_worktree_preparation_reruns_the_setup_command_on_every_entry(
    tmp_path, database, run_dirs, repo
):
    """A rebase can land a new lockfile (Kraft-zlsuk), so preparation re-runs on
    every entry into the walk rather than only at worktree creation."""
    marker = tmp_path / "setup-runs"
    entry = entry_of({"setup_command": f"echo run >> {marker}"})

    await wtree.make_item(database, repo)
    await kraft_builtins.ensure_worktree(
        database, run_dirs, repo=str(repo), work_item_id="w1", repo_entry=entry
    )
    before = marker.read_text().count("run")
    for n in (1, 2):
        await kraft_builtins.prepare_runtime(run_dirs.worktrees / "w1", Path(repo), entry)
        assert marker.read_text().count("run") == before + n


def _plant(gitdir: Path, kind: str, main: str, orig: str) -> None:
    """What a sandboxed worker can write into its own worktree gitdir: the
    state of a git operation that points at the operator's `main`."""
    planted = gitdir / kind
    if kind in ("rebase-merge", "rebase-apply", "sequencer"):
        planted.mkdir()
        for name, text in {
            "head-name": "refs/heads/main",
            "orig-head": orig,
            "onto": main,
            "interactive": "",
            "git-rebase-todo": "",
            "head": orig,
        }.items():
            (planted / name).write_text(f"{text}\n")
    else:
        planted.write_text(f"{orig}\n")


def _refs(repo: Path) -> str:
    """Every ref of the operator's repository, `refs/stash` included."""
    return git_read(repo, "for-each-ref", "--format=%(refname) %(objectname)")


async def _door(door: str, worktree: Path, repo: Path, branch: str, gitdir: Path) -> None:
    """Plant the state `door` acts on, then have Kraft walk through it."""
    if door == "refresh":
        await kraft_builtins.refresh_worktree_base(worktree, repo, branch, base="main")
        return
    # A stash of the worker's own making, which conflicts with the tree.
    (worktree / "work.txt").write_text("the worker's stash\n")
    stash = git_read(worktree, "stash", "create")
    git(worktree, "checkout", "--", "work.txt")
    (gitdir / "MERGE_AUTOSTASH").write_text(f"{stash}\n")
    if door == "restore_branch":
        _plant_head(worktree, "refs/heads/side")
        kraft_builtins.restore_branch(worktree, branch, "main")
    else:
        (worktree / "work.txt").write_text("left behind\n")
        await forge_git.commit_stragglers(worktree, branch=branch, base="main", message="wip")


@pytest.mark.parametrize(
    ("kind", "door"),
    [
        pytest.param("rebase-merge", "refresh", id="rebase-merge"),
        pytest.param("rebase-apply", "refresh", id="rebase-apply"),
        pytest.param("MERGE_AUTOSTASH", "restore_branch", id="MERGE_AUTOSTASH-restore_branch"),
        pytest.param(
            "MERGE_AUTOSTASH", "commit_stragglers", id="MERGE_AUTOSTASH-commit_stragglers"
        ),
    ],
)
async def test_planted_operation_state_never_moves_an_operator_ref(
    kind, door, database, run_dirs, repo
):
    """Kraft-xngty: a worker planted `rebase-merge/` naming `main`, Kraft's
    rebase failed on it, and its `git rebase --abort` reset the operator's
    `main` to the planted `orig-head`. A planted `MERGE_AUTOSTASH` put the
    worker's tree in the operator's `refs/stash` through a checkout or a
    commit, for the next `git stash pop`."""
    worktree, branch, gitdir = await _item_behind_main(database, run_dirs, repo)
    if door == "refresh":
        main, orig = git_read(repo, "rev-parse", "main"), git_read(repo, "rev-parse", "main~1")
        _plant(gitdir, kind, main, orig)
    if door == "restore_branch":
        git(repo, "branch", "side", branch)  # the operator's own
    refs = _refs(repo)

    with pytest.raises(RuntimeError):
        await _door(door, worktree, repo, branch, gitdir)

    assert _refs(repo) == refs


@pytest.mark.parametrize(
    "kind",
    ["rebase-merge", "MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "BISECT_LOG", "sequencer"],
)
async def test_kraft_refuses_to_act_on_an_operation_in_progress(kind, database, run_dirs, repo):
    """Defence in depth: only a rebase's abort was seen moving a ref, but Kraft
    rebases over no operation in progress at all. It stops for a person and
    leaves the state where it is."""
    worktree, branch, gitdir = await _item_behind_main(database, run_dirs, repo)
    head = git_read(worktree, "rev-parse", "HEAD")
    _plant(gitdir, kind, git_read(repo, "rev-parse", "main"), git_read(repo, "rev-parse", "main~1"))

    with pytest.raises(RuntimeError) as stopped:
        await kraft_builtins.refresh_worktree_base(worktree, repo, branch, base="main")

    assert f"has a {kind} in progress: inspect it, then delete {gitdir / kind} (do not run" in str(
        stopped.value
    )
    assert git_read(worktree, "rev-parse", "HEAD") == head, "no rebase ran"
    assert (gitdir / kind).exists(), "the state is left for a person"


async def test_a_planted_head_never_rebases_another_branch(database, run_dirs, repo):
    """The worktree's own `HEAD` is the worker's to write as well: pointed at
    one of the operator's branches, Kraft's rebase replayed that branch."""
    await wtree.make_item(database, repo)
    worktree = await wtree.ensure(database, run_dirs, repo)
    branch = wtree.branch(database)
    git(repo, "branch", "side")
    write(repo, "moved.txt", "moved on\n")
    commit_all(repo, "moved on")
    side = git_read(repo, "rev-parse", "side")
    gitdir = Path(git_read(worktree, "rev-parse", "--absolute-git-dir"))
    (gitdir / "HEAD").write_text("ref: refs/heads/side\n")

    try:
        await kraft_builtins.refresh_worktree_base(worktree, repo, branch, base="main")
        stopped = ""
    except RuntimeError as exc:
        stopped = str(exc)

    assert git_read(repo, "rev-parse", "side") == side
    assert f"is not on {branch}" in stopped


async def test_a_planted_root_head_never_takes_the_members_repoint(database, run_dirs, tmp_path):
    """`_rebase_members` commits the root's repoint onto whatever the root's
    HEAD names; pointed at an operator branch, that branch took the commit."""
    task = {"id": "t", "kind": "subprocess", "command": "true"}
    row, _, root = await workspace_item(database, run_dirs, tmp_path, [task])
    branch = store.branch_for(row)
    write(root / "repos" / "pkg", "calc.py", "x = 1\n")
    commit_all(root / "repos" / "pkg", "member change")
    git(root, "add", "repos/pkg")
    git(root, "commit", "-qm", "wip: uncommitted work from t")
    write(tmp_path / "pkg", "moved.txt", "landed\n")
    commit_all(tmp_path / "pkg", "the member's main moves")
    git(Path(row["repo"]), "branch", "side", git_read(root, "rev-parse", "HEAD"))
    side = git_read(root, "rev-parse", "side")
    _plant_head(root, "refs/heads/side")

    try:
        await kraft_builtins._rebase_members(
            database, row["id"], root, branch, "main", lambda: None
        )
        stopped = ""
    except RuntimeError as exc:
        stopped = str(exc)

    assert git_read(root, "rev-parse", "side") == side
    assert f"is not on {branch}" in stopped


def test_restore_branch_raises_when_it_cannot_restore(repo):
    """The straggler commit that follows it would land on whatever HEAD names."""
    _plant_head(repo, "refs/heads/main")

    with pytest.raises(RuntimeError, match="could not restore"):
        kraft_builtins.restore_branch(repo, "kraft/never-created", "main")
