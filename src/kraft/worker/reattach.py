from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import time
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path

import psutil

from kraft import caps, events, gate_review, ids, inplace, item_paths, outputs, store
from kraft import harness as _harness
from kraft import policy as _policy
from kraft import usage as _usage
from kraft.adapters import agent as _agent
from kraft.adapters import subprocess as _subprocess
from kraft.adapters.subprocess import (
    _kill_group,
    _progress_usage,
    _resolve_exit_file,
    _resolve_result_file,
    capture_outputs,
    close_egress,
    fail_abandoned_jobs,
    note_cut_off_subagents,
    read_result_fields,
    record_oom_kill,
)
from kraft.config import ConfigError
from kraft.executor import gates, walk
from kraft.executor.context import LaunchContext, OnApprove
from kraft.executor.dispatch import ESCALATION_HOOK, sweep_stragglers
from kraft.proc_identity import identity_ok as _identity_ok
from kraft.proc_identity import pid_alive as _pid_alive
from kraft.remote import local_link as _local_link
from kraft.remote import respawn as _remote_respawn
from kraft.store._common import _now, _span_ms
from kraft.templates.models import AgentTask, TaskScope
from kraft.vocab import (
    ENDED,
    HOLDS_SLOT,
    LIVE,
    EscalationEvent,
    LimitEvent,
    SandboxEvent,
    SessionStatus,
    StopKind,
    WorkItemStatus,
)
from kraft.vocab.sql import in_list
from kraft.worker import backends as _backends
from kraft.worker import channel as _channel
from kraft.worker import sandbox as _sandbox
from kraft.worker.egress import PhaseLists
from kraft.worker.env import worker_env
from kraft.worker.inject import InjectRule

logger = logging.getLogger(__name__)

#: Runs a coroutine as its work item's own task (`api.deps.spawn`), where a
#: door sees it and stops it.
Spawn = Callable[[str, Coroutine], None]

#: Only a session started this recently gets the grace retry below --
#: Kraft-s7c04.51. The live incident this fixes was 13.6s old
#: (worker_session_started -> session_unknown) when it was declared
#: unconfirmed; this threshold needs comfortable margin above that, not just
#: above zero, or the fix does not even cover the case that motivated it.
#: Not a policy knob: no evidence yet that anyone would want to tune it, and
#: the campaign's own standing lesson is not to build configurability ahead
#: of a need for it.
_REATTACH_GRACE_AGE_MS = 30_000
_REATTACH_GRACE_RETRY_DELAY_S = 2.0


@dataclass
class ReattachSummary:
    """What startup found of the sessions that were running. Every session
    is named `<wid>/<sid>` (`ids.session_ref`): a session id is unique only
    within its item."""

    scanned: int = 0
    adopted: list[str] = field(default_factory=list)
    resolved_from_file: list[str] = field(default_factory=list)
    unknown: list[str] = field(default_factory=list)
    resumed_work_items: list[str] = field(default_factory=list)


def still_orphaned(conn, unknown: list[str]) -> list[str]:
    """Those of `unknown` (sessions startup could not confirm, which stopped
    their items) that still stand: the item is still stopped, and has started
    no session since. A retry that went on to complete must not leave
    `/health`, and so `kraft admin doctor`, failing until the next restart.

    Each is a `<wid>/<sid>` reference startup built (`ids.session_ref`): a
    session id is unique only within its item. The summary lives in this
    process alone, so no reference in it predates that."""
    if not unknown:
        return []
    refs = [ids.parse_session_ref(ref) for ref in unknown]
    marks = ",".join("?" * len(refs))
    rows = conn.execute(
        f"SELECT s.work_item_id, s.id FROM worker_sessions s "
        f"JOIN work_items w ON w.id = s.work_item_id "
        f"WHERE s.id IN ({marks}) AND w.status = ? AND NOT EXISTS ("
        "SELECT 1 FROM worker_sessions n WHERE n.work_item_id = s.work_item_id "
        "AND n.rowid > s.rowid)",
        (*(sid for _w, sid in refs), WorkItemStatus.NEEDS_HUMAN),
    ).fetchall()
    kept = {(r["work_item_id"], r["id"]) for r in rows}
    return [ref for ref, pair in zip(unknown, refs, strict=True) if pair in kept]


def _reap(pid: int) -> None:
    """Reap `pid` if it is this process's own child, as the group's leader is
    when a test launched it: a zombie leader still counts as a member of its
    group (`_kill_group`). Not a child: nothing to do."""
    try:
        os.waitpid(pid, os.WNOHANG)
    except ChildProcessError:
        pass


def launched_group(pid: int, pid_start_time) -> bool:
    """Whether `pid` is still the process Kraft launched, leading its own
    group: a row left after it died may name a pid reused by anyone, a
    person included. Never signal a group this denies."""
    try:
        return _identity_ok(pid, pid_start_time) and os.getpgid(pid) == pid
    except OSError:
        return False


def interrupt_group(pid: int | None, *, started: float | None) -> None:
    """SIGINT the session's whole process group.

    Sessions are launched with `start_new_session=True`, so the child is its own
    group leader — signalling the group reaches an agent CLI's own children too,
    which a bare kill(pid) would orphan.

    SIGINT, not SIGTERM (Kraft-s7c04.18). An agent CLI treats SIGINT as "stop
    this turn" and flushes its result envelope on the way out; SIGTERM kills it
    without a word. That envelope carries `total_cost_usd`, and it is the only
    cost figure Kraft will ever have for a session a human interrupted -- with
    SIGTERM, 71 of 71 paused sessions recorded NULL cost. Measured against
    claude 2.1.273: SIGTERM mid-turn produced no further output at all, SIGINT
    produced `[Request interrupted by user]` and a complete result line.

    Still only the first rung. `adapters.subprocess.run_task` waits for the
    flush and then `_kill_group` runs the existing SIGTERM -> SIGKILL ladder, so
    a hook that ignores SIGINT dies exactly as promptly as it did before.
    """
    if pid is None:
        return
    if not launched_group(pid, started):
        logger.warning("session pid %s is no longer the process Kraft launched; not signalled", pid)
        return
    try:
        os.killpg(pid, signal.SIGINT)
    except (ProcessLookupError, PermissionError):
        pass  # already gone, or not ours — the row still moves to paused


