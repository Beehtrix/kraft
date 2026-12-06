from __future__ import annotations

import json
import sqlite3
import stat
from dataclasses import replace
from pathlib import Path

from kraft import events, ids, item_paths
from kraft import usage as _usage
from kraft.store import _now as _now  # test seam for wall-clock checks
from kraft.store._common import _span_ms
from kraft.store.work_items import CheckoutBusy, checkout_holder, checkout_reason
from kraft.usage import Usage
from kraft.vocab import (
    LIVE,
    RESTARTS_RUN,
    ChainEvent,
    GateEvent,
    LimitEvent,
    SessionEvent,
    SessionStatus,
    WorkItemEvent,
    WorkItemStatus,
)
from kraft.vocab.sql import in_list


def create_session(
    conn: sqlite3.Connection,
    *,
    id,
    work_item_id,
    node_id,
    hook_point,
    log_path,
    result_path,
    round: int = 0,
    head_sha: str | None = None,
    reuse_if_waiting: bool = False,
    #: 1-based, restarts only when the caller explicitly starts a new
    #: escalation thread (`escalate.dispatch(new_thread=True)`, Kraft-dkb6g)
    #: -- every non-escalation hook leaves this at the default, one implicit
    #: thread for its whole life.
    thread: int = 1,
    #: The exact command this session ran, when it's a `kind: subprocess`
    #: dispatch -- e.g. `just e2e-ci`, not the registry binding's default
    #: (Kraft-s7c04.35). None for every other kind and for a caller that
    #: predates this column.
    command: str | None = None,
    #: The `harnesses.yaml` harness an agent session runs on (Kraft-9elw1);
    #: `worker.reattach` resolves an adopted session's log reader from it.
    harness: str | None = None,
    #: The `kraft.worker.backends` kind a sandboxed session runs in; None
    #: unsandboxed.
    sandbox: str | None = None,
    #: The model an agent session was launched with (its `--model`), kept so a
    #: harness whose output names none (codex, cursor) can still be priced
    #: (`_with_launch_model`). None when the launch passed none.
    model: str | None = None,
    #: The repository a fanned-out run (`scope: each_repository`) is for; None
    #: for a task that does not fan out.
    repository: str | None = None,
    #: The machine a remote step runs on (`workers.yaml`); None on the server.
    runner: str | None = None,
    #: Whether the session runs on an ACP agent, recorded as launched (`worker_sessions.acp`).
    acp: bool = False,
    #: An agent session outside the walk (escalation, review reply, gate
    #: review): refused with `CheckoutBusy` while another in-place item uses
    #: the item's checkout. Checked in this write, so none starts beside it.
    takes_checkout: bool = False,
    #: The item's branch tips as the agent starts (`reviewed_head.pin_for`):
    #: an agent at the chain's final gate, which a person's approval or skip
    #: may stop (`reviewed_head.moved_under`). On the `worker_session_created`
    #: event, so a restart keeps it. None for every other session.
    tips: dict | None = None,
) -> tuple[str, str, str]:
    """`round` is the fix-cycle index this session was dispatched in (0 = first pass).

    `head_sha` is the worktree HEAD this session was dispatched against
    (Kraft-lu2) — None for a builtin/agent task that has no meaningful sha of
    its own to report.

    Returns `(id, log_path, result_path)` -- normally the caller's own `id`
    and paths, echoed back. `reuse_if_waiting` (Kraft-ivh1) changes that: a
    session already sitting at `status='waiting'` for this exact (work item,
    node, hook point, round) is the same wait episode, not a new attempt --
    its id/log_path/result_path are returned instead, and no row is
    inserted. `on.ci.poll` is the only caller that sets this; every other
    hook keeps minting a fresh row every dispatch, unchanged.
    """
    if takes_checkout and (holder := checkout_holder(conn, work_item_id)):
        raise CheckoutBusy(holder, checkout_reason(conn, holder)["held_by_title"])
    if reuse_if_waiting:
        existing = conn.execute(
            "SELECT id, log_path, result_path FROM worker_sessions WHERE work_item_id = ? "
            "AND node_id = ? AND hook_point = ? AND round = ? AND status = ? "
            "ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (work_item_id, node_id, hook_point, round, SessionStatus.WAITING),
        ).fetchone()
        if existing is not None:
            return existing["id"], existing["log_path"], existing["result_path"]
    # started_at is stamped at birth: only the subprocess adapter ever calls
    # session_running, so a forge or builtin session would otherwise go pending
    # -> done with no start time, and a ten-second call and a sixteen-minute one
    # would look alike. session_running overwrites it for a subprocess launch.
    now = _now()
    # The attempt is the count of this (work item, node, hook point)'s sessions,
    # computed in the INSERT rather than passed in: no caller knows better than the
    # table does, and two callers would each re-implement the same query
    # (Kraft-kq8m). Every write goes through Database.write — one connection,
    # serialised — so the count cannot race a concurrent insert.
    conn.execute(
        "INSERT INTO worker_sessions (id, work_item_id, node_id, hook_point, pid, "
        "pid_start_time, log_path, result_path, status, attempt, created_at, exited_at, "
        "round, head_sha, thread, command, started_at, harness, sandbox, model, repository, "
        "runner, acp) "
        "VALUES (?, ?, ?, ?, NULL, NULL, ?, ?, 'pending', "
        "(SELECT COUNT(*) + 1 FROM worker_sessions "
        "WHERE work_item_id = ? AND node_id = ? AND hook_point = ?), "
        "?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            id,
            work_item_id,
            node_id,
            hook_point,
            log_path,
            result_path,
            work_item_id,
            node_id,
            hook_point,
            now,
            round,
            head_sha,
            thread,
            command,
            now,
            harness,
            sandbox,
            model,
            repository,
            runner,
            int(acp),
        ),
    )
    (attempt,) = conn.execute(
        "SELECT attempt FROM worker_sessions WHERE work_item_id = ? AND id = ?",
        (work_item_id, id),
    ).fetchone()
    # Announce the session here, where every session is born, rather than in
    # session_running — only the subprocess adapter calls that, so a builtin hook
    # (create_session -> session_exited) never told the SPA the session existed.
    # worker_session_exited carries no node_id/hook_point, so the client could not
    # build the row from it either: it saw no session for the current node, inferred
    # no gate was awaiting, and rendered no Approve button until a reload (Kraft-dce).
    events.append(
        conn,
        work_item_id,
        SessionEvent.WORKER_SESSION_CREATED,
        {
            "session_id": id,
            "node_id": node_id,
            "hook_point": hook_point,
            "round": round,
            "attempt": attempt,
            "thread": thread,
            **({"tips": tips} if tips is not None else {}),
        },
    )
    return id, log_path, result_path


