from __future__ import annotations

from fastapi import HTTPException, Request
from pydantic import BaseModel

from kraft import events, executor, inplace, reviewed_head, slices, store, when_free
from kraft.api import api_router, deps
from kraft.api.routes import artifacts, board
from kraft.api.routes.lifecycle import (
    _moved_under_refusal,
    _stop_live_sessions,
    chain_or_409,
    head_moved_refusal,
    head_refusal,
    held_refusal,
    refresh_base,
)
from kraft.config import git_read
from kraft.executor import stops
from kraft.templates import revision, slicing
from kraft.templates.models import ForgeAction, ForgeTask, GateNode
from kraft.vocab import ChainEvent, GateEvent, StopKind


def gate_nodes(st, row) -> tuple:
    """This item's ordered nodes, as the executor sees them: the frozen
    `MaterializedChain`, node overrides folded on
    (`store.effective_nodes`). One reader for every gate route, so the
    approve door, the reject door and the walk cannot disagree about where a
    gate sits."""
    return store.effective_nodes(chain_or_409(row), store.node_overrides_of(row))


def _gate_or_404(nodes, gate: str):
    node = next((n for n in nodes if isinstance(n.node, GateNode) and n.id == gate), None)
    if node is None:
        raise HTTPException(404, f"unknown gate {gate!r}")
    return node


class GateReject(BaseModel):
    note: str
    #: Where the chain re-enters. Defaults to the gate node's `reject_to`, and
    #: failing that to the gate node itself (Kraft-ko7j).
    node: str | None = None


class GateApprove(BaseModel):
    #: The chain revision's digest, as the artifact the approver read carried
    #: it (Kraft-ec66w). Other gate kinds need none.
    digest: str | None = None
    #: The head the person was shown at the final gate, as `kraft view show`
    #: printed it (`kraft.reviewed_head.token`). Other gates need none.
    head: str | None = None


async def apply_approval(
    st, row, gate: str, *, viewer: bool = False, seen: str | None = None
) -> tuple[tuple | None, str | None]:
    """Everything an approval does before the chain is allowed to move, and the
    ordered nodes it may move along -- or `(None, reason)` when it must not move
    at all.

    One function, two doors: the `POST .../approve` endpoint (a human) and
    `kraft.executor.gates.review_gates` (an agent's `approve` verdict), which reaches it
    through the callback built by `deps._on_approve(st)` and passed to each
    executor launch as `on_approve`.
    The same rule `apply_rejection` already enforces for the other verdict:
    an agent's approval must have exactly the effects a person's would.

    **The final-review gate is selected by `GateNode.chain_finalized`, never by
    its name** (`chain-finalized-remains-a-dedicated-marker`): a chain may call
    that gate whatever it likes.

    What the marker still buys, and it is the difference an ordinary gate must
    not have: **a final-review gate cannot be approved without its document.**
    Every other gate is answerable with nothing to read (`gate_artifact`'s own
    contract -- an agent that reported done without honouring the artifact
    contract still leaves a decidable gate), but the whole subject of this one is
    the review it names, so approving it with no document approves nothing.
    Kraft-iv4y's posture: a clear 422 telling the human to `kraft item retry` the
    node that owed the document, not a 200 that changed nothing. Any other gate
    opts into the same refusal with `artifact_required: true`; the final gate
    keeps it without one, so no shipped final gate becomes approvable with
    nothing to read (R31).

    **A gate about a `chain_revision` revises the chain** (Kraft-oydes): its
    change set is applied to the item's chain and the result replaces it
    (`_revise`), and the nodes returned are the revised ones, so the walk the
    approval starts runs them. One that cannot be applied refuses the approval
    with its reason, and the chain is untouched. A `chain_finalized` approval
    does not revise anything.
    """
    nodes = gate_nodes(st, row)
    node = _gate_or_404(nodes, gate)
    await artifacts._ingest_approved_gate_artifact(st, row, gate)
    missing = executor.gate_artifact(st.run_dirs, row, gate) is None
    if node.node.chain_finalized and missing:
        return None, (
            f"{gate}: the final review document is missing; the node that owed it did not write one"
        )
    if node.node.artifact_required and missing:
        return None, (
            f"{gate}: the required document {node.node.artifact!r} is missing; "
            "retry the node that owes it"
        )
    if node.node.artifact == revision.CHAIN_REVISION:
        reason = await _revise(st, row, gate, viewer=viewer, seen=seen)
        if reason is not None:
            return None, reason
        return gate_nodes(st, deps._work_item_row(st, row["id"])), None
    return nodes, None


