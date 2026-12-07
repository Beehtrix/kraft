"""Per-scope time caps at runtime (Rulings 194, 195, 196, `kraft.caps`): each
configured level stops its own scope and names it; the tightest one binds; a
running process is killed at its deadline, a sandbox's container with it;
paused, wait, gate and rate-limited time is left out of running time, and only
a manual pause out of the wall clock; a cap stop spends no recovery or fix
attempt and is not escalated; and a parked item's total cap and a gate's own
timeout stop it where nothing runs.

No test waits real minutes: a launch's deadline runs on `caps.monotonic`, which
`fast` speeds up 600-fold, and the clocks a cap reads off the timeline are
seeded with timestamps in the past."""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime, timedelta

import pytest
from support.harness import NO_SETUP_LAUNCH, v1_node

from kraft import analytics, caps, store
from kraft import policy as _policy
from kraft.adapters import subprocess as _subprocess
from kraft.executor import gates, walk
from kraft.policy import InstancePolicy, InstancePolicyInput
from kraft.templates.environment import WorkItemTarget
from kraft.templates.models import Chain, ResolvedChain
from kraft.vocab import LimitEvent
from kraft.worker.backends import docker as docker_backend

POLICY = _policy.Policy(loops={}, default=_policy.Cap(9, 3600))
FIELDS = ("time_cap_minutes", "total_time_cap_minutes")
WHAT = {"time_cap_minutes": "time cap", "total_time_cap_minutes": "total time cap"}
T0 = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture
def fast(monkeypatch):
    """A launch's deadline clock, 600 times real time: a one-minute cap runs
    out a tenth of a second into the run."""
    real = time.monotonic
    monkeypatch.setattr(caps, "monotonic", lambda: real() * 600)


def _sub(task_id: str, command: str = "sleep 30", **fields) -> dict:
    return {"id": task_id, "kind": "subprocess", "command": command, **fields}


def _chain(
    *, chain=None, node=None, step=None, task=None, command="sleep 30", impl=None, **node_fields
):
    """`build` -> step `run` -> task `impl`, each given `policy:` when set."""

    def own(policy):
        return {"policy": policy} if policy else {}

    run = {"id": "run", "tasks": [_sub("impl", command, **own(task), **(impl or {}))], **own(step)}
    nodes = [v1_node(steps=[run], **own(node), **node_fields)]
    return ResolvedChain.from_chain(
        Chain.model_validate({"id": "c", **own(chain), "nodes": nodes})
    ).materialize(
        target=WorkItemTarget.for_repository("target"),
        effective_policy=InstancePolicy.from_input(InstancePolicyInput()),
    )


def _walk(it):
    return walk.walk_node(
        it.database,
        it.run_dirs,
        it.id,
        it.chain.chain.nodes[0],
        it.row(),
        it.repo,
        policy=POLICY,
        launch=NO_SETUP_LAUNCH,
    )


def _reason(it) -> str:
    return it.events("work_item_needs_human")[-1]["payload"]["reason"]


async def _level(item_on, level: str, field: str, minutes: int = 1, **chain):
    """An item at `build` whose `level` alone sets `field`."""
    if level == "item":
        return await item_on(_chain(**chain), "build", policy_override={field: minutes})
    return await item_on(_chain(**{level: {field: minutes}}, **chain), "build")


_SCOPE = {
    "task": "`build.run.impl`",
    "step": "`build.run`",
    "node": "`build`",
    "chain": "the work item",
    "item": "the work item",
}


# ── each level stops its own scope, and names it ──────────────────────────────


@pytest.mark.parametrize("field", FIELDS)
@pytest.mark.parametrize("level", list(_SCOPE))
async def test_each_levels_cap_stops_its_own_scope_and_names_it(item_on, fast, level, field):
    """Ruling 194: "at any level that it's configured, it applies". The
    running task is killed at the deadline, and the item stops for a human
    under "`<scope>` hit its time cap of N minutes"."""
    it = await _level(item_on, level, field)
    started = time.monotonic()

    assert await _walk(it) == "needs_human"

    assert time.monotonic() - started < 10, "the task ran out its own sleep"
    assert _reason(it) == f"{_SCOPE[level]} hit its {WHAT[field]} of 1 minutes"
    assert it.row()["stop_kind"] == "cap"
    (session,) = it.sessions()
    assert session["status"] == "capped_out"
    (reached,) = it.events(LimitEvent.TIME_CAP_REACHED)
    assert reached["payload"]["session_id"] == session["id"]
    assert reached["payload"]["field"] == field


