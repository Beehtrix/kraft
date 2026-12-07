"""`kraft.builtins.mr_rebase` on a workspace item (Kraft-ei38e): each changed
member rebased onto its own origin before the draft opens, the root kept
clean and pointing at the rebased member, the item's `base_ref` left the
root's. A sibling of test_builtins_rebase.py, which covers a single
repository.

Git is real: a root with one real submodule (`workspace_item`), whose own
source repository stands in as the member's origin."""

from pathlib import Path

import pytest
from support.harness import commit_all, git, own_files, write
from support.workspace import ROOT_EMAIL, only_the_root_has_an_identity, workspace_item

from kraft import builtins as kraft_builtins
from kraft import caps, events, store
from kraft.config import git_read
from kraft.executor.context import BASE_MOVED
from kraft.vocab import ChainEvent, GateEvent


async def _workspace(
    database, run_dirs, tmp_path, *, member_change="x = 1\n", root_commits_pointer=True
):
    """A workspace item whose member `repos/pkg` carries a commit on the item's
    branch (none when `member_change` is None), its pointer committed in the
    root the way the straggler sweep commits it (unless not
    `root_commits_pointer`). Returns `(row, root, member)`."""
    task = {"id": "t", "kind": "subprocess", "command": "true"}
    row, _, root = await workspace_item(database, run_dirs, tmp_path, [task])
    member = root / "repos" / "pkg"
    if member_change is not None:
        write(member, "calc.py", member_change)
        commit_all(member, "member change")
    if member_change is not None and root_commits_pointer:
        git(root, "add", "repos/pkg")
        git(root, "commit", "-qm", "wip: uncommitted work from t")
    return row, root, member


def _move_member_origin(tmp_path, text="landed meanwhile\n", name="moved.txt"):
    """The member's own origin (its source repository) moves on."""
    write(tmp_path / "pkg", name, text)
    return commit_all(tmp_path / "pkg", "the member's main moves")


async def _mr_rebase(database, run_dirs, row, root, **kw):
    return await kraft_builtins.mr_rebase(
        database,
        run_dirs,
        session_id="s1",
        work_item_id=row["id"],
        node_id="draft_merge_request",
        hook_point="draft_merge_request.rebase.rebase",
        round=0,
        repo=row["repo"],
        worktree=str(root),
        branch=store.branch_for(row),
        **kw,
    )


def _base_ref(database, row):
    return database.read(
        lambda c: c.execute("SELECT base_ref FROM work_items WHERE id = ?", (row["id"],)).fetchone()
    )["base_ref"]


def _held(database, row) -> int:
    return database.read(lambda c: store.member_moves_held(c, row["id"], "draft_merge_request"))


def _porcelain(cwd):
    return git(cwd, "status", "--porcelain")


@pytest.mark.parametrize(("bounce", "expected"), [(False, "done"), (True, BASE_MOVED)])
async def test_a_changed_member_is_rebased_and_the_root_repointed_at_it(
    database, run_dirs, tmp_path, bounce, expected
):
    row, root, member = await _workspace(database, run_dirs, tmp_path)
    moved = _move_member_origin(tmp_path)
    base_ref = _base_ref(database, row)

    status = await _mr_rebase(database, run_dirs, row, root, has_rebase_bounce=bounce)

    assert status == expected
    assert git_read(member, "merge-base", "--is-ancestor", moved, "HEAD") == ""
    # The root stays publishable: `assert_clean` would refuse its draft over
    # a gitlink left at the member's pre-rebase head.
    assert _porcelain(root) == ""
    assert git_read(root, "rev-parse", "HEAD:repos/pkg") == git_read(member, "rev-parse", "HEAD")
    assert (
        git_read(root, "log", "-1", "--format=%s") == "chore: repoint members after pre-MR rebase"
    )
    # `base_ref` is the root's; the member's move is never written there, but held.
    assert _base_ref(database, row) == base_ref
    assert _held(database, row) == (1 if bounce else 0)