async def _revise(st, row, gate: str, *, viewer: bool, seen: str | None) -> str | None:
    """Apply the chain revision `gate` is about, or say why it cannot be.

    Nothing to apply is not a refusal: a revision gate with no document is
    answerable like any other gate, and approving it changes nothing. A
    revision this gate request already applied is not applied twice -- a
    failure between this write and the gate's own approval leaves the gate
    pending, and approving again must not replay the change set against the
    chain it already revised.
    """
    for e in reversed(st.db.read(lambda c: events.read_after(c, 0, row["id"]))):
        if (
            e["type"] in (GateEvent.CHAIN_REVISED, GateEvent.REQUESTED)
            and e["payload"].get("gate") == gate
        ):
            if e["type"] == GateEvent.CHAIN_REVISED:
                return None
            break
    rel = executor.gate_artifact(st.run_dirs, row, gate)
    if rel is None:
        return None
    read = await artifacts._read_worktree_artifact(st, row["id"], rel)
    if read is None:
        return f"{gate}: the chain revision could not be read"
    chain = executor.chain_of(row)
    try:
        changes = slicing.with_slicing(
            revision.parse(read[0]),
            chain,
            slices.slicing_input(st.run_dirs, row, deps.max_slices(st)),
            at=gate,
        )
        revised = revision.revise(
            chain,
            changes,
            at=gate,
            library=getattr(st, "library", None),
            repo_id=deps.item_repo_id(st, row),
        )
    except revision.RevisionError as exc:
        return f"{gate}: {exc}"
    if revised is chain:
        return None
    # Bound to what was shown (Kraft-ze1yj): an `add` resolves out of the live
    # library, which may have been edited and reloaded since. A person's
    # approval (`viewer`) carries the digest of the render they read, so a
    # later render by someone else can't stand in for it (Kraft-ec66w).
    current = revision.digest(revised)
    if viewer and seen is None:
        raise revision.StaleRevision(
            f"{gate}: approving a chain revision needs the digest of the one you reviewed;"
            " read it with `kraft view artifact` and approve with the digest it prints"
        )
    # An agent's verdict carries its own `seen` now, captured at the moment
    # its reviewer read the artifact (`kraft.executor.gates.review_gates`,
    # Kraft-rndd1) -- the same binding a person's `viewer` approval has, just
    # supplied a different way. Only fall back to whatever a person last
    # rendered when the caller supplied nothing at all: a launch built with
    # no live template library to capture its own digest with
    # (`LaunchContext.chain_revision_digest` is None), which is the one case
    # this fix cannot improve on the old behaviour for.
    if not viewer and seen is None:
        seen = st.db.read(lambda c: store.shown_revision(c, row["id"], gate))
    if seen is not None and seen != current:
        raise revision.StaleRevision(
            f"{gate}: the revision changed since you viewed it; review it again"
        )
    payload = {
        "gate": gate,
        "changes": changes.model_dump(mode="json", exclude_none=True),
        "diff": revision.diff(chain.chain, revised.chain),
    }
    seen = (row["materialized_chain"], row["run_chain"])

    def apply(c):
        store.revise_chain(c, row["id"], revised.to_json(), payload, seen=seen)
        if changes.slice is not None or changes.unslice is not None:
            # A revision that adds a group, or takes one out, starts it over: the
            # next entry decides again and forks the next generation
            # (`executor.slices`); a group left out leaves nothing unjoined.
            prior = store.group_state(c, row["id"])
            generation = prior.generation if prior is not None else 0
            group = changes.slice.group if changes.slice is not None else changes.unslice
            store.set_group_state(
                c, row["id"], store.GroupState(group=group, generation=generation)
            )

    try:
        await st.db.write(apply)
    except ValueError as exc:
        return f"{gate}: {exc}"
    return None


