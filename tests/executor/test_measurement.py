"""`dispatch.measure_node` and what a measuring pass reads back: its verdict,
its step cursor, a pending `needs_context` question, a regressed finding, and
the unresolved findings a retry is seeded with."""

import asyncio
import json

import pytest
from support.harness import IN_PLACE, commit_all, git, write
from support.measurement import _NEEDS_CONTEXT_NODE, _agent, _builtin

from kraft import events, store
from kraft.executor import context, dispatch
from kraft.executor.context import BASE_MOVED, ENDED_EARLY, RATE_LIMITED
from kraft.findings import Finding
from kraft.vocab import ChainEvent


def _steps(*groups):
    """One node whose steps are `groups`, each a list of subprocess task ids."""
    return {
        "id": "n",
        "kind": "exec",
        "steps": [
            {
                "id": f"s{i}",
                "tasks": [{"id": t, "kind": "subprocess", "command": "true"} for t in group],
            }
            for i, group in enumerate(groups)
        ],
    }


@pytest.fixture
def fake_dispatch(monkeypatch):
    """`dispatch_node` stood in for: `answer(task_id)` is each task's status (or
    a coroutine). Records the task ids in dispatch order."""

    class Fake:
        calls: list = []
        answer = staticmethod(lambda task_id: "done")

    async def fake(db_, run_dirs_, task, *a, **kw):
        Fake.calls.append(task.task.id)
        result = Fake.answer(task.task.id)
        return await result if asyncio.iscoroutine(result) else result

    Fake.calls = []
    monkeypatch.setattr(dispatch, "dispatch_node", fake)
    return Fake


async def _measure(it, **kwargs):
    """`measure_node` over the item's only node, in a real worktree (`_head()`
    reads it) -- `dispatch_node` is faked, so the repo itself stands in."""
    return await dispatch.measure_node(
        it.database, it.run_dirs, it.id, it.chain.chain.nodes[0], it.row(), it.repo, **kwargs
    )


# -- the verdict and the step order (`exec-node-orders-concurrent-task-groups`) --


@pytest.mark.parametrize(
    ("status_of_a", "verdict", "failed"),
    [
        ("failed", "failed", ["a"]),
        # Kraft-tfnjt: a status outside every known outcome stopped the step
        # loop and then fell through the verdict ladder to "ok" -- a pass for a
        # task that reported nothing Kraft understands.
        ("infra", "failed", ["a"]),
        ("unknown", "failed", ["a"]),
        ("no-such-status", "failed", ["a"]),
        # An external wait that ran out (`external-wait-timeout-needs-human`):
        # a stop naming the task, never a failure for a fix loop.
        ("capped_out", "capped_out", ["a"]),
        # Not a failure: the later steps must not run against a base the first
        # step just moved, and nothing reaches `failed` to open a fix loop.
        (BASE_MOVED, BASE_MOVED, []),
    ],
    ids=["failed", "infra", "unknown", "no-such-status", "capped_out", "base-moved"],
)
async def test_a_step_that_does_not_pass_stops_the_node(
    item_on, fake_dispatch, status_of_a, verdict, failed
):
    """Anything but an advancing status in step `a` stops the node before step
    `b`, and the verdict fails closed -- naming the task that actually failed."""
    it = await item_on([_steps(["a"], ["b"])])
    fake_dispatch.answer = lambda task_id: status_of_a if task_id == "a" else "done"

    got_verdict, got_failed, _excs = await _measure(it)

    assert got_verdict == verdict
    assert [t.task.id for t in got_failed] == failed
    assert fake_dispatch.calls == ["a"], "a later step must not run after an earlier one stopped"