async def test_a_task_cap_under_a_larger_step_cap_stops_the_task_at_its_own_value(item_on, fast):
    it = await item_on(_chain(step={"time_cap_minutes": 5}, task={"time_cap_minutes": 1}), "build")

    assert await _walk(it) == "needs_human"

    assert _reason(it) == "`build.run.impl` hit its time cap of 1 minutes"


async def _ran(it, path: str, start: datetime, end: datetime, status: str = "done") -> None:
    """A session under `path` that ran from `start` to `end`."""
    sid = f"s-{path}-{start.timestamp()}"
    await it.session(sid, path, status)
    await it.database.write(
        lambda c: c.execute(
            "UPDATE worker_sessions SET created_at = ?, started_at = ?, exited_at = ? WHERE id = ?",
            (start.isoformat(), start.isoformat(), end.isoformat(), sid),
        )
    )


@pytest.mark.parametrize("cap", [480, None], ids=["capped", "no cap"])
async def test_running_time_counts_overlapping_sessions_once_and_names_the_items_cap(item_on, cap):
    """What the item detail shows beside its spend (WI-7): the clock its
    item-wide `time_cap_minutes` reads, and that cap."""
    override = {"time_cap_minutes": cap} if cap else None
    it = await item_on(_chain(), "build", policy_override=override)
    now = datetime.now(UTC)
    await _ran(it, "build.run.impl", now - timedelta(minutes=60), now - timedelta(minutes=30))
    await _ran(it, "build.run.impl", now - timedelta(minutes=45), now - timedelta(minutes=15))

    got = it.database.read(lambda c: caps.running_time(c, it.row(), now=now.isoformat()))

    assert got == {"running_s": 45 * 60, "cap_minutes": cap}


@pytest.mark.parametrize("stamp", ["now", "2026-01-01T00:00:00"], ids=["not a time", "no timezone"])
async def test_running_time_is_unknown_for_a_session_stamp_the_clock_cant_read(item_on, stamp):
    """Display only: the item's read shows no time rather than failing."""
    it = await item_on(_chain(), "build")
    await _ran(it, "build.run.impl", datetime.now(UTC) - timedelta(minutes=5), datetime.now(UTC))
    await it.database.write(
        lambda c: c.execute("UPDATE worker_sessions SET started_at = ?", (stamp,))
    )

    assert it.database.read(lambda c: caps.running_time(c, it.row())) is None


async def test_a_launch_under_a_spent_cap_is_refused_and_nothing_runs(item_on, tmp_path):
    marker = tmp_path / "ran"
    it = await item_on(_chain(step={"time_cap_minutes": 1}, command=f"touch {marker}"), "build")
    now = datetime.now(UTC)
    await _ran(it, "build.run.impl", now - timedelta(minutes=3), now - timedelta(minutes=1))

    assert await _walk(it) == "needs_human"

    assert not marker.exists()
    assert _reason(it) == "`build.run` hit its time cap of 1 minutes"
    refused = it.sessions()[-1]
    assert refused["status"] == "capped_out"
    assert it.events(LimitEvent.TIME_CAP_REACHED)[0]["payload"]["session_id"] == refused["id"]


async def test_a_cap_stop_spends_no_attempt_and_is_not_escalated(item_on, monkeypatch):
    """Not a code failure (Ruling 194): no recovery handler, no fix cycle and
    no escalation task runs, the stop is outside the stuck set (Ruling 176),
    and the generic stuck escalation leaves it for a human too."""
    it = await item_on(
        _chain(
            step={"time_cap_minutes": 1},
            impl={"on_failure": {"tasks": [_sub("retry_it", "true")]}},
            on_failure={"tasks": [_sub("repair", "true")]},
            fix_loop={"tasks": [_sub("fix", "true")], "max_attempts": 3},
            escalation=_sub("esc", "true"),
        ),
        "build",
    )
    now = datetime.now(UTC)
    await _ran(it, "build.run.impl", now - timedelta(minutes=3), now - timedelta(minutes=1))

    assert await _walk(it) == "needs_human"

    assert not it.events("fix_cycle_started") and not it.events("stuck_escalation_started")
    assert [s["hook_point"] for s in it.sessions()] == ["build.run.impl", "build.run.impl"]
    assert "stuck" not in it.events("work_item_needs_human")[-1]["payload"]
    assert "limit" not in it.events("work_item_needs_human")[-1]["payload"]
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
    assert status == "needs_human" and dispatched == []


