"""A rebase conflict a `/retry` or `/resume` hits refreshing the worktree,
before the walk (Kraft-e7anb): handed to the node's `on_conflict` handler, or,
on a retry at a node that declares none, to the library's resolver
(Kraft-fese8) -- also when the conflict comes from the retried node's own
task, past a door that skipped the pushed branch (Kraft-o2yfb)."""

import inspect

import pytest
from support.base_change import (
    _chain,
    _gated,
    _prepared,
    _sub,
    _unmerge,
    _upstream_moves,
    _with_handler,
)
from support.frozen import v1_frozen
from support.harness import NO_SETUP, commit_all, git, v1_node, write
from support.item_walk import approve
from support.member_conflict import _BOTH, _IN_THE_MEMBER, _workspace_at
from support.workspace import repositories

from kraft import builtins as _builtins
from kraft import events, executor, item_paths, store
from kraft import policy as _policy
from kraft.addons import load
from kraft.config import git_read
from kraft.executor import gates
from kraft.templates import revision
from kraft.templates.library import TemplateLibrary
from kraft.templates.models import RecoveryPlan

#: What a retry's walk carries when the library has the resolver
#: (`LaunchContext.rebase_conflict_handler`): a stand-in for it, run by `script`.
_RESOLVER = RecoveryPlan.model_validate({"tasks": [_sub("resolve")]})


_RESTART = {"on_base_changed": {"restart_from": "verify"}}
#: The final review the library's resolver needs ahead of a node a gate comes
#: before (Kraft-1l7se).
_FINAL = v1_node("final_review", "gate", chain_finalized=True)


def _reviewed(**fields):
    """`_gated`, with a final review after it."""
    return [*_gated(**fields), _FINAL]


_ITSELF = ["resolve", "sync", "open", "publish"]