@pytest.mark.parametrize(
    ("early", "reports", "severity", "answers", "declined", "verdict", "calls"),
    [
        (True, "b", "critical", {}, None, ENDED_EARLY, ["a", "b2"]),
        (False, "b", "critical", {}, None, "ok", ["a", "b2", "c"]),
        (True, "b", "minor", {}, None, "ok", ["a", "b2", "c"]),
        (True, "b", "critical", {"b2": "failed"}, None, "failed", ["a", "b2"]),
        (True, "b", "critical", {"b2": "paused"}, None, "paused", ["a", "b2"]),
        (True, "b", "critical", {"b2": "rate_limited"}, None, RATE_LIMITED, ["a", "b2"]),
        (True, "b", "critical", {}, "this-commit", "ok", ["a", "b2", "c"]),
        (True, "b", "critical", {}, "another-commit", ENDED_EARLY, ["a", "b2"]),
        (True, "c", "critical", {}, None, "ok", ["a", "b", "b2"]),
    ],
    ids=[
        "ends-early",
        "early-off",
        "below-the-loop-severities",
        "a-failed-co-task-keeps-failed",
        "a-pause-outranks-it",
        "a-rate-limit-outranks-it",
        "declined-on-this-commit",
        "declined-on-another-commit",
        "in-the-last-step",
    ],
)
async def test_eligible_findings_end_a_measurement_early(
    item_on, fake_dispatch, early, reports, severity, answers, declined, verdict, calls
):
    """A step that advanced with a finding the loop would take ends the measurement
    before the next step, unless a stop or a failure outranks it, the fix loop
    declined it on this commit, or there is no later step to skip."""
    node = _steps(["a"], ["b", "b2"], ["c"])
    node["fix_loop"] = {"tasks": [{"id": "fix", "kind": "subprocess", "command": "true"}]}
    node["fix_loop"]["early"] = early
    it = await item_on([node])
    head = dispatch._config.git_read(it.repo, "rev-parse", "HEAD")
    finding = {
        "severity": severity,
        "message": "found it",
        "file": "a.py",
        "line": 1,
        "source_plugin": "p",
    }
    path = {t.task.id: t.path for step in it.chain.chain.nodes[0].steps for t in step.tasks}
    (it.run_dirs.results / "r.json").write_text(
        json.dumps({"status": "done", "findings": [finding]})
    )
    await it.session("r", path[reports], "done", node="n", round=0, head_sha=head)
    if declined:
        payload = {
            "node_id": "n",
            "cycle": 0,
            "verdict": "stop_downgrade",
            "reasoning": "",
            "findings": [finding],
            "head_sha": head if declined == "this-commit" else "0" * 40,
            "ended_early": True,
        }
        await it.database.write(
            lambda c: events.append(c, it.id, ChainEvent.JUDGE_VERDICT, payload)
        )
    fake_dispatch.answer = lambda task_id: answers.get(task_id, "done")

    got, failed, _ = await _measure(it, round=0)

    assert got == verdict
    assert fake_dispatch.calls == calls
    if verdict == ENDED_EARLY:
        assert failed == []


def _timed(order, slow="a"):
    async def run(task_id):
        order.append(f"start:{task_id}")
        await asyncio.sleep(0.01 if task_id == slow else 0)
        order.append(f"end:{task_id}")
        return "done"

    return run


async def test_a_later_group_runs_only_after_the_earlier_one_finishes(item_on, fake_dispatch):
    it = await item_on([_steps(["a"], ["b"])])
    order = []
    fake_dispatch.answer = _timed(order)

    await _measure(it)

    assert order.index("end:a") < order.index("start:b")


async def test_one_group_still_runs_concurrently(item_on, fake_dispatch):
    """The no-regression case: the tasks in one step overlap."""
    it = await item_on([_steps(["a", "b"])])
    order = []
    fake_dispatch.answer = _timed(order)

    await _measure(it)

    assert order.index("start:b") < order.index("end:a"), "overlapped, not serialized"


async def test_measure_node_records_the_group_it_reached(item_on, fake_dispatch):
    """current_node_id alone cannot say 'step 3 of 4', so every re-entry
    restarted the node."""
    it = await item_on([_steps(["a"], ["b"], ["c"])])
    seen = {}

    def answer(task_id):
        seen[task_id] = it.row()["current_step"]
        return "failed" if task_id == "c" else "done"

    fake_dispatch.answer = answer

    await _measure(it)

    assert seen == {"a": 0, "b": 1, "c": 2}


