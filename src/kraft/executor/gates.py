from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from kraft import builtins as _builtins
from kraft import (
    escalate,
    events,
    gate_review,
    inplace,
    item_paths,
    node_runs,
    reviewed_head,
    store,
)
from kraft import policy as _policy
from kraft import slices as _slices
from kraft.executor import stops
from kraft.executor.context import LaunchContext, OnApprove
from kraft.store import _now as _now
from kraft.templates import revision
from kraft.templates.models import ExecNode, GateNode, GroupNode, ResolvedNode
from kraft.vocab import (
    GATE_CLOSED,
    RUN_BOUNDARY,
    ChainEvent,
    EscalationEvent,
    GateEvent,
    StopKind,
    ThreadLabel,
    Verb,
    WorkItemEvent,
    WorkItemStatus,
    admitting,
)
from kraft.worker.worktree_read import read_worktree_file

logger = logging.getLogger(__name__)


def pending_gate(db, work_item_id: str, evts: list | None = None) -> str | None:
    """The gate name this item is currently stopped on, or None (Kraft-zr3s).

    Moved out of `kraft.api` unchanged, so both a human's approve/reject door and
    an agent's gate review read the same reverse scan of the same event
    types -- a second reader of one timeline is how two readers start
    disagreeing. `evts`, when given, is a timeline the caller already fetched
    (`gates.auto_escalate_stuck`'s single read) -- every other call site
    still passes nothing and gets a fresh read, unchanged.

    `node_skipped` closes a pending gate the same way `gate_approved`/
    `gate_rejected` do: `store.skip_node` (a `kraft item skip`) advances the
    item past the gate's node without ever writing one of those two events,
    so without this a gate bypassed by skip reads as pending forever --
    the delay poller (`auto_escalate_delay.tick`) would then auto-review a
    dead gate and rewind the chain back to it (code review finding).

    An ending (`work_item_completed`, `work_item_abandoned`) closes it too: a
    cancelled or hand-completed item has no gate left to answer (Kraft-dncfg).
    """
    if evts is None:
        return db.read(lambda c: store.gate_waiting(c, work_item_id))
    for e in reversed(evts):
        if e["type"] in GATE_CLOSED or e["type"] == GateEvent.REQUESTED:
            return e["payload"]["gate"] if e["type"] == GateEvent.REQUESTED else None
    return None


#: The one definition lives in the store, which both of its sites can import.
reject_loop_key = store.reject_loop_key


def gate_node_index(nodes: Sequence[ResolvedNode], gate: str) -> int:
    """Where `gate` sits in the chain's ordered nodes.

    A V1 gate *is* a node (`gate-is-an-ordered-node`), so its identity is that
    node's id and there is nothing to search a task list for. Raises
    `StopIteration` for a gate this chain does not have, exactly as the
    `gate_after` scan it replaces did.
    """
    return next(i for i, n in enumerate(nodes) if isinstance(n.node, GateNode) and n.id == gate)


def gate_artifact(run_dirs, row, gate: str | None) -> str | None:
    """The document the pending gate is a decision *about*, or None.

    The gate's own `artifact` field names the kind
    (`gate-owns-gate-behaviour`), and the kind plus the work item id is the
    document (`item_paths.document`): `items/<id>/docs/<kind>.md`, relative to
    the run folder, or for an item that ran before the upgrade
    `.engineering/<kind>s/<id>.md`, relative to its worktree. The name says
    which (`item_paths.locate`). It is not stored and nothing goes stale
    when a re-run revises the same file.

    Replaces a scan of the *preceding* node's hook bindings for an `artifact:`
    key -- a gate that had to be told what it was about by the node in front of
    it, which is exactly the positional inference V1 deletes.

    None when there is no pending gate, when the gate declares no `artifact`, or
    when the file is not on disk -- the last case is an agent that reported done
    without honouring the contract, and the gate is still answerable, just
    without a document to read.
    """
    if not gate:
        return None
    chain = store.materialized_chain_of(row)
    if chain is None:
        return None
    node = next(
        (n for n in chain.chain.nodes if isinstance(n.node, GateNode) and n.id == gate), None
    )
    if node is None or node.node.artifact is None:
        return None
    return item_paths.document(run_dirs, row["id"], node.node.artifact)


def preceding_exec_node(nodes: Sequence[ResolvedNode], gate_index: int) -> int | None:
    """The index of the last execution node before `gate_index`, or None.

    What a rejection re-enters at when nothing named a target: the node that
    produced what the gate is about, so the smallest amount of work is redone
    and the repair is *measured* rather than trusted (Kraft-rv6i). The gate node
    itself is no longer a usable answer -- a V1 gate has no execution shape at
    all, so re-entering there dispatches nothing and immediately re-requests the
    same gate, a ping-pong bounded only by the reject loop's cap (Ruling 54).
    """
    return next(
        (
            i
            for i in range(gate_index - 1, -1, -1)
            if isinstance(nodes[i].node, ExecNode | GroupNode)
        ),
        None,
    )


def reject_target(nodes: Sequence[ResolvedNode], gate_index: int, requested: str | None) -> int:
    """The index a rejection re-enters the chain at (Kraft-ko7j).

    `requested`, else the gate node's `reject_to`, else `preceding_exec_node`,
    else the gate node itself (a gate with nothing before it: there is no work
    to redo, so the gate simply re-opens carrying the note).

    `Chain`'s validator already guarantees an authored `reject_to` names an
    *earlier execution node*, so the only `reject_to` that can miss is one whose
    target `trim_for_attachments` dropped -- and that one is nulled at trim
    time, so it arrives here as no target at all rather than as a dangling name.

    `requested` is the `node` field of an HTTP request body and is validated by
    nothing, so it keeps its own bounds check and its own `ValueError`: a human
    rejecting *forward* past the gate would otherwise skip every node in between.
    """
    gate = nodes[gate_index]
    name = requested or (gate.node.reject_to if isinstance(gate.node, GateNode) else None)
    if not name:
        fallback = preceding_exec_node(nodes, gate_index)
        return gate_index if fallback is None else fallback
    index = next((i for i, n in enumerate(nodes) if n.id == name), None)
    if index is None or index >= gate_index:
        raise ValueError(f"cannot reject to {name!r}: not a node of this chain before {gate.id!r}")
    return index


class GateNotPending(Exception):
    """A rejection found its gate closed by the time it came to write."""


async def apply_rejection(
    db,
    policy,
    *,
    work_item_id: str,
    nodes: Sequence[ResolvedNode],
    gate: str,
    note: str,
    node: str | None = None,
    by: str = "human",
    verdict: str | None = None,
    while_pending: bool = False,
) -> int | str | None:
    """Record a gate rejection and return the node index the chain re-enters at,
    or None when the reject loop's cap breached and the item is now parked, or
    the id of the in-place item using its checkout, when the re-run is queued
    behind it (`store.reject_gate`).

    One function, two callers: the `POST .../reject` endpoint (a human) and
    `review_gates` (an agent's verdict). They must not drift -- an agent
    rejection that counted differently, or landed somewhere else, from a human
    one is the single difference between them that must never exist.

    `reject_target` runs before any write, so a bad target leaves the gate
    pending and the events table untouched -- the property `kraft.api` held when
    this logic lived there.

    The count, the rejection and a cap's stop are one write. `while_pending`
    (the person's door) re-checks in it that `gate` still waits, and raises
    `GateNotPending`, writing nothing, when a retry that claimed the item since
    the door's check closed it: the rejection would land over the retry's
    re-run and count against its cap.
    """
    gate_index = gate_node_index(nodes, gate)
    target = reject_target(nodes, gate_index, node)
    key = reject_loop_key(gate)
    cap = _policy.resolve_cap(policy, key)
    target_id = nodes[target].id
    # The fix loops the re-run measures again start over, in the write that
    # records the rejection (`store.reject_gate`).
    span = [
        n.id for n in nodes[target:gate_index] if isinstance(n.node, ExecNode) and n.node.fix_loop
    ]

    def counted(c):
        if while_pending and store.gate_waiting(c, work_item_id) != gate:
            raise GateNotPending(gate)
        count, started_at, capped = store.bump_counter(c, work_item_id, key, cap)
        ok = _policy.check(count=count, started_at=started_at, cap=capped, now=_now()) == "ok"
        return count, capped, ok

    def settled(c, count, capped, replan, holder):
        if replan:
            return holder or target
        store.mark_needs_human(
            c,
            work_item_id,
            nodes[gate_index].id,
            f"{key} exhausted after {count - 1} rejection(s)",
            {"cycles": count - 1, "attempts": capped.attempts},
            kind=StopKind.CAP,
        )
        return None

    # One write, `counted` first (arguments run left to right). The claim stays
    # in this body rather than a nested def, so `dev/check_claim_handoff.py`
    # reads it as delegated to the callers' brackets.
    return await db.write(
        lambda c: settled(
            c,
            *(n := counted(c)),
            store.reject_gate(
                c,
                work_item_id,
                gate,
                note,
                reopen=n[2],
                node=target_id,
                by=by,
                verdict=verdict,
                rerun=span,
            ),
        )
    )