async def reap_stopped(db, grace: float = 2.0) -> list[int]:
    """At startup, before anything starts: the process groups of in-place
    sessions written stopped that are still running, a stopped server having
    never finished their kill. Of any age, not only `store.REAP_WINDOW_S`'s:
    the server may have been down longer, and one past the window holds no
    checkout while it still writes there. Only groups `launched_group`
    confirms. Returns their pids."""
    rows = db.read(lambda c: store.recently_stopped(c, within=None))
    pids = sorted(
        {
            r["session_pid"]
            for r in rows
            # The pid first: almost all are dead, and is_in_place parses a chain.
            if launched_group(r["session_pid"], r["session_started"]) and store.is_in_place(r)
        }
    )
    await asyncio.gather(*(_kill_group(pid, grace) for pid in pids))
    return pids


def _is_young(started_at) -> bool:
    """Within `_REATTACH_GRACE_AGE_MS` of now -- young enough that
    `_identity_ok`'s answer may not have settled (Kraft-s7c04.51). A row with
    no usable `started_at` is not young: without an age there is no evidence
    the identity check was premature, and guessing "young" would hand a grace
    retry to every such row.
    """
    age_ms = _span_ms(started_at, _now())
    return age_ms is not None and age_ms < _REATTACH_GRACE_AGE_MS


def _identity_mismatch_reason(pid: int | None, pid_start_time) -> str:
    """Which specific check `_identity_ok` failed, for the `session_unknown`
    event a caller writes right after -- Kraft-s7c04.51: a session reattach
    called unconfirmed 13 seconds after it started, and answering "was it
    dead, or a mismatch, or never recorded a start time at all" took a live
    agent minutes of reverse-engineering from a restart timestamp. Recording
    it here means the next occurrence doesn't need that."""
    if pid is None:
        # Before any other check: `psutil.Process(None)` is not an error, it
        # is *this* process -- so falling through would report Kraft's own
        # create_time as the session's `observed=`, inside the one diagnostic
        # this exists to make trustworthy.
        return "no pid recorded"
    if pid_start_time is None:
        return "no pid_start_time recorded"
    if not _pid_alive(pid):
        return f"pid {pid} is not alive"
    try:
        observed = psutil.Process(pid).create_time()
    except psutil.Error:
        return f"pid {pid} could not be inspected"
    return f"pid {pid} create_time mismatch: stored={pid_start_time!r} observed={observed!r}"


def _reader_of(row) -> str | None:
    """The log schema an adopted session's log is read with, from the harness
    its row records (Kraft-9elw1): a codex session's usage is codex's, not
    claude's. None -- a harness that declares no log reading -- parses no log;
    the result file is still read.

    A row with no harness is older than the column, or not an agent session;
    either way claude is the only harness it can have run on, so it keeps
    claude's reader, as does a harness no longer in `harnesses.yaml`."""
    if row["harness"] and ":" in row["harness"]:
        # An add-on's entry is always `kind: acp`, whichever version the item pinned.
        return "acp"
    h = _harness.load(None).valid.get(row["harness"]) if row["harness"] else None
    return store.sessions.CLAUDE_READER if h is None else _agent.log_reader(h)


async def _exit_from_file(
    db,
    session_id: str,
    log_path: Path,
    result_path: Path,
    status: str,
    reader: str | None,
    summary: str | None = None,
    *,
    work_item_id: str,
    run_dirs=None,
) -> None:
    """Record a session exit from what it left on disk, carrying every field
    `adapters.subprocess.run_task` carries — `concerns` and `question` reach the
    gate and the needs_context stop only through this event, so a restart that
    dropped them would lose what the worker reported. Usage is the same story
    (Kraft-7co4): a session adopted across a restart used to write NULL tokens
    and NULL cost, dropping the node out of every rollup that sums them.

    `read_result_fields` is the one place that field list is spelled out
    (Kraft-k3d) — this and `adapters.subprocess.run_task` both call it rather
    than each enumerating the fields by hand. `summary` is the summary Kraft
    asked for and found written (`_asked_summary`), as `run_task` passes it."""
    fields = read_result_fields(result_path, summary=summary)
    seen = _usage.read(log_path, result_path, reader)
    if reader == "acp":  # held to the live rule: a violation is never `done` after a restart
        from kraft.acp import log as _acp_log

        status = _acp_log.settled_status(status, log_path)
    # The same reader, holding an adopted turn to `run_task`'s rule.
    status = await fail_abandoned_jobs(
        db, session_id, log_path, status, reader, work_item_id=work_item_id
    )
    paused = (
        await db.write(lambda c: store.session_status(c, session_id, work_item_id=work_item_id))
        == SessionStatus.PAUSED
    )
    if run_dirs is not None and not paused:
        # A writer that ended across a restart: its outputs are kept (or its
        # failure recorded) as `run_task` would have, from the cap and names the
        # session launched under (`kraft.outputs.read_decl`), never today's. Not
        # one a person stopped: `run_task` returns `paused` before it captures,
        # and a skip has cleared what it wrote.
        files = item_paths.session_files(run_dirs, work_item_id, session_id)
        status = await capture_outputs(db, run_dirs, work_item_id, session_id, files, status)
    if not paused:
        await note_cut_off_subagents(log_path, reader)
    await db.write(
        lambda c: store.session_exited(
            c,
            session_id,
            status,
            fields["summary_ref"],
            seen,
            concerns=fields["concerns"],
            question=fields["question"],
            reader=reader,
            work_item_id=work_item_id,
        )
    )


