"""`inplace.rebase` (`kraft.inplace.rebasing`): an in-place item's branch
brought onto a newer base without moving the person's checkout, or forcing
anything in it."""

from __future__ import annotations

import asyncio
import subprocess
import time
from pathlib import Path

import pytest
from support.api import _force_node, _paused, _poll_events, _set_status
from support.harness import IN_PLACE, commit_all, git, v1_named_chain, write
from support.rebasing import _behind_origin, _snapshot
from support.taking import _head, _prepared

from kraft import builtins, inplace, store


def _contains_origin_main(repo, branch) -> bool:
    done = subprocess.run(
        ["git", "merge-base", "--is-ancestor", "refs/remotes/origin/main", branch], cwd=repo
    )
    return done.returncode == 0


#: Another worktree's `git stash push`, landing mid-rebase: the stash is shared.
_THEIR_STASH = "echo theirs > other.txt; git stash push -q -u -- other.txt"


@pytest.mark.parametrize(
    ("hook", "older"),
    [(None, False), (_THEIR_STASH, False), ("git stash drop -q", True)],
    ids=["plain", "another-stash-meanwhile", "an-older-autostash-uncovered-meanwhile"],
)
async def test_rebase_in_the_checkout_keeps_the_persons_edits(
    item_on, database, run_dirs, repo, hook, older
):
    """`older`: an autostash an earlier rebase kept, under another stash that
    is dropped mid-rebase; older than this rebase, so never taken for its own."""
    it, branch = await _behind_origin(item_on, database, run_dirs, repo)
    git(repo, "checkout", "-q", branch)
    if older:
        write(repo, "f", "an earlier edit\n")
        kept = git(repo, "stash", "create")
        git(repo, "checkout", "-q", "--", "f")
        git(repo, "stash", "store", "-m", "autostash", kept)
        write(repo, "other.txt", "theirs\n")
        git(repo, "stash", "push", "-q", "-u", "--", "other.txt")
    write(repo, "f", "the person's edit\n")
    if hook is not None:
        write(repo, ".git/hooks/post-rewrite", f"#!/bin/sh\n{hook}\n").chmod(0o755)
    git(repo, "config", "rebase.updateRefs", "true")
    git(repo, "branch", "theirs", branch)  # never moved along with the item's

    head = await inplace.rebase(run_dirs, it.row(), base="main")

    assert head == git(repo, "rev-parse", "refs/remotes/origin/main")
    assert _contains_origin_main(repo, branch)
    assert _head(repo) == f"refs/heads/{branch}"
    assert (repo / "main.txt").is_file() and (repo / "item.txt").is_file()
    assert (repo / "f").read_text() == "the person's edit\n"
    assert git(repo, "status", "--porcelain") == "M f"
    assert len(git(repo, "stash", "list").splitlines()) == (hook is not None)
    assert not _contains_origin_main(repo, "theirs")


@pytest.mark.parametrize(
    ("main_writes", "hook", "unmerged"),
    [
        ("f", None, ["f"]),
        ("main.txt", ("post-rewrite", "echo the hook >> f"), []),
        ("main.txt", ("pre-rebase", "echo the hook >> f; exit 1"), []),
    ],
    ids=["clash", "put-back-refused", "never-started-put-back-refused"],
)
async def test_an_autostash_clash_raises_with_the_stash_and_leaves_it(
    item_on, database, run_dirs, repo, main_writes, hook, unmerged
):
    """The 2026-10-17 experiment: git exits 0, leaves `f` unmerged and keeps
    the person's edit as a stash entry. A hook that writes `f` mid-rebase
    makes git refuse the put-back outright: exit 0, and nothing unmerged;
    one that refuses the rebase too leaves the branch where it was."""
    it, branch = await _behind_origin(item_on, database, run_dirs, repo, main_writes=main_writes)
    git(repo, "checkout", "-q", branch)
    write(repo, "f", "the person's edit\n")
    if hook is not None:
        write(repo, f".git/hooks/{hook[0]}", f"#!/bin/sh\n{hook[1]}\n").chmod(0o755)

    with pytest.raises(inplace.AutostashClash) as raised:
        await inplace.rebase(run_dirs, it.row(), base="main")

    assert raised.value.paths == unmerged
    assert git(repo, "rev-parse", "refs/stash") == raised.value.stash
    assert git(repo, "show", f"{raised.value.stash}:f") == "the person's edit"
    assert git(repo, "stash", "list") == "stash@{0}: autostash"
    assert raised.value.stash in str(raised.value) and "f" in str(raised.value)
    assert str(raised.value).endswith("then retry the item")
    assert "after rebasing" not in str(raised.value), "the branch may not have moved"


