"""Per-scope spend caps (Ruling 195, `caps.budget_breach`): a `token_budget` or
`budget_usd` on a scope caps what the launches inside that scope have spent --
not the whole item's -- and a launch is refused when its own scope or any
scope around it has reached its cap. A launch whose cost was never reported is
unknown spend, never free. The launch door itself is
tests/executor/test_policy_enforcement.py."""

from __future__ import annotations

import pydantic
import pytest
from support.harness import v1_node

from kraft import caps, events, store, usage
from kraft import policy as _policy
from kraft.caps import DailyBreach, TokenBreach, UsdBreach, WorkItemBreach
from kraft.executor import stops
from kraft.policy import InstancePolicy, InstancePolicyInput
from kraft.templates.environment import WorkItemTarget
from kraft.templates.models import Chain, ResolvedChain

TASK = "build.run.impl"


def _agent(task_id: str, **fields) -> dict:
    return {"id": task_id, "kind": "agent", "harness": "fake", "prompt": "Do it.", **fields}


def _chain(level: str | None = None, cap: dict | None = None):
    """`build` -> step `run` -> tasks `impl` and `other`, and a second node
    `ship`; `level` (task, step, node or chain) sets `cap`."""

    def own(at):
        return {"policy": cap} if level == at else {}

    run = {"id": "run", **own("step"), "tasks": [_agent("impl", **own("task")), _agent("other")]}
    nodes = [v1_node(steps=[run], **own("node")), v1_node("ship", tasks=[_agent("go")])]
    return ResolvedChain.from_chain(
        Chain.model_validate({"id": "c", **own("chain"), "nodes": nodes})
    ).materialize(
        target=WorkItemTarget.for_repository("target"),
        effective_policy=InstancePolicy.from_input(InstancePolicyInput()),
    )


async def _spent(
    it,
    path: str,
    *,
    tokens: int | None = 0,
    usd: float | None = None,
    status="done",
    acp=False,
):
    """`tokens=None` leaves the token columns NULL: a session that never reached a prompt.
    `acp` marks a session that ran on an ACP agent. Its harness (`fake-acp`) is in no harness
    file: what counts is the flag the session was launched with."""
    sid = f"s-{path}-{tokens}-{usd}-{status}"
    await it.session(sid, path, status if status != "running" else None)
    await it.database.write(
        lambda c: c.execute(
            "UPDATE worker_sessions SET tokens_in = ?, tokens_out = ?, cost_usd = ?, "
            "status = ?, harness = ?, acp = ? WHERE id = ?",
            (
                tokens,
                None if tokens is None else 0,
                usd,
                status,
                "fake-acp" if acp else None,
                int(acp),
                sid,
            ),
        )
    )


def _breach(it, path: str = TASK):
    return stops.budget_breach(it.database, it.id, _policy.NO_BUDGET, row=it.row(), path=path)


async def _item(item_on, level: str, cap: dict):
    if level == "item":
        return await item_on(_chain(), policy_override=cap)
    return await item_on(_chain(level, cap))


#: For each level, a launch inside its scope other than `impl`'s own, and one
#: outside it: only the first counts against the cap.
_INSIDE = {
    "task": (TASK, "build.run.other"),
    "step": ("build.run.other", "ship.main.go"),
    "node": ("build.run.other", "ship.main.go"),
    "chain": ("ship.main.go", None),
    "item": ("ship.main.go", None),
}
_NAMED = {"task": TASK, "step": "build.run", "node": "build", "chain": "", "item": ""}


@pytest.mark.parametrize("level", list(_INSIDE))
async def test_a_token_budget_caps_its_own_scopes_spend(item_on, level):
    inside, outside = _INSIDE[level]
    it = await _item(item_on, level, {"token_budget": 100})
    if outside is not None:
        await _spent(it, outside, tokens=500)
        assert _breach(it) is None, "another scope's spend counted against this one's cap"

    await _spent(it, inside, tokens=100)

    breach = _breach(it)
    assert breach == TokenBreach(
        scope="tokens", path=_NAMED[level], spent_tokens=100, cap_tokens=100
    )
    where = f"`{_NAMED[level]}`" if _NAMED[level] else "the work item"
    assert f"100 tokens spent in {where}, cap 100 tokens" in stops.budget_reason(breach)