async def _resume_adopted_escalation(
    db,
    run_dirs,
    *,
    work_item_id: str,
    session_id: str,
    policy: _policy.Policy | None,
    launch_factory: Callable[[str], LaunchContext] | None,
    bd_cwd: str | None,
    on_approve: OnApprove | None,
    #: False for a turn a person stopped: its merge-node hold stands, its self-retry does not.
    retry: bool = True,
) -> None:
    """`_adopt` just recorded this escalation session's exit, but a deferred
    self-retry request it may have left on the timeline
    (`work_item_self_retry_requested`, lifecycle.py) still needs
    `gates.resume_after_escalation` to consume it (Kraft-atdbw) -- the frame
    that would have called it live (`auto_escalate_stuck` or the manual
    `/escalate` route, both awaiting inside `escalate.dispatch`) is gone: the
    restart that orphaned this session also dropped it.

    Reconstructs the same "seq right before dispatch" cursor those live
    callers compute themselves, from this session's own `escalation_message`
    event -- `session_id` there is this session's own `worker_sessions.id`
    (`escalate.dispatch` mints one id, `store.new_session_id`, and uses it as both).
    `events.read_after` is exclusive of its own `after_seq`, so the cursor is
    the seq just before this event's: what the turn produced, the event itself
    included, as a live caller's pre-dispatch cursor reads it. The message is
    where a turn on a merge node records the tips `walk.hold_after_escalation`
    compares, so a cursor past it would merge the turn's commit unseen.

    Called from `_adopt`'s tail (the live-pid branch of `reattach()`,
    already running inside a backgrounded `asyncio.Task`) and, via
    `_guarded_resume_adopted_escalation`, from the resolved-from-file branch
    too: a session whose pid was already dead or absent at reattach time
    discovers the same shape of exit, but the `auto_escalate_delay` poller
    fires before any human runs `kraft item retry` -- it dispatches a new
    paid turn on the already-fixed stop, whose cursor lands past the stale
    request and never consumes it (Kraft-atdbw). `resume_after_escalation`
    awaits `walk.run(...)` when there's a request to consume, which can run
    for as long as a full agent turn, so both call sites run it as a
    backgrounded task rather than blocking `reattach()` -- and so the whole
    server's startup -- for that long.
    """
    evts = db.read(lambda c: events.read_after(c, 0, work_item_id))
    sent = next(
        (
            e
            for e in evts
            if e["type"] == EscalationEvent.ESCALATION_MESSAGE
            and e["payload"].get("session_id") == session_id
        ),
        None,
    )
    if sent is None:
        return  # not an escalation turn this item's timeline knows about
    if not retry:
        from kraft.executor import walk  # local: walk imports gates, as gates imports it

        turn = db.read(lambda c: events.read_after(c, sent["seq"] - 1, work_item_id))
        await walk.hold_after_escalation(db, run_dirs, work_item_id, turn)
        return
    row = db.read(
        lambda c: c.execute("SELECT repo FROM work_items WHERE id = ?", (work_item_id,)).fetchone()
    )
    launch = launch_factory(row["repo"]) if launch_factory and row else None
    await gates.resume_after_escalation(
        db,
        run_dirs,
        work_item_id=work_item_id,
        cursor=sent["seq"] - 1,
        policy=policy,
        launch=launch,
        bd_cwd=bd_cwd,
        on_approve=on_approve,
    )


async def _guarded_resume_adopted_escalation(
    db,
    run_dirs,
    *,
    work_item_id: str,
    node_id: str,
    session_id: str,
    policy: _policy.Policy | None,
    launch_factory: Callable[[str], LaunchContext] | None,
    bd_cwd: str | None,
    on_approve: OnApprove | None,
    retry: bool = True,
) -> bool:
    """`_resume_adopted_escalation`, guarded like `_guarded_adopt` guards
    `_adopt`: this runs as a backgrounded task off `reattach`'s own loop
    (Kraft-atdbw), so an uncaught exception here would otherwise vanish into
    asyncio's default handler instead of reaching anything that watches the
    work item."""
    try:
        await _resume_adopted_escalation(
            db,
            run_dirs,
            work_item_id=work_item_id,
            session_id=session_id,
            policy=policy,
            launch_factory=launch_factory,
            bd_cwd=bd_cwd,
            on_approve=on_approve,
            retry=retry,
        )
        return True
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.exception(
            "resume_after_escalation crashed for resolved-from-file session %s", session_id
        )
        reason = f"resume_after_escalation crashed: {exc!r}"
        try:
            await db.write(
                lambda c: store.mark_needs_human(
                    c, work_item_id, node_id, reason, kind=StopKind.INFRA
                )
            )
        except Exception:  # noqa: BLE001
            logger.exception("could not mark %s needs_human after resume crash", work_item_id)
        return False


def _is_agent_hook(db, row) -> bool:
    """Whether this session is an agent's, defaulting to yes when unknown.

    A V1 item answers off its own frozen chain: `hook_point` is the task's
    canonical path, which no legacy registry hook matches -- reading the
    registry made every V1 subprocess and builtin session an "agent" and
    recorded a green adopted run as failed (Kraft-hwrks, b5afe84c). A row with
    no snapshot was filed by the legacy loader, which no V1 walk can run; it
    takes the conservative answer below.

    Asked by adoption (`_adopted_status`) and by the dead, identity-
    unconfirmed branch of `reattach` (Kraft-s7c04.38), both through
    `_evidenced_status`. Its unknown-hook direction has to be the
    conservative one: calling an agent a subprocess would let its exit code
    override the `require_result_file` contract.
    """
    item = db.read(
        lambda c: c.execute(
            "SELECT * FROM work_items WHERE id = ?", (row["work_item_id"],)
        ).fetchone()
    )
    snapshot = store.materialized_chain_of(item) if item is not None else None
    if snapshot is not None:
        task = next(
            (t for n in snapshot.chain.nodes for t in n.tasks() if t.path == row["hook_point"]),
            None,
        )
        return task is None or isinstance(task.task, AgentTask)
    return True


def _asked_summary(db, run_dirs, row) -> str | None:
    """The summary `row`'s session was told to write, by the name Kraft
    records it under, when it wrote one (`item_paths.recorded_summary`):
    what `run_task` passes `read_result_fields` on its own exit. None for a
    session from before the upgrade, which reported its own ref, and with
    no run folder to look in."""
    if run_dirs is None or item_paths.is_legacy_log(row["log_path"]):
        return None
    wid = row["work_item_id"]
    if row["hook_point"] == ESCALATION_HOOK:
        from kraft.escalate import thread_files  # `escalate` reaches this module

        files = thread_files(db, run_dirs, wid, row["thread"], row["id"])
    else:
        files = item_paths.session_files(run_dirs, wid, row["id"])
    return item_paths.recorded_summary(run_dirs, wid, files)


def _adopted_status(result_path, *, is_agent: bool, exit_path=None) -> str:
    """Result file, else the task's own recorded exit code, else `unknown`.

    Never `failed` on absent evidence: an adopted process cannot be reaped, so
    `_resolve_result_file(...) or "failed"` recorded every green subprocess run as a
    failure and fed the fix loop a defect that was not there (b5afe84c: two
    green 14-minute `just ci-test` runs, 28 minutes re-fixing passing tests).

    The exit file is NOT consulted for an agent hook. `run_task` applies
    `require_result_file` for those (`adapters/agent.py`): an agent that exits
    clean without writing its result file broke its contract and is `failed`.
    Letting a 0 exit code speak for it would record a real failure as `done`,
    which is the one direction that must never happen -- so a session whose
    task cannot be found in its item's chain is treated as an agent too.
    """
    status = _evidenced_status(result_path, is_agent=is_agent, exit_path=exit_path)
    if status is not None:
        return status
    return "failed" if is_agent else "unknown"


def _evidenced_status(result_path, *, is_agent: bool, exit_path=None) -> str | None:
    """What a session left on disk says it ended as, or None if nothing does:
    its result file, else -- never for an agent, see `_adopted_status` -- its
    own recorded exit code, at `exit_path` (`item_paths.exit_file`; beside
    the result file when not given)."""
    status = _resolve_result_file(Path(result_path))
    if status is None and not is_agent:
        status = _resolve_exit_file(
            Path(exit_path) if exit_path is not None else Path(result_path).with_suffix(".exit")
        )
    return status


