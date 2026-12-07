from __future__ import annotations

import asyncio
import json
import os
import re
import sqlite3
from collections.abc import Iterable
from contextvars import ContextVar
from datetime import datetime, timedelta

from kraft import events
from kraft.store import _now as _now  # test seam for wall-clock checks
from kraft.store._common import joined, write_status
from kraft.store.chain import materialized_chain_of
from kraft.templates.one_off import ONE_OFF_TEMPLATE
from kraft.vocab import (
    ENDED,
    HOLDS_SLOT,
    LIVE,
    STOP_TRAITS,
    SessionEvent,
    SessionStatus,
    SettingsEvent,
    StopKind,
    WorkItemEvent,
    WorkItemStatus,
)
from kraft.vocab.sql import in_list, marks

#: How much of the title goes into the branch name. A Kraft title is a
#: paragraph, not a headline (`forge.mr_title` notes a 360-character one), and
#: a branch name has to stay something a human can read in `git log --oneline`.
BRANCH_SLUG_MAX = 48


def branch_name(title: str, work_item_id: str) -> str:
    """`kraft/<slug>-<id[:8]>` — readable, unique, always a legal git ref.

    The `[a-z0-9-]` charset is what makes the result legal by construction: no
    `..`, no `@{`, no `.lock`, no control characters, no trailing dot. An
    8-character id is its own suffix whole, and intake draws again for an id a
    `kraft/` branch already ends with (`entry.work_item_id_taken_on_disk`).
    Two older 32-character ids collide only if they share an 8-hex prefix, and
    then `git worktree add -b` fails loudly rather than silently sharing a
    branch.

    A title that slugs to nothing — punctuation only, wholly non-ASCII, empty —
    falls back to `kraft/<id>`, which is what every branch looked like before
    Kraft-nhps: ugly, but always valid.
    """
    head = title.strip().splitlines()[0] if title.strip() else ""
    slug = re.sub(r"[^a-z0-9]+", "-", head.lower()).strip("-")[:BRANCH_SLUG_MAX].rstrip("-")
    return f"kraft/{slug}-{work_item_id[:8]}" if slug else f"kraft/{work_item_id}"


def branch_for(row) -> str:
    """The branch a work item's worktree lives on. The row is the truth.

    Rows written before the `branch` column existed hold NULL and keep the
    `kraft/<id>` branch their worktree, MR and abandon path already point at.
    """
    return row["branch"] or f"kraft/{row['id']}"


def branch_of(conn: sqlite3.Connection, work_item_id: str) -> str | None:
    """`branch_for` by id, or None when there is no such row."""
    row = conn.execute("SELECT id, branch FROM work_items WHERE id = ?", (work_item_id,)).fetchone()
    return branch_for(row) if row is not None else None


def live_item_ids(conn: sqlite3.Connection) -> list[str]:
    """Every work item a machine may keep its copy of: not archived, not abandoned."""
    return [
        r["id"]
        for r in conn.execute(
            "SELECT id FROM work_items WHERE archived_at IS NULL AND status != 'abandoned'"
        )
    ]


def create_work_item(
    conn: sqlite3.Connection,
    *,
    id,
    bead_id,
    title,
    repo,
    chain_template,
    chain_definition,
    description: str | None = None,
    submodules: list[str] | None = None,
    root_merge_policy: str | None = None,
    attachments: list[dict] | None = None,
    status: WorkItemStatus = WorkItemStatus.ACTIVE,
    bead_cwd: str | None = None,
    implements_beads: list[str] | None = None,
    #: Whether this item's `auto_escalate` gates may be reviewed by an agent
    #: before a human sees them (Kraft-zr3s). Off unless a human asked for it:
    #: the template says which gates *could* be, this says whether they *may*.
    auto_gate: bool = False,
    #: Intake-time spend cap and per-node overrides (UI v2 · 04 point 6).
    #: `budget_set` follows the same "explicit vs policy default" rule as
    #: `store.budget.set_budget` -- False leaves both columns at their
    #: defaults (policy default applies), True means the intake caller sent
    #: a `budget_usd` (a number, or `None` for an explicit "no cap").
    budget_set: bool = False,
    budget_usd: float | None = None,
    node_overrides: dict[str, dict] | None = None,
    #: The item's own policy override, already validated against its chain
    #: (`MaterializedChain.with_item_policy`); stored as `set_policy_override`
    #: stores it.
    policy_override: dict | None = None,
    #: Set when this item was filed by the auto-intake poller, not a person
    #: (`intake.py::_start`). Recorded on `work_item_created` only -- never a
    #: column -- so "recent pickups" and "last picked up per repo" (design 31)
    #: can be read back from the event log with no schema change.
    source: str | None = None,
    #: The bead's own priority at pickup time (P0-P4), carried the same way --
    #: Kraft's own row has no priority column, the bead does.
    bead_priority: int | None = None,
    #: `MaterializedChain.to_json()` — the immutable V1 input for this item.
    #: Defaulted so the legacy intake path is unchanged; NULL means this item
    #: runs off `chain_definition` (template schema V1, phase 2).
    materialized_chain: str | None = None,
    #: A one-off chain's record (`templates.one_off`, `deps.OneOff.record`) and
    #: the approval given at filing. Custom content with no approval files the
    #: item pending, and a pending item is never started.
    one_off_chain: dict | None = None,
    one_off_approval: dict | None = None,
) -> None:
    """`submodules` are the cross-repo paths chosen at intake (06, design 1g).

    They are stored as JSON rather than a side table: they are chosen once, never
    queried across items, and belong to this item as much as its chain does.

    `attachments` are the spec/plan documents chosen at intake (Kraft-dgh),
    stored as JSON for the same reason `submodules` is: chosen once, never
    queried across items.

    `implements_beads` are the sub-bead ids this item's description names
    (Kraft-p8q1) -- closed alongside `bead_id` on completion.
    """
    status = WorkItemStatus(status)
    # Failing closed: a one-off row with no record, or a record with custom
    # content, waits for a person unless one approved it as it was filed.
    pending = (
        chain_template == ONE_OFF_TEMPLATE
        and one_off_approval is None
        and (one_off_chain is None or bool(one_off_chain["custom"]))
    )
    if pending and status == WorkItemStatus.ACTIVE:
        status = WorkItemStatus.PAUSED
    now = _now()
    conn.execute(
        "INSERT INTO work_items (id, bead_id, title, description, repo, chain_template, "
        "chain_definition, current_node_id, status, created_at, updated_at, "
        "submodules, root_merge_policy, attachments, bead_cwd, branch, implements_beads, "
        "auto_gate, budget_set, budget_usd, node_overrides, "
        "materialized_chain, policy_override, one_off_chain, one_off_approval, one_off_pending) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            id,
            bead_id,
            title,
            description or None,
            repo,
            chain_template,
            chain_definition,
            status,
            now,
            now,
            json.dumps(submodules) if submodules else None,
            root_merge_policy if submodules else None,
            json.dumps(attachments) if attachments else None,
            bead_cwd,
            branch_name(title, id),
            json.dumps(implements_beads) if implements_beads else None,
            1 if auto_gate else 0,
            1 if budget_set else 0,
            budget_usd,
            json.dumps(node_overrides) if node_overrides else None,
            materialized_chain,
            json.dumps(policy_override) if policy_override else None,
            json.dumps(one_off_chain) if one_off_chain else None,
            json.dumps(one_off_approval) if one_off_approval else None,
            1 if pending else 0,
        ),
    )
    payload = {"title": title, "repo": repo, "chain_template": chain_template}
    if chain_template == ONE_OFF_TEMPLATE:
        payload["one_off"] = True
    if source:
        payload["source"] = source
        payload["bead_id"] = bead_id
        if bead_priority is not None:
            payload["priority"] = bead_priority
    events.append(conn, id, WorkItemEvent.CREATED, payload)
    if one_off_approval:
        events.append(conn, id, SettingsEvent.ONE_OFF_CHAIN_APPROVED, one_off_approval)
    if attachments:
        # Its own event, not a field on work_item_created: the timeline has to
        # explain why this item's chain has no spec node.
        events.append(conn, id, WorkItemEvent.ATTACHMENTS, {"attachments": attachments})