async def test_a_pending_member_whose_origin_has_not_moved_is_not_reported_as_moved(
    database, run_dirs, tmp_path
):
    """Kraft-jypzx follow-up: `commits_ahead` sends a member with an ordinary
    pending commit into `refresh_worktree_base`, which now reports the
    member's own base head even when the member's branch already contains it
    as an ancestor -- true here, since the member's origin never moved. That
    is not a rebase and must not be counted in `moved`, or `has_rebase_bounce`
    would bounce `BASE_MOVED` on every ordinary run of a workspace item with
    any pending member."""
    row, root, member = await _workspace(database, run_dirs, tmp_path)
    before = git_read(member, "rev-parse", "HEAD")

    status = await _mr_rebase(database, run_dirs, row, root, has_rebase_bounce=True)

    assert status == "done"
    assert git_read(member, "rev-parse", "HEAD") == before


async def test_an_unchanged_member_is_not_touched(database, run_dirs, tmp_path):
    row, root, member = await _workspace(database, run_dirs, tmp_path, member_change=None)
    before = git_read(member, "rev-parse", "HEAD")
    _move_member_origin(tmp_path)

    status = await _mr_rebase(database, run_dirs, row, root, has_rebase_bounce=True)

    assert status == "done"
    assert git_read(member, "rev-parse", "HEAD") == before
    assert _porcelain(root) == ""


async def test_a_member_conflict_stops_the_item_naming_the_member(database, run_dirs, tmp_path):
    row, root, member = await _workspace(database, run_dirs, tmp_path, member_change="ours\n")
    before = git_read(member, "rev-parse", "HEAD")
    _move_member_origin(tmp_path, text="theirs\n", name="calc.py")
    base_ref = _base_ref(database, row)

    with pytest.raises(kraft_builtins.RebaseConflict, match=r"(?s)repos/pkg: .*CONFLICT") as raised:
        await _mr_rebase(database, run_dirs, row, root)

    # Named, so the walk sends it to a person, not the root's handler (Kraft-4s56z).
    assert (raised.value.member, raised.value.base) == ("repos/pkg", "main")
    assert git_read(member, "rev-parse", "HEAD") == before
    assert _base_ref(database, row) == base_ref


@pytest.mark.parametrize("rejected", [False, True], ids=["crashed-retry", "after-a-gate-rejection"])
async def test_a_pushed_member_is_rebased_only_after_a_gate_rejection(
    database, run_dirs, tmp_path, rejected
):
    """Kraft-qn9lh: a member's pushed branch is force-rebased exactly when the
    root's is (Kraft-79qf5), after a gate rejection since `draft_merge_request`
    last completed, so its merge request's CI sees the member's new base, and
    the root is repointed at it. Without one it stays as pushed."""
    row, root, member = await _workspace(database, run_dirs, tmp_path)
    branch = store.branch_for(row)
    # Pushed: the member's remote-tracking ref for the item's branch exists.
    git(member, "update-ref", f"refs/remotes/origin/{branch}", "HEAD")
    before = git_read(member, "rev-parse", "HEAD")
    moved = _move_member_origin(tmp_path)
    history = [(ChainEvent.NODE_COMPLETED, {"node_id": "draft_merge_request"})]
    if rejected:
        history.append((GateEvent.REJECTED, {"gate": "final_review", "note": "x", "by": "human"}))
    for kind, payload in history:
        await database.write(lambda c, k=kind, p=payload: events.append(c, row["id"], k, p))

    assert await _mr_rebase(database, run_dirs, row, root) == "done"

    if rejected:
        assert git_read(member, "merge-base", "--is-ancestor", moved, "HEAD") == ""
        assert git_read(root, "rev-parse", "HEAD:repos/pkg") == git_read(
            member, "rev-parse", "HEAD"
        )
    else:
        assert git_read(member, "rev-parse", "HEAD") == before
    assert _porcelain(root) == ""


@pytest.mark.parametrize("origin", [True, False], ids=["member-origin", "no-member-origin"])
async def test_the_root_commits_no_pointer_it_had_not_committed(
    database, run_dirs, tmp_path, origin
):
    """Only a gitlink the root had committed at the member's old head is moved
    for it: a pointer the root never took stays the root's own business, also
    when the member has no `origin/<base>` to tell the two apart by."""
    row, root, _ = await _workspace(database, run_dirs, tmp_path, root_commits_pointer=False)
    before = git_read(root, "rev-parse", "HEAD")
    _move_member_origin(tmp_path)
    if not origin:
        git(tmp_path / "pkg-connected", "remote", "remove", "origin")

    await _mr_rebase(database, run_dirs, row, root)

    assert git_read(root, "rev-parse", "HEAD") == before


