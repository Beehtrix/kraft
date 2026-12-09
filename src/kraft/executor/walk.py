from __future__ import annotations

import asyncio
import json
import logging
import math
import sqlite3
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from kraft import builtins as _builtins
from kraft import caps, ci_reruns, events, inplace, item_paths, node_runs, reviewed_head, store
from kraft import config as _config
from kraft import findings as _findings
from kraft import policy as _policy
from kraft.acp import log as _acp_log
from kraft.adapters import beads
from kraft.adapters import forge as forge_mod
from kraft.adapters import subprocess as _subprocess
from kraft.adapters.forge import git as _git
from kraft.executor import dispatch, entry, gates, prompts, stops
from kraft.executor import read_only as _read_only
from kraft.executor import replies as _replies
from kraft.executor import reply_round as _reply_round
from kraft.executor.context import (
    _ADVANCING,
    BASE_MOVED,
    BUDGET,
    CHECKOUT_REFUSED,
    CONFIG_ERROR,
    CONFLICT,
    CONFLICT_RESOLVED,
    ENDED_EARLY,
    ESCALATION_COMMITTED,
    INFRA_STOP,
    LANDED_UNREVIEWED,
    MERGE_REJECTED,
    MERGE_REPAIRED,
    MERGE_REWIND,
    RATE_LIMITED,
    READ_ONLY_VIOLATED,
    REPAIR_DOUBTED,
    TIME_CAPPED,
    UNREVIEWED_HEAD,
    WAIT_TIMED_OUT,
    WAITING,
    LaunchContext,
    OnApprove,
    Steer,
)
from kraft.store import _now as _now
from kraft.templates import revision
from kraft.templates.models import (
    PATH_SEPARATOR,
    BuiltinAction,
    BuiltinTask,
    ExecNode,
    ForgeAction,
    ForgeTask,
    GateNode,
    GroupNode,
    MaterializedChain,
    ResolvedNode,
    ResolvedTask,
)
from kraft.vocab import (
    ENDED,
    HOLDS_SLOT,
    ChainEvent,
    EscalationEvent,
    ForgeEvent,
    GateEvent,
    SessionEvent,
    StopKind,
    WorkItemEvent,
    WorkItemStatus,
)
from kraft.worker import callback as _callback

logger = logging.getLogger(__name__)


def chain_of(row) -> MaterializedChain:
    """The work item's frozen V1 chain, or a clear failure.

    `materialized_chain` is the executor's only input
    (`materialized-chain-is-immutable-work-item-input`). A row without one was
    written by the legacy intake path, which Task 5 retires: there is nothing
    to walk and nothing to fall back to, so this says so rather than walking
    something else.
    """
    chain = store.materialized_chain_of(row)
    if chain is None:
        raise LookupError(
            f"work item {row['id']!r} has no materialized chain: it was filed by the legacy "
            "intake path and cannot be executed"
        )
    return chain


def rebases_itself(row, node_id: str | None) -> bool:
    """Whether node `node_id` of `row`'s chain rebases onto the base itself
    (an `mr_rebase` task) and declares `on_base_changed`, so it restarts its
    span when that moved it. Declaring `on_base_changed` alone is not enough:
    the default chain's `merge_request_feedback` does, with no rebase of its
    own, and a door that skipped its rebase there would leave it unrebased.
    A door that rebased first (`/retry`, `/resume`, a gate's self-retry)
    took that move from it: the node then found nothing to rebase, and the
    span it guards never ran on the new base (R11E-06)."""
    if node_id is None:
        return False
    try:
        nodes = store.effective_nodes(chain_of(row), store.node_overrides_of(row))
    except LookupError:
        return False
    node = next((n for n in nodes if n.id == node_id), None)
    return (
        node is not None
        and isinstance(node.node, ExecNode)
        and node.node.on_base_changed is not None
        and any(
            isinstance(t.task, BuiltinTask) and t.task.ref is BuiltinAction.MR_REBASE
            for t in node.tasks()
        )
    )


def restarts_on_base_change(row, node_id: str) -> bool:
    """Whether node `node_id` of `row`'s chain is an execution node that
    declares `on_base_changed`: the only kind a held base move restarts
    (`store.held_base_move`)."""
    node = next((n for n in chain_of(row).chain.nodes if n.id == node_id), None)
    return (
        node is not None
        and isinstance(node.node, ExecNode)
        and node.node.on_base_changed is not None
    )


#: Task kinds whose work runs inside the orchestrator process, so no commit a
#: fix agent makes in its worktree can change what executes (Kraft-s7c04.24).
#: A subprocess task is deliberately absent: it runs the worktree's own
#: command, which is exactly what a fix commit changes. An agent task is the
#: worker itself. So is a builtin: V1's one builtin action,
#: `kraft.verify_changed_test_scopes`, runs the repository's own test commands
#: in the worktree (legacy's `on.test.run` was a subprocess), and counting it
#: here stopped every red test in a fix-loop node with "reinstall and restart"
#: instead of repairing it.
_IN_PROCESS_KINDS = (ForgeTask,)


def _ci_sources(node: ResolvedNode) -> frozenset[str]:
    """The task paths whose findings are text from a CI job's log."""
    return frozenset(
        t.path
        for t in node.tasks()
        if isinstance(t.task, ForgeTask)
        and t.task.target
        in (ForgeAction.MR_CI, ForgeAction.MR_POST_MERGE_CI, ForgeAction.CI_PIPELINE)
    )


def _red_pipeline_only(failed: list) -> bool:
    """Whether every failed task is a `ci.pipeline` wait. A pipeline that ran
    red, or that could not be read for auth, is a person's to look at, not an
    agent's: the merge request has usually merged by then, and nothing here is
    stuck for an escalation to unstick."""
    return bool(failed) and all(
        isinstance(t.task, ForgeTask) and t.task.target is ForgeAction.CI_PIPELINE for t in failed
    )


def _in_process(task: ResolvedTask) -> bool:
    return isinstance(task.task, _IN_PROCESS_KINDS)


async def _diagnosis_bundle(
    db, work_item_id: str, node: ResolvedNode, worktree, launch: LaunchContext | None = None
) -> dict:
    """What a human reconstructs by hand today, gathered once at the moment
    the stuck detector gives up (Kraft-39ep): the worktree's own state, and
    the last measuring session's concerns, if it left any.

    Best-effort throughout -- a bundle missing a piece it could not read is
    still more than the plain reason string this replaces, and nothing here
    may itself fail the stop it is decorating.
    """
    from pathlib import Path

    from kraft.config import git_read
    from kraft.worker.sandbox import SUBMODULES_UNENTERED

    row = db.read(
        lambda c: c.execute("SELECT * FROM work_items WHERE id = ?", (work_item_id,)).fetchone()
    )
    try:
        # No host git while a sandboxed co-task still writes the worktree
        # (Kraft-69rwp); the bundle says why instead.
        if row is not None:
            stops.refuse_live_sandboxed_session(db, row, launch, what="the worktree status")
        status = (
            git_read(
                Path(worktree), "status", SUBMODULES_UNENTERED, "--porcelain", expected_failure=True
            )
            or ""
        )
    except RuntimeError as exc:
        status = f"(not read: {exc})"
    recent = git_read(Path(worktree), "log", "--oneline", "-5", expected_failure=True) or ""
    evts = db.read(lambda c: events.read_after(c, 0, work_item_id))
    # worker_session_exited carries no hook_point of its own, so a judge verdict
    # (the node's own `fix_loop.judge`, told by JUDGE_PROMPT/SKILL.md that concerns is required on
    # every verdict) and the measuring session it judged both write concerns
    # events, and the judge's always lands last in the same walk_node
    # iteration. Joined against worker_sessions here to skip the judge's own
    # sessions, so this stays the measuring session's concerns, not the
    # judge's reasoning about them.
    judge_session_ids = (
        db.read(
            lambda c: {
                r["id"]
                for r in c.execute(
                    "SELECT id FROM worker_sessions WHERE work_item_id = ? AND hook_point = ?",
                    (work_item_id, node.judge.path),
                ).fetchall()
            }
        )
        if node.judge is not None
        else set()
    )
    concerns = next(
        (
            e["payload"].get("concerns")
            for e in reversed(evts)
            if e["type"] == SessionEvent.WORKER_SESSION_EXITED
            and e["payload"].get("concerns")
            and e["payload"].get("session_id") not in judge_session_ids
        ),
        None,
    )
    return {
        "git_status": status.strip(),
        "recent_log": recent.strip(),
        "last_session_concerns": concerns,
    }


#: The round `on_failure`'s pre-cycle repair (and its re-measure) writes its
#: sessions under, inside a fix_loop node. Never a value `bump_counter` can
#: produce for this node's own `key` counter (those start at 1 and only go
#: up), so it can never alias a paid fix cycle's own round -- unlike the
#: `round=1` `recover_node` used to hardcode, which is also the round the
#: measurement after the *first* paid cycle uses.
_REPAIR_ROUND = -1

#: Kraft-0i6z4: rounds a single fingerprint must survive fix attempts
#: unchanged before it alone (not the whole set) counts as stuck. Must be
#: higher than the whole-set check's effective bar of 2 (previous round ==
#: current round) -- at 2, a fingerprint that is still present while a
#: sibling finding is newly added (progress, not stuck) would false-positive.
#: No policy.yaml knob: same precedent as the fix-loop judge hook, no
#: measured need yet to make this operator-tunable.
_FINGERPRINT_STREAK_LIMIT = 3


def _carry_severity(
    found: list[_findings.Finding], previous: list[_findings.Finding], *, unchanged_tree: bool
) -> list[_findings.Finding]:
    """`found` with each repeat's severity floored at its previous rating, but
    only when no fix cycle ran between the two measurements (Kraft-s7c04.3).

    `policy.loop_severities` is a hard cliff: below it a finding is dropped from
    the loop entirely, so one inconsistent re-rating ends a loop that has not
    converged. 43717ee6 priced the same forge/run.py defect minor -> absent ->
    important across three reviews of a byte-identical tree, and the round that
    said `minor` is what let the loop believe it was converging.

    `unchanged_tree` is the gate: this round's head is the head the previous
    measurement was taken at, so nothing the reviewer is looking at has moved
    and a different answer is the reviewer disagreeing with itself. Flooring
    unconditionally would turn a genuine partial fix -- `important` reduced to
    `minor` *because the fix worked* -- into `prints == previous_prints` and
    park the item at "stuck: 1 finding(s) unchanged", reporting real progress as
    being stuck.

    Deliberately the head and not `fix_ran`: a fix cycle *starting* says nothing
    about whether it changed anything, and in a normal loop one always does, so
    `fix_ran` would disable this entirely. `dispatch_node` commits stragglers
    after every agent task (Kraft-7fip), so a fix that wrote anything has moved
    the head by the time the next measurement is dispatched.

    An upgrade is always taken as given. A severity neither side's payload
    validated (`from_payload` accepts whatever it is handed) floors nothing
    rather than raising inside the loop.
    """
    if not unchanged_tree or not previous:
        return found
    rank = {s: i for i, s in enumerate(_findings.SEVERITIES)}  # critical = 0
    unknown = len(_findings.SEVERITIES)
    was = {f.fingerprint: f.severity for f in previous}
    return [
        replace(f, severity=was[f.fingerprint])
        if f.fingerprint in was
        and rank.get(was[f.fingerprint], unknown) < rank.get(f.severity, unknown)
        else f
        for f in found
    ]


async def recover_node(
    db,
    run_dirs,
    work_item_id: str,
    node: ResolvedNode,
    row,
    worktree,
    *,
    failed: list,
    steer: Steer | None,
    launch: LaunchContext | None,
    budget: _policy.Budget,
    measured_round: int,
    round: int = 1,
    loop_severities: frozenset[str] = _policy.DEFAULT_LOOP_SEVERITIES,
    spent: set[str] | None = None,
) -> tuple[str, list, list[BaseException]]:
    """One node-level repair pass over a node whose tasks failed (Kraft-rv6i).

    Runs the node's `on_failure` steps, then measures the node again from its
    first step (`node-recovery-retries-the-entire-node`), and reports that
    second measurement. The re-measure is the point: a node's contract is its
    own tasks passing, so a repair is believed only when they do -- a CI wait
    going green, not a remediator claiming it labelled something.

    Once per entry into the node, not a loop. A repair that did not take is a
    blocker Kraft does not understand, and the honest move is to stop for a
    human rather than to keep pulling the same lever.

    `round` keys the repair's dispatch and its re-measure in
    `sessions_for_round` (`dispatch.collect_findings`,
    `dispatch.needs_context_question`) -- it must not collide with any other
    round the *same node* writes sessions under. The no-fix-loop branch's call
    below needs nothing special: a node with `on_failure` and no `fix_loop`
    never runs `walk_node`'s paid-cycle loop at all, so `round=1` (the
    default) can never alias anything else for that node. The fix-loop branch
    passes its own reserved round instead, because for a node with *both*
    `fix_loop` and `on_failure` `round=1` already means "the measurement after
    the first paid fix cycle" to that same node's
    `collect_findings`/`needs_context_question` calls.
    """
    verdict, r_failed, r_excs = await dispatch.run_recovery(
        db,
        run_dirs,
        work_item_id,
        node,
        row,
        worktree,
        handler=node.on_failure,
        scope="node",
        failed=failed,
        note=prompts.failure_note(node, [t.task.id for t in failed]),
        steer=steer,
        launch=launch,
        budget=budget,
        measured_round=measured_round,
        round=round,
        loop_severities=loop_severities,
    )
    if verdict != "ok":
        return verdict, r_failed, r_excs
    return await dispatch.measure_node(
        db,
        run_dirs,
        work_item_id,
        node,
        row,
        worktree,
        round=round,
        steer=steer,
        launch=launch,
        budget=budget,
        loop_severities=loop_severities,
        spent=spent,
    )


def _node_handler_applies(node: ResolvedNode, failed: list[ResolvedTask]) -> bool:
    """Whether the node's own `on_failure` is the nearest handler for any of
    `failed` (`nearest-recovery-handler-wins`: task, then step, then node, at
    most one). A task whose own handler or whose step's handler already
    answered for it -- successfully or not -- never reaches the node's."""
    if not node.on_failure:
        return False
    step_handled = {t.path for step in node.steps if step.on_failure for t in step.tasks}
    return not failed or any(not t.on_failure and t.path not in step_handled for t in failed)


#: How much of a config_error's own log line the card carries. A human reads
#: the cause on the board; the full log is one click away for anything longer.
_STOP_CAUSE_MAX = 300


def _task_log_path(
    db, work_item_id: str, node: ResolvedNode, task: ResolvedTask, status: str
) -> Path | None:
    """The newest `status` session's log path for `task`, or None."""
    row = db.read(
        lambda c: c.execute(
            "SELECT log_path FROM worker_sessions WHERE work_item_id = ? AND node_id = ? "
            "AND hook_point = ? AND status = ? "
            "ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (work_item_id, node.id, task.path, status),
        ).fetchone()
    )
    return Path(row["log_path"]) if row else None


def _task_log(
    db, work_item_id: str, node: ResolvedNode, task: ResolvedTask, status: str = CONFIG_ERROR
) -> str:
    """The newest `status` session log for `task`, or "" when there is none or
    it cannot be read. Never raises."""
    path = _task_log_path(db, work_item_id, node, task, status)
    try:
        return path.read_text() if path else ""
    except (OSError, ValueError):  # ValueError: UnicodeDecodeError
        return ""


def _task_forge_error(
    db, work_item_id: str, node: ResolvedNode, task: ResolvedTask, status: str
) -> dict | None:
    """The forge-error record `run_task` left beside the newest `status` log for
    `task`, or None when there is none or it cannot be read. Never raises."""
    path = _task_log_path(db, work_item_id, node, task, status)
    try:
        record = json.loads(path.with_suffix(".forge.json").read_text()) if path else None
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) else None


def _task_cause(
    db, work_item_id: str, node: ResolvedNode, task: ResolvedTask, status: str = CONFIG_ERROR
) -> str:
    """The first line of the newest `status` session log for `task` -- the
    task's own account of why it stopped, unless Kraft appended the line
    naming the sandbox's memory limit after it -- or "" when there is none or it
    cannot be read. Never raises: a stop must not become less legible than the
    generic pointer to the log, and must never escape the walk."""
    text = _task_log(db, work_item_id, node, task, status)
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    # The line Kraft appends after the task's own output when the sandbox's
    # memory limit killed it, or a `just` scope's recipe is missing, is the
    # cause; the task's first line is not.
    # So is the forge's `rebase onto <base> failed: <git's words>` (`forge.run`),
    # or its `rebase onto <base> was clean ...` when the forge still reads a conflict,
    # which follows a pipeline's own first line, and the `CI is red: ...` line a
    # CI-watching review wait leads an observation with: its session's log is
    # appended to, so that line is not the file's first.
    own = [
        ln
        for ln in lines[1:]
        if ln.startswith(
            (
                _subprocess.OOM_LINE,
                dispatch.NO_RECIPE_LINE,
                "rebase onto ",
                forge_mod.run.CI_RED_LINE,
            )
        )
    ]
    if not own and (acp := _acp_log.cause(text)) is not None:
        # An ACP log's first line is the client's `starting` record, never the cause; a line
        # Kraft appended (the sandbox's memory limit) still wins over the client's own.
        own = [" ".join(acp.split())]
    line = own[-1] if own else next(iter(lines), "")
    return line if len(line) <= _STOP_CAUSE_MAX else line[: _STOP_CAUSE_MAX - 1] + "…"


def _threads_hint(db, work_item_id: str, node: ResolvedNode, tasks: list, status: str) -> str:
    """ " <open-threads line>" for each of `tasks` whose `status` log names a merge's
    open bot threads, or "". A reason ends with it: the line quotes file names, so
    the escalation prompt cuts a reason at it (`escalate._reason_line`), and any
    advice after it would be cut too (Kraft-6c4js). Only Kraft's own forge tasks
    write it: an agent's or a subprocess's log is its own output, never the card's."""
    hints = []
    for t in filter(_in_process, tasks):
        lines = [ln.strip() for ln in _task_log(db, work_item_id, node, t, status).splitlines()]
        lines = [ln for ln in lines if ln]
        threads = [ln for ln in lines[1:] if ln.startswith(forge_mod.OPEN_THREADS_LINE)]
        hints += [
            ln if len(ln) <= _STOP_CAUSE_MAX else ln[: _STOP_CAUSE_MAX - 1] + "…"
            for ln in threads[-1:]
        ]
    return "".join(f" {h}" for h in hints)


def _named_for_stop(db, work_item_id: str, node: ResolvedNode, task: ResolvedTask) -> str:
    """`task` as a stop's reason names it. A review wait that watches CI and
    failed on a red pipeline is named as the node's CI wait: the failure is
    CI's, and a person reading "the review wait failed" would look in the wrong
    place (`a-stop-on-red-ci-the-review-wait-saw-names-the-ci-wait`)."""
    if (
        isinstance(task.task, ForgeTask)
        and task.task.watch_ci
        and _task_cause(db, work_item_id, node, task, "failed").startswith(
            forge_mod.run.CI_RED_LINE
        )
        and (ci := node.ci_wait_after(task.path)) is not None
    ):
        return prompts.named_with_kind(ci)
    return prompts.named_with_kind(task)


#: The end of an infra stop's reason for a failed in-process task, by the
#: `facts.cause` `_forge_cause` found in its log (the card's own action is
#: chosen from the same cause, `frontend/src/ng/item/cause.tsx`).
_IN_PROCESS_FIX_DEFAULT = "Reinstall and restart, or skip the node."
_IN_PROCESS_FIX = {
    "forge_auth": (
        "The forge refused the credentials on the Kraft server's machine. Fix them, then retry."
    ),
    "forge_unreachable": (
        "The Kraft server's machine could not reach the forge. Check its network, then retry."
    ),
}


def _in_process_fix(cause: dict | None, forbidden: bool = False) -> str:
    """The end of the reason for `cause` (`_forge_cause`'s facts), or the default."""
    if cause and cause.get("account") and not cause.get("sso_url"):
        # Neutral: a missing token also stops here, so it does not claim a refusal. Where to
        # fix it is the card's hint, by the source (`facts.source`), not repeated here.
        if forbidden:
            return f"Forge account {cause['account']}: its token lacks the rights this needs."
        return (
            f"Forge account {cause['account']} could not sign in with its token, "
            "or its token could not be read."
        )
    if cause and cause.get("sso_url"):
        # The address is `facts.sso_url`, which every screen shows once, as the hint.
        account = cause.get("account")
        if isinstance(account, str) and account and "`" not in account:
            return f"Forge account {account}'s token needs single sign-on authorization."
        if isinstance(account, str) and account:
            return "The forge account's token needs single sign-on authorization."
        return "The forge CLI's token needs single sign-on authorization."
    return _IN_PROCESS_FIX.get(cause["cause"] if cause else "", _IN_PROCESS_FIX_DEFAULT)


def _forge_cause(
    db, work_item_id: str, node: ResolvedNode, failed: list
) -> tuple[dict | None, bool]:
    """`({"cause": ...}, forbidden)` when a failed forge task's log says the forge refused
    the credential or could not be reached (`forge.failure_cause`): a forge
    CLI's failure is a failed task (an infra stop only in a fix-loop node), so the
    card reads the cause from the stop's facts."""
    for t in failed:
        if _in_process(t) and (
            c := forge_mod.failure_cause(
                _task_log(db, work_item_id, node, t, "failed"),
                _task_forge_error(db, work_item_id, node, t, "failed"),
            )
        ):
            record = _task_forge_error(db, work_item_id, node, t, "failed") or {}
            auth = c == "forge_auth"
            sso = auth and forge_mod.safe_sso_url(record.get("sso_url"))
            who = auth and record.get("account") and record.get("source")
            facts = {
                "cause": c,
                **({"sso_url": sso} if sso else {}),
                **({"account": record["account"], "source": record["source"]} if who else {}),
            }
            return facts, record.get("reason") == "forbidden"
    return None, False


def _in_process_causes(db, work_item_id: str, node: ResolvedNode, failed: list) -> str:
    """ " — cause; cause" for the failed tasks Kraft runs itself, or "".

    A forge task's log is Kraft's own one-line account of why it failed, so it
    belongs on the card. An agent's, a subprocess's or the test-scope builtin's
    log is that tool's output -- the card names the task and the log button
    opens it."""
    causes = [
        c
        for t in failed
        if _in_process(t)
        # Only when the task has no `failed` session: a forge task that answered
        # `conflict` left that session instead, and its log carries git's
        # `rebase onto <base> failed:` line.
        and (
            c := _task_cause(db, work_item_id, node, t, "failed")
            or _task_cause(db, work_item_id, node, t, CONFLICT)
        )
    ]
    return f" — {'; '.join(causes)}" if causes else ""


def _failed_scopes(
    db, work_item_id: str, node: ResolvedNode, failed: list, launch: LaunchContext | None
) -> list[dict]:
    """The test scopes behind a failed changed-test-scope builtin, for its
    stop (`dispatch.failed_test_scopes`). Without them a red test stopped
    naming `test_changed_scopes [builtin]`, and the command, its scope and
    the session holding its output were nowhere a person looks first
    (R12a-03)."""
    repo_entry = launch.repo_entry if launch else None
    return [
        scope
        for t in failed
        if isinstance(t.task, BuiltinTask)
        and t.task.ref is BuiltinAction.VERIFY_CHANGED_TEST_SCOPES
        for scope in dispatch.failed_test_scopes(db, work_item_id, node.id, t.path, repo_entry)
    ]