async def test_measure_node_reads_head_once_per_task_not_once_per_node(
    item_on, fake_dispatch, monkeypatch
):
    """Kraft-37myi: the node-entry snapshot is wrong the moment anything
    dispatched inside the node moves HEAD -- a repair's commit or an ordered
    step that rebases."""
    it = await item_on([_steps(["a", "b"])])
    reads = []
    real_git_read = dispatch._config.git_read

    def counting_git_read(path, *args, **kwargs):
        if args[:1] == ("rev-parse",):
            reads.append(args)
        return real_git_read(path, *args, **kwargs)

    monkeypatch.setattr(dispatch._config, "git_read", counting_git_read)

    await _measure(it)

    # One read per task, plus `node_runs.entered`'s own read pinning the
    # node run's start_sha before any task dispatches.
    assert len(reads) == 3, f"expected per-task reads plus one for node entry, got {len(reads)}"


@pytest.mark.parametrize("in_place", [False, True], ids=["worktree", "in-place-person-elsewhere"])
async def test_measure_node_reuses_a_done_session_at_the_current_head(
    item_on, fake_dispatch, in_place
):
    """Kraft-gl9d: a task whose session for this (node, round) already exited
    'done' against the worktree's current HEAD is not redispatched; a task
    with no matching 'done' session is. (`test_resuming`'s
    `test_reconcile_reuses_a_done_measuring_session_after_a_crash` is the same
    rule through `executor.resume`.) In place the item's head is its branch's
    tip, whatever the person has checked out."""
    target = IN_PLACE if in_place else None
    it = await item_on(
        [{"id": "verify", "kind": "exec", "tasks": [_builtin("suite"), _agent("review")]}],
        target=target,
    )
    if in_place:
        branch = store.branch_for(it.row())
        git(it.repo, "checkout", "-qb", branch)
        write(it.repo, "item.txt", "the item's\n")
        commit_all(it.repo, "the item's")
        git(it.repo, "checkout", "-q", "main")
    ref = f"refs/heads/{branch}" if in_place else "HEAD"
    head = dispatch._config.git_read(it.repo, "rev-parse", ref)
    await it.session("s-done", "verify.main.review", "done", head_sha=head)
    fake_dispatch.answer = lambda task_id: "failed"

    verdict, failed, _excs = await _measure(it, round=0)

    # the reused task never dispatches; the other one does
    assert fake_dispatch.calls == ["suite"]
    assert verdict == "failed"
    assert [t.task.id for t in failed] == ["suite"]


def test_every_status_declares_the_tier_that_handles_it():
    """One table says which tier handles each status, so a new status cannot be
    added without saying where it is handled."""
    statuses = {
        v
        for k, v in vars(context).items()
        if k.isupper() and isinstance(v, str) and not k.startswith("_")
    }
    missing = sorted(statuses - set(context.SCOPE))
    assert not missing, f"statuses with no declared scope: {missing}"
    assert set(context.SCOPE.values()) <= {"advance", "task", "node", "chain", "stop"}


@pytest.mark.parametrize(
    ("status", "tier"),
    [
        pytest.param("merge_rejected", "task", id="merge_rejected"),
        pytest.param("merge_rewind", "chain", id="merge_rewind"),
        pytest.param("merge_repaired", "chain", id="merge_repaired"),
        pytest.param("escalation_committed", "chain", id="escalation_committed"),
    ],
)
def test_merge_queue_statuses_are_handled_at_their_tier(status, tier):
    assert context.SCOPE[status] == tier


# -- a pending `needs_context` question --------------------------------------


async def _asked(it, sid, path, question, *, round=0):
    """A session at `path` that exited `needs_context` asking `question`."""
    (it.run_dirs.results / f"{sid}.json").write_text(
        json.dumps({"status": "needs_context", "question": question})
    )
    await it.session(sid, path, "needs_context", node="verify", round=round)


async def test_resolved_escalation_does_not_restop_the_node(item_on):
    """An escalation that exited needs_context must not stop the node again.

    Kraft-7itv follow-up: the judge is already excluded for this reason;
    escalation is a conversation with a human, not a measurement, and its
    question re-fires forever once answered.
    """
    it = await item_on([_NEEDS_CONTEXT_NODE], repo="/r")
    await _asked(it, "esc", dispatch.ESCALATION_HOOK, "which base image?")

    assert dispatch.needs_context_question(it.database, it.id, it.chain.chain.nodes[0], 0) is None