async def bounce_on_feedback(
    db, work_item_id: str, nodes: Sequence[ResolvedNode], index: int, policy: _policy.Policy | None
) -> tuple[int, str] | None:
    """A gate that already carries a person's unanswered must-fix does not
    open (review threads anywhere §1): reject it as the reject path does, on
    their behalf (`by="kraft"`), and re-enter at its own reject target.
    `None` when `index` is not a gate, is already cleared, carries no
    unanswered must-fix, or one more bounce would breach the gate's own
    reject-loop cap -- the gate opens for a person instead of bouncing
    forever, exactly like a human's or an agent's own exhausted rejection.

    `policy=None` (a caller with nothing to bound the bounce against, or to
    hand `apply_rejection`) is also a `None` here rather than a crash inside
    `_policy.resolve_cap`: the gate opens for a person, the same fallback the
    rest of this module takes when policy failed to load.
    """
    node = nodes[index]
    if not isinstance(node.node, GateNode) or gate_cleared(db, work_item_id, nodes, index):
        return None
    threads = db.read(lambda c: store.unanswered(c, work_item_id))
    if not any(t["label"] == ThreadLabel.MUST_FIX for t in threads):
        return None
    if policy is None:
        return None
    key = reject_loop_key(node.id)
    row = db.read(lambda c: store.read_counter(c, work_item_id, key))
    # The cap check must agree with `apply_rejection`'s own enforcement, which
    # goes through `bump_counter` and checks against the row's snapshotted cap,
    # not a fresh `resolve_cap` -- a policy.yaml edited and reloaded between
    # bounces must not disagree with what the counter row already committed to
    # (store.bump_counter's docstring; mirrors apply_rejection at line ~174-177).
    cap = (
        _policy.Cap(row["cap_attempts"], row["cap_wall_s"])
        if row
        else _policy.resolve_cap(policy, key)
    )
    if (row["count"] if row else 0) + 1 > cap.attempts:
        return None
    note = store.render_note(threads, None)
    # `apply_rejection` reopens the item (`store.reject_gate(reopen=True)`), a
    # claim `dev/check_claim_handoff.py` requires bracketed at this call site
    # (it delegates the bracket to its callers). `handed_off=lambda: True`
    # because the caller here is `walk.run_once`'s own loop, not a route: this
    # coroutine *is* the walk, already running under `deps.guard` from the
    # door that spawned it, and it keeps running (the loop re-enters at the
    # returned target) rather than returning -- there is no window where the
    # item reads active with nothing behind it, unlike a route's claim-then-
    # spawn.
    async with stops.claimed_or_stopped(
        db,
        work_item_id,
        node.id,
        reason="a gate's feedback bounce reopened the item but could not re-enter the walk",
        handed_off=lambda: True,
    ):
        target = await apply_rejection(
            db,
            policy,
            work_item_id=work_item_id,
            nodes=nodes,
            gate=node.id,
            note=note,
            by="kraft",
            verdict="review_threads",
        )
    return None if target is None else (target, note)


def gate_cleared(db, work_item_id: str, nodes: Sequence[ResolvedNode], index: int) -> bool:
    """Whether the gate at `nodes[index]` is already cleared, so a walk passes
    over it: its approval stands (`store.approval_stands`), read for that gate
    alone and against the chain's order up to it.

    `gate_reopened` (a retry's fork, or a base-change restart after a resolved
    conflict) is the newest word on a gate it names, so the rerun requests it
    again; so is a later rejection or rewind that sent the chain back at or
    before it."""
    gate = nodes[index].id
    upstream = {n.id for n in nodes[: index + 1]}
    return db.read(lambda c: store.approval_stands(c, work_item_id, gate, upstream))


async def maybe_gate(
    db,
    work_item_id: str,
    nodes: Sequence[ResolvedNode],
    index: int,
    run_dirs=None,
    policy: _policy.Policy | None = None,
) -> bool:
    """Whether the walk stops here because `nodes[index]` is an unanswered gate
    (`gate-node-opens-and-halts-execution`).

    True opens the gate and stops the caller. False means walk on, which covers
    both an execution node and a gate this item has *already* cleared -- a
    resumed or re-entered walk passes over an approved gate rather than
    re-requesting one a human has answered.

    `enter_node` before the request: a gate node is where the item now is, so
    `current_node_id` has to say so for resume and for the approve door to find
    it.

    A gate about a `chain_revision` that proposes no change passes without
    asking anyone (Kraft-oydes): Kraft approves it, with the proposal's
    rationale on a `chain_revision_unchanged` event.
    """
    node = nodes[index]
    if not isinstance(node.node, GateNode):
        return False
    if gate_cleared(db, work_item_id, nodes, index):
        return False
    await db.write(lambda c: store.enter_node(c, work_item_id, node.id))
    if node.node.artifact == revision.CHAIN_REVISION and run_dirs is not None:
        rel = item_paths.document(run_dirs, work_item_id, revision.CHAIN_REVISION)
        why = None
        if rel is not None:
            row = db.read(
                lambda c: c.execute(
                    "SELECT * FROM work_items WHERE id = ?", (work_item_id,)
                ).fetchone()
            )
            chain = store.materialized_chain_of(row)
            max_slices = policy.max_slices if policy is not None else 6
            why = revision.unchanged(
                *item_paths.locate(run_dirs, work_item_id, rel),
                chain=chain,
                slicing=_slices.slicing_input(run_dirs, row, max_slices),
                at=node.id,
            )
        if why is not None:
            await db.write(lambda c: store.pass_unchanged_revision(c, work_item_id, node.id, why))
            return False
    folder = None
    if run_dirs:
        row = db.read(
            lambda c: c.execute("SELECT * FROM work_items WHERE id = ?", (work_item_id,)).fetchone()
        )
        folder = inplace.item_folder(run_dirs, row) if row else run_dirs.worktrees / work_item_id
    unflagged = flag_resolved_conflicts(db, run_dirs, work_item_id, node) if run_dirs else []
    await node_runs.gate_requested(
        db, folder, work_item_id, node.id, run_dirs=run_dirs, unflagged_conflicts=unflagged
    )
    return True


#: What brackets the section Kraft writes at the top of the final review's
#: document, so the next request replaces it rather than adding another.
_RESOLVED_OPEN = "<!-- kraft:resolved-conflicts -->"
_RESOLVED_CLOSE = "<!-- /kraft:resolved-conflicts -->"
_RESOLVED_SECTION = re.compile(
    re.escape(_RESOLVED_OPEN) + r".*?" + re.escape(_RESOLVED_CLOSE) + r"\n*", re.S
)


def unapproved_resolutions(evts: list, gate: str) -> list[dict]:
    """Every `rebase_conflict_resolved` since a person last approved the final
    review `gate`, oldest first: code an agent changed that no person has
    approved as part of the whole. An earlier gate's approval does not end
    it: a spec or plan gate shows no code, and a gate a resolution reopened
    shows the diff without saying which part an agent resolved. Neither does
    an agent's or an assistant's approval."""
    found = []
    for e in reversed(evts):
        p = e["payload"]
        if e["type"] == GateEvent.APPROVED and p.get("gate") == gate and p.get("by") == "human":
            break
        if e["type"] == ChainEvent.REBASE_CONFLICT_RESOLVED:
            found.append(p)
    return found[::-1]