@pytest.mark.parametrize(
    ("door", "fields", "resolver", "calls", "ends", "reopened"),
    [
        ("retry", _with_handler(), _RESOLVER, ["resolve", "check"], "awaiting_gate", ["review"]),
        ("resume", _with_handler(), _RESOLVER, ["resolve", "check"], "awaiting_gate", ["review"]),
        # Kraft-fese8: the node declares none, so a retry takes the library's,
        # and the node itself reruns on the new base.
        ("retry", {}, _RESOLVER, _ITSELF, "awaiting_gate", []),
        # ...or its declared span, when it declares `restart_from` alone.
        ("retry", _RESTART, _RESOLVER, ["resolve", "check"], "awaiting_gate", ["review"]),
        # The shipped task itself, on the fake agent, which replays the rebase
        # its note names.
        ("retry", {}, "shipped", _ITSELF, "awaiting_gate", []),
        # Kraft-np3sh: a gate has no `on_conflict`, so the node before it takes
        # the library's, reruns, and the retried gate asks again; an approved
        # gate between them saw the code the resolver changed.
        ("retry:after", {}, _RESOLVER, _ITSELF[:3], "awaiting_gate", ["after", "mid"]),
    ],
    ids=[
        "retry",
        "resume",
        "retry-takes-the-librarys-resolver",
        "retry-restarts-the-declared-span",
        "retry-runs-the-shipped-resolver",
        "a-retry-at-a-gate",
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
    (`a-retry-hands-its-conflict-to-the-library-resolver`). A retry at a gate
    hands it to the node before the gate."""
    gated = door == "retry:after"
    it = await item_on(_after_rebase(_reviewed(**fields), *("mid", "after") * gated), "rebase")
    await approve(it, "review")
    if gated:
        await approve(it, "mid")
        await approve(it, "after")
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
    if gated:
        # The gate between asks first; the retried one asks after it.
        assert it.events("gate_requested")[-1]["payload"]["gate"] == "mid"


def _after_rebase(nodes, *gates):
    """`nodes` with the gates `gates` straight after `rebase`."""
    at = next(i for i, n in enumerate(nodes) if n["id"] == "rebase") + 1
    return [*nodes[:at], *(v1_node(g, "gate") for g in gates), *nodes[at:]]


def _sliced(_final):
    """`plan`, a slice group, then the gate `after` and a final review."""
    body = v1_node("implementation", tasks=[_sub("implement")])
    group = {"id": "slices", "kind": "group", "nodes": [body], "unforked": ["implementation"]}
    plan = v1_node("plan", tasks=[_sub("plan")])
    return v1_frozen([plan, group, v1_node("after", "gate"), _FINAL])


def _final_between(final):
    """`verify`, the gate `review` (final when `final`), then the gate `after`."""
    verify, review, rebase, publish = _gated()
    return [verify, {**review, "chain_finalized": final}, v1_node("after", "gate"), rebase, publish]


@pytest.mark.parametrize(
    ("door", "resolver", "final", "chain"),
    [
        ("resume", _RESOLVER, False, None),
        ("retry", None, False, None),
        ("retry", _RESOLVER, True, None),
        ("retry", _RESOLVER, False, None),
        ("escalated", _RESOLVER, False, None),
        ("retry:after", _RESOLVER, False, _sliced),
        ("retry:after", _RESOLVER, True, _final_between),
        ("retry:after", None, False, _final_between),
    ],
    ids=[
        "a-resume",
        "a-retry-with-no-resolver",
        "a-retry-past-the-final-gate",
        "a-retry-after-a-gate-with-no-final-review-ahead",
        "an-escalations-own-retry",
        "a-retry-at-a-gate-after-a-slice-group",
        "a-retry-at-a-gate-past-the-final-gate",
        "a-retry-at-a-gate-with-no-resolver",
    ],
)
async def test_a_conflict_at_the_door_with_no_handler_stops_for_a_human(
    item_on, script, door, resolver, final, chain
):
    """`rebase-conflict-requires-explicit-handler`, at the door: nothing runs,
    the stop names the conflict, and the steer the door carried waits on the
    row for the next attempt. Only a retry takes the library's resolver, and
    not with none to take, nor past a `chain_finalized` gate, whose approval
    would let what the resolver wrote reach the merge unseen, nor after a
    gate with no final review ahead to show it to a person, nor an
    escalation's own retry, which no person may be behind. At a gate it goes
    to the node before it (Kraft-np3sh), but not to a slice group, whose rerun
    would be every slice's, nor past a `chain_finalized` gate between them.

    B7: no handler clears anything, so a real two-file conflict names both
    files `unresolved` and none `resolved`."""
    verify, review, rebase, publish = _gated()
    nodes = [verify, {**review, "chain_finalized": final}, rebase, publish]
    it = await item_on(chain(final) if chain else nodes, "after" if chain else "rebase")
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
    # On the node retried, a gate included, never the node before it.
    assert payload["node_id"] == ("after" if chain else "rebase")


@pytest.mark.parametrize(
    ("door", "in_the_walk", "itself", "kept"),
    [
        ("retry", False, False, False),
        ("agents-retry", False, False, True),
        ("retry", True, False, False),
        ("agents-retry", True, False, True),
        ("retry", True, True, False),
        ("agents-retry", True, True, True),
    ],
    ids=[
        "a-persons-retry-clears-them",
        "an-agents-retry-keeps-them",
        "a-persons-retry-clears-them-in-the-walk",
        "an-agents-retry-keeps-them-in-the-walk",
        "a-persons-retry-clears-them-rerunning-the-node",
        "an-agents-retry-keeps-them-rerunning-the-node",
    ],
)
async def test_a_resolved_conflicts_restart_resets_cap_counters_only_for_a_person(
    item_on, script, door, in_the_walk, itself, kept
):
    """`only-a-person-resets-a-cap-counter`: the span a resolved door conflict
    restarts gets fresh fix-loop counters on a person's retry, and keeps them
    on one an assistant asked for -- also when the conflict is the retried
    node's own task's (Kraft-o2yfb)."""
    # A node that declares no span reruns itself: its own loop's counter.
    fields = {"fix_loop": {"tasks": [_sub("fix")]}} if itself else _RESTART
    counter = "rebase.fix_loop" if itself else "verify.fix_loop"
    it = await item_on(_reviewed(**fields), "rebase")
    await approve(it, "review")
    await _prepared(it)
    sha = await _upstream_moves(it)
    script.effects = {"resolve": lambda _row: _rebase_onto(it, sha)}
    if in_the_walk:
        script.plan = {"sync": ["conflict", "done"]}
    cap = _policy.Cap(3, 3600)
    await it.database.write(lambda c: store.bump_counter(c, it.id, counter, cap))

    conflict = None if in_the_walk else "rebase failed for x"
    await _enter_with_conflict(it, door, resolver=_RESOLVER, conflict=conflict)
    assert it.events("node_recovery_started")

    counts = it.database.read(lambda c: store.cap_counts(c, it.id))
    assert (counter in counts) == kept, counts


@pytest.mark.parametrize(
    ("fields", "in_the_walk", "calls"),
    [
        (_RESTART, False, ["resolve"]),
        # Kraft-5bfqa: the node's own task conflicted, and with no span
        # declared the node would rerun itself.
        ({}, True, ["sync", "resolve"]),
        (_RESTART, True, ["sync", "resolve"]),
    ],
    ids=["at-the-door", "in-the-walk-rerunning-the-node", "in-the-walk-restarting-the-span"],
)
async def test_a_resolved_conflict_past_its_restart_cap_keeps_the_steer(
    item_on, script, fields, in_the_walk, calls
):
    """The library's resolver resolved it, but the node's restarts are spent:
    the item stops, and the steer the retry carried -- never the resolver's --
    waits on the row for the next attempt. An assistant's retry: a person's
    would have given the restarts a fresh count."""
    it = await item_on(_reviewed(**fields), "rebase")
    await _prepared(it)
    sha = await _upstream_moves(it)
    script.effects = {"resolve": lambda _row: _rebase_onto(it, sha)}
    if in_the_walk:
        script.plan = {"sync": ["conflict", "done"]}
    cap = _policy.Cap(3, 3600)
    for _ in range(3):
        await it.database.write(
            lambda c: store.bump_counter(c, it.id, "rebase.on_base_changed", cap)
        )

    stopped = await _enter_with_conflict(
        it,
        "agents-retry",
        steer="mind the auth",
        resolver=_RESOLVER,
        conflict=None if in_the_walk else "rebase failed for x",
    )

    assert stopped == "needs_human"
    assert script.calls == calls
    assert it.row()["pending_steer_context"] == "mind the auth"


@pytest.mark.parametrize(
    ("rejected", "door", "extra"),
    [
        (False, "retry", None),
        (True, "retry", None),
        (False, "retry:after", None),
        (False, "retry:after", "declared"),
        (False, "retry:after", "on-failure"),
    ],
    ids=[
        "a-retrys-steer",
        "after-a-rejection",
        "a-retry-at-a-gate",
        "a-retry-at-a-gate-past-a-declared-handler",
        "a-retry-at-a-gate-past-a-recovery-handler",
    ],
)
async def test_a_retrys_steer_reaches_the_node_its_resolved_conflict_reruns(
    item_on, script, rejected, door, extra
):
    """The library's resolver is handed no steer: the retry's reaches the
    retried node's own agent once the conflict is resolved, and is never
    reported undelivered on the way. A rejection the item sat on is spent by
    the retry itself (`work_item_retried`), so its scoped note (Kraft-aio76)
    never meets the resolver: the retry's steer is the one that runs. A retry
    at a gate keeps it for the gate and the work after it, where the route
    checked it could land: neither the rerun of the node before the gate nor
    a conflict or recovery handler it declares takes it, and the gate asking again reports it
    undelivered, as a retry at a gate with no conflict does."""
    verify, review, rebase, publish = _gated()
    agent = {"id": "open", "kind": "agent", "harness": "fake", "prompt": "Open it."}
    rebase = {**rebase, "steps": [rebase["steps"][0], {"id": "open", "tasks": [agent]}]}
    if extra == "declared":
        handler = {"tasks": [{**agent, "id": "resolve"}]}
        rebase["on_base_changed"] = {"restart_from": "rebase", "on_conflict": handler}
    elif extra == "on-failure":
        rebase["on_failure"] = {"tasks": [{**agent, "id": "heal"}]}
        script.plan = {"open": ["failed", "done"]}
    gates = ("after",) if door == "retry:after" else ()
    nodes = _after_rebase([verify, review, rebase, publish, _FINAL], *gates)
    it = await item_on(nodes, "rebase")
    await approve(it, "review")
    await _prepared(it)
    sha = await _upstream_moves(it)
    if rejected:
        note = {"gate": "review", "node": "rebase", "note": "mind the auth"}
        await it.database.write(lambda c: events.append(c, it.id, "gate_rejected", note))
    script.effects = {"resolve": lambda _row: _rebase_onto(it, sha)}

    resolver = RecoveryPlan.model_validate({"tasks": [{**agent, "id": "resolve"}]})
    await _enter_with_conflict(it, door, steer="mind the auth", resolver=resolver)

    [told] = script.taken["resolve"]
    assert told.startswith("A rebase conflict stopped") and "mind the auth" not in told
    at_gate = door == "retry:after"
    assert script.taken["open"][0] == (None if at_gate else "mind the auth")
    assert all("mind the auth" not in note for note in script.taken.get("heal", []))
    undelivered = [e["payload"]["steer"] for e in it.events("steer_undelivered")]
    assert undelivered == (["mind the auth"] if at_gate else [])


_SELF = ["sync", "resolve", "sync", "open", "publish"]


@pytest.mark.parametrize(
    ("door", "fields", "plan", "ends", "calls"),
    [
        ("retry", {}, {}, "completed", _SELF),
        ("retry", {"fix_loop": {"tasks": [_sub("fix")]}}, {}, "completed", _SELF),
        ("retry", _RESTART, {}, "completed", ["sync", "resolve", "check", *_SELF[2:]]),
        ("retry", {}, {"resolve": ["failed"]}, "needs_human", ["sync", "resolve"]),
        ("retry", {}, {"sync": ["failed"]}, "needs_human", ["sync"]),
        ("resume", {}, {}, "needs_human", ["sync"]),
        ("escalated", {}, {}, "needs_human", ["sync"]),
        ("retry:verify", {}, {}, "needs_human", ["check", "sync"]),
    ],
    ids=[
        "a-retry-lends-the-resolver",
        "a-retry-of-a-node-with-a-fix-loop",
        "a-retry-restarts-the-declared-span",
        "the-lent-resolver-fails",
        "a-lent-node-fails-with-no-conflict",
        "a-resume",
        "an-escalations-own-retry",
        "a-retry-at-an-earlier-node",
    ],
)
async def test_a_retried_nodes_own_conflict_goes_to_the_library_resolver(
    item_on, script, door, fields, plan, ends, calls
):
    """Kraft-o2yfb: the retry door's refresh skips a pushed branch, so the
    forced rebase a gate rejection asks of `draft_merge_request`, or the one a
    CI wait makes, conflicts in the walk, not at the door. A retry lends the
    node it retried the library's resolver there too, on that first walk of it
    only, and the node reruns itself, or the span it declares, on the new base.
    The retry's steer reaches the node's own agent, not the resolver, and waits
    on the item if the resolver fails. A resume, an escalation's own retry, and
    a node the retry only walks on to stop for a human as before."""
    agent = {"id": "open", "kind": "agent", "harness": "fake", "prompt": "Open it."}
    verify, rebase, publish = _chain(**fields)
    rebase = {**rebase, "steps": [rebase["steps"][0], {"id": "open", "tasks": [agent]}]}
    it = await item_on([verify, rebase, publish], "rebase")
    await _prepared(it)
    sha = await _upstream_moves(it)
    script.plan = {"sync": ["conflict", "done"], **plan}
    script.effects = {"resolve": lambda _row: _rebase_onto(it, sha)}
    resolver = RecoveryPlan.model_validate({"tasks": [{**agent, "id": "resolve"}]})

    stopped = await _enter_with_conflict(
        it, door, steer="mind the auth", resolver=resolver, conflict=None
    )

    assert stopped == ends
    assert script.calls == calls
    if "resolve" in calls:
        [told] = script.taken["resolve"]
        assert "mind the auth" not in told
        assert not it.events("steer_undelivered")
    if ends == "completed":
        assert script.taken["open"] == ["mind the auth"]
        assert it.row()["base_ref"] == sha
    elif "resolve" in calls:
        assert it.row()["pending_steer_context"] == "mind the auth"
    else:
        assert not it.events("node_recovery_started")
        assert it.row()["stop_kind"] == "failed"
        assert it.row()["pending_steer_context"] is None


async def test_a_conflict_the_door_resolved_is_the_retrys_one_lend(item_on, script):
    """A retry whose door conflict the library's resolver resolved does not
    lend it again when the rerun node's own task conflicts: that stops."""
    it = await item_on(_chain(), "rebase")
    await _prepared(it)
    sha = await _upstream_moves(it)
    script.plan = {"sync": ["conflict"]}
    script.effects = {"resolve": lambda _row: _rebase_onto(it, sha)}

    assert await _enter_with_conflict(it, "retry", resolver=_RESOLVER) == "needs_human"
    assert script.calls == ["resolve", "sync"]
    assert len(it.events("node_recovery_started")) == 1


async def _rebase_onto(it, sha):
    git(it.worktree, "rebase", sha)


#: A node's own handler, restarting at the node itself so the walk goes on to
#: the final review.
_DECLARED = {
    "on_base_changed": {"restart_from": "rebase", "on_conflict": {"tasks": [_sub("resolve")]}}
}
#: A name `git diff --name-only` C-quotes unless given `-z`, with a leading
#: space a stripped read would drop.
_SHARED = " shared ø.txt"


@pytest.mark.parametrize(
    ("door", "fields", "branch", "files"),
    [
        ("retry", {}, "edits", [_SHARED]),
        ("resume", _DECLARED, "edits", [_SHARED]),
        ("retry", {}, "renames", [_SHARED]),
        ("retry", {}, "lost-base", []),
        ("agents-retry", {}, "capped", [_SHARED]),
        ("retry", {}, "no-brief", [_SHARED]),
    ],
    ids=[
        "the-lent-resolver",
        "the-nodes-own-on-conflict",
        "the-branch-renamed-what-the-base-changed",
        "the-old-base-is-unreachable",
        "the-restart-cap-is-spent",
        "the-brief-is-missing",
    ],
)
async def test_the_final_review_names_a_conflict_a_resolver_resolved(
    item_on, script, door, fields, branch, files
):
    """Kraft-1l7se: the node reruns only itself, so the gate before it stays
    approved over what the resolver changed; the final review's brief names
    the node, which handler resolved it, and the files both the base and the
    branch changed: a rename by its old name too, and with none it can read,
    it says so. The record stands when the restart it asks for is capped.
    With no brief to name them in, the gate's request does (Kraft-ikp81)."""
    verify, review, rebase, publish = _gated(**fields)
    final = {**_FINAL, "artifact": "review_brief"}
    it = await item_on([verify, review, rebase, publish, final], "rebase")
    await approve(it, "review")
    lines = [f"line {n}\n" for n in range(10)]
    (it.repo / _SHARED).write_text("".join(lines))
    commit_all(it.repo, "shared")
    await _prepared(it)
    if branch == "renames":
        git(it.worktree, "mv", _SHARED, "moved.txt")
    else:
        (it.worktree / _SHARED).write_text("".join(["ours\n", *lines[1:]]))
    commit_all(it.worktree, "the item's change")
    (it.repo / _SHARED).write_text("".join([*lines[:9], "theirs\n"]))
    sha = commit_all(it.repo, "the base's change")
    script.effects = {"resolve": lambda _row: _rebase_onto(it, sha)}
    brief = item_paths.document_name(it.id, "review_brief")
    if branch != "no-brief":
        write(*item_paths.locate(it.run_dirs, it.id, brief), "# brief\n")
    if branch == "lost-base":
        await it.database.write(lambda c: store.set_base_ref(c, it.id, "0" * 40))
    cap = _policy.Cap(3, 3600)
    for _ in range(3 if branch == "capped" else 0):
        await it.database.write(
            lambda c: store.bump_counter(c, it.id, "rebase.on_base_changed", cap)
        )

    ends = await _enter_with_conflict(it, door, resolver=_RESOLVER)

    [resolved] = it.events("rebase_conflict_resolved")
    assert resolved["payload"] == {"node_id": "rebase", "files": files, "lent": not fields}
    if branch == "capped":
        assert ends == "needs_human" and it.row()["stop_kind"] == "cap"
        return
    assert ends == "awaiting_gate" and gates.pending_gate(it.database, it.id) == "final_review"
    requested = it.events("gate_requested")[-1]["payload"]
    assert requested.get("unflagged_conflicts") == (["rebase"] if branch == "no-brief" else None)
    if branch == "no-brief":
        return
    text = item_paths.read_document(it.run_dirs, it.id, brief)
    by = "the library's resolver" if not fields else "its `on_conflict`"
    named = f"`{_SHARED}`" if files else "no file both sides changed could be read"
    assert f"node `rebase`, by {by}" in text and named in text


#: The span a declared `restart_from: verify` reruns after the member's
#: resolution, and the node rerunning itself after the lent resolver's.
_SPAN = ["sync", "resolve", "check", "sync", "open", "publish"]
_STOPPED = ["sync", "resolve"]

_HANDLER = _with_handler()
_SPLIT = {"resolved": ["repos/pkg/calc.py"], "unresolved": ["repos/pkg/notes.txt"]}
_INFRA = "infra"
_AGAIN = {"resolved": [], "unresolved": ["repos/pkg/calc.py"]}


@pytest.mark.parametrize(
    ("door", "fields", "handler", "calls", "stop"),
    [
        ("resume", _HANDLER, "resolves", _SPAN, None),
        # The node declares none: a retry lends the library's, and the node
        # reruns itself.
        ("retry", {}, "resolves", ["sync", *_ITSELF], None),
        ("resume", {**_HANDLER, "fix_loop": {"tasks": [_sub("fix")]}}, "resolves", _SPAN, None),
        ("resume", _HANDLER, "fails", _STOPPED, _BOTH),
        ("retry", {}, "fails", _STOPPED, _BOTH),
        ("resume", _HANDLER, "rebases-but-reports-failed", _STOPPED, _BOTH),
        ("resume", _HANDLER, "leaves-it-paused", _STOPPED, _BOTH),
        ("resume", _HANDLER, "resolves-one-file-of-two", _STOPPED, _SPLIT),
        ("resume", _HANDLER, "leaves-it-off-its-branch", _STOPPED, _BOTH),
        ("resume", _HANDLER, "does-not-rebase", _STOPPED, _BOTH),
        ("resume", _HANDLER, "resets-it-to-the-base", _STOPPED, _BOTH),
        ("resume", _HANDLER, "drops-a-commit", _STOPPED, _BOTH),
        ("resume", _HANDLER, "recommits-its-messages-empty", _STOPPED, _BOTH),
        ("resume", _HANDLER, "leaves-the-root-off-its-branch", _STOPPED, _BOTH),
        ("resume", _HANDLER, "leaves-the-roots-index-locked", _STOPPED, _BOTH),
        ("resume", _HANDLER, "asks", _STOPPED, "question"),
        # Kraft-ite53: a retry's forced rebase of a pushed member conflicts at
        # the door, before the walk.
        ("forced-retry", _HANDLER, "resolves", _SPAN[1:], None),
        ("forced-retry", {}, "resolves", _ITSELF, None),
        ("forced-retry:after", {}, "resolves", _ITSELF[:3], "gate"),
        ("forced-retry", {}, None, [], _BOTH),
        # Kraft-9h6rc: the member resolved, the forced rebase goes on to the
        # root, whose own conflict goes to the same handler; a member that
        # conflicts again is not handed over twice.
        ("forced-retry+moves", {}, "resolves", _ITSELF, None),
        ("forced-retry+conflicts", {}, "resolves-then-the-root", ["resolve", *_ITSELF], None),
        ("forced-retry", {}, "resolves-as-its-base-moves-again", ["resolve"], _AGAIN),
        ("forced-retry+moves", {}, "resolves-as-the-base-goes", ["resolve"], _INFRA),
    ],
    ids=[
        "a-declared-handler",
        "the-lent-resolver",
        "a-node-with-a-fix-loop",
        "the-handler-fails",
        "the-lent-resolver-fails",
        "rebased-but-reported-failed",
        "a-rebase-left-under-way",
        "one-file-of-two-resolved",
        "the-member-left-off-its-branch",
        "the-member-not-rebased",
        "the-member-reset-to-its-base",
        "a-member-commit-dropped",
        "the-member-recommitted-empty",
        "the-root-left-off-its-branch",
        "the-repoint-did-not-land",
        "the-handler-asks",
        "a-forced-retry-to-a-declared-handler",
        "a-forced-retry-to-the-lent-resolver",
        "a-forced-retry-at-a-gate",
        "a-forced-retry-with-no-handler",
        "a-forced-retry-rebases-the-root-after-the-member",
        "a-forced-retry-hands-the-roots-conflict-on",
        "a-member-that-conflicts-again-stops",
        "the-rebase-after-it-fails",
    ],
)
async def test_a_workspace_members_conflict_goes_to_the_nodes_handler(
    database, run_dirs, tmp_path, script, door, fields, handler, calls, stop
):
    """Kraft-uf9ul: a workspace member's conflict goes to the handler a root
    conflict would, lent or declared, briefed on the member's checkout, the
    item's branch there and the member's own base. It is believed only when
    the member holds a finished rebase onto that base, on the item's branch,
    with every commit the item had there: then the root is repointed at the
    member's rebased head and the span restarts, and `base_ref`, the root's,
    stays. Otherwise the item stops naming the member, its base and its files,
    or with the handler's question.

    Kraft-ite53: a retry's forced rebase reaches a pushed member before the
    walk, and its conflict goes to the same handler; at a gate, to the node
    before it, as a root conflict's does. Resolved, the forced rebase goes on
    to the root, which lands on its new base, its own conflict going to the
    same handler; a member that conflicts again stops (Kraft-9h6rc)."""
    forced, door = door.startswith("forced-"), door.removeprefix("forced-")
    door, _, root = door.partition("+")
    after = ("after",) if door.endswith(":after") else ()
    it, member = await _workspace_at(database, run_dirs, tmp_path, fields, gates=after)
    branch = store.branch_for(it.row())
    base_ref = forked = it.row()["base_ref"]
    if root == "conflicts":
        write(it.worktree, "app.py", "ours\n")
        commit_all(it.worktree, "the item changes app.py")
        write(it.repo, "app.py", "theirs\n")
    if root:
        # The root's base moves too, which the forced rebase reaches last.
        base_ref = await _upstream_moves(it)
    effect, reports = _IN_THE_MEMBER[handler] if handler else (None, None)
    pointers = []
    conflict = None
    if forced:
        # Pushed: only a forced rebase reaches the member's branch, or the root's.
        for pushed in (member, it.worktree):
            git(pushed, "update-ref", f"refs/remotes/origin/{branch}", "HEAD")
        with pytest.raises(_builtins.RebaseConflict) as raised:
            await _builtins.rebase_with_members(
                database, run_dirs, it.row(), it.worktree, it.repo, branch,
                base="main", remaining=lambda: 60, members=True, force=True,
            )  # fmt: skip
        conflict = raised.value
        assert (conflict.member, conflict.base) == ("repos/pkg", "develop")

    async def sync(row):
        # `mr_rebase`'s own member pass: a real conflict the first time,
        # nothing left to move on the restart, whose repoint would cover
        # for a resolution that made none: the pointer is read first.
        pointers.append(git_read(it.worktree, "rev-parse", "HEAD:repos/pkg"))
        await _builtins._rebase_members(
            database, row["id"], it.worktree, branch, "main", lambda: 60
        )

    async def resolve(_row):
        if inspect.isawaitable(done := effect(it, member)):
            await done

    script.effects = {"sync": sync, "resolve": resolve}
    script.plan = {"resolve": [reports]}

    ended = await _enter_with_conflict(
        it,
        door,
        steer="mind the auth",
        resolver=_RESOLVER if handler else None,
        conflict=conflict,
        repositories=repositories(tmp_path, "pkg"),
    )

    status = "completed" if stop is None else "needs_human"
    # A gate's wait reads `needs_human`, like a stop: `ended` says which.
    assert (ended, it.status()) == ("awaiting_gate" if after else status, status)
    assert script.calls == calls
    lent = "on_base_changed" not in fields
    if handler:
        note = script.steers["resolve"][0].take()
        assert "workspace member repos/pkg, not in the root" in note
        assert f"checked out at {member} on branch {branch}" in note
        assert "own base origin/develop" in note
        assert "in the member: calc.py, notes.txt" in note
        # What landed on the member's own base, read in the member.
        assert "the member's develop moves" in note
        # A retry's steer is for the node it retried, never the lent resolver's.
        assert ("mind the auth" in note) == (not lent and not after)
    # The member resolved, the root's rebase after it failed: its base stays.
    assert it.row()["base_ref"] == (forked if stop == _INFRA else base_ref)
    if stop == _INFRA:
        assert it.row()["stop_kind"] == "infra"
        assert it.events("work_item_needs_human")[-1]["payload"]["facts"] == {"cause": "git"}
        return
    if stop in (None, "gate"):
        [resolved, *rooted] = it.events("rebase_conflict_resolved")
        assert [r["payload"] for r in rooted] == (
            [{"node_id": "rebase", "files": ["app.py"], "lent": True}]
            if root == "conflicts"
            else []
        )
        assert resolved["payload"] == {
            "node_id": "rebase",
            "files": ["repos/pkg/calc.py", "repos/pkg/notes.txt"],
            "lent": lent,
            "member": "repos/pkg",
        }
        # Repointed by the resolution, before the restart's own member pass.
        assert pointers[-1] == git_read(member, "rev-parse", "HEAD")
        assert git_read(it.worktree, "rev-parse", "HEAD:repos/pkg") == pointers[-1]
        assert git(it.worktree, "status", "--porcelain") == ""
        # The root on the base `base_ref` names, moved or not, and a clean move verified.
        git(it.worktree, "merge-base", "--is-ancestor", base_ref, "HEAD")
        verified = [e["payload"]["reported_head"] for e in it.events("worktree_rebase_verified")]
        assert verified == ([base_ref] if root == "moves" else [])
        # Borrowed at a gate, which asks again once its node reran.
        assert gates.pending_gate(it.database, it.id) == ("after" if after else None)
        return
    again = stop is _AGAIN
    assert len(it.events("rebase_conflict_resolved")) == (1 if again else 0)
    payload = it.events("work_item_needs_human")[-1]["payload"]
    assert ("again after its conflict handler resolved it" in payload["reason"]) == again
    if stop == "question":
        assert payload["reason"] == "needs_context: Still wanted?"
        assert it.row()["stop_kind"] == "question"
        return
    assert "workspace member repos/pkg" in payload["reason"]
    assert "in repos/pkg onto origin/develop" in payload["reason"]
    assert payload["facts"] == stop
    assert it.row()["stop_kind"] == "conflict"
    # ...which waits on the row when the lent resolver stops, or none ran.
    assert (it.row()["pending_steer_context"] == "mind the auth") == (door == "retry")


async def _enter_with_conflict(
    it, door, steer=None, resolver=None, conflict="rebase failed for x", repositories=None
):
    """What `/retry` and `/resume` hand the walk once their refresh conflicted,
    with `resolver` as the library's rebase-conflict resolver (`conflict=None`:
    the refresh was clean, or skipped a pushed branch). `retry:<node>`
    retries at that node instead of `rebase`; `agents-retry` is one no person
    asked for, `escalated` an escalation agent's own. `repositories`: a
    workspace item's connected members."""
    launch = executor.LaunchContext(
        repo_entry=NO_SETUP,
        rebase_conflict_handler=lambda _chain, _repo: resolver,
        repositories=repositories or {},
    )
    kwargs = dict(
        policy=_policy.Policy(loops={}, default=_policy.Cap(3, 3600)),
        launch=launch,
        conflict=conflict,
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
