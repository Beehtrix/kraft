"""A fix loop that starts early (`fix_loop.early`): a step's eligible findings end
the measurement, a declined start continues it, and what it did not re-read is
kept apart."""

import pytest
from support.walk_early import CLEAN, REAL, RED, _cycles, _found, _node, _walk, fixture_judge  # noqa: F401 -- the fixture

from kraft import events
from kraft.findings import Finding
from kraft.vocab import ChainEvent


@pytest.mark.parametrize(
    "between",
    [None, "upgrade", "restart"],
    ids=["own-round", "filed-before-the-upgrade", "after-a-restart"],
)
async def test_a_parked_re_measure_resumes_at_its_own_round(item_on, script, tmp_path, between):
    """The re-measure after on_failure runs at round -1. Parked in its last step, it
    resumes there, not at the loop counter's round. With no stored measurement, or
    one from before the node's run restarted, it measures as before."""
    it = await item_on([_node(tmp_path, ci=(RED, CLEAN, CLEAN), on_failure=True)])
    script.real = REAL
    script.plan = {"hold": ["done", "paused", "done"]}

    assert await _walk(it) == "paused"
    if between == "upgrade":
        await it.database.write(
            lambda c: c.execute("UPDATE work_items SET measurement = NULL WHERE id = ?", (it.id,))
        )
    elif between == "restart":
        await it.database.write(
            lambda c: events.append(c, it.id, ChainEvent.BASE_CHANGE_RESTART, {"node_id": "n"})
        )
    assert await _walk(it, it.row()["current_step"]) == "ok"

    assert _cycles(it) == ([-1] if between is None else [0])
    # resumed at -1, the re-measure's `done` ci session stands; at round 0 it reruns
    assert script.calls.count("ci") == (2 if between is None else 3)


@pytest.mark.parametrize(
    ("bots", "calls", "cycles"),
    [
        ((CLEAN,), ["bots", "triage", "fix", "bots", "triage", "ci", "hold"], [0, 1]),
        (
            (RED, CLEAN),
            ["bots", "repair", "bots", "triage", "fix", "bots", "triage", "ci", "hold"],
            [-1, 1],
        ),
    ],
    ids=["measured-first", "after-on_failure"],
)
async def test_an_early_end_goes_straight_to_the_fix_loop(
    item_on, script, tmp_path, bots, calls, cycles
):
    """The triage finding ends the measurement before the CI step runs. The fix loop
    takes it: `on_failure` never answers it, and CI is first waited for on the fix."""
    triage = (_found("rename it"), CLEAN)
    it = await item_on([_node(tmp_path, bots=bots, triage=triage, on_failure=True)])
    script.real = REAL

    assert await _walk(it) == "ok"

    assert script.calls == calls
    assert _cycles(it) == cycles
    first = it.events("findings_measured")[0]["payload"]
    assert "n.ci.ci" in first["unmeasured_tasks"]


@pytest.mark.parametrize(
    ("then", "judged", "tail"),
    [
        (CLEAN, [1], []),
        (_found("lint failed", status="failed"), [1, -1], ["fix", "bots", "triage", "ci", "hold"]),
    ],
    ids=["re-measure-passes", "re-measure-fails"],
)
async def test_a_declined_early_start_is_not_judged_again_on_the_same_commit(
    item_on, script, judge, tmp_path, then, judged, tail
):
    """Round 1 ends early on "naming nit", which the judge declines. The continued ci
    step fails after a park, so on_failure runs and re-measures at -1 on the same
    commit: the nit doesn't end that measurement early, isn't collected and isn't
    judged again."""
    red = _found("lint failed", status="failed")
    nit = _found("naming nit", "important")
    it = await item_on(
        [
            _node(
                tmp_path,
                triage=(_found("rename"), nit, nit, CLEAN),
                ci=(red, red, then, CLEAN),
                on_failure=True,
            )
        ]
    )
    script.real = REAL
    script.plan = {"hold": ["paused", "done"]}
    judge.verdicts = ["stop_downgrade", "continue"]

    assert await _walk(it) == "paused"
    assert await _walk(it, it.row()["current_step"]) == "ok"

    assert judge.rounds == judged
    assert script.calls == [
        *[
            "bots",
            "triage",
            "fix",
            "bots",
            "triage",
            "ci",
            "hold",
        ],  # entry 1: parked after the continue
        *["ci", "hold", "repair", "bots", "triage", "ci", "hold"],  # entry 2: the -1 re-measure
        *tail,
    ]
    declined = it.events("judge_verdict")[0]["payload"]
    round_1 = it.events("findings_measured")[1]["payload"]
    assert (declined["ended_early"], declined["head_sha"]) == (True, round_1["head_sha"])
    for e in it.events("findings_measured")[2:] + it.events("judge_verdict")[1:]:
        assert "naming nit" not in [f["message"] for f in e["payload"]["findings"]]
    for instruction in script.instructions["fix"][1:]:
        # only the list to fix: round 1's early record still lists the nit in the history
        assert "naming nit" not in instruction.split("Findings to fix:")[1].split("\n\n")[0]