async def test_a_conflicting_rebase_in_the_checkout_aborts_and_puts_the_edits_back(
    item_on, database, run_dirs, repo
):
    it, branch = await _behind_origin(item_on, database, run_dirs, repo, main_writes="item.txt")
    git(repo, "checkout", "-q", branch)
    write(repo, "f", "the person's edit\n")
    tip = git(repo, "rev-parse", branch)

    with pytest.raises(builtins.RebaseConflict, match="item.txt"):
        await inplace.rebase(run_dirs, it.row(), base="main")

    assert (_head(repo), git(repo, "rev-parse", branch)) == (f"refs/heads/{branch}", tip)
    assert git(repo, "status", "--porcelain") == "M f"
    assert (repo / "f").read_text() == "the person's edit\n"
    assert git(repo, "stash", "list") == ""


@pytest.mark.parametrize("clashes", [False, True], ids=["clean", "clash-named-over-the-cancel"])
async def test_a_cancel_mid_rebase_in_the_checkout_waits_for_git(
    item_on, database, run_dirs, repo, clashes
):
    it, branch = await _behind_origin(
        item_on, database, run_dirs, repo, main_writes="f" if clashes else "main.txt"
    )
    git(repo, "checkout", "-q", branch)
    write(repo, "f", "the person's edit\n")
    git_is_running = repo / ".git" / "rebase-hook-ran"
    write(repo, ".git/hooks/pre-rebase", f"#!/bin/sh\ntouch '{git_is_running}'\nsleep 1\n").chmod(
        0o755
    )
    rebasing = asyncio.ensure_future(inplace.rebase(run_dirs, it.row(), base="main"))
    while not git_is_running.exists():
        assert not rebasing.done(), "the rebase ended before git ran its hook"
        await asyncio.sleep(0.01)
    rebasing.cancel()

    with pytest.raises(inplace.AutostashClash if clashes else asyncio.CancelledError):
        await rebasing

    assert _contains_origin_main(repo, branch), "git was cut off, or left running"
    assert git(repo, "status", "--porcelain") == ("UU f" if clashes else "M f")
    assert not inplace._lock(repo).locked()


def _ignored_file_the_base_tracks(repo, branch) -> str:
    write(repo, ".git/info/exclude", "secret.env\n")
    write(repo, "secret.env", "MY SECRET\n")
    return "secret.env"


def _side_branch(repo, branch, name, body) -> None:
    """`side`, forked where `branch` did, writing `name`."""
    git(repo, "checkout", "-q", "-b", "side", f"{branch}~1")
    write(repo, name, body)
    commit_all(repo, "side")
    git(repo, "checkout", "-q", branch)


def _the_persons_merge_under_way(repo, branch) -> str:
    _side_branch(repo, branch, "side.txt", "side\n")
    git(repo, "merge", "-q", "--no-ff", "--no-commit", "side")
    return "operation in progress"


def _unmerged_after_a_stash_pop(repo, branch) -> str:
    write(repo, "f", "the person's edit\n")
    git(repo, "stash", "push", "-q")
    write(repo, "f", "committed meanwhile\n")
    commit_all(repo, "f again")
    subprocess.run(["git", "stash", "pop", "-q"], cwd=repo, capture_output=True)
    return "unmerged paths: f"


def _ignored_after_the_branch_stopped_tracking_it(repo, branch) -> str:
    """The base still tracks it: checking the base out writes it, before the
    branch's own commit deletes it again."""
    git(repo, "rm", "-q", "--cached", "secret.env")
    write(repo, ".gitignore", "secret.env\n")
    commit_all(repo, "stop tracking secret.env")
    write(repo, "secret.env", "MY SECRET\n")
    return "secret.env"