def flag_resolved_conflicts(db, run_dirs, work_item_id: str, node: ResolvedNode) -> list[str]:
    """When `node` is the final review, put a section naming every rebase
    conflict an agent resolved since a person last approved it at the top of
    its document (Kraft-1l7se). A node that reruns only itself after one
    leaves the gates before it approved over code they never saw, so this
    review is where a person must look at it. Replaces the one an earlier
    request wrote, and removes it when there is none left to name.

    Returns the nodes of the resolutions it could not name there: the gate
    has no document, or it is a worker's, or the write failed. The gate's
    request records them, and the item's concerns say so (Kraft-ikp81)."""
    if not node.node.chain_finalized:
        return []
    evts = db.read(lambda c: events.read_after(c, 0, work_item_id))
    resolved = unapproved_resolutions(evts, node.id)
    unflagged = list(dict.fromkeys(str(r.get("node_id")) for r in resolved))
    kind = node.node.artifact
    name = item_paths.document(run_dirs, work_item_id, kind) if kind else None
    text = item_paths.read_document(run_dirs, work_item_id, name) if name else None
    if name is None or text is None:
        return unflagged
    body = _RESOLVED_SECTION.sub("", text)
    if resolved:
        lines = [
            _RESOLVED_OPEN,
            "> **Kraft:** an agent resolved a rebase conflict on this branch, and no person "
            "has approved this review since. Look at what it changed:",
            ">",
        ]
        for r in resolved:
            by = "the library's resolver a retry lent it" if r.get("lent") else "its `on_conflict`"
            files = ", ".join(f"`{f}`" for f in r.get("files") or [])
            where = (
                f"files changed both on the base and on this branch: {files}"
                if files
                else "no file both sides changed could be read"
            )
            member = f" in workspace member `{r['member']}`" if r.get("member") else ""
            lines.append(f"> - node `{r.get('node_id')}`, by {by}{member}; {where}")
        body = "\n".join([*lines, _RESOLVED_CLOSE, "", ""]) + body
    if body != text and not item_paths.replace_document(run_dirs, work_item_id, name, body):
        logger.warning("could not flag resolved conflicts in %s for %s", name, work_item_id)
        return unflagged
    return []


#: `kraft.api.routes.artifacts.DIFF_MAX_BYTES`'s twin: the executor layer has
#: no reason to import the API layer just to share one number.
_ARTIFACT_MAX_BYTES = 1_000_000


def _chain_revision_seen(
    run_dirs, row, gate: str, node: ResolvedNode, launch: LaunchContext | None
) -> str | None:
    """The digest of what `gate`'s chain-revision artifact resolves to right
    now, captured immediately before its reviewer is dispatched (Kraft-rndd1):
    the earliest point this module can call "what the agent read", so its own
    approval can be checked against it later, the same way a person's is
    checked against what `GET .../artifact` rendered for them.

    `None` for anything but a chain-revision gate (nothing to bind), when
    `launch` carries no live template library to resolve it with (a launch
    built with no `st.library` in hand, or one that predates this field --
    `apply_approval`'s existing fallback to `store.shown_revision` still
    applies, unchanged), or when there is nothing on disk to read yet.
    """
    if node.node.artifact != revision.CHAIN_REVISION:
        return None
    if launch is None or launch.chain_revision_digest is None:
        return None
    rel = gate_artifact(run_dirs, row, gate)
    if rel is None:
        return None
    chain = store.materialized_chain_of(row)
    if chain is None:
        return None
    result, _reason = read_worktree_file(
        *item_paths.locate(run_dirs, row["id"], rel), _ARTIFACT_MAX_BYTES
    )
    if result is None:
        return None
    return launch.chain_revision_digest(
        chain, gate, result.text, slicing=_slices.slicing_input(run_dirs, row, launch.max_slices)
    )