async def test_measurement_needs_context_still_stops_the_node(item_on):
    """The negative case: a real measurement question must still stop."""
    it = await item_on([_NEEDS_CONTEXT_NODE], repo="/r")
    await _asked(it, "meas", "verify.main.suite", "which python?")

    node = it.chain.chain.nodes[0]
    assert dispatch.needs_context_question(it.database, it.id, node, 0) == "which python?"


@pytest.mark.parametrize(
    ("then", "asked"),
    [
        pytest.param([], "which python?", id="still-pending"),
        pytest.param(["failed"], None, id="earlier-step-stopped-after-it"),
    ],
)
async def test_a_later_steps_question_is_asked_only_if_no_earlier_step_stopped_after_it(
    item_on, then, asked
):
    """A later step's `needs_context` from a pass before the one an earlier step
    just stopped is a question already answered, not this pass's."""
    steps = [
        {"id": "s0", "tasks": [_agent("check")]},
        {"id": "s1", "tasks": [_agent("review")]},
    ]
    it = await item_on([{"id": "verify", "kind": "exec", "steps": steps}], repo="/r")
    node = it.chain.chain.nodes[0]
    first, second = (step.tasks[0].path for step in node.steps)
    await it.session("c0", first, "done")
    await _asked(it, "r0", second, "which python?")
    for i, status in enumerate(then):
        await it.session(f"c{i + 1}", first, status)

    assert dispatch.needs_context_question(it.database, it.id, node, 0) == asked


@pytest.mark.parametrize(
    ("early", "read"),
    [(True, ["b"]), (False, ["b", "c"])],
    ids=["early-reads-the-steps-it-reached", "otherwise-as-before"],
)
async def test_a_measurement_reads_only_the_steps_it_reached(item_on, early, read):
    """After an early end the cursor names the step it reached: a later step's row
    from an earlier measurement is not this one's result, a reached step's older
    (reused) row is."""
    steps = [{"id": f"s{i}", "tasks": [_agent(t)]} for i, t in enumerate("abc")]
    loop = {"tasks": [_agent("fix")], "early": early}
    node_def = {"id": "verify", "kind": "exec", "steps": steps, "fix_loop": loop}
    it = await item_on([node_def], repo="/r")
    node = it.chain.chain.nodes[0]
    a_path, b_path, c_path = (step.tasks[0].path for step in node.steps)
    (it.run_dirs.results / "b0.json").write_text(
        json.dumps(
            {
                "status": "done",
                "findings": [
                    {
                        "severity": "important",
                        "message": "b finding",
                        "file": "a.py",
                        "line": 1,
                        "source_plugin": "p",
                    }
                ],
            }
        )
    )
    (it.run_dirs.results / "c0.json").write_text(
        json.dumps({"status": "needs_context", "question": "stale?"})
    )
    await it.session("b0", b_path, "done")
    await it.session("c0", c_path, "needs_context")
    await it.session("a0", a_path, "done")
    await it.database.write(lambda c: store.set_current_step(c, it.id, 1))

    has_session: dict[str, bool] = {}
    found, _ = dispatch.collect_findings(it.database, it.id, node, 0, has_session=has_session)
    question = dispatch.needs_context_question(it.database, it.id, node, 0)

    assert has_session[c_path] is ("c" in read)
    assert any(f.source_plugin == c_path for f in found) is ("c" in read)
    assert (question == "stale?") is ("c" in read)
    assert "b finding" in [f.message for f in found]