@pytest.mark.parametrize("level", list(_INSIDE))
async def test_a_budget_usd_caps_its_own_scopes_spend(item_on, level):
    inside, outside = _INSIDE[level]
    it = await _item(item_on, level, {"budget_usd": 2})
    if outside is not None:
        await _spent(it, outside, tokens=10, usd=9.0)
        assert _breach(it) is None
    await _spent(it, inside, tokens=10, usd=1.5)
    assert _breach(it) is None

    await _spent(it, inside, tokens=10, usd=0.5)

    breach = _breach(it)
    assert (breach.scope, breach.path, breach.spent_usd) == ("usd", _NAMED[level], 2.0)
    assert "budget_usd reached: $2.00 spent" in stops.budget_reason(breach)


@pytest.mark.parametrize(
    "budget", [{"token_budget": 1000}, {"budget_usd": 1}], ids=["tokens", "usd"]
)
async def test_cache_tokens_still_count_against_a_budget(item_on, budget):
    """Decision 18: splitting cache tokens out of `tokens_in` (Ruling 211) does
    not loosen a budget. A launch whose spend is nearly all cache reads trips
    the same `token_budget` it tripped when they were summed into `tokens_in`,
    and a cache-only launch with no reported cost is still unknown spend. Read
    through the real envelope parser and session writer."""
    it = await item_on(_chain("node", budget))
    await it.session("s", "build.run.other")
    cost = {"total_cost_usd": 0.5} if "token_budget" in budget else {}
    envelope = {
        "usage": {
            "input_tokens": 10 if cost else 0,
            "output_tokens": 0,
            "cache_creation_input_tokens": 40,
            "cache_read_input_tokens": 950,
        },
        **cost,
    }
    await it.database.write(
        lambda c: store.session_exited(
            c, "s", "done", None, usage.from_envelope(envelope), work_item_id=it.id
        )
    )

    breach = _breach(it)
    assert breach is not None and breach.path == "build"
    if cost:
        assert breach.spent_tokens == 1000
    else:
        assert breach.unknown_launches == 1


async def test_an_enclosing_scopes_cap_refuses_a_launch_its_own_would_allow(item_on):
    it = await item_on(_chain("node", {"token_budget": 100}))
    await _spent(it, "build.run.other", tokens=100)

    assert _breach(it).path == "build"


async def test_unknown_spend_is_never_counted_as_free(item_on):
    """A finished launch that spent tokens and reported no cost: the scope
    cannot be shown to be under its dollar cap, so it stops for a human and
    says why. One still running has not reported yet, and is not unknown."""
    it = await item_on(_chain("node", {"budget_usd": 5}))
    await _spent(it, "build.run.other", tokens=10, usd=None, status="running")
    assert _breach(it) is None

    await _spent(it, "build.run.other", tokens=10, usd=None)

    breach = _breach(it)
    assert breach.unknown_launches == 1
    assert "unknown spend is never counted as free" in stops.budget_reason(breach)


def _capped_everywhere(maxima: dict | None = None):
    """A chain whose own `policy:` and whose `policy.yaml` node default both
    set `budget_usd`, over optional `maxima`."""
    nodes = [{"id": "build", "kind": "exec", "tasks": [_agent("impl")]}]
    raw = {"defaults": {"nodes": {"budget_usd": 3}}, "maxima": maxima or {}}
    return ResolvedChain.from_chain(
        Chain.model_validate({"id": "c", "policy": {"budget_usd": 5}, "nodes": nodes})
    ).materialize(
        target=WorkItemTarget.for_repository("target"),
        effective_policy=InstancePolicy.from_input(InstancePolicyInput.model_validate(raw)),
    )


@pytest.mark.parametrize(
    ("override", "stops"),
    [(None, True), ({"budget_usd": 50}, True), ({"budget_usd": "none"}, False)],
    ids=["no-override", "raised", "cleared"],
)
async def test_only_an_item_wide_budget_usd_of_none_passes_unknown_spend(item_on, override, stops):
    """Kraft-tugdf.12: no dollar figure passes unknown spend, so a stop on it
    from a chain's cap or a level default is passed by clearing the cap
    item-wide, `budget_usd: none`, which clears both."""
    it = await item_on(_capped_everywhere(), policy_override=override)
    await _spent(it, "build.main.impl", tokens=10, usd=None)

    assert (_breach(it, "build.main.impl") is not None) is stops