def new_session_id(conn: sqlite3.Connection, work_item_id: str) -> str:
    """6 characters no other session of `work_item_id` has. Unique only
    within the item: the table's key is (work item, id), and a session is
    always looked up with its item. Drawn before the row is written, which
    `create_session` does later: a draw that raced another for the same id
    of the same item is refused by the key, loudly."""

    def taken(candidate: str) -> bool:
        row = conn.execute(
            "SELECT 1 FROM worker_sessions WHERE work_item_id = ? AND id = ?",
            (work_item_id, candidate),
        ).fetchone()
        return row is not None

    return ids.mint(ids.SESSION_LENGTH, taken)


def next_attempt(conn: sqlite3.Connection, work_item_id: str, node_id: str, hook_point: str) -> int:
    """The attempt number a session dispatched right now for this exact (work
    item, node, hook point) would get -- the same `COUNT(*) + 1` `create_session`
    computes in its own `INSERT`, read ahead of time so a response (B2's retry
    `attempt`) can name it before the session exists."""
    (count,) = conn.execute(
        "SELECT COUNT(*) FROM worker_sessions WHERE work_item_id = ? "
        "AND node_id = ? AND hook_point = ?",
        (work_item_id, node_id, hook_point),
    ).fetchone()
    return count + 1


def latest_escalation_thread(conn: sqlite3.Connection, work_item_id: str) -> int:
    """The highest `thread` number among `work_item_id`'s escalation
    sessions, or 0 if it has never been escalated -- `escalate.dispatch`'s
    "what thread does a continuing turn belong to, what does a fresh one
    become" (Kraft-dkb6g)."""
    row = conn.execute(
        "SELECT COALESCE(MAX(thread), 0) AS t FROM worker_sessions "
        "WHERE work_item_id = ? AND hook_point = 'escalation'",
        (work_item_id,),
    ).fetchone()
    return row["t"]


def escalation_thread_turn_count(conn: sqlite3.Connection, work_item_id: str, thread: int) -> int:
    """How many escalation sessions already exist in this thread -- the next
    one dispatched into it is turn `this + 1` (1-based, restarts per thread,
    ESCALATION_THREADS_SPEC.md §2)."""
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM worker_sessions "
        "WHERE work_item_id = ? AND hook_point = 'escalation' AND thread = ?",
        (work_item_id, thread),
    ).fetchone()
    return row["n"]


def escalation_threads(conn: sqlite3.Connection, work_item_id: str) -> list[dict]:
    """One entry per escalation thread this item has had, oldest first --
    `WorkItem.escalation_threads` (ESCALATION_THREADS_SPEC.md §2), so the UI
    can render thread headers without scanning every session/event itself."""
    rows = conn.execute(
        "SELECT * FROM worker_sessions WHERE work_item_id = ? AND hook_point = 'escalation' "
        "ORDER BY thread, created_at, rowid",
        (work_item_id,),
    ).fetchall()
    threads: dict[int, list[sqlite3.Row]] = {}
    for r in rows:
        threads.setdefault(r["thread"], []).append(r)
    return [
        {
            "thread": t,
            "session_id": sessions[-1]["id"],
            "turns": len(sessions),
            "started_at": sessions[0]["created_at"],
            "ended_at": sessions[-1]["exited_at"],
            "status": sessions[-1]["status"],
        }
        for t, sessions in sorted(threads.items())
    ]


def sessions_for_round(
    conn: sqlite3.Connection, work_item_id: str, node_id: str, round: int
) -> list[sqlite3.Row]:
    """Every session this node ran in one fix cycle — the round's result files."""
    return list(
        conn.execute(
            "SELECT * FROM worker_sessions WHERE work_item_id = ? AND node_id = ? "
            "AND round = ? ORDER BY created_at, rowid",
            (work_item_id, node_id, round),
        )
    )


#: What starts a new pass a session from before it may not stand in for.
_RESTARTED = (
    WorkItemEvent.RETRIED,
    ChainEvent.BASE_CHANGE_RESTART,
    ChainEvent.MERGE_REJECTION_RESTART,
    # The join's conflict handler, cut short and run again from the same commit
    # at round 0: its earlier `done` session must not stand in for the new turn.
    WorkItemEvent.JOIN_HANDLER_RESUMED,
)