def _scope_text(scope: dict) -> str:
    """One failed scope as its stop reason names it: "`npm test` (scope `**`,
    exit 1)"."""
    detail = []
    if scope.get("setup"):
        detail.append(f"setup of area `{scope['area']}`")
    elif "scope" in scope:
        detail.append(f"scope `{scope['scope']}`")
    if "exit_code" in scope:
        detail.append(f"exit {scope['exit_code']}")
    return f"`{scope['command']}`" + (f" ({', '.join(detail)})" if detail else "")


def _scope_facts(scopes: list[dict]) -> dict | None:
    """The stop's `facts` for a red test: the first failed scope's own keys,
    which the board's card and `kraft view logs` read, and every one of them
    under `failed_scopes` when more than one went red."""
    if not scopes:
        return None
    return {**scopes[0], **({"failed_scopes": scopes} if len(scopes) > 1 else {})}


async def _stop_for_config_error(
    db, work_item_id: str, node: ResolvedNode, failed: list[ResolvedTask]
) -> str:
    """A task that could not start stops for a human, and the stop names its
    cause (Task 4b: an unmapped forge target stops "for a human naming the
    target") rather than only pointing at the session log."""
    named = ", ".join(t.task.id for t in failed)
    causes = [c for t in failed if (c := _task_cause(db, work_item_id, node, t))]
    detail = "; ".join(causes) if causes else "see the session log"
    if causes and all(c.startswith(_acp_log.RAN_PREFIXES) for c in causes):
        # the session ran: it did not fail to start
        reason = f"{named} in node {node.id} stopped: {detail}"
    else:
        reason = f"could not start {named} in node {node.id}: {detail}"
    await db.write(
        lambda c: store.mark_needs_human(c, work_item_id, node.id, reason, kind=StopKind.CONFIG)
    )
    return "needs_human"


async def _stop_for_wait_timeout(
    db, work_item_id: str, node: ResolvedNode, timed_out: list[ResolvedTask]
) -> str:
    """An external wait ran out (`external-wait-timeout-needs-human`): a stop
    for a person naming the wait, never a failure for a fix loop."""
    named = ", ".join(t.path for t in timed_out)
    causes = [c for t in timed_out if (c := _task_cause(db, work_item_id, node, t, WAIT_TIMED_OUT))]
    reason = f"{named} timed out waiting" + (f": {'; '.join(causes)}" if causes else "")
    reason += _threads_hint(db, work_item_id, node, timed_out, WAIT_TIMED_OUT)
    # `cap`: a stop for a person naming the wait, never a failure -- NEEDS YOU,
    # not FAILED (`board.display_status`).
    await db.write(
        lambda c: store.mark_needs_human(c, work_item_id, node.id, reason, kind=StopKind.CAP)
    )
    return "needs_human"


async def _sentinel_stop(
    db,
    work_item_id: str,
    node: ResolvedNode,
    verdict: str,
    failed: list[ResolvedTask],
    budget: _policy.Budget,
) -> str | None:
    """The stop a non-failure verdict names, or None for `ok`/`failed`.

    One ladder for every outcome in this module -- a measurement, a recovery
    handler, a fix-loop repair, a conflict handler -- so no caller can forget a
    rung and let a rate limit or a wait read as a task failure (Kraft-jdkoq,
    the sibling of the CONFIG_ERROR fix that only one caller had).
    """
    if verdict == "paused":
        return "paused"
    if verdict == CONFIG_ERROR:
        return await _stop_for_config_error(db, work_item_id, node, failed)
    if verdict == CHECKOUT_REFUSED:
        # The after-task check (`inplace.check_task`) stops the item
        # itself; a refused take leaves its reason in a session's log.
        status = db.read(
            lambda c: c.execute(
                "SELECT status FROM work_items WHERE id = ?", (work_item_id,)
            ).fetchone()["status"]
        )
        if status == "needs_human":
            return "needs_human"
        # Never `stuck`: an escalation would take the checkout straight back.
        reason = "; ".join(_task_log(db, work_item_id, node, t).strip() for t in failed)
        await db.write(
            lambda c: store.mark_needs_human(
                c, work_item_id, node.id, reason, kind=StopKind.CHECKOUT
            )
        )
        return "needs_human"
    if verdict == RATE_LIMITED:
        return await stops.stop_for_rate_limit(db, work_item_id, node)
    if verdict == WAITING:
        return await stops.stop_for_waiting(db, work_item_id, node, failed)
    if verdict == WAIT_TIMED_OUT:
        return await _stop_for_wait_timeout(db, work_item_id, node, failed)
    if verdict == INFRA_STOP:
        return await stops.stop_for_infra(db, work_item_id, node)
    if verdict == TIME_CAPPED:
        return await stops.stop_for_time_cap(db, work_item_id, node)
    if verdict == READ_ONLY_VIOLATED:
        if _rejects_merges(node):
            # The write is a commit on the branch the merge pushes (the
            # straggler sweep's, or the agent's own): held at `restart_from`
            # before the stop, as after a repair's, or a retry here would
            # merge it unseen.
            row = db.read(
                lambda c: c.execute(
                    "SELECT * FROM work_items WHERE id = ?", (work_item_id,)
                ).fetchone()
            )
            await hold_merge_node(db, work_item_id, row, node, "read_only_violated")
        return await _read_only.stop(db, work_item_id, node.id)
    if verdict == UNREVIEWED_HEAD:
        return await _stop_unreviewed(db, work_item_id, node)
    if verdict == LANDED_UNREVIEWED:
        return await _stop_landed_unreviewed(db, work_item_id, node)
    if verdict == BUDGET:
        return await stops.stop_for_budget(db, work_item_id, node, budget)
    if verdict == REPAIR_DOUBTED:
        reason = _doubted_repair_reason(db, work_item_id, node, failed)
        # `stuck`, not `failed`: nothing failed, the repair doubts itself and a
        # person decides (`context.py`'s "a person decides").
        await db.write(
            lambda c: store.mark_needs_human(c, work_item_id, node.id, reason, kind=StopKind.STUCK)
        )
        return "needs_human"
    return None


def _doubted_repair_reason(db, work_item_id: str, node: ResolvedNode, doubted) -> str:
    doubts = "; ".join(dispatch.repair_doubts(db, work_item_id, node, doubted))
    return (
        f"a repair in node {node.id} finished with concerns, so the node "
        f"was not measured again: {doubts}"
    )


@dataclass(frozen=True)
class _Stuck:
    """A stop the node's recovery and fix loop could not advance past -- the
    one kind of stop its declared `escalation` task may still answer
    (`stuck-escalation-is-an-exec-node-control`). Carried back to `walk_node`
    unrecorded, so a successful escalation retries the node without the item
    ever reading `needs_human`.

    **The one definition of the stuck set** (Ruling 176): a task failed after
    recovery, an exhausted fix-loop cap, a stall, the judge's
    `stop_needs_human`, a node-level repair that finished with concerns in
    a node with no fix loop (Kraft-yi005), a fix round that changed nothing
    (Kraft-6rph9), and a forge task's rebase conflict in a fix-loop node
    (Kraft-e42v9) -- the places this is constructed. Automatic
    escalation answers these and nothing else: the node's declared escalation
    reads this value, and the generic `gates.auto_escalate_stuck` reads the
    `stuck` mark `_stop_stuck` records from it. One exception: when every
    failed task is a `ci.pipeline` wait, the stop is `escalatable=False`, goes
    straight to a person and is not marked stuck. Every other stop (config,
    budget, infra, a reviewer error, a wait timeout, a rate limit, a question)
    goes straight to a human under its own cause."""

    reason: str
    #: `kraft.vocab.StopKind` for the `needs_human` this becomes (Kraft UI v2 · B1).
    kind: StopKind
    capped: dict | None = None
    bundle: dict | None = None
    #: `stops.suggestion`: what the node's last session said to do next.
    suggested: dict | None = None
    #: A cap stop's `limit`, where an item override can raise it.
    limit: dict | None = None
    #: `store.mark_needs_human`'s `facts`: a red test's command and scope.
    facts: dict | None = None
    #: False for a stop that goes straight to a person: neither the node's
    #: `escalation` nor `gates.auto_escalate_stuck` answers it, and it is not
    #: marked `stuck`. A red `ci.pipeline`, which no agent can fix.
    escalatable: bool = True
    #: `_threads_hint`: ends the recorded reason, after any `_stop_stuck` adds, and
    #: stays out of the stuck escalation's prompt, which quotes `reason`.
    threads: str = ""


#: The round a stuck escalation's session is written under. Distinct from every
#: round a measurement, a repair (`_REPAIR_ROUND`) or a paid cycle uses, so its
#: session never reads as one of theirs.
_STUCK_ESCALATION_ROUND = -2


def _escalation_key(node: ResolvedNode) -> str:
    """The `retry_counters` key that bounds a node's stuck escalations. Built
    from the node id like `ci_infra:<node>`, so `store.clear_loop_counters`
    clears it on a `/retry` without being handed it."""
    return f"{node.id}.escalation"


async def _stop_stuck(db, work_item_id: str, node: ResolvedNode, stuck: _Stuck, extra="") -> str:
    reason = stuck.reason + extra + stuck.threads
    await db.write(
        lambda c: store.mark_needs_human(
            c,
            work_item_id,
            node.id,
            reason,
            stuck.capped,
            kind=stuck.kind,
            bundle=stuck.bundle,
            stuck=stuck.escalatable,
            suggested=stuck.suggested,
            limit=stuck.limit,
            facts=stuck.facts,
        )
    )
    return "needs_human"


async def _escalate_stuck(
    db,
    run_dirs,
    work_item_id: str,
    node: ResolvedNode,
    row,
    worktree,
    stuck: _Stuck,
    *,
    policy: _policy.Policy | None,
    launch: LaunchContext | None,
    budget: _policy.Budget,
) -> str:
    """Hand a stuck node to its declared `escalation` task, or to a human.

    `"retry"` when the escalation succeeded: the caller reruns the node from
    its first step with a fresh fix-loop budget
    (`successful-stuck-escalation-retries-the-node`). A failed or questioning
    escalation leaves the item for a human, carrying the original reason
    (`failed-or-questioning-stuck-escalation-needs-human`). Bounded by
    `policy.auto_escalate_stuck_cap` per node, counted until a `/retry` or a
    base-change restart clears it.

    On a merge node (`on_merge_rejected`) a commit is never rerun in place,
    which would merge it unseen: a successful escalation that moved the
    branch answers `ESCALATION_COMMITTED`, which `run_once` rewinds like a
    repaired drop, and any other ending holds the item at `restart_from`
    before its stop.
    """
    task = node.escalation
    if task is None or not stuck.escalatable:
        return await _stop_stuck(db, work_item_id, node, stuck)
    cap = policy.auto_escalate_stuck_cap if policy else _policy.DEFAULT_AUTO_ESCALATE_STUCK_CAP
    key = _escalation_key(node)
    counter = db.read(lambda c: store.read_counter(c, work_item_id, key))
    used = counter["count"] if counter is not None else 0
    if used >= cap:
        return await _stop_stuck(
            db, work_item_id, node, stuck, f" (stuck escalation spent: {used} of {cap})"
        )
    await db.write(lambda c: store.bump_counter(c, work_item_id, key, _policy.Cap(cap, 10**9)))
    await db.write(
        lambda c: events.append(
            c,
            work_item_id,
            EscalationEvent.STUCK_ESCALATION_STARTED,
            {"node_id": node.id, "task": task.path, "reason": stuck.reason, "attempt": used + 1},
        )
    )
    # The agent can commit and push: the threads' file names never reach it.
    told = stuck.reason + (f" {forge_mod.OPEN_THREADS_NOTE}" if stuck.threads else "")
    watched = _rejects_merges(node) and worktree is not None
    tips = _branch_tips(db, work_item_id, row, worktree) if watched else None
    status = await dispatch.dispatch_node(
        db,
        run_dirs,
        task,
        node,
        row,
        worktree,
        instruction_override=prompts.stuck_escalation_instruction(task, node, told),
        round=_STUCK_ESCALATION_ROUND,
        launch=launch,
        budget=budget,
    )
    await db.write(
        lambda c: events.append(
            c,
            work_item_id,
            EscalationEvent.STUCK_ESCALATION_FINISHED,
            {"node_id": node.id, "task": task.path, "status": status},
        )
    )
    committed = watched and _moved(tips, _branch_tips(db, work_item_id, row, worktree))
    if committed and status not in _ADVANCING:
        # Held before any stop below is written, as after a repair's commit.
        await hold_merge_node(db, work_item_id, row, node, "escalation_committed")
    if status == "paused":
        return "paused"
    if committed and status in _ADVANCING:
        return ESCALATION_COMMITTED
    if status in _ADVANCING:
        # A retried node is a fresh pass: the loop that got stuck must not
        # re-breach on the attempt count that stuck it. Only that counter --
        # the escalation's own bound is what keeps this from repeating.
        if node.fix_loop:
            await db.write(lambda c: store.delete_counter(c, work_item_id, _loop_key(node)))
        return "retry"
    if status == "needs_context":
        session = dispatch._latest_session(db, work_item_id, node, task)
        question = (
            _subprocess.read_question(Path(session["result_path"])) if session else None
        ) or "(no question given)"
        reason = f"needs_context: {question}"
        await db.write(
            lambda c: store.mark_needs_human(
                c, work_item_id, node.id, reason, kind=StopKind.QUESTION
            )
        )
        return "needs_human"
    cause = _task_cause(db, work_item_id, node, task, status)
    return await _stop_stuck(
        db,
        work_item_id,
        node,
        stuck,
        f" (stuck escalation {prompts.named_with_kind(task)} ended {status}"
        + (f": {cause}" if cause else "")
        + ")",
    )


def _conflicted_paths(worktree) -> list[str] | None:
    """The still-conflicted files in `worktree`, or None if git could not say."""
    out = _config.git_read(
        Path(worktree), "diff", "--name-only", "--diff-filter=U", expected_failure=True
    )
    return out.splitlines() if out is not None else None


def _conflict_files(db, work_item_id: str, node: ResolvedNode, conflicted) -> list[str]:
    """The files a forge task's forced rebase left unmerged, from its
    `conflict` session's log (`forge.run.CONFLICT_FILE_LINE`), in order, once."""
    prefix = forge_mod.run.CONFLICT_FILE_LINE
    found = [
        line.removeprefix(prefix).strip()
        for t in conflicted
        for line in _task_log(db, work_item_id, node, t, CONFLICT).splitlines()
        if line.startswith(prefix)
    ]
    return list(dict.fromkeys(f for f in found if f))


def _listed(files: list[str], most: int = 5) -> str:
    """`files` for a stop's reason: the first `most`, then how many more."""
    more = len(files) - most
    return ", ".join(files[:most]) + (f" and {more} more" if more > 0 else "")


def _unfinished_rebase(worktree, branch: str) -> str | None:
    """Why `worktree` is not a finished rebase of `branch` -- an operation
    still under way in its own git dir, or HEAD off the branch -- or None.
    The words are `forge.git`'s, which say how to recover without aborting.
    Never reached in place, whose own after-task check stops a rebase left
    under way in the person's checkout first, with no forced checkout."""
    try:
        # The branch named first: a paused rebase's way back is its checkout.
        _git.assert_no_operation(Path(worktree), branch=branch)
        _git.assert_on_branch(Path(worktree), branch)
    except _git.UnsafeWorktree as exc:
        return str(exc)
    return None


def _both_changed(worktree, old_base: str | None, new_base: str) -> list[str]:
    """The files both the base (`old_base` to `new_base`) and the item's
    branch (since `new_base`) changed: where a rebase conflict can be. Empty
    when either cannot be read.

    `-z`, unstripped: a path git would quote (non-ASCII, a quote) or one
    starting with a space reads as itself.
    `--no-renames`: a rename lists both its names, so a file one side renamed
    and the other changed is named by the old one; with rename detection, one
    side lists only the new name and the two never meet."""

    def changed(*revs: str) -> set[str] | None:
        out = _config.git_read(
            Path(worktree),
            "diff",
            "--name-only",
            "-z",
            "--no-renames",
            *revs,
            expected_failure=True,
            strip=False,
        )
        return None if out is None else {p for p in out.split("\0") if p}

    if not old_base:
        return []
    theirs = changed(old_base, new_base)
    ours = changed(new_base, "HEAD")
    if theirs is None or ours is None:
        return []
    return sorted(theirs & ours)


def _member_conflict(
    db, work_item_id: str, node: ResolvedNode, conflicted, excs
) -> _builtins.RebaseConflict | None:
    """A workspace member's rebase conflict: one raised among `excs`
    (`builtins.mr_rebase`), or one a `conflicted` forge task's forced rebase
    named in its `conflict` session's log (`forge.run.CONFLICT_MEMBER_LINE`,
    Kraft-4rz3o). A session holds at most one such line: writing it ends the
    session `conflict`, and only a `waiting` session is reused. None when the
    conflict is the root's, and when the line does not parse, which is logged."""
    raised = next((e for e in excs if isinstance(e, _builtins.RebaseConflict) and e.member), None)
    if raised is not None:
        return raised
    prefix = forge_mod.run.CONFLICT_MEMBER_LINE
    for task in conflicted:
        lines = _task_log(db, work_item_id, node, task, CONFLICT).splitlines()
        line = next((ln for ln in lines if ln.startswith(prefix)), None)
        if line is None:
            continue
        try:
            named = json.loads(line.removeprefix(prefix))
            rel, base, paths = named["member"], named["base"], tuple(named["paths"])
        except (ValueError, KeyError, TypeError) as exc:
            logger.warning(
                "%s: %s's conflict log names a member Kraft cannot read (%r); "
                "handing the conflict to the root's handler: %s",
                work_item_id,
                task.path,
                exc,
                line,
            )
            continue
        cause = _task_cause(db, work_item_id, node, task, CONFLICT) or "a rebase conflict"
        return _builtins.RebaseConflict(cause, paths, member=rel, base=base)
    return None


def _conflict_detail(db, work_item_id: str, node: ResolvedNode, conflicted, excs) -> str:
    """What git said about a conflict: a raised `RebaseConflict`'s message, or
    the first line of the conflicted task's own log."""
    return (
        "; ".join(
            [str(e) for e in excs if isinstance(e, _builtins.RebaseConflict)]
            + [c for t in conflicted if (c := _task_cause(db, work_item_id, node, t, CONFLICT))]
        )
        or "a rebase conflict"
    )


async def _refuse_in_place_rebase(
    db, run_dirs, work_item_id: str, node: ResolvedNode, row, worktree, new_base: str, base: str
) -> str | None:
    """The stop, if any, before a handler is sent to rebase onto `new_base` in
    a person's own checkout.

    The handler's own `git rebase` there skips the guard Kraft's rebase has:
    refused before it is dispatched, after the take, so the item's branch's
    ignore rules are the ones read. A refused take is the handler's to report,
    from its own; a pause that landed meanwhile ends the walk paused, as a
    task's take does."""
    try:
        await inplace.take(db, run_dirs, row, attachments=entry.attachments_of(row), walk=True)
    except inplace.NotRunning:
        return "paused"
    except inplace.CheckoutRefused:
        pass
    try:
        await asyncio.to_thread(
            inplace.refuse_ignored,
            Path(worktree),
            f"refs/heads/{store.branch_for(row)}",
            new_base,
            base,
        )
    except inplace.CheckoutRefused as exc:
        await inplace.stop_refused(db, work_item_id, node.id, exc)
        return "needs_human"
    return None


async def _resolve_conflict(
    db,
    run_dirs,
    work_item_id: str,
    node: ResolvedNode,
    row,
    worktree,
    conflicted: list[ResolvedTask],
    detail: str,
    *,
    steer: Steer | None,
    launch: LaunchContext | None,
    budget: _policy.Budget,
    round: int,
    loop_severities: frozenset[str],
    member: _builtins.RebaseConflict | None = None,
) -> str:
    """Run the node's `on_base_changed.on_conflict` handler over a conflict.

    Believed only when the worktree now sits on origin's current tip, the
    same check the legacy resolver made: an agent reporting success without
    finishing the rebase has not resolved anything, nor one that got there
    by dropping the item's commits (`_lost_commits`, Kraft-0w6hn). Those are
    read against where the item's branch forked from the new base, not the
    recorded `base_ref`, which can be unreachable. A resolution that moved
    the base is a base change, so this answers `CONFLICT_RESOLVED` and
    `run_once` restarts the declared span
    (`resolved-conflict-restarts-from-base-change-target`), reopening the
    span's approved gates.

    A workspace member's conflict (`member`) goes to the same handler, briefed
    on and checked in the member's checkout (`_resolve_member_conflict`,
    Kraft-uf9ul).
    """
    if _lent(node) and steer:
        # The person's steer is for the node they retried, not for a resolver
        # they never named: it waits for the rerun, or on the item if the
        # resolver stops, as at the door.
        result = await _resolve_conflict(
            db,
            run_dirs,
            work_item_id,
            node,
            row,
            worktree,
            conflicted,
            detail,
            steer=None,
            launch=launch,
            budget=budget,
            round=round,
            loop_severities=loop_severities,
            member=member,
        )
        if result != CONFLICT_RESOLVED:
            text = steer.take()
            await db.write(lambda c: store.set_steer(c, work_item_id, text))
        return result
    if member is not None:
        return await _resolve_member_conflict(
            db,
            run_dirs,
            work_item_id,
            node,
            row,
            worktree,
            conflicted,
            member,
            steer=steer,
            launch=launch,
            budget=budget,
            round=round,
            loop_severities=loop_severities,
        )
    before_conflicted = _conflicted_paths(worktree)
    old_base = dispatch._current_base_ref(db, work_item_id)
    try:
        base = await _builtins.base_branch(db, work_item_id, Path(row["repo"]))
        new_base = await _builtins.upstream_head(Path(row["repo"]), base)
    except _builtins.BaseBranchMissing as exc:
        # No base to resolve onto: a person has to say where this item goes.
        reason = f"the conflict in node {node.id} cannot be resolved: {exc}"
        await db.write(
            lambda c: store.mark_needs_human(c, work_item_id, node.id, reason, kind=StopKind.CONFIG)
        )
        return "needs_human"
    if store.is_in_place(row) and new_base is not None:
        refused = await _refuse_in_place_rebase(
            db, run_dirs, work_item_id, node, row, worktree, new_base, base
        )
        if refused is not None:
            return refused
    # The item's work before the handler, which its rebase must keep
    # (Kraft-0w6hn), and where it forks from the base it is rebased onto.
    old_tip = _config.git_read(
        Path(worktree), "rev-parse", f"refs/heads/{store.branch_for(row)}", expected_failure=True
    )
    fork = (
        old_tip
        and new_base
        and _config.git_read(Path(worktree), "merge-base", old_tip, new_base, expected_failure=True)
    )
    note = prompts.rebase_resolve_note(
        worktree,
        store.branch_for(row),
        old_base or "(unknown)",
        new_base or "(unknown)",
        detail,
        entry.attachments_of(row),
        in_place=store.is_in_place(row),
    )
    verdict, failed, _excs = await dispatch.run_recovery(
        db,
        run_dirs,
        work_item_id,
        node,
        row,
        worktree,
        handler=node.on_conflict,
        scope="conflict",
        failed=conflicted,
        note=note,
        steer=steer,
        launch=launch,
        budget=budget,
        measured_round=round,
        round=round,
        loop_severities=loop_severities,
    )
    stop = await _sentinel_stop(db, work_item_id, node, verdict, failed, budget)
    if stop is not None:
        return stop
    if verdict == "ok" and (unfinished := _unfinished_rebase(worktree, store.branch_for(row))):
        # A rebase paused on its conflict leaves HEAD detached on the new base,
        # which the ancestry check below would take for a finished one
        # (Kraft-bih7g). Kraft never finishes or aborts it: a worker can plant one.
        reason = (
            f"the conflict handler in node {node.id} reported success but left the "
            f"rebase unfinished: {unfinished}"
        )
        kind = StopKind.CONFLICT
    elif verdict == "ok":
        moved = new_base is not None and (
            _config.git_read(
                Path(worktree),
                "merge-base",
                "--is-ancestor",
                new_base,
                "HEAD",
                expected_failure=True,
            )
            is not None
        )
        if moved and (lost := _lost_commits(Path(worktree), fork, old_tip, new_base)):
            # A handler that reset the branch onto the base, or dropped a
            # commit, rebased nothing: the item's work is gone.
            reason = (
                f"the conflict handler in node {node.id} rebased onto {new_base} without the "
                f"item's commits {_listed(lost)}: {detail}"
            )
        elif moved and new_base != old_base:
            # Recorded for the final review, which names every resolution
            # since a person last approved it (Kraft-1l7se).
            resolved = {
                "node_id": node.id,
                "files": _both_changed(worktree, old_base, new_base),
                "lent": _lent(node),
            }

            def record(c):
                store.set_base_ref(c, work_item_id, new_base)
                events.append(c, work_item_id, ChainEvent.REBASE_CONFLICT_RESOLVED, resolved)

            await db.write(record)
            return CONFLICT_RESOLVED
        else:
            reason = (
                f"the conflict handler in node {node.id} finished without rebasing onto "
                f"{new_base or 'the upstream tip'}: {detail}"
            )
        kind = StopKind.CONFLICT
    elif (question := dispatch.needs_context_question(db, work_item_id, node, round)) is not None:
        # The handler judged that what landed upstream changes what this item
        # is for, and asked: the question is the stop.
        reason = f"needs_context: {question}"
        kind = StopKind.QUESTION
    else:
        reason = f"the conflict handler in node {node.id} could not resolve it: {detail}"
        kind = StopKind.CONFLICT
    facts = None
    if kind == StopKind.CONFLICT:
        after_conflicted = _conflicted_paths(worktree)
        if before_conflicted is not None and after_conflicted is not None:
            facts = {
                "resolved": sorted(set(before_conflicted) - set(after_conflicted)),
                "unresolved": after_conflicted,
            }
    await db.write(
        lambda c: store.mark_needs_human(c, work_item_id, node.id, reason, kind=kind, facts=facts)
    )
    return "needs_human"