def test_budget_usd_none_is_item_wide_and_under_no_maximum():
    """Clearing is raising without bound: refused where a work-item maximum
    is set, and never on a path, where a work item's cap only tightens."""
    assert _capped_everywhere().with_item_policy({"budget_usd": "none"}).item_policy
    capped = _capped_everywhere({"work_item": {"budget_usd": 100}})
    with pytest.raises(_policy.PolicyError, match="cannot exceed the administrator maximum 100"):
        capped.with_item_policy({"budget_usd": "none"})
    with pytest.raises(_policy.PolicyError, match=r"policy\.paths\.build\.budget_usd"):
        _capped_everywhere().with_item_policy({"paths": {"build": {"budget_usd": "none"}}})


async def test_a_running_sessions_estimate_trips_a_usd_cap(item_on):
    """Kraft-wz83s: `caps.budget_breach` sums `cost_usd` with no notion of
    "estimated" vs settled -- `session_progress`'s guess for a running
    session counts toward a dollar cap exactly like a real figure would. This
    is what lets a budget cap see a long session's spend before it exits,
    instead of only ever seeing sessions that have already finished."""
    it = await item_on(_chain("node", {"budget_usd": 1}))
    sid, *_ = await it.session("s-running", TASK, None, running=(1, 1.0))
    assert _breach(it) is None
    # claude-sonnet-5: $2/M input (prices.json) -- 1,000,000 input tokens is a
    # round $2.00, comfortably over the $1 cap.
    live = usage.Usage(tokens_in=1_000_000, tokens_out=None, model="claude-sonnet-5")
    await it.database.write(lambda c: store.session_progress(c, sid, live, work_item_id=it.id))

    breach = _breach(it)
    assert breach is not None
    assert breach.scope == "usd"
    assert breach.spent_usd == pytest.approx(2.0)


async def test_the_instance_budget_stays_the_outer_ceiling(item_on):
    it = await item_on(_chain("node", {"budget_usd": 50}))
    await _spent(it, "ship.main.go", tokens=10, usd=12.0)

    breach = stops.budget_breach(
        it.database,
        it.id,
        _policy.Budget(work_item_usd=10),
        row=it.row(),
        path=TASK,
    )

    assert breach.scope == "work_item"
    assert "budget cap reached: $12.00 spent on this work item, cap $10.00" in (
        stops.budget_reason(breach)
    )


async def test_a_daily_breach_reports_todays_number_not_the_work_items(item_on):
    it = await item_on(_chain())
    await _spent(it, "ship.main.go", tokens=10, usd=6.0)

    breach = stops.budget_breach(
        it.database, it.id, _policy.Budget(daily_usd=5), row=it.row(), path=TASK
    )

    assert breach == DailyBreach(scope="daily", spent_usd=6.0, cap_usd=5.0)
    assert "budget cap reached: $6.00 spent on today, across every work item, cap $5.00" in (
        stops.budget_reason(breach)
    )


@pytest.mark.parametrize(
    "breach_cls,fields",
    [
        (TokenBreach, {"scope": "tokens", "path": "a", "spent_tokens": 1, "cap_tokens": 2}),
        (
            UsdBreach,
            {
                "scope": "usd",
                "path": "a",
                "spent_usd": 1.0,
                "cap_usd": 2.0,
                "unknown_launches": 0,
            },
        ),
        (WorkItemBreach, {"scope": "work_item", "spent_usd": 1.0, "cap_usd": 2.0}),
        (DailyBreach, {"scope": "daily", "spent_usd": 1.0, "cap_usd": 2.0}),
    ],
    ids=["tokens", "usd", "work_item", "daily"],
)
def test_a_breach_reports_its_own_scopes_numbers(breach_cls, fields):
    """Each shape round-trips its own fields -- the numbers a person reads at
    report time are the ones that were spent, for that scope."""
    breach = breach_cls(**fields)
    assert breach.model_dump() == fields