def reusable_session(
    conn: sqlite3.Connection,
    work_item_id: str,
    node_id: str,
    hook_point: str,
    round: int,
    head_sha: str | None,
) -> sqlite3.Row | None:
    """The most recent session for this exact (node, hook point, round) that a
    crash/resume re-entry may stand in for instead of redispatching
    (Kraft-gl9d): status `done`, dispatched against the worktree's current HEAD.

    `done` is the only reusable verdict -- not `done_with_concerns` alongside
    it (its concerns text is for a human at the next gate, not license to
    silently drop it), and not `failed`/`config_error`/`rate_limited`/anything
    still running, none of which are a known-good result to begin with. A null
    `head_sha` never matches, on either side: the caller's own (checked here,
    short-circuiting before the query) and a stored NULL (`head_sha = ?`
    against any bound value is false in SQL, never true, so a stored NULL
    always falls through on its own without needing a second check) --
    absent provenance is not matching provenance.

    Also excluded: a session whose node was *completed* since it ran. `round`
    does not tell a fresh `walk_node` entry from the pass before it: for a node
    with no `fix_loop` it is 0 on every entry, and for one with a fix_loop it
    seeds from the persisted `retry_counters` row, which a gate rejection
    walking back to an already-finished node leaves untouched -- so either way
    a new pass can measure at a number an old pass already used. And
    an agent task that makes no further change leaves `head_sha` exactly
    where a genuinely stale session left it too (confirmed against
    `test_rejecting_the_final_gate_re_enters_at_implementation`, whose second
    pass over `implementation` never touches the worktree, so the first
    pass's session would otherwise match on every key this function checks).
    A `node_completed` event for this node_id proves, when it comes after the
    candidate session, that the session belongs to a bygone, already-closed
    attempt, not the in-flight one a crash interrupted.

    `store.chain.complete_node` only ever writes that event *once* per node
    (Kraft-gbt / Kraft-126) -- a second and later pass's own completion is a
    silent no-op, so the check above only ever catches the FIRST time a node
    closes out. A gate rejected a second time (`reject_to` with no
    `fix_loop`, which is the case where `round` really does stay 0 across
    every pass -- the counter seeding only happens in `walk_node`'s fix_loop
    branch) leaves the second
    pass's session with no newer `node_completed` to exclude against, and it
    would otherwise be reused right back -- the agent that should carry the
    human's new rejection note never runs.

    So also excluded: a session whose node was *re-entered* since it ran --
    another `node_started` for this node_id, itself preceded (also after the
    session) by a `node_started` for some *other* node_id. That "left for
    another node, then came back" shape only happens on a genuine fresh pass
    (walking forward past this node and later back to it), never on a
    crash/resume of the same still-open pass -- which re-enters this exact
    node without ever having gone anywhere else in between, and must still
    reuse a task that already finished (Kraft-gl9d).

    Also excluded: a session on a node that has been *rejected back to*
    since it ran. The `node_started` shape above needs a departure to some
    other node in between, which a gate with no `reject_to` never produces:
    `gates.reject_target` falls back to the gate node itself, so `spec`,
    `plan` and `final_review` (`templates/chains/default.yaml`) re-enter their own
    node with nothing in between, and their artifacts live in gitignored
    `.engineering/`, so `head_sha` does not move either. On a second
    rejection of such a gate every other key here still matches the first
    pass's session, it is handed back, the agent never runs and the human's
    new rejection note is silently dropped. A `gate_rejected` after the
    session says a new pass began, whichever node it re-entered -- and no
    rejection can land between a session finishing and a crash-recovery of
    that same still-open pass, so this never costs the reuse Kraft-gl9d is
    for.

    Also excluded: a session from before a reply round of its node began
    (`reply_round_started`). A reply round is a fresh measurement of the same
    node on the same head at the same round number, so the earlier
    measurement's session matches on every other key; its triage must read
    what the bots answered, not hand back the session that never saw it.

    Also excluded: a session with a sibling that is not itself `done`.
    `dispatch_node`'s subprocess branch mints one session per matching
    `test_scope`, all sharing this exact (node, hook point, round, head_sha)
    -- and, since Batch C·MR1 (Kraft-s7c04.9) removed the scope loop's
    short-circuit, every scope runs to completion regardless of an earlier
    one's outcome. Without this check, the query above -- filtered to
    `status = 'done'` -- would hand back whichever scope finished `done`,
    whether that was the whole attempt (nothing else ran) or just one scope
    of several, with an earlier sibling sitting there genuinely `failed`. A
    crash/resume would then read the *whole task* as reusable-and-passing
    off a single passing scope, skipping the failure entirely. A stuck
    `pending`/`running` sibling is the same shape one step earlier -- a crash
    partway through the per-scope loop, before that scope even finished
    (`create_session` inserts each scope's row before that scope runs) -- so
    one clause now covers both: this exact attempt is reusable only once
    every scope in it is itself `done`. A sibling from a distinct,
    already-closed-out attempt (Kraft-s15p0's same shape, a stale `failed`
    row a later `done` one supersedes) does not share this (round, head_sha)
    at all and is unaffected.

    Also excluded: a session from before a `/retry` (`work_item_retried`), a
    base-change or merge-rejection restart (`base_change_restart`,
    `merge_rejection_restart`) or the join re-entering a conflict handler that
    was cut short (`join_handler_resumed`). Each starts a new pass that
    restarts the round numbers -- a retry deletes the loop counter a round is
    seeded from, a restart clears every counter in its span -- so a new pass
    measures, repairs and recovers at the very rounds the old one used, and a
    steered retry of a task that makes no commit leaves `head_sha` where it
    was too. Without this, the steered repair a human asked for is "reused"
    from before the retry and never dispatched (Kraft-znsvg: the fix loop's
    repair and `walk.recover_node`'s on_failure repair alike). Decided here,
    once, rather than by any one caller: the fix loop's repair used to be
    exempted from reuse at its own call site, which left every other caller
    open.
    """
    if head_sha is None:
        return None
    return conn.execute(
        "SELECT * FROM worker_sessions WHERE work_item_id = ? AND node_id = ? "
        "AND hook_point = ? AND round = ? AND status = 'done' AND head_sha = ? "
        "AND NOT EXISTS ("
        "  SELECT 1 FROM events restarted "
        "  WHERE restarted.work_item_id = worker_sessions.work_item_id "
        "  AND restarted.type IN "
        f"({in_list(_RESTARTED)}) "
        "  AND restarted.created_at > worker_sessions.created_at"
        ") "
        "AND NOT EXISTS ("
        "  SELECT 1 FROM events WHERE events.work_item_id = worker_sessions.work_item_id "
        "  AND events.type = ? "
        "  AND json_extract(events.payload, '$.node_id') = worker_sessions.node_id "
        "  AND events.created_at > worker_sessions.created_at"
        ") "
        "AND NOT EXISTS ("
        "  SELECT 1 FROM events reentry "
        "  WHERE reentry.work_item_id = worker_sessions.work_item_id "
        "  AND reentry.type = ? "
        "  AND json_extract(reentry.payload, '$.node_id') = worker_sessions.node_id "
        "  AND reentry.created_at > worker_sessions.created_at "
        "  AND EXISTS ("
        "    SELECT 1 FROM events departed "
        "    WHERE departed.work_item_id = worker_sessions.work_item_id "
        "    AND departed.type = ? "
        "    AND json_extract(departed.payload, '$.node_id') != worker_sessions.node_id "
        "    AND departed.created_at > worker_sessions.created_at "
        "    AND departed.created_at < reentry.created_at"
        "  )"
        ") "
        "AND NOT EXISTS ("
        "  SELECT 1 FROM events rejected "
        "  WHERE rejected.work_item_id = worker_sessions.work_item_id "
        "  AND rejected.type = ? "
        "  AND rejected.created_at > worker_sessions.created_at"
        ") "
        "AND NOT EXISTS ("
        "  SELECT 1 FROM events round "
        "  WHERE round.work_item_id = worker_sessions.work_item_id "
        "  AND round.type = ? "
        "  AND json_extract(round.payload, '$.node_id') = worker_sessions.node_id "
        "  AND round.created_at > worker_sessions.created_at"
        ") "
        "AND NOT EXISTS ("
        "  SELECT 1 FROM worker_sessions sibling "
        "  WHERE sibling.work_item_id = worker_sessions.work_item_id "
        "  AND sibling.node_id = worker_sessions.node_id "
        "  AND sibling.hook_point = worker_sessions.hook_point "
        "  AND sibling.round = worker_sessions.round "
        "  AND sibling.head_sha = worker_sessions.head_sha "
        "  AND sibling.status != 'done'"
        ") "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (
            work_item_id,
            node_id,
            hook_point,
            round,
            head_sha,
            ChainEvent.NODE_COMPLETED,
            ChainEvent.NODE_STARTED,
            ChainEvent.NODE_STARTED,
            GateEvent.REJECTED,
            ChainEvent.REPLY_ROUND_STARTED,
        ),
    ).fetchone()