@pytest.mark.parametrize(
    "in_round, inputs, head, has",
    [
        (True, ["bot_feedback"], None, False),
        (False, ["bot_feedback"], None, True),
        (True, ["bot_feedback"], "abc", True),
        (True, [], None, True),
    ],
    ids=[
        "reply-round-skip",
        "ordinary-skip",
        "reply-round-real-session",
        "reply-round-non-triage-task-with-no-head",
    ],
)
async def test_a_skipped_triage_in_a_reply_round_is_an_unmeasured_task(
    item_on, in_round, inputs, head, has
):
    """`a-reply-round-s-triage-reads-only-what-is-new`: a triage that started no agent
    because nothing new was said (a `done` row with no head) has no session in a reply
    round, so the record lists it as unmeasured instead of "found nothing". Only the
    triage's skip row is special, and an ordinary measurement is unchanged."""
    node_def = {
        "id": "verify",
        "kind": "exec",
        "steps": [{"id": "s0", "tasks": [_agent("triage", inputs=inputs)]}],
        "fix_loop": {"tasks": [_agent("fix")]},
    }
    it = await item_on([node_def], repo="/r")
    node = it.chain.chain.nodes[0]
    path = node.steps[0].tasks[0].path
    await it.session("t0", path, "done", head_sha=head)

    has_session: dict[str, bool] = {}
    dispatch.collect_findings(
        it.database, it.id, node, 0, has_session=has_session, reply_round=in_round
    )

    assert has_session[path] is has


async def test_reentry_is_not_stopped_by_the_previous_passs_fix_question(item_on):
    """A gate rejection or ci_wait poll re-entering a fix_loop node must not
    inherit the last pass's fix-task needs_context (review finding 5).

    walk_node now seeds `round` from the persisted counter, and the counter
    survives a non-resume re-entry -- so the previous pass's round-N fix row is
    still the latest for its path when the new pass takes its first
    measurement, and nothing this pass writes can displace it until it bumps to
    N+1. The unflagged call must still return the question: surfacing a fix
    task's own needs_context one iteration later is deliberate.
    """
    it = await item_on([_NEEDS_CONTEXT_NODE], repo="/r")
    node = it.chain.chain.nodes[0]
    await _asked(it, "fix2", dispatch.fix_task_paths(node)[0], "which migration?", round=2)

    ask = dispatch.needs_context_question
    assert ask(it.database, it.id, node, 2, first_iteration=True) is None
    assert ask(it.database, it.id, node, 2) == "which migration?"


# -- regressed findings (Kraft-s7c04.7) ---------------------------------------


def _f(message):
    return Finding("critical", message, "a.py", 1, "p")


def _round(n, messages, *, fixed=True, unmeasured=()):
    return {
        "round": n,
        "findings": [_f(m) for m in messages],
        "unmeasured": [_f(m) for m in unmeasured],
        "fix_result_path": f"/r/{n}.json" if fixed else None,
    }


@pytest.mark.parametrize(
    ("history", "regressed"),
    [
        # e983d85c, the dataset's one true X<->Y oscillation: f37b90d3 pinned
        # core.hooksPath=/dev/null to close a container escape; verify flagged
        # that it broke git-lfs pre-push; 7381755f unpinned it; the next round
        # found the CRITICAL escape reopened.
        ([_round(0, ["escape"]), _round(1, ["lfs"]), _round(2, ["escape"])], ["escape"]),
        # Never fixed rather than fixed and broken again: `stuck_fingerprint`'s job.
        ([_round(n, ["escape"]) for n in range(3)], []),
        # Only the latest round's findings can be one: that is what the fixer is
        # about to work on.
        ([_round(0, ["escape"]), _round(1, []), _round(2, ["other"])], []),
        # Gone because a round crashed or a resume re-measured, not because a
        # fix removed it -- so nothing was reverted.
        ([_round(0, ["escape"]), _round(1, [], fixed=False), _round(2, ["escape"])], []),
        ([_round(0, ["escape"]), _round(1, ["escape"])], []),
        # A gap where an early end did not re-read it is no fix, and an unread
        # finding in the latest round is not one to fix.
        ([_round(0, ["escape"]), _round(1, [], unmeasured=["escape"]), _round(2, ["escape"])], []),
        ([_round(0, ["escape"]), _round(1, []), _round(2, [], unmeasured=["escape"])], []),
    ],
    ids=[
        "a-finding-that-came-back",
        "one-that-merely-persisted",
        "one-that-is-gone-now",
        "a-gap-with-no-fix-in-it",
        "two-rounds-cannot-hold-one",
        "a-gap-where-it-was-not-re-read",
        "not-re-read-in-the-latest-round",
    ],
)
def test_regressed_fingerprints_finds_a_finding_a_fix_undid(history, regressed):
    """A finding fixed and then broken again by a later fix in the same loop --
    the loop had everything it needed to see an oscillation and could only ever
    look one round back."""
    assert dispatch.regressed_fingerprints(history) == [_f(m).fingerprint for m in regressed]