@pytest.mark.parametrize(
    "breach_cls,other_fields",
    [
        # A tokens breach carries no usd fields, and vice versa: a reader
        # cannot reach for the wrong scope's number because the type has no
        # such attribute -- refused at construction, not read.
        (TokenBreach, {"scope": "tokens", "path": "a", "spent_usd": 1.0, "cap_usd": 2.0}),
        (
            UsdBreach,
            {"scope": "usd", "path": "a", "spent_tokens": 1, "cap_tokens": 2},
        ),
        (WorkItemBreach, {"scope": "work_item", "spent_tokens": 1, "cap_tokens": 2}),
        (DailyBreach, {"scope": "daily", "path": "a", "spent_usd": 1.0, "cap_usd": 2.0}),
    ],
    ids=[
        "tokens-given-usd-keys",
        "usd-given-token-keys",
        "work_item-given-token-keys",
        "daily-given-a-path",
    ],
)
def test_constructing_a_breach_with_another_scopes_keys_is_refused(breach_cls, other_fields):
    with pytest.raises(pydantic.ValidationError):
        breach_cls(**other_fields)


def test_a_breachs_scope_literal_refuses_a_mismatched_tag():
    """`TokenBreach` only ever carries `scope="tokens"` -- the discriminator
    itself is refused if asked to lie about its own shape."""
    with pytest.raises(pydantic.ValidationError):
        TokenBreach(scope="usd", path="a", spent_tokens=1, cap_tokens=2)


async def test_a_scope_budget_stop_names_its_scope(item_on):
    it = await item_on(_chain("step", {"token_budget": 10}), "build")
    await _spent(it, "build.run.other", tokens=10)
    breach = _breach(it)
    await it.database.write(
        lambda c: events.append(
            c, it.id, "scope_budget_reached", {**breach.model_dump(), "task": TASK}
        )
    )

    await stops.stop_for_budget(it.database, it.id, it.chain.chain.nodes[0], _policy.NO_BUDGET)

    (stopped,) = it.events("work_item_needs_human")
    assert "10 tokens spent in `build.run`" in stopped["payload"]["reason"]
    assert it.row()["stop_kind"] == "budget"


async def test_an_escalation_turns_spend_counts_toward_its_nodes_budget(item_on):
    """Kraft-h8n21: an escalation session is written under `escalation`, not
    a task path; its spend is its node's."""
    it = await item_on(_chain("node", {"token_budget": 100}), "build")
    await _spent(it, "escalation", tokens=100)

    assert _breach(it).path == "build"


async def test_each_levels_default_budget_caps_every_scope_of_its_kind(item_on):
    """Ruling 211: a level's default budget caps the spend of every scope of
    its kind that nothing set one for -- each task's own launches, and each
    node's -- the broadest scope reached named first."""
    nodes = [
        {"id": "build", "kind": "exec", "tasks": [_agent("impl"), _agent("other")]},
    ]
    chain = ResolvedChain.from_chain(Chain.model_validate({"id": "c", "nodes": nodes})).materialize(
        target=WorkItemTarget.for_repository("target"),
        effective_policy=InstancePolicy.from_input(
            InstancePolicyInput.model_validate(
                {"defaults": {"nodes": {"token_budget": 300}, "tasks": {"token_budget": 100}}}
            )
        ),
    )
    it = await item_on(chain)
    await _spent(it, "build.main.other", tokens=150)
    assert _breach(it, "build.main.impl") is None

    await _spent(it, "build.main.impl", tokens=100)
    assert _breach(it, "build.main.impl").path == "build.main.impl"

    await _spent(it, "build.main.other", tokens=60)
    assert _breach(it, "build.main.impl").path == "build"


async def _codex_exited(it, sid: str, launched: str | None) -> None:
    """A finished codex session launched on `launched`: 1M input tokens, and
    its output names no model and no cost -- through the real session writer."""
    await it.session(sid, "ship.main.go", harness="codex", model=launched)
    spent = usage.Usage(tokens_in=1_000_000, tokens_out=0)
    await it.database.write(
        lambda c: store.session_exited(c, sid, "done", None, spent, work_item_id=it.id)
    )


async def test_a_codex_session_counts_toward_the_item_cap_at_its_launch_models_estimate(item_on):
    """Kraft-9efnk.10 (A2): gpt-5.6-sol is $4/M input in prices.json, so 1M
    tokens estimate $4.00 against a $4 cap."""
    it = await item_on(_chain())
    await _codex_exited(it, "s", "gpt-5.6-sol")

    breach = stops.budget_breach(it.database, it.id, _policy.Budget(work_item_usd=4))

    assert breach.scope == "work_item" and breach.spent_usd == pytest.approx(4.0)
    assert it.events("spend_unpriced") == []