def _member_files(member: _builtins.RebaseConflict) -> list[str]:
    """The files git left unmerged in member `member.member`, given from the
    item's checkout (`<mount>/<path>`), as a conflict stop's facts name them."""
    return [f"{member.member}/{p}" for p in member.paths]


def _member_stopped(member: _builtins.RebaseConflict, node_id: str) -> str:
    """A member's conflict stop's opening: the member, the node, its files."""
    files = _member_files(member)
    return f"a rebase conflict in workspace member {member.member} stopped node {node_id}" + (
        f", in {_listed(files)}" if files else ""
    )


def _member_advice(rel: str, branch: str, base: str | None) -> str:
    """What a person does about member `rel`'s conflict: rebase there, onto its own base."""
    onto = f" onto origin/{base}" if base else ""
    return f"Rebase {branch} in {rel}{onto}, resolve it and commit, then retry."


def _member_note(member: _builtins.RebaseConflict, sub: Path, branch: str, base: str, tip) -> str:
    """What git said about member `member.member`'s conflict, and where the
    handler, launched in the root, has to work instead (Kraft-uf9ul)."""
    files = ", ".join(member.paths) or "(git named none)"
    return (
        f"{member}\n\n"
        f"This conflict is in workspace member {member.member}, not in the root: its own "
        f"repository, checked out at {sub} on branch {branch}. Run every git command there "
        f"(`cd {sub}`), and rebase onto the member's own base origin/{base}"
        f" ({tip or 'unknown'}), not the root's. Files git left unmerged in the member: {files}. "
        "Leave the root's pointer to the member alone: Kraft commits it."
    )


#: One commit's identity for `_lost_commits`, which a rebase keeps even when a
#: resolved conflict changes its patch.
_IDENTITY = "%an%x1f%ae%x1f%at%x1f%B%x1e"


def _lost_commits(repo: Path, old_base, old_tip, new_base) -> list[str]:
    """The subjects of the item's commits `old_base..old_tip` in `repo`, the
    root's worktree or a workspace member's checkout, that its HEAD no longer
    has (Kraft-uf9ul, Kraft-0w6hn): no commit reachable from HEAD with the
    same patch (`git cherry`, which also clears a commit the new base already
    carried), and none in `new_base..HEAD` with the same author, date and
    message that touches the same files, as a rebase that resolved a conflict
    in it leaves it. A handler that reset the branch to its base keeps none,
    nor one that recommitted a message without its changes. One that git
    cannot compare keeps none either: unknown is never kept."""
    unknown = ["(Kraft could not read the item's commits)"]
    if not (old_base and old_tip and new_base):
        return unknown
    cherry = _config.git_read(repo, "cherry", "HEAD", old_tip, old_base, expected_failure=True)
    since = _config.git_read(repo, "rev-list", f"{new_base}..HEAD", expected_failure=True)
    if cherry is None or since is None:
        return unknown
    have = {_kept_as(repo, sha) for sha in since.split()}
    lost = []
    for sha in (ln[2:] for ln in cherry.splitlines() if ln.startswith("+ ")):
        if _kept_as(repo, sha) not in have:
            lost.append(_config.git_read(repo, "log", "-1", "--format=%h %s", sha))
    return lost


def _kept_as(repo: Path, sha: str) -> tuple[str, frozenset[str]]:
    """Commit `sha`'s identity and the files it touches in `repo`: a resolved
    conflict changes its patch but neither of these."""
    ident = _config.git_read(repo, "log", "-1", f"--format={_IDENTITY}", sha)
    files = _config.git_read(
        repo, "diff-tree", "--no-commit-id", "--name-only", "-r", "-z", "--root", sha
    )
    return ident.strip().removesuffix("\x1e").strip(), frozenset(filter(None, files.split("\0")))


async def _resolve_member_conflict(
    db,
    run_dirs,
    work_item_id: str,
    node: ResolvedNode,
    row,
    worktree,
    conflicted: list[ResolvedTask],
    member: _builtins.RebaseConflict,
    *,
    steer: Steer | None,
    launch: LaunchContext | None,
    budget: _policy.Budget,
    round: int,
    loop_severities: frozenset[str],
) -> str:
    """`_resolve_conflict` for a workspace member's conflict (Kraft-uf9ul):
    the same handler, briefed on the member -- its checkout, the item's branch
    there, its own base `origin/<sub_base>` and the files git left unmerged --
    and believed only when the member holds a finished rebase onto that base:
    no git operation under way, HEAD on the item's branch, the base contained.
    The handler still runs in the root, whose launch mounts every member.

    Resolved, the root's gitlink is repointed at the member's rebased head and
    committed (`builtins.repoint_member`), and `rebase_conflict_resolved`
    names the member; `base_ref` is the root's and stays. Any other end stops
    for a person, naming the member and its own base."""
    rel, branch = member.member, store.branch_for(row)
    files = _member_files(member)
    stopped = _member_stopped(member, node.id)

    def advice(base: str | None) -> str:
        return _member_advice(rel, branch, base)

    async def stop(reason: str, kind=StopKind.CONFLICT, left: list[str] | None = None) -> str:
        # What the handler left unmerged in the member, when it left a rebase
        # under way; otherwise every file git named, none of them resolved.
        facts = None
        if kind == StopKind.CONFLICT:
            unresolved = [f"{rel}/{p}" for p in left] if left else files
            facts = {
                "resolved": [f for f in files if f not in unresolved],
                "unresolved": unresolved,
            }
        await db.write(
            lambda c: store.mark_needs_human(
                c, work_item_id, node.id, reason, kind=kind, facts=facts
            )
        )
        return "needs_human"

    sub = _builtins.member_checkout(db, work_item_id, rel)
    if sub is None:
        if steer:
            text = steer.take()
            await db.write(lambda c: store.set_steer(c, work_item_id, text))
        return await stop(
            f"{stopped}; Kraft has no checkout of the member to brief a conflict handler on: "
            f"{member}. {advice(member.base)}"
        )
    try:
        base = member.base or await _builtins.base_branch(db, work_item_id, sub, member=True)
        new_base = await _builtins.upstream_head(sub, base)
    except _builtins.BaseBranchMissing as exc:
        return await stop(f"{stopped}; it cannot be resolved: {exc}", kind=StopKind.CONFIG)
    old_base = new_base and _config.git_read(
        sub, "merge-base", "HEAD", new_base, expected_failure=True
    )
    # The item's work in the member before the handler, which its rebase must keep.
    old_tip = _config.git_read(sub, "rev-parse", f"refs/heads/{branch}", expected_failure=True)
    note = prompts.rebase_resolve_note(
        sub,
        branch,
        old_base or "(unknown)",
        new_base or "(unknown)",
        _member_note(member, sub, branch, base, new_base),
        entry.attachments_of(row),
    )
    verdict, failed, _excs = await dispatch.run_recovery(
        db,
        run_dirs,
        work_item_id,
        node,
        row,
        worktree,
        handler=node.on_conflict,
        scope="conflict",
        failed=conflicted,
        note=note,
        steer=steer,
        launch=launch,
        budget=budget,
        measured_round=round,
        round=round,
        loop_severities=loop_severities,
    )
    sentinel = await _sentinel_stop(db, work_item_id, node, verdict, failed, budget)
    if sentinel is not None:
        return sentinel
    try:
        # Host git is about to read the member and commit in the root after
        # an agent ran there: the guard the straggler sweep's commit passes.
        stops.refuse_planted_repos(row, launch, Path(worktree))
    except RuntimeError as exc:
        return await stop(f"{stopped}; Kraft will not read the member after its handler: {exc}")
    left = _conflicted_paths(sub)
    if verdict != "ok":
        question = dispatch.needs_context_question(db, work_item_id, node, round)
        if question is not None:
            return await stop(f"needs_context: {question}", kind=StopKind.QUESTION)
        return await stop(
            f"{stopped}; the conflict handler could not resolve it: {member}. {advice(base)}",
            left=left,
        )
    if unfinished := _unfinished_rebase(sub, branch):
        return await stop(
            f"{stopped}; the conflict handler reported success but left the rebase in "
            f"{rel} unfinished: {unfinished} {advice(base)}",
            left=left,
        )
    contained = new_base is not None and (
        _config.git_read(
            sub, "merge-base", "--is-ancestor", new_base, "HEAD", expected_failure=True
        )
        is not None
    )
    # A member already on its base before the handler (the merge's clean rebase the forge
    # still reads as conflicting, Kraft-3stmj) passes every check below untouched: as the
    # root's must move its base, the member's HEAD must move, or nothing was resolved.
    moved = _config.git_read(sub, "rev-parse", "HEAD", expected_failure=True) != old_tip
    if not (contained and moved):
        return await stop(
            f"{stopped}; the conflict handler finished without rebasing {rel} onto "
            f"origin/{base}: {member}. {advice(base)}"
        )
    if lost := _lost_commits(sub, old_base, old_tip, new_base):
        return await stop(
            f"{stopped}; the conflict handler left {rel} on origin/{base} without the "
            f"item's commits {_listed(lost)}. {advice(base)}"
        )
    try:
        root_base = await _builtins.base_branch(db, work_item_id, Path(row["repo"]))
        _builtins.repoint_member(Path(worktree), sub, rel, branch, base, root_base)
    except RuntimeError as exc:
        return await stop(
            f"{stopped}; the conflict handler rebased {rel}, but Kraft could not repoint "
            f"the root at it: {exc} {advice(base)}"
        )
    # Recorded for the final review, which names every resolution since a
    # person last approved it (Kraft-1l7se).
    resolved = {"node_id": node.id, "files": files, "lent": _lent(node), "member": rel}
    await db.write(
        lambda c: events.append(c, work_item_id, ChainEvent.REBASE_CONFLICT_RESOLVED, resolved)
    )
    return CONFLICT_RESOLVED


#: `<node>.on_merge_rejected`'s bound when policy.yaml's `loops:` does not name
#: it. Never the policy's `default`: its one-hour wall clock would run out
#: while the reopened `final_review` waits for a person.
MERGE_REJECTED_CAP = _policy.Cap(attempts=3, wall_clock_s=604800)

#: How far back one page reads looking for a node's latest drop.
_DROP_PAGE = 200


def _answering_nodes(nodes, node_id: str) -> frozenset[str]:
    """The nodes whose entry answers a drop of `node_id`: those at or before
    the chain's first `chain_finalized` gate ahead of it (the person's final
    review), or, with none, the last gate ahead of it, the gate included -- a
    walk through them comes back to the merge past that gate, which shows a
    person the head again. Never the dropped node itself, nor a node between
    that gate and it: a retry there, or a failed start that entered the node,
    would reach the forge with the rejected head no person saw, even past a
    later gate an agent answers. With no gate ahead of it, every earlier
    node."""
    at = next(i for i, n in enumerate(nodes) if n.id == node_id)
    gates = [i for i in range(at) if isinstance(nodes[i].node, GateNode)]
    final = next((i for i in gates if nodes[i].node.chain_finalized), None)
    gate = final if final is not None else max(gates, default=at - 1)
    return frozenset(n.id for n in nodes[: gate + 1])


def _answers_a_drop(event, node_id: str, answering: frozenset[str]) -> bool:
    """Whether `event` answers an earlier drop of `node_id`: one of the
    `answering` nodes entered (`_answering_nodes`), or the drop's own span
    restarted. A retry or resume of the dropped node itself, or a poller's
    relaunch of it, answers nothing: they come back to the drop."""
    if event["type"] == ChainEvent.NODE_STARTED:
        return event["payload"].get("node_id") in answering
    return (
        event["type"] == ChainEvent.MERGE_REJECTION_RESTART
        and event["payload"].get("node_id") == node_id
    )


def _drop_scan(
    c, work_item_id: str, node_id: str, answering: frozenset[str] | None = None
) -> tuple[dict | None, bool]:
    """The newest `merge_queue_dropped` the forge's merge handler recorded for
    `node_id` -- why the train or queue rejected the merge request, and the
    head Kraft's forced rebase left (`adapters.forge.run._merge_dropped`) --
    and whether a merge-rejection repair of `node_id` started after it
    (`dispatch.run_recovery`'s `node_recovery_started`). Given `answering`,
    None once anything answered the drop since (`_answers_a_drop`)."""
    before = 2**63 - 1
    repaired = False
    while True:
        page = events.read_before(c, before, work_item_id, limit=_DROP_PAGE)
        for event in reversed(page):
            payload = event["payload"]
            if event["type"] == ForgeEvent.MERGE_QUEUE_DROPPED:
                if payload.get("node_id") == node_id:
                    return payload, repaired
                continue
            if answering is None:
                continue
            if _answers_a_drop(event, node_id, answering):
                return None, False
            if (
                event["type"] == ChainEvent.NODE_RECOVERY_STARTED
                and payload.get("node_id") == node_id
                and payload.get("scope") == "merge_rejected"
            ):
                repaired = True
        if len(page) < _DROP_PAGE:
            return None, False
        before = page[0]["seq"]


def _latest_drop(c, work_item_id: str, node_id: str) -> dict | None:
    """The newest drop of `node_id`, answered or not (`_drop_scan`)."""
    return _drop_scan(c, work_item_id, node_id)[0]


def _branch_tip(checkout, row) -> str | None:
    """The item's branch tip in `checkout` (`reviewed_head.branch_tip`)."""
    return reviewed_head.branch_tip(checkout, store.branch_for(row))


#: Everything a later merge could push (`reviewed_head.tips`).
_branch_tips = reviewed_head.tips


def _moved(before: dict, after: dict) -> bool:
    """Whether anything a merge would push moved between two `_branch_tips`
    reads, a tip git could not read included (`reviewed_head.unchanged`)."""
    return not reviewed_head.unchanged(before, after)


def _unanswered_drop(
    db, work_item_id: str, node: ResolvedNode, row
) -> tuple[dict, list[ResolvedTask], bool] | None:
    """The drop a node's merge task is still standing on: its latest session
    ended `merge_rejected` and nothing answered the drop since. With the tasks
    it rejected and whether a repair started after it. None otherwise."""
    if not isinstance(node.node, ExecNode):
        return None
    own = {t.path: t for step in node.steps for t in step.tasks}
    latest = db.read(lambda c: store.latest_session_per_task(c, work_item_id, node.id, list(own)))
    rejected = [own[r["hook_point"]] for r in latest if r["status"] == MERGE_REJECTED]
    if not rejected:
        return None
    answering = _answering_nodes(chain_of(row).chain.nodes, node.id)
    drop, repaired = db.read(lambda c: _drop_scan(c, work_item_id, node.id, answering))
    return None if drop is None else (drop, rejected, repaired)


def _dropped_member(db, work_item_id: str, drop: dict) -> Path | None:
    """The workspace member checkout whose merge request was dropped, or None
    for the item's own repository (or a workspace root). A member is its own
    source repository, so the drop names its checkout (`work_item_repos`)."""
    if not drop.get("repo"):
        return None
    dropped = Path(drop["repo"])
    return next(
        (
            Path(r["path"])
            for r in db.read(lambda c: store.repos_for(c, work_item_id))
            if r["role"] == "submodule" and Path(r["path"]) == dropped
        ),
        None,
    )


async def _hold_at_restart(
    db, work_item_id: str, nodes, index: int, restart_from: str, reason: str = "merge_rejected"
) -> None:
    """A stop after the merge-rejection repair changed the head: reopen the
    approved gates between `restart_from` and node `index`, and stand the item
    at `restart_from`, so whatever walks it next -- a resume, a poller, a
    retry's default target -- goes back through them. Left where it stood,
    the next entry into the merge node would merge code no gate saw. `reason`
    is what a reopened gate says."""
    target = next(j for j, n in enumerate(nodes) if n.id == restart_from)

    def hold(c) -> None:
        _reopen_gates(c, work_item_id, nodes, range(target, index), reason)
        # The span will run again from scratch, as after a rewind: a fresh fix-loop
        # budget for it (Kraft-s7c04.25). No seeded note, unlike a rewind: the only
        # place a stop keeps one is `pending_steer_context`, which every later door
        # reads as a person's steer and which may already hold a person's own.
        _clear_span_counters(c, work_item_id, nodes[target : index + 1])
        store.stand_at(c, work_item_id, restart_from)

    await db.write(hold)


def _rejects_merges(node: ResolvedNode) -> bool:
    """Whether `node` declares `on_merge_rejected`: a merge node whose next
    measure merges whatever its branch holds, and which names where a change
    no gate saw must go back to (`restart_from`)."""
    return isinstance(node.node, ExecNode) and node.node.on_merge_rejected is not None


async def hold_merge_node(
    db, work_item_id: str, row, node: ResolvedNode, reason: str = "merge_rejected"
) -> str:
    """`_hold_at_restart` for merge node `node` of `row`'s chain, at its
    `on_merge_rejected.restart_from`, which it returns."""
    nodes = chain_of(row).chain.nodes
    index = next(j for j, n in enumerate(nodes) if n.id == node.id)
    restart_from = node.node.on_merge_rejected.restart_from
    await _hold_at_restart(db, work_item_id, nodes, index, restart_from, reason)
    return restart_from


def _unreviewed_reason(
    node_id: str, refusal: dict, member: bool, final: str, target, branch: str = ""
) -> str:
    """The stop a refused merge (`merge_refused_unreviewed`) leaves: the local
    branch was not the head the final review approved, or (`source: "forge"`)
    the forge holds a head Kraft did not push."""
    where = f" in {Path(refusal['repo']).name}" if member else ""
    current = refusal.get("current")
    reviewed = refusal.get("reviewed")
    back = f"back through {final}" + (f" from {target}" if target and target != final else "")
    if refusal.get("source") == "forge":
        if refusal.get("fast_forwarded"):
            return (
                f"node {node_id} did not merge: a commit was pushed to the merge request{where} "
                "after the review; it is now on the item's branch for you to review; "
                f"a retry takes it {back}"
            )
        at = f" (it is at {current[:12]})" if current else ""
        return (
            f"node {node_id} did not merge: the forge holds commits{where} that Kraft did not "
            f"push and the item's branch does not have{at}, after the review. Kraft will not "
            f"overwrite them: pull them into the item's worktree (git pull --rebase origin "
            f"{branch or 'the item branch'}) or drop them from the merge request; "
            f"a retry takes it {back}"
        )
    now = f"is at {current[:12]}" if current else "has a tip git could not read"
    approved = (
        f"not at {reviewed[:12]}, the head {final} approved"
        if reviewed
        else f"and {final} approved no head for it"
    )
    return (
        f"node {node_id} did not merge: the branch{where} {now}, {approved}; "
        f"a retry takes it {back}"
    )


async def _stop_unreviewed(db, work_item_id: str, node: ResolvedNode) -> str:
    """The merge in `node` refused a head the final review did not approve
    (`kraft.reviewed_head`). The item is held where that review comes round
    again -- the node's `on_merge_rejected.restart_from`, or the final gate
    itself -- with the approved gates between reopened, and stops for a
    person naming the change. Never a rewind of Kraft's own: something no
    earlier guard caught wrote the branch, and a person looks before any agent
    runs on it."""
    row = db.read(
        lambda c: c.execute("SELECT * FROM work_items WHERE id = ?", (work_item_id,)).fetchone()
    )
    nodes = chain_of(row).chain.nodes
    index = next(i for i, n in enumerate(nodes) if n.id == node.id)
    final = next(
        (
            i
            for i in range(index)
            if isinstance(nodes[i].node, GateNode) and nodes[i].node.chain_finalized
        ),
        None,
    )
    if _rejects_merges(node):
        target = node.node.on_merge_rejected.restart_from
    else:
        target = nodes[final].id if final is not None else None
    if target is not None:
        # Held before the stop is written: a crash between the two leaves the
        # item before the final review, never stopped on the merge.
        await _hold_at_restart(db, work_item_id, nodes, index, target, "unreviewed_change")
    raw = db.read(
        lambda c: c.execute(
            "SELECT payload FROM events WHERE work_item_id = ? AND type = ? "
            "ORDER BY seq DESC LIMIT 1",
            (work_item_id, ForgeEvent.MERGE_REFUSED_UNREVIEWED),
        ).fetchone()
    )
    refusal = json.loads(raw["payload"]) if raw else {"repo": "", "current": None}
    members = db.read(lambda c: store.repos_for(c, work_item_id))
    member = any(
        r["role"] == "submodule" and reviewed_head.same_checkout(r["path"], refusal["repo"])
        for r in members
    )
    reason = _unreviewed_reason(
        node.id,
        refusal,
        member,
        nodes[final].id if final is not None else "the final review",
        target,
        store.branch_for(row),
    )
    await db.write(
        lambda c: store.mark_needs_human(c, work_item_id, node.id, reason, kind=StopKind.FAILED)
    )
    return "needs_human"