async def review_gates(
    status: str,
    db,
    run_dirs,
    *,
    work_item_id: str,
    policy: _policy.Policy | None = None,
    launch: LaunchContext | None = None,
    bd_cwd: str | None = None,
    on_approve: OnApprove | None = None,
) -> str:
    """Let an agent decide the gates a chain author and a human both marked
    reviewable, re-entering the walk with whatever it decides (Kraft-zr3s).

    A loop rather than a recursion, and sequential rather than `_spawn`ed: a
    second concurrent `run` for one work item is the failure this feature most
    has to avoid. Every turn either terminates -- `undecided`, an unarmed gate,
    an exhausted budget, a breached cap -- or re-enters `kraft.executor.walk.run_once`
    having bumped `<gate>_reject_loop`, so the loop is bounded by policy rather
    than by how agreeable the reviewer is.
    """
    from kraft import takeover
    from kraft.executor import walk

    # A person has the item's session open: a reviewer's `fixed` verdict would
    # commit into the worktree beside them.
    if await takeover.held(db, run_dirs, work_item_id) is not None:
        return status
    while status == "awaiting_gate":
        evts = db.read(lambda c: events.read_after(c, 0, work_item_id))
        gate = pending_gate(db, work_item_id, evts=evts)
        row = db.read(
            lambda c: c.execute("SELECT * FROM work_items WHERE id = ?", (work_item_id,)).fetchone()
        )
        if gate is None or not row["auto_gate"]:
            return status
        if row["stop_kind"] == StopKind.CHECKOUT or row["status"] == WorkItemStatus.QUEUED:
            # A checkout stop left it to the person: a reviewer would take the
            # checkout straight back from them. Or its reply waits for the
            # checkout (`follow_up`), and the review runs after it.
            return row["status"]
        # The item's own chain, node overrides folded in (UI v2 · 04 point 1):
        # an `auto_escalate` override must suppress review here the same way it
        # does the Config tab's read, not just the gate's own declaration.
        nodes = store.effective_nodes(walk.chain_of(row), store.node_overrides_of(row))
        gate_index = gate_node_index(nodes, gate)
        node = nodes[gate_index]
        # Armed, past its delay-before-fire, and not already reviewed this
        # round (Kraft-vyk8) -- see `auto_check_due`. At the default delay of
        # 0 the elapsed half is always true, so this stays a no-op for
        # anyone who hasn't opted in.
        if not auto_check_due(row, gate, evts, policy):
            return status
        budget = store.effective_budget(row, policy.budget if policy else _policy.NO_BUDGET)

        # Checked before the dispatch, not after: same posture as every other
        # agent launch (`kraft.executor.walk.walk_node`'s BUDGET rung), the
        # reviewer's own `token_budget` included. Logged rather than silent --
        # a gate that quietly stopped being reviewed looks like a broken
        # feature.
        reviewer = node.auto_review.path if node.auto_review is not None else None
        if stops.budget_breach(db, work_item_id, budget, row=row, path=reviewer) is not None:
            await db.write(
                lambda c, gate=gate: events.append(
                    c,
                    work_item_id,
                    GateEvent.AUTO_REVIEW_SKIPPED,
                    {"gate": gate, "reason": "budget"},
                    node_id=gate,
                )
            )
            return status

        # Captured now, right before the reviewer is dispatched -- the
        # earliest this module can call "what it read" (Kraft-rndd1). An
        # artifact edited, or shown to a person, between this line and the
        # approval below is exactly the race `seen` exists to catch.
        seen = _chain_revision_seen(run_dirs, row, gate, node, launch)
        # The head the reviewer reads, for the final gate (`kraft.reviewed_head`):
        # what its approval pins, never a head that moved while it worked. It
        # may commit, so a tip read after its verdict could be its own work.
        # Recorded on its session too: a person's approval that stops it
        # checks it moved nothing (`reviewed_head.moved_under`).
        folder = inplace.item_folder(run_dirs, row)
        read_tips = reviewed_head.pin_for(db, row, gate, folder)
        try:
            verdict, note = await gate_review.review(
                db,
                run_dirs,
                work_item_id=work_item_id,
                gate=gate,
                node=node,
                launch=launch,
                tips=read_tips,
            )
        except store.CheckoutBusy as exc:
            # Started nothing, so no attempt: it waits for the checkout.
            await db.write(lambda c, h=exc.holder: store.queue_follow_up(c, work_item_id, h))
            return status_of(db, work_item_id)
        except inplace.CheckoutRefused as exc:
            # Closes the attempt its `_started` opened: the gate is the person's.
            await db.write(
                lambda c, gate=gate, note=str(exc): events.append(
                    c,
                    work_item_id,
                    GateEvent.AUTO_REVIEW_SKIPPED,
                    {"gate": gate, "reason": "checkout", "note": note},
                    node_id=gate,
                )
            )
            return status

        # The agent may have worked for minutes. A decision a person made in the
        # meantime outranks a verdict computed against the state before it.
        # Nor does a verdict outrank the reviewer's own after-check stopping it.
        checkout = inplace.stopped(db, work_item_id)
        if checkout or pending_gate(db, work_item_id) != gate:
            why = "checkout stop" if checkout else "gate no longer pending"
            await db.write(
                lambda c, gate=gate, verdict=verdict, why=why: events.append(
                    c,
                    work_item_id,
                    GateEvent.AUTO_REVIEW_DISCARDED,
                    {"gate": gate, "verdict": verdict, "reason": why},
                    node_id=gate,
                )
            )
            return status_of(db, work_item_id)

        # A checks-first reviewer never clears its gate, whatever `review()`
        # returned: an allowlist here, not trust in the mapping there.
        if gate_review.checks_first(node):
            if verdict == "approve":
                verdict = "pass"
            elif verdict not in ("reject", "pass", "undecided"):
                verdict = "undecided"

        # Why the review left the gate to a person (a refused launch, a spent
        # cap, the agent's own concerns, an open must-fix), for the event below.
        # Never an approval's own note.
        why = note if verdict == "undecided" and note.strip() else None
        if verdict == "approve" and db.read(lambda c: store.open_must_fix(c, work_item_id)):
            # A person's must-fix outranks an agent's approval (review flow §3).
            verdict = "undecided"
            why = "a must-fix thread is open: a person decides"
        if (
            verdict == "approve"
            and read_tips is not None
            and not reviewed_head.unchanged(read_tips, reviewed_head.pin_for(db, row, gate, folder))
        ):
            # Its own commit, or anyone's: an approval must not pin code the
            # review did not read, and no agent approves its own edit.
            verdict = "undecided"
            why = "the branch moved while the agent reviewed the final gate: a person looks again"
        elif (
            verdict == "approve"
            and read_tips is not None
            and (behind := reviewed_head.unpushed(read_tips, store.branch_for(row)))
        ):
            # A head the merge request and its CI never saw, which a person may
            # not approve either (Kraft-i1qvf).
            verdict = "undecided"
            why = (
                f"Kraft last pushed {behind['pushed'][:12]}, not the head the agent "
                "reviewed: the merge request and its CI never saw it, so a person decides"
            )

        if verdict == "undecided":
            # Marks this `gate_requested` as reviewed so `_gate_already_reviewed`
            # stops the poller from spawning another session against it next
            # tick -- see the comment at that guard's call site.
            await db.write(
                lambda c, gate=gate, why=why: events.append(
                    c,
                    work_item_id,
                    GateEvent.AUTO_REVIEW_SKIPPED,
                    {"gate": gate, "reason": "undecided", **({"note": why} if why else {})},
                    node_id=gate,
                )
            )
            return status
        if verdict == "pass":
            # Ready for the person: the gate stays theirs, and this round's
            # review is over (`_passed_this_round`).
            await db.write(
                lambda c, gate=gate, note=note: events.append(
                    c,
                    work_item_id,
                    GateEvent.AUTO_REVIEW_SKIPPED,
                    {"gate": gate, "reason": "passed", **({"note": note} if note.strip() else {})},
                    node_id=gate,
                )
            )
            return status
        # Bracketed from *before* the claim to the hand-off, for the same reason
        # `apply_approval`'s route door is: `store.approve_gate` below is an
        # unconditional `UPDATE work_items SET status = 'active'`, and
        # `gate_node_index(approved, gate) + 1` is a defaultless `next(...)` that
        # raises `StopIteration` for a gate this chain does not have -- after the
        # claim. `dev/check_claim_handoff.py` cannot see that exit (it is a
        # propagating exception, not a `return`/`raise` statement), which is
        # exactly why the fix is a bracket over the region rather than a stop per
        # exit the checker happens to list.
        async with stops.claimed_or_stopped(
            db,
            work_item_id,
            row["current_node_id"],
            reason="gate review cleared or rejected the gate but could not start a walk",
        ):
            if verdict == "approve":
                # An approval is not just a status change: `chain_finalized` splices
                # the reviewed nodes in, and every artifact-carrying gate indexes its
                # document, which nothing else durably keeps.
                # `kraft.api.routes.gates.apply_approval` is that work, reached
                # through `on_approve` because it needs the
                # indexer this layer has no handle on. Without the callback the
                # effects cannot run, so the gate is left for a person rather than
                # cleared with half of them (Kraft-zr3s).
                if on_approve is None:
                    return status
                try:
                    approved, reason = await on_approve(row, gate, seen=seen)
                except revision.StaleRevision as exc:
                    # The same refusal a person's stale approval gets
                    # (`kraft.api.routes.gates.approve_gate`'s 409), applied
                    # the same way an ordinary refused approval already is
                    # here: the gate is left for a person, not retried.
                    approved, reason = None, str(exc)
                if approved is None:
                    await db.write(
                        lambda c, reason=reason, node=row["current_node_id"]: (
                            store.mark_needs_human(
                                c, work_item_id, node, reason, kind=StopKind.CONFIG
                            )
                        )
                    )
                    return "needs_human"
                # What a final gate's approval lets merge (`kraft.reviewed_head`).
                # The tips it read, unmoved since (above).
                approval = await db.write(
                    lambda c, gate=gate, tips=read_tips: store.approve_gate(
                        c, work_item_id, gate, by="agent", tips=tips
                    )
                )
                if isinstance(approval, str):
                    return status_of(db, work_item_id)  # approved, queued for the checkout
                start, steer = gate_node_index(approved, gate) + 1, None
            else:
                # `fixed` is a rejection that repaired something on its way out, so
                # the repair is measured rather than trusted -- the Kraft-rv6i rule,
                # applied at a gate. It re-enters at the **execution node before the
                # gate**, not at the gate itself: a V1 gate has no execution shape,
                # so "re-enter at the gate" would dispatch nothing and re-request
                # the same gate (Ruling 54). `None` when the gate is first in the
                # chain -- there is nothing to re-measure, and `reject_target`'s own
                # fallback lands back on the gate. `reject` takes the chain's own
                # `reject_to`. Both count against the same cap.
                repaired = preceding_exec_node(nodes, gate_index)
                target = await apply_rejection(
                    db,
                    policy,
                    work_item_id=work_item_id,
                    nodes=nodes,
                    gate=gate,
                    note=note,
                    node=nodes[repaired].id
                    if verdict == "fixed" and repaired is not None
                    else None,
                    by="agent",
                    verdict=verdict,
                )
                if target is None:
                    return "needs_human"
                if isinstance(target, str):
                    return status_of(db, work_item_id)  # rejected, queued for the checkout
                start, steer = target, note

            status = await walk.run_once(
                db,
                run_dirs,
                work_item_id=work_item_id,
                policy=policy,
                launch=launch,
                bd_cwd=bd_cwd,
                start_index=start,
                steer=steer,
                # An agent's verdict is not a human's steer (Kraft-s7c04.6). Without
                # this the re-run's prompt led with "A human has steered this run"
                # over a note an agent wrote -- and on a `fixed` verdict, over
                # commits the agent had just made -- which is how a review brief
                # came to tell the human they had fixed it themselves. `steer` is
                # None on the approve path, where `source` is never read.
                steer_source="gate_review",
            )
    return status


async def reply_at_gate(db, run_dirs, *, work_item_id: str, gate: str, nodes, launch) -> None:
    """The reply agent for every thread left unanswered at `gate`, which the
    walk opening the gate runs (`walk.run_once`), and its queued replay
    (`follow_up`). While another in-place item uses the checkout it waits for
    it, queued."""
    from kraft import review_reply  # local: avoids an import cycle through kraft.executor

    if launch is None or not db.read(lambda c: store.unanswered(c, work_item_id)):
        return
    try:
        await review_reply.run(
            db, run_dirs, work_item_id=work_item_id, gate=gate, nodes=nodes, launch=launch
        )
    except store.CheckoutBusy as exc:
        await db.write(lambda c, h=exc.holder: store.queue_follow_up(c, work_item_id, h))


