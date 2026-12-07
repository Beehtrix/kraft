"""A node's declared `escalation` task: it runs only once the node's recovery
and fix loop cannot advance it, is bounded, retries the node from its first
step when it succeeds, and otherwise leaves the item for a human -- where the
generic auto-escalation does not follow it."""

import asyncio
import json
import shlex
import sys
from pathlib import Path

import pytest
from support.harness import NO_SETUP_LAUNCH, entry_of, v1_node

from kraft import events, executor, rate_limit_retry, store
from kraft import policy as _policy
from kraft.adapters import forge
from kraft.executor import dispatch, gates, prompts
from kraft.vocab import ForgeEvent


def _sub(task_id):
    return {"id": task_id, "kind": "subprocess", "command": shlex.join(["true"])}


def _node(**fields):
    """prep -> check, one node-level repair, a one-attempt fix loop, and an
    escalation task."""
    steps = [{"id": "prep", "tasks": [_sub("prep")]}, {"id": "check", "tasks": [_sub("check")]}]
    node = v1_node(
        steps=steps,
        on_failure={"tasks": [_sub("repair")]},
        fix_loop={"tasks": [_sub("fix")], "max_attempts": 1},
        escalation=_sub("esc"),
    )
    return {**node, **fields}


def _policy_(cap=3):
    return _policy.Policy(loops={}, default=_policy.Cap(9, 3600), auto_escalate_stuck_cap=cap)


def _walk(it, policy=None):
    return executor.run_once(
        it.database,
        it.run_dirs,
        work_item_id=it.id,
        policy=policy or _policy_(),
        launch=NO_SETUP_LAUNCH,
    )


def _reason(it):
    return it.events("work_item_needs_human")[-1]["payload"]["reason"]


async def test_escalation_runs_only_after_recovery_and_the_fix_loop_and_retries_the_node(
    item_on, script
):
    """`stuck-escalation-is-an-exec-node-control` and
    `successful-stuck-escalation-retries-the-node`: it waits for the repair and
    the fix loop to be spent, and a clean finish reruns the node from its first
    step with a fresh fix-loop budget."""
    script.plan = {"check": ["failed", "failed", "failed", "done"]}
    it = await item_on([_node()])

    assert await _walk(it) == "completed"
    assert script.calls == [
        "prep", "check",  # measured
        "repair", "prep", "check",  # node recovery, re-measured from the first step
        "fix", "prep", "check",  # the fix loop's one attempt, re-measured
        "esc",  # stuck: escalated
        "prep", "check",  # retried from the first step
    ]  # fmt: skip
    [started] = it.events("stuck_escalation_started")
    assert started["payload"]["task"] == "build.escalation.esc"
    assert started["payload"]["reason"].startswith("build.fix_loop exhausted after 1")
    assert not it.events("work_item_needs_human")
    assert it.database.read(lambda c: store.read_counter(c, it.id, "build.fix_loop")) is None


@pytest.mark.parametrize("ending", ["failed", "needs_context"])
async def test_a_failed_or_questioning_escalation_leaves_the_item_for_a_human(
    item_on, script, ending
):
    """`failed-or-questioning-stuck-escalation-needs-human`."""
    script.plan = {"check": ["failed"], "esc": [ending]}
    it = await item_on([_node()])

    assert await _walk(it) == "needs_human"
    assert script.calls.count("esc") == 1
    if ending == "failed":
        assert _reason(it).startswith("build.fix_loop exhausted after 1")
        assert _reason(it).endswith("(stuck escalation esc [subprocess] ended failed)")
    else:
        assert _reason(it) == "needs_context: (no question given)"


async def test_escalation_is_bounded_per_node(item_on, script):
    script.plan = {"check": ["failed"]}
    it = await item_on([_node()])

    assert await _walk(it, _policy_(cap=2)) == "needs_human"
    assert script.calls.count("esc") == 2
    assert _reason(it).endswith("(stuck escalation spent: 2 of 2)")