async def _stop_landed_unreviewed(db, work_item_id: str, node: ResolvedNode) -> str:
    """The forge merged a head the final review did not approve
    (`merge_landed_unreviewed`). Nothing can be held or rewound: the code is on
    the base branch, so no rewind, no fix loop, no escalation -- a stop for a
    person naming both heads. `kraft item complete` accepts what landed, and
    `kraft item skip` on the merge node goes on to what follows it."""
    row = db.read(
        lambda c: c.execute("SELECT * FROM work_items WHERE id = ?", (work_item_id,)).fetchone()
    )
    raw = db.read(
        lambda c: c.execute(
            "SELECT payload FROM events WHERE work_item_id = ? AND type = ? "
            "ORDER BY seq DESC LIMIT 1",
            (work_item_id, ForgeEvent.MERGE_LANDED_UNREVIEWED),
        ).fetchone()
    )
    landed = json.loads(raw["payload"]) if raw else {}
    snapshot = store.materialized_chain_of(row)
    base = (snapshot.target.base_branch if snapshot is not None else None) or "the base branch"
    merged, reviewed = landed.get("merged_head") or "", landed.get("reviewed") or ""
    reason = (
        f"node {node.id}: the forge merged {merged[:12] or 'a head Kraft could not read'}, "
        f"not {reviewed[:12] or 'the head'} the final review approved; "
        f"check what landed on {base}. `kraft item complete --reason` accepts it, "
        "`kraft item skip` goes on to what follows the merge"
    )
    await db.write(
        lambda c: store.mark_needs_human(c, work_item_id, node.id, reason, kind=StopKind.FAILED)
    )
    return "needs_human"


def merge_node_of(row) -> ResolvedNode | None:
    """The node `row` stands on, when it declares `on_merge_rejected`."""
    try:
        nodes = chain_of(row).chain.nodes
    except LookupError:
        return None
    node = next((n for n in nodes if n.id == row["current_node_id"]), None)
    return node if node is not None and _rejects_merges(node) else None


def merge_node_tips(db, work_item_id: str, row, worktree) -> dict | None:
    """Before an escalation turn (`escalate.dispatch`) on an item standing on
    a merge node that declares `on_merge_rejected`: that node's id and the
    branch tips a later merge would push, for `hold_after_escalation` to
    compare once the turn is over. None on any other node."""
    node = merge_node_of(row)
    if node is None:
        return None
    return {"node_id": node.id, "tips": _branch_tips(db, work_item_id, row, worktree)}


async def hold_after_escalation(db, run_dirs, work_item_id: str, evts) -> str | None:
    """After an escalation turn in `evts` -- Kraft's automatic one or a
    person's -- that ran on a merge node (`merge_node_tips`, carried on its
    `escalation_message`): when the branch tips moved, the
    `on_merge_rejected.restart_from` its retry must start at, never the merge
    node, which would merge the turn's commit unseen. An item still standing
    on that node is held there first (`_hold_at_restart`), so a person's
    retry later starts there too. None when no such turn moved anything."""
    seen = next(
        (
            e["payload"]["merge_node"]
            for e in evts
            if e["type"] == EscalationEvent.ESCALATION_MESSAGE and e["payload"].get("merge_node")
        ),
        None,
    )
    if seen is None:
        return None
    row = db.read(
        lambda c: c.execute("SELECT * FROM work_items WHERE id = ?", (work_item_id,)).fetchone()
    )
    if row is None or row["status"] in ENDED:
        # Abandoned, cancelled or completed while the turn ran: nothing is
        # left to merge, and nothing may be written over the ending.
        return None
    try:
        nodes = chain_of(row).chain.nodes
    except LookupError:
        return None
    node = next((n for n in nodes if n.id == seen["node_id"]), None)
    if node is None or not _rejects_merges(node):
        return None
    worktree = inplace.item_folder(run_dirs, row)
    if not _moved(seen["tips"], _branch_tips(db, work_item_id, row, worktree)):
        return None
    if row["current_node_id"] == node.id:
        await hold_merge_node(db, work_item_id, row, node, "escalation_committed")
    return node.node.on_merge_rejected.restart_from


def retries_past(row, named: str, restart_from: str) -> bool:
    """Whether a retry of `named` -- a node, step or task path of `row`'s
    chain -- would start after `restart_from`, past the gates a held commit
    goes back through (`hold_after_escalation`). A node the chain does not
    have counts as past it."""
    order = [n.id for n in chain_of(row).chain.nodes]
    node = named.split(PATH_SEPARATOR)[0]
    return node not in order or order.index(node) > order.index(restart_from)


def _unrepaired_drop(node: ResolvedNode, drop: dict) -> str | None:
    """Why nothing may repair `drop`, as the stop says it, or None when the
    node's `on_merge_rejected` repair answers it. A drop with no policy, or
    one taken off by hand or for a reason the forge did not say (cause
    `other`), is a person's: Kraft never re-queues a merge request on its own."""
    which = "queue" if drop.get("kind") == "queue" else "train"
    why = drop.get("reason") or "no reason given"
    if not (isinstance(node.node, ExecNode) and node.node.on_merge_rejected):
        because = "the node declares no on_merge_rejected"
    elif drop.get("cause") == "other":
        because = "it was taken off by hand or for a reason Kraft cannot read"
    else:
        return None
    return (
        f"dropped from the merge {which} in node {node.id}: {why}; {because}; "
        "Kraft never re-queues a merge request on its own"
    )


async def _repair_merge_rejection(
    db,
    run_dirs,
    work_item_id: str,
    node: ResolvedNode,
    row,
    worktree,
    failed: list[ResolvedTask],
    *,
    policy: _policy.Policy | None,
    steer: Steer | None,
    launch: LaunchContext | None,
    budget: _policy.Budget,
    round: int,
    loop_severities: frozenset[str],
) -> str:
    """Answer a merge train's or queue's drop with the node's
    `on_merge_rejected` repair, and say how `run_once` rewinds. A drop
    nothing may repair -- no policy, or cause `other` -- stops for a person
    first (`_unrepaired_drop`).

    A rewind the node's `<node>.on_merge_rejected` cap would refuse stops
    first, before any agent runs: a repair's commit with no rewind after it
    would reach the forge unseen. A conflict Kraft's own forced rebase already
    cleared needs no agent: `MERGE_REWIND`. Anything else goes to the repair,
    which must commit: a head the train already rejected would only be
    rejected again, so a repair that changed nothing stops for a person, as one
    that failed does. A repair that committed answers `MERGE_REPAIRED`. Any
    stop after the repair changed the head holds the item at `restart_from`
    with the span's gates reopened (`_hold_at_restart`).

    A drop on a workspace member is judged in that member's checkout, against
    its own base; `base_ref` is the root's, and a member's move never sets it.
    """
    drop = db.read(lambda c: _latest_drop(c, work_item_id, node.id))
    if drop is None:
        # The forge records the drop before it answers `merge_rejected`; with
        # nothing to tell the repair, a person decides.
        reason = f"node {node.id} reported merge_rejected but recorded no merge_queue_dropped"
        await db.write(
            lambda c: store.mark_needs_human(c, work_item_id, node.id, reason, kind=StopKind.FAILED)
        )
        return "needs_human"
    unrepaired = _unrepaired_drop(node, drop)
    if unrepaired is not None:
        # Never `stuck`: an escalation agent retrying `merge` could re-queue
        # what a person took off, or merge its own commit unseen.
        await db.write(
            lambda c: store.mark_needs_human(
                c, work_item_id, node.id, unrepaired, kind=StopKind.FAILED
            )
        )
        return "needs_human"
    restart_from = node.node.on_merge_rejected.restart_from
    key = _merge_rejected_key(node)
    breach = _span_breach(db, work_item_id, key, _merge_rejected_cap(key), policy)
    if breach is not None:
        await db.write(
            lambda c: _stop_span_capped(c, work_item_id, node, key, restart_from, *breach)
        )
        return "needs_human"
    if drop.get("cause") == "conflict" and drop.get("rebased"):
        return MERGE_REWIND
    # A conflict is a conflict stop, as `_resolve_conflict` names it; any other
    # repair that did not take is a failed node repair's.
    failed_kind = StopKind.CONFLICT if drop.get("cause") == "conflict" else StopKind.FAILED
    why = drop.get("reason") or "no reason given"
    member = _dropped_member(db, work_item_id, drop)
    checkout = member or Path(worktree)
    old_base = dispatch._current_base_ref(db, work_item_id)
    try:
        if member is not None:
            base = await _builtins.base_branch(db, work_item_id, member, member=True)
            new_base = await _builtins.upstream_head(member, base)
        else:
            base = await _builtins.base_branch(db, work_item_id, Path(row["repo"]))
            new_base = await _builtins.upstream_head(Path(row["repo"]), base)
    except _builtins.BaseBranchMissing as exc:
        reason = f"the merge rejection in node {node.id} cannot be repaired: {exc}"
        await db.write(
            lambda c: store.mark_needs_human(c, work_item_id, node.id, reason, kind=StopKind.CONFIG)
        )
        return "needs_human"
    in_place = store.is_in_place(row)
    if in_place and member is None and not drop.get("rebased") and new_base is not None:
        # Told to rebase first: the same guard the conflict resolver gets.
        refused = await _refuse_in_place_rebase(
            db, run_dirs, work_item_id, node, row, worktree, new_base, base
        )
        if refused is not None:
            return refused
    landed = [
        r["path"]
        for r in db.read(lambda c: store.repos_for(c, work_item_id))
        if r["state"] == "merged"
    ]
    note = prompts.merge_rejected_note(
        store.branch_for(row),
        base,
        drop,
        in_place=in_place,
        landed=landed,
        member=str(member) if member is not None else None,
    )
    # The repair runs in the item's worktree whichever checkout was dropped:
    # a commit in the root, or in any member still to merge, is code no gate
    # saw too.
    tips_before = _branch_tips(db, work_item_id, row, worktree)
    verdict, h_failed, _excs = await dispatch.run_recovery(
        db,
        run_dirs,
        work_item_id,
        node,
        row,
        worktree,
        handler=node.on_merge_rejected,
        scope="merge_rejected",
        failed=failed,
        note=note,
        steer=steer,
        launch=launch,
        budget=budget,
        measured_round=round,
        round=round,
        loop_severities=loop_severities,
    )
    head = _branch_tip(checkout, row)
    # Only a commit in the dropped checkout is its fix.
    fixed = head is not None and head != drop.get("head_sha")
    # What no gate saw: that, a head that cannot be read (holding costs a
    # re-review at most; resuming at the merge node could merge unseen code),
    # or a commit the repair made in any other checkout a merge would push.
    tips = _branch_tips(db, work_item_id, row, worktree)
    changed = head is None or fixed or tips != tips_before
    repaired = verdict == "ok" and fixed
    if changed and not repaired:
        # Held before the stop is written: a crash between the two leaves the
        # item active at `restart_from`, never stopped on this node with the
        # repair's commit unseen.
        await hold_merge_node(db, work_item_id, row, node)
    stop = await _sentinel_stop(db, work_item_id, node, verdict, h_failed, budget)
    if stop is None and repaired:
        moved = (
            member is None
            and new_base is not None
            and _config.git_read(
                checkout,
                "merge-base",
                "--is-ancestor",
                new_base,
                f"refs/heads/{store.branch_for(row)}",
                expected_failure=True,
            )
            is not None
        )
        if moved and new_base != old_base:
            await db.write(lambda c: store.set_base_ref(c, work_item_id, new_base))
        return MERGE_REPAIRED
    if stop is None:
        if verdict == "ok":
            where = f" in {checkout}" if member is not None else ""
            reason = (
                f"the merge-rejection repair in node {node.id} committed nothing{where}: {why}"
                if head is not None
                else f"the merge-rejection repair in node {node.id} left a head git could not "
                f"read in {checkout}: {why}"
            )
            kind = failed_kind
        elif (
            question := dispatch.needs_context_question(db, work_item_id, node, round)
        ) is not None:
            # Asked, as the note invites when the fix belongs in a target that
            # already landed: the question is the stop.
            reason = f"needs_context: {question}"
            kind = StopKind.QUESTION
        else:
            reason = f"the merge-rejection repair in node {node.id} could not fix it: {why}"
            kind = failed_kind
        await db.write(
            lambda c: store.mark_needs_human(c, work_item_id, node.id, reason, kind=kind)
        )
        stop = "needs_human"
    return stop


async def hold_interrupted_repair(
    db, work_item_id: str, row, node: ResolvedNode, worktree
) -> str | None:
    """Resume's half of the merge-rejection hold: a crash left the item on a
    node whose merge request the forge dropped, the drop not yet answered --
    the repair interrupted, or the rewind's writes cut short. Walking the node
    again would ask the forge to merge, and stopping on it would make the
    node a retry's default target: either merges a repair's commit no gate
    saw. So `"needs_human"`, never `stuck` -- and when a repair started after
    the drop (whatever it left, in whichever checkout), or the dropped
    checkout's branch is not at the head the drop recorded (or cannot be
    read), held at `restart_from` with the span's gates reopened first
    (`_hold_at_restart`). None when nothing is pending."""
    pending = _unanswered_drop(db, work_item_id, node, row)
    if pending is None:
        return None
    drop, _rejected, repair_started = pending
    reason = _unrepaired_drop(node, drop)
    if reason is None:
        why = drop.get("reason") or "no reason given"
        reason = f"resume: the merge-rejection repair in node {node.id} did not finish: {why}"
        member = _dropped_member(db, work_item_id, drop)
        head = _branch_tip(member or Path(worktree), row)
        if repair_started or head is None or head != drop.get("head_sha"):
            await hold_merge_node(db, work_item_id, row, node)
    kind = StopKind.CONFLICT if drop.get("cause") == "conflict" else StopKind.FAILED
    await db.write(lambda c: store.mark_needs_human(c, work_item_id, node.id, reason, kind=kind))
    return "needs_human"


async def _moved_base(db, work_item_id: str, node: ResolvedNode) -> str:
    """A step moved `base_ref` and stopped the node on purpose. A node that
    declares `on_base_changed` hands the restart to `run_once`
    (`base-change-restarts-a-declared-chain-span`) without completing: its
    later steps never ran. `BASE_MOVED` only arrives for such a node (dispatch
    asks the forge for it only there), so the completion below is a defence
    for a stored chain that lost the declaration, not a path anything takes."""
    if isinstance(node.node, ExecNode) and node.node.on_base_changed is not None:
        return BASE_MOVED
    await db.write(lambda c: store.complete_node(c, work_item_id, node.id))
    return "ok"


def _loop_key(node: ResolvedNode) -> str:
    """The `retry_counters` key a node's fix loop counts under.

    The fix loop's own canonical container path, so two nodes reusing one
    library component still count separately -- which a shared, authored loop
    name never did. `policy.yaml`'s `loops:` may name the same key to override
    the cap, and a `max_attempts` on the loop itself overrides `attempts` from
    there (`template-policy-may-replace-operational-defaults`).
    """
    return f"{node.id}.fix_loop"


def fix_loop_cap(
    policy: _policy.Policy,
    key: str,
    node_policy: _policy.InstancePolicy,
    loop_attempts: int | None,
    override: dict | None,
) -> _policy.Cap:
    """The bound one node's fix loop counts under, narrowest source last:

    1. `policy.yaml`'s `loops:` entry for `key`, else its `default:`;
    2. the V1 policy resolved at the node's scope -- `max_attempts` for the
       attempts and `timeout_minutes` for the wall clock, when any layer set
       them (`template-policy-may-replace-operational-defaults`);
    3. the loop's own `max_attempts`, which materialization already held to
       `maxima.max_attempts`;
    4. an operator's per-item override, which wins over all of them: the
       work item's own policy override (`_item_cap`), then the older
       `node_overrides` door's `attempts`/`wall_clock_s`, merged into
       `override` by the caller.
    """
    cap = policy.cap_for(key)
    # Replaced only where set: `replace` re-validates the whole `Cap`.
    if node_policy.max_attempts is not None:
        cap = replace(cap, attempts=node_policy.max_attempts)
    if node_policy.timeout_minutes is not None:
        cap = replace(cap, wall_clock_s=node_policy.timeout_minutes * 60)
    if loop_attempts is not None:
        cap = replace(cap, attempts=loop_attempts)
    return _policy.with_cap_override(cap, override)


def _fix_loop_limit(row, node_id: str, cap: _policy.Cap, *, attempts_ran_out: bool) -> dict | None:
    """The item-policy field that raises the bound a node's fix loop stopped on:
    the node's `max_attempts` or, when the clock ran out, its `timeout_minutes`.
    None when the older `node_overrides` door set that bound, which wins over
    the policy override, so raising the policy would change nothing."""
    door = store.node_overrides_of(row).get(node_id) or {}
    if attempts_ran_out:
        return (
            None
            if "attempts" in door
            else {"path": node_id, "key": "max_attempts", "value": cap.attempts}
        )
    if "wall_clock_s" in door:
        return None
    return {"path": node_id, "key": "timeout_minutes", "value": math.ceil(cap.wall_clock_s / 60)}


def _item_cap(item: _policy.WorkItemPolicy | None, node_id: str) -> dict:
    """A work item's own `max_attempts` for `node_id` as a cap override
    (Kraft-ab1bh): an operator's per-item value, so it wins over the loop's
    own `max_attempts` the way `node_overrides` does. Its `timeout_minutes`
    needs no help: the node's policy carries it, and nothing authored sits
    above that. Already held to the administrator maxima."""
    attempts = item.value_at(node_id, "max_attempts") if item is not None else None
    return {"attempts": attempts} if attempts is not None else {}


async def walk_node(
    db,
    run_dirs,
    work_item_id: str,
    node: ResolvedNode,
    row,
    worktree,
    *,
    policy: _policy.Policy | None = None,
    steer: Steer | None = None,
    launch: LaunchContext | None = None,
    start_step: int = 0,
    preserve: frozenset[str] = frozenset(),
) -> str:
    """One entry into an execution node: measure it, recover, fix, and, when
    none of those can advance it, escalate -- a successful escalation reruns
    the node from its first step, as a fresh entry (on a merge node only when
    it committed nothing: `ESCALATION_COMMITTED` goes back to `run_once`).

    `preserve` is a task retry's completed siblings (`RunFork.preserved`),
    kept on the entry measurement only."""
    # Derived here rather than passed in: every caller already hands us the
    # policy, so no call site can forget the cap and silently lose it. Folded
    # through the item's own cap (UI v2 · 04 point 4) -- re-read fresh from
    # the DB rather than trusting the caller's `row`, which run_once/resume
    # read once at run start: a per-item cap set or lowered via PATCH mid-run
    # must be picked up here, the same way gates.review_gates re-reads before
    # its own budget check.
    fresh_row = db.read(
        lambda c: c.execute("SELECT * FROM work_items WHERE id = ?", (work_item_id,)).fetchone()
    )
    budget = store.effective_budget(
        fresh_row if fresh_row is not None else row, policy.budget if policy else _policy.NO_BUDGET
    )
    # The whole node runs off the fresh row, not only its budget: a work
    # item's own policy override set by a PATCH while it ran binds from the
    # next node it enters -- every task that node dispatches, and every wait
    # it observes (Kraft-ab1bh).
    row = fresh_row if fresh_row is not None else row
    # Back on a node whose merge request the forge dropped, the drop not yet
    # answered: a rate limit or a pause relaunching the repair, a person's
    # retry or resume after it stopped, a crash after Kraft's forced rebase.
    # Measuring would ask the forge to merge the head it rejected -- rebased,
    # or with a repair's commit, that no gate saw -- so the repair (or the
    # rewind) answers it first, on every entry.
    pending = _unanswered_drop(db, work_item_id, node, row)
    if pending is not None and _unrepaired_drop(node, pending[0]) is None:
        return await _repair_merge_rejection(
            db,
            run_dirs,
            work_item_id,
            node,
            row,
            worktree,
            pending[1],
            policy=policy,
            steer=steer,
            launch=launch,
            budget=budget,
            round=0,
            loop_severities=policy.loop_severities if policy else _policy.DEFAULT_LOOP_SEVERITIES,
        )
    while True:
        result = await _walk_node_once(
            db,
            run_dirs,
            work_item_id,
            node,
            row,
            worktree,
            fresh_row=fresh_row,
            budget=budget,
            policy=policy,
            steer=steer,
            launch=launch,
            start_step=start_step,
            preserve=preserve,
            # A handler runs at most once per entry into the node; a retry the
            # escalation earned is a new entry.
            spent=set(),
        )
        if not isinstance(result, _Stuck):
            return result
        result = replace(result, suggested=stops.suggestion(db, work_item_id, node.id))
        outcome = await _escalate_stuck(
            db,
            run_dirs,
            work_item_id,
            node,
            row,
            worktree,
            result,
            policy=policy,
            launch=launch,
            budget=budget,
        )
        if outcome != "retry":
            return outcome
        start_step = 0
        preserve = frozenset()


