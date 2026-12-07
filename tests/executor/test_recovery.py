"""Recovery by scope: the nearest handler below a failed task -- its own, its
step's, or the node's -- runs once the step has settled, and exactly that
scope is retried. The node-level repair's own prompt and findings are
`test_walk.py`'s; this is which handler runs, when, and what it retries."""

import json
import shlex

import pytest
from support.harness import NO_SETUP, v1_node

from kraft import executor
from kraft import policy as _policy
from kraft.executor import dispatch, prompts, walk


def _sub(task_id, **fields):
    return {"id": task_id, "kind": "subprocess", "command": shlex.join(["true"]), **fields}


def _fix(task_id="fix"):
    return {"tasks": [_sub(task_id)]}


def _walk(it, **kwargs):
    return executor.run_once(
        it.database,
        it.run_dirs,
        work_item_id=it.id,
        launch=executor.LaunchContext(repo_entry=NO_SETUP),
        **kwargs,
    )


async def test_a_task_recovery_retries_only_the_failed_task(item_on, script):
    """`task-recovery-retries-only-the-task`: its passing co-task is not rerun."""
    script.plan = {"a": ["failed", "done"]}
    it = await item_on(
        [v1_node(steps=[{"id": "check", "tasks": [_sub("a", on_failure=_fix()), _sub("b")]}])]
    )

    assert await _walk(it) == "completed"
    assert sorted(script.calls[:2]) == ["a", "b"]
    assert script.calls[2:] == ["fix", "a"]
    [started] = it.events("node_recovery_started")
    assert started["payload"] == {
        "node_id": "build",
        "scope": "task",
        "failed_tasks": ["build.check.a"],
        "tasks": ["build.check.a.on_failure.main.fix"],
    }


async def test_a_step_recovery_reruns_every_task_in_the_step_and_no_earlier_step(item_on, script):
    """`step-recovery-retries-the-entire-step`."""
    script.plan = {"a": ["failed", "done"]}
    it = await item_on(
        [
            v1_node(
                steps=[
                    {"id": "prep", "tasks": [_sub("prep")]},
                    {"id": "check", "tasks": [_sub("a"), _sub("b")], "on_failure": _fix()},
                ]
            )
        ]
    )

    assert await _walk(it) == "completed"
    assert script.calls[0] == "prep"
    assert script.calls[3] == "fix"
    assert sorted(script.calls[1:3]) == sorted(script.calls[4:]) == ["a", "b"]
    assert script.calls.count("prep") == 1


@pytest.mark.parametrize(
    ("loop", "finding", "after", "measured", "cycles"),
    [
        (None, None, [], [], []),
        # A fix loop's re-measure is recorded at the repair's round, clean or not.
        ({}, None, [], [-1], []),
        # A finding below the loop's severities is recorded, and the node completes.
        ({}, "minor", [], [-1], []),
        # It passes with a finding the loop takes, as the default chain's triage does: the
        # finding is fixed, at a paid cycle, and `on_failure` does not run again.
        ({}, "important", ["cycle", "prep", "a"], [-1, 1], [1]),
        ({"early": True}, "important", ["cycle", "prep", "a"], [-1, 1], [1]),
    ],
    ids=[
        "no-fix-loop",
        "clean-is-recorded",
        "a-below-severity-finding-is-recorded",
        "findings-enter-the-fix-loop",
        "findings-enter-an-early-fix-loop",
    ],
)
async def test_a_node_recovery_reruns_the_node_from_its_first_step(
    item_on, script, loop, finding, after, measured, cycles
):
    """`node-recovery-retries-the-entire-node`."""
    fields = {} if loop is None else {"fix_loop": {"tasks": [_sub("cycle")], **loop}}
    it = await item_on(
        [
            v1_node(
                steps=[
                    {"id": "prep", "tasks": [_sub("prep")]},
                    {"id": "check", "tasks": [_sub("a")]},
                ],
                on_failure=_fix(),
                **fields,
            )
        ]
    )

    async def reports(_row):
        if finding and script.calls.count("a") == 2:
            found = {"severity": finding, "message": "rename x", "source_plugin": "a"}
            (it.run_dirs.results / "s-a.json").write_text(
                json.dumps({"status": "done", "findings": [found]})
            )
            await it.session("s-a", "build.check.a", "done", round=walk._REPAIR_ROUND)

    script.plan = {"a": ["failed", "done"]}
    script.effects["a"] = reports

    policy = _policy.Policy(loops={}, default=_policy.Cap(3, 3600))
    assert await _walk(it, policy=policy) == "completed"
    assert script.calls == ["prep", "a", "fix", "prep", "a", *after]
    assert [e["payload"]["cycle"] for e in it.events("findings_measured")] == measured
    assert [e["payload"]["cycle"] for e in it.events("fix_cycle_started")] == cycles
    # A fix session is stamped with its paid cycle, never the repair's round: a -1 one
    # would pair with the re-measure and count it as a fixed round.
    assert script.rounds.get("cycle", []) == cycles