async def _sweep_after(db, run_dirs, row, launch_factory) -> None:
    """The straggler sweep `_dispatch_task` runs after an agent task
    (`dispatch.sweep_stragglers`), for a session a restart re-adopted or
    resolved from what it left on disk. Only dispatch ran it, so an agent
    that finished across a restart had its uncommitted work left untracked,
    and the item went on, or completed, without it (R11E-03).

    Only for one of the chain's own agent tasks: the escalation hook is not
    a node task and is not swept after its normal launch either. A fanned-out
    task in a workspace ran in a checkout its row does not name, so the next
    sweep, or `assert_clean` before the merge request, names its work."""
    item = db.read(
        lambda c: c.execute(
            "SELECT * FROM work_items WHERE id = ?", (row["work_item_id"],)
        ).fetchone()
    )
    snapshot = store.materialized_chain_of(item) if item is not None else None
    if snapshot is None or item["status"] in ENDED:
        return
    hook = row["hook_point"]
    if store.is_in_place(item) and (
        hook == f"{row['node_id']}.reply"
        or any(
            gate_review.checks_first(n) and n.auto_review is not None and n.auto_review.path == hook
            for n in snapshot.chain.nodes
        )
    ):
        # The reply agent or a checks-first reviewer: it ran in a copy of the
        # branch, never the checkout, so nothing there is its to check, and a
        # mark an older Kraft left under its hook point is never applied.
        return
    task = next((t for n in snapshot.chain.nodes for t in n.tasks() if t.path == hook), None)
    if task is None and launch_factory is not None:
        # A retry's library resolver, which no snapshot holds (Kraft-fese8).
        task = walk.fallback_resolver_task(snapshot, hook, launch_factory(item["repo"]))
    if task is None and store.is_in_place(item):
        # An agent outside the walk (an escalation, a deciding gate reviewer): the after-check
        # its own launch runs, from the mark it left under its hook point.
        try:
            await inplace.check_task(
                db,
                run_dirs,
                item,
                inplace.item_folder(run_dirs, item),
                row["node_id"],
                row["hook_point"],
            )
        except Exception:  # noqa: BLE001 -- never at the cost of the adoption itself
            logger.exception(
                "in-place check after re-adopted session %s failed",
                ids.session_ref(row["work_item_id"], row["id"]),
            )
        return
    if task is None or not isinstance(task.task, AgentTask):
        return
    if task.task.scope is TaskScope.EACH_REPOSITORY and snapshot.target.kind == "workspace":
        return
    worktree = inplace.item_folder(run_dirs, item)
    if not worktree.is_dir():
        return
    try:
        # In place, a checkout stop it finds is written there, as dispatch's is.
        await sweep_stragglers(
            db,
            item,
            worktree,
            node_id=row["node_id"],
            task_path=row["hook_point"],
            launch=launch_factory(item["repo"]) if launch_factory is not None else None,
            sandboxed=row["sandbox"] is not None,
            run_dirs=run_dirs,
        )
    except Exception:  # noqa: BLE001 -- never at the cost of the adoption itself
        logger.exception(
            "straggler sweep after re-adopted session %s failed",
            ids.session_ref(row["work_item_id"], row["id"]),
        )


