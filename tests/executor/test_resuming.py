import asyncio

import pytest
from support.harness import NO_SETUP, commit_all, entry_of, git, make_repo, v1_named_chain

from kraft import executor, ids, policy, store
from kraft.executor import resuming
from kraft.executor import walk as walk_mod


def _quick_task(tmp_path):
    """The shipped gateless `quick-task` (its agent never launches here)."""
    return v1_named_chain(tmp_path / "templates")


def _resume(database, run_dirs, it, *, repo_entry=NO_SETUP, **kwargs):
    return executor.resume(
        database,
        run_dirs,
        work_item_id=it.id,
        adopted={},
        launch=executor.LaunchContext(repo_entry=repo_entry),
        **kwargs,
    )


async def test_reconcile_accepts_a_done_with_concerns_session(
    item_on, database, run_dirs, tmp_path
):
    """A resume over a node whose only session ended `done_with_concerns` must
    advance the chain, not report 'did not resolve cleanly'."""
    it = await item_on(_quick_task(tmp_path), "implementation", worktree=True)
    await it.session("s-impl", "implementation.main.implement", "done_with_concerns")

    assert await _resume(database, run_dirs, it) == "completed"
    assert it.status() == "completed"


async def test_reconcile_reuses_a_done_measuring_session_after_a_crash(item_on, database, run_dirs):
    """Kraft-gl9d, the story from the spec's Why section: a crash mid-`verify`
    that already saw one measuring task exit 'done' must not spend a second
    agent session re-confirming it on reconciliation -- only the failed task
    is redispatched. The fix loop's cap (attempts=0) trips on the very first
    bump, so this proves the point without needing a working fix agent."""
    it = await item_on(
        """
        - id: verify
          kind: exec
          tasks:
            - {id: suite, kind: subprocess, command: "false"}
            - {id: review, kind: subprocess, command: "true"}
          fix_loop:
            tasks: [{id: fix, kind: subprocess, command: "true"}]
        """,
        "verify",
    )
    # Build the worktree by hand, bypassing env_setup, the same way
    # test_reconcile_accepts_a_done_with_concerns_session does above --
    # `ensure_worktree` is idempotent on an existing directory, so
    # `executor.resume`'s own call to it just returns this untouched.
    it.worktree.mkdir(parents=True)
    git(it.worktree, "init", "-q", "-b", "main")
    (it.worktree / "f.txt").write_text("x")
    head = commit_all(it.worktree, "init")
    await it.session("s-done", "verify.main.review", "done", head_sha=head)
    await it.session("s-failed", "verify.main.suite", "failed", head_sha=head)

    # A zero cap cannot be built through the constructor (nor written in
    # a policy.yaml); force one so the first bump breaches.
    zero = policy.Cap(1, 3600)
    object.__setattr__(zero, "attempts", 0)
    pol = policy.Policy(loops={"verify.fix_loop": zero}, default=zero, auto_escalate_stuck=False)

    result = await _resume(database, run_dirs, it, policy=pol)

    assert result == "needs_human"  # verify.fix_loop's attempts=0 cap breaches on the first bump
    hooks = [s["hook_point"] for s in it.sessions("verify")]
    # the done review was never redispatched; the failed test was
    assert hooks.count("verify.main.review") == 1
    assert hooks.count("verify.main.suite") == 2


async def test_reconcile_reproduces_kraft_s15p0s_discarded_plan_session(
    item_on, database, run_dirs
):
    """The exact shape Kraft-s15p0 recorded: a single-task node whose first
    attempt failed alongside a failed escalation, and whose second attempt's
    task succeeded alongside a done escalation. `len(final) == len(tasks)`
    must be checked against attempt 2's own task row only -- 4 worker_sessions
    rows exist in total, but only 1 is the node's own current-attempt task."""
    it = await item_on(
        """
        - id: plan
          kind: exec
          tasks: [{id: author, kind: agent, harness: claude, prompt: p}]
        """,
        "plan",
        worktree=True,
    )
    # Attempt 1: the task fails, an escalation over it also fails.
    await it.session("s-task-1", "plan.main.author", "failed")
    await it.session("s-esc-1", "escalation", "failed")
    # Attempt 2 (a retry): the escalation succeeds, then the task
    # itself succeeds -- the server restarts here, mid-session, in
    # Kraft-s15p0's own story, and `session_reattached` adopts it.
    await database.write(lambda c: store.enter_node(c, it.id, "plan"))
    await it.session("s-esc-2", "escalation", "done")
    await it.session("s-task-2", "plan.main.author", "done")

    assert await _resume(database, run_dirs, it) == "completed"
    assert it.status() == "completed"