def _ignored_file_a_branch_commit_wrote(repo, branch) -> str:
    """Neither end tracks it, but replaying the commit that did writes it."""
    write(repo, "secret.env", "the branch's\n")
    commit_all(repo, "track secret.env")
    _ignored_after_the_branch_stopped_tracking_it(repo, branch)
    return "secret.env"


_NEW_TRACKED = {"main_writes": "secret.env"}


@pytest.mark.parametrize(
    ("arrange", "setup"),
    [
        (_ignored_file_the_base_tracks, _NEW_TRACKED),
        (_ignored_after_the_branch_stopped_tracking_it, {"base_tracks": "secret.env"}),
        (_ignored_file_a_branch_commit_wrote, {}),
        (_the_persons_merge_under_way, _NEW_TRACKED),
        (_unmerged_after_a_stash_pop, _NEW_TRACKED),
    ],
    ids=[
        "ignored-file-the-base-tracks",
        "ignored-file-the-branch-untracked",
        "ignored-file-a-branch-commit-wrote",
        "the-persons-merge",
        "unmerged-path",
    ],
)
async def test_a_rebase_in_the_checkout_refuses_what_it_would_force(
    item_on, database, run_dirs, repo, arrange, setup
):
    it, branch = await _behind_origin(item_on, database, run_dirs, repo, **setup)
    git(repo, "checkout", "-q", branch)
    named = arrange(repo, branch)
    before = _head(repo), git(repo, "rev-parse", branch), git(repo, "status", "--porcelain")
    files = {p: (repo / p).read_bytes() for p in ("f", "secret.env") if (repo / p).exists()}

    with pytest.raises(inplace.CheckoutRefused, match=named):
        await inplace.rebase(run_dirs, it.row(), base="main")

    assert (_head(repo), git(repo, "rev-parse", branch), git(repo, "status", "--porcelain")) == (
        before
    )
    assert {p: (repo / p).read_bytes() for p in files} == files


@pytest.mark.parametrize("theirs", ["MERGE_HEAD", "rebase-merge"], ids=["merge", "rebase"])
async def test_an_operation_begun_after_the_look_is_refused_in_the_checkouts_words(
    item_on, database, run_dirs, repo, monkeypatch, theirs
):
    """Never a worktree's advice to delete the operation's state, and a rebase,
    which detaches HEAD, is never taken for the checkout leaving the branch."""
    it, branch = await _behind_origin(item_on, database, run_dirs, repo, main_writes="secret.env")
    git(repo, "checkout", "-q", branch)
    if theirs == "MERGE_HEAD":
        _the_persons_merge_under_way(repo, branch)
    else:
        subprocess.run(["git", "rebase", "-x", "false", "HEAD~1"], cwd=repo, capture_output=True)
        looks = iter([True])  # still on the branch when Kraft looked
        on = inplace._on
        monkeypatch.setattr(inplace.rebasing, "_on", lambda *a: next(looks, False) or on(*a))
    monkeypatch.setattr(inplace.rebasing, "_settled", lambda _: None)  # theirs began after the look

    with pytest.raises(inplace.CheckoutRefused, match="operation in progress") as refused:
        await inplace.rebase(run_dirs, it.row(), base="main")

    assert "delete" not in str(refused.value)
    assert (Path(git(repo, "rev-parse", "--absolute-git-dir")) / theirs).exists()


async def test_a_failed_rebase_never_aborts_the_persons_own(
    item_on, database, run_dirs, repo, monkeypatch
):
    """Theirs, started between Kraft's check and its rebase: left alone."""
    it, branch = await _behind_origin(item_on, database, run_dirs, repo)
    monkeypatch.setattr(inplace.rebasing, "_on", lambda *_: True)  # theirs began after the look
    git(repo, "checkout", "-q", branch)
    _side_branch(repo, branch, "item.txt", "side's\n")
    subprocess.run(["git", "rebase", "side"], cwd=repo, capture_output=True)
    theirs = git(repo, "rev-parse", "side")
    head = git(repo, "rev-parse", "refs/remotes/origin/main")

    with pytest.raises(inplace.CheckoutRefused, match="did not start"):
        inplace._rebase_in_checkout(repo, branch, head, "main", None)

    gitdir = Path(git(repo, "rev-parse", "--absolute-git-dir"))
    assert (gitdir / "rebase-merge" / "onto").read_text().strip() == theirs