@pytest.mark.parametrize(
    "after",
    ["person-commits-pointer", "retry-repoints", "member-left-off-its-branch"],
)
async def test_a_later_members_conflict_keeps_the_earlier_members_repoint(
    database, run_dirs, tmp_path, after
):
    """Review fix: `repos/pkg` moves, then `repos/pkg2` conflicts. `pkg` has
    nothing left to rebase on the retry, so the raise must not cost it its
    repoint -- a root left at its old head fails `assert_clean` -- nor, under
    a declared restart, its held move.

    The person then rebases `pkg2` by hand, as the stop says. The retry finds
    it already on its base, no move, but repoints the root at it all the same
    when the person did not (Kraft-uf9ul) -- never at a member left off the
    item's branch, which would point the root at a commit the branch lacks."""
    task = {"id": "t", "kind": "subprocess", "command": "true"}
    row, _, root = await workspace_item(database, run_dirs, tmp_path, [task], second=True)
    pkg, pkg2 = root / "repos" / "pkg", root / "repos" / "pkg2"
    write(pkg, "lib.py", "x = 1\n")
    commit_all(pkg, "member change")
    write(pkg2, "calc.py", "ours\n")
    commit_all(pkg2, "member change")
    git(root, "add", "repos/pkg", "repos/pkg2")
    git(root, "commit", "-qm", "wip: uncommitted work from t")
    _move_member_origin(tmp_path)
    write(tmp_path / "pkg2", "calc.py", "theirs\n")
    commit_all(tmp_path / "pkg2", "the member's main moves")

    with pytest.raises(kraft_builtins.RebaseConflict, match=r"repos/pkg2"):
        await _mr_rebase(database, run_dirs, row, root, has_rebase_bounce=True)

    assert _porcelain(root) == ""
    assert git_read(root, "rev-parse", "HEAD:repos/pkg") == git_read(pkg, "rev-parse", "HEAD")
    # Nor its move: the retry has nothing left to rebase in `pkg` to report.
    assert _held(database, row) == 1

    # A person resolves `pkg2`, and maybe commits its pointer; the retry
    # finds the root clean, pointing at the rebased `pkg2`.
    git(pkg2, "rebase", "-q", "-X", "theirs", "origin/main")
    if after == "person-commits-pointer":
        git(root, "add", "repos/pkg2")
        git(root, "commit", "-qm", "resolved pkg2")
    if after == "member-left-off-its-branch":
        git(pkg2, "checkout", "-q", "--detach", "HEAD~1")
        pointer = git_read(root, "rev-parse", "HEAD:repos/pkg2")
        assert await _mr_rebase(database, run_dirs, row, root) == "config_error"
        assert git_read(root, "rev-parse", "HEAD:repos/pkg2") == pointer
        return
    assert await _mr_rebase(database, run_dirs, row, root) == "done"
    assert _porcelain(root) == ""
    assert git_read(root, "rev-parse", "HEAD:repos/pkg2") == git_read(pkg2, "rev-parse", "HEAD")


async def test_a_member_that_runs_past_the_time_cap_stops_before_the_root(
    database, run_dirs, tmp_path
):
    """A member's timed-out rebase ends the task as the root's would --
    `capped_out`, `time_capped` -- and the root is never rebased after it."""
    row, root, member = await _workspace(database, run_dirs, tmp_path)
    _move_member_origin(tmp_path)
    write(Path(row["repo"]), "root_moved.txt", "root moved\n")
    commit_all(Path(row["repo"]), "the root's main moves")
    root_head = git_read(root, "rev-parse", "HEAD")
    hooks = Path(git_read(member, "rev-parse", "--path-format=absolute", "--git-path", "hooks"))
    hooks.mkdir(parents=True, exist_ok=True)
    (hooks / "pre-rebase").write_text("#!/bin/sh\nsleep 30\n")
    (hooks / "pre-rebase").chmod(0o755)
    hit = caps.Hit(scope="", field="time_cap_minutes", minutes=0, remaining_s=1.0)

    status = await _mr_rebase(
        database,
        run_dirs,
        row,
        root,
        time_cap=caps.Deadline(at=caps.monotonic() + 1.0, hit=hit),
    )

    assert status == caps.TIME_CAPPED
    session = database.read(
        lambda c: c.execute("SELECT status FROM worker_sessions WHERE id='s1'").fetchone()
    )
    assert session["status"] == "capped_out"
    # The member's timeout, named -- not the root's own, run out of time after it.
    log = own_files(run_dirs, "s1").log.read_text()
    assert f"git rebase timed out after 1s for {member}" in log
    assert git_read(root, "rev-parse", "HEAD") == root_head