async def test_unpriced_spend_warns_once_and_never_stops_the_item_or_daily_cap(item_on):
    """Spend with no dollar figure counts $0 toward `work_item_usd` and
    `daily_usd`: the item's timeline says so, once, naming the harness and a
    `token_budget` -- it does not stop the item."""
    it = await item_on(_chain())
    await _codex_exited(it, "s1", None)
    await _codex_exited(it, "s2", "no-such-model")

    caps = _policy.Budget(work_item_usd=0.01, daily_usd=0.01)
    assert stops.budget_breach(it.database, it.id, caps) is None
    [warned] = it.events("spend_unpriced")
    assert warned["payload"]["harness"] == "codex" and warned["payload"]["model"] is None
    assert "token_budget" in warned["payload"]["message"]


@pytest.mark.parametrize("level", ["item", "chain"])
async def test_an_item_wide_budget_usd_stop_names_the_limit_that_raises_it(item_on, level):
    inside = _INSIDE[level][0]
    it = await _item(item_on, level, {"budget_usd": 2})
    await _spent(it, inside, tokens=10, usd=2.0)
    await it.database.write(
        lambda c: events.append(
            c, it.id, "scope_budget_reached", {**_breach(it).model_dump(), "task": TASK}
        )
    )

    await stops.stop_for_budget(it.database, it.id, it.chain.chain.nodes[0], _policy.NO_BUDGET)

    (stopped,) = it.events("work_item_needs_human")
    assert stopped["payload"]["limit"] == {"path": "", "key": "budget_usd", "value": 2.0}


@pytest.mark.parametrize("level", ["task", "step", "node"])
async def test_a_scopes_budget_usd_stop_names_no_limit(item_on, level):
    """A scope's cap is the chain's, which an item override only tightens."""
    it = await _item(item_on, level, {"budget_usd": 2})
    await _spent(it, TASK, tokens=10, usd=2.0)
    await it.database.write(
        lambda c: events.append(
            c, it.id, "scope_budget_reached", {**_breach(it).model_dump(), "task": TASK}
        )
    )

    await stops.stop_for_budget(it.database, it.id, it.chain.chain.nodes[0], _policy.NO_BUDGET)

    (stopped,) = it.events("work_item_needs_human")
    assert "limit" not in stopped["payload"]


@pytest.mark.parametrize(
    "breach",
    [
        UsdBreach(scope="usd", path="", spent_usd=1.0, cap_usd=2.0, unknown_launches=1),
        UsdBreach(scope="usd", path="build", spent_usd=2.0, cap_usd=2.0, unknown_launches=0),
        TokenBreach(scope="tokens", path="", spent_tokens=10, cap_tokens=10),
        WorkItemBreach(scope="work_item", spent_usd=2.0, cap_usd=2.0),
        DailyBreach(scope="daily", spent_usd=2.0, cap_usd=2.0),
    ],
    ids=["unknown-spend", "a-scope", "tokens", "the-items-own-cap", "daily"],
)
def test_no_other_budget_stop_names_a_limit(breach):
    """Each of these is raised somewhere else (or by no higher cap), so a
    `limit` would send the UI to an edit that does not move the stop."""
    assert stops.budget_limit(breach) is None