@pytest.mark.parametrize("stop", ["needs_context", "config_error"])
async def test_a_stop_the_controls_did_not_reach_is_not_escalated(item_on, script, stop):
    """A question is for a human, and a task that could not start is a
    configuration stop: neither is the node being stuck."""
    script.plan = {"check": [stop]}
    it = await item_on(
        [{"id": "build", "kind": "exec", "tasks": [_sub("check")], "escalation": _sub("esc")}]
    )

    async def record(_row):
        # What the real dispatch leaves behind: the session its status is read
        # back from.
        await it.session(f"s-{stop}", "build.main.check", stop, round=0)

    script.effects = {"check": record}

    assert await _walk(it) == "needs_human"
    assert "esc" not in script.calls


async def test_the_generic_auto_escalation_does_not_follow_a_declared_one(
    item_on, script, monkeypatch
):
    dispatched = []

    async def fake_dispatch(*a, **kw):
        dispatched.append(kw)
        return "done"

    monkeypatch.setattr(gates.escalate, "dispatch", fake_dispatch)
    script.plan = {"check": ["failed"], "esc": ["failed"]}
    it = await item_on([_node()])
    assert await _walk(it) == "needs_human"

    status = await gates.auto_escalate_stuck(
        "needs_human",
        it.database,
        it.run_dirs,
        work_item_id=it.id,
        policy=_policy.Policy(loops={}, default=_policy.Cap(1, 1), auto_escalate_delay_s=0),
        launch=NO_SETUP_LAUNCH,
    )

    assert status == "needs_human"
    assert dispatched == []
    [skipped] = it.events("work_item_auto_escalate_skipped")
    assert skipped["payload"] == {"reason": "node_escalation"}


# -- Ruling 176: one stuck set, read by both mechanisms ----------------------
#
# A node's declared escalation and the generic `auto_escalate_stuck` answer the
# same six stops and nothing else. Every other stop goes straight to a human
# under its own named cause, declared escalation or not.

_REVIEWER = Path(__file__).parents[1] / "support" / "fake_reviewer.py"
_FINDING = {
    "severity": "important",
    "message": "still broken",
    "file": "a.py",
    "line": 1,
    "source_plugin": "fake",
}


def _reviewing_node(fix=None, **fields):
    """A fix-loop node whose measuring task reports the same finding every
    round (`support/fake_reviewer.py`). `fix` is the repair, `true` by default."""
    review = {
        "id": "check",
        "kind": "subprocess",
        "command": shlex.join([sys.executable, str(_REVIEWER)]),
    }
    return {
        "id": "build",
        "kind": "exec",
        "tasks": [review],
        "fix_loop": {"tasks": [fix or _sub("fix")], "max_attempts": 5, **fields},
    }


def _editing_fix():
    """A repair that changes the checkout: a round that changed nothing stops
    before the judge or a stall is ever reached."""
    code = "open('left.txt', 'a').write('x')"
    return {"id": "fix", "kind": "subprocess", "command": shlex.join([sys.executable, "-c", code])}


async def _stall(it, script, monkeypatch, tmp_path):
    plan = tmp_path / "review-plan.json"
    plan.write_text(json.dumps([{"status": "done", "findings": [_FINDING]}]))
    monkeypatch.setenv("KRAFT_FAKE_REVIEW_PLAN", str(plan))
    script.real = {"check"}


async def _unchanged(it, script, monkeypatch, tmp_path):
    script.plan = {"check": ["failed"]}
    script.unchanged = {"fix"}


async def _judge(it, script, monkeypatch, tmp_path):
    await _stall(it, script, monkeypatch, tmp_path)
    script.real.add("fix")  # the judge is due only once a fix session exists

    async def verdict(*a, **kw):
        return "stop_needs_human", "not converging"

    monkeypatch.setattr(dispatch, "judge_verdict", verdict)