def mark_needs_human(
    conn: sqlite3.Connection,
    work_item_id,
    node_id,
    reason,
    capped: dict | None = None,
    budget: dict | None = None,
    bundle: dict | None = None,
    *,
    kind: StopKind,
    stuck: bool = False,
    suggested: dict | None = None,
    facts: dict | None = None,
    limit: dict | None = None,
) -> None:
    """`capped` carries {cycles, attempts} when a loop cap is what stopped the item.

    `kind` is required -- a missing kind at a call site is a bug the stop
    kinds work (Kraft UI v2 · B1) means to catch as a `TypeError`, not show up
    later as a wrong badge. It is written to `stop_kind` in the same `UPDATE`
    that moves the row to `needs_human`, and to the event payload as `kind`.

    `stuck` marks a stop in the stuck set (`walk._Stuck`, Ruling 176): the only
    stops automatic escalation answers. Written only by `walk._stop_stuck`;
    `executor.gates.stuck_stop` is its reader. `stuck` and `kind` are
    independent: `stuck` is the auto-escalation marker, `kind` is why.

    The UI shows capped-out as a glyph *plus* the words "capped n/n", and the
    board never fetches sessions per row — so the numbers have to ride the
    event rather than be re-derived client-side.

    `budget` carries {scope, spent_usd, cap_usd} when a spend cap is what stopped
    the item: the card shows the figures and the board never fetches sessions per
    row, so the numbers ride the event for the same reason.

    `bundle` carries the stuck-detector's diagnosis (Kraft-39ep): whatever a
    human would otherwise reconstruct by hand from the worktree and the
    event log, gathered once at the moment Kraft gives up rather than asked
    for later.

    `suggested` is the next action the chain or a repair concluded
    (`{action, reason}`, Kraft-s7c04.27): recorded as `suggested_action`, so
    the stop offers it as one command instead of only prose in the reason.

    `facts` carries kind-specific detail the detail view renders (conflict's
    resolved/unresolved files, a closed MR's ref and url) -- written to the
    payload as `facts` only when given.

    `limit` (a cap stop) names the one item-policy field that raises what
    stopped it: `{path, key, value}`, `path` being `""` item-wide or a node id.
    Given only where a `PATCH policy` can raise it; the detail adds `maximum`.
    """
    kind = StopKind(kind)
    if STOP_TRAITS[kind].status != WorkItemStatus.NEEDS_HUMAN.value or not STOP_TRAITS[kind].stored:
        raise ValueError(f"mark_needs_human cannot record a {kind.value!r} stop")
    if not write_status(
        conn,
        "UPDATE work_items SET status = 'needs_human', stop_kind = ?, retry_at = NULL, "
        "updated_at = ? WHERE id = ?",
        (kind, _now(), work_item_id),
    ):
        return
    payload = {"node_id": node_id, "reason": reason, "kind": kind}
    # The reason names the hook that failed, never why -- that is in the failed
    # session's log. Naming the session here is what lets the timeline offer
    # "view log" on the one event a human actually lands on, instead of asking
    # them to notice the worker_session_exited row above it (Kraft-eh6p). Read
    # rather than threaded through every caller: a session id nobody passed is
    # a button nobody gets, and there are eight call sites.
    #
    # The node's *latest* session, and only if that one has something to explain.
    # Scanning for the latest `failed` session instead would hand a
    # needs_context stop -- or a budget stop, where no session ran at all -- the
    # log of some earlier, unrelated failure in the same node, which is worse
    # than no button: it looks like the answer and is not.
    last = conn.execute(
        "SELECT id, status FROM worker_sessions WHERE work_item_id = ? AND node_id = ? "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (work_item_id, node_id),
    ).fetchone()
    if last is not None and last[1] in (SessionStatus.FAILED, SessionStatus.NEEDS_CONTEXT):
        payload["session_id"] = last[0]
    if capped is not None:
        payload["capped"] = capped
    if budget is not None:
        payload["budget"] = budget
    if bundle is not None:
        payload["bundle"] = bundle
    if stuck:
        payload["stuck"] = True
    if suggested is not None:
        payload["suggested_action"] = suggested
    if facts is not None:
        payload["facts"] = facts
    if limit is not None:
        payload["limit"] = limit
    events.append(conn, work_item_id, WorkItemEvent.NEEDS_HUMAN, payload)


def mark_rate_limited(
    conn: sqlite3.Connection, work_item_id: str, node_id: str, retry_at: str
) -> None:
    """The item hit an API rate limit; `rate_limit_retry.poller` relaunches it
    once `retry_at` passes, with nobody paged (unlike `mark_needs_human`)."""
    if not write_status(
        conn,
        "UPDATE work_items SET status = 'rate_limited', stop_kind = 'rate_limit', retry_at = ?, "
        "updated_at = ? WHERE id = ?",
        (retry_at, _now(), work_item_id),
    ):
        return
    events.append(
        conn, work_item_id, WorkItemEvent.RATE_LIMITED, {"node_id": node_id, "retry_at": retry_at}
    )


def mark_waiting(
    conn: sqlite3.Connection,
    work_item_id: str,
    node_id: str,
    retry_at: str,
    *,
    reason: str | None = None,
) -> None:
    """The node is waiting on something outside Kraft: a pipeline, or, with a
    `reason` (`waiting for gpu-box (full)`), the machine or slot a step is
    placed on. Only a machine wait has a reason: the board names the wait by it.

    Sibling of `mark_rate_limited`, and deliberately shaped identically: the
    wait is a row the scheduler owns, not a coroutine holding a slot. A
    `waiting` row is not an `active` one, so `active_count` stops counting it
    and the intake slot frees (Kraft-g15w); and with no coroutine in flight
    there is nothing for pause to fail to cancel (Kraft-tnak).
    """
    if not write_status(
        conn,
        "UPDATE work_items SET status = 'waiting', stop_kind = 'wait', retry_at = ?, "
        "updated_at = ? WHERE id = ?",
        (retry_at, _now(), work_item_id),
    ):
        return
    payload = {"node_id": node_id, "retry_at": retry_at}
    events.append(
        conn,
        work_item_id,
        WorkItemEvent.WAITING,
        {**payload, "reason": reason} if reason else payload,
    )


def mark_blocked_by_dependency(
    conn: sqlite3.Connection, work_item_id: str, node_id: str, blocked_by: list[str]
) -> None:
    """Kraft-tsfpk: `run_once` found an open bd dependency before dispatching
    the next node. `paused`, not a new status -- the board already renders a
    paused card with a Resume button, `active_count` already excludes it, and
    resume/retry already re-enter through `run_once`, so a still-blocked
    resume costs one more `bd blocked` call and re-pauses here, not a full
    agent session that reads the blocker from prose.
    """
    if not write_status(
        conn,
        "UPDATE work_items SET status = 'paused', retry_at = NULL, updated_at = ? WHERE id = ?",
        (_now(), work_item_id),
    ):
        return
    events.append(
        conn,
        work_item_id,
        WorkItemEvent.BLOCKED_BY_DEPENDENCY,
        {"node_id": node_id, "blocked_by": blocked_by},
    )


def queued_request_of(row) -> dict | None:
    """The start request a `queued` row holds, or None."""
    return json.loads(row["queued_request"]) if row["queued_request"] else None