#: Which of a task's sessions is its latest: a still-open one, then the newest.
_LATEST_FIRST = f"(status IN ({in_list(LIVE)})) DESC, created_at DESC, id DESC"


def latest_session_per_task(
    conn: sqlite3.Connection, work_item_id: str, node_id: str, tasks: list[str]
) -> list[sqlite3.Row]:
    """The most recent worker_sessions row for each of `node_id`'s own
    declared `tasks`, one per hook_point that has run at least once
    (Kraft-s15p0).

    `reconcile_current_node`'s non-fix_loop clean-check used to select every
    worker_sessions row for (work_item_id, node_id), with no filter on
    hook_point or attempt: an `escalation` session is not one of the node's
    own tasks at all, and every earlier failed attempt of the same task
    stayed in that set forever. A node that ever escalated or retried
    therefore always had more rows than tasks, so the caller's own
    `len(final) == len(tasks)` could never be satisfied again -- which is
    exactly what discarded a completed, paid `plan` session on this very
    work item (Kraft-s15p0's own observed history: `on.plan.requested
    failed` attempt 1, `escalation failed` attempt 1, `escalation done`
    attempt 2, `on.plan.requested done` attempt 2 -- 4 rows against 1 task).

    A hook_point with no session at all is simply absent from the returned
    list -- the caller's own `len(...) == len(tasks)` still catches that
    unchanged, the same "a task with no session at all still stops for a
    human" behavior the ponytail note on that check already documents.

    A still-open sibling wins the tiebreak over recency. `dispatch_node`'s
    subprocess branch mints one session per matching `test_scope`, all
    sharing this hook_point and round -- a crash partway through that
    per-scope loop leaves earlier scopes `done` and the one it was mid-run
    on stuck `pending`/`running` (`create_session` inserts each scope's row
    before that scope runs). Bare `ORDER BY created_at DESC LIMIT 1` would
    hand back whichever scope finished last, which is `done` if the crash
    landed between scopes, and the caller's `len(final) == len(tasks) and
    all(... in _ADVANCING)` check would then read a hook whose remaining
    scopes never ran as a clean, completed node. Preferring a `pending`/
    `running` row over a `done` one surfaces that stuck sibling instead, so
    the caller's check still fails closed -- while an old `failed` attempt
    superseded by a later `done` one (Kraft-s15p0's own shape) is unaffected,
    since `failed` is no more `pending`/`running` than `done` is.
    """
    rows = []
    for hook_point in tasks:
        row = conn.execute(
            "SELECT * FROM worker_sessions WHERE work_item_id = ? AND node_id = ? "
            f"AND hook_point = ? ORDER BY {_LATEST_FIRST} LIMIT 1",
            (work_item_id, node_id, hook_point),
        ).fetchone()
        if row is not None:
            rows.append(row)
    return rows


def latest_session_per_task_at_current_node(
    conn: sqlite3.Connection,
) -> dict[str, list[sqlite3.Row]]:
    """`latest_session_per_task` for every paused work item at once, by item
    id: the latest session of each hook point that has run at the node the
    item stands on, in one query. A caller picks the hook points it declares.
    Paused items only: what the board asks is which agent task a pause stopped."""
    rows = conn.execute(
        "SELECT * FROM ("
        f"  SELECT *, ROW_NUMBER() OVER (PARTITION BY work_item_id, hook_point "
        f"  ORDER BY {_LATEST_FIRST}) AS latest FROM ("
        "    SELECT s.* FROM worker_sessions s"
        "    JOIN work_items w ON w.id = s.work_item_id AND w.current_node_id = s.node_id"
        "    WHERE w.status = ?))"
        " WHERE latest = 1",
        (WorkItemStatus.PAUSED,),
    ).fetchall()
    out: dict[str, list[sqlite3.Row]] = {}
    for row in rows:
        out.setdefault(row["work_item_id"], []).append(row)
    return out


def session_running(
    conn: sqlite3.Connection, session_id, pid, pid_start_time, *, work_item_id: str
) -> bool:
    """Mark a launched session running, and say whether it was. False when a
    pause landed after the adapter's pre-launch check and before this: the row
    stays paused, no `worker_session_started` follows its
    `worker_session_paused`, and the caller stops the child it just launched.
    Raises `LookupError` for a session `work_item_id` has no row for: that is a
    caller's bug, not a pause, and must not read as one."""
    # `status != 'paused'`: a pause that landed while this session was still
    # pending must not be undone by the launch finishing.
    cur = conn.execute(
        "UPDATE worker_sessions SET status = 'running', pid = ?, pid_start_time = ?, "
        "started_at = ? WHERE work_item_id = ? AND id = ? AND status != ?",
        (pid, pid_start_time, _now(), work_item_id, session_id, SessionStatus.PAUSED),
    )
    if cur.rowcount == 0:
        # The guard's only miss on a row that exists is a paused one.
        if session_status(conn, session_id, work_item_id=work_item_id) != SessionStatus.PAUSED:
            raise LookupError(f"no worker session {session_id!r} on {work_item_id!r}")
        return False
    row = conn.execute(
        "SELECT work_item_id, node_id, hook_point, round, attempt, thread FROM worker_sessions "
        "WHERE work_item_id = ? AND id = ?",
        (work_item_id, session_id),
    ).fetchone()
    events.append(
        conn,
        row["work_item_id"],
        SessionEvent.WORKER_SESSION_STARTED,
        {
            "session_id": session_id,
            "node_id": row["node_id"],
            "hook_point": row["hook_point"],
            "round": row["round"],
            "attempt": row["attempt"],
            "thread": row["thread"],
            "pid": pid,
        },
    )
    return True


#: Every token kind a row stores, apart (Ruling 211), in `_tokens`' order.
_SET_TOKENS = ", ".join(f"{k} = ?" for k in _usage.KINDS)


def _tokens(usage: Usage) -> tuple[int, ...]:
    return tuple(getattr(usage, k) for k in _usage.KINDS)


#: A model name a harness reports that is a display name, not a model: Cursor's
#: `init.model` reads "Auto" (`usage._envelope_cursor`).
_DISPLAY_MODELS = {"auto"}