async def follow_up(
    db,
    run_dirs,
    *,
    work_item_id: str,
    policy: _policy.Policy | None = None,
    launch: LaunchContext | None = None,
    bd_cwd: str | None = None,
    on_approve: OnApprove | None = None,
) -> str:
    """Kraft's own replay of what a walk does once it stops (`walk.run`),
    queued as `follow_up` while another in-place item used the checkout: the
    reply agent at a pending gate, the gate's review, the stop's
    auto-escalation. Each checks again what is due, and waits again if the
    checkout is taken. None of it is a person's, so nothing resets a count."""
    from kraft import takeover
    from kraft.executor import walk

    gate = pending_gate(db, work_item_id)
    status = "awaiting_gate" if gate is not None else "needs_human"
    # A person has the item's session open: no reply agent or reviewer goes
    # into the worktree beside them.
    if await takeover.held(db, run_dirs, work_item_id) is not None:
        return status
    if gate is not None:
        row = db.read(
            lambda c: c.execute("SELECT * FROM work_items WHERE id = ?", (work_item_id,)).fetchone()
        )
        nodes = store.effective_nodes(walk.chain_of(row), store.node_overrides_of(row))
        await reply_at_gate(
            db, run_dirs, work_item_id=work_item_id, gate=gate, nodes=nodes, launch=launch
        )
    kw = dict(policy=policy, launch=launch, bd_cwd=bd_cwd, on_approve=on_approve)
    status = await review_gates(status, db, run_dirs, work_item_id=work_item_id, **kw)
    return await auto_escalate_stuck(status, db, run_dirs, work_item_id=work_item_id, **kw)


def status_of(db, work_item_id: str) -> str:
    row = db.read(
        lambda c: c.execute(
            "SELECT status FROM work_items WHERE id = ?", (work_item_id,)
        ).fetchone()
    )
    return row["status"]


def auto_check_due(row, gate: str | None, evts: list, policy) -> bool:
    """Whether a delayed auto-check could do anything at all for this row
    right now: armed, past its `auto_escalate_delay_s`, and not already
    handled this round.

    The preconditions `review_gates` (when `gate` is not None) and
    `auto_escalate_stuck` (when it is) each check for themselves before
    dispatching -- factored out so `auto_escalate_delay.tick` can apply the
    same ones *before* it spends a `max_concurrent` slot and a task slot on
    a call that can only return its status unchanged (code review finding).
    A parked row with `auto_escalate_stuck: false`, or a human-only gate,
    would otherwise be re-dispatched every tick forever, crowding out the
    rows that are genuinely due and 409-ing a human's `retry` whenever its
    no-op task happened to be installed.

    Deliberately not the *whole* precondition set: the reason check, the
    running-escalation check, budget and cap all stay where they are, since
    each needs work this pre-filter has no business doing twice. This is the
    cheap "is anything armed and due" half. A checks-first `passed` skip also
    ends the round, whatever attempts remain (`_passed_this_round`).
    """
    delay = store.effective_auto_escalate_delay_s(
        row, policy.auto_escalate_delay_s if policy else 0
    )
    if gate is not None:
        if not row["auto_gate"]:
            return False
        from kraft.executor import walk

        nodes = store.effective_nodes(walk.chain_of(row), store.node_overrides_of(row))
        node = nodes[gate_node_index(nodes, gate)]
        # The gate's own declared reviewing task is the whole arming condition
        # (`gate-auto-review-is-explicit-and-bounded`): no task, no review, and
        # no `auto_escalate: true` override can supply one.
        if node.auto_review is None:
            return False
        attempts = policy.auto_review_attempts if policy else 1
        if _gate_review_attempts(evts, gate) >= attempts:
            return False
        if _passed_this_round(evts, gate):
            return False
        elapsed = _seconds_since(
            evts,
            lambda e, gate=gate: (
                e["type"] == GateEvent.REQUESTED and e["payload"].get("gate") == gate
            ),
        )
    else:
        # A conservative False, not `policy.auto_escalate_stuck`'s own True
        # default, when policy failed to load entirely -- same fallback
        # `auto_escalate_stuck` itself applies.
        if not store.effective_auto_escalate_stuck(
            row, policy.auto_escalate_stuck if policy else False
        ):
            return False
        if _auto_escalate_already_handled(evts) or not stuck_stop(evts):
            return False
        elapsed = _seconds_since(evts, lambda e: e["type"] == WorkItemEvent.NEEDS_HUMAN)
    return elapsed is not None and elapsed >= delay


def _gate_review_attempts(evts: list, gate: str) -> int:
    """How many review *attempts* the current `gate_requested <gate>` has had
    since it was requested.

    An attempt is one `gate_auto_review_started`, **plus** one
    `gate_auto_review_skipped` that does not immediately follow a `_started`.
    The pairing is **structural and reads no `reason` at all**: a `_started`
    opens an attempt, the next skip closes the one it belongs to without adding
    to the tally, and an unpaired skip counts for itself whatever its reason
    says. So a caller that returns without launching spends an attempt no matter
    which reason string it writes, and `reason` is documentation for a human
    reading the timeline rather than an input to this count.

    Two superseded descriptions of this function have each sent a careful reader
    to the wrong conclusion, so the rule above is the only one to trust and the
    history is kept only to stop a third: it once read "any skip regardless of
    reason", which contradicted its own body and led a reviewer to clear a real
    re-dispatch loop as safe; it was then corrected to "any skip whose reason is
    not `undecided`", which described the body accurately *in the same commit
    that replaced that body* with the pairing pass, so it was false on arrival.
    Neither claim is true now. If you change the tally rule, change **this
    paragraph and the one above it first** -- both previous failures were a
    leading summary left behind by a correct body.

    `policy.auto_review_attempts` is the bound the caller compares this
    against; 1, its default, is the one-attempt-per-`gate_requested` contract
    this used to hardcode as a boolean. Every non-terminating
    outcome (an undecided verdict, a budget-breach skip, or a crash
    mid-review that `deps.guard` turns into `mark_needs_human`) must
    suppress the next tick's re-attempt the same
    way, not just `undecided` (code review finding).

    Scans newest-first and stops at the `gate_requested` that armed this
    round: an older `gate_auto_review_skipped` for the same gate name from a
    *previous* request (e.g. after a rejection re-requested it) must not
    suppress a fresh review of the new request. It stops at `RUN_BOUNDARY`
    for the same reason `_auto_escalate_already_handled` does (code review
    finding): a review that crashed mid-flight leaves its
    `gate_auto_review_started` on the timeline with no verdict after it, and
    without this reset the gate would be silently demoted to human-only for
    good -- a human's resume/retry gives it one more attempt, exactly like
    the `auto_escalate_stuck` side.

    `gate_auto_review_started` counts as the attempt (`gate_review.review`
    writes it before it launches anything), so nothing has to stamp a
    separate marker for the crash case.

    One attempt, not two, when a review ran and came back `undecided`: that
    writes a `gate_auto_review_started` *and* a `gate_auto_review_skipped
    {reason: undecided}`, and counting both would halve every bound above 1. A
    `{reason: budget}` skip is the other way round -- it is refused before
    anything launches, so it has no `_started` of its own and has to count for
    itself.

    So the rule is **"every `_started`, plus every `_skipped` that is not the tail
    of one"**, and it is implemented as exactly that: a chronological pass that
    pairs an `undecided` skip with the `_started` it closes, and counts an
    unpaired skip for itself. Approximating "not the tail of one" as "reason is
    not `undecided`" is what it used to do, and that made correctness depend on
    every early return picking a distinct reason string -- one that did not (the
    non-agent `auto_review` guard in `gate_review.review`) left the tally at zero
    and the delay poller re-arming the same dead gate every tick forever. The
    structural pairing cannot be got wrong by a caller, so the reason is now
    documentation rather than load-bearing for this count. One reason is read
    elsewhere: `passed` ends the round in `auto_check_due`, through
    `_passed_this_round`, not through this tally.
    """
    # Chronological, not the reverse scan the boundary search wants, because
    # pairing a skip with the `_started` before it needs the events in order.
    since: list[dict] = []
    for e in reversed(evts):
        if e["type"] == GateEvent.REQUESTED and e["payload"].get("gate") == gate:
            break
        if e["type"] in RUN_BOUNDARY:
            break
        if e["payload"].get("gate") == gate and e["type"] in (
            GateEvent.AUTO_REVIEW_STARTED,
            GateEvent.AUTO_REVIEW_SKIPPED,
        ):
            since.append(e)
    attempts = 0
    open_started = False
    for e in reversed(since):
        if e["type"] == GateEvent.AUTO_REVIEW_STARTED:
            attempts += 1
            open_started = True
        elif open_started:
            open_started = False  # the tail of the attempt already counted
        else:
            attempts += 1
    return attempts