@pytest.mark.parametrize(
    "hold", [["done"], ["paused", "done"]], ids=["ci-at-once", "ci-parks-first"]
)
async def test_a_declined_early_start_continues_and_amends_its_record(
    item_on, script, judge, tmp_path, hold
):
    """The judge declines round 1's early start: the measurement goes on with the
    ci step at the same round, and its result amends round 1's one record."""
    it = await item_on(
        [
            _node(
                tmp_path,
                triage=(_found("rename"), _found("naming nit", "important")),
                ci=(_found("ci note", "minor"),),
                on_failure=True,
            )
        ]
    )
    script.real = REAL
    script.plan = {"hold": list(hold)}  # the script consumes its plan
    judge.verdicts = ["stop_downgrade"]

    result = await _walk(it)
    if hold[0] == "paused":
        assert result == "paused"
        result = await _walk(it, it.row()["current_step"])

    assert result == "ok"
    assert _cycles(it) == [0, 1]  # one record per measurement: the continue amended it
    record = it.events("findings_measured")[1]["payload"]
    assert "n.ci.ci" in record["measured_tasks"]
    assert [f["message"] for f in record["findings"]] == ["ci note"]
    # parked: ci's `done` session at round 1 stands on re-entry, only hold runs again
    parked = ["hold"] if hold[0] == "paused" else []
    assert script.calls == ["bots", "triage", "fix", "bots", "triage", "ci", "hold", *parked]
    assert [s["round"] for s in it.sessions("n") if s["hook_point"] == "n.ci.ci"] == [1]


async def test_a_recorded_measurement_is_not_resumed(item_on, script, tmp_path):
    """A stop after the record (the repair paused, so refunded) then a re-entry at the
    cursor starts a new measurement: it appends a record, never amends the finished one."""
    it = await item_on([_node(tmp_path, triage=(_found("rename"), CLEAN))])
    script.real = REAL - {"fix"}  # scripted, so it can pause; a scripted repair commits when done
    script.plan = {"fix": ["paused", "done"]}

    assert await _walk(it) == "paused"
    assert await _walk(it, it.row()["current_step"]) == "ok"

    assert _cycles(it) == [0, 0, 1]


async def test_findings_an_early_end_did_not_re_read_are_kept_apart(
    item_on, script, judge, tmp_path
):
    """Round 0's red ci (a reviewer-sourced finding) isn't re-read when round 1 ends at
    triage: it is recorded apart, never in the list to fix, shown as not re-read, keeps
    its severity and its tag. Re-read reworded in round 2, it may claim that tag, and it
    is no REPEAT: nobody was asked to fix it in round 1."""
    lint = _found("lint failed", status="failed", source="ci-bot")
    tag = Finding("critical", "lint failed", "a.py", 1, "ci-bot").fingerprint
    again = _found("lint failed again", status="failed", source="ci-bot", same_as=tag)
    it = await item_on(
        [_node(tmp_path, triage=(CLEAN, _found("rename"), CLEAN), ci=(lint, again, CLEAN))]
    )
    script.real = REAL
    judge.verdicts = ["continue"]

    assert await _walk(it) == "ok"

    rounds = [e["payload"] for e in it.events("findings_measured")]
    assert [f["message"] for f in rounds[1]["findings"]] == ["rename"]
    assert [(f["message"], f["severity"]) for f in rounds[1]["unmeasured"]] == [
        ("lint failed", "critical")
    ]
    to_fix = [i.split("Findings to fix:")[1].split("\n\n")[0] for i in script.instructions["fix"]]
    assert "rename" in to_fix[1] and "lint failed" not in to_fix[1]
    assert "not re-read this round" in script.instructions["fix"][1]
    assert rounds[2]["findings"][0]["same_as"] == tag
    assert "lint failed again" in to_fix[2] and "REPEAT" not in to_fix[2]


@pytest.mark.parametrize(
    ("bots", "triage", "ci", "stuck"),
    [
        (
            (CLEAN, _found("lint failed", source="ci-bot"), CLEAN),
            (CLEAN,),
            (_found("lint failed", source="ci-bot"), CLEAN),
            False,
        ),
        ((CLEAN,), (_found("rename"), _found("rename")), (CLEAN,), True),
    ],
    ids=["previous-read-other-tasks", "same-tasks"],
)
async def test_the_whole_set_stuck_check_needs_the_same_tasks_read(
    item_on, script, judge, tmp_path, bots, triage, ci, stuck
):
    """The same finding read by another task (the bot wait seeing a red pipeline, part 2)
    after a fix is not "unchanged" when the previous measurement read other tasks."""
    it = await item_on([_node(tmp_path, bots=bots, triage=triage, ci=ci)])
    script.real = REAL
    judge.verdicts = ["continue"]

    result = await _walk(it)

    reasons = [e["payload"]["reason"] for e in it.events("work_item_needs_human")]
    stuck_stop = any(r.startswith("stuck:") for r in reasons)
    assert (result, stuck_stop) == (("needs_human", True) if stuck else ("ok", False))