async def test_a_time_capped_run_is_its_own_outcome_in_usage_and_analytics(item_on, fast):
    it = await item_on(_chain(task={"time_cap_minutes": 1}), "build")
    assert await _walk(it) == "needs_human"

    total = it.database.read(lambda c: store.usage_rollup(c, it.id))["total"]
    totals = it.database.read(lambda c: analytics.compute(c, range_="all"))["totals"]

    assert (total["time_capped"], total["capped_out"]) == (1, 0)
    assert (totals["time_capped"], totals["capped_out"]) == (1, 0)


async def test_the_kill_reaches_a_sandboxs_container(item_on, run_dirs, monkeypatch, tmp_path):
    """For a sandboxed task the process to stop is its container: the kill
    path tears it down, whichever way the run ends."""
    torn_down = []

    async def teardown(name):
        torn_down.append(name)

    monkeypatch.setattr(docker_backend, "docker_argv", lambda cmd, *a, **kw: cmd)
    monkeypatch.setattr(docker_backend, "teardown", teardown)
    it = await item_on(_chain(), "build")
    hit = caps.Hit("build.run.impl", "time_cap_minutes", 1, 0.2)

    status = await _subprocess.run_task(
        it.database,
        run_dirs,
        session_id="s1",
        work_item_id=it.id,
        node_id="build",
        hook_point="build.run.impl",
        cmd=["sleep", "30"],
        cwd=tmp_path,
        sandbox={"kind": "docker", "image": "x:1"},
        group_kill_grace=1,
        time_cap=caps.Deadline(caps.monotonic() + 0.2, hit),
    )

    assert status == caps.TIME_CAPPED
    assert torn_down == [f"{it.id}-s1"]
    assert it.sessions()[0]["status"] == "capped_out"


# ── the idle watchdog ────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("cmd", "idle_limit", "minutes", "killed"),
    [
        (["sleep", "30"], True, 1, True),
        (["sh", "-c", "for i in $(seq 40); do echo .; sleep 0.05; done"], True, 5, False),
        (["sleep", "1"], True, 0, False),
        (["sleep", "1"], False, 1, False),
    ],
    ids=["silent", "chatty", "off", "command"],
)
async def test_an_agent_session_silent_past_the_idle_limit_is_stopped(
    item_on, run_dirs, fast, monkeypatch, tmp_path, cmd, idle_limit, minutes, killed
):
    """A session whose log stops growing for `agent_idle_minutes` is killed and
    stops like a time cap; one that keeps writing, a command session and `0` are
    left alone."""
    monkeypatch.setattr(_subprocess, "IDLE_MINUTES", minutes)
    it = await item_on(_chain(), "build")

    status = await _subprocess.run_task(
        it.database,
        run_dirs,
        session_id="s1",
        work_item_id=it.id,
        node_id="build",
        hook_point="build.run.impl",
        cmd=cmd,
        cwd=tmp_path,
        group_kill_grace=1,
        idle_limit=idle_limit,
        progress_s=0.01,
    )

    if killed:
        assert status == caps.TIME_CAPPED
        assert it.sessions()[0]["status"] == "capped_out"
        (reached,) = it.events(LimitEvent.TIME_CAP_REACHED)
        assert reached["payload"]["field"] == "idle_minutes"
        assert reached["payload"]["reason"] == "`build.run.impl` showed no output for 1 minutes"
    else:
        assert status == "done" and not it.events(LimitEvent.TIME_CAP_REACHED)


async def test_a_hung_agent_task_stops_the_item_for_a_person(
    item_on, fake_agent, fast, monkeypatch
):
    """`run_agent_task` sets the flag: the walk's agent task, silent past the
    limit, stops the item as a cap does, outside the stuck set, so no fix cycle
    or escalation spends money on it."""
    monkeypatch.setattr(_subprocess, "IDLE_MINUTES", 1)
    monkeypatch.setenv("KRAFT_FAKE_AGENT_SHELL", "sleep 30")
    agent = {"id": "impl", "kind": "agent", "harness": "fake", "prompt": "Do it."}
    run = {"id": "run", "tasks": [agent]}
    chain = ResolvedChain.from_chain(
        Chain.model_validate({"id": "c", "nodes": [v1_node(steps=[run])]})
    ).materialize(
        target=WorkItemTarget.for_repository("target"),
        effective_policy=InstancePolicy.from_input(InstancePolicyInput()),
    )
    it = await item_on(chain, "build")

    assert await _walk(it) == "needs_human"

    assert it.row()["stop_kind"] == "cap"
    assert _reason(it).endswith("showed no output for 1 minutes")
    assert "limit" not in it.events("work_item_needs_human")[-1]["payload"]
    assert not it.events("fix_cycle_started") and not it.events("stuck_escalation_started")