#: `X-Kraft-Client` values that mean a coding agent, not a person: the MCP server tags itself
#: `mcp`; the `kraft` CLI tags a call from an agent's shell `agent-shell` (client.transport).
ASSISTANT_CLIENTS = ("mcp", "agent-shell")


def _decided_by(request: Request) -> str:
    """Which of three kinds of caller made this gate decision (Kraft-s7c04.43).

    A gate exists to record who decided, and this route recorded everyone as a
    person -- it took `by="human"` from `store.gates`' default, so the MCP
    approve/reject tools an agent calls landed here indistinguishable from a
    human clicking Approve. `analytics.py` branches on `by` to decide whether a
    run boundary was real human oversight, so the error ran in the
    safe-looking direction: an agent clearing its own gate read as supervision.

    Three values, because there are three callers and only one is a person:

    * `agent` -- a Kraft worker. `X-Kraft-Session-Id` comes from
      `KRAFT_SESSION_ID`, set only at `adapters.agent`'s dispatch, so its
      presence means a session Kraft itself launched. Checked first: a worker
      reaching the API through MCP carries both headers, and what it *is*
      outranks how it connected.
    * `assistant` -- a session reaching Kraft through the MCP server
      (`mcp.serve_stdio` tags its own process) or a `kraft` CLI call from a
      coding agent's shell (`client.transport.agent_shell`). Not a worker
      deciding about its own artifact, and not a person either.
    * `human` -- a browser, or `kraft item approve` typed at a person's own
      terminal.

    Deliberately not keyed on the MCP bearer token: `client.transport.http`
    attaches it to every call it makes, CLI included, so it cannot tell an
    agent from a person at all.
    """
    if request.headers.get("x-kraft-session-id"):
        return "agent"
    if request.headers.get("x-kraft-client") in ASSISTANT_CLIENTS:
        return "assistant"
    return "human"


_STOPPED_AFTER_APPROVAL = (
    "the gate was approved, but the work item was stopped while its branch was being "
    "brought up to date, so the chain did not go on"
)


def _before_any_push(nodes, gate: str) -> bool:
    """Whether nothing of the item can have been pushed when `gate` is
    approved: no node up to and including it has a forge task, the only
    tasks that publish the branch (`ci.pipeline` publishes nothing: it only
    waits for a pipeline). A gate after the merge request opened
    (the final review) is not: its branch is somewhere a reviewer reads it."""
    for node in nodes[: executor.gate_node_index(nodes, gate) + 1]:
        if any(
            isinstance(t.task, ForgeTask) and t.task.target is not ForgeAction.CI_PIPELINE
            for t in node.tasks()
        ):
            return False
    return True


async def _refresh_base_at_gate(request, wid: str, row, gate: str) -> bool:
    """Bring the branch up to date with its base, as a resume does, before the
    chain goes on from `gate`: an item that sat there for days would otherwise
    implement and verify against the code it forked from. The approval has
    landed whatever this finds: a base that cannot be refreshed cleanly leaves
    the item on its old one and says so (`worktree_refresh_skipped`), and a
    stop that came meanwhile has already stopped the item, so the walk is not
    started over it. An in-place checkout the rebase could not take, or left
    clashing, stops the item for the person: answers True, and the walk does
    not start."""
    st = request.app.state
    node = row["current_node_id"]
    reason = None
    try:
        new_base = await refresh_base(request, wid, row, gate, stopped=_STOPPED_AFTER_APPROVAL)
    except HTTPException:
        # Stopped (paused, cancelled, a walk already there): not a refusal of
        # the approval, and not ours to continue after.
        raise
    except (inplace.AutostashClash, inplace.CheckoutRefused) as exc:
        await inplace.stop_refused(st.db, wid, node, exc)
        return True
    except RuntimeError as exc:
        new_base, reason = None, str(exc).splitlines()[0] if str(exc) else repr(exc)
    if reason is not None:
        await st.db.write(
            lambda c: events.append(
                c,
                wid,
                ChainEvent.WORKTREE_REFRESH_SKIPPED,
                {"gate": gate, "reason": reason},
                node_id=node,
            )
        )
    elif new_base and new_base != row["base_ref"]:
        worktree = inplace.item_folder(st.run_dirs, row)
        head = git_read(worktree, "rev-parse", inplace.head_ref(row), expected_failure=True)
        await st.db.write(
            lambda c: events.append(
                c,
                wid,
                ChainEvent.WORKTREE_REBASE_VERIFIED,
                {"reported_head": new_base, "worktree_head": head},
                node_id=node,
            )
        )
        await st.db.write(lambda c: store.set_base_ref(c, wid, new_base))
    return False