async def _adopt(
    db,
    session_id: str,
    pid: int,
    poll_s: float = 0.1,
    progress_s: float = 5.0,
    *,
    work_item_id: str,
    run_dirs=None,
    policy: _policy.Policy | None = None,
    launch_factory: Callable[[str], LaunchContext] | None = None,
    bd_cwd: str | None = None,
    on_approve: OnApprove | None = None,
    #: Called once its process is gone, before anything is resolved from what it left: the
    #: moment its local slot is free again.
    on_gone: Callable[[], None] = lambda: None,
    #: An escalation's self-retry is returned, for the caller to hand on, not awaited here.
    hand_on: bool = False,
) -> Coroutine | None:
    row = db.read(
        lambda c: c.execute(
            "SELECT * FROM worker_sessions WHERE work_item_id = ? AND id = ?",
            (work_item_id, session_id),
        ).fetchone()
    )
    log_path = Path(row["log_path"])
    result_path = Path(row["result_path"])
    # The child survived the restart that orphaned this task (run_task starts it
    # start_new_session=True precisely so it can) and keeps writing its own log
    # regardless. Without polling that log here too, tokens_in/out freeze at
    # whatever run_task's own loop last wrote before the restart, for the rest
    # of the session's life (Kraft-jgs6).
    seen_usage: dict[str, _usage.Usage] = {}
    reader = _reader_of(row)
    log_offset = 0
    next_progress = time.monotonic() + progress_s
    # The cap it was launched under still binds it (Kraft-kx2fs): its scope's
    # time left, from the timeline, with its own run counted from its start.
    item = db.read(
        lambda c: c.execute(
            "SELECT * FROM work_items WHERE id = ?", (row["work_item_id"],)
        ).fetchone()
    )
    hit = db.read(lambda c: caps.for_session(c, item, row)) if item is not None else None
    deadline = caps.monotonic() + hit.remaining_s if hit is not None else None
    # The idle watchdog, for an agent's session (only `run_agent_task` records a
    # harness). Its window starts at adoption, not at the log's last write.
    idle_minutes = _subprocess.IDLE_MINUTES
    idle_s = idle_minutes * 60 if row["harness"] is not None and idle_minutes else None
    last_size = 0
    active_at = caps.monotonic()
    stopped = False
    while _pid_alive(pid):
        if deadline is not None and caps.monotonic() >= deadline:
            await _stop_at_cap(db, row, pid, hit)
            return
        await asyncio.sleep(poll_s)
        if time.monotonic() < next_progress:
            continue
        next_progress = time.monotonic() + progress_s
        # A person's stop SIGINTs it (`interrupt_group`). Still here a tick after the stop was
        # seen, past the flush `run_task` allows, it gets the kill below, as a launched one does.
        # Not a remote one: its pid is the stand-in, which lives on until the result is
        # delivered, and a kill would cut that short.
        if stopped:
            break
        stopped = not row["runner"] and SessionStatus.PAUSED == db.read(
            lambda c: store.session_status(c, session_id, work_item_id=work_item_id)
        )
        if idle_s is not None:
            try:
                size = os.stat(log_path).st_size
            except OSError:
                size = last_size
            if size > last_size:
                last_size, active_at = size, caps.monotonic()
            elif caps.monotonic() - active_at >= idle_s:
                idle = caps.Hit(row["hook_point"], "idle_minutes", idle_minutes, 0.0)
                await _stop_at_cap(db, row, pid, idle)
                return
        try:
            log_offset, live = _progress_usage(log_path, log_offset, seen_usage, reader)
            if live is not None:
                await db.write(
                    lambda c, u=live: store.session_progress(
                        c, session_id, u, work_item_id=work_item_id
                    )
                )
        except Exception:
            logger.exception(
                "usage progress tick failed for adopted session %s",
                ids.session_ref(work_item_id, session_id),
            )
    # What the session started into its own process group can outlive it and
    # still be writing the worktree when the sweep commits it, as `run_task`
    # ends it for a session it launched (R11E-03). Sessions start with
    # `start_new_session=True`, so the pid is the group's id.
    await _kill_group(pid, _KILL_GRACE_S, reap=lambda: _reap(pid))
    on_gone()
    for backend in _backends.for_session(row["sandbox"]):
        await backend.collect(session_id, result_path, work_item_id=work_item_id)
    # Before `_guarded_adopt`'s `finally` closes the sandbox, which removes it.
    oom = await _oom_killed(row["sandbox"], work_item_id, session_id)
    if run_dirs is not None:
        # Before the exit is resolved: what runs next reads the item branch.
        await _sync_item_refs(db, run_dirs, row["work_item_id"])
    status = _adopted_status(
        result_path,
        is_agent=_is_agent_hook(db, row),
        exit_path=item_paths.exit_file(log_path, result_path),
    )
    if oom is not None:
        status = await record_oom_kill(db, row["work_item_id"], session_id, log_path, oom, status)
    if run_dirs is not None and outputs.read_decl(
        item_paths.session_files(run_dirs, work_item_id, session_id)
    ):
        # A writer's outputs are kept only if nothing of it survived, which the sandbox's
        # close finds out (`sandbox_session_outlived`) and `_guarded_adopt` would do after
        # this exit is recorded. Closing again there is safe.
        await _close_sandbox(row["sandbox"], work_item_id, session_id)
    await _exit_from_file(
        db,
        session_id,
        log_path,
        result_path,
        status,
        reader,
        _asked_summary(db, run_dirs, row),
        work_item_id=work_item_id,
        run_dirs=run_dirs,
    )
    if row["hook_point"] == ESCALATION_HOOK and run_dirs is not None:
        # Checked before the retry it may have asked for is consumed.
        await _sweep_after(db, run_dirs, row, launch_factory)
        # Stopped by a person (a door's stop, or Stop agent): the turn hands on no retry, as a
        # live one the door cancels does not, and the door waiting on this task goes first.
        stopped = SessionStatus.PAUSED == db.read(
            lambda c: store.session_status(c, session_id, work_item_id=work_item_id)
        )
        resume = partial(
            _resume_adopted_escalation,
            db,
            run_dirs,
            work_item_id=row["work_item_id"],
            session_id=session_id,
            policy=policy,
            launch_factory=launch_factory,
            bd_cwd=bd_cwd,
            on_approve=on_approve,
        )
        if hand_on and not stopped:
            # The merge-node hold here, so a retry whose hand-on is refused still leaves the
            # turn's commit held for review; the retry runs it again, a no-op by then.
            await resume(retry=False)
            return resume()
        await resume(retry=not stopped)
    return None


#: How long a capped adopted session's group gets after SIGTERM before
#: SIGKILL, as `run_task`'s own `group_kill_grace`.
_KILL_GRACE_S = 10.0


async def _stop_at_cap(db, row, pid: int, hit) -> None:
    """Kill an adopted session whose time cap ran out -- its process group,
    as `run_task` does; `_guarded_adopt`'s `finally` tears down a sandbox's
    container -- and stop its item for a human under the cap's reason."""
    await _kill_group(pid, _KILL_GRACE_S)
    session_id = row["id"]
    await note_cut_off_subagents(Path(row["log_path"]), _reader_of(row))

    def _capped(c):
        store.session_exited(c, session_id, "capped_out", work_item_id=row["work_item_id"])
        events.append(
            c,
            row["work_item_id"],
            LimitEvent.TIME_CAP_REACHED,
            hit.payload(node_id=row["node_id"], task=row["hook_point"], session_id=session_id),
        )
        store.mark_needs_human(
            c, row["work_item_id"], row["node_id"], hit.reason, kind=StopKind.CAP, limit=hit.limit
        )

    await db.write(_capped)


def _concurrency_group(db, row: dict, launch_factory) -> str | None:
    """The `concurrency_group` of the test scope `row` (a `worker_sessions` row) ran, read from
    today's repos.yaml: a session's recorded command is its scope's command as written. None
    for an agent session, a repo that no longer reads, or no factory to read it with."""
    if not row.get("command") or launch_factory is None:
        return None
    repo = db.read(
        lambda c: c.execute(
            "SELECT repo FROM work_items WHERE id = ?", (row["work_item_id"],)
        ).fetchone()
    )
    try:
        # Inside the try too: a repos.yaml that fails to load gives a poisoned entry whose
        # every read raises, and a restart must still start (`deps.launch`).
        entry = launch_factory(repo[0]).repo_entry if repo else None
        return entry.concurrency_group_of(row["command"]) if entry is not None else None
    except ConfigError as exc:
        logger.warning("repo of %s unreadable, its test group not held: %s", row["id"], exc)
        return None