def _session_for(stop):
    async def arrange(it, script, monkeypatch, tmp_path):
        async def record(_row):
            await it.session(f"s-{stop}", "build.main.check", stop, round=0)

        script.plan = {"check": [stop]}
        script.effects = {"check": record}

    return arrange


def _returns(stop, event=None):
    async def arrange(it, script, monkeypatch, tmp_path):
        async def record(_row):
            if event is not None:
                await it.database.write(
                    lambda c: events.append(c, it.id, event, {"reason": f"{event} happened"})
                )

        script.plan = {"check": [stop]}
        script.effects = {"check": record}

    return arrange


async def _doubted(it, script, monkeypatch, tmp_path):
    """The node's repair ends `done_with_concerns`."""

    async def concerned(_row):
        result = {"status": "done_with_concerns", "concerns": "needs a code fix"}
        (it.run_dirs.results / "s-repair.json").write_text(json.dumps(result))
        await it.session("s-repair", "build.on_failure.main.repair", "done_with_concerns")

    script.plan = {"check": ["failed"], "repair": ["done_with_concerns"]}
    script.effects = {"repair": concerned}


def _loopless(**fields):
    return {"id": "build", "kind": "exec", "tasks": [_sub("check")], **fields}


#: stop kind -> (node, arrange, a fragment of the stop's own named cause)
STUCK = {
    "task failed after recovery": (
        lambda: _loopless(on_failure={"tasks": [_sub("repair")]}),
        _returns("failed"),
        "task failed in node build",
    ),
    "fix-loop cap exhausted": (
        lambda: {**_loopless(), "fix_loop": {"tasks": [_sub("fix")], "max_attempts": 1}},
        _returns("failed"),
        "build.fix_loop exhausted",
    ),
    "doubted repair without a fix loop": (
        lambda: _loopless(on_failure={"tasks": [_sub("repair")]}),
        _doubted,
        "finished with concerns, so the node was not measured again: repair: needs a code fix",
    ),
    "stall": (_reviewing_node, _stall, "stuck: "),
    "fix round changed nothing": (
        lambda: {**_loopless(), "fix_loop": {"tasks": [_sub("fix")], "max_attempts": 5}},
        _unchanged,
        "fix attempt 1 in node build changed nothing",
    ),
    "judge stop_needs_human": (
        lambda: _reviewing_node(_editing_fix(), judge=_sub("judge")),
        _judge,
        "judge: not converging",
    ),
}
NOT_STUCK = {
    "config error": (_loopless, None, "could not start check"),
    "budget": (_loopless, _returns("budget"), "budget cap reached"),
    "infra stop": (_loopless, _returns("infra_stop", "ci_infra_exhausted"), "ci_infra_exhausted"),
    "abandoned CI run": (
        _loopless,
        _returns("infra_stop", "ci_run_abandoned"),
        "ci_run_abandoned",
    ),
    "reviewer error": (
        _loopless,
        _returns("infra_stop", "automated_review_errored"),
        "automated_review_errored",
    ),
    "wait timeout": (_loopless, _returns("capped_out"), "timed out waiting"),
    "rate limit": (_loopless, _returns("rate_limited"), "rate_limit retries exhausted"),
    "needs_context question": (_loopless, None, "needs_context: "),
}
_SESSION_STOPS = {"config error": "config_error", "needs_context question": "needs_context"}


async def _stopped(item_on, script, monkeypatch, tmp_path, stub_app, kind, *, declared):
    node, arrange, cause = {**STUCK, **NOT_STUCK}[kind]
    fields = {"escalation": _sub("esc")} if declared else {}
    it = await item_on([{**node(), **fields}])
    if arrange is None:
        arrange = _session_for(_SESSION_STOPS[kind])
    await arrange(it, script, monkeypatch, tmp_path)
    script.plan["esc"] = ["failed"]

    status = await _walk(it)
    if kind == "rate limit":
        # The poller's relaunch budget, spent: that is where a rate limit
        # reaches a human.
        assert status == "rate_limited"
        app = stub_app(
            policy=_policy.Policy(loops={}, default=_policy.Cap(9, 3600), rate_limit_retries=1),
            templates_dir=tmp_path / "templates",
            skills_dir=tmp_path / "skills",
        )
        assert await rate_limit_retry.tick(app) == [it.id]
        await asyncio.gather(*app.state.tasks.values())
        assert await rate_limit_retry.tick(app) == []
    else:
        assert status == "needs_human"
    assert it.status() == "needs_human"
    assert cause in _reason(it), _reason(it)
    return it