@pytest.mark.parametrize(
    "breach,said",
    [
        (
            WorkItemBreach(scope="work_item", spent_usd=0.035, cap_usd=0.03),
            "$0.035 spent on this work item, cap $0.030",
        ),
        (
            UsdBreach(scope="usd", path="", spent_usd=0.0351, cap_usd=0.5, unknown_launches=0),
            "$0.035 spent in the work item, cap $0.500",
        ),
        (
            DailyBreach(scope="daily", spent_usd=12.5, cap_usd=10.0),
            "$12.50 spent on today, across every work item, cap $10.00",
        ),
        # An exact binary tie: toFixed(3) gives 0.063, Python's half-even format 0.062.
        (
            WorkItemBreach(scope="work_item", spent_usd=0.0625, cap_usd=0.0625),
            "$0.063 spent on this work item, cap $0.0625",
        ),
        # A cap is named as it was set: never "$0.000", as if it were zero,
        # nor the $0.070 a raise to $0.0705 replaced.
        (
            WorkItemBreach(scope="work_item", spent_usd=0.035, cap_usd=0.0001),
            "$0.035 spent on this work item, cap $0.0001.",
        ),
        (
            UsdBreach(scope="usd", path="", spent_usd=0.105, cap_usd=0.0705, unknown_launches=0),
            "$0.105 spent in the work item, cap $0.0705.",
        ),
    ],
    ids=["item-cap", "budget_usd", "daily", "half-up-tie", "tiny-cap", "raised-cap"],
)
def test_a_budget_stop_names_dollars_as_the_meter_prints_them(breach, said):
    """Under a dollar the web UI's meter prints a tenth of a cent ($0.035), so
    the stop's reason beside it does too, never a rounded $0.04. A cap is
    named with as many digits as it was set with."""
    assert said in stops.budget_reason(breach)


def test_a_huge_cap_is_named_never_a_crash():
    """`budget_usd` takes any positive number, and a launch with no reported
    cost names the cap it could not check: 1e30 needs more digits than
    Decimal's default 28 to print, and the stop must still say it."""
    breach = UsdBreach(scope="usd", path="", spent_usd=0.5, cap_usd=1e30, unknown_launches=1)
    assert "cap $1000000000000000019884624838656.00" in stops.budget_reason(breach)


async def test_a_familys_spend_counts_against_the_parents_cap(item_on, repo):
    """A sliced item's cap is shared by its parent and every child: the second
    child's launch is refused once together they pass it."""
    parent = await item_on(_chain(), policy_override={"budget_usd": 2})
    for wid in ("c1", "c2"):
        child = await item_on(_chain(), wid=wid, policy_override={"budget_usd": 2})
        await child.database.write(
            lambda c, wid=wid: c.execute(
                "UPDATE work_items SET parent_id = ?, slice_generation = 1, slice_key = ? "
                "WHERE id = ?",
                (parent.id, int(wid[1:]), wid),
            )
        )
    c1 = parent.__class__(parent.database, parent.run_dirs, "c1", parent.chain, repo)
    c2 = parent.__class__(parent.database, parent.run_dirs, "c2", parent.chain, repo)
    await _spent(c1, TASK, usd=1.5)
    assert _breach(c2) is None

    await _spent(parent, TASK, usd=0.5)

    breach = _breach(c2)
    assert (breach.scope, breach.spent_usd) == ("usd", 2.0)
    assert _breach(parent).spent_usd == 2.0


async def test_the_family_check_stops_a_waiting_parent_and_pauses_its_children(item_on, repo):
    from kraft import caps

    parent = await item_on(_chain(), policy_override={"budget_usd": 2})
    child = await item_on(_chain(), wid="c1", policy_override={"budget_usd": 2})
    state = store.GroupState(group="slices", phase="forked", generation=1)
    await parent.database.write(
        lambda c: (
            c.execute(
                "UPDATE work_items SET status = 'waiting', stop_kind = 'slices', "
                "current_node_id = 'build', group_state = ? WHERE id = ?",
                (state.to_json(), parent.id),
            ),
            c.execute(
                "UPDATE work_items SET parent_id = ?, slice_generation = 1, slice_key = 1 "
                "WHERE id = 'c1'",
                (parent.id,),
            ),
        )
    )
    await _spent(child, TASK, usd=2.5)

    cancelled = []

    async def cancel(wid):
        cancelled.append(wid)

    stopped = await caps.family_tick(parent.database, cancel=cancel)

    assert stopped == [parent.id]
    assert (parent.row()["status"], parent.row()["stop_kind"]) == ("needs_human", "budget")
    assert child.row()["status"] == "paused"
    # Its walk task goes with its sessions: nothing is left walking a paused child.
    assert cancelled == ["c1"]


def test_raise_budget_on_a_slice_names_its_parent(client, repo):
    from support.api import _paused

    parent = _paused(client, repo, chain_template="default")
    child = _paused(client, repo, chain_template="default")
    import os
    import sqlite3
    from pathlib import Path

    conn = sqlite3.connect(Path(os.environ["KRAFT_RUN_DIR"]) / "orchestrator.db")
    conn.execute(
        "UPDATE work_items SET parent_id = ?, slice_generation = 1, slice_key = 1, "
        "status = 'needs_human' WHERE id = ?",
        (parent, child),
    )
    conn.commit()
    conn.close()

    r = client.post(f"/api/work-items/{child}/budget/raise", json={"budget_usd": 50})

    assert r.status_code == 409, r.text
    assert parent in r.json()["detail"]