def _passed_this_round(evts: list, gate: str) -> bool:
    """Whether a checks-first reviewer passed `gate` since its latest
    `gate_requested`, bounded by `RUN_BOUNDARY` as `_gate_review_attempts` is."""
    for e in reversed(evts):
        if e["type"] in RUN_BOUNDARY or (
            e["type"] == GateEvent.REQUESTED and e["payload"].get("gate") == gate
        ):
            return False
        if (
            e["type"] == GateEvent.AUTO_REVIEW_SKIPPED
            and e["payload"].get("gate") == gate
            and e["payload"].get("reason") == "passed"
        ):
            return True
    return False


def _seconds_since(evts: list, predicate) -> float | None:
    """Seconds between now and the most recent event in `evts` (a timeline
    the caller already fetched) matching `predicate`, scanning from the
    newest event backwards -- or None if nothing matches. Shared by
    `review_gates`'s delay-before-fire check (`gate_requested`) and
    `auto_escalate_stuck`'s (`work_item_needs_human`) (Kraft-vyk8).
    """
    for e in reversed(evts):
        if predicate(e):
            now = datetime.fromisoformat(_now())
            return (now - datetime.fromisoformat(e["created_at"])).total_seconds()
    return None


_AUTO_ESCALATE_MESSAGE = (
    "(Auto-escalated: no one has looked at this yet. Diagnose why it "
    "stopped and fix it if you can; if you're not confident, stop and say "
    "so instead of guessing.)"
)


def stuck_stop(evts) -> bool:
    """Whether the item's newest `work_item_needs_human` stop is in the stuck
    set (`walk._Stuck`, Ruling 176; a failed `ci.pipeline` is not in it) -- the
    only stops `auto_escalate_stuck` answers."""
    for e in reversed(evts):
        if e["type"] == WorkItemEvent.NEEDS_HUMAN:
            return e["payload"].get("stuck") is True
    return False


# The set is `kraft.vocab.RUN_BOUNDARY` (`EventTraits.run_boundary`): the event
# types that close out the current run of
# needs_human/escalation activity for `_auto_dispatch_count`'s cap counter,
# and for `analytics`' forward scan of the same question. Newest-wins reverse
# scan, the same shape `kraft.api.routes.board._STOP_BOUNDARY` already
# uses for a sibling question ("what stop is the item currently sitting
# on"): each of these means a *human* acted since the last
# `work_item_needs_human`, so any escalation attempt dispatched before it
# belongs to a run that is already over and must not keep counting
# against today's cap.
#
# Only human-attributable events are boundaries. Chain movement --
# `node_started`, `gate_requested`, `work_item_rate_limited` -- is
# deliberately *not* a boundary: an escalated self-retry moves the chain
# by design, and a stop re-reached after that movement is the same run of
# unattended stuckness, not a new one. Counting it as a boundary reads
# the count as 0 on every cycle and the escalate -> self-retry -> re-stop
# loop never hits the cap (Kraft code-review finding 2). The same reason
# the scan skips a `work_item_retried` tagged `{"escalated": true}` and a
# `gate_approved`/`gate_rejected` decided `by: "agent"`: those are the
# machinery unblocking itself, not a person looking at the item. `by:
# "assistant"` (Kraft-s7c04.43) is deliberately NOT skipped alongside
# "agent": a person told the assistant to clear the gate, so a person was
# paged and the run really did end.
#
# The boundaries themselves:
#
#   - work_item_retried / work_item_resumed -- a human answered
#     `kraft item retry` / `kraft item resume` (an `{"escalated": true}`
#     retry is skipped, see above).
#   - work_item_created -- defensive: a freshly created item has no prior
#     run to inherit a count from.
#   - pause_requested -- a human paused the item.
#   - gate_approved / gate_rejected -- a human decided a gate (an agent's
#     own gate-review decision is skipped, see above).
#   - work_item_completed -- the chain finished.
#   - work_item_abandoned / work_item_restored -- a human abandoned or
#     restored the item.
#
# Everything without the trait -- including `work_item_needs_human`
# itself, every `escalation_message` (counted, not boundary-checked,
# below), and every session-lifecycle/progress event
# (`worker_session_created`/`_started`/`_exited`/`_paused`,
# `session_unknown`, `session_reattached`, `plan_progress`,
# `budget_changed`, ...) -- is ignored by the scan rather than treated as
# a boundary. That distinction is load-bearing: `store.create_session`
# appends `worker_session_created` unconditionally for *every* dispatched
# session, including the escalation session this very function just
# spawned, and the run then appends `worker_session_started` and
# `worker_session_exited` around it too. A scan that broke on "any event
# type other than needs_human/escalation_message" (the shape this
# replaces) hit one of those three on the very next call and read the
# count as 0 forever -- the cap never engaged, and every later
# `run()`/`resume()` landing on the same stop dispatched another
# escalation turn indefinitely.
def _auto_dispatch_count(evts) -> int:
    """How many auto-dispatched escalation turns (`escalation_message`
    events tagged `{"auto": true}`) have fired since the item's current
    run of `needs_human` stops began, scanning `evts` (the already-fetched
    timeline) from the newest event
    backwards.

    Stops at the first event whose type is in `RUN_BOUNDARY`. Every
    other event type -- including `work_item_needs_human` itself, all
    chain movement, and any non-auto `escalation_message` -- is ignored
    and the scan continues past it; only an `escalation_message` tagged
    `{"auto": true}` increments the count. Two `RUN_BOUNDARY` types are
    skipped rather than treated as a boundary -- see the comment above this
    function -- because they are the machinery acting, not a human: a
    `work_item_retried` tagged `{"escalated": true}` (the escalated agent
    retrying itself) and a `gate_approved`/`gate_rejected` decided
    `by: "agent"` (gate auto-review).
    """
    count = 0
    for e in reversed(evts):
        if e["type"] == WorkItemEvent.RETRIED and e["payload"].get("escalated"):
            continue
        # Not `in ("agent", "assistant")` (Kraft-s7c04.43): see the
        # `RUN_BOUNDARY` docstring. `agent` is skipped because it is the
        # machinery unblocking itself; an assistant clearing a gate is a person
        # looking at the item, and this run of stuckness really did end.
        if (
            e["type"] in (GateEvent.APPROVED, GateEvent.REJECTED)
            and e["payload"].get("by") == "agent"
        ):
            continue
        if e["type"] in RUN_BOUNDARY:
            break
        if e["type"] == EscalationEvent.ESCALATION_MESSAGE and e["payload"].get("auto"):
            count += 1
    return count


def _auto_escalate_already_handled(evts: list) -> bool:
    """True iff this run of `needs_human` stuckness already got a
    non-dispatching outcome -- a budget-breach skip
    (`work_item_auto_escalate_skipped`) or a cap-breach
    (`work_item_auto_escalate_capped`) -- that the poller must not repeat
    every tick. The `auto_escalate_stuck` sibling of `_gate_already_reviewed`,
    scoped like `_auto_dispatch_count` rather than by a single
    `work_item_needs_human` event: bounded by `RUN_BOUNDARY`, so a self-retry
    re-stopping on the same problem stays the same run, not a new one that
    would get a fresh attempt.
    """
    for e in reversed(evts):
        if e["type"] in RUN_BOUNDARY:
            return False
        if e["type"] in (
            EscalationEvent.WORK_ITEM_AUTO_ESCALATE_SKIPPED,
            EscalationEvent.WORK_ITEM_AUTO_ESCALATE_CAPPED,
        ):
            return True
    return False


def _current_run_escalation_session_id(evts: list) -> str | None:
    """The `session_id` of the newest `escalation_message` dispatched since
    this run of `needs_human` stuckness began, or None if none was.

    Scoped like `_auto_dispatch_count` and `_auto_escalate_already_handled`:
    bounded by `RUN_BOUNDARY`, so a human retry that starts a fresh run
    doesn't inherit a verdict from an escalation session that answered a
    *previous* stop (Kraft-b52cm). `escalate.last_escalation_status` looks
    at the item's newest escalation session ever, which is exactly the
    unscoped read that bug came from.
    """
    for e in reversed(evts):
        if e["type"] in RUN_BOUNDARY:
            break
        if e["type"] == EscalationEvent.ESCALATION_MESSAGE:
            return e["payload"].get("session_id")
    return None


def _declares_escalation(row) -> bool:
    """Whether the node this item stopped at declares its own stuck
    escalation (`ExecNode.escalation`)."""
    snapshot = store.materialized_chain_of(row) if row is not None else None
    if snapshot is None:
        return False
    node = next((n for n in snapshot.chain.nodes if n.id == row["current_node_id"]), None)
    return node is not None and node.escalation is not None