@pytest.mark.parametrize(
    ("declared", "expected"),
    [
        (("task", "step", "node"), "task_fix"),
        (("step", "node"), "step_fix"),
        (("node",), "node_fix"),
    ],
    ids=["task-wins", "step-wins", "node-only"],
)
async def test_the_nearest_handler_wins_and_only_it_runs(item_on, script, declared, expected):
    """`nearest-recovery-handler-wins`: at most one handler per failure, task
    before step before node -- and a farther one never runs after the nearest
    one did not take."""
    script.plan = {"a": ["failed"]}
    task = _sub("a", on_failure=_fix("task_fix")) if "task" in declared else _sub("a")
    step = {"id": "check", "tasks": [task]}
    if "step" in declared:
        step["on_failure"] = _fix("step_fix")
    fields = {"on_failure": _fix("node_fix")} if "node" in declared else {}
    it = await item_on([v1_node(steps=[step], **fields)])

    assert await _walk(it) == "needs_human"
    handlers = [c for c in script.calls if c.endswith("_fix")]
    assert handlers == [expected]
    assert "(after on_failure)" in it.events("work_item_needs_human")[-1]["payload"]["reason"]


async def test_a_concurrent_step_settles_before_recovery_begins(item_on, script):
    """`parallel-step-settles-before-recovery`: the slow co-task finishes
    before the step's handler starts, and the later step never starts before
    it."""
    script.plan = {"fast": ["failed", "done"]}
    script.delay = {"slow": 0.2}
    it = await item_on(
        [
            v1_node(
                steps=[
                    {"id": "check", "tasks": [_sub("fast"), _sub("slow")], "on_failure": _fix()},
                    {"id": "later", "tasks": [_sub("later")]},
                ]
            )
        ]
    )

    assert await _walk(it) == "completed"
    assert script.index("end", "slow") < script.index("start", "fix")
    assert script.index("end", "fix") < script.index("start", "later")


async def test_sibling_task_recoveries_run_one_at_a_time_after_the_step_settles(item_on, script):
    """`recovery-tasks-run-after-a-concurrent-step-settles`."""
    script.plan = {"a": ["failed", "done"], "b": ["failed", "done"]}
    script.delay = {"fix_a": 0.1, "fix_b": 0.1}
    it = await item_on(
        [
            v1_node(
                steps=[
                    {
                        "id": "check",
                        "tasks": [
                            _sub("a", on_failure=_fix("fix_a")),
                            _sub("b", on_failure=_fix("fix_b")),
                        ],
                    }
                ]
            )
        ]
    )

    assert await _walk(it) == "completed"
    settled = max(script.index("end", "a"), script.index("end", "b"))
    assert settled < script.index("start", "fix_a") < script.index("end", "fix_a")
    assert script.index("end", "fix_a") < script.index("start", "fix_b")