# ── what the clocks leave out ────────────────────────────────────────────────


async def _event(it, type: str, at: datetime, **payload) -> None:
    await it.database.write(
        lambda c: c.execute(
            "INSERT INTO events (work_item_id, type, payload, created_at) VALUES (?, ?, ?, ?)",
            (it.id, type, json.dumps(payload), at.isoformat()),
        )
    )


def _waiting_chain():
    nodes = [
        {"id": "build", "kind": "exec", "tasks": [_sub("impl", "true")]},
        {"id": "review", "kind": "gate"},
        {
            "id": "feedback",
            "kind": "exec",
            "tasks": [{"id": "ci", "kind": "forge", "target": "mr.ci"}],
        },
    ]
    return ResolvedChain.from_chain(Chain.model_validate({"id": "c", "nodes": nodes})).materialize(
        target=WorkItemTarget.for_repository("target"),
        effective_policy=InstancePolicy.from_input(InstancePolicyInput()),
    )


async def _an_hour_of(it, kind: str) -> None:
    """Five minutes of work at T0, then an hour of `kind`."""
    m = timedelta(minutes=1)
    await _event(it, "node_started", T0, node_id="build")
    await _ran(it, "build.main.impl", T0, T0 + 5 * m)
    if kind == "pause":
        await _event(it, "pause_requested", T0 + 5 * m, sessions=[])
        await _event(it, "work_item_resumed", T0 + 65 * m, steer=None)
    elif kind == "gate":
        await _event(it, "gate_requested", T0 + 5 * m, gate="review", node_id="review")
        await _event(it, "gate_approved", T0 + 65 * m, gate="review", by="human")
    elif kind == "wait":
        await _event(it, "node_started", T0 + 5 * m, node_id="feedback")
        await _ran(it, "feedback.main.ci", T0 + 5 * m, T0 + 65 * m, "waiting")
    elif kind == "rate_limited":
        await _ran(it, "build.main.impl", T0 + 5 * m, T0 + 5 * m, "rate_limited")
        await _event(it, "work_item_rate_limited", T0 + 5 * m, node_id="build", retry_at="")


def _launch(it):
    task = it.chain.chain.nodes[0].steps[0].tasks[0]
    return it.database.read(
        lambda c: caps.at_launch(c, it.row(), task, now=(T0 + timedelta(minutes=65)).isoformat())
    )


@pytest.mark.parametrize("kind", ["pause", "gate", "wait", "rate_limited"])
async def test_running_time_leaves_out_paused_wait_gate_and_rate_limited_time(item_on, kind):
    it = await item_on(_waiting_chain(), policy_override={"time_cap_minutes": 10})
    await _an_hour_of(it, kind)

    hit = _launch(it)

    assert (hit.scope, hit.field) == ("", "time_cap_minutes")
    assert hit.remaining_s == 5 * 60


@pytest.mark.parametrize(
    ("kind", "left"), [("pause", 95), ("gate", 35), ("wait", 35), ("rate_limited", 35)]
)
async def test_the_wall_clock_leaves_out_only_a_manual_pause(item_on, kind, left):
    it = await item_on(_waiting_chain(), policy_override={"total_time_cap_minutes": 100})
    await _an_hour_of(it, kind)

    hit = _launch(it)

    assert (hit.scope, hit.field, hit.remaining_s) == ("", "total_time_cap_minutes", left * 60)


@pytest.mark.parametrize(("escalated", "left"), [(False, 10), (True, 5)])
async def test_only_a_persons_retry_starts_the_clocks_afresh(item_on, escalated, left):
    """A human `/retry` is a fresh run; the stuck escalation's own retry is
    the machinery continuing, and must not reset a cap meant to bound it."""
    it = await item_on(_waiting_chain(), policy_override={"time_cap_minutes": 10})
    await _an_hour_of(it, "pause")
    await _event(
        it, "work_item_retried", T0 + timedelta(minutes=64), node_id="build", escalated=escalated
    )
    await _event(it, "run_forked", T0 + timedelta(minutes=64))

    assert _launch(it).remaining_s == left * 60


@pytest.mark.parametrize("field", FIELDS)
@pytest.mark.parametrize("level", list(_SCOPE))
async def test_only_the_work_items_own_cap_names_a_limit_an_item_override_raises(
    item_on, fast, level, field
):
    """`stop.limit`: an item-wide override raises the work item's cap. A node,
    step or task's is authored or defaulted, and an item override only
    tightens at a path, so no limit is named there. (The chain's own cap
    reaches the work item's clock but is not an item override either: the
    parametrisation's `chain` row is the work item's scope, `""`.)"""
    it = await _level(item_on, level, field)
    assert await _walk(it) == "needs_human"
    limit = it.events("work_item_needs_human")[-1]["payload"].get("limit")
    assert limit == ({"path": "", "key": field, "value": 1} if level in ("item", "chain") else None)