# -- the unresolved findings a retry is seeded with (Kraft-7sec) -------------


def _measured(cycle, *findings, severity="important"):
    return {
        "node_id": "verify",
        "cycle": cycle,
        "findings": [
            {
                "severity": severity,
                "message": message,
                "file": file,
                "line": line,
                "source_plugin": "reviewer",
            }
            for message, file, line in findings
        ],
        "fingerprints": [m for m, _f, _l in findings],
        "noop_hooks": [],
    }


@pytest.mark.parametrize(
    ("measurements", "present", "absent"),
    [
        ([_measured(0, ("missing null check", "a.py", 10))], ["missing null check", "a.py:10"], []),
        # Only the most recent measurement counts: a finding resolved in a later
        # cycle must not be re-seeded.
        (
            [_measured(0, ("old bug", "a.py", 1)), _measured(1, ("new bug", "b.py", 2))],
            ["new bug"],
            ["old bug"],
        ),
        ([], None, None),
        # A blind task failure with nothing structured reported falls through
        # to the caller's own `last_rejection`, rather than seeding an empty note.
        ([_measured(0)], None, None),
        # The on_failure repair's re-measure (cycle -1) is what is still there when a
        # cap stopped the node before cycle 1 recorded (Kraft-a51c5)...
        (
            [_measured(0, ("old bug", "a.py", 1)), _measured(-1, ("triage bug", "b.py", 2))],
            ["triage bug"],
            ["old bug"],
        ),
        # ...even when it found nothing at the loop's severities.
        (
            [
                _measured(0, ("old bug", "a.py", 1)),
                _measured(-1, ("nit", "b.py", 2), severity="minor"),
            ],
            None,
            None,
        ),
    ],
    ids=[
        "the-latest-measurements-findings",
        "not-one-resolved-in-a-later-cycle",
        "no-measurement-yet",
        "no-eligible-finding",
        "the-repairs-re-measure-when-newest",
        "a-re-measure-with-only-below-severity-findings",
    ],
)
async def test_unresolved_findings_steer_seeds_the_latest_measurements_findings(
    item_on, measurements, present, absent
):
    it = await item_on([_NEEDS_CONTEXT_NODE], repo="/r")
    for payload in measurements:
        await it.database.write(
            lambda c, p=payload: events.append(c, it.id, "findings_measured", p)
        )

    note = dispatch.unresolved_findings_steer(it.database, it.id, "verify", None)

    if present is None:
        assert note is None
        return
    assert all(text in note for text in present), note
    assert not any(text in note for text in absent), note


@pytest.mark.parametrize(
    ("history", "stuck"),
    [
        (
            [_round(0, ["p"]), _round(1, [], unmeasured=["p"]), _round(2, ["p"]), _round(3, ["p"])],
            "p",
        ),
        (
            [
                _round(0, ["p"]),
                _round(1, [], unmeasured=["p"]),
                _round(2, [], unmeasured=["p"]),
                _round(3, ["p"]),
            ],
            None,
        ),
        (
            [_round(0, ["p"]), _round(1, ["p"]), _round(2, ["p"]), _round(3, [], unmeasured=["p"])],
            None,
        ),
    ],
    ids=["held-not-reset", "held-not-extended", "never-stuck-while-unread"],
)
def test_an_unmeasured_finding_holds_its_stuck_streak(history, stuck):
    """A round that did not re-read a finding neither extends nor resets its streak,
    and an unread finding is never reported stuck."""
    assert dispatch.stuck_fingerprint(history, 3) == (_f(stuck).fingerprint if stuck else None)