def _start_request(
    conn: sqlite3.Connection, work_item_id: str, *, verb, body, headers, from_statuses
) -> dict | None:
    """The start request to save with a held item, or None when the item is not
    in a status the door starts from. `stop_kind` goes with it because
    `work_items_stop_kind_clear` clears the column the moment the row leaves
    the stop set, and a held retry that is paused goes back to its stop."""
    row = conn.execute(
        "SELECT status, stop_kind FROM work_items WHERE id = ?", (work_item_id,)
    ).fetchone()
    if row is None or row["status"] not in [WorkItemStatus(s) for s in from_statuses]:
        return None
    return {
        "verb": verb,
        "body": body,
        "headers": headers,
        "from": row["status"],
        "stop_kind": row["stop_kind"],
        "at": _now(),
    }


def queue_work_item(
    conn: sqlite3.Connection,
    work_item_id: str,
    *,
    verb: str,
    body: dict,
    headers: dict[str, str],
    from_statuses,
    held_by: str | None = None,
) -> bool:
    """Hold a start request the board had no slot for (`kraft.start_queue`),
    or whose checkout another in-place item, `held_by`, is using. True when it
    queued; False when the item is not in a status the door starts from.

    The request is saved, not a prepared run: the rebase, the counter clearing
    and the steer all happen when the item starts, against the code as it is
    then.
    """
    request = _start_request(
        conn, work_item_id, verb=verb, body=body, headers=headers, from_statuses=from_statuses
    )
    if request is None:
        return False
    if not write_status(
        conn,
        "UPDATE work_items SET status = 'queued', queued_request = ?, retry_at = NULL, "
        "updated_at = ? WHERE id = ?",
        (json.dumps(request), request["at"], work_item_id),
    ):
        return False
    payload = {"verb": verb, "from": request["from"]}
    if held_by is not None:
        payload |= checkout_reason(conn, held_by)
    events.append(conn, work_item_id, WorkItemEvent.QUEUED, payload)
    return True


class CheckoutBusy(Exception):
    """An agent session outside the walk found its checkout in use by another
    in-place item (`create_session(takes_checkout=True)`); nothing started."""

    def __init__(self, holder: str, title: str):
        super().__init__(f"the checkout is in use by {title}")
        self.holder = holder


def checkout_holder(conn: sqlite3.Connection, work_item_id: str) -> str | None:
    """The other in-place item working in this item's checkout folder
    (`folder_holder`). None for a worktree item, and for an item already
    `active`, which holds the checkout itself."""
    row = conn.execute("SELECT * FROM work_items WHERE id = ?", (work_item_id,)).fetchone()
    if row is None or row["status"] == WorkItemStatus.ACTIVE or not is_in_place(row):
        return None
    return folder_holder(conn, row["repo"], work_item_id)


#: How long after its row stopped a session's processes are looked for: a
#: stop is written before they are killed (a 2s flush, then a 10s group kill).
REAP_WINDOW_S = 120