def _move_root_pointer(tmp_path, root_source):
    """The root's own base moves `repos/pkg`'s pointer to a member commit the
    item's rebased member does not descend from."""
    pkg = tmp_path / "pkg"
    git(pkg, "checkout", "-qb", "side")
    write(pkg, "side.txt", "side\n")
    side = commit_all(pkg, "a member commit off main")
    git(pkg, "checkout", "-q", "main")
    git(root_source, "update-index", "--cacheinfo", f"160000,{side},repos/pkg")
    git(root_source, "commit", "-qm", "the root's main moves the pointer")


async def test_a_root_gitlink_conflict_says_how_to_resolve_it(database, run_dirs, tmp_path):
    """Kraft-xvwye: the root's base moved the same member pointer the pre-MR
    repoint commit moves, so the root's rebase conflicts on that gitlink alone.
    git's text stays; one sentence says what happened and what to do."""
    row, root, _ = await _workspace(database, run_dirs, tmp_path)
    _move_member_origin(tmp_path)
    _move_root_pointer(tmp_path, Path(row["repo"]))

    with pytest.raises(kraft_builtins.RebaseConflict) as raised:
        await _mr_rebase(database, run_dirs, row, root)

    message = str(raised.value)
    assert "CONFLICT" in message
    assert "also moved member repos/pkg's pointer" in message
    assert f"git -C repos/pkg checkout {store.branch_for(row)}" in message


async def test_a_root_file_conflict_gets_no_gitlink_sentence(database, run_dirs, tmp_path):
    """A moved member alongside a root conflict on its own file is git's
    conflict alone: the sentence is only for a conflict on the moved pointers."""
    row, root, _ = await _workspace(database, run_dirs, tmp_path)
    write(root, "root.txt", "ours\n")
    commit_all(root, "root change")
    _move_member_origin(tmp_path)
    write(Path(row["repo"]), "root.txt", "theirs\n")
    commit_all(Path(row["repo"]), "the root's main moves")

    with pytest.raises(kraft_builtins.RebaseConflict, match="CONFLICT") as raised:
        await _mr_rebase(database, run_dirs, row, root, has_rebase_bounce=True)

    assert "also moved member" not in str(raised.value)
    assert _held(database, row) == 1, "the member's move outlasts the root's stop"


async def test_a_members_rebase_commits_as_the_root_and_writes_no_identity_into_its_repository(
    database, run_dirs, tmp_path, monkeypatch
):
    """Kraft-ju36l (J3): the member is a worktree of its connected repository,
    whose config Kraft never writes. With no identity there or in the global
    config, Kraft's rebase of the member still commits, as the root's
    identity, handed to that one command; the worker's authorship stays."""
    row, root, member = await _workspace(database, run_dirs, tmp_path)
    connected = tmp_path / "pkg-connected"
    only_the_root_has_an_identity(monkeypatch, tmp_path, row)
    before = (connected / ".git" / "config").read_text()
    moved = _move_member_origin(tmp_path)

    status = await _mr_rebase(database, run_dirs, row, root)

    assert status == "done"
    assert git_read(member, "merge-base", "--is-ancestor", moved, "HEAD") == ""
    assert git_read(member, "log", "-1", "--format=%ae %ce") == f"t@t {ROOT_EMAIL}"
    assert (connected / ".git" / "config").read_text() == before


# -- Kraft-xngty in a member: its admin dir is the worker's to write too --

from types import SimpleNamespace  # noqa: E402

from kraft.adapters.forge import git as forge_git  # noqa: E402
from kraft.adapters.forge.run import _point_at_merged_members  # noqa: E402


def _refs(*repos) -> list[str]:
    """Each repository's branches and `refs/stash`: what an operator owns.
    Remote-tracking refs move with Kraft's own fetch."""
    fmt = "--format=%(refname) %(objectname)"
    return [git_read(r, "for-each-ref", fmt, "refs/heads", "refs/stash") for r in repos]