def _with_launch_model(
    conn: sqlite3.Connection, session_id, usage: Usage | None, *, work_item_id: str
):
    """`usage` with the model the session was launched with (`create_session`)
    when its own output named none, or only a display name -- codex and cursor
    report tokens under no model, and pricing needs one (Kraft-9efnk.10). A
    model the output did name is never replaced."""
    if usage is None or (usage.model and usage.model.lower() not in _DISPLAY_MODELS):
        return usage
    row = conn.execute(
        "SELECT model FROM worker_sessions WHERE work_item_id = ? AND id = ?",
        (work_item_id, session_id),
    ).fetchone()
    return replace(usage, model=row["model"] if row is not None else None)


def _warn_unpriced(
    conn: sqlite3.Connection, session_id, usage: Usage, *, work_item_id: str
) -> None:
    """Say once per item that a session's spend has no dollar figure: no
    reported cost and no `prices.json` rate for its model (or no model). The
    item and daily dollar caps count it as $0 -- it warns, never stops
    (Kraft-9efnk.10, option A2); a per-scope `budget_usd` refuses on it
    (`caps.budget_breach`)."""
    row = conn.execute(
        "SELECT work_item_id, harness, acp FROM worker_sessions WHERE work_item_id = ? AND id = ?",
        (work_item_id, session_id),
    ).fetchone()
    if (
        row is None
        # An ACP session's missing cost is unknown spend the caps refuse on, not $0.
        or row["acp"]
        or conn.execute(
            "SELECT 1 FROM events WHERE work_item_id = ? AND type = ? LIMIT 1",
            (row["work_item_id"], LimitEvent.SPEND_UNPRICED),
        ).fetchone()
    ):
        return
    what = f"model {usage.model!r}" if usage.model else "no model"
    events.append(
        conn,
        row["work_item_id"],
        LimitEvent.SPEND_UNPRICED,
        {
            "session_id": session_id,
            "harness": row["harness"],
            "model": usage.model,
            "message": (
                f"{row['harness'] or 'a harness'} reported no cost, and prices.json has no "
                f"rate for {what}: the item and daily dollar caps count this spend as $0. "
                "Bound it with a token_budget."
            ),
        },
    )


def session_progress(
    conn: sqlite3.Connection, session_id, usage: Usage, *, work_item_id: str
) -> None:
    """Live token counts, model and an estimated cost for a session that is
    still running (Kraft-54dk, Kraft-wz83s).

    Deliberately no event. One of these lands every few seconds per running
    worker, and an event fans out to the WebSocket, the indexer and the
    notifier for a number nobody subscribes to. `usage_rollup` reads the row,
    not the event stream, so "tokens this node" starts being true the moment
    the row is.

    `cost_usd` is `usage.estimate_cost`'s guess from the live tokens known so
    far (input, cache read, cache write -- never output, which is unknown
    while a claude session runs), with `cost_estimated` set alongside it so a
    reader can tell a guess from the agent's own figure. `None` when the
    model isn't in the rate table, same as a finished session with no
    reported cost -- never a stale value left over from an earlier tick on a
    different model.

    Wall time and the settled cost stay with `session_exited` (`_settle_cost`),
    which writes the agent's own figure when it reported one -- clearing
    `cost_estimated` -- or a fresh, final-tokens estimate when it did not,
    correcting any live drift either way. `status = 'running'` guards the
    update: a paused or finished session's numbers are settled, and a late
    progress write must not reopen them.
    """
    usage = _with_launch_model(conn, session_id, usage, work_item_id=work_item_id)
    estimate = _usage.estimate_cost(usage, usage.model)
    conn.execute(
        f"UPDATE worker_sessions SET model = ?, {_SET_TOKENS}, cost_usd = ?, "
        "cost_estimated = ? WHERE work_item_id = ? AND id = ? AND status = 'running'",
        (
            usage.model,
            *_tokens(usage),
            estimate,
            int(estimate is not None),
            work_item_id,
            session_id,
        ),
    )


#: The log schema a session's usage was read with when its caller does not
#: say: every agent session before Kraft-wge0e, and `worker.reattach` for a
#: row with no `harness` recorded.
CLAUDE_READER = "claude-stream-json"


def _own_share(
    conn: sqlite3.Connection,
    session_id,
    usage: Usage | None,
    reader: str | None,
    *,
    work_item_id: str,
) -> tuple[Usage | None, bool]:
    """`(usage less what an earlier session of this item and task already
    recorded, netting_failed)`, when this one resumed that one's CLI session
    (Kraft-s7c04.62, `a-resumed-cli-session-is-counted-once`): a paused task's
    resume and every escalation turn after a thread's first run `--resume`,
    and the CLI reports cost and `modelUsage` as running totals over the whole
    session. The earlier session is the latest one on the same task whose log
    names the same CLI session -- not just the latest, since a turn refused
    before launch can sit between two turns of one thread.

    `netting_failed` (Kraft-wz83s) is `True` too for an ACP log with a turn cut off
    before its answer (`usage.acp_cut_off`): its tokens are not the whole either.
    Otherwise it is `True` only when a resumed CLI session
    was found but the earlier one's own totals could not be read, so `usage`
    still carries the *cumulative* tokens read off this turn's own log, not
    this turn's own share (`net_of_earlier`'s own docstring). `_settle_cost`
    must not price an estimate off those -- they overlap whatever the earlier,
    already-recorded turn was itself priced or estimated at, and pricing them
    again would double-count that turn's spend. `False` in every other case:
    no resumption found (nothing to net, `usage` is this session's own
    reading, an estimate off it is exactly this session's own), or a resume
    that netted cleanly.

    `reader` is the schema this session's log was read with (Kraft-wge0e):
    its CLI session id and its running totals are that harness's, so a codex
    thread resumed is netted by codex's reader, not claude's. None, a harness
    with no log schema, has no CLI session to net against."""
    me = conn.execute(
        "SELECT rowid, work_item_id, hook_point, log_path FROM worker_sessions "
        "WHERE work_item_id = ? AND id = ?",
        (work_item_id, session_id),
    ).fetchone()
    if usage is None or reader is None or me is None or not me["log_path"]:
        return usage, False
    if reader == "acp" and _usage.acp_cut_off(Path(me["log_path"])):
        return usage, True  # a turn cut off before its answer: no estimate from what was seen
    session_of = _usage.READERS[reader].session_id
    cli = session_of(Path(me["log_path"]))
    if cli is None:
        return usage, False
    earlier = conn.execute(
        "SELECT log_path FROM worker_sessions WHERE work_item_id = ? AND hook_point = ? "
        "AND rowid < ? AND log_path IS NOT NULL ORDER BY rowid DESC",
        (me["work_item_id"], me["hook_point"], me["rowid"]),
    ).fetchall()
    for row in earlier:
        if session_of(Path(row["log_path"])) == cli:
            return _usage.net_of_earlier(
                usage, Path(me["log_path"]), Path(row["log_path"]), cli, reader
            )
    return usage, False