async def _generic(it, monkeypatch):
    dispatched = []

    async def fake_dispatch(*a, **kw):
        dispatched.append(kw)
        return "done"

    monkeypatch.setattr(gates.escalate, "dispatch", fake_dispatch)
    status = await gates.auto_escalate_stuck(
        "needs_human",
        it.database,
        it.run_dirs,
        work_item_id=it.id,
        policy=_policy.Policy(loops={}, default=_policy.Cap(1, 1), auto_escalate_delay_s=0),
        launch=NO_SETUP_LAUNCH,
    )
    assert status == "needs_human"
    return dispatched


@pytest.mark.parametrize("declared", [True, False], ids=["declared", "undeclared"])
@pytest.mark.parametrize("kind", list(STUCK))
async def test_a_stuck_stop_is_escalated_by_exactly_one_mechanism(
    item_on, script, monkeypatch, tmp_path, stub_app, kind, declared
):
    """Ruling 176: the six stuck stops. A node that declares an escalation
    hands them to it, and the generic fallback stands aside; a node that does
    not gets the generic one."""
    it = await _stopped(item_on, script, monkeypatch, tmp_path, stub_app, kind, declared=declared)

    assert script.calls.count("esc") == (1 if declared else 0)
    dispatched = await _generic(it, monkeypatch)
    assert len(dispatched) == (0 if declared else 1)


@pytest.mark.parametrize("declared", [True, False], ids=["declared", "undeclared"])
@pytest.mark.parametrize("kind", list(NOT_STUCK))
async def test_a_stop_outside_the_stuck_set_goes_straight_to_a_human(
    item_on, script, monkeypatch, tmp_path, stub_app, kind, declared
):
    """Ruling 176 (Kraft-w0fca, Kraft-gzqia): an agent cannot fix config,
    money, infra, a slow pipeline or a rate limit, and a question is for a
    person. Neither mechanism answers these, whether or not the node declares
    an escalation, and the stop keeps its own named cause."""
    it = await _stopped(item_on, script, monkeypatch, tmp_path, stub_app, kind, declared=declared)

    assert "esc" not in script.calls
    assert await _generic(it, monkeypatch) == []
    assert not it.events("work_item_auto_escalate_skipped")


# -- a red `ci.pipeline` is a person's, never stuck ---------------------------

_RED = forge.CIStatus(
    state="failed",
    url="u",
    jobs=("pipeline 7",),
    failed_jobs=(forge.FailedJob("test", "failed", "script_failure"),),
)
_AUTH = forge.ForgeError("denied (HTTP 401)", status=401, reason="auth")
_ON_A_FORGE = executor.LaunchContext(repo_entry=entry_of({"setup_command": "", "forge": "github"}))


def _pipeline_node(**fields):
    """A one-task node waiting on pipeline 7, with a declared escalation."""
    task = {"id": "ci", "kind": "forge", "target": "ci.pipeline", "config": {"pipeline": "7"}}
    return {"id": "build", "kind": "exec", "tasks": [task], "escalation": _sub("esc"), **fields}