async def test_reconcile_still_needs_human_when_latest_attempt_failed(
    item_on, database, run_dirs, tmp_path
):
    """Only the latest attempt's status is authoritative — an earlier done
    attempt does not rescue a task whose most recent attempt failed."""
    it = await item_on(_quick_task(tmp_path), "implementation", worktree=True)
    await it.session("s-impl-1", "implementation.main.implement", "done")
    await it.session("s-impl-2", "implementation.main.implement", "failed")

    assert await _resume(database, run_dirs, it) == "needs_human"
    assert it.status() == "needs_human"
    assert it.row()["stop_kind"] == "failed"


async def test_reconcile_needs_human_with_a_question_when_the_latest_attempt_asked(
    item_on, database, run_dirs, tmp_path
):
    """The `question` branch of `resuming.reconcile_current_node`'s stop: every
    session that did not advance asked a question, so the kind is `question`,
    not the generic `failed`."""
    it = await item_on(_quick_task(tmp_path), "implementation", worktree=True)
    await it.session("s-impl", "implementation.main.implement", "needs_context")

    assert await _resume(database, run_dirs, it) == "needs_human"
    assert it.row()["stop_kind"] == "question"


async def test_resume_threads_local_files_from_the_launch_context(
    item_on, database, run_dirs, tmp_path
):
    """Kraft-gxcmy's production wiring, the resume-side copy of the check in
    `test_executor_walk.py::test_run_once_threads_local_files_from_the_launch_context`.
    `resume_once` (`resuming.py:167`) is a copy-paste of `run_once`'s
    `local_files=` line -- a copy-paste that could just as easily have been
    dropped. Resuming a freshly-intaken item (crash before the first
    `load_chain`, `current_node_id` still NULL) takes `resume`'s own
    worktree-creation path rather than reusing one `run_once` already made, so
    this actually exercises `_carry_local_files`, not just an early return."""
    repo = make_repo(tmp_path)
    (repo / ".gitignore").write_text(".python-version\n")
    commit_all(repo, "ignore the pin")
    (repo / ".python-version").write_text("3.11\n")
    # No env node in V1: the worktree is prepared before the first node.
    it = await item_on(
        "[{id: work, kind: exec, tasks: [{id: noop, kind: subprocess, command: 'true'}]}]",
        repo=repo,
    )

    repo_entry = entry_of({"local_files": [".python-version"], "setup_command": ""})
    assert await _resume(database, run_dirs, it, repo_entry=repo_entry) == "completed"
    assert (it.worktree / ".python-version").read_text() == "3.11\n"


async def test_cancelling_the_resumed_walk_leaves_an_adopted_sessions_task_running(
    item_on, database, run_dirs, tmp_path
):
    """A door that cancels the resumed walk (a pause, a skip) must not cancel the session's own
    task it waits on: that task goes on closing its sandbox and sweeping."""
    it = await item_on(_quick_task(tmp_path), "implementation", worktree=True)
    await it.session("s-impl", "implementation.main.implement", "done")
    adopted = asyncio.ensure_future(asyncio.Event().wait())
    node = next(n for n in walk_mod.chain_of(it.row()).chain.nodes if n.id == "implementation")
    waiting = asyncio.ensure_future(
        resuming.reconcile_current_node(
            database, it.id, node, {ids.qualified(it.id, "s-impl"): adopted}
        )
    )
    await asyncio.sleep(0.05)
    assert not waiting.done()
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    assert not adopted.done()
    adopted.cancel()
    await asyncio.gather(adopted, return_exceptions=True)