def _settle_cost(usage: Usage, *, netted_unknown: bool = False) -> tuple[float | None, int]:
    """`(cost_usd, cost_estimated)` for a session that has stopped running --
    paused or exited -- given the usage its final read carried (Kraft-wz83s).

    The agent's own figure wins when it reported one: `(usage.cost_usd, 0)`,
    settled and no longer a guess. When it did not -- a crash, or an
    interruption before the agent's first response -- the row must not lose
    the only spend figure Kraft has by falling back to `NULL`: this
    re-estimates from the session's final tokens instead, `cost_estimated`
    left set. `include_output=True` here (unlike `session_progress`'s live
    tick): by now `tokens_out` is the exit envelope's real, final count, not
    the live stream's unknown one, so there's no reason left to leave it
    unpriced. Still `None` when the model isn't in the rate table -- a
    session on a model this snapshot has never priced gets no guess either
    way, exactly as before.

    `netted_unknown` (Kraft-wz83s, `_own_share`) refuses the estimate
    outright, `cost_usd` staying `NULL`: a resumed session whose netting
    against its earlier CLI session failed still carries that CLI session's
    *cumulative* tokens, not this turn's own share, and pricing those would
    double-count whatever the earlier, already-recorded turn was itself
    priced or estimated at -- exactly the case
    `a-resumed-cli-session-is-counted-once` pins as unknown cost, never a
    guess wearing the same font as one.
    """
    if usage.cost_usd is not None:
        return usage.cost_usd, 0
    if netted_unknown:
        return None, 0
    estimate = _usage.estimate_cost(usage, usage.model, include_output=True)
    return estimate, int(estimate is not None)


def record_pause_usage(
    conn: sqlite3.Connection,
    session_id,
    usage: Usage | None,
    reader: str | None = CLAUDE_READER,
    *,
    work_item_id: str,
) -> None:
    """Model, tokens and cost for a session a human interrupted (Kraft-s7c04.18).

    `session_exited` returns early on a paused row -- deliberately, so the row
    and the event agree that a human's interruption is not a task failure -- and
    it is the only writer of `cost_usd`. So a paused session recorded NULL
    forever: 71 rows carrying 28.0M input tokens and no cost at all, every day
    from 2026-09-10 on, which is why every figure in the chain-efficiency epic
    is a floor.

    No event. `worker_session_paused` has already been appended for this exact
    moment, and a second event meaning the same thing would have to be ignored
    by every reader; `usage_rollup` reads the row, not the stream.

    No `wall_ms`: it is derived from `started_at` and `exited_at` at read time
    (`_common.session_wall_ms`), and the pause already wrote both.

    A None `usage` is a no-op: there is nothing at all to settle, not even
    tokens to estimate from. `_settle_cost` handles the case where `usage` is
    real but carries no reported cost -- an agent interrupted before its
    first response has no envelope, but a later one that had already spent
    tokens still gets an estimate rather than a lost figure.

    Guarded on `status = 'paused'` for the reason `session_progress` guards on
    `'running'`: a row that has moved on has settled numbers.
    """
    usage, netted_unknown = _own_share(conn, session_id, usage, reader, work_item_id=work_item_id)
    usage = _with_launch_model(conn, session_id, usage, work_item_id=work_item_id)
    if usage is None:
        return
    cost, estimated = _settle_cost(usage, netted_unknown=netted_unknown)
    if cost is None and not netted_unknown and usage.total:
        _warn_unpriced(conn, session_id, usage, work_item_id=work_item_id)
    conn.execute(
        f"UPDATE worker_sessions SET model = ?, {_SET_TOKENS}, cost_usd = ?, "
        "cost_estimated = ? WHERE work_item_id = ? AND id = ? AND status = ?",
        (
            usage.model,
            *_tokens(usage),
            cost,
            estimated,
            work_item_id,
            session_id,
            SessionStatus.PAUSED,
        ),
    )


def session_exited(
    conn: sqlite3.Connection,
    session_id,
    status,
    summary_ref=None,
    usage: Usage | None = None,
    *,
    concerns: str | None = None,
    question: str | None = None,
    reader: str | None = CLAUDE_READER,
    work_item_id: str,
) -> None:
    """`reader` is the log schema `usage` was read with (`_own_share`).

    `concerns` (`done_with_concerns`) and `question` (`needs_context`) are
    free text with no column of their own (Task 1's migration deliberately adds
    none) — this event is the only place they are recorded, so a human-review
    gate or a needs_context stop can read them back without a per-request file
    read (`adapters.subprocess.read_concerns`/`read_question` off disk)."""
    status = SessionStatus(status)
    now = _now()
    row = conn.execute(
        "SELECT work_item_id, started_at, created_at, status FROM worker_sessions "
        "WHERE work_item_id = ? AND id = ?",
        (work_item_id, session_id),
    ).fetchone()
    # Pausing SIGTERMs the child, so the adapter — or reattach, adopting a child
    # that dies after a restart — arrives here a moment later with 'failed'. A
    # human's interruption is not a task failure, and the row and the event have to
    # agree: return before either is written.
    if row is None or row["status"] == SessionStatus.PAUSED:
        # Still no status move and still no event -- but the usage this caller
        # already read off disk is the only record that will ever exist of what
        # the interrupted session spent, and returning without it is how 71
        # paused rows came to carry NULL cost (Kraft-s7c04.18). Covers
        # `reattach._exit_from_file` for free: it reads the same usage and
        # reaches the same branch.
        if row is not None:
            record_pause_usage(conn, session_id, usage, reader, work_item_id=work_item_id)
        return
    # COALESCE: a None ref must not erase one an earlier resolution already stored.
    conn.execute(
        "UPDATE worker_sessions SET status = ?, exited_at = ?, "
        "session_summary_ref = COALESCE(?, session_summary_ref) "
        "WHERE work_item_id = ? AND id = ?",
        (status, now, summary_ref, work_item_id, session_id),
    )
    # Wall time runs from the moment the process started, not from row creation:
    # a session that waited behind a lock did not spend that time working.
    wall_ms = _span_ms(row["started_at"] or row["created_at"], now)
    payload = {"session_id": session_id, "status": status, "wall_ms": wall_ms}
    if concerns:
        payload["concerns"] = concerns
    if question:
        payload["question"] = question
    usage, netted_unknown = _own_share(conn, session_id, usage, reader, work_item_id=work_item_id)
    usage = _with_launch_model(conn, session_id, usage, work_item_id=work_item_id)
    if usage is not None:
        # The exit envelope's own figure settles the row when it reported one
        # (`_settle_cost`); when it did not, a fresh final-tokens estimate
        # stands in rather than losing the only spend figure Kraft has to a
        # NULL (Kraft-wz83s) -- unless netting against a resumed session's
        # earlier CLI session failed, in which case `usage`'s tokens are that
        # session's cumulative ones and an estimate off them would double the
        # earlier turn's own spend (`_settle_cost`'s docstring).
        cost, estimated = _settle_cost(usage, netted_unknown=netted_unknown)
        if cost is None and not netted_unknown and usage.total:
            _warn_unpriced(conn, session_id, usage, work_item_id=work_item_id)
        conn.execute(
            f"UPDATE worker_sessions SET model = ?, {_SET_TOKENS}, cost_usd = ?, "
            "cost_estimated = ?, wall_ms = ? WHERE work_item_id = ? AND id = ?",
            (usage.model, *_tokens(usage), cost, estimated, wall_ms, work_item_id, session_id),
        )
        payload |= {
            "model": usage.model,
            **dict(zip(_usage.KINDS, _tokens(usage), strict=True)),
            "cost_usd": cost,
        }
    else:
        conn.execute(
            "UPDATE worker_sessions SET wall_ms = ? WHERE work_item_id = ? AND id = ?",
            (wall_ms, work_item_id, session_id),
        )
    # The design calls this event worker_session_completed; this codebase has
    # always called the same moment worker_session_exited, so the usage rides
    # that rather than a second event meaning the same thing.
    events.append(conn, row["work_item_id"], SessionEvent.WORKER_SESSION_EXITED, payload)