@pytest.mark.parametrize(
    "scripted, node",
    [
        pytest.param([_RED], _pipeline_node(), id="no-on-failure"),
        pytest.param(
            [_RED],
            _pipeline_node(fix_loop={"tasks": [_editing_fix()], "max_attempts": 1}),
            id="fix-loop-cap-spent",
        ),
        pytest.param([_AUTH], _pipeline_node(), id="auth-failure"),
    ],
)
async def test_red_pipeline_is_not_stuck(item_on, monkeypatch, scripted, node):
    """A red pipeline (or one the forge would not let Kraft read) stops for a
    person as a plain failure: neither the node's `escalation` nor the generic
    `auto_escalate_stuck` sends an agent onto a merge request that has usually
    merged by now."""
    monkeypatch.setattr(
        forge.run, "resolve", lambda name: forge.FakeForge(pipeline_statuses={"7": scripted})
    )
    it = await item_on([node])

    assert (
        await executor.run_once(
            it.database, it.run_dirs, work_item_id=it.id, policy=_policy_(), launch=_ON_A_FORGE
        )
        == "needs_human"
    )

    assert not it.events("stuck_escalation_started")
    assert not gates.stuck_stop(it.database.read(lambda c: events.read_after(c, 0, it.id)))
    assert it.events("work_item_needs_human")[-1]["payload"]["kind"] == "failed"


def _stop_on_a_red_pipeline(node, *, judged=False, doubted=False, unchanged=False):
    async def arrange(it, script, monkeypatch, tmp_path):
        if doubted:
            await _doubted(it, script, monkeypatch, tmp_path)
        if unchanged:
            script.unchanged = {"fix"}
        if judged:
            script.real.add("fix")  # the judge is due only once a fix session exists

            async def verdict(*a, **kw):
                return "stop_needs_human", "not converging"

            monkeypatch.setattr(dispatch, "judge_verdict", verdict)

    return node, arrange


@pytest.mark.parametrize(
    "node, arrange, cause",
    [
        pytest.param(
            *_stop_on_a_red_pipeline(
                _pipeline_node(on_failure={"tasks": [_sub("repair")]}), doubted=True
            ),
            "finished with concerns",
            id="doubted-repair",
        ),
        pytest.param(
            *_stop_on_a_red_pipeline(
                _pipeline_node(
                    fix_loop={"tasks": [_editing_fix()], "max_attempts": 5, "judge": _sub("judge")}
                ),
                judged=True,
            ),
            "judge: not converging",
            id="judge-stop",
        ),
        pytest.param(
            *_stop_on_a_red_pipeline(
                _pipeline_node(fix_loop={"tasks": [_editing_fix()], "max_attempts": 9})
            ),
            "unchanged across",
            id="repeat-fingerprint",
        ),
        pytest.param(
            *_stop_on_a_red_pipeline(
                _pipeline_node(fix_loop={"tasks": [_sub("fix")], "max_attempts": 9}),
                unchanged=True,
            ),
            "changed nothing",
            id="fix-changed-nothing",
        ),
    ],
)
async def test_every_stuck_stop_on_a_red_pipeline_goes_to_a_person(
    item_on, script, monkeypatch, tmp_path, node, arrange, cause
):
    """The stuck stops a fix loop or a repair can end on, with a `ci.pipeline`
    as the failed task: none is escalatable, so neither the node's
    `escalation` nor `auto_escalate_stuck` answers it."""
    monkeypatch.setattr(
        forge.run, "resolve", lambda name: forge.FakeForge(pipeline_statuses={"7": [_RED]})
    )
    script.real.add("ci")
    it = await item_on([node])
    await arrange(it, script, monkeypatch, tmp_path)

    assert (
        await executor.run_once(
            it.database, it.run_dirs, work_item_id=it.id, policy=_policy_(), launch=_ON_A_FORGE
        )
        == "needs_human"
    )

    assert cause in _reason(it), _reason(it)
    assert not it.events("stuck_escalation_started")
    assert not gates.stuck_stop(it.database.read(lambda c: events.read_after(c, 0, it.id)))


async def test_red_pipeline_runs_on_failure(item_on, monkeypatch):
    monkeypatch.setattr(
        forge.run, "resolve", lambda name: forge.FakeForge(pipeline_statuses={"7": [_RED]})
    )
    it = await item_on([_pipeline_node(on_failure={"tasks": [_sub("repair")]})])

    await executor.run_once(
        it.database, it.run_dirs, work_item_id=it.id, policy=_policy_(), launch=_ON_A_FORGE
    )

    assert [s["hook_point"] for s in it.sessions("build") if s["hook_point"].endswith("repair")]