async def _guarded_adopt(
    db,
    session_id: str,
    work_item_id: str,
    node_id: str,
    pid: int,
    *,
    run_dirs=None,
    policy: _policy.Policy | None = None,
    launch_factory: Callable[[str], LaunchContext] | None = None,
    bd_cwd: str | None = None,
    on_approve: OnApprove | None = None,
    #: The row's `worker_sessions.sandbox`: which backend to close it in.
    sandbox: str | None = None,
    #: Whether the row ran under `network:` (`worker_sessions.egress`), so
    #: its relay and channel close with it.
    egress: bool = False,
    #: A local session (no `runner`): it counts against the local worker's limit while it runs.
    local: bool = False,
    #: The test scope's `concurrency_group` the session held: held again, so the next scope
    #: of that group waits for it.
    concurrency_group: str | None = None,
    spawn: Spawn | None = None,
) -> None:
    """`_adopt`, but a crash marks the work item needs_human instead of
    vanishing. `reattach` hands its tasks to the caller directly rather than
    through `api.deps.spawn`, which is what every other executor task goes
    through for exactly this reason -- so an adopted session skipped it, and
    a crash here (in `_adopt`'s own DB read, or in `_exit_from_file` at the
    end -- the per-tick progress loop already guards itself) had nothing
    watching it: no log, no needs_human, and the task itself leaks in
    `app.state.tasks` forever, since nothing keyed by session_id ever pops it
    (Kraft-mjwz)."""
    adopted = False
    cancelled = False
    retry = None
    link = _local_link.current() if local else None
    key = ids.session_ref(work_item_id, session_id)
    if link is not None:
        link.adopt(key, concurrency_group)
    try:
        retry = await _adopt(
            db,
            session_id,
            pid,
            work_item_id=work_item_id,
            run_dirs=run_dirs,
            policy=policy,
            launch_factory=launch_factory,
            bd_cwd=bd_cwd,
            on_approve=on_approve,
            on_gone=(lambda: link.release(key)) if link is not None else (lambda: None),
            hand_on=spawn is not None,
        )
        adopted = True
    except asyncio.CancelledError:
        cancelled = True
        raise
    except Exception as exc:  # noqa: BLE001
        logger.exception("adopted session %s crashed", ids.session_ref(work_item_id, session_id))
        reason = f"reattach crashed: {exc!r}"
        try:
            await db.write(
                lambda c: store.mark_needs_human(
                    c, work_item_id, node_id, reason, kind=StopKind.INFRA
                )
            )
        except Exception:  # noqa: BLE001
            logger.exception("could not mark %s needs_human after adopt crash", work_item_id)
    finally:
        try:
            if link is not None:
                link.release(key)
            # A clean stop that leaves running local sessions running leaves this one alone too:
            # its sandbox, its route out and its refs stay for the next start's adoption.
            keep = cancelled and await asyncio.shield(
                _kept_through_stop(db, work_item_id, session_id)
            )
            if not keep:
                # However this adopted session ends -- its client pid exiting, a
                # crash, or a shutdown cancelling this task -- its container is
                # parented by the docker daemon and outlives all three unless
                # something says so (Kraft-rki). Closing is a no-op for a session
                # that was never sandboxed, which is why this does not first work out
                # whether this one was: deciding that per call path is how the third
                # path got missed twice.
                await asyncio.shield(
                    _close_sandbox(sandbox, work_item_id, session_id, egress=egress)
                )
                if run_dirs is not None:
                    # An in-place reply agent's or checks-first reviewer's copy of the branch.
                    copy = inplace.copy_path(run_dirs, work_item_id, session_id)
                    await in_thread(work_item_id, inplace.remove_copy, copy)
                    await asyncio.shield(_sync_item_refs(db, run_dirs, work_item_id))
        except BaseException:
            # Cancelled at shutdown, mid-cleanup: no retry starts now, nor stays unawaited.
            if retry is not None:
                retry.close()
            raise
    # After the sandbox is closed, as dispatch sweeps once its launch is over;
    # before the resumed walk, which awaits this task, moves past the node.
    if adopted and run_dirs is not None:
        row = db.read(
            lambda c: c.execute(
                "SELECT * FROM worker_sessions WHERE work_item_id = ? AND id = ?",
                (work_item_id, session_id),
            ).fetchone()
        )
        # An escalation's ran in `_adopt`, before its self-retry.
        if row["hook_point"] != ESCALATION_HOOK:
            await _sweep_after(db, run_dirs, row, launch_factory)
    if retry is not None:
        # Once the sandbox is closed and the refs synced, as a live turn's retry starts: as the
        # item's own walk, not this session's task, where a pause, retry or abandon stops it and
        # no second walk starts beside it.
        spawn(work_item_id, retry)


async def _kept_through_stop(db, work_item_id: str, session_id: str) -> bool:
    """`subprocess.kept_through_stop` for an adopted session: a local one (no `runner`) whose
    process is still the one it launched."""
    row = db.read(
        lambda c: c.execute(
            "SELECT runner, pid, pid_start_time FROM worker_sessions "
            "WHERE work_item_id = ? AND id = ?",
            (work_item_id, session_id),
        ).fetchone()
    )
    if row is None or row["runner"] or row["pid"] is None:
        return False
    return await _subprocess.kept_through_stop(
        db, work_item_id, session_id, alive=_identity_ok(row["pid"], row["pid_start_time"])
    )


async def _oom_killed(
    kind: str | None, work_item_id: str, session_id: str
) -> _backends.OomKill | None:
    """Whether a session row's sandbox was killed under its memory limit, or None."""
    for backend in _backends.for_session(kind):
        oom = await backend.oom_killed(session_id, work_item_id=work_item_id)
        if oom is not None:
            return oom
    return None


async def _close_sandbox(
    kind: str | None, work_item_id: str, session_id: str, *, egress: bool = False
) -> None:
    """Close the sandbox a session row ran in (`worker_sessions.sandbox`),
    and under `network:` its route out after it: relay, then channel. Each
    is found by the names the backend builds from `ids.qualified`, so a
    session started before per-item ids is closed under the names it
    started with."""
    for backend in _backends.for_session(kind):
        try:
            await backend.close(session_id, work_item_id=work_item_id)
        finally:
            if egress:
                await close_egress(backend, session_id, work_item_id=work_item_id)


def _launch_environ(row: dict, launch_factory) -> dict[str, str]:
    """The environment a session's launch read its credentials' values
    from, read again the same way: `worker_env` of the repo entry it launched
    with (`row['repo']`), so a value only that repo's `env:` or
    `env_passthrough` supplied is found again. An entry since disconnected
    or unreadable supplies none: its credentials are refused, never guessed
    from the daemon's own env. A bound one (`source`) never read this env:
    it is read again from the daemon's under its source, as it launched."""
    if "repo" not in row:
        return worker_env(None)  # launched with no repo entry
    try:
        entry = launch_factory(row["repo"]).repo_entry if launch_factory else None
        return worker_env(entry) if entry is not None else {}
    except ConfigError as exc:
        logger.warning("repo %s unreadable, its credentials refused: %s", row["repo"], exc)
        return {}


async def _reopen_egress(session_id: str, work_item_id: str, egress: str, launch_factory) -> None:
    """Listen again for an adopted session, over the transport and with the
    lists it launched under -- never today's config. Its relay outlived the restart
    and reconnects per connection. Without a channel the worker keeps no
    route out: it fails closed, and this says why."""
    channels = _channel.current()
    if channels is None:
        logger.warning(
            "adopted session %s: no egress channel to re-open",
            ids.session_ref(work_item_id, session_id),
        )
        return
    try:
        row = json.loads(egress)
        # A TLS session's relay B dials the listener again, on the port it
        # persisted: registered, with no socket nothing would use.
        environ = _launch_environ(row, launch_factory) if row.get("credentials") else {}
        await channels.open(
            session_id,
            work_item_id,
            PhaseLists.from_json(row),
            transport=row.get("transport", "unix"),
            credentials=tuple(InjectRule.from_json(r, environ) for r in row.get("credentials", ())),
        )
    except (_sandbox.SandboxNotReady, OSError, ValueError, KeyError) as exc:
        logger.warning(
            "adopted session %s: egress channel not re-opened: %s",
            ids.session_ref(work_item_id, session_id),
            exc,
        )