async def auto_escalate_stuck(
    status: str,
    db,
    run_dirs,
    *,
    work_item_id: str,
    policy: _policy.Policy | None = None,
    launch: LaunchContext | None = None,
    bd_cwd: str | None = None,
    on_approve: OnApprove | None = None,
) -> str:
    """Dispatch an agent onto a `needs_human` stop nobody has looked at yet
    (docs/superpowers/specs/2026-09-12-auto-escalate-non-gate-needs-human-design.md).

    A sibling to `review_gates`, called right after it in `walk.run` and
    `resuming.resume`: same "status in, status out unchanged unless it
    acts" shape, but a single conditional call rather than a loop -- except
    for the one continuation below, which mirrors `review_gates`'s own
    `walk.run_once` call rather than adding a second loop shape to this
    module.

    Reads the item's event timeline once (`evts` below) and shares it
    across `pending_gate`, `stuck_stop`,
    `_auto_dispatch_count`, and `escalate.dispatch`'s own `_reason`
    lookup -- four separate full `events.read_after` reads on every single
    `run()`/`resume()` call otherwise, for one function.
    """
    if launch is None:
        # The only known caller passing this (startup.py's reattach path,
        # pre-Kraft-atdbw) crashed into `deps.guard`, overwriting the item's
        # real stop reason with "executor crashed: ...". Kraft-atdbw removes
        # that call site; this guard is defense in depth (Kraft-9046).
        return status
    if status != "needs_human":
        return status
    from kraft import takeover  # a person in the session is the escalation

    if await takeover.held(db, run_dirs, work_item_id) is not None:
        return status
    evts = db.read(lambda c: events.read_after(c, 0, work_item_id))
    if pending_gate(db, work_item_id, evts=evts) is not None:
        return status  # the gate flow owns this stop, unrelated to this feature
    if not stuck_stop(evts):
        # Ruling 176: config, budget, infra, a wait timeout, a rate limit or a
        # question -- an agent cannot fix any of them, and the stop already
        # names its cause for the human it is for.
        return status
    current_session_id = _current_run_escalation_session_id(evts)
    if (
        current_session_id
        and escalate.session_status(db, current_session_id, work_item_id=work_item_id)
        == "needs_context"
    ):
        # The *escalation session itself* asked a question and is waiting on
        # a human to answer it -- distinct from the guard above, which only
        # catches a chain node's own needs_context stop (Kraft-b52cm). Scoped
        # to this run of stuckness (see `_current_run_escalation_session_id`)
        # so a stale needs_context from a prior run doesn't suppress escalation
        # forever. Dispatching another turn just asks again.
        await db.write(
            lambda c: events.append(
                c,
                work_item_id,
                EscalationEvent.WORK_ITEM_AUTO_ESCALATE_SKIPPED,
                {"reason": "needs_context"},
            )
        )
        return status
    if escalate.escalation_running(db, work_item_id) is not None:
        return status
    row = db.read(
        lambda c: c.execute("SELECT * FROM work_items WHERE id = ?", (work_item_id,)).fetchone()
    )
    if _declares_escalation(row):
        # The node's own `escalation` task already had its turn inside the
        # walk, and a stop after it is the human's
        # (`failed-or-questioning-stuck-escalation-needs-human`). A second,
        # generic escalation on top would make the declared bound meaningless.
        if not _auto_escalate_already_handled(evts):
            await db.write(
                lambda c: events.append(
                    c,
                    work_item_id,
                    EscalationEvent.WORK_ITEM_AUTO_ESCALATE_SKIPPED,
                    {"reason": "node_escalation"},
                    node_id=row["current_node_id"],
                )
            )
        return status
    # A conservative False, not `policy.auto_escalate_stuck`'s own True
    # default, when policy failed to load entirely -- an explicit
    # per-item or per-node override still wins inside
    # `effective_auto_escalate_stuck`; only the "nobody said anything"
    # fallback gets more conservative when there's no policy to trust.
    # Armed (a conservative False when policy failed to load entirely), past
    # its delay-before-fire, and without a non-dispatching outcome already
    # recorded for this run -- see `auto_check_due`.
    if not auto_check_due(row, None, evts, policy):
        return status
    # Checked before the dispatch, the same posture as `review_gates`'s own
    # auto-review launch and `walk.walk_node`'s BUDGET rung: an item that
    # stopped *because* its spend cap was breached must not spend another
    # `auto_escalate_stuck_cap` agent turns on top of it (the spec's
    # "budget/attempt-capped"). Logged rather than silent, like
    # `gate_auto_review_skipped`.
    budget = store.effective_budget(row, policy.budget if policy else _policy.NO_BUDGET)
    if stops.budget_breach(db, work_item_id, budget) is not None:
        await db.write(
            lambda c: events.append(
                c,
                work_item_id,
                EscalationEvent.WORK_ITEM_AUTO_ESCALATE_SKIPPED,
                {"reason": "budget"},
                node_id=row["current_node_id"],
            )
        )
        return status
    cap = policy.auto_escalate_stuck_cap if policy else _policy.DEFAULT_AUTO_ESCALATE_STUCK_CAP
    count = _auto_dispatch_count(evts)
    if count >= cap:
        await db.write(
            lambda c: events.append(
                c,
                work_item_id,
                EscalationEvent.WORK_ITEM_AUTO_ESCALATE_CAPPED,
                {"cap": cap, "count": count},
                node_id=row["current_node_id"],
            )
        )
        return status
    cursor = evts[-1]["seq"] if evts else 0
    try:
        await escalate.dispatch(
            db,
            run_dirs,
            work_item_id=work_item_id,
            message=_AUTO_ESCALATE_MESSAGE,
            launch=launch,
            auto=True,
            evts=evts,
        )
    except store.CheckoutBusy as exc:
        # Nothing started and no turn spent: it waits for the checkout.
        await db.write(lambda c, h=exc.holder: store.queue_follow_up(c, work_item_id, h))
        return status_of(db, work_item_id)
    except inplace.CheckoutRefused:
        await db.write(
            lambda c: events.append(
                c,
                work_item_id,
                EscalationEvent.WORK_ITEM_AUTO_ESCALATE_SKIPPED,
                {"reason": "checkout"},
                node_id=row["current_node_id"],
            )
        )
        return status
    return await resume_after_escalation(
        db,
        run_dirs,
        work_item_id=work_item_id,
        cursor=cursor,
        policy=policy,
        launch=launch,
        bd_cwd=bd_cwd,
        on_approve=on_approve,
    )


