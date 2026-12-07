"""A rebase conflict a `/retry` or `/resume` hits refreshing the worktree,
before the walk (Kraft-e7anb): handed to the node's `on_conflict` handler, or,
on a retry at a node that declares none, to the library's resolver
(Kraft-fese8)."""

import pytest
from support.base_change import _gated, _prepared, _sub, _unmerge, _upstream_moves, _with_handler
from support.harness import NO_SETUP, git
from support.item_walk import approve

from kraft import events, executor, store
from kraft import policy as _policy
from kraft.addons import load
from kraft.templates import revision
from kraft.templates.library import TemplateLibrary
from kraft.templates.models import RecoveryPlan

#: What a retry's walk carries when the library has the resolver
#: (`LaunchContext.rebase_conflict_handler`): a stand-in for it, run by `script`.
_RESOLVER = RecoveryPlan.model_validate({"tasks": [_sub("resolve")]})


_RESTART = {"on_base_changed": {"restart_from": "verify"}}
_ITSELF = ["resolve", "sync", "open", "publish"]


@pytest.mark.parametrize(
    ("door", "fields", "resolver", "calls", "ends", "reopened"),
    [
        ("retry", _with_handler(), _RESOLVER, ["resolve", "check"], "awaiting_gate", ["review"]),
        ("resume", _with_handler(), _RESOLVER, ["resolve", "check"], "awaiting_gate", ["review"]),
        # Kraft-fese8: the node declares none, so a retry takes the library's,
        # and the node itself reruns on the new base.
        ("retry", {}, _RESOLVER, _ITSELF, "completed", []),
        # ...or its declared span, when it declares `restart_from` alone.
        ("retry", _RESTART, _RESOLVER, ["resolve", "check"], "awaiting_gate", ["review"]),
        # The shipped task itself, on the fake agent, which replays the rebase
        # its note names.
        ("retry", {}, "shipped", _ITSELF, "completed", []),
    ],
    ids=[
        "retry",
        "resume",
        "retry-takes-the-librarys-resolver",
        "retry-restarts-the-declared-span",
        "retry-runs-the-shipped-resolver",
    ],
)
async def test_a_conflict_at_the_door_goes_to_the_nodes_handler(
    item_on, script, fake_agent, monkeypatch, door, fields, resolver, calls, ends, reopened
):
    """Kraft-e7anb: a `/retry` or `/resume` refresh that conflicts is handed to
    the node's `on_conflict` handler the way a task's conflict is inside the
    walk -- and, resolved, reopens the span's approved gates the same way. A
    retry at a node that declares none hands it to the library's resolver at
    the path a declared one takes, and reruns that node, or the span it
    declares, on the new base
    (`a-retry-hands-its-conflict-to-the-library-resolver`)."""
    it = await item_on(_gated(**fields), "rebase")
    await approve(it, "review")
    await _prepared(it)
    sha = await _upstream_moves(it)

    async def rebase(_row):
        git(it.worktree, "rebase", sha)

    script.effects = {"resolve": rebase}
    if resolver == "shipped":
        library = TemplateLibrary.from_yaml_dir(
            fake_agent.templates, addons=load.installed(fake_agent.templates)
        )
        chain = store.materialized_chain_of(it.row())
        resolver = revision.rebase_conflict_handler(library, chain, None)
        script.real.add("resolve")
        monkeypatch.setenv("KRAFT_FAKE_AGENT", "rebase")

    assert await _enter_with_conflict(it, door, resolver=resolver) == ends
    assert script.calls[: len(calls)] == calls
    [recovery] = it.events("node_recovery_started")
    assert recovery["payload"]["tasks"] == ["rebase.on_base_changed.on_conflict.main.resolve"]
    assert it.row()["base_ref"] == sha
    assert [e["payload"]["gate"] for e in it.events("gate_reopened")] == reopened
    # Only the resolver is a real launch here: the shipped task ran as itself.
    assert len(fake_agent.prompts()) == (1 if "resolve" in script.real else 0)


@pytest.mark.parametrize(
    ("door", "resolver", "final"),
    [
        ("resume", _RESOLVER, False),
        ("retry", None, False),
        ("retry", _RESOLVER, True),
        ("retry:review", _RESOLVER, False),
        ("escalated", _RESOLVER, False),
    ],
    ids=[
        "a-resume",
        "a-retry-with-no-resolver",
        "a-retry-past-the-final-gate",
        "a-retry-at-a-gate",
        "an-escalations-own-retry",
    ],
)
async def test_a_conflict_at_the_door_with_no_handler_stops_for_a_human(
    item_on, script, door, resolver, final
):
    """`rebase-conflict-requires-explicit-handler`, at the door: nothing runs,
    the stop names the conflict, and the steer the door carried waits on the
    row for the next attempt. Only a retry takes the library's resolver, and
    not with none to take, nor past a `chain_finalized` gate, whose approval
    would let what the resolver wrote reach the merge unseen, nor at a gate,
    which has no `on_conflict` for it to stand in, nor an escalation's own
    retry, which no person may be behind.

    B7: no handler clears anything, so a real two-file conflict names both
    files `unresolved` and none `resolved`."""
    verify, review, rebase, publish = _gated()
    it = await item_on([verify, {**review, "chain_finalized": final}, rebase, publish], "rebase")
    await _prepared(it)
    _unmerge(it.worktree, "file_a.txt", "ours a", "theirs a")
    _unmerge(it.worktree, "file_b.txt", "ours b", "theirs b")
    # An ordinary, unstaged edit alongside the conflict: `--diff-filter=U` is
    # what keeps it out of `facts` (plain `git diff` would list it too).
    (it.worktree / "calc.py").write_text("# an unrelated unstaged edit\n")

    stopped = await _enter_with_conflict(it, door, steer="mind the auth", resolver=resolver)

    assert stopped == "needs_human"
    assert script.calls == []
    payload = it.events("work_item_needs_human")[-1]["payload"]
    assert payload["reason"] == "rebase failed for x"
    assert it.row()["pending_steer_context"] == "mind the auth"
    assert it.row()["stop_kind"] == "conflict"
    assert payload["facts"] == {"resolved": [], "unresolved": ["file_a.txt", "file_b.txt"]}