#: `asyncio.to_thread` work an adopted session's cleanup has in flight, by item. A task cancelled
#: while awaiting one stops waiting, not the thread: `deps.end_adopted` waits on these too.
_THREADS: dict[str, set[asyncio.Future]] = {}


def in_thread(work_item_id: str, fn, *args):
    """`asyncio.to_thread(fn, *args)`, shielded from a cancel of the awaiting task and listed for
    `threads_in_flight`."""
    fut = asyncio.ensure_future(asyncio.to_thread(fn, *args))
    pending = _THREADS.setdefault(work_item_id, set())
    pending.add(fut)

    def _done(f):
        pending.discard(f)
        if not pending:
            _THREADS.pop(work_item_id, None)
        if not f.cancelled():
            f.exception()  # retrieved: a cancelled caller never reads it

    fut.add_done_callback(_done)
    return asyncio.shield(fut)


def threads_in_flight(work_item_id: str) -> list[asyncio.Future]:
    return list(_THREADS.get(work_item_id, ()))


async def _sync_item_refs(db, run_dirs, work_item_id: str) -> None:
    """Publish the item branch out of its sandbox, for a session `run_task`
    is no longer there to sync: adopted after a restart, or found dead by
    one. A no-op for an item that never ran sandboxed."""
    problems = [
        p
        for backend in _backends.every()
        for p in await in_thread(work_item_id, backend.code_out_item, run_dirs.base, work_item_id)
    ]
    for problem in problems:
        logger.warning("work item %s: %s", work_item_id, problem)
        await db.write(
            lambda c, p=problem: events.append(
                c, work_item_id, SandboxEvent.BRANCH_NOT_SYNCED, {"reason": p}
            )
        )


async def _still_there(rows) -> dict[tuple[str, str], bool]:
    """Whether each row's process is still the session Kraft started, by `(work item, session)`.

    A local session is the local worker's to answer (`hold`): it checks the identity itself, and
    adopts a live session it never launched (one started before the worker existed). A remote
    step's stand-in is a process of this server's own, so its identity is checked here. With
    no link installed (a caller outside the server) every row is checked here."""
    link = _local_link.current()
    local = {
        ids.session_ref(r["work_item_id"], r["id"]): r
        for r in rows
        if link is not None and not r["runner"]
    }
    held = (
        await link.hold([(ref, r["pid"], r["pid_start_time"]) for ref, r in local.items()])
        if local
        else {}
    )
    return {
        (r["work_item_id"], r["id"]): (
            held[ref]
            if (ref := ids.session_ref(r["work_item_id"], r["id"])) in local
            else _identity_ok(r["pid"], r["pid_start_time"])
        )
        for r in rows
    }