def stop_escalation_session(conn: sqlite3.Connection, work_item_id: str, session_id: str) -> None:
    """Kill a running escalation turn without touching the item's own status
    (06 'Stop agent') -- the item was, and remains, needs_human; only the turn
    stops. Mirrors the per-session half of `pause_work_item`, minus the
    work_items UPDATE that function also does."""
    now = _now()
    conn.execute(
        "UPDATE worker_sessions SET status = 'paused', exited_at = ? "
        "WHERE work_item_id = ? AND id = ?",
        (now, work_item_id, session_id),
    )
    events.append(
        conn, work_item_id, SessionEvent.WORKER_SESSION_PAUSED, {"session_id": session_id}
    )


def session_unknown(
    conn: sqlite3.Connection, session_id, *, reason: str | None = None, work_item_id: str
) -> None:
    """`reason`, when given, is why reattach's own identity check failed
    (Kraft-s7c04.51) -- distinct from the `work_item_needs_human` reason a
    caller writes right after this, which explains the *stop* rather than
    the identity check itself."""
    conn.execute(
        "UPDATE worker_sessions SET status = 'unknown', exited_at = ? "
        "WHERE work_item_id = ? AND id = ?",
        (_now(), work_item_id, session_id),
    )
    payload = {"session_id": session_id, **({"reason": reason} if reason else {})}
    events.append(conn, work_item_id, SessionEvent.SESSION_UNKNOWN, payload)


def set_session_egress(
    conn: sqlite3.Connection, session_id: str, egress: dict, *, work_item_id: str
) -> None:
    """The egress lists a session under `network:` launched with, and its
    channel's `transport` ("unix" or "tls"), for reattach to re-open its
    channel with (`worker_sessions.egress`)."""
    conn.execute(
        "UPDATE worker_sessions SET egress = ? WHERE work_item_id = ? AND id = ?",
        (json.dumps(egress), work_item_id, session_id),
    )


def session_reattached(conn: sqlite3.Connection, session_id, *, work_item_id: str) -> None:
    row = conn.execute(
        "SELECT pid FROM worker_sessions WHERE work_item_id = ? AND id = ?",
        (work_item_id, session_id),
    ).fetchone()
    events.append(
        conn,
        work_item_id,
        SessionEvent.SESSION_REATTACHED,
        {"session_id": session_id, "pid": row["pid"]},
    )


def session_status(conn: sqlite3.Connection, session_id: str, *, work_item_id: str) -> str | None:
    row = conn.execute(
        "SELECT status FROM worker_sessions WHERE work_item_id = ? AND id = ?",
        (work_item_id, session_id),
    ).fetchone()
    return row["status"] if row else None


def running_sessions_for_node(conn: sqlite3.Connection, work_item_id: str) -> list[sqlite3.Row]:
    """Every running session on the item's current node — all of them on a
    concurrent node like `verify` — plus any running escalation session
    whatever node it was dispatched on."""
    # 'pending' too: a row is inserted before Popen returns, and a pause landing in
    # that window would otherwise neither signal the child nor mark the row — the
    # task would run to completion under an item that reads paused.
    #
    # Escalation sessions are matched by hook_point rather than node because
    # `escalate.escalation_running` — what `retry`/`resume`/`skip` consult to
    # decide whether a turn is live — is not node-scoped. A row whose node_id
    # has drifted from current_node_id (a stale running row after a server
    # restart) is live to that check and would be missed by this one, so the
    # caller would kill nothing and then rebase and spawn into a worktree an
    # agent is still writing in (code review finding).
    return conn.execute(
        "SELECT s.id, s.pid, s.pid_start_time FROM worker_sessions s "
        "JOIN work_items w ON w.id = s.work_item_id "
        f"WHERE s.work_item_id = ? AND s.status IN ({in_list(LIVE)}) "
        "AND (s.node_id = w.current_node_id OR s.hook_point = 'escalation') ORDER BY s.rowid",
        (work_item_id,),
    ).fetchall()


def live_sessions(conn: sqlite3.Connection, work_item_id: str) -> list[sqlite3.Row]:
    """`(id, pid, pid_start_time)` of every session of this item still running or just
    started, whatever its node or task."""
    return conn.execute(
        "SELECT id, pid, pid_start_time FROM worker_sessions WHERE work_item_id = ? "
        f"AND status IN ({in_list(LIVE)}) ORDER BY rowid",
        (work_item_id,),
    ).fetchall()


def live_session_ids(conn: sqlite3.Connection, work_item_id: str) -> list[str]:
    """`live_sessions`' ids: what `stops.refuse_live_sandboxed_session` waits on."""
    return [r["id"] for r in live_sessions(conn, work_item_id)]