async def test_a_ci_rerun_round_with_the_same_findings_runs_to_the_cap(
    item_on, script, monkeypatch
):
    """Kraft-zje6v. A re-run's expected result is the same finding (a gh finding
    is only `job <name> failed: script_failure`), so a round whose only act was
    asking for one is not "unchanged across cycle 1". The loop goes on to the
    cap, and the stop says the failure was infrastructure."""
    monkeypatch.setattr(
        forge.run, "resolve", lambda name: forge.FakeForge(pipeline_statuses={"7": [_RED] * 6})
    )
    script.real.add("ci")
    script.unchanged = {"fix"}
    cycles = iter(range(1, 10))
    it = await item_on([_pipeline_node(fix_loop={"tasks": [_sub("fix")], "max_attempts": 3})])

    async def reran(_row):
        payload = {
            "node_id": "build",
            "cycle": next(cycles),
            "reason": "bd download 504",
            "jobs": ["test"],
            "reran": ["1"],
        }
        await it.database.write(
            lambda c: events.append(c, it.id, ForgeEvent.CI_RERUN_REQUESTED, payload)
        )

    script.effects["fix"] = reran

    assert (
        await executor.run_once(
            it.database, it.run_dirs, work_item_id=it.id, policy=_policy_(), launch=_ON_A_FORGE
        )
        == "needs_human"
    )

    assert "exhausted" in _reason(it), _reason(it)
    assert "unchanged across" not in _reason(it)
    assert "changed nothing" not in _reason(it)
    assert "re-run 3 time(s) for an infrastructure failure (bd download 504)" in _reason(it)
    assert len(it.events("fix_cycle_started")) == 3


async def test_a_judge_after_a_ci_rerun_is_told_and_its_stop_says_so(item_on, script, monkeypatch):
    """Kraft-zje6v. A setup 504 that recurs after a re-run looks like a repair
    that cannot land. The judge is told the round re-ran CI, and the stop it
    gives names the infrastructure failure, so a person re-runs CI instead of
    debugging."""
    monkeypatch.setattr(
        forge.run, "resolve", lambda name: forge.FakeForge(pipeline_statuses={"7": [_RED] * 6})
    )
    script.real.add("ci")
    script.unchanged = {"fix"}
    node = _pipeline_node(
        fix_loop={"tasks": [_sub("fix")], "max_attempts": 5, "judge": _sub("judge")}
    )
    it = await item_on([node])

    fixes = iter(range(9))

    async def reran(_row):
        payload = {
            "node_id": "build",
            "cycle": 1,
            "reason": "bd download 504",
            "jobs": ["test"],
            "reran": ["1"],
        }
        await it.database.write(
            lambda c: events.append(c, it.id, ForgeEvent.CI_RERUN_REQUESTED, payload)
        )
        await it.session(f"s-fix{next(fixes)}", "build.fix_loop.main.fix", "done", round=1)

    async def judged(_row):
        verdict = {"status": "done", "verdict": "stop_needs_human", "concerns": "an outage"}
        (it.run_dirs.results / "s-judge.json").write_text(json.dumps(verdict))
        await it.session("s-judge", "build.fix_loop.judge", "done", round=1)

    script.effects["fix"] = reran
    script.effects["judge"] = judged

    assert (
        await executor.run_once(
            it.database, it.run_dirs, work_item_id=it.id, policy=_policy_(), launch=_ON_A_FORGE
        )
        == "needs_human"
    )

    reruns = [{"payload": {"reason": "bd download 504"}}]
    assert prompts.ci_rerun_judge_note(reruns) in script.instructions["judge"][0]
    assert _reason(it) == "judge: an outage" + prompts.ci_rerun_stop_note(reruns)