# ── parked: a total cap and a gate's own timeout ─────────────────────────────


@pytest.mark.parametrize("status", ["waiting", "rate_limited"])
async def test_a_parked_item_past_its_total_cap_is_stopped_for_a_human(item_on, status):
    it = await item_on(
        _waiting_chain(),
        "feedback",
        status=status,
        policy_override={"total_time_cap_minutes": 1},
    )
    await it.database.write(
        lambda c: c.execute(
            "UPDATE events SET created_at = ? WHERE work_item_id = ?", (T0.isoformat(), it.id)
        )
    )

    stopped = await caps.tick(it.database, now=(T0 + timedelta(minutes=2)).isoformat())

    assert stopped == [it.id]
    assert it.status() == "needs_human"
    assert it.row()["stop_kind"] == "cap"
    assert _reason(it) == "the work item hit its total time cap of 1 minutes"
    assert it.events("work_item_needs_human")[-1]["payload"]["limit"] == {
        "path": "",
        "key": "total_time_cap_minutes",
        "value": 1,
    }


async def test_a_gate_past_its_timeout_stops_naming_the_gate_and_stays_answerable(item_on):
    nodes = [{"id": "review", "kind": "gate", "timeout": "1m"}]
    chain = ResolvedChain.from_chain(Chain.model_validate({"id": "c", "nodes": nodes})).materialize(
        target=WorkItemTarget.for_repository("target"),
        effective_policy=InstancePolicy.from_input(InstancePolicyInput()),
    )
    it = await item_on(chain, "review", status="needs_human")
    await _event(it, "gate_requested", T0, gate="review", node_id="review")

    assert await caps.tick(it.database, now=(T0 + timedelta(seconds=30)).isoformat()) == []
    assert await caps.tick(it.database, now=(T0 + timedelta(minutes=2)).isoformat()) == [it.id]
    assert await caps.tick(it.database, now=(T0 + timedelta(minutes=3)).isoformat()) == []

    assert _reason(it) == "gate `review` waited past its timeout of 1 minutes"
    assert it.row()["stop_kind"] == "cap"
    assert gates.pending_gate(it.database, it.id) == "review"
    assert "stuck" not in it.events("work_item_needs_human")[-1]["payload"]
    assert [e["type"] for e in it.events() if e["type"] == LimitEvent.TIME_CAP_REACHED] == [
        LimitEvent.TIME_CAP_REACHED
    ]


async def _family(item_on, status: str):
    """A parent waiting at a forked group, and one running child."""
    parent = await item_on(_chain(command="true"), "build")
    child = await item_on(_chain(command="true"), "build", wid="c1")
    state = store.GroupState(group="slices", phase="forked", generation=1)
    await parent.database.write(
        lambda c: (
            c.execute(
                "UPDATE work_items SET status = ?, stop_kind = 'slices', group_state = ? "
                "WHERE id = ?",
                (status, state.to_json(), parent.id),
            ),
            c.execute(
                "UPDATE work_items SET parent_id = ?, slice_generation = 1, slice_key = 1 "
                "WHERE id = 'c1'",
                (parent.id,),
            ),
        )
    )
    return parent, child


async def test_a_time_cap_on_a_waiting_parent_pauses_its_children(item_on):
    """Time caps keep running while a parent waits for its slices; when one
    fires the parent stops for a person and its children are paused with it."""
    parent, child = await _family(item_on, "waiting")
    await parent.database.write(
        lambda c: (
            c.execute(
                "UPDATE work_items SET policy_override = ? WHERE id = ?",
                (json.dumps({"total_time_cap_minutes": 1}), parent.id),
            ),
            c.execute(
                "UPDATE events SET created_at = ? WHERE work_item_id = ?",
                (T0.isoformat(), parent.id),
            ),
        )
    )

    cancelled = []

    async def cancel(wid):
        cancelled.append(wid)

    stopped = await caps.tick(
        parent.database, now=(T0 + timedelta(minutes=2)).isoformat(), cancel=cancel
    )

    assert stopped == [parent.id]
    assert parent.row()["status"] == "needs_human"
    assert child.row()["status"] == "paused"
    assert child.row()["paused_by_parent"] == 1
    # Its walk task goes with its sessions: nothing is left walking a paused child.
    assert cancelled == ["c1"]