async def _walk_node_once(
    db,
    run_dirs,
    work_item_id: str,
    node: ResolvedNode,
    row,
    worktree,
    *,
    fresh_row,
    budget: _policy.Budget,
    policy: _policy.Policy | None,
    steer: Steer | None,
    launch: LaunchContext | None,
    start_step: int,
    spent: set[str],
    preserve: frozenset[str] = frozenset(),
) -> str | _Stuck:
    loop = node.node.fix_loop if isinstance(node.node, ExecNode) else None
    key = _loop_key(node) if loop is not None else None
    # Which severities open a fix cycle -- and therefore, by subtraction, which
    # findings are "deferred" and owed to the human at the review gate
    # (Kraft-s7c04.4). Threaded down to `dispatch_node` rather than defaulted
    # there: a repo that sets `findings.loop_severities` in its own policy.yaml
    # would otherwise get a board card and a review brief computed from
    # different sets, which is exactly the disagreement one shared function was
    # meant to prevent. `policy` is None on a chain built without one.
    loop_severities = policy.loop_severities if policy else _policy.DEFAULT_LOOP_SEVERITIES

    if loop is None:
        verdict, failed, excs = await dispatch.measure_node(
            db,
            run_dirs,
            work_item_id,
            node,
            row,
            worktree,
            steer=steer,
            launch=launch,
            budget=budget,
            loop_severities=loop_severities,
            start_step=start_step,
            spent=spent,
            preserve=preserve,
        )
        if verdict == BASE_MOVED:
            return await _moved_base(db, work_item_id, node)
        stop = await _sentinel_stop(db, work_item_id, node, verdict, failed, budget)
        if stop is not None:
            return stop
        if verdict == CONFLICT:
            resolved = await _resolve_conflict(
                db,
                run_dirs,
                work_item_id,
                node,
                row,
                worktree,
                failed,
                _conflict_detail(db, work_item_id, node, failed, excs),
                steer=steer,
                launch=launch,
                budget=budget,
                round=0,
                loop_severities=loop_severities,
                member=_member_conflict(db, work_item_id, node, failed, excs),
            )
            return resolved
        if verdict == MERGE_REJECTED:
            return await _repair_merge_rejection(
                db,
                run_dirs,
                work_item_id,
                node,
                row,
                worktree,
                failed,
                policy=policy,
                steer=steer,
                launch=launch,
                budget=budget,
                round=0,
                loop_severities=loop_severities,
            )
        if verdict == "failed":
            question = dispatch.needs_context_question(db, work_item_id, node, round=0)
            recovered = False
            repaired = bool(spent)
            if question is None and _node_handler_applies(node, failed):
                # Deliberately not reached on needs_context: a question an agent
                # asked is addressed to a human, and no repair task can answer
                # it (Kraft-rv6i).
                repaired = True
                # What was measured, before `failed` becomes the repair's own
                # tasks: a doubted repair of a red pipeline is still the pipeline's.
                red_pipeline = _red_pipeline_only(failed)
                verdict, failed, excs = await recover_node(
                    db,
                    run_dirs,
                    work_item_id,
                    node,
                    row,
                    worktree,
                    failed=failed,
                    steer=steer,
                    launch=launch,
                    budget=budget,
                    measured_round=0,
                    loop_severities=loop_severities,
                    spent=spent,
                )
                if verdict == REPAIR_DOUBTED:
                    # No fix loop to take it (Kraft-yi005): a stuck stop, so the
                    # node's escalation or `gates.auto_escalate_stuck` answers
                    # it before a person is asked.
                    return _Stuck(
                        _doubted_repair_reason(db, work_item_id, node, failed),
                        kind=StopKind.STUCK,
                        escalatable=not red_pipeline,
                    )
                # The same ladder as the measurement: a repair that could not
                # start, or a re-measure that hit a sentinel, is not "task
                # failed" (review finding 1).
                stop = await _sentinel_stop(db, work_item_id, node, verdict, failed, budget)
                if stop is not None:
                    return stop
                if verdict == BASE_MOVED:
                    return await _moved_base(db, work_item_id, node)
                if verdict == MERGE_REJECTED:
                    # The re-measure asked the forge to merge, and it was
                    # dropped: never a stuck stop an escalation's retry answers
                    # by re-queueing it.
                    return await _repair_merge_rejection(
                        db,
                        run_dirs,
                        work_item_id,
                        node,
                        row,
                        worktree,
                        failed,
                        policy=policy,
                        steer=steer,
                        launch=launch,
                        budget=budget,
                        round=1,
                        loop_severities=loop_severities,
                    )
                recovered = verdict == "ok"
                if not recovered:
                    question = dispatch.needs_context_question(db, work_item_id, node, round=1)
            if not recovered:
                if question is not None:
                    reason = f"needs_context: {question}"
                    await db.write(
                        lambda c: store.mark_needs_human(
                            c, work_item_id, node.id, reason, kind=StopKind.QUESTION
                        )
                    )
                    return "needs_human"
                # Kraft-5m7t: a `retry --steer` against this node only
                # reaches an agent that reads it; a forge/builtin/subprocess
                # task has no session for a steer to land in, so it silently
                # no-ops and a human can burn several retries assuming
                # otherwise. Naming each failed task's kind here is the
                # cheapest way to tell them apart without guessing whether
                # *this* retry's steer would land.
                named = ", ".join(_named_for_stop(db, work_item_id, node, t) for t in failed)
                reason = f"task failed in node {node.id}: {named}"
                reason += _in_process_causes(db, work_item_id, node, failed)
                scopes = _failed_scopes(db, work_item_id, node, failed, launch)
                if scopes:
                    reason += f" — tests failed: {'; '.join(map(_scope_text, scopes))}"
                if excs:
                    reason += f" ({', '.join(repr(e) for e in excs)})"
                if repaired:
                    reason += " (after on_failure)"
                facts = {
                    **(_scope_facts(scopes) or {}),
                    **(_forge_cause(db, work_item_id, node, failed)[0] or {}),
                }
                return _Stuck(
                    reason,
                    kind=StopKind.FAILED,
                    facts=facts or None,
                    escalatable=not _red_pipeline_only(failed),
                    threads=_threads_hint(db, work_item_id, node, failed, "failed"),
                )
        # Only records `no_fix_loop` when a bot has replies on: nothing here can act.
        await _replies.posting_point(
            db, run_dirs, work_item_id, node, row, worktree, launch, completing=True
        )
        await node_runs.completed(
            db, Path(worktree) if worktree else None, work_item_id, node.id, run_dirs=run_dirs
        )
        return "ok"

    if policy is None:
        raise RuntimeError(f"node {node.id!r} has fix_loop but no policy was provided")

    override_row = fresh_row if fresh_row is not None else row
    cap = fix_loop_cap(
        policy,
        key,
        dispatch.scope_policy(override_row, node),
        loop.max_attempts,
        {
            **_item_cap(store.policy_override_of(override_row), node.id),
            **(store.node_overrides_of(override_row).get(node.id) or {}),
        },
    )
    # `round` is the fix-cycle index every session in this pass is stamped with,
    # so per-round usage can be read back without joining against the events.
    #
    # Seeded from the counter, not 0: `round` already tracks this same counter
    # from the first completed cycle onward (`round = count` at the bottom of
    # the loop), and the entry point was the one place the two diverged. A
    # resumed entry therefore measured at round 0 while the counter read N, so
    # `reusable_session`'s `round = ?` filter could not match a still-valid
    # measurement of a byte-identical tree -- 7ced80e6 re-bought one for $5.85
    # and 823s of a 3600s wall cap the judge then stopped the loop over.
    counter_row = db.read(lambda c: store.read_counter(c, work_item_id, key))
    round = counter_row["count"] if counter_row is not None else 0
    if loop.early:
        # A parked measurement continues at its own round, which the counter
        # doesn't know when it is the re-measure after `on_failure` (round -1).
        open_at = dispatch.open_measurement(db, work_item_id, node.id)
        if open_at is not None:
            round = open_at["round"]
    # One repair per call to `walk_node` -- exactly one per entry into the
    # node (a fresh call on every re-entry via `run_once`'s loop, a crash
    # resume, or the wait scheduler).
    _repair_tried = False
    # "First iteration of this entry" used to be spelled `round == 0`. Since
    # `round` now seeds from the counter the two are different questions, and
    # every site that meant the former needs saying so out loud.
    _first_iteration = True
    # Where the next measurement starts: the caller's step on the entry pass
    # (a resume skips steps that already passed), then the node's FIRST step
    # after every repair attempt (`fix-loop-remeasures-the-whole-node`,
    # Kraft-mq752): a repair can break what an earlier step already passed --
    # a repaired merge request has to be awaited on CI again, not only on the
    # review that failed.
    resume_step = start_step
    # The last fix pass's exceptions, for the cap's reason on the next cycle.
    fix_excs: list[BaseException] = []
    # What a doubted repair said, for the first cycle only (Kraft-yi005): it
    # makes the judge due then, and is cleared with `_first_iteration`.
    repair_doubted: list[str] = []

    async def _continue() -> None:
        """The fix loop did not start on a measurement that ended early: reopen it
        at the next step, same round, to run only the steps that did not run."""
        nonlocal resume_step
        await db.write(
            lambda c: store.begin_measurement(
                c, work_item_id, node.id, round, since=measuring["since"]
            )
        )
        resume_step = measuring["step"] + 1

    while True:
        verdict, failed, excs = await dispatch.measure_node(
            db,
            run_dirs,
            work_item_id,
            node,
            row,
            worktree,
            round=round,
            steer=steer,
            launch=launch,
            budget=budget,
            loop_severities=loop_severities,
            start_step=resume_step,
            spent=spent,
            preserve=preserve,
        )
        # Before the walk acts on the verdict: the fix loop never starts ahead of
        # the replies it may answer. Not after a pause (a person said stop) or a
        # read-only violation (the triage changed the tree: its replies are not trusted).
        if verdict not in ("paused", READ_ONLY_VIOLATED):
            await _replies.posting_point(db, run_dirs, work_item_id, node, row, worktree, launch)
        resume_step = 0
        preserve = frozenset()
        if verdict == BASE_MOVED:
            # Not a failure: no fix cycle is spent on code a restart is about
            # to re-measure (`base-change-is-not-an-execution-failure`).
            return await _moved_base(db, work_item_id, node)
        # CONFIG_ERROR is checked before bump_counter: a repair pass cannot
        # install a binary either, and the counter must stay untouched
        # (Kraft-579).
        stop = await _sentinel_stop(db, work_item_id, node, verdict, failed, budget)
        if stop is not None:
            return stop

        if verdict == CONFLICT:
            resolved = await _resolve_conflict(
                db,
                run_dirs,
                work_item_id,
                node,
                row,
                worktree,
                failed,
                _conflict_detail(db, work_item_id, node, failed, excs),
                steer=steer,
                launch=launch,
                budget=budget,
                round=round,
                loop_severities=loop_severities,
                member=_member_conflict(db, work_item_id, node, failed, excs),
            )
            return resolved
        if verdict == MERGE_REJECTED:
            return await _repair_merge_rejection(
                db,
                run_dirs,
                work_item_id,
                node,
                row,
                worktree,
                failed,
                policy=policy,
                steer=steer,
                launch=launch,
                budget=budget,
                round=round,
                loop_severities=loop_severities,
            )

        if (
            verdict == "failed"
            and _node_handler_applies(node, failed)
            and _first_iteration
            and not _repair_tried
            # A measuring task's question is for a human, not a repair task --
            # the loopless branch's rule (Kraft-rv6i), here too (Kraft-tr0o9):
            # it stops below, before any recovery is spent on it.
            and dispatch.needs_context_question(db, work_item_id, node, round, first_iteration=True)
            is None
        ):
            # Once per entry into this node, and only ahead of the very first
            # cycle: `recover_node` re-measures for real, and that measurement is
            # read below like any other, so a repair that resolved things costs
            # nothing further and one that didn't reaches the normal fix cycle
            # with the failure it actually is.
            _repair_tried = True
            r_verdict, r_failed, r_excs = await recover_node(
                db,
                run_dirs,
                work_item_id,
                node,
                row,
                worktree,
                failed=failed,
                steer=steer,
                launch=launch,
                budget=budget,
                round=_REPAIR_ROUND,
                measured_round=round,
                loop_severities=loop_severities,
                spent=spent,
            )
            # A doubted repair re-measured nothing: no posting point.
            if r_verdict not in (REPAIR_DOUBTED, "paused", READ_ONLY_VIOLATED):
                await _replies.posting_point(
                    db, run_dirs, work_item_id, node, row, worktree, launch
                )
            # `recover_node`'s re-measure is a real `dispatch.measure_node` call
            # against the node's own tasks again -- every sentinel that call can
            # produce for the ordinary top-of-loop measure can just as well come
            # back from here: a fix loop that fell through the WAITING case, in
            # particular, would spend a paid fix cycle on a pipeline that has
            # not even finished settling for the repaired head.
            if r_verdict != REPAIR_DOUBTED:
                stop = await _sentinel_stop(db, work_item_id, node, r_verdict, r_failed, budget)
                if stop is not None:
                    return stop
            if r_verdict == BASE_MOVED:
                return await _moved_base(db, work_item_id, node)
            if r_verdict == MERGE_REJECTED:
                # Never a paid fix cycle whose commit the next measure would
                # merge unseen.
                return await _repair_merge_rejection(
                    db,
                    run_dirs,
                    work_item_id,
                    node,
                    row,
                    worktree,
                    r_failed,
                    policy=policy,
                    steer=steer,
                    launch=launch,
                    budget=budget,
                    round=_REPAIR_ROUND,
                    loop_severities=loop_severities,
                )
            if r_verdict == REPAIR_DOUBTED:
                # The repair says the failure needs a code fix, which is this
                # loop's work (Kraft-yi005). Nothing was re-measured, so
                # `verdict`, `failed` and `round` stay the measurement's own --
                # `r_failed` is the doubted repair tasks, and fixing those
                # would fix the repair, not the node. The judge rules on the
                # repair's concerns before the first cycle is paid for.
                repair_doubted = dispatch.repair_doubts(db, work_item_id, node, r_failed)
            else:
                # "ok", "failed" and ENDED_EARLY reach here, and that fall-through is
                # deliberate: the re-measure is the node's measurement, read as the
                # top-of-loop one is. A failure goes to the ordinary paid fix cycle
                # below; an early end goes to the fix loop at round -1 and never back
                # to `on_failure`; and a pass can still carry findings the loop takes
                # (the triage step ends `done` and reports them), so it is recorded
                # and read before the common exit below completes the node.
                #
                # The repair's own re-measure just wrote its findings/session rows
                # under `_REPAIR_ROUND`, not the `round` this loop was on when it
                # entered this block -- the fall-through below reads
                # `collect_findings`/`needs_context_question` at `round`, so `round`
                # has to move to match, or those calls read the stale pre-repair
                # rows instead of the fresher re-measure this repair just produced.
                verdict, failed, excs, round = r_verdict, r_failed, r_excs, _REPAIR_ROUND

        # Read now: the judge reassigns `verdict`.
        ended_early = verdict == ENDED_EARLY
        # Read before the record is written and the measurement closed: its step
        # and start are what a declined early start continues from.
        measuring = dispatch.open_measurement(db, work_item_id, node.id) if loop.early else None
        latest, fix_ran = dispatch.last_measured(db, work_item_id, node.id)
        # The record a continued measurement amends is the one it wrote since it began.
        amends = (
            latest["seq"] if measuring and latest and latest["seq"] > measuring["since"] else None
        )
        if amends is not None:
            # The previous measurement is the one before that record, not the record itself.
            previous, fix_ran = dispatch.last_measured(db, work_item_id, node.id, before=amends)
        else:
            previous = latest
        previous_found = (
            [_findings.from_payload(f) for f in previous["payload"].get("findings", [])]
            if previous is not None
            else None
        )
        previous_head = previous["payload"].get("head_sha") if previous is not None else None
        head_sha = _config.git_read(Path(worktree), "rev-parse", "HEAD")
        # The tags this loop's own checks already meant: the *eligible* subset of
        # the last measurement. `last_measurement` returns whole findings now
        # (a repeat's severity is floored against theirs), so the narrowing that
        # used to live in the event payload's `fingerprints` key happens here
        # instead -- identically, so `prints == previous_prints` and `repeats`
        # below are unchanged.
        previous_prints = (
            sorted({f.fingerprint for f in previous_found if f.severity in policy.loop_severities})
            if previous_found is not None
            else None
        )
        # `dispatch.previous_fix_session` is history-wide, not scoped to this
        # `walk_node` entry -- a `/retry` or an auto-escalation retry clears
        # the loop counter (`retry_counters` row deleted) but leaves the old
        # `worker_sessions` rows in place, so it alone can't tell "round 1 of
        # this entry" from "round 5 of the item's whole history". Round 1 of
        # *this* entry always fixes freely, no judge call (spec decision 2,
        # `fix-loop-judge-runs-after-the-first-attempt`): gated on the loop
        # counter itself having no row yet (the same signal `bump_counter`
        # below uses to tell a fresh fire from a repeat one), not on whether a
        # fix session ever ran for this node before. A carried-in steer gets
        # the same free pass regardless of the counter: it is the human's
        # answer to exactly the trend the judge might stop on, and a
        # `stop_needs_human` here would discard it before the steered cycle it
        # was meant for ever dispatches, re-stranding the item on the trend
        # `/retry` was supposed to escape.
        previous_fix = dispatch.previous_fix_session(db, work_item_id, node)
        counter_row = db.read(lambda c: store.read_counter(c, work_item_id, key))
        # Which steers get the free pass the comment above describes is
        # `Steer.exempts_judge`'s call, not a `human` test. A *seeded* steer
        # (Kraft's own recap of findings the last review already left,
        # Kraft-7sec second half) is not a person's deliberate answer to the
        # trend this judge exists to brake and must not stand in for one. A gate
        # reviewer's verdict is not a person's either, but it is the entire
        # content of a `fixed`/`reject` decision and exists nowhere else, so
        # discarding it before delivery is the data loss this comment warns
        # about rather than the misattribution (Kraft-s7c04.6).
        exempt = steer is not None and bool(steer) and steer.exempts_judge
        judge_due = (
            (previous_fix is not None and counter_row is not None) or bool(repair_doubted)
        ) and not exempt
        # `reported_hooks`, not `reported`: it is the set of task paths that
        # wrote a parseable result file, and `blind_failures` below is computed
        # from it. Named for what it holds so nothing else in this function can
        # quietly shadow it -- a draft of Kraft-s7c04.3 did, which turned every
        # failing task into a blind failure and put the loop beyond the reach of
        # the stuck detector.
        dropped_findings: dict[str, int] = {}
        has_session: dict[str, bool] = {}
        # A measurement the node makes after Kraft replied, on the head it was about to
        # complete on (`reply_round.current`): not `head_sha`, which is `rev-parse HEAD`, since
        # an in-place item's head is its branch tip.
        in_reply = (
            await _reply_round.current(
                db, work_item_id, node.id, lambda: _reply_round.item_head(row, worktree)
            )
            is not None
        )
        found, reported_hooks = dispatch.collect_findings(
            db,
            work_item_id,
            node,
            round,
            dropped=dropped_findings,
            has_session=has_session,
            run_dirs=run_dirs,
            reply_round=in_reply,
        )
        # A `same_as` is only believable for a tag this round's reviewer was
        # actually shown. An invented or stale tag would collapse two distinct
        # defects onto one identity and fire the stuck detector on a fiction
        # (Kraft-s7c04.2). A reviewer is shown the tags of this node's last
        # measurement when its task declares `inputs: [carried_findings]`
        # (`dispatch.dispatch_node`), which is exactly `previous_found`.
        # What the previous measurement did not re-read keeps its identity and
        # severity (`unmeasured_findings`), but was never asked of the fixer: it
        # feeds `known` and the severity floor, never `previous_prints`.
        previous_unmeasured = [
            _findings.from_payload(u)
            for u in (previous["payload"].get("unmeasured", []) if previous else [])
        ]
        found = _findings.resolve_identity(
            found,
            known={f.fingerprint for f in [*(previous_found or []), *previous_unmeasured]},
        )
        if loop.early or in_reply:
            # What the fix loop declined on this commit is not collected again: not
            # recorded, not eligible, not in the list to fix, not before the judge. A reply
            # round honours every decline on its head, whatever the node's shape.
            declined = dispatch.declined_fingerprints(
                db, work_item_id, node.id, head_sha, every=in_reply
            )
            found = [f for f in found if f.fingerprint not in declined]
        # Parallel to `found`, never a dict keyed on fingerprint: two findings in
        # one round can share a tag if the reviewer pointed both at the same
        # `same_as`, and a dict would silently drop one of them.
        as_reported = [f.severity for f in found]
        found = _carry_severity(
            found,
            [*(previous_found or []), *previous_unmeasured],
            # Both known and equal, never "both None": a pair of unreadable heads
            # is not evidence that nothing moved.
            unchanged_tree=head_sha is not None and head_sha == previous_head,
        )
        eligible = [f for f in found if f.severity in policy.loop_severities]
        prints = sorted({f.fingerprint for f in eligible})
        # The tasks an early end skipped keep their last findings, apart from this
        # measurement's own (`dispatch.unmeasured_findings`).
        unmeasured = (
            dispatch.unmeasured_findings(
                previous["payload"] if previous is not None else None,
                sorted(p for p, ran in has_session.items() if ran),
                sorted(p for p, ran in has_session.items() if not ran),
                found,
            )
            if ended_early or (in_reply and not all(has_session.values()))
            else []
        )
        # Built here rather than inside the lambda, the same way `judge_payload`
        # below is: every name a deferred lambda reads out of this loop has to be
        # bound at definition time or it sees the next iteration's value.
        #
        # `reported_severity` rides along only where the floor overrode the
        # reviewer (Kraft-s7c04.3). Refusing a downgrade silently would make a
        # reviewer inconsistency indistinguishable from a reviewer agreeing.
        # `findings.from_payload` reads key-by-key and ignores the extra key --
        # exactly the case its docstring exists for.
        measured_payload = {
            "node_id": node.id,
            "cycle": round,
            # The commit this measurement is about, so the next round can tell a
            # re-rating of an untouched tree from a real change.
            "head_sha": head_sha,
            # Which measuring tasks have a session this measurement read and which
            # have none. Ahead of `findings`: the plain event view cuts a payload short.
            "measured_tasks": sorted(p for p, ran in has_session.items() if ran),
            "unmeasured_tasks": sorted(p for p, ran in has_session.items() if not ran),
            "findings": [
                {**_findings.payload_of(f), **({"reported_severity": s} if s != f.severity else {})}
                for f, s in zip(found, as_reported, strict=True)
            ],
            "fingerprints": prints,
            # Only in a reply round, and an amend keeps the mark of the record it amends: the
            # judge reads such a record as following no fix. Absent otherwise.
            **(
                {"reply_round": True}
                if in_reply or (amends is not None and latest["payload"].get("reply_round"))
                else {}
            ),
            # Only on an early end, and only when it left some: every other record
            # keeps today's shape. Apart from `findings`, so never eligible or fixed.
            **({"unmeasured": unmeasured} if unmeasured else {}),
            # Only when the parser threw entries away as malformed: a reviewer
            # that writes the schema wrong must not read as one that found nothing.
            **({"dropped": dropped_findings} if dropped_findings else {}),
        }
        # The whole-set check below compares like with like: a previous measurement
        # that read other tasks says nothing about this one's set being unchanged.
        read_other = (
            loop.early
            and previous is not None
            and previous["payload"].get("measured_tasks") != measured_payload["measured_tasks"]
        )
        same_set = prints == previous_prints and not read_other
        if amends is not None:
            await db.write(
                lambda c, seq=amends, payload=measured_payload: events.amend(c, seq, payload)
            )
        else:
            await db.write(
                lambda c, payload=measured_payload: events.append(
                    c, work_item_id, ChainEvent.FINDINGS_MEASURED, payload
                )
            )
        if loop.early:
            await db.write(lambda c: store.end_measurement(c, work_item_id))

        # A failed task that produced no findings at all is still non-clean: the
        # findings list refines *why* a task failed, it does not define failure.
        blind_failures = [t for t in failed if t.path not in reported_hooks]
        enters_loop = bool(eligible) or bool(blind_failures)

        if not enters_loop:
            if ended_early:
                await _continue()
                continue
            if (
                started := await _replies.posting_point(
                    db,
                    run_dirs,
                    work_item_id,
                    node,
                    row,
                    worktree,
                    launch,
                    completing=True,
                    loop_key=key,
                )
            ) is not None:
                round, resume_step, repair_doubted, fix_excs = started.round, 0, [], []
                continue
            await node_runs.completed(
                db, Path(worktree) if worktree else None, work_item_id, node.id, run_dirs=run_dirs
            )
            return "ok"

        # Checked before bump_counter, not after: the counter is bumped to
        # dispatch the fix task, so only a *measuring* task's needs_context can
        # land here without ever consuming a cycle. A needs_context from the
        # fix task itself surfaces on the next iteration's measure, at which
        # point the cycle it belongs to has already been bumped.
        question = dispatch.needs_context_question(
            db, work_item_id, node, round, first_iteration=_first_iteration
        )
        if question is not None:
            reason = f"needs_context: {question}"
            await db.write(
                lambda c, reason=reason: store.mark_needs_human(
                    c, work_item_id, node.id, reason, kind=StopKind.QUESTION
                )
            )
            return "needs_human"

        # A cycle no worker commit could ever win: every blind failure traces
        # to a task that runs inside this process, and no co-task either
        # failed in a worker-fixable way or reported a finding of its own
        # (Kraft-s7c04.24). Refusing it here, ahead of the budget check, the
        # judge and `bump_counter`, is the same posture as the `CONFIG_ERROR`
        # stop just below: a cycle that cannot be won must not spend an
        # attempt or buy a judge session to tell us what we already know.
        #
        # After `needs_context_question`, not before (ordering correction,
        # found reviewing the plan): a question a fix agent has already asked
        # is addressed to a human and outranks a stop that only says
        # "reinstall the daemon".
        in_process_blind = {t.path for t in blind_failures if _in_process(t)}
        if (
            in_process_blind
            and {t.path for t in blind_failures} == in_process_blind
            and all(f.source_plugin in in_process_blind for f in eligible)
        ):
            named = ", ".join(
                sorted(
                    _named_for_stop(db, work_item_id, node, t)
                    for t in blind_failures
                    if _in_process(t)
                )
            )
            # A forge task that answered `conflict` (its forced rebase hit one)
            # is the branch's to resolve, not the daemon's: a conflict stop, in
            # the stuck set, so the node's escalation and auto-escalation answer
            # it as they do any failed task.
            conflicted = [
                t
                for t in blind_failures
                if (s := dispatch._latest_session(db, work_item_id, node, t)) is not None
                and s["status"] == CONFLICT
            ]
            if conflicted:
                # Not "retry" alone: a retry hands the wait's conflict to the
                # library's resolver (Kraft-o2yfb), but not past a final gate,
                # nor with no resolver in the library.
                detail = _conflict_detail(db, work_item_id, node, conflicted, excs)
                files = _conflict_files(db, work_item_id, node, conflicted)
                # No file git named: the rebase failed some other way (it did
                # not run, timed out), which is no conflict to name.
                what = (
                    f"hit a rebase conflict in node {node.id}, in {_listed(files)}"
                    if files
                    else f"could not rebase the branch in node {node.id}"
                )
                # A member's files are given from the item's checkout already;
                # the person is told where, and onto what, to rebase (Kraft-4rz3o).
                member = _member_conflict(db, work_item_id, node, conflicted, excs)
                where = (
                    f"in workspace member {member.member} onto origin/{member.base}"
                    if member is not None
                    else "in the worktree"
                )
                return _Stuck(
                    f"{named} {what}: {detail}. Escalate it for an agent to resolve, or "
                    f"rebase the branch {where}, resolve it and commit, then retry.",
                    kind=StopKind.CONFLICT,
                    facts={"resolved": [], "unresolved": files} if files else None,
                )
            cause, forbidden = _forge_cause(db, work_item_id, node, blind_failures)
            # What to do depends on why it failed: a refused credential or an
            # unreachable forge is the machine's to fix, not a reinstall.
            fix = _in_process_fix(cause, forbidden)
            reason = (
                f"{named} failed in node {node.id}"
                f"{_in_process_causes(db, work_item_id, node, blind_failures)}, and those "
                "tasks are executed by the running Kraft daemon — a worker commit cannot "
                f"change them. {fix}"
                f"{_threads_hint(db, work_item_id, node, blind_failures, 'failed')}"
            )
            await db.write(
                lambda c, reason=reason, cause=cause: store.mark_needs_human(
                    c, work_item_id, node.id, reason, kind=StopKind.INFRA, facts=cause
                )
            )
            return "needs_human"

        # Also ahead of the counter bump and the `fix_cycle_started` event: a
        # refused launch must not spend a fix-loop attempt or leave a cycle in
        # the log for an agent that never ran. The check inside `dispatch_node`
        # stays as the backstop for any future agent task reached by another
        # path.
        #
        # After needs_context, not before: a question a task actually asked is
        # the more useful thing to hand a human, and raising the cap would not
        # answer it. Either order prevents the phantom bump, which is the part
        # that matters; only the reason on the card differs.
        if stops.budget_breach(db, work_item_id, budget) is not None:
            return await stops.stop_for_budget(db, work_item_id, node, budget)

        # Fix-loop judge (2026-09-12-verify-fix-loop-judge-design): a brake on
        # top of the existing cap, never a second way to get stuck. Anything
        # the judge itself cannot be trusted on already fell open to
        # "continue" inside `dispatch.judge_verdict`
        # (`invalid-judge-result-does-not-block-the-loop`); the cap/stuck
        # checks below run exactly as they do today regardless of what runs
        # here, so no verdict can buy a cycle past the cap
        # (`fix-loop-judge-cannot-override-limits`).
        # Re-initialised every iteration, inside the loop: bound above it, a
        # later round where `judge_due` is False would re-serve the previous
        # round's reasoning and tell the fixer the judge had just said it.
        reasoning = ""
        judge_ran = False
        if judge_due:
            judge_ran = True
            verdict, reasoning = await dispatch.judge_verdict(
                db,
                run_dirs,
                work_item_id,
                node,
                row,
                worktree,
                round=round,
                key=key,
                cap=cap,
                policy=policy,
                launch=launch,
                budget=budget,
                doubts=repair_doubted,
            )
            if verdict == "paused":
                return "paused"
            judge_payload = {
                "node_id": node.id,
                "cycle": round,
                "verdict": verdict,
                "reasoning": reasoning,
                "findings": [_findings.payload_of(f) for f in eligible],
                # A `stop_downgrade` with `ended_early` holds for this commit
                # (`dispatch.declined_fingerprints`): the judge isn't paid again.
                "head_sha": head_sha,
                "ended_early": ended_early,
            }
            await db.write(
                lambda c, payload=judge_payload: events.append(
                    c, work_item_id, ChainEvent.JUDGE_VERDICT, payload
                )
            )
            if verdict == "stop_needs_human":
                return _Stuck(
                    f"judge: {reasoning}"
                    + prompts.ci_rerun_stop_note(dispatch.node_reruns(db, work_item_id, node)),
                    kind=StopKind.STUCK,
                    escalatable=not _red_pipeline_only(failed),
                )
            # "as if there were no eligible findings" (spec) -- a task that
            # failed outright (blind or not: a red pipeline reports findings
            # *and* fails) would still be in the loop once its eligible
            # findings are downgraded, so gate on `failed` itself rather than
            # on the blind subset. Only a task with no failure at all can be
            # treated as clean here.
            if verdict == "stop_downgrade" and not failed:
                if ended_early:
                    # The loop doesn't start on what ended the measurement: it goes on
                    # with the steps that didn't run, and the verdict event below
                    # keeps those findings from coming back on this commit.
                    await _continue()
                    continue
                if (
                    started := await _replies.posting_point(
                        db,
                        run_dirs,
                        work_item_id,
                        node,
                        row,
                        worktree,
                        launch,
                        completing=True,
                        loop_key=key,
                    )
                ) is not None:
                    round, resume_step, repair_doubted, fix_excs = started.round, 0, [], []
                    continue
                await node_runs.completed(
                    db,
                    Path(worktree) if worktree else None,
                    work_item_id,
                    node.id,
                    run_dirs=run_dirs,
                )
                return "ok"

        # bump_counter returns the cap snapshotted on the row (spec §2.C: written
        # once at first fire, not re-resolved per attempt). Across a restart with
        # an edited policy.yaml, `cap` here is the freshly-resolved one; the row's
        # snapshot is authoritative for the breach check.
        count, started_at, cap = await db.write(
            lambda c, cap=cap: store.bump_counter(c, work_item_id, key, cap)
        )
        if _policy.check(count=count, started_at=started_at, cap=cap, now=_now()) == "breached":
            reason = f"{key} exhausted after {count - 1} fix cycle(s)"
            reason += prompts.ci_rerun_stop_note(dispatch.node_reruns(db, work_item_id, node))
            # What raised, measuring or fixing, is the only account of why when
            # a task never reported (Kraft-hr0xr) -- the loopless path already
            # says it, and the loop threw it away.
            raised = [*excs, *fix_excs]
            if raised:
                reason += f" ({', '.join(repr(e) for e in raised)})"
            if _red_pipeline_only(failed):
                # Another cycle would read the same pipeline: raising the cap is
                # no way forward, so this is a plain failure for a person.
                return _Stuck(reason, kind=StopKind.FAILED, escalatable=False)
            measured = [t.path for step in node.steps for t in step.tasks]
            await db.write(
                lambda c, measured=measured: store.mark_sessions_capped_out(
                    c, work_item_id, node.id, measured
                )
            )
            return _Stuck(
                reason,
                kind=StopKind.CAP,
                capped={"cycles": count - 1, "attempts": cap.attempts},
                limit=_fix_loop_limit(
                    override_row, node.id, cap, attempts_ran_out=count > cap.attempts
                ),
            )

        # A re-run's expected result is the same findings (a gh finding is only
        # `job <name> failed: script_failure`), so a round that re-ran CI is not
        # evidence of a stuck repair. The cap and the judge still bound it.
        reran = bool(prints and fix_ran) and db.read(
            lambda c: ci_reruns.reran_last_cycle(c, work_item_id, node.id)
        )
        if prints and fix_ran and not reran:
            # Whole-set equality catches "nothing at all changed". Kraft-0i6z4:
            # a single fingerprint recurring for `_FINGERPRINT_STREAK_LIMIT`
            # rounds is also stuck, even while a co-occurring finding keeps
            # changing shape and the set as a whole never repeats exactly.
            # Only reached when the cheap set check didn't already answer it,
            # so the common (non-stuck) path pays no extra history read.
            stuck_fp = (
                None
                if same_set
                else dispatch.stuck_fingerprint(
                    dispatch.judge_history(
                        db,
                        work_item_id,
                        node.id,
                        policy.loop_severities,
                        fix_paths=dispatch.fix_task_paths(node),
                    ),
                    _FINGERPRINT_STREAK_LIMIT,
                )
            )
            if same_set or stuck_fp:
                reason = (
                    f"stuck: {len(prints)} finding(s) unchanged across cycle {count - 1}"
                    if stuck_fp is None
                    else f"stuck: finding {stuck_fp} unchanged across "
                    f"{_FINGERPRINT_STREAK_LIMIT} rounds"
                )
                reason += prompts.ci_rerun_stop_note(dispatch.node_reruns(db, work_item_id, node))
                # Deliberately NOT mark_sessions_capped_out: these sessions did
                # not cap out, and only a real cap breach may claim they did.
                return _Stuck(
                    reason,
                    kind=StopKind.STUCK,
                    bundle=await _diagnosis_bundle(db, work_item_id, node, worktree, launch),
                    escalatable=not _red_pipeline_only(failed),
                )

        head_before = _config.git_read(Path(worktree), "rev-parse", "HEAD")
        # The prose fingerprint, never a `same_as` tag: `replies` compares the same on
        # the triage's raw findings (`findings.prose_fingerprint`).
        threads = {t: _findings.prose_fingerprint(f) for f in eligible for t in f.threads}
        payload = {
            "node_id": node.id,
            "cycle": count,
            # The cap `bump_counter` snapshotted, the one the breach check above used.
            "max_attempts": cap.attempts,
            "failed_tasks": [t.path for t in failed],
            # Only with replies on (only then does a finding carry threads): which
            # finding each thread's "Fixed in" is about, and the head it starts from.
            **({"threads": threads, "head_sha": head_before} if threads else {}),
        }
        await db.write(
            lambda c, payload=payload: events.append(
                c, work_item_id, ChainEvent.FIX_CYCLE_STARTED, payload
            )
        )
        instruction = (
            prompts.FIX_PROMPT.format(node_id=node.id, failed=", ".join(t.task.id for t in failed))
            if failed
            else prompts.FIX_PROMPT_FINDINGS_ONLY.format(node_id=node.id)
        )
        if eligible:
            repeats = set(previous_prints or [])
            instruction += prompts.FIX_FINDINGS.format(
                findings=prompts.format_findings(
                    eligible, repeats, from_ci=_ci_sources(node), threads=True
                )
            )
            if threads:
                instruction += prompts.FIX_REPLIES
            # The tag is unconditional -- "this finding was in the last
            # measurement" is true either way -- but the note claims an earlier
            # attempt was made, which is false on the crash/resume path where
            # the measurement was recorded and the process died before any
            # fix_cycle_started.
            if fix_ran and repeats & set(prints):
                instruction += prompts.FIX_REPEAT_NOTE
        # Only a `continue` reaches here at all -- both stop verdicts return
        # above -- but `verdict` is reassigned by the judge and shadows the
        # measure verdict from the top of the loop, so this is gated on the
        # judge having actually run rather than on the name's current value.
        if judge_ran:
            instruction += prompts.judge_note(reasoning)
        instruction += prompts.repair_doubts_fix_note(repair_doubted)
        instruction += prompts.FIX_NO_CHANGE_NOTE
        if ci_reruns.waits_on_mr_ci(node):
            try:
                reachable = _callback.reachable(dispatch.item_sandbox(row, launch))
            except dispatch.SandboxUnresolved:
                reachable = False  # dispatch_node refuses the launch and names why
            instruction += prompts.ci_rerun_fix_note(reachable)
        # Every round, not just the last one (Kraft-s7c04.7). `last_measurement`
        # gives the fixer one round of memory, which is why round N+2 reverted
        # the security property round N established on e983d85c -- the loop had
        # the information and could not see two rounds back. Read here rather
        # than hoisted: this is the uncommon path (a fix is about to be
        # dispatched), and the stuck check above is deliberately lazy about the
        # same history so the common path pays nothing.
        history = dispatch.judge_history(
            db,
            work_item_id,
            node.id,
            policy.loop_severities,
            fix_paths=dispatch.fix_task_paths(node),
        )
        instruction += prompts.round_history_note(history, dispatch.regressed_fingerprints(history))
        instruction += prompts.previous_attempt_note(previous_fix, run_dirs=run_dirs)
        # What "the round changed nothing" is judged against (Kraft-6rph9).
        before = _read_only.snapshot(db, row, launch, worktree)
        meta_before = forge_mod.read_mr_meta(Path(worktree), work_item_id, run_dirs)
        seq_before = db.read(
            lambda c: c.execute(
                "SELECT COALESCE(MAX(seq), 0) FROM events WHERE work_item_id = ?",
                (work_item_id,),
            ).fetchone()[0]
        )
        # The fix loop is an ordered shape of its own (`fix-loop-supports-one-
        # ordered-repair-shape`), so the repair runs through the same steps
        # walk every other group does rather than one hardcoded task.
        fix, fix_failed, fix_excs = await dispatch.measure_node(
            db,
            run_dirs,
            work_item_id,
            node,
            row,
            worktree,
            steps=node.fix_loop,
            instruction_override=instruction,
            round=count,
            steer=steer,
            launch=launch,
            budget=budget,
            loop_severities=loop_severities,
        )
        if not _repair_outcome(fix, fix_failed):
            # Only a genuine repair outcome spends an attempt (Kraft-jdkoq). A
            # repair that was paused, rate limited, left waiting, refused to
            # start, or whose own plumbing failed (a sync step that never
            # pushed) has not tried anything the next measurement could judge:
            # re-measuring would spend the cycle and stop as "stuck", blaming a
            # fix that never ran.
            await db.write(lambda c: store.refund_counter(c, work_item_id, key))
            await db.write(
                lambda c, refund={"node_id": node.id, "cycle": count, "outcome": fix}: (
                    events.append(c, work_item_id, ChainEvent.FIX_CYCLE_REFUNDED, refund)
                )
            )
            if fix == BASE_MOVED:
                return await _moved_base(db, work_item_id, node)
            stop = await _sentinel_stop(db, work_item_id, node, fix, fix_failed, budget)
            if stop is not None:
                return stop
            named = ", ".join(prompts.named_with_kind(t) for t in fix_failed)
            reason = (
                f"fix attempt {count} in node {node.id} could not finish: {named} failed"
                f"{_in_process_causes(db, work_item_id, node, fix_failed)}"
                f"{_threads_hint(db, work_item_id, node, fix_failed, 'failed')}"
            )
            await db.write(
                lambda c, reason=reason: store.mark_needs_human(
                    c, work_item_id, node.id, reason, kind=StopKind.FAILED
                )
            )
            return "needs_human"
        # After the refund check: a refunded round's number is reused by the
        # next one, so only a genuine attempt gets a finish to pair with its start.
        head_after = _config.git_read(Path(worktree), "rev-parse", "HEAD")
        finished = {
            "node_id": node.id,
            "cycle": count,
            "committed": None
            if head_before is None or head_after is None
            else head_after != head_before,
            "head_sha": head_after,
        }
        await db.write(
            lambda c, finished=finished: events.append(
                c, work_item_id, ChainEvent.FIX_CYCLE_FINISHED, finished
            )
        )
        if _changed_nothing(
            db, run_dirs, work_item_id, row, launch, worktree, before, seq_before, meta_before
        ):
            return _Stuck(
                _changed_nothing_reason(db, work_item_id, node, count, fix),
                kind=StopKind.STUCK,
                escalatable=not _red_pipeline_only(failed),
            )
        round = count
        _first_iteration = False
        repair_doubted = []