async def test_the_rebase_in_the_checkout_never_rebases_the_branch_it_moved_to(
    item_on, database, run_dirs, repo
):
    """Switched off the item's branch after Kraft chose to rebase in place."""
    it, branch = await _behind_origin(item_on, database, run_dirs, repo)
    head, tip = git(repo, "rev-parse", "refs/remotes/origin/main"), git(repo, "rev-parse", "main")

    with pytest.raises(inplace.CheckoutRefused, match=f"left {branch}"):
        inplace._rebase_in_checkout(repo, branch, head, "main", None)

    assert (_head(repo), git(repo, "rev-parse", "main")) == ("refs/heads/main", tip)


async def test_a_branch_deleted_at_the_throwaway_add_is_never_made_again(
    item_on, database, run_dirs, repo, monkeypatch
):
    it, branch = await _behind_origin(item_on, database, run_dirs, repo)
    real = builtins._run_git_group

    def deleted_first(args, **kw):
        if args[1:3] == ["worktree", "add"]:
            git(repo, "branch", "-q", "-D", branch)
        return real(args, **kw)

    monkeypatch.setattr(builtins, "_run_git_group", deleted_first)

    with pytest.raises(inplace.CheckoutRefused, match="is gone"):
        await inplace.rebase(run_dirs, it.row(), base="main")

    assert git(repo, "branch", "--list", branch) == ""
    assert list(run_dirs.scratch.iterdir()) == []


def _slow_take(*_):
    time.sleep(0.4)
    raise inplace.CheckoutRefused("refused")


def _slow_conflict(*_):
    time.sleep(0.4)  # an abort that failed, say: the unmerged path is still there
    raise builtins.RebaseConflict("conflict", ("f",))


@pytest.mark.parametrize("which", ["take", "rebase"])
async def test_a_cancel_reports_nothing_but_the_cancel(
    item_on, database, run_dirs, repo, monkeypatch, which
):
    """What the thread ended with is never logged as unhandled, nor read
    again as something else."""
    it, branch = await _prepared(item_on, database, run_dirs, repo)
    write(repo, "f", "base\n")
    commit_all(repo, "f")
    _unmerged_after_a_stash_pop(repo, branch)
    assert git(repo, "status", "--porcelain") == "UU f"
    unhandled = []
    asyncio.get_running_loop().set_exception_handler(lambda _, ctx: unhandled.append(ctx))
    if which == "take":
        monkeypatch.setattr(inplace.taking, "_take", _slow_take)
        running = inplace.take(database, run_dirs, it.row(), attachments=[])
    else:
        monkeypatch.setattr(inplace.rebasing, "_rebase_in_checkout", _slow_conflict)
        running = inplace.rebase_in_checkout(repo, branch, "HEAD", "main", None)
    task = asyncio.ensure_future(running)
    await asyncio.sleep(0.1)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0.1)

    assert unhandled == []


async def test_a_slow_throwaway_checkout_does_not_hold_up_the_server(
    item_on, database, run_dirs, repo
):
    it, branch = await _behind_origin(item_on, database, run_dirs, repo)
    write(repo, ".git/hooks/post-checkout", "#!/bin/sh\nsleep 1\n").chmod(0o755)
    rebasing = asyncio.ensure_future(inplace.rebase(run_dirs, it.row(), base="main"))
    longest, last = 0.0, time.monotonic()
    while not rebasing.done():
        await asyncio.sleep(0.05)
        longest, last = max(longest, time.monotonic() - last), time.monotonic()

    await rebasing
    assert longest < 0.8, "the loop stood still while git checked the branch out"


async def test_a_rebase_waits_for_the_checkouts_lock(item_on, database, run_dirs, repo):
    """A take holds it while it switches: which way to rebase is read after."""
    it, branch = await _behind_origin(item_on, database, run_dirs, repo)
    lock = inplace._lock(repo)
    lock.acquire()
    try:
        rebasing = asyncio.ensure_future(inplace.rebase(run_dirs, it.row(), base="main"))
        await asyncio.sleep(0.3)
        assert not rebasing.done()
        git(repo, "checkout", "-q", branch)  # what the take did meanwhile
    finally:
        lock.release()

    await rebasing

    assert _contains_origin_main(repo, branch)
    assert not run_dirs.scratch.exists(), "rebased in the checkout, as it now is"