def result_files(conn: sqlite3.Connection, run_dirs, work_item_id: str) -> list[Path]:
    """The files of this work item's sessions that exist: each one's result,
    summary, review package and cut instruction. What a sandboxed session of
    the item may read, each mounted read-only as a file (`docker_argv`,
    Kraft-dni4n); its own two are mounted read-write there instead.

    From the item's session rows, never a name pattern. A newer session's
    files are in its own folder under `run/items/<id>/sessions/`; an older
    one's are in `run/results/`, named by its id, a folder every work item
    shares, and only an older session's names are looked for there. A row's
    `result_path` is taken as recorded (an escalation turn's
    is its thread's while it runs), its summary beside it in its `out/`, and
    its own instruction and review package in its own folder. Anything
    outside those places, missing, or not a plain file is left out: docker
    makes a root-owned directory of a mount source that is not there, and
    mounts what a symlink points at."""
    results = run_dirs.results
    sessions = item_paths.item_dir(run_dirs, work_item_id) / "sessions"
    rows = conn.execute(
        "SELECT id, result_path FROM worker_sessions WHERE work_item_id = ? "
        "ORDER BY created_at, id",
        (work_item_id,),
    ).fetchall()

    def named(r) -> tuple[Path, ...]:
        result = Path(r["result_path"])
        own = item_paths.session_files(run_dirs, work_item_id, r["id"])
        # Only an older session ever wrote its own files to the shared folder.
        # A newer one's name there is one another writer of that folder (an
        # older escalation thread) could have planted for this item to mount.
        shared = (
            (results / f"{r['id']}.review.md", results / f"{r['id']}.instruction.md")
            if len(r["id"]) == ids.LEGACY_LENGTH
            else ()
        )
        return (
            result,
            *shared,
            own.review,
            own.instruction,
            own.bot_feedback,
            *([result.parent / "summary.md"] if result.parent.parent.parent == sessions else []),
        )

    def inside(p: Path) -> bool:
        return p.parent == results or p.is_relative_to(sessions)

    return [p for p in dict.fromkeys(p for r in rows for p in named(r)) if inside(p) and _plain(p)]


def _plain(path: Path) -> bool:
    """`path` is a regular file and not a symlink."""
    try:
        return stat.S_ISREG(path.lstat().st_mode)
    except OSError:
        return False


def running_sessions_under(conn: sqlite3.Connection, work_item_id: str, path: str) -> list:
    """The running (or just-started) sessions of the task at `path`, or of
    every task under a step path -- what a skip of that scope stops, and
    nothing beside it."""
    return conn.execute(
        "SELECT id, pid, pid_start_time, hook_point FROM worker_sessions WHERE work_item_id = ? "
        f"AND status IN ({in_list(LIVE)}) "
        "AND (hook_point = ? OR substr(hook_point, 1, length(?)) = ?) ORDER BY rowid",
        (work_item_id, path, path + ".", path + "."),
    ).fetchall()


def resumable_agent_session(
    conn: sqlite3.Connection, work_item_id: str, node_id: str, hook_point: str
):
    """The session a paused agent task resumes: the task's latest session in
    this node, if an operator paused it and no retry or restart has begun a new
    pass since (`reusable_session`'s rule, Kraft-znsvg). None otherwise."""
    latest = conn.execute(
        "SELECT * FROM worker_sessions WHERE work_item_id = ? AND node_id = ? "
        "AND hook_point = ? ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (work_item_id, node_id, hook_point),
    ).fetchone()
    if latest is None or latest["status"] != SessionStatus.PAUSED:
        return None
    newer_pass = conn.execute(
        "SELECT 1 FROM events WHERE work_item_id = ? "
        f"AND type IN ({in_list(RESTARTS_RUN)}) "
        "AND created_at > ? LIMIT 1",
        (work_item_id, latest["created_at"]),
    ).fetchone()
    return None if newer_pass else latest


def running_local_sessions(conn) -> int:
    """How many sessions the local worker is running: a running row with a pid and no `runner`
    (a forge or builtin row has no pid, and a remote step names its machine)."""
    return conn.execute(
        "SELECT COUNT(*) FROM worker_sessions "
        "WHERE status = ? AND runner IS NULL AND pid IS NOT NULL",
        (SessionStatus.RUNNING,),
    ).fetchone()[0]


def live_sessions_on(conn, machine: str) -> list[tuple[str, str]]:
    """`(work item id, session id)` of every pending or running session placed on `machine`."""
    return [
        (r["work_item_id"], r["id"])
        for r in conn.execute(
            "SELECT work_item_id, id FROM worker_sessions WHERE runner = ? AND status IN "
            f"({in_list((SessionStatus.PENDING, SessionStatus.RUNNING))})",
            (machine,),
        )
    ]


def titles_of(conn, ids_: list[str]) -> dict[str, str]:
    """The title of each of `ids_` that is still a work item."""
    marks = ", ".join("?" * len(ids_))
    return {
        r["id"]: r["title"]
        for r in conn.execute(f"SELECT id, title FROM work_items WHERE id IN ({marks})", ids_)
    }


def pinned_runner(
    conn, work_item_id: str, node_id: str, hook_point: str | None = None
) -> str | None:
    """Where a task's latest *started* session since the node was last entered ran: its machine,
    or `"local"` when it ran on the local worker (no machine, a pid). None before any. A group
    step that resumes a session goes back to it, as that session's state lives there. A
    `hook_point` of None is any task of the node (an escalation turn, a review reply)."""
    entered = (
        conn.execute(
            "SELECT MAX(created_at) FROM events "
            "WHERE work_item_id = ? AND type = ? AND node_id = ?",
            (work_item_id, ChainEvent.NODE_STARTED, node_id),
        ).fetchone()[0]
        or ""
    )
    row = conn.execute(
        "SELECT runner, pid FROM worker_sessions WHERE work_item_id = ? AND node_id = ? "
        "AND (? IS NULL OR hook_point = ?) AND created_at >= ? "
        "AND (runner IS NOT NULL OR pid IS NOT NULL) "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (work_item_id, node_id, hook_point, hook_point, entered),
    ).fetchone()
    if row is None:
        return None
    return row["runner"] if row["runner"] is not None else "local"


def pinned_machine(conn, work_item_id: str, node_id: str) -> str | None:
    """The machine of the node's latest remote session since the node was last entered: where an
    `any` step started stays where it started for the rest of the pass (resume state lives
    there)."""
    entered = (
        conn.execute(
            "SELECT MAX(created_at) FROM events "
            "WHERE work_item_id = ? AND type = ? AND node_id = ?",
            (work_item_id, ChainEvent.NODE_STARTED, node_id),
        ).fetchone()[0]
        or ""
    )
    row = conn.execute(
        "SELECT runner FROM worker_sessions WHERE work_item_id = ? AND node_id = ? "
        "AND runner IS NOT NULL AND created_at >= ? ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (work_item_id, node_id, entered),
    ).fetchone()
    return row["runner"] if row is not None else None