@pytest.mark.parametrize(
    ("door", "kept"),
    [("retry", False), ("agents-retry", True)],
    ids=["a-persons-retry-clears-them", "an-agents-retry-keeps-them"],
)
async def test_a_resolved_conflicts_restart_resets_cap_counters_only_for_a_person(
    item_on, script, door, kept
):
    """`only-a-person-resets-a-cap-counter`: the span a resolved door conflict
    restarts gets fresh fix-loop counters on a person's retry, and keeps them
    on one an assistant asked for."""
    it = await item_on(_gated(**_RESTART), "rebase")
    await approve(it, "review")
    await _prepared(it)
    sha = await _upstream_moves(it)
    script.effects = {"resolve": lambda _row: _rebase_onto(it, sha)}
    cap = _policy.Cap(3, 3600)
    await it.database.write(lambda c: store.bump_counter(c, it.id, "verify.fix_loop", cap))

    await _enter_with_conflict(it, door, resolver=_RESOLVER)

    counts = it.database.read(lambda c: store.cap_counts(c, it.id))
    assert ("verify.fix_loop" in counts) == kept, counts


async def test_a_resolved_conflict_past_its_restart_cap_keeps_the_steer(item_on, script):
    """The library's resolver resolved it, but the node's restarts are spent:
    the item stops, and the steer the retry carried -- never the resolver's --
    waits on the row for the next attempt. An assistant's retry: a person's
    would have given the restarts a fresh count."""
    it = await item_on(_gated(**_RESTART), "rebase")
    await _prepared(it)
    sha = await _upstream_moves(it)
    script.effects = {"resolve": lambda _row: _rebase_onto(it, sha)}
    cap = _policy.Cap(3, 3600)
    for _ in range(3):
        await it.database.write(
            lambda c: store.bump_counter(c, it.id, "rebase.on_base_changed", cap)
        )

    stopped = await _enter_with_conflict(
        it, "agents-retry", steer="mind the auth", resolver=_RESOLVER
    )

    assert stopped == "needs_human"
    assert script.calls == ["resolve"]
    assert it.row()["pending_steer_context"] == "mind the auth"


@pytest.mark.parametrize("rejected", [False, True], ids=["a-retrys-steer", "after-a-rejection"])
async def test_a_retrys_steer_reaches_the_node_its_resolved_conflict_reruns(
    item_on, script, rejected
):
    """The library's resolver is handed no steer: the retry's reaches the
    retried node's own agent once the conflict is resolved, and is never
    reported undelivered on the way. A rejection the item sat on is spent by
    the retry itself (`work_item_retried`), so its scoped note (Kraft-aio76)
    never meets the resolver: the retry's steer is the one that runs."""
    verify, review, rebase, publish = _gated()
    agent = {"id": "open", "kind": "agent", "harness": "fake", "prompt": "Open it."}
    rebase = {**rebase, "steps": [rebase["steps"][0], {"id": "open", "tasks": [agent]}]}
    it = await item_on([verify, review, rebase, publish], "rebase")
    await approve(it, "review")
    await _prepared(it)
    sha = await _upstream_moves(it)
    if rejected:
        note = {"gate": "review", "node": "rebase", "note": "mind the auth"}
        await it.database.write(lambda c: events.append(c, it.id, "gate_rejected", note))
    script.effects = {"resolve": lambda _row: _rebase_onto(it, sha)}

    resolver = RecoveryPlan.model_validate({"tasks": [{**agent, "id": "resolve"}]})
    await _enter_with_conflict(it, "retry", steer="mind the auth", resolver=resolver)

    [told] = script.taken["resolve"]
    assert told.startswith("A rebase conflict stopped") and "mind the auth" not in told
    assert script.taken["open"] == ["mind the auth"]
    assert not it.events("steer_undelivered")


async def _rebase_onto(it, sha):
    git(it.worktree, "rebase", sha)


async def _enter_with_conflict(it, door, steer=None, resolver=None):
    """What `/retry` and `/resume` hand the walk once their refresh conflicted,
    with `resolver` as the library's rebase-conflict resolver. `retry:<node>`
    retries at that node instead of `rebase`; `agents-retry` is one no person
    asked for, `escalated` an escalation agent's own."""
    launch = executor.LaunchContext(
        repo_entry=NO_SETUP, rebase_conflict_handler=lambda _chain, _repo: resolver
    )
    kwargs = dict(
        policy=_policy.Policy(loops={}, default=_policy.Cap(3, 3600)),
        launch=launch,
        conflict="rebase failed for x",
    )
    kind, _, at = door.partition(":")
    if kind != "resume":
        from kraft.templates.forks import ChainPath

        target = ChainPath.parse(store.materialized_chain_of(it.row()), at or "rebase")
        return await executor.retry(
            it.database,
            it.run_dirs,
            work_item_id=it.id,
            target=target,
            by_person=kind == "retry",
            escalated=kind == "escalated",
            steer=steer,
            **kwargs,
        )
    return await executor.run_once(
        it.database, it.run_dirs, work_item_id=it.id, steer=steer, **kwargs
    )