def _changed_nothing(
    db,
    run_dirs,
    work_item_id: str,
    row,
    launch,
    worktree,
    before: _read_only.Snapshot | None,
    seq: int,
    meta: forge_mod.MRMeta,
) -> bool:
    """Whether a fix round left what the next measurement reads as it was
    (Kraft-6rph9): the checkout, for the root and every member mount, the
    item's review threads, and its `mr_meta` document. That one lives outside
    the checkout, and the loop's `sync` step writes an edited description to the
    forge and re-runs the checks that read the old one. A snapshot that was or
    cannot be taken counts as a change, so the loop measures again as it always
    has."""
    if before is None or _read_only.changed(db, row, launch, worktree, before):
        return False
    if forge_mod.read_mr_meta(Path(worktree), work_item_id, run_dirs) != meta:
        return False
    moved = db.read(lambda c: events.read_after(c, seq, work_item_id))
    # A CI re-run changes what the next measurement reads without touching the
    # checkout (Kraft-zje6v), like a thread reply.
    return not any(
        e["type"] in (GateEvent.THREAD_UPDATED, ForgeEvent.CI_RERUN_REQUESTED) for e in moved
    )


def _changed_nothing_reason(db, work_item_id: str, node: ResolvedNode, count: int, fix: str) -> str:
    """The stop's reason: the repair's own concerns, else how it ended."""
    repair = [t for step in node.fix_loop for t in step.tasks]
    doubts = dispatch.repair_doubts(db, work_item_id, node, repair)
    said = (
        f"The repair said: {'; '.join(doubts)}"
        if doubts
        else f"The repair ended {'done' if fix == 'ok' else fix} and gave no concerns."
    )
    return (
        f"stuck: fix attempt {count} in node {node.id} changed nothing, so measuring "
        f"again would see the same code. {said}"
        + prompts.ci_rerun_stop_note(dispatch.node_reruns(db, work_item_id, node))
    )


def _repair_outcome(fix: str, fix_failed: list[ResolvedTask]) -> bool:
    """Whether a fix-loop pass is a genuine repair attempt the next
    measurement may judge: the steps ran clean, or a repair task that does the
    repairing (an agent's, a subprocess's) reported that it failed. Kraft's own
    in-process steps -- a forge sync, a builtin -- failing is plumbing, not a
    repair outcome, and every stop verdict is its own cause."""
    if fix == "ok":
        return True
    return fix == "failed" and not any(_in_process(t) for t in fix_failed)


async def _report_if_undelivered(db, work_item_id: str, carried: Steer) -> None:
    """Kraft-s7c04.50: `carried` is good for one agent launch, whichever
    dispatch gets there first (Steer's own docstring) -- but a walk that
    stops, or a rebase-bounce that replaces `carried` with its own seeded
    note, before any dispatch ever calls `.take()` loses the original text
    with nothing to show for it. The steer mechanism itself works (verified
    live against acf59aafa6bb4512bd68049705414fc7's actual session logs);
    this only makes the *failure to deliver* case visible instead of silent.
    `.take()` both reads the leftover text and empties it, defensive against
    a future call path invoking this twice on the same `carried`."""
    if carried:
        await db.write(
            lambda c: events.append(
                c, work_item_id, WorkItemEvent.STEER_UNDELIVERED, {"steer": carried.take()}
            )
        )


async def _steer_waits(db, work_item_id: str, carried: Steer) -> None:
    """A retry's steer the lent resolver was kept from, when the item stops
    before the rerun it was for: back on the row for the next attempt, as at
    the door (`_door_conflict`)."""
    if carried:
        text = carried.take()
        await db.write(lambda c: store.set_steer(c, work_item_id, text))


def _merge_rejected_key(node: ResolvedNode) -> str:
    """The `retry_counters` key that bounds a node's merge-rejection rewinds."""
    return f"{node.id}.on_merge_rejected"


def _span_breach(
    db,
    work_item_id: str,
    key: str,
    cap: Callable[[_policy.Policy | None], _policy.Cap],
    policy: _policy.Policy | None,
) -> tuple[int, _policy.Cap] | None:
    """Whether the next `_restart_span` under `key` would breach its cap, read
    without spending it: `(count, cap)` as that restart would see them, or
    None. The same snapshot rule `store.bump_counter` keeps (a running
    counter's own cap, else `cap(policy)`) and the same `policy.check`."""
    row = db.read(lambda c: store.read_counter(c, work_item_id, key))
    if row is None:
        count, started_at, bound = 1, _now(), cap(policy)
    else:
        count, started_at = row["count"] + 1, row["started_at"]
        bound = _policy.Cap(attempts=row["cap_attempts"], wall_clock_s=row["cap_wall_s"])
    if _policy.check(count=count, started_at=started_at, cap=bound, now=_now()) == "breached":
        return count, bound
    return None


def _stop_span_capped(
    c, work_item_id: str, node: ResolvedNode, key: str, restart_from: str, count: int, bound
) -> None:
    """A node's restarts under `key` are spent: a person decides."""
    reason = f"{key} exhausted after {count - 1} restart(s) from {restart_from!r}"
    capped = {"cycles": count - 1, "attempts": bound.attempts}
    store.mark_needs_human(c, work_item_id, node.id, reason, capped, kind=StopKind.CAP)


def _clear_span_counters(c, work_item_id: str, span) -> None:
    """A fresh fix-loop budget for every execution node among `span`'s: re-running
    a node is a fresh pass over it (Kraft-s7c04.25)."""
    for n in span:
        if isinstance(n.node, ExecNode):
            store.clear_loop_counters(
                c, work_item_id, n.id, _loop_key(n) if n.node.fix_loop else None
            )