async def resume_after_escalation(
    db,
    run_dirs,
    *,
    work_item_id: str,
    cursor: int,
    policy: _policy.Policy | None = None,
    launch: LaunchContext | None = None,
    bd_cwd: str | None = None,
    on_approve: OnApprove | None = None,
) -> str:
    """Act on a deferred self-retry request left on the timeline by an
    escalation turn that just finished -- shared by `auto_escalate_stuck`
    and the manual `/escalate` route (`kraft.api.routes.lifecycle`), since
    an agent calling `kraft item retry` on itself defers the same way
    (lifecycle.py's `work_item_self_retry_requested` branch) whether the
    turn was auto-dispatched or a human started it. Without this consumer
    on the manual path, a human-escalated agent that fixes the problem and
    retries gets an HTTP 200 and the item silently stays `needs_human`
    forever (Kraft code-review finding).

    `escalate.dispatch` only returns once its `run_agent_task` does, which
    only returns once the escalation session's terminal `worker_sessions`
    row is already written -- so the deferred request is safe to act on
    now: the session that would have raced a live rebase/spawn against is
    no longer live.

    `cursor` is the event seq the caller read before dispatching, so this
    only sees events the escalation turn itself produced.

    Returns the item's current status unchanged when there is nothing to
    consume.
    """
    from kraft.executor import walk  # local: walk imports this module
    from kraft.executor.retry import retry  # local: it imports this module
    from kraft.templates.forks import ChainPath, PathError, override_from_record

    new_evts = db.read(lambda c: events.read_after(c, cursor, work_item_id))
    # A turn on a merge node that committed is never merged in place: the
    # item is held at the node's `restart_from`, before anything else here.
    held_at = await walk.hold_after_escalation(db, run_dirs, work_item_id, new_evts)
    request_evt = next(
        (e for e in new_evts if e["type"] == EscalationEvent.WORK_ITEM_SELF_RETRY_REQUESTED), None
    )
    if request_evt is None:
        return status_of(db, work_item_id)
    payload = request_evt["payload"]
    node_id, steer = payload["node_id"], payload["steer"]
    path, carried = payload.get("path"), payload.get("override")
    if (
        held_at is not None
        and not payload.get("restart")
        and walk.retries_past(
            db.read(
                lambda c: c.execute(
                    "SELECT * FROM work_items WHERE id = ?", (work_item_id,)
                ).fetchone()
            ),
            path or node_id,
            held_at,
        )
    ):
        # Named past it -- the merge node, most likely -- the agent's own
        # retry starts where its commit goes back through the final review,
        # with no override meant for another path. A target at or before it
        # already passes that review, and keeps its override.
        node_id, path, carried = held_at, None, None
    # Absent on an event written before this field existed, or on a
    # hand-built test payload -- default False rather than KeyError either way.
    seeded = payload.get("seeded", False)
    if any(
        e["type"] == WorkItemEvent.NEEDS_HUMAN and e["payload"].get("kind") == StopKind.CHECKOUT
        for e in new_evts
    ):
        # The turn's own after-check (`inplace.check_task`) stopped it: the
        # person's to look at before anything takes their checkout again.
        status = status_of(db, work_item_id)
        await db.write(
            lambda c: events.append(
                c,
                work_item_id,
                EscalationEvent.WORK_ITEM_SELF_RETRY_DROPPED,
                {"node_id": node_id, "status": status},
            )
        )
        return status
    row = db.read(
        lambda c: c.execute("SELECT * FROM work_items WHERE id = ?", (work_item_id,)).fetchone()
    )
    # The escalation turn ran for minutes; a human may have abandoned, paused
    # or otherwise moved the item in the meantime -- and `retry_after_cap` /
    # `mark_needs_human` both UPDATE unconditionally, so acting on a stale
    # request would resurrect it (worktree possibly already gone). The
    # deferred request is dropped: the item is no longer on the stop it was
    # filed against.
    # Claims the status here, before the awaited rebase, for the same reason
    # `/retry` does (Kraft-11e0) -- and `retry_after_cap` no longer flips it.
    # A failed claim means a human abandoned, paused or otherwise moved the
    # item during the minutes the escalation turn ran: the deferred request
    # is dropped rather than resurrecting a stop it is no longer on.
    # Bracketed from *before* the claim to the hand-off. There is no
    # `task_is_live` callback -- this site awaits its walk inline rather than
    # registering a task, so by the time the bracket's `finally` runs a successful
    # walk has already set its own terminal status and the bracket's `active` test
    # is false. `walk.chain_of` raises `LookupError` on a legacy row and
    # `store.node_index` answers `None` for a node this chain does not have;
    # both used to leave the item claimed.
    #
    # `handed_off=lambda: not claimed` is what keeps the dropped-self-retry return
    # inside the bracket honest. A claim out of `needs_human` fails when the status
    # has moved, and one thing it can have moved to is `active` -- a human resumed
    # the item during the minutes the escalation turn ran. Without this callback the
    # bracket would stamp `needs_human` over an item a walk owns, which is the exact
    # opposite of what `work_item_self_retry_dropped` means. The bracket covers only
    # the claim *this* call made; whoever else set the status owns it.
    #
    # It is a proxy, and worth knowing which one: `claimed` answers "did the
    # assignment happen", not "did the UPDATE commit". An exception raised between
    # `claim_for_run`'s commit and the binding below leaves `claimed` False and the
    # bracket standing aside over an item this call did claim. Narrower than
    # anything else on this path -- `db.write` commits and returns with nothing
    # between -- and the alternative (reading the status back) is the thing this
    # predicate exists to skip.
    claimed = False
    async with stops.claimed_or_stopped(
        db,
        work_item_id,
        node_id,
        reason="the escalation retry claimed this item but could not start a walk",
        handed_off=lambda: not claimed,
    ):
        claimed = await db.write(
            lambda c: store.claim_for_run(c, work_item_id, from_statuses=admitting(Verb.RETRY))
        )
        if claimed:
            store.replay_claimed()  # a queued `self_retry` has started (`start_queue`)
        else:
            if holder := db.read(lambda c: store.checkout_holder(c, work_item_id)):
                # The retry stands, queued until the checkout frees.
                # Replayed by this function, as Kraft's own retry (`self_retry`).
                await db.write(
                    lambda c: store.queue_work_item(
                        c,
                        work_item_id,
                        verb="self_retry",
                        body={"cursor": cursor},
                        headers={},
                        from_statuses=admitting(Verb.RETRY),
                        held_by=holder,
                    )
                )
                return status_of(db, work_item_id)
            status = status_of(db, work_item_id)
            await db.write(
                lambda c: events.append(
                    c,
                    work_item_id,
                    EscalationEvent.WORK_ITEM_SELF_RETRY_DROPPED,
                    {"node_id": node_id, "status": status},
                )
            )
            return status
        worktree = inplace.item_folder(run_dirs, row)
        # After the turn, before Kraft's own rebase: only that rebase repins.
        before = reviewed_head.tips(db, work_item_id, row, worktree)
        conflict = None
        try:
            # The refresh runs host git in the worktree and its members (Kraft-ju36l).
            stops.refuse_planted_repos(row, launch, worktree)
            # Left to a node that rebases itself (`walk.rebases_itself`). A
            # slice's child never moves off its parent's fork commit, as
            # `/resume` and `/retry` skip it too (`refresh_base`).
            if walk.rebases_itself(row, node_id) or store.is_child(row):
                new_base = None
            elif inplace.is_in_place(row):
                base = await _builtins.base_branch(db, work_item_id, Path(row["repo"]))
                new_base = await inplace.rebase(run_dirs, row, base=base)
            else:
                new_base = await _builtins.refresh_worktree_base(
                    worktree,
                    Path(row["repo"]),
                    store.branch_for(row),
                    base=await _builtins.base_branch(db, work_item_id, Path(row["repo"])),
                )
        except (inplace.AutostashClash, inplace.CheckoutRefused) as exc:
            await inplace.stop_refused(db, work_item_id, node_id, exc)
            return status_of(db, work_item_id)
        except _builtins.RebaseConflict as exc:
            # The retry's own, as `/retry` hands it on: the retried node's
            # handler, else the library's resolver (Kraft-fese8).
            new_base, conflict = None, str(exc)
        except RuntimeError as exc:
            reason = str(exc)
            await db.write(
                lambda c: store.mark_needs_human(
                    c, work_item_id, node_id, reason, kind=StopKind.INFRA
                )
            )
            return status_of(db, work_item_id)
        await reviewed_head.repin(
            db,
            work_item_id,
            before,
            reviewed_head.tips(db, work_item_id, row, worktree),
            cause="rebase",
        )
        # `refresh_worktree_base` reports the upstream head even when the
        # branch already contained it (Kraft-jypzx); skip the write when it
        # matches what's already recorded, the ordinary case on a self-retry.
        if new_base and new_base != row["base_ref"]:
            await db.write(lambda c: store.set_base_ref(c, work_item_id, new_base))
        # The retry the agent asked for, by the path it asked for (a node, a
        # step, a task, or a restart); an older request names only its node.
        target = None
        if not payload.get("restart"):
            try:
                target = ChainPath.parse(walk.chain_of(row), path or node_id)
            except PathError:
                target = None
                logger.warning(
                    "escalation retry: %s has no node %r in its chain, not relaunching",
                    work_item_id,
                    node_id,
                )
        if target is not None or payload.get("restart"):
            return await retry(
                db,
                run_dirs,
                work_item_id=work_item_id,
                target=target,
                # The override the route validated when the agent asked,
                # applied as a direct `/retry` would (Kraft-vvj32).
                override=override_from_record(carried) if carried else None,
                steer=steer,
                seeded=seeded,
                escalated=True,
                # An agent asked for this one: the cap counters stand.
                by_person=False,
                bd_cwd=bd_cwd,
                policy=policy,
                launch=launch,
                on_approve=on_approve,
                conflict=conflict,
            )
        # No `return` on a node the chain does not have: the status this
        # function reports has to be read *after* the bracket has performed its
        # stop, or the caller is told `active` about an item that is about to be
        # `needs_human`. Falls through to the read below the `async with`.
    return status_of(db, work_item_id)