@pytest.mark.parametrize(
    ("path", "parent_status", "c1_status", "c1_ends", "cascades"),
    [
        ("", "waiting", "active", "needs_human", True),
        ("build.run", "waiting", "active", "needs_human", False),
        ("", "needs_human", "active", "needs_human", False),
        ("", "needs_human", "paused", "paused", False),
    ],
    ids=[
        "family-cap-stops-the-family",
        "a-scoped-cap-stops-only-the-slice",
        "parent-already-stopped",
        "a-sibling-paused-mid-node-stays-paused",
    ],
)
async def test_a_slice_refused_on_the_family_cap_stops_its_family_at_once(
    item_on, repo, path, parent_status, c1_status, c1_ends, cascades
):
    """Not at the cap poller's next tick: the parent stops and the other slices
    pause in the same pass, so each sibling does not stop, and page, on its own
    at its next launch. Only the item-wide cap the family shares cascades, and a
    parent already stopped is not stopped twice. A sibling that family stop
    paused mid-node, with its walk still running, is refused at its next launch
    and stays paused: no late stop of its own."""
    parent = await item_on(_chain(), policy_override={"budget_usd": 2})
    c1 = await item_on(_chain(), wid="c1", policy_override={"budget_usd": 2})
    c2 = await item_on(_chain(), wid="c2", policy_override={"budget_usd": 2})
    state = store.GroupState(group="slices", phase="forked", generation=1)
    await parent.database.write(
        lambda c: (
            c.execute(
                "UPDATE work_items SET status = ?, stop_kind = 'slices', "
                "current_node_id = 'build', group_state = ? WHERE id = ?",
                (parent_status, state.to_json(), parent.id),
            ),
            c.execute(
                "UPDATE work_items SET parent_id = ?, slice_generation = 1, "
                "slice_key = CAST(substr(id, 2) AS INTEGER) WHERE id IN ('c1', 'c2')",
                (parent.id,),
            ),
            c.execute("UPDATE work_items SET status = ? WHERE id = 'c1'", (c1_status,)),
        )
    )
    await _spent(c1, TASK, usd=2.0)
    refused = UsdBreach(scope="usd", path=path, spent_usd=2.0, cap_usd=2.0, unknown_launches=0)
    await c1.database.write(
        lambda c: events.append(
            c, "c1", "scope_budget_reached", {**refused.model_dump(), "task": TASK}
        )
    )

    verdict = await stops.stop_for_budget(
        c1.database, "c1", c1.chain.chain.nodes[0], _policy.NO_BUDGET
    )

    assert verdict == c1.row()["status"] == c1_ends
    assert len(c1.events("work_item_needs_human")) == int(c1_ends == "needs_human")
    assert len(parent.events("work_item_needs_human")) == int(cascades)
    assert (c2.row()["status"] == "paused") is cascades


@pytest.mark.parametrize(
    ("level", "cap", "expect"),
    [
        ("task", {"token_budget": 1000}, (True, False)),
        ("step", {"budget_usd": 5}, (False, True)),
        ("chain", {"token_budget": 1000, "budget_usd": 5}, (True, True)),
        (None, None, (False, False)),
    ],
    ids=["task-token", "step-usd", "chain-both", "none"],
)
async def test_spend_caps_in_effect_reads_every_enclosing_scope(item_on, level, cap, expect):
    it = await (item_on(_chain(level, cap)) if level else item_on(_chain()))
    got = it.database.read(
        lambda c: caps.spend_caps_in_effect(c, it.row(), TASK, _policy.NO_BUDGET)
    )
    assert tuple(got) == expect


async def test_an_instance_dollar_cap_counts_as_a_dollar_cap(item_on):
    it = await item_on(_chain())
    got = it.database.read(
        lambda c: caps.spend_caps_in_effect(c, it.row(), TASK, _policy.Budget(daily_usd=5))
    )
    assert tuple(got) == (False, True)