def _reopen_gates(c, work_item_id: str, nodes, span: Iterable[int], reason: str) -> None:
    """Reopen every approved gate among the nodes at `span`'s indexes, saying
    `reason`: each one whose approval stands, read gate by gate
    (`gates.gate_cleared`'s read, on the writer's transaction)."""
    for i in span:
        gate = nodes[i]
        upstream = {n.id for n in nodes[: i + 1]}
        if isinstance(gate.node, GateNode) and store.approval_stands(
            c, work_item_id, gate.id, upstream
        ):
            events.append(
                c,
                work_item_id,
                GateEvent.REOPENED,
                {"gate": gate.id, "reason": reason},
                node_id=gate.id,
            )


def _base_change_cap(key: str) -> Callable[[_policy.Policy | None], _policy.Cap]:
    """`<node>.on_base_changed`'s bound: policy.yaml's `loops:`, else its
    `default`."""
    return lambda p: (
        _policy.resolve_cap(p, key) if p is not None else _policy.Cap(attempts=3, wall_clock_s=3600)
    )


def _merge_rejected_cap(key: str) -> Callable[[_policy.Policy | None], _policy.Cap]:
    """`<node>.on_merge_rejected`'s bound: policy.yaml's `loops:`, else
    `MERGE_REJECTED_CAP` -- never the policy's `default`."""
    return lambda p: p.loops.get(key, MERGE_REJECTED_CAP) if p is not None else MERGE_REJECTED_CAP


async def _restart_span(
    db,
    work_item_id: str,
    nodes,
    index: int,
    restart_from: str,
    policy: _policy.Policy | None,
    *,
    key: str,
    cap: Callable[[_policy.Policy | None], _policy.Cap],
    restart_event: ChainEvent,
    reopen_gates: bool,
    reopen_reason: str,
    cause: str | None = None,
    only_if: Callable[[sqlite3.Connection], bool] | None = None,
    clear_counters: bool = True,
    reopen_through: int | None = None,
) -> int | None | Literal[False]:
    """Restart the chain at `restart_from` because node `index` moved the
    worktree base (`base-change-restarts-a-declared-chain-span`) or had its
    merge request rejected by a merge train or queue (`on_merge_rejected`), or
    stop for a human once the node's restarts under `key` are spent. `cap`
    resolves that counter's bound from the policy, `restart_event` records the
    restart -- with `cause` when it is not the event's own (a merge node's
    escalation that committed) -- and `reopen_reason` is what a reopened gate
    says.

    A base change is not an execution failure
    (`base-change-is-not-an-execution-failure`): no recovery ran for it and no
    fix attempt is bumped. Every node in the span gets a fresh fix-loop budget
    instead -- re-running a node is a fresh pass over it, and a clock from
    before the restart would price the new pass at the old one's cost
    (Kraft-s7c04.25). The restarts themselves are bounded by their own
    `<node>.on_base_changed` counter, which the span never clears: a base that
    moves on every pass would otherwise restart forever.

    `reopen_gates` is whether a conflict was resolved to get here (Ruling 162).
    A clean rebase -- the forge's forced rebase included, which succeeds only
    with no textual conflict -- changes nothing a gate saw, so an approved gate
    in the span keeps its approval and the restarted walk passes over it --
    all but a `chain_finalized` one, which reopens (`base_changed`) whatever
    `reopen_gates` says: the span's own fix loops can commit before the walk
    passes it again, and its approval is what lets the merge run. A resolved
    conflict changed code no gate saw: every approved gate in the span
    reopens, and a human approves it again. A merge-rejection rewind always
    reopens them, clean rebase or not, for the same reason as the final gate.

    One transaction, the stop at the cap included: a crash leaves the item on
    node `index` with nothing of the restart written -- where a resume finds an
    unanswered drop (`hold_interrupted_repair`) -- or wholly restarted, never
    with its waits closed and its cursor still on the node. `only_if`, read in
    that transaction first, can refuse it: False, and nothing written.
    `clear_counters` False keeps the span's counters: a door no person asked
    for (`only-a-person-resets-a-cap-counter`). `reopen_through` reopens the
    approved gates past `index` up to and including it as well: the gate a
    retry was at, which handed its door conflict to the node before it
    (`_door_node`).
    """
    node = nodes[index]
    target = next(j for j, n in enumerate(nodes) if n.id == restart_from)
    span = [n for n in nodes[target : index + 1] if isinstance(n.node, ExecNode)]
    if reopen_gates:
        last = index if reopen_through is None else reopen_through + 1
        reopen, reason = range(target, last), reopen_reason
    else:
        # A clean rebase changed nothing a gate saw, but the span's own fix
        # loops can commit before the walk comes back past the final gate:
        # that one reopens all the same, or its approval would let them merge.
        reopen = [
            i
            for i in range(target, index)
            if isinstance(nodes[i].node, GateNode) and nodes[i].node.chain_finalized
        ]
        reason = "base_changed"

    def restart(c) -> int | None | Literal[False]:
        if only_if is not None and not only_if(c):
            return False
        count, started_at, bound = store.bump_counter(c, work_item_id, key, cap(policy))
        if _policy.check(count=count, started_at=started_at, cap=bound, now=_now()) == "breached":
            _stop_span_capped(c, work_item_id, node, key, restart_from, count, bound)
            return None
        _reopen_gates(c, work_item_id, nodes, reopen, reason)
        if clear_counters:
            _clear_span_counters(c, work_item_id, span)
        # No walk observes a wait of this run again, and a later one must not reuse its row.
        store.close_parked_sessions(c, work_item_id, node.id)
        store.stand_at(c, work_item_id, restart_from)
        events.append(
            c,
            work_item_id,
            restart_event,
            {
                "node_id": node.id,
                "restart_from": restart_from,
                "nodes": [n.id for n in span],
                "restart": count,
                **({"cause": cause} if cause else {}),
            },
        )
        return target

    return await db.write(restart)


async def _drift_steer(db, row, worktree, pre_base: str | None, new_base: str | None) -> Steer:
    """What a restarted span is told moved under it."""
    # Named by the base branch it moved on, not the item's own branch.
    base_name = await _builtins.base_branch(db, row["id"], Path(row["repo"]))
    return Steer(
        prompts.rebase_drift_note(worktree, base_name, pre_base or "HEAD", new_base or "HEAD"),
        # Kraft wrote this one, not a person; it must not claim the
        # judge exemption a human's own answer gets.
        source="seeded",
    )


def _cursor(row, nodes) -> tuple[int, int]:
    """Where the item stands: its current node's index and the step group that
    node last began. An item that never reached a node stands at the start."""
    current = row["current_node_id"]
    if current is None:
        return 0, 0
    # A group's body node (`group.node`) stands at the group.
    index = next(
        (i for i, n in enumerate(nodes) if n.id == current or current.startswith(f"{n.id}.")),
        None,
    )
    if index is None:
        raise LookupError(
            f"work item {row['id']!r} stands on node {current!r}, which its chain does not have"
        )
    return index, row["current_step"]


async def _door_conflict(
    db,
    run_dirs,
    work_item_id: str,
    nodes,
    index: int,
    row,
    worktree,
    conflict: str | _builtins.RebaseConflict,
    carried: Steer,
    policy: _policy.Policy | None,
    launch: LaunchContext | None,
    *,
    fallback: bool = False,
    by_person: bool = True,
) -> int | str:
    """A rebase conflict hit before the walk, handed to `nodes[index]`'s
    `on_conflict` handler as the walk would hand a task's (Kraft-e7anb): the
    node to restart at once it is resolved -- the declared span, its approved
    gates reopened -- or the stop it ended in.

    A node that declares no handler takes the library's
    `resolve_rebase_conflict` instead when `fallback` is set: a retry, which is
    someone choosing to go on (`a-retry-hands-its-conflict-to-the-library-
    resolver`). Never past a `chain_finalized` gate, whose approval would let
    code no person saw reach the merge. A retry at a gate hands it to the
    execution node before the gate instead (`_door_node`, Kraft-np3sh), which
    then reruns, and the gate asks again. With no handler either way it stops for
    a human (`rebase-conflict-requires-explicit-handler`), and the steer goes
    back on the row for the attempt that follows -- one addressed to paused
    agent tasks too, which is every steer a paused item takes (Ruling 183).

    A workspace member's conflict (a `RebaseConflict` naming its `member`, from
    a retry's forced rebase, Kraft-ite53) goes to the same handler, briefed on
    the member (`_resolve_member_conflict`); with none, the stop names the
    member's files from the item's checkout and the member's own base.

    Resolved, the forced rebase the member's conflict cut short goes on
    (`_rebase_the_rest`, Kraft-9h6rc): the members after it, then the root,
    whose own conflict goes to the same handler. Each member is handed over
    once: one that conflicts again stops for a person."""
    member = (
        conflict if isinstance(conflict, _builtins.RebaseConflict) and conflict.member else None
    )
    # On the node the person retried, a gate included, not one it borrowed.
    stopped = nodes[index].id
    at = _door_node(nodes, index) if fallback else index
    borrowed = at is not None and at != index
    node = nodes[index if at is None else at]
    declared = node.node.on_base_changed if isinstance(node.node, ExecNode) else None
    handled = declared is not None and declared.on_conflict is not None
    taken = None
    if not handled and at is not None and fallback:
        if taken := _with_fallback_handler(nodes, at, row, launch):
            node, handled = taken, True
    # The person's steer is for the node they retried, not for a handler they
    # never named: it waits for the rerun, or on the row if it stops.
    withheld = taken is not None or borrowed

    async def stop(reason: str, unresolved, kind=StopKind.CONFLICT, facts=None) -> str:
        # The steer waits on the row for the attempt that follows.
        if carried:
            text = carried.take()
            await db.write(lambda c: store.set_steer(c, work_item_id, text))
        if unresolved is not None:
            facts = {"resolved": [], "unresolved": unresolved}
        await db.write(
            lambda c: store.mark_needs_human(
                c, work_item_id, stopped, reason, kind=kind, facts=facts
            )
        )
        return "needs_human"

    def member_stop(member: _builtins.RebaseConflict, again: str = "") -> str:
        advice = _member_advice(member.member, store.branch_for(row), member.base)
        return f"{_member_stopped(member, stopped)}{again}: {member}. {advice}"

    if not handled:
        if member is not None:
            return await stop(member_stop(member), _member_files(member))
        return await stop(str(conflict), _conflicted_paths(worktree))
    budget = store.effective_budget(row, policy.budget if policy else _policy.NO_BUDGET)
    handed: set[str] = set()
    while True:
        result = await _resolve_conflict(
            db,
            run_dirs,
            work_item_id,
            node,
            row,
            worktree,
            [],
            str(conflict),
            steer=None if withheld else carried,
            launch=launch,
            budget=budget,
            round=0,
            loop_severities=policy.loop_severities if policy else _policy.DEFAULT_LOOP_SEVERITIES,
            member=member,
        )
        if result != CONFLICT_RESOLVED:
            if withheld and carried:
                text = carried.take()
                await db.write(lambda c, text=text: store.set_steer(c, work_item_id, text))
            return result
        if member is None:
            # The root's is the forced rebase's last: nothing after it to rebase.
            break
        # The forced rebase stopped at this member, before the members after
        # it and the root: it goes on, or the root stays on its old base
        # until a later retry (Kraft-9h6rc).
        handed.add(member.member)
        try:
            conflict = await _rebase_the_rest(db, run_dirs, work_item_id, row, worktree, stopped)
        except RuntimeError as exc:
            reason = str(exc)
            cause = (
                forge_mod.failure_cause(
                    reason,
                    {"reason": exc.reason} if isinstance(exc, forge_mod.ForgeError) else None,
                )
                or "git"
            )
            return await stop(reason, None, kind=StopKind.INFRA, facts={"cause": cause})
        if conflict is None:
            break
        member = conflict if conflict.member else None
        if member is not None and member.member in handed:
            # Its handler's resolution did not hold: no second hand-over, so a
            # handler that resolves to no effect cannot loop.
            again = " again after its conflict handler resolved it"
            return await stop(member_stop(member, again), _member_files(member))
    target = await _restart_span(
        db,
        work_item_id,
        nodes,
        at,
        # A node with no `on_base_changed` of its own reruns itself on the new base.
        declared.restart_from if declared is not None else node.id,
        policy,
        key=f"{node.id}.on_base_changed",
        cap=_base_change_cap(f"{node.id}.on_base_changed"),
        restart_event=ChainEvent.BASE_CHANGE_RESTART,
        reopen_gates=True,
        reopen_reason="conflict_resolved",
        # Only a person's door gives the span fresh cap counters.
        clear_counters=by_person,
        # A gate between the borrowed node and the one retried saw the code
        # the handler changed too.
        reopen_through=index,
    )
    if target is not None and borrowed:
        # The retry's steer is for the gate and the work after it, where the
        # route checked it could land (`steer_reachable`): never the rerun of
        # the node the gate borrowed, nor anything else ahead of the gate.
        carried.withheld = frozenset(n.id for n in nodes[:index])
    if target is None and withheld and carried:
        # The restart cap is spent: the steer waits for the next attempt.
        text = carried.take()
        await db.write(lambda c: store.set_steer(c, work_item_id, text))
    return "needs_human" if target is None else target


async def _rebase_the_rest(
    db, run_dirs, work_item_id: str, row, worktree, node_id: str
) -> _builtins.RebaseConflict | None:
    """The retry's forced rebase again, once a member's conflict that cut it
    short is resolved (Kraft-9h6rc): what `lifecycle.refresh_base` runs, under
    the same time cap. A member already on its base is not rebased again;
    the members after it and the root are. Their conflict, or None; a root
    that moved records its new `base_ref`, as the retry would have."""
    repo = Path(row["repo"])
    base = await _builtins.base_branch(db, work_item_id, repo)
    hit = db.read(lambda c: caps.for_turn(c, row, node_id))
    deadline = None if hit is None or hit.remaining_s <= 0 else time.monotonic() + hit.remaining_s
    # No `reviewed_head.repin`: the resolved member and the root (its repoint) have moved, so no pin
    # matches them; a later member is re-pinned at the final review the span restart reopens.
    try:
        _, head = await _builtins.rebase_with_members(
            db,
            run_dirs,
            row,
            Path(worktree),
            repo,
            store.branch_for(row),
            base=base,
            remaining=lambda: None if deadline is None else max(0.0, deadline - time.monotonic()),
            members=True,
            force=True,
        )
    except _builtins.RebaseConflict as exc:
        return exc
    if head and head != dispatch._current_base_ref(db, work_item_id):
        verified = {
            "reported_head": head,
            "worktree_head": _config.git_read(
                Path(worktree), "rev-parse", "HEAD", expected_failure=True
            ),
        }

        def moved(c) -> None:
            events.append(
                c, work_item_id, ChainEvent.WORKTREE_REBASE_VERIFIED, verified, node_id=node_id
            )
            store.set_base_ref(c, work_item_id, head)

        await db.write(moved)
    return None


def _door_node(nodes, index: int) -> int | None:
    """The node a retry's door conflict at `nodes[index]` goes to: that node,
    or, at a gate, the execution node before it (Kraft-np3sh), whose rerun is
    the work the gate asks about. None at a gate with none before it, with a
    slice group there (resolving it would rerun every slice), or with a
    `chain_finalized` gate between them, whose approval would stand over what
    the handler changed."""
    if not isinstance(nodes[index].node, GateNode):
        return index
    before = gates.preceding_exec_node(nodes, index)
    if before is None or not isinstance(nodes[before].node, ExecNode):
        return None
    if any(
        isinstance(n.node, GateNode) and n.node.chain_finalized for n in nodes[before + 1 : index]
    ):
        return None
    return before


def lends_resolver(row, node_id: str, launch: LaunchContext | None) -> bool:
    """Whether a retry at `node_id` lends the library's resolver to the node
    its door conflict goes to (`_door_node`, `_with_fallback_handler`): the
    retry door's own question before it forces a rebase of a pushed branch."""
    nodes = chain_of(row).chain.nodes
    index = next((i for i, n in enumerate(nodes) if n.id == node_id), None)
    at = None if index is None else _door_node(nodes, index)
    return at is not None and _with_fallback_handler(nodes, at, row, launch) is not None


def _with_fallback_handler(nodes, index: int, row, launch: LaunchContext | None):
    """`nodes[index]` with the library's rebase-conflict resolver as its
    `on_conflict`, at the path a declared one takes, or None: not an execution
    node, past a `chain_finalized` gate, or no resolver to be had.

    Nor after any gate with no `chain_finalized` one ahead (Kraft-1l7se): a
    node that declares no span reruns only itself, so a gate before it keeps
    its approval over the code the resolver changed, and the final review
    ahead is where a person sees that code before it merges. A gateless chain
    has no approval to keep."""
    node = nodes[index]
    if not isinstance(node.node, ExecNode) or launch is None:
        return None
    if launch.rebase_conflict_handler is None:
        return None
    if any(isinstance(n.node, GateNode) and n.node.chain_finalized for n in nodes[:index]):
        return None
    # A gate that is not `chain_finalized`, last in the chain included, shows
    # a person nothing of what the resolver writes after it.
    if any(isinstance(n.node, GateNode) for n in nodes[:index]) and not any(
        isinstance(n.node, GateNode) and n.node.chain_finalized for n in nodes[index + 1 :]
    ):
        return None
    chain = store.materialized_chain_of(row)
    steps = _fallback_steps(node, chain, launch) if chain is not None else ()
    return replace(node, on_conflict=steps) if steps else None


def _lent(node: ResolvedNode) -> bool:
    """Whether `node`'s `on_conflict` is the library's resolver a retry lent it
    (`_with_fallback_handler`) rather than one its chain declares."""
    declared = node.node.on_base_changed if isinstance(node.node, ExecNode) else None
    return bool(node.on_conflict) and (declared is None or declared.on_conflict is None)


def _fallback_steps(node, chain, launch: LaunchContext) -> tuple:
    """The library's rebase-conflict resolver resolved as `node`'s
    `on_conflict`, or () when the library has none."""
    plan = launch.rebase_conflict_handler(chain, launch.item_repo_id)
    if plan is None:
        return ()
    path = PATH_SEPARATOR.join((node.id, "on_base_changed", "on_conflict"))
    return plan.resolve_steps(path, node.scopes, node.runner)


def fallback_resolver_task(chain, path: str, launch: LaunchContext):
    """The task at `path` when it is the library's resolver a retry ran as a
    node's `on_conflict` (`_with_fallback_handler`), or None. It is in no
    snapshot, so a reader that looks a session's hook point up in the chain
    (the permission gate, the straggler sweep after a re-adoption) asks here
    next."""
    node = revision.fallback_resolver_node(chain, path)
    if node is None or launch.rebase_conflict_handler is None:
        return None
    tasks = (t for step in _fallback_steps(node, chain, launch) for t in step.tasks)
    return next((t for t in tasks if t.path == path), None)