@api_router.post("/work-items/{wid}/gates/{gate:path}/approve")
async def approve_gate(wid: str, gate: str, request: Request, body: GateApprove | None = None):
    """Approve the gate the item is waiting at so the chain moves on. For the final review,
    pass `head` to approve exactly that revision."""
    when_free.refuse_if_claimed()
    st = request.app.state
    deps.forbid_self_action(st, request, wid, escalation_may=False)
    await deps.refuse_if_taken_over(st, wid)
    row = deps._live_work_item_row(st, wid)
    _gate_or_404(gate_nodes(st, row), gate)
    if held := held_refusal(row):
        raise HTTPException(409, held)
    if board._pending_gate(st, wid) != gate:
        raise HTTPException(409, f"gate {gate!r} is not pending")
    blocking = st.db.read(lambda c: store.open_must_fix(c, wid))
    if blocking:
        raise HTTPException(409, f"must-fix review threads are not resolved: {', '.join(blocking)}")
    # At the final gate the approval names the head the person was shown. What
    # can be known without stopping anything is checked first: a refusal here
    # must not cost an in-flight reviewer.
    head = body.head if body else None
    if refused := head_refusal(st, row, gate, head):
        raise HTTPException(409, refused)
    # A pending gate's status is already needs_human (never active), so the
    # only thing running here can be this gate's own in-flight auto_escalate
    # review -- and a human decision is exactly what outranks a verdict
    # computed against stale state (executor/gates.py's
    # gate_auto_review_discarded branch). Stop it and proceed, the same way
    # pause/skip already stop a live walk before continuing, rather than 409
    # a human out for the review's whole duration.
    #
    # The session kill is not conditional on `task_is_live`: a running
    # session row can outlive the in-process task that spawned it (a server
    # restart leaves the row, not the task), and that agent is still writing
    # in the worktree the approved walk is about to launch into. A no-op
    # returning [] when nothing is running, which is most of the time.
    stopped = await _stop_live_sessions(st, wid, gate=gate)
    if deps.task_is_live(request.app, wid):
        await deps.cancel(request.app, wid, timeout=deps.CANCEL_TIMEOUT)
    # The head this approval lets merge (`kraft.reviewed_head`), None unless
    # `gate` is the final one: read after the stop and pinned as read, so a
    # commit a dying agent lands later is not in the pin and the merge refuses
    # it. An agent stopped here may have committed after the person last
    # looked: one that moved the branch since it started refuses the approval.
    tips = reviewed_head.pin_for(st.db, row, gate, inplace.item_folder(st.run_dirs, row))
    _moved_under_refusal(st, wid, gate, stopped, tips)
    if refused := head_moved_refusal(tips, head):
        raise HTTPException(409, refused)

    try:
        nodes, reason = await apply_approval(
            st, row, gate, viewer=True, seen=body.digest if body else None
        )
    except revision.StaleRevision as exc:
        # Nothing applied and nothing stopped: the gate is still pending, and
        # reading its document again shows what an approval would now write.
        raise HTTPException(409, str(exc)) from exc
    if nodes is None:
        # Kraft-iv4y: a human hitting `approve` again after this exact failure
        # used to get a 200 back with nothing changed -- the same reason
        # logged a second time, no error, no hint that approving was never
        # going to work. The node that produced the bad artifact needs to be
        # redone, not re-approved, so this is a clear stop, not a silent one.
        await st.db.write(
            lambda c: store.mark_needs_human(
                c, wid, row["current_node_id"], reason, kind=StopKind.CONFIG
            )
        )
        raise HTTPException(
            422, f"{reason} -- gate {gate!r} cannot be approved; run `kraft item retry` instead"
        )

    # Bracketed from *before* the claim to the hand-off. `store.approve_gate` is
    # an `UPDATE work_items SET status = 'active'` -- a claim like
    # any other, which `api/deps.py`'s `task_is_live` docstring already names:
    # "calling `store.approve_gate`/`apply_rejection` and only then discovering
    # `spawn` refuses would leave the gate cleared and the item `active` with no
    # walk behind it". The `_gate_node_index` below is a defaultless `next(...)`
    # that raises `StopIteration` for a gate this chain does not have, after the
    # claim -- verbatim the shape `stops.claimed_or_stopped` exists for, and the
    # one `dev/check_claim_handoff.py` could not see until `CLAIMS` stopped
    # being hand-written.
    overtaken = False
    async with stops.claimed_or_stopped(
        st.db,
        wid,
        row["current_node_id"],
        reason="gate approval cleared the gate but could not start a walk",
        # A refused approval claimed nothing: the retry that closed the gate owns the item.
        handed_off=lambda: overtaken or deps.task_is_live(request.app, wid),
    ):

        def approve(c):
            # Again, in the write: a retry that claimed the item since the
            # door's check closed the gate, and the approval would land over its re-run.
            if store.gate_waiting(c, wid) != gate:
                return None
            return store.approve_gate(c, wid, gate, by=_decided_by(request), tips=tips)

        approval = await st.db.write(approve)
        if approval is None:
            overtaken = True
            raise HTTPException(409, f"gate {gate!r} is not pending")
        if isinstance(approval, str):
            # Approved, and queued to go on once the checkout frees.
            return held_answer(st, wid, approval)
        start = board._gate_node_index(nodes, gate) + 1
        if (
            _before_any_push(nodes, gate)
            and inplace.item_folder(st.run_dirs, row).is_dir()
            and await _refresh_base_at_gate(request, wid, row, gate)
        ):
            return deps.work_item_answer(st, wid)
        try:
            deps.spawn(
                request.app,
                wid,
                deps.guard(
                    st.db,
                    wid,
                    executor.run(
                        st.db,
                        st.run_dirs,
                        work_item_id=wid,
                        bd_cwd=deps.bd_cwd(),
                        start_index=start,
                        policy=st.policy,
                        launch=deps.launch(st, row["repo"]),
                        on_approve=deps._on_approve(st),
                    ),
                ),
            )
        except deps.AlreadyRunning:
            raise HTTPException(409, "a walk is already running for this work item") from None
        return deps.work_item_answer(st, wid)