@pytest.mark.parametrize("with_fix_loop", [True, False], ids=["fix-loop", "no-fix-loop"])
async def test_a_recovery_that_does_not_take_enters_the_fix_loop_or_stops(
    item_on, script, tmp_path, with_fix_loop
):
    """`failed-recovery-enters-node-fix-loop-or-needs-human`, and the stop
    names the task's original failure."""
    script.plan = {"a": ["failed"], "repair": ["done"]}
    fields = {"fix_loop": {"tasks": [_sub("repair")], "max_attempts": 1}} if with_fix_loop else {}
    it = await item_on(
        [v1_node(steps=[{"id": "check", "tasks": [_sub("a", on_failure=_fix())]}], **fields)]
    )
    policy = _policy.Policy(loops={}, default=_policy.Cap(3, 3600))

    assert await _walk(it, policy=policy) == "needs_human"
    assert script.calls[:3] == ["a", "fix", "a"]
    assert ("repair" in script.calls) is with_fix_loop
    reason = it.events("work_item_needs_human")[-1]["payload"]["reason"]
    assert ("fix_loop exhausted" in reason) is with_fix_loop
    if not with_fix_loop:
        assert reason.startswith("task failed in node build: a [subprocess]")


@pytest.mark.parametrize(
    "stop", ["paused", dispatch.BUDGET, dispatch.RATE_LIMITED, "needs_context"]
)
async def test_a_stop_or_a_question_spends_no_recovery(item_on, script, stop):
    """Only a failure is evidence a handler can act on: a pause, a budget
    refusal or a rate limit is not about the task, and a question is
    addressed to a human."""
    script.plan = {"a": [stop]}
    it = await item_on(
        [
            v1_node(
                steps=[{"id": "check", "tasks": [_sub("a", on_failure=_fix())]}],
                on_failure=_fix("n"),
            )
        ]
    )

    await _walk(it)
    assert script.calls == ["a"]


async def test_a_task_recovery_is_told_the_failure_it_repairs(item_on, script):
    script.plan = {"a": ["failed", "done"]}
    it = await item_on([v1_node(steps=[{"id": "check", "tasks": [_sub("a", on_failure=_fix())]}])])

    await _walk(it)
    [steer] = script.steers["fix"]
    assert steer.source == "seeded"
    note = steer.take()
    assert "The task a ended failed" in note
    assert "re-measured" in note


_STOP_KINDS = [
    "paused",
    dispatch.BUDGET,
    dispatch.RATE_LIMITED,
    dispatch.CONFIG_ERROR,
    dispatch.WAITING,
    dispatch.INFRA_STOP,
    dispatch.BASE_MOVED,
]


def _stopped_step(scope: str) -> list:
    """A step where `a` stops while its sibling `b` genuinely fails, with a
    handler for `b` at `scope`."""
    b = _sub("b", on_failure=_fix()) if scope == "task" else _sub("b")
    step = {"id": "check", "tasks": [_sub("a"), b]}
    if scope == "step":
        step["on_failure"] = _fix()
    return [v1_node(steps=[step], **({"on_failure": _fix()} if scope == "node" else {}))]


@pytest.mark.parametrize("scope", ["task", "step", "node"])
@pytest.mark.parametrize("stop", _STOP_KINDS)
async def test_no_recovery_launches_while_a_sibling_in_the_step_stopped(
    item_on, script, stop, scope
):
    """Kraft-d70om: a stop or a wait anywhere in a settled step outranks its
    siblings' failures. No handler, at any scope, launches an agent while the
    item is pausing, waiting or stopped."""
    script.plan = {"a": [stop], "b": ["failed"]}
    it = await item_on(_stopped_step(scope))

    await _walk(it)

    assert sorted(script.calls) == ["a", "b"]
    assert not it.events("node_recovery_started")


async def test_a_measure_without_a_spent_set_runs_no_handler(item_on, script):
    """`spent=None` (any caller that does not own a node entry) arms no
    handler: the failure is reported, nothing is dispatched for it."""
    script.plan = {"b": ["failed"]}
    it = await item_on(_stopped_step("task"))
    node = it.chain.chain.nodes[0]

    verdict, failed, _ = await dispatch.measure_node(
        it.database, it.run_dirs, it.id, node, it.row(), it.repo
    )

    assert (verdict, [t.task.id for t in failed]) == ("failed", ["b"])
    assert sorted(script.calls) == ["a", "b"]