async def reattach(
    db,
    run_dirs,
    *,
    policy: _policy.Policy | None = None,
    launch_factory: Callable[[str], LaunchContext] | None = None,
    bd_cwd: str | None = None,
    on_approve: OnApprove | None = None,
    #: Runs an adopted escalation's self-retry as its item's own task (`_adopt`); None runs
    #: it in the session's adopted task.
    spawn: Spawn | None = None,
    #: Overridable so a test exercising the retry *logic* doesn't also pay
    #: the real delay -- every dead-pid test seeds its session moments
    #: before calling this, so it is always "young" by construction and
    #: would otherwise eat this sleep for behavior it isn't testing.
    grace_retry_delay_s: float = _REATTACH_GRACE_RETRY_DELAY_S,
) -> tuple[ReattachSummary, dict[str, asyncio.Task]]:
    rows = db.read(
        lambda c: c.execute(
            f"SELECT * FROM worker_sessions WHERE status IN ({in_list(LIVE)})"
        ).fetchall()
    )
    summary = ReattachSummary(scanned=len(rows))
    #: By `ids.qualified`: a session id is unique only within its item, and
    #: the caller merges these into `app.state.tasks` beside other items'.
    adopted_tasks: dict[str, asyncio.Task] = {}
    pending_escalation_resumes: list[dict] = []

    # Only an adopted session still has something running to tear down later
    # (`_guarded_adopt`'s `finally`). For every other row the session is over
    # as far as Kraft is concerned, while its container -- daemon-parented, so
    # it survived the restart that orphaned this row exactly as the client pid
    # could have -- is not (Kraft-rki).
    #
    # Resolved for every row up front, once each, so the grace retry below can
    # be a single sleep for the whole scan.
    adopt = {(r["work_item_id"], r["id"]): False for r in rows}
    adopt.update(
        await _still_there(
            [r for r in rows if r["status"] != SessionStatus.PENDING and r["pid"] is not None]
        )
    )
    # A remote step whose stand-in died with the server gets a new one, which resumes the log at the
    # file's size (`remote.respawn`); one that cannot be recovered falls through to the stop below.
    rows = [dict(r) for r in rows]
    for r in rows:
        key = (r["work_item_id"], r["id"])
        if r.get("runner") and r["status"] == SessionStatus.RUNNING and not adopt[key]:
            if (pid := await _remote_respawn.standin_for(db, run_dirs, r)) is not None:
                r["pid"], adopt[key] = pid, True
    # Kraft-s7c04.51: a session started 13 seconds before this exact scan was
    # declared unconfirmed on the very first look -- "cannot have lost its PID
    # identity" that young. Those get one retry, in case `_identity_ok`'s
    # answer had not settled yet.
    #
    # ONE sleep for the whole scan, not one per row. `rows` is every
    # `pending`/`running` session, and a restart moments after several started
    # -- `kraft admin stop` immediately followed by a start, the common case
    # here -- puts all of them inside the age window at once. Sleeping per row
    # would serialise that into `grace_retry_delay_s` x N of added startup, in
    # the one scenario where those sessions are most likely genuinely dead.
    # Waiting once and re-checking the whole set costs a single delay whatever
    # N is, and every row still gets at least the settling time it would have
    # had.
    #
    # Resolved before the loop so it lands before that row's
    # `_close_sandbox`: flipping a row back to adopted after tearing its
    # sandbox down would tear down a container for a session about to be
    # treated as still-live.
    grace = [
        r
        for r in rows
        if not adopt[(r["work_item_id"], r["id"])]
        and r["status"] != SessionStatus.PENDING
        and r["pid"] is not None
        and _is_young(r["started_at"])
    ]
    if grace:
        await asyncio.sleep(grace_retry_delay_s)
        adopt.update(await _still_there(grace))

    # A container whose teardown failed or timed out before this start is
    # still writing its worktree, and no row names it any more. Swept before
    # anything below launches a container of its own (an escalation resume),
    # which the sweep would otherwise take for an orphan.
    # Every row's container is kept too, not only an adopted one's: the loop
    # below closes each in turn, after asking whether its memory limit
    # killed it -- which the sweep would otherwise have removed first.
    keep = {(r["work_item_id"], r["id"]) for r in rows}
    for backend in _backends.every():
        if orphans := await backend.sweep(keep):
            logger.warning(
                "removed %s sandboxes no live session owns: %s", backend.kind, ", ".join(orphans)
            )

    for r in rows:
        sid = r["id"]
        adopting = adopt[(r["work_item_id"], sid)]
        oom = None
        if not adopting:
            # Asked before the close below removes the evidence.
            if r["status"] != SessionStatus.PENDING:
                oom = await _oom_killed(r["sandbox"], r["work_item_id"], sid)
            await _close_sandbox(
                r["sandbox"], r["work_item_id"], sid, egress=r["egress"] is not None
            )
            await _sync_item_refs(db, run_dirs, r["work_item_id"])
        if r["status"] == SessionStatus.PENDING:
            await db.write(
                lambda c, sid=sid, r=r: store.session_unknown(
                    c, sid, work_item_id=r["work_item_id"]
                )
            )
            await db.write(
                lambda c, r=r: store.mark_needs_human(
                    c,
                    r["work_item_id"],
                    r["node_id"],
                    "reattach: session pending, spawn unconfirmed",
                    kind=StopKind.INFRA,
                )
            )
            summary.unknown.append(ids.session_ref(r["work_item_id"], sid))
            continue

        pid = r["pid"]
        if adopting:
            if r["egress"] is not None:
                await _reopen_egress(sid, r["work_item_id"], r["egress"], launch_factory)
            await db.write(
                lambda c, sid=sid, r=r: store.session_reattached(
                    c, sid, work_item_id=r["work_item_id"]
                )
            )
            adopted_tasks[ids.qualified(r["work_item_id"], sid)] = asyncio.create_task(
                _guarded_adopt(
                    db,
                    sid,
                    r["work_item_id"],
                    r["node_id"],
                    pid,
                    run_dirs=run_dirs,
                    policy=policy,
                    launch_factory=launch_factory,
                    bd_cwd=bd_cwd,
                    on_approve=on_approve,
                    sandbox=r["sandbox"],
                    egress=r["egress"] is not None,
                    local=not r["runner"],
                    concurrency_group=None
                    if r["runner"]
                    else _concurrency_group(db, r, launch_factory),
                    spawn=spawn,
                )
            )
            summary.adopted.append(ids.session_ref(r["work_item_id"], sid))
            continue

        # A dead process whose identity cannot be confirmed still left its
        # evidence: the exit sidecar, for a subprocess, as well as the result
        # file -- so a green run Kraft merely cannot confirm pages nobody
        # (Kraft-s7c04.38).
        status = _evidenced_status(
            r["result_path"],
            is_agent=_is_agent_hook(db, r),
            exit_path=item_paths.exit_file(r["log_path"], r["result_path"]),
        )
        if oom is not None:
            # Killed by its limit is evidence too: the item stops naming it,
            # never as a session nobody can account for.
            status = await record_oom_kill(
                db, r["work_item_id"], sid, Path(r["log_path"]), oom, status
            )
        if status is not None:
            await db.write(
                lambda c, sid=sid, r=r: store.session_reattached(
                    c, sid, work_item_id=r["work_item_id"]
                )
            )
            await _exit_from_file(
                db,
                sid,
                Path(r["log_path"]),
                Path(r["result_path"]),
                status,
                _reader_of(r),
                _asked_summary(db, run_dirs, r),
                work_item_id=r["work_item_id"],
                run_dirs=run_dirs,
            )
            summary.resolved_from_file.append(ids.session_ref(r["work_item_id"], sid))
            await _sweep_after(db, run_dirs, r, launch_factory)
            if r["hook_point"] == ESCALATION_HOOK and run_dirs is not None:
                # Deferred: starting this task now would let its own
                # claim_for_run race the closing active-items scan below,
                # so it lands in summary.resumed_work_items and startup.py
                # spawns a second, concurrent walk for the same item.
                pending_escalation_resumes.append(
                    {"work_item_id": r["work_item_id"], "node_id": r["node_id"], "session_id": sid}
                )
        else:
            reason = _identity_mismatch_reason(pid, r["pid_start_time"])
            await db.write(
                lambda c, sid=sid, reason=reason, r=r: store.session_unknown(
                    c, sid, reason=reason, work_item_id=r["work_item_id"]
                )
            )
            await db.write(
                lambda c, r=r, reason=reason: store.mark_needs_human(
                    c,
                    r["work_item_id"],
                    r["node_id"],
                    f"reattach: running session, PID identity unconfirmed, no result ({reason})",
                    kind=StopKind.INFRA,
                )
            )
            summary.unknown.append(ids.session_ref(r["work_item_id"], sid))

    # Every adopted session's channel is open again by now; any other socket
    # directory is a dead session's.
    if (channels := _channel.current()) is not None and (stale := channels.sweep()):
        logger.warning("removed egress socket directories no live session owns: %s", stale)

    active = db.read(
        lambda c: c.execute(
            f"SELECT id FROM work_items WHERE status IN ({in_list(HOLDS_SLOT)})"
        ).fetchall()
    )
    summary.resumed_work_items = [row["id"] for row in active]

    for pending in pending_escalation_resumes:
        sid = pending["session_id"]
        resume = partial(
            _guarded_resume_adopted_escalation,
            db,
            run_dirs,
            work_item_id=pending["work_item_id"],
            node_id=pending["node_id"],
            session_id=sid,
            policy=policy,
            launch_factory=launch_factory,
            bd_cwd=bd_cwd,
            on_approve=on_approve,
        )
        if spawn is None:
            adopted_tasks[ids.qualified(pending["work_item_id"], sid)] = asyncio.create_task(
                resume()
            )
        else:
            # The hold first, as `_adopt` runs it: a refused hand-on still leaves it standing.
            # One that crashed has stopped the item already; its retry would only crash again.
            if await resume(retry=False):
                spawn(pending["work_item_id"], resume())

    return summary, adopted_tasks