async def test_rebase_of_an_item_not_yet_started_does_nothing(item_on, run_dirs, repo):
    it = await item_on(v1_named_chain(run_dirs.base / "t"), wid="w1", target=IN_PLACE)

    assert await inplace.rebase(run_dirs, it.row(), base="main") is None
    assert git(repo, "branch", "--list", store.branch_for(it.row())) == ""


@pytest.mark.parametrize(
    ("conflicts", "left_by_a_killed_server"),
    [(False, False), (True, False), (False, True)],
    ids=["rebased", "conflict", "after-a-killed-server"],
)
async def test_rebase_off_the_branch_never_moves_the_checkout(
    item_on, database, run_dirs, repo, conflicts, left_by_a_killed_server
):
    it, branch = await _behind_origin(
        item_on, database, run_dirs, repo, main_writes="item.txt" if conflicts else "main.txt"
    )
    if left_by_a_killed_server:  # it holds the branch: git checks it out once
        git(repo, "worktree", "add", "-q", str(run_dirs.scratch / "w1-0dead0ff"), branch)
    write(repo, "calc.py", "# the person's edit\n")
    write(repo, "mine.txt", "the person's own file\n")
    before, tip = _snapshot(repo), git(repo, "rev-parse", branch)

    if conflicts:
        with pytest.raises(builtins.RebaseConflict, match="item.txt"):
            await inplace.rebase(run_dirs, it.row(), base="main")
        assert git(repo, "rev-parse", branch) == tip
    else:
        await inplace.rebase(run_dirs, it.row(), base="main")
        assert _contains_origin_main(repo, branch)

    assert _snapshot(repo) == before
    assert list(run_dirs.scratch.iterdir()) == []
    assert git(repo, "worktree", "list", "--porcelain").count("worktree ") == 1


def _stop_after_rebase_raises(client, repo, monkeypatch, verb, raised, paused_meanwhile=False):
    """The stop `verb` writes when the in-place rebase raises `raised`."""
    wid = _paused(client, repo, in_place=True)
    _force_node(wid, "implementation", "paused" if verb == "resume" else "needs_human")

    async def rebase(*_, **__):
        if paused_meanwhile:  # the stash is named all the same
            _set_status(wid, "paused")
        raise raised

    monkeypatch.setattr(inplace, "rebase", rebase)

    r = client.post(f"/api/work-items/{wid}/{verb}", json={})

    assert r.status_code == 200, r.text
    assert client.get(f"/api/work-items/{wid}").json()["status"] == "needs_human"
    events = _poll_events(client, wid, "work_item_needs_human")
    return [e for e in events if e["type"] == "work_item_needs_human"][-1]["payload"]


@pytest.mark.parametrize(
    "paused_meanwhile", [False, True], ids=["autostash-clash", "clash-as-a-pause-lands"]
)
@pytest.mark.parametrize("verb", ["resume", "retry"])
def test_an_autostash_clash_stops_the_item_as_checkout(
    client, repo, monkeypatch, verb, paused_meanwhile
):
    raised = inplace.AutostashClash("your edits to f clash", ["f"], "5ca1ab1e")

    stop = _stop_after_rebase_raises(client, repo, monkeypatch, verb, raised, paused_meanwhile)

    assert (stop["kind"], stop["reason"]) == ("checkout", str(raised))
    assert stop["facts"] == {"paths": ["f"], "stash": "5ca1ab1e"}


@pytest.mark.parametrize("verb", ["resume", "retry"])
def test_a_refused_in_place_rebase_stops_the_item_as_checkout(client, repo, monkeypatch, verb):
    raised = inplace.CheckoutRefused("the branch is gone", ["g"])

    stop = _stop_after_rebase_raises(client, repo, monkeypatch, verb, raised)

    assert (stop["kind"], stop["reason"]) == ("checkout", str(raised))


#: The conflict resolver's task, which in place runs `git rebase --autostash`
#: in the person's checkout (`prompts._RESOLVE_IN`, Kraft-xn3zb.27).
_RESOLVER = "implementation.on_base_changed.on_conflict.main.resolve"
_UNDER_WAY = "has a git operation in progress"
_EDITED = "which you had edited"