async def test_a_step_handler_reruns_a_task_its_own_handler_already_recovered(item_on, script):
    """Kraft-kwx03 (ruled: keep). `a` has its own handler and `b` falls to the
    step's: `a`'s handler runs once, for `a` only; the step's handler runs once;
    and the step's retry reruns both, because the step handler may have changed
    something `a` depends on (`step-recovery-retries-the-entire-step`)."""
    script.plan = {"a": ["failed", "done"], "b": ["failed", "done"]}
    step = {
        "id": "check",
        "tasks": [_sub("a", on_failure=_fix("task_fix")), _sub("b")],
        "on_failure": _fix("step_fix"),
    }
    it = await item_on([v1_node(steps=[step])])

    assert await _walk(it) == "completed"
    assert sorted(script.calls[:2]) == ["a", "b"]
    assert script.calls[2:5] == ["task_fix", "a", "step_fix"]
    assert sorted(script.calls[5:]) == ["a", "b"]
    handlers = [
        (e["payload"]["scope"], e["payload"]["failed_tasks"])
        for e in it.events("node_recovery_started")
    ]
    assert handlers == [("task", ["build.check.a"]), ("step", ["build.check.b"])]


@pytest.mark.parametrize("with_fix_loop", [True, False], ids=["fix-loop", "no-fix-loop"])
async def test_a_measuring_tasks_question_stops_before_node_recovery(
    item_on, script, with_fix_loop
):
    """Kraft-tr0o9: a question an agent asked is for a human, so the node's
    `on_failure` never runs on it -- in a node with a fix loop as in one
    without (the fix-loop branch used to recover first and ask after)."""

    asked = []

    async def asks(_row):
        asked.append(True)
        await it.session(f"s-a{len(asked)}", "build.check.a", "needs_context")

    script.plan = {"a": ["needs_context"]}
    script.effects = {"a": asks}
    fields = {"fix_loop": {"tasks": [_sub("repair")]}} if with_fix_loop else {}
    it = await item_on(
        [v1_node(steps=[{"id": "check", "tasks": [_sub("a")]}], on_failure=_fix("n"), **fields)]
    )

    assert await _walk(it, policy=_policy.Policy(loops={}, default=_policy.Cap(3, 3600))) == (
        "needs_human"
    )
    assert script.calls == ["a"]
    assert it.events("node_recovery_started") == []
    reason = it.events("work_item_needs_human")[-1]["payload"]["reason"]
    assert reason.startswith("needs_context: ")


@pytest.mark.parametrize(
    ("scope", "handler_path"),
    [
        ("task", "build.check.a.on_failure.main.fix"),
        ("step", "build.check.on_failure.main.fix"),
        ("node", "build.on_failure.main.fix"),
    ],
    ids=["task", "step", "node"],
)
async def test_a_repair_with_concerns_stops_for_a_human_rather_than_re_measuring(
    item_on, script, scope, handler_path
):
    """`a-repair-with-concerns-stops-for-a-human` (Kraft-s7c04.56): b5afe84c's
    ci repair said "nothing to repair, skip rather than retry" and was
    re-measured anyway, 22 minutes and $3.63 of the same failure."""
    doubt = "Nothing to repair: the work is already on main; skip, do not retry."
    task = _sub("a", on_failure=_fix()) if scope == "task" else _sub("a")
    step = {"id": "check", "tasks": [task], **({"on_failure": _fix()} if scope == "step" else {})}
    it = await item_on(
        [v1_node(steps=[step], **({"on_failure": _fix()} if scope == "node" else {}))]
    )

    async def concerned(_row):
        result = {"status": "done_with_concerns", "concerns": doubt}
        (it.run_dirs.results / "s-fix.json").write_text(json.dumps(result))
        await it.session("s-fix", handler_path, "done_with_concerns")

    script.plan = {"a": ["failed", "done"], "fix": ["done_with_concerns"]}
    script.effects["fix"] = concerned

    assert await _walk(it) == "needs_human"
    assert script.calls == ["a", "fix"]
    reason = it.events("work_item_needs_human")[-1]["payload"]["reason"]
    assert reason.endswith(f"was not measured again: fix: {doubt}")
    assert it.row()["stop_kind"] == "stuck"