@pytest.mark.parametrize(
    ("rounds", "stuck", "regressed"),
    [
        # A fresh entry records no pre-repair measurement: the re-measure is the baseline.
        ([(-1, ["p"]), (1, ["p"]), (2, ["p"])], "p", []),
        ([(-1, ["p"]), (1, []), (2, ["p"])], None, ["p"]),
        # A re-entry's repair ran no fix: the streak starts again there.
        ([(0, ["p"]), (1, ["p"]), (-1, ["p"]), (2, ["p"])], None, []),
        # Gone only at the repair's re-measure: no fix removed it, so none reverted it.
        ([(1, ["p"]), (-1, []), (2, ["p"])], None, []),
    ],
    ids=[
        "the-re-measure-starts-the-streak",
        "a-re-measure-finding-a-fix-undid",
        "a-re-entry-repair-resets-the-streak",
        "a-gap-of-only-the-repair-is-no-fix",
    ],
)
async def test_a_repairs_re_measure_is_a_round_with_no_fix(item_on, rounds, stuck, regressed):
    """An `on_failure` repair's re-measure (cycle -1) is a round the stuck and regression checks
    read, and no fix ran before it (Kraft-d8gne)."""
    it = await item_on([_NEEDS_CONTEXT_NODE], repo="/r")
    for cycle, messages in rounds:
        payload = _measured(cycle, *[(m, "a.py", 1) for m in messages])
        await it.database.write(
            lambda c, p=payload: events.append(c, it.id, "findings_measured", p)
        )
        if cycle > 0:
            await it.database.write(
                lambda c, n=cycle: store.create_session(
                    c,
                    id=f"fix{n}",
                    work_item_id=it.id,
                    node_id="verify",
                    hook_point="fix",
                    log_path="/l",
                    result_path=f"/r{n}",
                    round=n,
                )
            )

    history = dispatch.judge_history(
        it.database, it.id, "verify", frozenset({"important"}), fix_paths=["fix"]
    )

    message = {f.fingerprint: f.message for h in history for f in h["findings"]}
    assert message.get(dispatch.stuck_fingerprint(history, 3)) == stuck
    assert [message[fp] for fp in dispatch.regressed_fingerprints(history)] == regressed


def _raw(message, *, source="code-review", label="n.ci.ci"):
    """A finding as a `findings_measured` payload stores it: the session it was read
    from in `jobs`."""
    return {
        "severity": "critical",
        "message": message,
        "file": "a.py",
        "line": 1,
        "source_plugin": source,
        "jobs": [{"label": label, "log_ref": "x"}],
    }


@pytest.mark.parametrize(
    ("previous", "read", "unread", "found", "kept"),
    [
        ({"findings": [_raw("lint")]}, ["n.wait.bots"], ["n.ci.ci"], [], ["lint"]),
        (
            {"findings": [_raw("lint", source="n.ci.ci", label="make ci")]},
            ["n.wait.bots"],
            ["n.ci.ci"],
            [],
            ["lint"],
        ),
        (
            {"findings": [_raw("lint", source="n.ci.ci", label="n.wait.bots")]},
            ["n.wait.bots"],
            ["n.ci.ci"],
            [],
            [],
        ),
        (
            {"findings": [_raw("lint")]},
            ["n.wait.bots"],
            ["n.ci.ci"],
            [Finding("critical", "lint", "a.py", 1, "code-review")],
            [],
        ),
        ({"findings": [_raw("lint")]}, ["n.ci.ci"], [], [], []),
        (
            {"findings": [], "unmeasured": [_raw("lint")]},
            ["n.wait.bots"],
            ["n.ci.ci"],
            [],
            ["lint"],
        ),
    ],
    ids=[
        "by-the-session-that-read-it",
        "a-blind-failure",
        "read-by-another-task",
        "re-read-now",
        "its-task-was-read",
        "carried-again",
    ],
)
def test_unmeasured_findings_are_the_last_findings_of_the_tasks_not_read(
    previous, read, unread, found, kept
):
    """Which task read a finding is the session it came from, never its source_plugin:
    a red pipeline the bot wait saw is the bot wait's, which was read."""
    got = dispatch.unmeasured_findings(previous, read, unread, found)
    assert [f["message"] for f in got] == kept