@pytest.mark.parametrize(
    ("main_writes", "hook", "then", "stop"),
    [
        ("main.txt", None, None, None),
        ("item.txt", None, "continue", None),
        ("f", None, None, ["f"]),
        ("f", None, "commit-f", []),
        ("f", None, "commit-first", ["f"]),
        ("main.txt", ("post-rewrite", "echo the hook >> f"), None, []),
        ("item.txt", None, "leave", _UNDER_WAY),
        ("g", None, "elsewhere", None),
        ("main.txt", None, "elsewhere-at-the-new-base", None),
        ("main.txt", None, "elsewhere-at-the-tip", None),
        ("main.txt", None, "rebase-twice", ["f"]),
        ("main.txt", None, "elsewhere-after-a-pull", None),
        ("main.txt", None, "elsewhere-after-a-pull-by-url", None),
        ("item.txt", None, "merge-committed", ["f"]),
        ("f", None, "older-git", ["f"]),
        ("main.txt", None, "stash-pop-conflicts", None),
    ],
    ids=[
        "resolved",
        "conflict-resolved",
        "clash",
        "clash-then-committed",
        "committed-then-clash",
        "put-back-refused",
        "left-mid-rebase",
        "another-worktrees-autostash",
        "another-worktrees-autostash-at-the-new-base",
        "another-worktree-at-the-tip",
        "rebased-twice",
        "pulled-then-another-at-the-new-base",
        "pulled-by-url-then-another-at-the-new-base",
        "merge-conflict-committed-then-clash",
        "clash-in-an-older-gits-reflog",
        "unmerged-from-a-stash-pop-after-the-rebase",
    ],
)
async def test_an_agents_autostash_rebase_is_checked_after_its_task(
    item_on, database, run_dirs, repo, tmp_path, main_writes, hook, then, stop
):
    """A rebase the person's edits rode through stops nothing; one whose
    put-back clashed, or that git refused (exit 0 either way), stops as
    `checkout` naming the stash, as Kraft's own does, and still says a path of
    theirs the branch now changes. One left mid-conflict is the person's to
    finish: its unmerged paths are no clash. The stash is shared: another
    worktree's autostash is never this task's."""
    it, branch = await _behind_origin(
        item_on, database, run_dirs, repo, main_writes=main_writes, base_tracks="g"
    )
    git(repo, "checkout", "-q", branch)  # the take
    tip = git(repo, "rev-parse", branch)
    write(repo, "f", "the person's edit\n")
    if hook is not None:
        write(repo, f".git/hooks/{hook[0]}", f"#!/bin/sh\n{hook[1]}\n").chmod(0o755)
    await inplace.mark_task(database, run_dirs, it.row(), repo, "implementation", _RESOLVER)

    # At the real time, as the agent's: the check reads timed reflogs.
    def agent_commits() -> None:
        write(repo, "agent.txt", "the agent's\n")
        git(repo, "add", "--", "agent.txt")
        subprocess.run(
            ["git", "commit", "-q", "-m", "agent", "--", "agent.txt"], cwd=repo, check=True
        )

    def upstream_again(path: str) -> None:  # origin's main moves on again, over `path`
        up = tmp_path / "up"
        git(repo, "worktree", "add", "-q", "--detach", str(up), "refs/remotes/origin/main")
        write(up, path, "upstream again\n")
        commit_all(up, "upstream again")
        git(up, "push", "-q", "origin", "HEAD:main")
        git(repo, "worktree", "remove", "--force", str(up))

    if then == "commit-first":  # its autostash is then on that commit, not the tip it found
        agent_commits()
    onto = git(repo, "rev-parse", "refs/remotes/origin/main")
    rebases = then != "elsewhere-at-the-tip"
    if rebases:
        # A pull's every reflog entry is named `pull …`: only its `(start)` started it.
        # By URL, a colon comes before that phase.
        pull = ["pull", "-q", "--rebase", "--autostash"]
        if then == "merge-committed":  # f too: the put-back at the merge's commit clashes
            upstream_again("f")
            onto = git(repo, "rev-parse", "refs/remotes/origin/main")
        by_url = git(repo, "remote", "get-url", "origin")
        how = {
            "elsewhere-after-a-pull": [*pull, "origin", "main"],
            "elsewhere-after-a-pull-by-url": [*pull, by_url, "main"],
            "merge-committed": ["merge", "--no-edit", "--autostash", onto],
        }.get(then, ["rebase", "--autostash", onto])
        done = subprocess.run(["git", *how], cwd=repo)
        if main_writes == "item.txt":  # the conflict
            assert done.returncode != 0
    else:  # an ordinary task: no rebase here at all
        agent_commits()
    if then == "continue":  # resolved as the agent is told
        write(repo, "item.txt", "the item's, on main's newer\n")
        git(repo, "add", "--", "item.txt")
        git(repo, "-c", "core.editor=true", "rebase", "--continue")
    if then == "merge-committed":  # resolved; git writes only `commit (merge):`
        write(repo, "item.txt", "the item's, on main's newer\n")
        git(repo, "add", "--", "item.txt")
        subprocess.run(["git", "commit", "-q", "--no-edit"], cwd=repo)
    if then == "older-git":  # git 2.25 and older name a rebase's entries `rebase: …`
        log = repo / ".git" / "logs" / "HEAD"
        old = log.read_text().replace("rebase (start): checkout", "rebase: checkout")
        old = old.replace("rebase (pick): ", "rebase: ")
        log.write_text(old.replace("rebase (finish): returning", "rebase finished: returning"))
    if then == "stash-pop-conflicts":  # unmerged paths, but no autostash of the rebase's
        write(repo, "g", "the agent's, stashed\n")
        git(repo, "stash", "push", "-q", "--", "g")
        write(repo, "g", "the agent's, committed\n")
        git(repo, "commit", "-q", "-m", "agent", "--", "g")
        assert subprocess.run(["git", "stash", "pop"], cwd=repo).returncode != 0
        assert git(repo, "diff", "--name-only", "--diff-filter=U") == "g"
    if then == "commit-f":  # the clashed file, resolved and committed against the prompt
        write(repo, "f", "main's and the person's\n")
        git(repo, "add", "--", "f")
        git(repo, "commit", "-q", "-m", "agent", "--", "f")
    if then == "rebase-twice":  # clean, then again from the rebased tip, clashing on f
        upstream_again("f")
        subprocess.run(["git", "rebase", "--autostash", "refs/remotes/origin/main"], cwd=repo)
    if (then or "").startswith("elsewhere"):  # a pull in a second worktree clashes meanwhile
        theirs = tmp_path / "theirs"
        # Behind, at the local main; at the new base this checkout's rebase checked
        # out; or at the very tip this task found.
        at = {"elsewhere": "main", "elsewhere-at-the-tip": tip}.get(then, onto)
        git(repo, "worktree", "add", "-q", "-b", "theirs", str(theirs), at)
        if then != "elsewhere":
            upstream_again("g")
        write(theirs, "g", "their edit in the other worktree\n")
        subprocess.run(["git", "rebase", "--autostash", "origin/main"], cwd=theirs)
        assert git(repo, "stash", "list") == "stash@{0}: autostash"

    reason = await inplace.check_task(
        database, run_dirs, it.row(), repo, "implementation", _RESOLVER
    )

    if stop is None:
        assert (reason, it.row()["stop_kind"]) == (None, None)
        assert not rebases or git(repo, "merge-base", branch, onto) == onto, "rebased onto it"
        assert (repo / "f").read_text() == "the person's edit\n"
        kept = (then or "").startswith("elsewhere") or then == "stash-pop-conflicts"
        assert (git(repo, "stash", "list") == "") != kept
        return
    assert it.row()["stop_kind"] == "checkout"
    facts = it.events("work_item_needs_human")[-1]["payload"]["facts"]
    if stop == _UNDER_WAY:
        assert _UNDER_WAY in reason and "clash" not in reason
        assert "held by its autostash" in reason
        assert "stash" not in facts
        return
    stash = git(repo, "rev-parse", "refs/stash")
    assert (facts["paths"], facts["stash"]) == (stop, stash)
    assert git(repo, "show", f"{stash}:f") == "the person's edit"
    assert stash in reason and _RESOLVER in reason
    assert "the agent committed" not in reason, "a put-back may have merged it, not a commit"
    upstream_wrote_f = main_writes == "f" or then in ("rebase-twice", "merge-committed")
    assert (_EDITED in reason) == upstream_wrote_f, "the overlap is still said"