def _group_alive(pgid: int, started: float | None) -> bool:
    """Whether the process group a session leads (`start_new_session`) has a
    member left. A live leader counts only as the process Kraft launched,
    by its start time: a reused pid is anyone's. Past a gone leader, its
    group's other members: no pid is reused while its group has one.
    `PermissionError` is macOS's answer for a zombie-only group."""
    from kraft.worker import reattach

    if reattach._pid_alive(pgid):
        return reattach._identity_ok(pgid, started)
    try:
        os.killpg(pgid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    return True


def recently_stopped(
    conn: sqlite3.Connection, other_than: str = "", within: int | None = REAP_WINDOW_S
) -> list[sqlite3.Row]:
    """Sessions written stopped within `within` seconds (any time, for None)
    that recorded a pid, each as its item's row with `session_pid` and
    `session_started`: ones whose processes a stop may not have reached yet."""
    since = (
        (datetime.fromisoformat(_now()) - timedelta(seconds=within)).isoformat()
        if within is not None
        else ""
    )
    return conn.execute(
        "SELECT w.*, s.pid AS session_pid, s.pid_start_time AS session_started "
        "FROM work_items w JOIN worker_sessions s ON s.work_item_id = w.id "
        "WHERE w.id != ? AND s.pid IS NOT NULL AND s.exited_at >= ? "
        f"AND s.status NOT IN ({in_list(LIVE)}) ORDER BY w.id",
        (other_than, since),
    ).fetchall()


def folder_holder(conn: sqlite3.Connection, folder: str, other_than: str) -> str | None:
    """The in-place item, other than `other_than`, working in `folder`: one
    that is `active`, or has a live session, or a person has taken over
    (`kraft item takeover`, whose lock writes neither), or one whose row has
    stopped but whose processes are not yet gone, still writing in the checkout.

    Read from the rows and the process table, not kept in a lock of its own,
    so a restart neither loses nor doubles it. The folder is compared as
    itself (`_folder`): two spellings of one checkout are one lease."""
    from kraft.takeover import lock_live  # it imports the store

    path, folder = folder, _folder(folder)
    working = conn.execute(
        "SELECT * FROM work_items w WHERE id != ? AND (status = ? OR EXISTS ("
        "SELECT 1 FROM worker_sessions s WHERE s.work_item_id = w.id "
        f"AND s.status IN ({in_list(LIVE)}))) ORDER BY id",
        (other_than, WorkItemStatus.ACTIVE),
    )
    stopping = recently_stopped(conn, other_than)

    def here(o) -> bool:
        return is_in_place(o) and _folder(o["repo"]) == folder

    # shortcut: parses each working item's chain inside the writer; fine for a
    # board of tens of items, a stored `in_place` column when it is hundreds.
    return (
        next((o["id"] for o in working if here(o)), None)
        or next((o["id"] for o in folder_takeovers(conn, path, other_than) if lock_live(o)), None)
        or next(
            (
                o["id"]
                for o in stopping
                if here(o) and _group_alive(o["session_pid"], o["session_started"])
            ),
            None,
        )
    )


def folder_takeovers(conn: sqlite3.Connection, folder: str, other_than: str) -> list:
    """The in-place items, other than `other_than`, in `folder` whose row holds
    a takeover lock (`kraft item takeover`), live or stale: the caller checks
    the lock's process. `folder_holder` sees neither a status nor a session row
    for one, since a takeover writes neither."""
    folder = _folder(folder)
    rows = conn.execute(
        "SELECT * FROM work_items WHERE id != ? AND takeover_pid IS NOT NULL", (other_than,)
    )
    return [o for o in rows if is_in_place(o) and _folder(o["repo"]) == folder]


def _folder(path: str):
    """A folder by its device and inode, so a link or, on a case-insensitive
    volume, another case of its name is the same folder; resolved, for one
    that cannot be read."""
    try:
        st = os.stat(path)
    except OSError:
        return os.path.realpath(path)
    return st.st_dev, st.st_ino


def checkout_reason(conn: sqlite3.Connection, holder: str) -> dict:
    """Why an item waits for its checkout, as its queued event and answer say it."""
    title = conn.execute("SELECT title FROM work_items WHERE id = ?", (holder,)).fetchone()
    return {"why": "checkout", "held_by": holder, "held_by_title": title["title"]}


def is_in_place(row) -> bool:
    """Whether the item runs in its repository's checkout. False for a row
    with no row, no snapshot, or one that did not select it."""
    chain = materialized_chain_of(row) if row is not None else None
    return chain is not None and chain.target.in_place


#: Where a queued item goes back to. A literal each, like `MANUAL_ENDS`, so no
#: reader of this module can take either for a claim to `active`.
_PUT_BACK = {
    WorkItemStatus.PAUSED: (
        "UPDATE work_items SET status = 'paused', stop_kind = ?, queued_request = NULL, "
        "updated_at = ? WHERE id = ? AND status IN ('queued', 'blocked')"
    ),
    WorkItemStatus.NEEDS_HUMAN: (
        "UPDATE work_items SET status = 'needs_human', stop_kind = ?, queued_request = NULL, "
        "updated_at = ? WHERE id = ? AND status IN ('queued', 'blocked')"
    ),
}


def take_queued(conn: sqlite3.Connection, work_item_id: str) -> dict | None:
    """Put a queued or blocked item back where it came from and hand back its
    request, for the scheduler to start it through the door that queued it. No
    event: the door writes its own. None when the item is neither."""
    row = conn.execute(
        "SELECT status, queued_request FROM work_items WHERE id = ?", (work_item_id,)
    ).fetchone()
    held = (WorkItemStatus.QUEUED, WorkItemStatus.BLOCKED)
    if row is None or row["status"] not in held or not row["queued_request"]:
        return None
    request = json.loads(row["queued_request"])
    if not write_status(
        conn,
        _PUT_BACK[WorkItemStatus(request["from"])],
        (request["stop_kind"], _now(), work_item_id),
    ):
        return None
    return request


def dequeue_work_item(
    conn: sqlite3.Connection, work_item_id: str, *, why: str, detail: str | None = None
) -> bool:
    """Take a queued or blocked item out of the hold for good: a person paused
    it, or what it comes after was abandoned. It goes back to the status it
    came from, stop reason included. Its event says what was dropped after
    any `detail` (`_common.dropped`), with the words a person attached, so
    they are not lost."""
    request = take_queued(conn, work_item_id)
    if request is None:
        return False
    events.append(
        conn,
        work_item_id,
        WorkItemEvent.DEQUEUED,
        {"why": why, "detail": joined(detail, request), "to": request["from"]},
    )
    return True


#: Set by the start queue while it replays a request whose door spawns the
#: work before that work claims the item or writes its session
#: (`start_queue._SPAWNS`). The work's task inherits it, and `replay_claimed`
#: says the replay has started, so the queue does not count it started sooner.
REPLAY_CLAIMED: ContextVar[asyncio.Event | None] = ContextVar("replay_claimed", default=None)


def replay_claimed() -> None:
    """The replay running in this task now holds its claim or its session."""
    if (claimed := REPLAY_CLAIMED.get()) is not None:
        claimed.set()


def keep_place(conn: sqlite3.Connection, work_item_id: str, at: str) -> None:
    """Give a queued item back the queue time it had: the scheduler took it,
    the door found the slot gone and queued it again, and it must not go to
    the back for that."""
    conn.execute(
        "UPDATE work_items SET queued_request = json_set(queued_request, '$.at', ?) "
        "WHERE id = ? AND status = 'queued'",
        (at, work_item_id),
    )


def queued_ids(conn: sqlite3.Connection) -> list[str]:
    """The queue, earliest first."""
    return [
        r["id"]
        for r in conn.execute(
            "SELECT id FROM work_items WHERE status = 'queued' "
            "ORDER BY json_extract(queued_request, '$.at'), id"
        )
    ]


def set_dependencies(conn: sqlite3.Connection, work_item_id: str, ids: list[str]) -> None:
    """The work items `work_item_id` comes after. Set at intake; afterwards only
    `drop_dependencies` shortens it, so a cycle cannot be built."""
    conn.execute(
        "UPDATE work_items SET depends_on = ? WHERE id = ?",
        (json.dumps(ids) if ids else None, work_item_id),
    )


def dependency_problem(conn: sqlite3.Connection, ids: list[str]) -> str | None:
    """Why a new item cannot come after `ids`, or None."""
    for dep in ids:
        row = conn.execute("SELECT status FROM work_items WHERE id = ?", (dep,)).fetchone()
        if row is None:
            return f"no work item {dep!r} to come after"
        if row["status"] == WorkItemStatus.ABANDONED:
            return (
                f"work item {dep} was abandoned and will never complete: nothing can come after it"
            )
    return None


#: Below this many characters a value names a work item only by being its
#: whole id, so a one- or two-character typo cannot land on an arbitrary item.
MIN_PREFIX = 4
#: What a start of an id may be made of: every id Kraft mints is lowercase
#: hex or lowercase base32. Anything else is matched only whole.
_PREFIX_CHARS = re.compile(r"[0-9a-z]+")


def _may_be_a_prefix(given: str) -> bool:
    return len(given) >= MIN_PREFIX and _PREFIX_CHARS.fullmatch(given) is not None


def match_ids(candidates: Iterable[str], given: str) -> list[str]:
    """`match_work_item_ids` over ids already in hand (an item's own
    dependencies)."""
    ids = list(candidates)
    if given in ids:
        return [given]
    if not _may_be_a_prefix(given):
        return []
    return sorted(i for i in ids if i.startswith(given))


#: The ids that start with a value, as a range the primary key's index
#: answers rather than a scan of every row: a `[0-9a-z]` start is at or below
#: each of them, and the start followed by `~` above each, since every id
#: Kraft mints is lowercase hex or base32 and `~` sorts after all of those.
#: Case-sensitive, unlike `LIKE`, and no character is a wildcard.
_STARTING_WITH = "id >= ? AND id < ?"


def _starting_with(start: str) -> tuple[str, str]:
    return start, start + "~"


def match_work_item_ids(conn: sqlite3.Connection, given: str) -> list[str]:
    """The ids `given` names: its own when an item has exactly that id, else
    every id it is the start of, when it may be a prefix (`MIN_PREFIX`
    characters or more, from `[0-9a-z]`). An exact id wins over a longer id it
    is also the start of. Asked on every request that names an item, so by a
    range of the primary key (`_STARTING_WITH`)."""
    exact = conn.execute("SELECT id FROM work_items WHERE id = ?", (given,)).fetchone()
    if exact is not None:
        return [exact["id"]]
    if not _may_be_a_prefix(given):
        return []
    rows = conn.execute(
        f"SELECT id FROM work_items WHERE {_STARTING_WITH} ORDER BY id", _starting_with(given)
    ).fetchall()
    return [r["id"] for r in rows]


def work_item_id_taken(conn: sqlite3.Connection, candidate: str) -> bool:
    """Whether an item has the id `candidate`, or an older, longer id that
    starts with it: that item would stop answering to `candidate` as a prefix
    (`match_work_item_ids`) the moment a new item took it. `candidate` is a
    minted id, so made of the characters `_STARTING_WITH` relies on."""
    row = conn.execute(
        f"SELECT 1 FROM work_items WHERE {_STARTING_WITH} LIMIT 1", _starting_with(candidate)
    ).fetchone()
    return row is not None


def any_unfinished(conn: sqlite3.Connection, ids: list[str]) -> bool:
    """Whether any of `ids` is not `completed` yet."""
    return any(
        conn.execute(
            "SELECT 1 FROM work_items WHERE id = ? AND status != 'completed'", (dep,)
        ).fetchone()
        for dep in ids
    )


def dependencies_of(conn: sqlite3.Connection, work_item_id: str) -> list[dict]:
    """What the item comes after, in the order it was declared. `met` is true
    only for a `completed` one: its whole chain ran, post-merge nodes included."""
    row = conn.execute("SELECT depends_on FROM work_items WHERE id = ?", (work_item_id,)).fetchone()
    ids = json.loads(row["depends_on"]) if row is not None and row["depends_on"] else []
    out = []
    for dep in ids:
        found = conn.execute(
            "SELECT id, title, status FROM work_items WHERE id = ?", (dep,)
        ).fetchone()
        if found is not None:
            out.append(
                {
                    "id": found["id"],
                    "title": found["title"],
                    "status": found["status"],
                    "met": found["status"] == WorkItemStatus.COMPLETED,
                }
            )
    return out


def unmet_dependencies(conn: sqlite3.Connection, work_item_id: str) -> list[dict]:
    return [d for d in dependencies_of(conn, work_item_id) if not d["met"]]


def block_work_item(
    conn: sqlite3.Connection,
    work_item_id: str,
    *,
    verb: str,
    body: dict,
    headers: dict[str, str],
    from_statuses,
) -> bool:
    """Hold a start request until the items this one comes after complete.
    The request is saved as a queued one is; `release_blocked` moves the item
    to the queue, which makes the request again."""
    request = _start_request(
        conn, work_item_id, verb=verb, body=body, headers=headers, from_statuses=from_statuses
    )
    if request is None:
        return False
    if not write_status(
        conn,
        "UPDATE work_items SET status = 'blocked', queued_request = ?, retry_at = NULL, "
        "updated_at = ? WHERE id = ?",
        (json.dumps(request), request["at"], work_item_id),
    ):
        return False
    events.append(
        conn,
        work_item_id,
        WorkItemEvent.BLOCKED,
        {
            "verb": verb,
            "from": request["from"],
            "on": [d["id"] for d in unmet_dependencies(conn, work_item_id)],
        },
    )
    return True


def release_blocked(conn: sqlite3.Connection) -> list[str]:
    """One pass over the blocked items. One whose dependencies are all met
    joins the queue, at the back; one with an abandoned dependency goes back
    where it came from, because that dependency will never be met. Returns the
    ids released."""
    released = []
    rows = conn.execute(
        "SELECT id FROM work_items WHERE status = 'blocked' "
        "ORDER BY json_extract(queued_request, '$.at'), id"
    ).fetchall()
    for row in rows:
        wid = row["id"]
        unmet = unmet_dependencies(conn, wid)
        dead = [d for d in unmet if d["status"] == WorkItemStatus.ABANDONED]
        if dead:
            dequeue_work_item(
                conn,
                wid,
                why="dependency_abandoned",
                detail=", ".join(f"{d['id']} ({d['title']})" for d in dead),
            )
        elif not unmet:
            now = _now()
            if write_status(
                conn,
                "UPDATE work_items SET status = 'queued', "
                "queued_request = json_set(queued_request, '$.at', ?), updated_at = ? "
                "WHERE id = ? AND status = 'blocked'",
                (now, now, wid),
            ):
                events.append(conn, wid, WorkItemEvent.UNBLOCKED, {})
                released.append(wid)
    return released


def drop_dependencies(
    conn: sqlite3.Connection, work_item_id: str, only: str | None = None
) -> list[str]:
    """Stop the item coming after `only`, or after every item it still waits
    on. A met dependency stays on the record. Returns the ids dropped."""
    deps = dependencies_of(conn, work_item_id)
    dropped = [d["id"] for d in deps if (d["id"] == only if only else not d["met"])]
    if dropped:
        set_dependencies(conn, work_item_id, [d["id"] for d in deps if d["id"] not in dropped])
        events.append(conn, work_item_id, WorkItemEvent.DEPENDENCIES_DROPPED, {"dropped": dropped})
    return dropped


def mark_reentered(conn: sqlite3.Connection, work_item_id: str) -> bool:
    """Flip a `waiting` (or `rate_limited`) item back to `active` the instant
    its own poller decides to re-enter it, before the spawned run has done
    anything -- so the *next* tick's `WHERE status = 'waiting'` no longer
    matches this row (Kraft-ppk9). No event: `node_started` already narrates
    the re-entry once the walk actually begins; this is bookkeeping to make
    the row stop looking due, not something a human reads.

    False, and nothing written, for an item an operator ended after the
    poller selected it (Kraft-dncfg), or whose checkout another in-place item
    is using (`checkout_holder`): the poller tries again next tick.
    """
    if checkout_holder(conn, work_item_id) is not None:
        return False
    return write_status(
        conn,
        "UPDATE work_items SET status = 'active', retry_at = NULL, updated_at = ? WHERE id = ?",
        (_now(), work_item_id),
    )


def mark_completed(conn: sqlite3.Connection, work_item_id) -> None:
    conn.execute(
        "UPDATE work_items SET status = 'completed', updated_at = ? WHERE id = ?",
        (_now(), work_item_id),
    )
    events.append(conn, work_item_id, WorkItemEvent.COMPLETED, {})


#: An operator's terminal action -> (the write that ends the item, its audit
#: event, the ordinary event every reader of that status already knows). The
#: status is a literal in each write, not a parameter, so no reader of this
#: module (`dev/check_claim_handoff.py`) can take it for a claim to `active`.
MANUAL_ENDS = {
    "complete": (
        "UPDATE work_items SET status = 'completed', retry_at = NULL, queued_request = NULL, "
        "updated_at = ? WHERE id = ?",
        WorkItemEvent.MANUALLY_COMPLETED,
        WorkItemEvent.COMPLETED,
    ),
    "cancel": (
        "UPDATE work_items SET status = 'abandoned', retry_at = NULL, queued_request = NULL, "
        "updated_at = ? WHERE id = ?",
        WorkItemEvent.CANCELLED,
        WorkItemEvent.ABANDONED,
    ),
}


def end_work_item(
    conn: sqlite3.Connection,
    work_item_id: str,
    action: str,
    reason: str,
    *,
    session_ids: list[str] | None = None,
) -> None:
    """End an item by an operator's explicit `complete` or `cancel`
    (`manual-completion-is-an-explicit-work-item-terminal-action`,
    `manual-cancellation-is-an-explicit-work-item-terminal-action`).

    One write: the running sessions are marked `paused` before the caller
    signals them (`pause_work_item`'s ordering), the status leaves the running
    set for good -- which is what stops the walk at its next node -- and the
    audit event carries the reason and the node the item stood on.
    """
    ending, audit, ordinary = MANUAL_ENDS[action]
    now = _now()
    for sid in session_ids or []:
        conn.execute(
            "UPDATE worker_sessions SET status = 'paused', exited_at = ? "
            "WHERE work_item_id = ? AND id = ?",
            (now, work_item_id, sid),
        )
        events.append(conn, work_item_id, SessionEvent.WORKER_SESSION_PAUSED, {"session_id": sid})
    node_id = conn.execute(
        "SELECT current_node_id FROM work_items WHERE id = ?", (work_item_id,)
    ).fetchone()[0]
    conn.execute(ending, (now, work_item_id))
    events.append(conn, work_item_id, audit, {"reason": reason, "node_id": node_id})
    events.append(conn, work_item_id, ordinary, {})


def set_bead_id(conn: sqlite3.Connection, work_item_id, bead_id: str) -> None:
    """A late backfill (Kraft-dr3n): bd was down at intake, and a bead only
    exists for this item from completion time on -- record it, same as if
    intake had filed it in the first place."""
    conn.execute(
        "UPDATE work_items SET bead_id = ?, updated_at = ? WHERE id = ?",
        (bead_id, _now(), work_item_id),
    )


def active_count(conn: sqlite3.Connection) -> int:
    """How many work items are running right now.

    One definition, because two callers bound against it: auto-intake decides
    whether to pick anything up, and a manual resume is refused when the last
    slot is taken. Two copies of this query would let those two disagree about
    what "busy" means.
    """
    return conn.execute(
        f"SELECT COUNT(*) FROM work_items WHERE status IN ({in_list(HOLDS_SLOT)})"
    ).fetchone()[0]


def open_counts_by_repo(conn: sqlite3.Connection) -> dict[str, int]:
    """Items not ended, per repository path: what a repo cannot be removed under."""
    rows = conn.execute(
        f"SELECT repo, COUNT(*) FROM work_items WHERE status NOT IN ({marks(ENDED)}) GROUP BY repo",
        ENDED,
    ).fetchall()
    return {r[0]: r[1] for r in rows}


def abandon_work_item(
    conn: sqlite3.Connection,
    work_item_id: str,
    reason: str | None = None,
    *,
    branch_kept: str | None = None,
) -> None:
    """Terminal. The row stays — its events and sessions are still the record of
    what happened — but it is out of the running set for good, and off the board.
    `reason` is why a person dropped it, kept on the event when given;
    `branch_kept` why an in-place item's branch stayed (`inplace.drop_branch`).
    """
    conn.execute(
        "UPDATE work_items SET status = 'abandoned', queued_request = NULL, updated_at = ? "
        "WHERE id = ?",
        (_now(), work_item_id),
    )
    payload = {"reason": reason} if reason else {}
    if branch_kept is not None:
        payload["branch_kept"] = branch_kept
    events.append(conn, work_item_id, WorkItemEvent.ABANDONED, payload)


def archive_work_item(
    conn: sqlite3.Connection,
    work_item_id: str,
    by: str,
    *,
    kept_branch: str | None = None,
    unpushed_commits: int | None = None,
    rescued_branch: str | None = None,
    rescued_commits: int | None = None,
    worktree_kept: str | None = None,
    branch_kept: str | None = None,
    reason: str | None = None,
) -> None:
    """Marks a completed/abandoned item archived without touching `status`
    (UI v2 · 03): "Ended as" keeps reading completed/abandoned, and every
    board count that filters on status still excludes an archived item only
    because the list query adds its own `archived_at IS NULL` (board.py).

    `by` is `"you"` (the archive route) or `"auto"` (the poller) — shown in
    the Archived view's ARCHIVED column ("today · by you" / "2 days ago ·
    auto"). `kept_branch` and `unpushed_commits` go on the event when the
    archive left the item's branch in place because nothing else held its
    commits; `rescued_branch` and `rescued_commits` when it named a detached
    HEAD's commits; `worktree_kept` (the reason) when that failed and the
    worktree stayed; `branch_kept` why an in-place item's branch stayed
    (`inplace.drop_branch`). `reason` is `"storage"` when the storage limit's automatic
    clean-up archived it (`kraft.storage.tick`).
    """
    now = _now()
    conn.execute(
        "UPDATE work_items SET archived_at = ?, archived_by = ?, updated_at = ? WHERE id = ?",
        (now, by, now, work_item_id),
    )
    payload: dict = {"by": by}
    if kept_branch is not None:
        payload |= {"kept_branch": kept_branch, "unpushed_commits": unpushed_commits}
    if rescued_branch is not None:
        payload |= {"rescued_branch": rescued_branch, "rescued_commits": rescued_commits}
    if worktree_kept is not None:
        payload["worktree_kept"] = worktree_kept
    if branch_kept is not None:
        payload["branch_kept"] = branch_kept
    if reason is not None:
        payload["reason"] = reason
    events.append(conn, work_item_id, WorkItemEvent.ARCHIVED, payload)


def restore_work_item(conn: sqlite3.Connection, work_item_id: str) -> None:
    """Puts an archived item back under Done (UI v2 · 03) -- clears the two
    columns `archive_work_item` set; `status` never moved, so there is
    nothing else to restore."""
    conn.execute(
        "UPDATE work_items SET archived_at = NULL, archived_by = NULL, updated_at = ? WHERE id = ?",
        (_now(), work_item_id),
    )
    events.append(conn, work_item_id, WorkItemEvent.RESTORED, {})


def pause_work_item(conn: sqlite3.Connection, work_item_id: str, session_ids: list[str]) -> None:
    """Mark the item and its killed sessions paused (02 §10.2).

    The log files are left alone: a paused attempt's output is still the record
    of what it managed to do before a human stopped it.

    `retry_at` is cleared too (Kraft-tnak): a paused item the `ci_wait` poller
    still considers due would be woken straight back up, and the pause would
    look like it worked and then silently undo itself.
    """
    now = _now()
    if not write_status(
        conn,
        "UPDATE work_items SET status = 'paused', retry_at = NULL, updated_at = ? WHERE id = ?",
        (now, work_item_id),
    ):
        return
    events.append(conn, work_item_id, WorkItemEvent.PAUSE_REQUESTED, {"sessions": session_ids})
    _pause_sessions(conn, work_item_id, session_ids, now)


def _pause_sessions(conn, work_item_id: str, session_ids: list[str], now: str) -> None:
    for sid in session_ids:
        conn.execute(
            "UPDATE worker_sessions SET status = 'paused', exited_at = ? "
            "WHERE work_item_id = ? AND id = ?",
            (now, work_item_id, sid),
        )
        events.append(conn, work_item_id, SessionEvent.WORKER_SESSION_PAUSED, {"session_id": sid})


def pause_for_broken_base(
    conn: sqlite3.Connection,
    work_item_id: str,
    session_ids: list[str],
    *,
    broken_by: str,
    follow_up_bead: str | None,
) -> bool:
    """Kraft-43kw: `post_merge_watch` found this item sitting on a commit
    whose pipeline just came back red, and is warning it the way the bead's
    description asks -- scoped to items actually on the broken commit, not a
    broadcast to every open item.

    A pause like a human's own (`pause_work_item`): the current node's live
    sessions, which the caller read and signals once this returns True, are
    marked paused. Leaving them running let the node go on under an item that reads
    paused -- a verification node's tests, its review and its fix rounds,
    the very rounds that would try to repair the broken base.
    """
    now = _now()
    if not write_status(
        conn,
        "UPDATE work_items SET status = 'paused', retry_at = NULL, updated_at = ? WHERE id = ?",
        (now, work_item_id),
    ):
        return False
    events.append(
        conn,
        work_item_id,
        WorkItemEvent.PAUSED_BY_BROKEN_BASE,
        {"broken_by": broken_by, "follow_up_bead": follow_up_bead},
    )
    _pause_sessions(conn, work_item_id, session_ids, now)
    return True


def set_steer(conn: sqlite3.Connection, work_item_id: str, text: str) -> None:
    conn.execute(
        "UPDATE work_items SET pending_steer_context = ?, updated_at = ? WHERE id = ?",
        (text, _now(), work_item_id),
    )
    events.append(conn, work_item_id, WorkItemEvent.STEER_CONTEXT_SET, {"steer": text})


def set_description(conn: sqlite3.Connection, work_item_id: str, description: str) -> None:
    """Replace the brief. Emits its own event: the description is prepended to
    every agent instruction, so an edit changes what later nodes are told, and
    `events` is where that has to be answerable from.
    """
    conn.execute(
        "UPDATE work_items SET description = ?, updated_at = ? WHERE id = ?",
        (description or None, _now(), work_item_id),
    )
    events.append(
        conn, work_item_id, WorkItemEvent.DESCRIPTION_EDITED, {"description": description}
    )


def set_title(conn: sqlite3.Connection, work_item_id: str, title: str) -> None:
    """Replace the label.

    Its own event type, not one shared with `set_description`: the description
    is prepended to every agent instruction and the title is a label, so the two
    edits mean different things and a `work_item_edited` that covered both would
    answer neither question from the timeline.

    Nothing downstream derives from the title. The worktree branch name was
    derived from it at intake and is deliberately not renamed — a live branch
    cannot be renamed under a running chain, and `base_ref` and the MR already
    point at it. Search indexes documents, not work-item rows, so no reindex.
    """
    conn.execute(
        "UPDATE work_items SET title = ?, updated_at = ? WHERE id = ?",
        (title, _now(), work_item_id),
    )
    events.append(conn, work_item_id, WorkItemEvent.TITLE_EDITED, {"title": title})


def set_agent_overrides(
    conn: sqlite3.Connection, work_item_id: str, agent_overrides: str | None
) -> None:
    """Replace a work item's own model/effort override (Kraft-4k6l).
    `agent_overrides` is already-serialized JSON text; `None` clears it back
    to the template's own binding -- the same nullable-column convention
    `set_description` uses. Replaces the whole stored object.
    """
    conn.execute(
        "UPDATE work_items SET agent_overrides = ?, updated_at = ? WHERE id = ?",
        (agent_overrides, _now(), work_item_id),
    )
    events.append(
        conn,
        work_item_id,
        SettingsEvent.AGENT_OVERRIDES_CHANGED,
        {"overrides": json.loads(agent_overrides) if agent_overrides else {}},
    )


def replace_agent_overrides(conn: sqlite3.Connection, work_item_id: str, overrides: dict) -> dict:
    """Replace a work item's own model/effort override with `overrides` and
    return what is stored, as 1.4 did: a field not named is gone, and so is
    one sent as `None`. `{}`, or nothing but `None`s, clears every field
    (`set_agent_overrides(..., None)`)."""
    new = {k: v for k, v in overrides.items() if v is not None}
    set_agent_overrides(conn, work_item_id, json.dumps(new) if new else None)
    return new


def set_base_ref(conn: sqlite3.Connection, work_item_id: str, sha: str) -> None:
    """Pin the commit a work item's diff is measured against.

    Written when the worktree is created, and again by
    `refresh_worktree_base` when a paused or retried item resumes onto a
    moved HEAD (Kraft-ulab). A merge-base recomputed later moves when the
    default branch moves, and a diff that changes under an unchanged work
    item is worse than no diff.
    """
    conn.execute(
        "UPDATE work_items SET base_ref = ?, updated_at = ? WHERE id = ?",
        (sha, _now(), work_item_id),
    )


def set_current_step(conn: sqlite3.Connection, work_item_id: str, step: int) -> None:
    """Record the step group the item's current node is about to run, so a
    wait or a retry can resume there instead of at group 0."""
    conn.execute("UPDATE work_items SET current_step = ? WHERE id = ?", (step, work_item_id))


def begin_measurement(
    conn: sqlite3.Connection,
    work_item_id: str,
    node_id: str,
    round: int,
    *,
    since: int | None = None,
) -> None:
    """Open a measurement of a node whose fix loop starts early.

    Stored as JSON `{node_id, round, since}`: the round it runs at, and the
    events `seq` it began after, which is what finds the record it later amends.
    `since` defaults to the newest event's `seq`."""
    if since is None:
        row = conn.execute(
            "SELECT COALESCE(MAX(seq), 0) FROM events WHERE work_item_id = ?", (work_item_id,)
        ).fetchone()
        since = row[0]
    stored = json.dumps({"node_id": node_id, "round": round, "since": since})
    conn.execute("UPDATE work_items SET measurement = ? WHERE id = ?", (stored, work_item_id))


def end_measurement(conn: sqlite3.Connection, work_item_id: str) -> None:
    """Close the item's open measurement (its record is written, or it completed)."""
    conn.execute("UPDATE work_items SET measurement = NULL WHERE id = ?", (work_item_id,))


def stored_measurement(conn: sqlite3.Connection, work_item_id: str) -> dict | None:
    """The stored measurement with the step cursor as `"step"`, or None.

    Raw: whether it still counts as open is `dispatch.open_measurement`'s call."""
    row = conn.execute(
        "SELECT measurement, current_step FROM work_items WHERE id = ?", (work_item_id,)
    ).fetchone()
    if row is None or row["measurement"] is None:
        return None
    return {**json.loads(row["measurement"]), "step": row["current_step"]}


def set_ci_pipeline_ref(conn: sqlite3.Connection, work_item_id: str, ref: str) -> None:
    """Pin `on.ci.poll` to the pipeline it last saw, stored as
    "<head_sha>:<pipeline_id>" (Kraft-ivh1). GitLab only -- GitHub's
    `ci_status` never sets `CIStatus.pipeline_ref`, so this is never called
    for a GitHub-backed item. Read back and compared against the current
    head before the next poll trusts it (a rebase or a repair's push moves
    the head, which invalidates it on its own -- no separate clear needed
    for that case).
    """
    conn.execute(
        "UPDATE work_items SET ci_pipeline_ref = ?, updated_at = ? WHERE id = ?",
        (ref, _now(), work_item_id),
    )


def set_escalation_session(
    conn: sqlite3.Connection, work_item_id: str, cli_session_id: str
) -> None:
    """Save the `claude` CLI's own session id for this item's escalation
    thread, so the next `escalate.dispatch` can `--resume` it.

    Overwritten on every turn with whatever the run just reported, rather
    than written once: `claude --resume` can "start a copy and say so"
    (`claude --help`) instead of truly resuming, and picking up whatever id
    the CLI actually used covers that without Kraft needing to detect it.
    """
    conn.execute(
        "UPDATE work_items SET escalation_session_id = ?, updated_at = ? WHERE id = ?",
        (cli_session_id, _now(), work_item_id),
    )


_TAKEOVER_COLUMNS = (
    "takeover_pid, takeover_pid_start, takeover_session_id, takeover_resumed_from, "
    "takeover_branch, takeover_tip, takeover_started_at, takeover_provider_id, "
    "takeover_in_place, takeover_agent_starting, takeover_agent_pid, takeover_agent_pid_start"
)


def take_takeover_lock(
    conn: sqlite3.Connection,
    work_item_id: str,
    *,
    pid: int,
    pid_start: float,
    session_id: str,
    resumed_from: str | None,
    branch: str,
    tip: str,
    provider_id: str | None = None,
    in_place: bool = False,
) -> None:
    """Record that a person has the item's agent session open (`kraft item
    takeover`). The CLI's own `pid` holds it until the agent's is written
    (`set_takeover_agent_pid`). `session_id` is the lock's token;
    `provider_id` the session the person uses, when known. The two defaults
    are a fork whose provider id is not known, so a new lock never leaves
    `takeover_in_place` NULL. The caller has already refused a second lock, in
    the same write."""
    conn.execute(
        "UPDATE work_items SET takeover_pid = ?, takeover_pid_start = ?, "
        "takeover_session_id = ?, takeover_resumed_from = ?, takeover_branch = ?, "
        "takeover_tip = ?, takeover_started_at = ?, takeover_provider_id = ?, "
        "takeover_in_place = ?, takeover_agent_starting = NULL, takeover_agent_pid = NULL, "
        "takeover_agent_pid_start = NULL WHERE id = ?",
        (
            pid,
            pid_start,
            session_id,
            resumed_from,
            branch,
            tip,
            _now(),
            provider_id,
            int(in_place),
            work_item_id,
        ),
    )


def takeover_lock(conn: sqlite3.Connection, work_item_id: str) -> sqlite3.Row | None:
    """The item's `takeover_*` columns, or None when no takeover holds it.
    Raw: whether the pid behind it is alive is `takeover.live`'s call."""
    row = conn.execute(
        f"SELECT {_TAKEOVER_COLUMNS} FROM work_items WHERE id = ?", (work_item_id,)
    ).fetchone()
    return row if row is not None and row["takeover_pid"] is not None else None


def takeover_locked_ids(conn: sqlite3.Connection) -> list[str]:
    """The items a takeover lock is on, live or not."""
    return [r[0] for r in conn.execute("SELECT id FROM work_items WHERE takeover_pid IS NOT NULL")]


def clear_takeover_lock(conn: sqlite3.Connection, work_item_id: str) -> None:
    conn.execute(
        "UPDATE work_items SET takeover_pid = NULL, takeover_pid_start = NULL, "
        "takeover_session_id = NULL, takeover_resumed_from = NULL, takeover_branch = NULL, "
        "takeover_tip = NULL, takeover_started_at = NULL, takeover_provider_id = NULL, "
        "takeover_in_place = NULL, takeover_agent_starting = NULL, takeover_agent_pid = NULL, "
        "takeover_agent_pid_start = NULL WHERE id = ?",
        (work_item_id,),
    )


def mark_takeover_agent_starting(
    conn: sqlite3.Connection, work_item_id: str, session_id: str
) -> bool:
    """The CLI is about to start the agent. Lands only on the lock `session_id`
    took, so a late write can't touch a released or re-taken one."""
    done = conn.execute(
        "UPDATE work_items SET takeover_agent_starting = 1 "
        "WHERE id = ? AND takeover_pid IS NOT NULL AND takeover_session_id = ?",
        (work_item_id, session_id),
    )
    return done.rowcount == 1


def set_takeover_agent_pid(
    conn: sqlite3.Connection,
    work_item_id: str,
    session_id: str,
    *,
    pid: int,
    pid_start: float,
) -> bool:
    """The agent's own process, written after it was spawned. Same guard as the marker."""
    done = conn.execute(
        "UPDATE work_items SET takeover_agent_pid = ?, takeover_agent_pid_start = ? "
        "WHERE id = ? AND takeover_pid IS NOT NULL AND takeover_session_id = ?",
        (pid, pid_start, work_item_id, session_id),
    )
    return done.rowcount == 1


def set_cli_session_id(
    conn: sqlite3.Connection, work_item_id: str, session_row_id: str, cli_session_id: str
) -> None:
    """Leave a takeover's CLI session on the paused worker row it forked from,
    so the next resume continues it (`dispatch._resumable_session`)."""
    conn.execute(
        "UPDATE worker_sessions SET cli_session_id = ? WHERE work_item_id = ? AND id = ?",
        (cli_session_id, work_item_id, session_row_id),
    )


def take_steer(conn: sqlite3.Connection, work_item_id: str) -> str | None:
    """Read and clear the pending steer — it belongs to one relaunch, not to every
    later one."""
    row = conn.execute(
        "SELECT pending_steer_context FROM work_items WHERE id = ?", (work_item_id,)
    ).fetchone()
    text = row["pending_steer_context"] if row else None
    if text:
        conn.execute(
            "UPDATE work_items SET pending_steer_context = NULL WHERE id = ?", (work_item_id,)
        )
    return text


def claim_for_run(
    conn: sqlite3.Connection,
    work_item_id: str,
    *,
    from_statuses: list[str],
    to_status: str = WorkItemStatus.ACTIVE,
    limit: int | None = None,
) -> bool:
    """Conditionally flip `work_item_id` to `to_status`. True when this caller
    won the claim.

    `UPDATE ... WHERE status IN (...)` is one statement on Kraft's single
    writer connection: of two callers racing to claim the same item, exactly
    one sees `rowcount == 1` and the other sees 0 -- the item can never be
    claimed twice, whatever runs between the check and the write.

    `limit`, when given, folds the `active_count` capacity check into the
    same `UPDATE` instead of a separate `st.db.read` taken before it -- a
    snapshot read isn't serialized against another writer's claim the way
    two writes are against each other, so two items resumed/retried
    milliseconds apart could each read a free slot and each independently
    win (Kraft-m43g, Kraft-nxht). `rowcount == 0` now means either "not in
    an eligible status" or "no slot free"; callers already can't tell those
    apart from the return value alone, so they re-read `active_count()`
    after a failed claim purely to word their own error message.

    `retry_at` is cleared unconditionally, the same convention every other
    flip-to-active function in this module already follows (`mark_reentered`,
    `pause_work_item`, `chain.skip_node`) -- a claim out of `waiting` or
    `rate_limited` must not leave a stale due-timestamp behind it.

    The caller still owns its own event for the transition (`work_item_resumed`,
    `work_item_retried`, `node_skipped`, ...); this owns only the status
    column, so a caller that loses the race can 409 before writing anything
    else.

    False too while another in-place item works in this item's checkout
    (`checkout_holder`); a caller tells that apart by reading it again.

    Never claims an item whose one-off chain has custom content nobody has
    approved (`one_off_pending`): whatever started it, a start nobody pressed
    included, it stays as it was.
    """
    from_statuses = [WorkItemStatus(s) for s in from_statuses]
    to_status = WorkItemStatus(to_status)
    # Atomic with the UPDATE below: the caller runs this whole on Kraft's one writer connection.
    if to_status == WorkItemStatus.ACTIVE and checkout_holder(conn, work_item_id) is not None:
        return False
    placeholders = marks(from_statuses)
    capacity_clause = ""
    params: tuple = (to_status, _now(), work_item_id, *from_statuses)
    if limit is not None:
        capacity_clause = (
            f" AND (SELECT COUNT(*) FROM work_items WHERE status IN ({in_list(HOLDS_SLOT)})) < ?"
        )
        params = (*params, limit)
    return write_status(
        conn,
        f"UPDATE work_items SET status = ?, retry_at = NULL, updated_at = ? "
        f"WHERE id = ? AND status IN ({placeholders}) AND one_off_pending = 0{capacity_clause}",
        params,
    )


def resume_work_item(conn: sqlite3.Connection, work_item_id: str, steer: str | None) -> None:
    """Record the resume. The status flip is `claim_for_run`'s now, called by
    the route before the worktree rebase (Kraft-11e0) -- this only narrates it.
    Deliberately does NOT touch retry_counters: a human-initiated interruption
    is not a plugin failure."""
    events.append(conn, work_item_id, WorkItemEvent.RESUMED, {"steer": steer})


def recent_auto_pickups(conn: sqlite3.Connection, limit: int = 10) -> list[dict]:
    """Work items auto-intake started, newest first (design 31 "Recent pickups").
    Only items whose `work_item_created` event carries `source: "auto_intake"` --
    a skipped candidate never got a work item, so a skip never appears here
    (Kraft-e6x0: tracked, not built)."""
    rows = conn.execute(
        "SELECT e.work_item_id, e.payload, e.created_at, w.status "
        "FROM events e JOIN work_items w ON w.id = e.work_item_id "
        "WHERE e.type = ? "
        "AND json_extract(e.payload, '$.source') = 'auto_intake' "
        "ORDER BY e.created_at DESC LIMIT ?",
        (WorkItemEvent.CREATED, limit),
    ).fetchall()
    out = []
    for r in rows:
        payload = json.loads(r["payload"])
        out.append(
            {
                "work_item_id": r["work_item_id"],
                "bead_id": payload.get("bead_id"),
                "title": payload.get("title"),
                "repo": payload.get("repo"),
                "priority": payload.get("priority"),
                "status": r["status"],
                "at": r["created_at"],
            }
        )
    return out


def last_auto_pickup_at(conn: sqlite3.Connection) -> dict[str, str]:
    """Repo path -> ISO timestamp of its most recent auto-intake start."""
    rows = conn.execute(
        "SELECT json_extract(e.payload, '$.repo') AS repo, MAX(e.created_at) AS at "
        "FROM events e WHERE e.type = ? "
        "AND json_extract(e.payload, '$.source') = 'auto_intake' "
        "GROUP BY repo",
        (WorkItemEvent.CREATED,),
    ).fetchall()
    return {r["repo"]: r["at"] for r in rows if r["repo"]}


def open_duplicates(
    conn: sqlite3.Connection, repo: str, title: str, implements_beads: list[str]
) -> list[tuple[sqlite3.Row, str]]:
    """Open items in `repo` a new filing looks like (Kraft-s7c04.30), each with
    why: the same title (case and surrounding space aside), or a bead both say
    they implement. Exact on purpose: no fuzzy match, so no false alarm to
    learn to ignore."""
    wanted = title.strip().casefold()
    out = []
    for row in conn.execute(
        "SELECT id, title, status, implements_beads FROM work_items "
        f"WHERE repo = ? AND status NOT IN ({marks(ENDED)}) ORDER BY created_at",
        (repo, *ENDED),
    ):
        shared = sorted(set(implements_beads) & set(json.loads(row["implements_beads"] or "[]")))
        if shared:
            out.append((row, f"also implements {', '.join(shared)}"))
        elif row["title"].strip().casefold() == wanted:
            out.append((row, "same title"))
    return out