DOUBT = "Not a metadata problem: this needs a code fix in the fix loop."


async def _doubted_in_a_fix_loop(item_on, script, *, judge: str | None):
    """A node whose `a` fails once and whose node repair says `DOUBT`; its fix
    loop's one task is `cycle`, judged by `judge` (the verdict it writes) or
    unjudged."""
    loop = {"tasks": [_sub("cycle")], "max_attempts": 2}
    if judge is not None:
        loop["judge"] = _sub("judge")
    it = await item_on(
        [v1_node(steps=[{"id": "check", "tasks": [_sub("a")]}], on_failure=_fix(), fix_loop=loop)]
    )

    async def concerned(_row):
        (it.run_dirs.results / "s-fix.json").write_text(
            json.dumps({"status": "done_with_concerns", "concerns": DOUBT})
        )
        await it.session("s-fix", "build.on_failure.main.fix", "done_with_concerns")

    async def judged(_row):
        verdict = {"verdict": judge, "concerns": "the judge's reasoning"}
        (it.run_dirs.results / "s-judge.json").write_text(json.dumps(verdict))
        await it.session("s-judge", "build.fix_loop.judge", "done", round=0)

    script.plan = {"a": ["failed", "done"], "fix": ["done_with_concerns"]}
    script.effects["fix"] = concerned
    script.effects["judge"] = judged
    return it


async def test_a_doubted_repair_in_a_fix_loop_node_is_judged_then_fixed(item_on, script):
    """`a-repair-with-concerns-stops-for-a-human-rather-than-re-measuring`
    (Kraft-yi005): d3f47aa7's repair said "needs a code fix in the fix loop"
    and the item stopped instead of entering it. The loop works on the node's
    own failure, with the judge ruling first on what the repair said."""
    it = await _doubted_in_a_fix_loop(item_on, script, judge="continue")

    assert await _walk(it, policy=_policy.Policy(loops={}, default=_policy.Cap(3, 3600))) == (
        "completed"
    )
    assert script.calls == ["a", "fix", "judge", "cycle", "a"]
    assert DOUBT in script.instructions["judge"][0]
    [cycle] = script.instructions["cycle"]
    assert cycle.startswith(prompts.FIX_PROMPT.format(node_id="build", failed="a"))
    assert DOUBT in cycle
    assert not it.events("work_item_needs_human")


async def test_a_judge_stops_a_doubted_repair_before_any_fix(item_on, script):
    """b5afe84c's case: a repair that says there is nothing to fix costs one
    judge session, not a fix cycle."""
    it = await _doubted_in_a_fix_loop(item_on, script, judge="stop_needs_human")

    assert await _walk(it, policy=_policy.Policy(loops={}, default=_policy.Cap(3, 3600))) == (
        "needs_human"
    )
    assert script.calls == ["a", "fix", "judge"]
    assert it.events("fix_cycle_started") == []
    reason = it.events("work_item_needs_human")[-1]["payload"]["reason"]
    assert reason == "judge: the judge's reasoning"


async def test_a_doubted_repair_in_a_judgeless_fix_loop_node_still_fixes(item_on, script):
    """With no judge to rule, the loop runs its cycle as for any failure."""
    it = await _doubted_in_a_fix_loop(item_on, script, judge=None)

    assert await _walk(it, policy=_policy.Policy(loops={}, default=_policy.Cap(3, 3600))) == (
        "completed"
    )
    assert script.calls == ["a", "fix", "cycle", "a"]
    assert DOUBT in script.instructions["cycle"][0]