def held_answer(st, wid: str, holder: str) -> dict:
    """The item, as a gate decision queued for its checkout leaves it."""
    return deps.work_item_answer(st, wid) | st.db.read(lambda c: store.checkout_reason(c, holder))


# Backward motion: 02 §7.2. Every gate on this path: Kraft-ko7j.
@api_router.post("/work-items/{wid}/gates/{gate:path}/reject")
async def reject_gate(wid: str, gate: str, body: GateReject, request: Request):
    """Reject a gate and put the chain back to work.

    Every gate takes this one path now. `human_review_approval` used to be
    terminal: the note landed in an event nothing read, no node was re-run, and
    the only exits left were approving the thing just rejected or abandoning
    the item. The single thing that may park an item at a rejected
    gate is the reject loop's own cap.
    """
    when_free.refuse_if_claimed()
    st = request.app.state
    deps.forbid_self_action(st, request, wid, escalation_may=False)
    await deps.refuse_if_taken_over(st, wid)
    row = deps._live_work_item_row(st, wid)
    nodes = gate_nodes(st, row)
    _gate_or_404(nodes, gate)
    if held := held_refusal(row):
        raise HTTPException(409, held)
    if board._pending_gate(st, wid) != gate:
        raise HTTPException(409, f"gate {gate!r} is not pending")
    if st.invalid_policy:
        # Same posture as intake (§9): a re-run we cannot bound is not started.
        # Before the kill below, not after: this bail-out changes nothing,
        # so it must not be reached having already paused the item and killed
        # its review agent.
        raise HTTPException(
            503, f"policy config invalid, refusing work: {'; '.join(st.invalid_policy)}"
        )
    try:
        executor.reject_target(nodes, executor.gate_node_index(nodes, gate), body.node)
    except ValueError as exc:
        # Same posture as invalid_policy above: a bad target changes nothing,
        # so it must not be reached having already paused the item and killed
        # its review agent.
        raise HTTPException(400, str(exc)) from exc

    # Same reasoning, and same ordering, as approve_gate above: the review
    # this decision outranks is stopped instead of locking the human out for
    # its duration, and both refusals above run before any of it.
    await _stop_live_sessions(st, wid, gate=gate)
    if deps.task_is_live(request.app, wid):
        await deps.cancel(request.app, wid, timeout=deps.CANCEL_TIMEOUT)

    # Bracketed from *before* the claim to the hand-off, the same way the approve
    # door above is. `apply_rejection` performs an `UPDATE work_items SET status
    # = 'active'` when the reject loop still has attempts left (`store.reject_gate`
    # with `reopen=True`) -- a claim like any other, and the other half of the
    # pairing `api/deps.py`'s `task_is_live` docstring has been naming all along:
    # "calling `store.approve_gate`/`apply_rejection` and only then discovering
    # `spawn` refuses would leave the gate cleared and the item `active` with no
    # walk behind it". The approve half was bracketed a round before this one; the
    # f-string SQL in `store.reject_gate` is why `dev/check_claim_handoff.py`
    # could not see this half until its derivation learned to read a `JoinedStr`.
    overtaken = False
    async with stops.claimed_or_stopped(
        st.db,
        wid,
        row["current_node_id"],
        reason="gate rejection reopened the gate but could not start a walk",
        # A refused rejection claimed nothing: the retry that closed the gate owns the item.
        handed_off=lambda: overtaken or deps.task_is_live(request.app, wid),
    ):
        try:
            target = await executor.apply_rejection(
                st.db,
                st.policy,
                work_item_id=wid,
                nodes=nodes,
                gate=gate,
                note=body.note,
                node=body.node,
                by=_decided_by(request),
                # A person only ever rejects; `fixed` is a gate-reviewer verdict and
                # has no door here (Kraft-s7c04.16).
                verdict="reject",
                # Again, in the write: see approve_gate's.
                while_pending=True,
            )
        except executor.GateNotPending:
            overtaken = True
            raise HTTPException(409, f"gate {gate!r} is not pending") from None
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if target is None:
            # A spent reject loop goes to a human, not an agent (Ruling 176).
            return deps.work_item_answer(st, wid)
        if isinstance(target, str):
            return held_answer(st, wid, target)  # rejected, queued for the checkout

        try:
            deps.spawn(
                request.app,
                wid,
                deps.guard(
                    st.db,
                    wid,
                    executor.run(
                        st.db,
                        st.run_dirs,
                        work_item_id=wid,
                        bd_cwd=deps.bd_cwd(),
                        start_index=target,
                        policy=st.policy,
                        steer=body.note,
                        launch=deps.launch(st, row["repo"]),
                        on_approve=deps._on_approve(st),
                    ),
                ),
            )
        except deps.AlreadyRunning:
            raise HTTPException(409, "a walk is already running for this work item") from None
        return deps.work_item_answer(st, wid)