@pytest.mark.parametrize(
    ("acp", "tokens", "unknown"),
    [(True, 0, True), (False, 0, False), (True, None, False)],
    ids=["acp-zero-tokens", "cli-zero-tokens", "acp-never-reached-a-prompt"],
)
async def test_an_acp_session_with_no_cost_is_unknown_spend_even_at_zero_tokens(
    item_on, acp, tokens, unknown
):
    it = await _item(item_on, "task", {"budget_usd": 5})
    await _spent(it, TASK, tokens=tokens, usd=None, acp=acp)
    got = _breach(it)
    assert (isinstance(got, UsdBreach) and got.unknown_launches == 1) is unknown


async def test_an_acp_sessions_unknown_cost_stops_the_item_dollar_cap_too(item_on):
    it = await item_on(_chain())
    await _spent(it, TASK, tokens=0, usd=None, acp=True)
    got = stops.budget_breach(
        it.database, it.id, _policy.Budget(work_item_usd=100), row=it.row(), path=TASK
    )
    assert isinstance(got, UsdBreach) and got.unknown_launches == 1 and got.cap_usd == 100


@pytest.mark.parametrize("cleared", [False, True], ids=["own-cap-set", "own-cap-cleared"])
async def test_unknown_spend_under_the_instance_cap_passes_once_the_items_own_cap_is_cleared(
    item_on, cleared
):
    """The stop reads the item's own cap, which defaults to `budget.work_item_usd`: clearing it
    (what `raise-budget --usd none` does on this stop) is what lets the retry run."""
    it = await item_on(_chain())
    await _spent(it, TASK, tokens=0, usd=None, acp=True)
    if cleared:
        await it.database.write(lambda c: store.raise_budget(c, it.id, None))
    budget = store.effective_budget(it.row(), _policy.Budget(work_item_usd=100))
    got = stops.budget_breach(it.database, it.id, budget, row=it.row(), path=TASK)
    assert (got is None) is cleared


async def test_a_session_that_never_reached_a_prompt_does_not_make_the_item_unknown(item_on):
    it = await item_on(_chain())
    await _spent(it, TASK, tokens=None, usd=None, acp=True)  # config_error, login, kill
    assert (
        stops.budget_breach(
            it.database, it.id, _policy.Budget(work_item_usd=100), row=it.row(), path=TASK
        )
        is None
    )


async def test_an_acp_session_that_reported_a_cost_is_ordinary_spend(item_on):
    it = await item_on(_chain())
    await _spent(it, TASK, tokens=10, usd=1.0, acp=True)
    assert (
        stops.budget_breach(
            it.database, it.id, _policy.Budget(work_item_usd=100), row=it.row(), path=TASK
        )
        is None
    )


@pytest.mark.parametrize("cap", ["scope", "instance"])
@pytest.mark.parametrize(
    ("model", "unknown"),
    [("claude-sonnet-4-5", 0), (None, 1)],
    ids=["tokens-on-a-priced-model-are-priced", "tokens-on-no-model-are-unknown"],
)
async def test_an_acp_turn_that_reported_tokens_and_no_cost_is_priced_or_unknown_never_free(
    item_on, model, unknown, cap
):
    """Through the real exit writer: a priced model's tokens settle to a cost, so the first turn
    is not counted unknown and the item stopped after it; tokens on no priced model stay unknown.
    Neither writes the CLI's `spend_unpriced` warning: an ACP launch is stopped on it instead."""
    it = await (_item(item_on, "item", {"budget_usd": 5}) if cap == "scope" else item_on(_chain()))
    await it.session("s", TASK, harness="fake-acp", model=model, acp=True)
    spent = usage.Usage(tokens_in=1000, tokens_out=500, model=model)  # a turn, no cost
    await it.database.write(
        lambda c: store.session_exited(c, "s", "done", None, spent, work_item_id=it.id)
    )
    budget = _policy.Budget(work_item_usd=100) if cap == "instance" else _policy.NO_BUDGET
    got = stops.budget_breach(it.database, it.id, budget, row=it.row(), path=TASK)
    assert (got.unknown_launches if isinstance(got, UsdBreach) else 0) == unknown
    assert (got is None) is (not unknown)
    assert (it.sessions()[0]["cost_usd"] is None) is bool(unknown)
    assert it.events("spend_unpriced") == []