async def run_once(
    db,
    run_dirs,
    *,
    work_item_id: str,
    bd_cwd: str | None = None,
    start_index: int | None = None,
    start_step: int | None = None,
    policy: _policy.Policy | None = None,
    steer: str | None = None,
    steer_source: str = "human",
    steer_to: dict[str, str] | None = None,
    launch: LaunchContext | None = None,
    conflict: str | _builtins.RebaseConflict | None = None,
    conflict_fallback: bool = False,
    by_person: bool = True,
) -> str:
    """The one way into the walk.

    Every door that *resumes* an item -- `/resume`, crash resume
    (`resuming.resume`), the rate-limit and CI-wait pollers -- passes no
    position: the walk starts at the item's own cursor, `current_node_id` and
    the step group `current_step` last began, so work that completed before the
    stop is not rerun (`resume-preserves-completed-work`, Kraft-c3dab). A door
    that *moves* the item -- a retry, a skip, a gate decision -- passes
    `start_index` (and `start_step`) to say where it moved it to.

    The item's status is read before every node: a walk only runs an `active`
    item, and every result is returned as it is, never remapped (Kraft-z0hah).

    `conflict` is a rebase conflict the door itself hit refreshing the worktree
    before the walk (`/retry`, `/resume`). It goes to the starting node's
    `on_base_changed.on_conflict` handler exactly as a task's conflict would
    inside the walk, and stops for a human only when there is none (Kraft-e7anb).
    A workspace member's comes as its `RebaseConflict`, naming the member, and
    goes to that handler briefed on the member (Kraft-ite53).
    `conflict_fallback` (a retry's) lets a node with none take the library's
    resolver instead (`_door_conflict`). `by_person` is whether a person asked
    for the door: only then does the restart a resolved conflict makes give
    the span fresh cap counters (`only-a-person-resets-a-cap-counter`).
    """
    # the note is good for one agent launch, whichever task gets there first
    carried = Steer(steer, source=steer_source, to=steer_to)
    row = db.read(
        lambda c: c.execute("SELECT * FROM work_items WHERE id = ?", (work_item_id,)).fetchone()
    )
    if row is None:
        raise LookupError(f"unknown work_item {work_item_id!r}")
    if row["status"] in ENDED:
        # Whatever door got here, an ended item's chain does not run again
        # (Kraft-dncfg) -- not even the bookkeeping and worktree set-up below.
        return row["status"]
    nodes = chain_of(row).chain.nodes
    if start_index is None:
        start_index, cursor_step = _cursor(row, nodes)
        # A skip of the last node has no next node to stand the cursor on (`skip_node`): a walk
        # from the cursor counts it passed. Only the last: a rejection's re-run or a held restart
        # stands the cursor on a node, with no `node_started`, that must run.
        if start_index == len(nodes) - 1 and db.read(
            lambda c: store.passed_by_skip(c, work_item_id, nodes[-1].id)
        ):
            start_index, cursor_step = len(nodes), 0
        start_step = cursor_step if start_step is None else start_step
    elif start_step is None:
        start_step = 0
    # A walk entering where the item's pending rejection re-enters is that
    # rejection's re-run, whichever door started it (a person's reject, a gate
    # reviewer's verdict, a held re-run's resume): its note is for that node.
    rejected = db.read(lambda c: store.last_rejection(c, work_item_id)) if carried else None
    if (
        rejected is not None
        and start_index < len(nodes)
        and rejected.get("node") == nodes[start_index].id
    ):
        carried.node = rejected["node"]
    # Record the chain as loaded before touching the filesystem: this is
    # bookkeeping about the item, not about the worktree, and a work item
    # whose worktree can never be created (bad repo, git failure) must still
    # end up with a `chain_loaded` event and a non-NULL `current_node_id` --
    # otherwise it looks indistinguishable from a crash between
    # create_work_item and the first load_chain (see the `cur is None`
    # branch in `kraft.executor.resuming.resume`), and the WS gets fewer
    # events than a client waiting on this chain to progress at all is
    # entitled to expect.
    if start_index == 0 and not await db.write(
        lambda c: store.load_chain(c, work_item_id, nodes[0].id)
    ):
        # Its one-off chain changed after the claim and awaits a person again.
        await db.write(
            lambda c: store.mark_needs_human(
                c,
                work_item_id,
                nodes[0].id,
                "this item's one-off chain changed before it started and needs approval "
                "again: a person approves it in the web UI, on a computer or a phone, "
                "then starts it",
                kind=StopKind.CONFIG,
            )
        )
        return "needs_human"

    # Kraft-tsfpk: a bd dependency the tracker already knows about (`bd dep
    # add ... --type blocks`) must stop this walk before it spends a paid
    # agent session re-discovering the blocker from prose. Checked once per
    # dispatch attempt -- intake, resume, retry, and every poller re-entry all
    # pass through here -- not once per node inside the loop below: a merge
    # landing mid-walk is the rare case, and a `bd blocked` call on every node
    # buys correctness nobody has hit yet at the cost of one more subprocess
    # launch per node, every walk, forever.
    #
    # `row["bead_id"]` alone is a near-no-op for the case that motivated this
    # bead (plan-review finding 1): `entry.intake` files a *fresh* tracking
    # bead for every manually created item, and a brand-new bead has no `bd
    # dep` edges of its own -- `bead_id`'s own `blocked_by` is always `[]`.
    # The real edges live on the source beads the item states in
    # `implements_beads` at intake.
    # Both go into the one `bd blocked --json` call.
    bead_ids = [i for i in (row["bead_id"], *entry._implements_beads(row)) if i]
    if bead_ids:
        # `row["bead_cwd"] or bd_cwd`, the same precedence
        # `entry.close_beads` (`entry.py:221`) already uses -- not `bd_cwd or
        # row["repo"]`. With `KRAFT_BD_CWD` set instance-wide, a bead filed
        # into a per-repo workspace must still be looked up there, or it
        # silently never reads as blocked (plan-review finding 4).
        blocked_by = await beads.blocked_by(bead_ids, cwd=row["bead_cwd"] or bd_cwd)
        # Blockers that are themselves part of this item's own bead set
        # (e.g. two bundled beads with a `blocks` edge between them) aren't
        # external dependencies -- this walk is how they get implemented.
        blocked_by = [b for b in blocked_by if b not in set(bead_ids)]
        if blocked_by:
            await db.write(
                lambda c: store.mark_blocked_by_dependency(
                    c, work_item_id, nodes[min(start_index, len(nodes) - 1)].id, blocked_by
                )
            )
            return "paused"

    # Before the first dispatch, not inside the `env_setup` node: `default.yaml`
    # runs `spec` and `plan` first, and both need a checkout — and, for `plan`'s
    # attached-spec fallback to have anything to find, attachments already
    # copied in — to write into.
    #
    # A git failure here (bad repo, no permission, ...) is attributed to the
    # node that was about to dispatch rather than left to `kraft.api.deps.guard`'s bare
    # crash handler: this call moved out of `env_setup`'s own session so spec
    # and plan can use the checkout too, but the observable shape of "a node
    # failed to start" -- node_started, then needs_human naming it -- should
    # not disappear just because the failure now happens a moment earlier.
    try:
        # A Kit is fetched and lowered first: every read of the sandbox below
        # reads it from the cache, so a fresh Kit could never start without
        # this (spec §9.5).
        await dispatch.ensure_kit(row, launch)
        # Before the worktree is touched at all: host git in a member or a
        # nested repository runs what a sandboxed worker planted in its
        # config (Kraft-nx4id, Kraft-ju36l).
        stops.refuse_planted_repos(row, launch, inplace.item_folder(run_dirs, row))
        # A sandboxed item's setup_command runs in its sandbox, never on the
        # host (Kraft-p8nem).
        sandbox = dispatch.item_sandbox(row, launch)
        # Its setup command passes only the env names the item was filed with.
        repo_entry = dispatch.frozen_repo_entry(row, launch.repo_entry if launch else None)
        worktree = await _builtins.ensure_worktree(
            db,
            run_dirs,
            repo=row["repo"],
            work_item_id=work_item_id,
            attachments=entry.attachments_of(row),
            repo_entry=repo_entry,
            sandbox=sandbox,
            repositories=launch.repositories if launch else None,
        )
        # What the deleted `env_setup` node used to do, as implicit runtime
        # preparation: V1 has no builtin action for it, and every node from the
        # first one on can commit, so the environment the repo declares has to
        # be there before anything dispatches. Recorded as an event rather than
        # a session -- there is no task here to own one; `kraft view events` is
        # where a human reads the report back.
        #
        # Only when the walk is actually starting, unlike `ensure_worktree`
        # above it. `env_setup` was an ordinary node, so a re-entry at
        # `start_index > 0` skipped it -- and `run_once` is re-entered that way
        # by the wait scheduler (once per observation of an external wait),
        # `rate_limit_retry`, gate approval and every `/retry`. Running the
        # repo's `setup_command` per dispatch attempt rather than per item would
        # re-`uv sync` a worktree dozens of times over one CI wait and append
        # its whole stdout to the events table each time.
        report = (
            await _builtins.prepare_runtime(
                worktree,
                Path(row["repo"]),
                repo_entry,
                sandbox=sandbox,
                # Its members now exist, checked out by Kraft just above.
                checkout=stops.sandbox_checkout(row, launch, worktree) if sandbox else None,
                carried_record=item_paths.carried_record(run_dirs, work_item_id),
            )
            # Never in place: the person's checkout is already set up.
            if start_index == 0 and not inplace.is_in_place(row)
            else None
        )
    except (RuntimeError, _config.ConfigError) as exc:
        # Past the end (a skip passed the last node): stopped on the last, never entered, or
        # its `node_started` would undo the skip (`store.passed_by_skip`).
        failing_node = nodes[min(start_index, len(nodes) - 1)].id
        reason = str(exc)
        kind = StopKind.CONFIG if isinstance(exc, _config.ConfigError) else StopKind.INFRA
        # A token stop (a base fetch the account's token could not authenticate) names it.
        cause = getattr(exc, "account", "") and forge_mod.failure_cause(
            reason, {"reason": getattr(exc, "reason", None)}
        )
        facts = {"cause": cause, "account": exc.account, "source": exc.source} if cause else None
        if start_index < len(nodes):
            await node_runs.entered(
                db, inplace.item_folder(run_dirs, row), work_item_id, failing_node
            )
        await db.write(
            lambda c: store.mark_needs_human(
                c, work_item_id, failing_node, reason, kind=kind, facts=facts
            )
        )
        return "needs_human"
    if report is not None:
        await db.write(
            lambda c: events.append(
                c,
                work_item_id,
                ChainEvent.WORKTREE_PREPARED,
                {"report": report},
                node_id=nodes[start_index].id,
            )
        )

    i = start_index
    step = start_step
    # The node a retry starts at keeps the library's resolver for a conflict
    # its own tasks hit on this first walk of it, not only for one the door's
    # refresh hit: that refresh skips a pushed branch, so the forced rebase
    # a gate rejection asks of it conflicts here instead (Kraft-o2yfb).
    lend_at = i if conflict_fallback else None
    # A task retry keeps its completed siblings (`task-retry-reruns-that-task-
    # and-later-work`) -- read off the fork rather than passed in, so a crash
    # resume that lands back on the retried step keeps them too.
    fork = db.read(lambda c: store.current_fork(c, work_item_id))
    preserve = fork.preserved if fork is not None and fork.start == (i, step) else frozenset()
    if conflict is not None:
        target = await _door_conflict(
            db,
            run_dirs,
            work_item_id,
            nodes,
            # Past the end: the last node's handler, as when the cursor stood on it.
            min(i, len(nodes) - 1),
            row,
            worktree,
            conflict,
            carried,
            policy,
            launch,
            fallback=conflict_fallback,
            by_person=by_person,
        )
        if isinstance(target, str):
            return target
        # The door's conflicts were this retry's one lend: one in the walk stops.
        i, step, preserve, lend_at = target, 0, frozenset(), None
    while i < len(nodes):
        # Kraft-e7pm: a session verdict of "paused" is not the only way a walk
        # has to stop. Pausing between two nodes' dispatches leaves no live
        # session to signal at all -- the SIGTERM path in `pause_work_item`
        # never fires -- so without this read the loop would march straight
        # into the next node reading a row that already says paused. One read
        # per node; every non-active status (paused, needs_human by any other
        # door, abandoned) gets the same "paused" verdict every caller of
        # `run_once`/`run` already knows how to handle -- there is nothing a
        # second string would let a caller do that this doesn't.
        now = db.read(
            lambda c: c.execute(
                "SELECT status, materialized_chain, run_chain FROM work_items WHERE id = ?",
                (work_item_id,),
            ).fetchone()
        )
        if now["status"] not in HOLDS_SLOT:
            return "paused"
        # A chain revised under this walk (an applied item draft) is the one it
        # goes on with, at this node boundary and never inside a node: the node
        # running keeps the steps and tasks it started with. Parsed only on a
        # change; `row` is re-read with it, as dispatch reads the chain's
        # policy from it. The walk's place is found by id, anchored on the node
        # before `i` (the one just completed): `revision.revise` freezes every
        # node at or before the one the item stands on, so that node is where
        # it was and the next one to run follows it. A chain where it is not
        # -- gone, or at another position, which only a writer that skips
        # `revise` could make -- stops the item rather than run on a guessed
        # index. The chain-revision gate never needed this: its approval
        # starts a fresh walk, which loads the revised chain.
        if (now["materialized_chain"], now["run_chain"]) != (
            row["materialized_chain"],
            row["run_chain"],
        ):
            row = db.read(
                lambda c: c.execute(
                    "SELECT * FROM work_items WHERE id = ?", (work_item_id,)
                ).fetchone()
            )
            fresh = chain_of(row).chain.nodes
            if i > 0:
                anchor = nodes[i - 1].id
                at = next((k for k, n in enumerate(fresh) if n.id == anchor), None)
                if at != i - 1:
                    where = "is gone" if at is None else f"moved from position {i - 1} to {at}"
                    reason = (
                        f"the chain changed under this walk and {anchor!r}, the node it last "
                        f"completed, {where}; retry the item to walk the new chain"
                    )
                    await _report_if_undelivered(db, work_item_id, carried)
                    await db.write(
                        lambda c, node_id=anchor, why=reason: store.mark_needs_human(
                            c, work_item_id, node_id, why, kind=StopKind.CONFIG
                        )
                    )
                    return "needs_human"
            nodes = fresh
            continue
        node = nodes[i]
        # A gate is an ordered node of its own (`gate-is-an-ordered-node`): it
        # runs nothing, so it is recognised here rather than after an execution
        # node's own tasks. `maybe_gate` answers False for a gate this item has
        # already cleared, which is what lets a resumed walk pass one.
        # A gate that already carries a person's unanswered must-fix does not
        # open (review threads anywhere §1, Review Focus 1): checked ahead of
        # `maybe_gate` so the gate is never requested at all while it would
        # bounce. Cheap on every non-gate node: `bounce_on_feedback` returns
        # `None` on its own first `isinstance` check.
        bounced = await gates.bounce_on_feedback(db, work_item_id, nodes, i, policy)
        if bounced is not None:
            await _report_if_undelivered(db, work_item_id, carried)
            i, carried = bounced[0], Steer(bounced[1], source="human", node=nodes[bounced[0]].id)
            step, preserve = 0, frozenset()
            continue

        if await gates.maybe_gate(db, work_item_id, nodes, i, run_dirs, policy):
            await _report_if_undelivered(db, work_item_id, carried)
            # Nothing unanswered is a must-fix at this point, unless the
            # reject cap stopped the bounce above -- either way, the reply
            # agent (the one that wrote the code) answers every unanswered
            # thread the gate opens carrying.
            await gates.reply_at_gate(
                db, run_dirs, work_item_id=work_item_id, gate=node.id, nodes=nodes, launch=launch
            )
            return "awaiting_gate"
        if isinstance(node.node, GateNode):
            # Cleared: its approval already completed it (`store.approve_gate`),
            # and entering it again would stamp a second `node_started` on a
            # decision the item already has.
            i += 1
            step = 0
            continue
        lent, lend_at = i == lend_at and not node.on_conflict, None
        if lent and (taken := _with_fallback_handler(nodes, i, row, launch)):
            node = taken
        else:
            lent = False
        base_change = node.node.on_base_changed if isinstance(node.node, ExecNode) else None
        pre_base = dispatch._current_base_ref(db, work_item_id) if base_change else None
        # A move this node made before a person's stop still counts on this walk.
        held, members_held = None, 0
        if base_change is not None:
            start = next(j for j, n in enumerate(nodes) if n.id == base_change.restart_from)
            rerun = frozenset(n.id for n in nodes[start + 1 : i + 1])
            held = db.read(
                lambda c, n=node.id, r=rerun: store.held_base_move(c, work_item_id, n, r)
            )
            # A workspace member's move holds no base of the item's own ("").
            pre_base = held or pre_base
            members_held = db.read(lambda c, n=node.id: store.member_moves_held(c, work_item_id, n))
        if isinstance(node.node, GroupNode):
            from kraft.executor import slices

            result = await slices.walk_group(
                db,
                run_dirs,
                work_item_id,
                node,
                row,
                worktree,
                policy=policy,
                steer=carried,
                launch=launch,
                start_step=step,
            )
        else:
            result = await walk_node(
                db,
                run_dirs,
                work_item_id,
                node,
                row,
                worktree,
                policy=policy,
                # `carried` empties itself on the first agent launch, so the note reaches
                # the next agent to run and no later one
                steer=carried,
                launch=launch,
                start_step=step,
                preserve=preserve,
            )
        step = 0  # only the entry node resumes mid-way
        preserve = frozenset()
        if result in ("paused", "needs_human", RATE_LIMITED, WAITING):
            # This call is ending without giving `node` -- or any later node
            # in this same run_once, since none of these statuses continue
            # the loop -- a chance to consume `carried` beyond what it just
            # got. Report it here, once, for all four statuses (Kraft-s7c04.50).
            await _report_if_undelivered(db, work_item_id, carried)
            # A base the node moved before it stopped (its CI wait's conflict
            # rebase, then a wait still pending or a failed push) is the entry
            # base of the next call, which then sees no move. At Kraft's own
            # park, stand the item at the restart now. A person's stop stays on
            # the node they are looking at, where their steer or answer lands:
            # the move is recorded, and the next walk of this node restarts.
            # Neither for an item another door has since taken.
            if base_change is not None and dispatch._current_base_ref(db, work_item_id) != pre_base:
                parked = result in (RATE_LIMITED, WAITING)
                seen: list[str] = []

                def ours(c, parked=parked, result=result, seen=seen) -> bool:
                    # Read in the writing transaction. A poller re-entering the park
                    # writes `active` and nothing else, and no other door can start
                    # a walk while this one runs, so that is still this walk's item;
                    # a pause or an end is not.
                    status = c.execute(
                        "SELECT status FROM work_items WHERE id = ?", (work_item_id,)
                    ).fetchone()["status"]
                    seen.append(status)
                    return status in ((result, WorkItemStatus.ACTIVE) if parked else (result,))

                if parked:
                    key = f"{node.id}.on_base_changed"
                    restarted = await _restart_span(
                        db,
                        work_item_id,
                        nodes,
                        i,
                        base_change.restart_from,
                        policy,
                        key=key,
                        cap=_base_change_cap(key),
                        restart_event=ChainEvent.BASE_CHANGE_RESTART,
                        reopen_gates=False,
                        reopen_reason="conflict_resolved",
                        only_if=ours,
                    )
                    if restarted is None:
                        return "needs_human"
                    if restarted is not False and seen[-1] == WorkItemStatus.ACTIVE:
                        # Claimed back already (the pollers wait for this walk to
                        # return, `waits.tick`): no walk can start while this one runs,
                        # so this one carries on. `carried` was reported above.
                        new_base = dispatch._current_base_ref(db, work_item_id)
                        carried = await _drift_steer(db, row, worktree, pre_base, new_base)
                        i = restarted
                        continue
                elif held is None:

                    def hold(c, n=node.id, b=pre_base) -> None:
                        if ours(c):
                            events.append(
                                c,
                                work_item_id,
                                ChainEvent.BASE_MOVE_HELD,
                                {"node_id": n, "before": b or ""},
                            )

                    await db.write(hold)
            return result
        if result in (MERGE_REWIND, MERGE_REPAIRED, ESCALATION_COMMITTED):
            # Ahead of the base-change branch: Kraft's own forced rebase on the
            # drop moved `base_ref` too, and on a node declaring both policies
            # this restart, its own cap and its note are the ones that apply.
            # A merge node's escalation that committed rewinds the same way,
            # under the same cap: its change too must pass the final gate.
            rejected = node.node.on_merge_rejected
            key = _merge_rejected_key(node)
            committed = result != MERGE_REWIND
            escalated = result == ESCALATION_COMMITTED
            why = "escalation_committed" if escalated else "merge_rejected"
            if committed and _span_breach(db, work_item_id, key, _merge_rejected_cap(key), policy):
                # The cap was read before the repair ran (an escalation's not
                # at all). Its commit is still unseen: held before the cap stop
                # below is written, so a crash between the two never leaves
                # the item stopped on this node.
                await _hold_at_restart(db, work_item_id, nodes, i, rejected.restart_from, why)
            target = await _restart_span(
                db,
                work_item_id,
                nodes,
                i,
                rejected.restart_from,
                policy,
                key=key,
                cap=_merge_rejected_cap(key),
                restart_event=ChainEvent.MERGE_REJECTION_RESTART,
                # Both: a clean rebase too, since the rewound span's own fix
                # loops can commit before any gate sees the head again.
                reopen_gates=True,
                reopen_reason=why,
                cause="escalation" if escalated else None,
            )
            await _report_if_undelivered(db, work_item_id, carried)
            if target is None:
                if committed:
                    # Again, for a clock that ran out between the two reads.
                    await _hold_at_restart(db, work_item_id, nodes, i, rejected.restart_from, why)
                return "needs_human"
            if escalated:
                note = prompts.escalation_rewind_note(node.id, rejected.restart_from)
            else:
                drop = db.read(lambda c, n=node.id: _latest_drop(c, work_item_id, n)) or {}
                note = prompts.merge_rewind_note(drop, rejected.restart_from)
            carried = Steer(note, source="seeded")
            i = target
            continue
        if result == CONFLICT_RESOLVED and base_change is None:
            # The lent resolver rebased a node that declares no
            # `on_base_changed`: it reruns itself on the new base, as at the door.
            key = f"{node.id}.on_base_changed"
            target = await _restart_span(
                db,
                work_item_id,
                nodes,
                i,
                node.id,
                policy,
                key=key,
                cap=_base_change_cap(key),
                restart_event=ChainEvent.BASE_CHANGE_RESTART,
                reopen_gates=True,
                reopen_reason="conflict_resolved",
                clear_counters=by_person,
            )
            if target is None:
                await _steer_waits(db, work_item_id, carried)
                return "needs_human"
            i = target
            continue
        new_base = dispatch._current_base_ref(db, work_item_id) if base_change else None
        if base_change is not None and (
            result in (BASE_MOVED, CONFLICT_RESOLVED)
            or new_base != pre_base
            # A member's move, held where it was made (`forge.run`, `builtins._rebase_members`)
            # or one this walk repaired.
            or held == ""
            or db.read(lambda c, n=node.id: store.member_moves_held(c, work_item_id, n))
            > members_held
        ):
            key = f"{node.id}.on_base_changed"
            target = await _restart_span(
                db,
                work_item_id,
                nodes,
                i,
                base_change.restart_from,
                policy,
                key=key,
                cap=_base_change_cap(key),
                restart_event=ChainEvent.BASE_CHANGE_RESTART,
                reopen_gates=result == CONFLICT_RESOLVED,
                reopen_reason="conflict_resolved",
                clear_counters=by_person or not (lent and result == CONFLICT_RESOLVED),
            )
            if target is None:
                if lent and result == CONFLICT_RESOLVED:
                    await _steer_waits(db, work_item_id, carried)
                else:
                    await _report_if_undelivered(db, work_item_id, carried)
                return "needs_human"
            if not (lent and result == CONFLICT_RESOLVED and carried):
                # `carried` is about to be replaced by Kraft's own drift note -- if
                # the original steer survived this far untaken, report it before
                # it is overwritten (Kraft-s7c04.50). A retry's steer the lent
                # resolver was kept from goes on to the rerun instead, as at the door.
                await _report_if_undelivered(db, work_item_id, carried)
                carried = await _drift_steer(db, row, worktree, pre_base, new_base)
            i = target
            continue
        # Only reached after `node` *completed* -- every stop above already
        # returned, and the base-change branch already `continue`d -- so a
        # poller resuming a `waiting` node (`resuming.resume`, which passes no
        # `start_index` and never reads a rewind) can never jump here
        # (review threads anywhere §1, Review Focus 2).
        rewind = db.read(lambda c: store.pending_rewind(c, work_item_id))
        if rewind is not None:
            j = next((k for k, n in enumerate(nodes) if n.id == rewind["target"]), None)
            if j is not None and j <= i:
                # A person asked for changes at an earlier node while this one
                # ran: go back now it has completed.
                await _report_if_undelivered(db, work_item_id, carried)
                carried = Steer(rewind["note"], source="human")
                i, step, preserve = j, 0, frozenset()
                continue
        if carried.node == node.id:
            # A rejection's note, unspent by the node it was for (Kraft-aio76).
            await _report_if_undelivered(db, work_item_id, carried)
        i += 1

    # The whole chain ran to completion without any node's dispatch ever
    # taking `carried` -- e.g. every remaining node was builtin/subprocess
    # only. Report it the same as every other exit (Kraft-s7c04.50).
    await _report_if_undelivered(db, work_item_id, carried)
    if store.is_child(row):
        # What the join replays: the commit the child's review saw, not whatever
        # its branch is later moved to.
        head = _config.git_read(Path(worktree), "rev-parse", "HEAD")
        if head:
            await db.write(lambda c: store.pin_head(c, work_item_id, head))
    await db.write(lambda c: store.mark_completed(c, work_item_id))
    await entry.close_beads(db, row, bd_cwd, run_dirs)
    return "completed"


async def run(
    db,
    run_dirs,
    *,
    work_item_id: str,
    bd_cwd: str | None = None,
    start_index: int | None = None,
    start_step: int | None = None,
    policy: _policy.Policy | None = None,
    steer: str | None = None,
    steer_source: str = "human",
    steer_to: dict[str, str] | None = None,
    launch: LaunchContext | None = None,
    on_approve: OnApprove | None = None,
    conflict: str | _builtins.RebaseConflict | None = None,
    conflict_fallback: bool = False,
    by_person: bool = True,
) -> str:
    status = await run_once(
        db,
        run_dirs,
        work_item_id=work_item_id,
        bd_cwd=bd_cwd,
        start_index=start_index,
        start_step=start_step,
        policy=policy,
        steer=steer,
        steer_source=steer_source,
        steer_to=steer_to,
        launch=launch,
        conflict=conflict,
        conflict_fallback=conflict_fallback,
        by_person=by_person,
    )
    status = await gates.review_gates(
        status,
        db,
        run_dirs,
        work_item_id=work_item_id,
        policy=policy,
        launch=launch,
        bd_cwd=bd_cwd,
        on_approve=on_approve,
    )
    return await gates.auto_escalate_stuck(
        status,
        db,
        run_dirs,
        work_item_id=work_item_id,
        policy=policy,
        launch=launch,
        bd_cwd=bd_cwd,
        on_approve=on_approve,
    )