async def test_an_adopted_sessions_crash_reaches_the_resumed_walk(
    item_on, database, run_dirs, tmp_path
):
    """The task's own error still reaches the walk, which stops the item for it."""
    it = await item_on(_quick_task(tmp_path), "implementation", worktree=True)
    await it.session("s-impl", "implementation.main.implement", "done")

    async def crash():
        raise RuntimeError("the adopted session's cleanup crashed")

    adopted = {ids.qualified(it.id, "s-impl"): asyncio.ensure_future(crash())}
    with pytest.raises(RuntimeError, match="cleanup crashed"):
        await executor.resume(
            database,
            run_dirs,
            work_item_id=it.id,
            adopted=adopted,
            launch=executor.LaunchContext(repo_entry=NO_SETUP),
        )


@pytest.mark.parametrize("entry", ["crash-resume", "walk-from-the-cursor"])
@pytest.mark.parametrize(
    ("node", "hook", "walked"),
    [
        ("verify", "verify.main.test_changed_scopes", False),
        # Not the last: the cursor stands on it again only for something that must run it (a
        # rejection's re-run, a held restart), never for the skip, which moved it on.
        ("implementation", "implementation.main.implement", True),
    ],
    ids=["the-last-node", "a-node-the-cursor-came-back-to"],
)
async def test_a_skipped_last_node_is_not_walked_again(
    item_on, database, run_dirs, tmp_path, entry, node, hook, walked
):
    """A skip of the chain's last node has no next node to stand the cursor on (`skip_node`), so
    the cursor stays on it. A walk from the cursor -- a crash resume, or a person's resume after a
    pause closed the skip's walk before it ran -- counts it passed and does not run it again."""
    it = await item_on(_quick_task(tmp_path), node, worktree=True)
    await it.session("s-v", hook, "paused")
    await database.write(lambda c: store.skip_node(c, it.id, node, None, None))
    await database.write(lambda c: store.stand_at(c, it.id, node))

    if entry == "crash-resume":
        result = await _resume(database, run_dirs, it)
    else:
        result = await executor.run(
            database,
            run_dirs,
            work_item_id=it.id,
            launch=executor.LaunchContext(repo_entry=NO_SETUP),
        )

    assert (len(it.sessions(node)) > 1) is walked
    if not walked:
        assert result == "completed"


@pytest.mark.parametrize("trouble", ["setup-fails", "bead-blocked", "rebase-conflict"])
async def test_a_walk_past_a_skipped_last_node_stops_without_entering_it(
    item_on, database, run_dirs, tmp_path, monkeypatch, trouble
):
    """A walk that starts past the chain's end (the node a skip passed, `passed_by_skip`) can still
    stop before it finishes: its worktree set-up fails, a bead it implements is blocked, or the
    door's rebase conflicts. It stops on the last node without crashing and without entering it,
    so the skip still stands for the walk after."""
    it = await item_on(_quick_task(tmp_path), "verify", worktree=True)
    await database.write(lambda c: store.skip_node(c, it.id, "verify", None, None))
    kwargs = {}
    if trouble == "setup-fails":

        async def fails(*_a, **_k):
            raise RuntimeError("no checkout")

        monkeypatch.setattr(walk_mod._builtins, "ensure_worktree", fails)
    elif trouble == "bead-blocked":

        async def blocked(*_a, **_k):
            return ["other-bead"]

        await database.write(
            lambda c: c.execute("UPDATE work_items SET bead_id = 'b-1' WHERE id = ?", (it.id,))
        )
        monkeypatch.setattr(walk_mod.beads, "blocked_by", blocked)
    else:
        kwargs["conflict"] = "rebase onto main conflicted"

    result = await executor.run(
        database,
        run_dirs,
        work_item_id=it.id,
        launch=executor.LaunchContext(repo_entry=NO_SETUP),
        **kwargs,
    )

    assert result in ("needs_human", "paused")
    assert it.row()["current_node_id"] == "verify"
    assert database.read(lambda c: store.passed_by_skip(c, it.id, "verify"))