class _Merged:
    def __init__(self, sha):
        self.sha = sha

    async def find_mr(self, *, repo, branch):
        return SimpleNamespace(state="merged", merged_sha=self.sha)


async def _door(door, database, run_dirs, row, root, member, branch):
    if door == "mr_rebase":
        return await _mr_rebase(database, run_dirs, row, root)
    if door == "restore_branch":
        return kraft_builtins.restore_branch(member, branch, "main")
    if door == "commit_stragglers":
        (member / "calc.py").write_text("left behind\n")
        return await forge_git.commit_stragglers(member, branch=branch, base="main", message="w")
    await database.write(
        lambda c: c.execute(
            "UPDATE work_item_repos SET merge_state = 'merged' WHERE role = 'submodule'"
        )
    )
    sha = git_read(member, "rev-parse", "HEAD~1")
    return await _point_at_merged_members(_Merged(sha), database, root, branch, row["id"])


@pytest.mark.parametrize(
    ("kind", "door"),
    [
        pytest.param("rebase-merge", "mr_rebase", id="rebase-merge-member"),
        pytest.param("rebase-apply", "mr_rebase", id="rebase-apply-member"),
        pytest.param("HEAD", "mr_rebase", id="planted-head-member"),
        pytest.param(
            "MERGE_AUTOSTASH", "restore_branch", id="MERGE_AUTOSTASH-restore_branch-member"
        ),
        pytest.param(
            "MERGE_AUTOSTASH", "commit_stragglers", id="MERGE_AUTOSTASH-commit_stragglers-member"
        ),
        pytest.param("MERGE_AUTOSTASH", "pointer_bump", id="MERGE_AUTOSTASH-pointer_bump-member"),
        pytest.param(".lfsconfig", "pointer_bump", id="lfsconfig-pointer_bump-member"),
    ],
)
async def test_planted_state_in_a_members_admin_dir_never_moves_an_operator_ref(
    database, run_dirs, tmp_path, kind, door
):
    """Plan 1.1 `[member]`: a member is a worktree of its connected repository,
    so its admin dir -- HEAD and any operation state -- sits in that
    repository, and the worker writes it. Planted there, naming the member
    repository's own `main`, a Kraft rebase, checkout or commit in the member
    stops for a person and moves no ref of the member repository or its
    origin."""
    row, root, member = await _workspace(database, run_dirs, tmp_path)
    connected, branch = tmp_path / "pkg-connected", store.branch_for(row)
    write(connected, "operator.txt", "the operator's own\n")
    commit_all(connected, "operator work")
    _move_member_origin(tmp_path)
    admin = Path(git_read(member, "rev-parse", "--absolute-git-dir"))
    main, orig = (
        git_read(connected, "rev-parse", "main"),
        git_read(connected, "rev-parse", "main~1"),
    )
    if kind in ("rebase-merge", "rebase-apply"):
        (admin / kind).mkdir()
        for name, text in {"head-name": "refs/heads/main", "orig-head": orig, "onto": main}.items():
            (admin / kind / name).write_text(f"{text}\n")
        (admin / kind / "interactive").write_text("")
    else:
        # An operator branch at the member's own commit, so nothing but the
        # guard stands between Kraft and moving it.
        git(connected, "branch", "side", branch)
    if kind == "MERGE_AUTOSTASH":
        (member / "calc.py").write_text("the worker's stash\n")
        stash = git_read(member, "stash", "create")
        git(member, "checkout", "--", "calc.py")
        (admin / "MERGE_AUTOSTASH").write_text(f"{stash}\n")
    if kind == "HEAD" or door == "restore_branch":
        (admin / "HEAD").write_text("ref: refs/heads/side\n")
    if kind == ".lfsconfig":
        # git-lfs's smudge in the checkout would fetch from the server it names.
        write(member, ".lfsconfig", "[lfs]\n\turl = http://127.0.0.1:1/elsewhere\n")
    before, head = _refs(connected, tmp_path / "pkg"), git_read(member, "rev-parse", "HEAD")

    try:
        status = await _door(door, database, run_dirs, row, root, member, branch)
    except RuntimeError:
        status = "raised"

    assert _refs(connected, tmp_path / "pkg") == before
    assert status in ("raised", "config_error")
    if kind == ".lfsconfig":
        assert git_read(member, "rev-parse", "HEAD") == head, "no checkout ran"
