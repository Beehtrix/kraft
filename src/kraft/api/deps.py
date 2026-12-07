"""Helpers shared by several route modules.

Renamed public at this split (Kraft api.py -> kraft/api package): `guard`,
`bd_cwd`, `spawn`, `launch`, `repos_path` used to be `_guard`, `_bd_cwd`,
`_spawn`, `_launch`, `_repos_path` on `kraft.api` — `kraft.intake`,
`kraft.waits`, and `kraft.rate_limit_retry` import them lazily by name, so a
star re-export (which skips underscore names) would otherwise have stranded
them.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import logging
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import yaml
from fastapi import FastAPI, HTTPException

from kraft import archive, executor, ids, storage, store, when_free
from kraft import builtins as builtins_mod
from kraft import config as config_mod
from kraft import forges as forges_mod
from kraft.adapters import subprocess as _subprocess
from kraft.adapters.forge import git as forge_git
from kraft.adapters.forge import git_auth
from kraft.adapters.forge import mr as forge_mr
from kraft.adapters.forge.models import ForgeError
from kraft.addons import drift
from kraft.addons import load as addons_load
from kraft.config import RepoEntry
from kraft.policy import (
    DEFAULT_OUTPUTS_MAX_BYTES,
    NO_BUDGET,
    InstancePolicy,
    InstancePolicyInput,
    Policy,
    PolicyError,
    PolicyInput,
    TemplatePolicyOverride,
)
from kraft.templates import one_off, revision
from kraft.templates.environment import (
    RootPointerPolicy,
    TemplateEnvironmentError,
    WorkItemTarget,
    branch_name_problem,
)
from kraft.templates.library import (
    ADDON_YAML_NODES,
    LIBRARY_FILE,
    TemplateLibrary,
    TemplateLibraryError,
)
from kraft.vocab import ENDED, LIVE, ChainEvent, StopKind
from kraft.worker import steering as steering_mod

logger = logging.getLogger(__name__)

#: Kraft-c5ui: the `cancel(..., timeout=...)` a caller passes when it has
#: nothing riding on the old task actually being gone by the time it returns
#: -- gate approve/reject already SIGTERM'd the review process themselves,
#: and pause spawns no replacement -- so all three would rather return late
#: than hang the request on a git/forge call the old task is parked in.
#: `skip` does not use this: it spawns a replacement off the assumption the
#: old task is gone, so it still waits unbounded.
CANCEL_TIMEOUT = 5.0


class AlreadyRunning(RuntimeError):
    """A live executor task already holds this key. Not `HTTPException`:
    three of `spawn`'s callers are pollers, not routes, and making `waits`
    import FastAPI to catch its own race is backwards. Routes translate this
    into a 409; pollers catch it and log-and-skip, because a poller finding
    an item already running is a normal race, not a poller crash."""


async def guard(db, wid: str, coro) -> None:
    try:
        await coro
    except asyncio.CancelledError:
        raise
    except AssertionError:
        # Kraft's own broken invariant (and, under pytest, the real-agent
        # guard) -- never evidence of an executor crash, so it must not
        # become a needs_human stop. `dispatch.measure_node` carves out the
        # same exception for the same reason (Kraft-cpotk); mirror it here.
        raise
    except Exception as exc:  # noqa: BLE001
        logger.exception("executor task crashed for %s", wid)
        reason = f"executor crashed: {exc!r}"
        try:
            await db.write(
                lambda c: store.mark_needs_human(
                    c, wid, None, reason, kind=StopKind.INFRA, facts={"cause": "crash"}
                )
            )
        except Exception:  # noqa: BLE001
            logger.exception("could not mark %s needs_human after crash", wid)


def bd_cwd() -> str | None:
    return os.environ.get("KRAFT_BD_CWD") or None


def _bead_warning(st, wid: str) -> str | None:
    """Why intake filed no bead, or None — read back from the event
    `executor.intake` wrote in the same transaction as the row (Kraft-7gy)."""
    row = st.db.read(
        lambda c: c.execute(
            "SELECT payload FROM events WHERE work_item_id = ? AND type = ?",
            (wid, ChainEvent.BEAD_NOT_FILED),
        ).fetchone()
    )
    return json.loads(row["payload"])["reason"] if row else None


def task_is_live(app: FastAPI, wid: str) -> bool:
    """True if `wid` already has an undone task -- the same test `spawn` makes
    internally, exposed so a gate route can check it *before* a mutating store
    write. A gate has no status column to claim (§1 doesn't cover it): calling
    `store.approve_gate`/`apply_rejection` and only then discovering `spawn`
    refuses would leave the gate cleared and the item `active` with no walk
    behind it -- the exact stranding `claim_for_run`'s ordering exists to
    prevent everywhere else. Checking first, with no `await` before the write
    that follows, shrinks that race to the width of the write itself."""
    existing = app.state.tasks.get(wid)
    return existing is not None and not existing.done()


def discard(coro) -> None:
    """Close a coroutine that will never run, and any coroutine it was handed
    as an argument. One that is never awaited raises "coroutine was never
    awaited" at garbage-collection time and leaks whatever it closed over;
    closing an unstarted `guard(...)` does not reach the `executor.run(...)`
    it wraps, so that one is closed too."""
    for arg in coro.cr_frame.f_locals.values() if coro.cr_frame else ():
        if asyncio.iscoroutine(arg):
            discard(arg)
    coro.close()


async def answer_through_cancels(task: asyncio.Task):
    """`task`'s result, waited for however often the caller is cancelled
    meanwhile: a request's middleware cancels it again every loop turn until it
    exits, and a claim already on its way commits regardless, so only its
    answer says who owns the item. None when it failed."""
    while not task.done():
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait([task])
    return None if task.cancelled() or task.exception() is not None else task.result()


def _start(app: FastAPI, wid: str, coro) -> asyncio.Task:
    """Run `coro` as `wid`'s task, in `app.state.tasks`. The caller has
    checked nothing else holds the key.

    The backstop for the claim an update holds (`when_free`): a route refuses
    before it writes, a poller does not start, and a start that was already
    past both when the claim landed stops here."""
    if when_free.claimed():
        discard(coro)
        raise when_free.Claimed(when_free.MESSAGE)
    # Every walk starts here, and a walk is what makes the worktree (later, in
    # its own task): count it now, so the start after this one sees it.
    storage.charge(app, wid)
    task = asyncio.ensure_future(coro)
    app.state.tasks[wid] = task

    def _done(t, wid=wid):
        # Preemption paths (approve/reject/retry) SIGTERM the old task and
        # immediately spawn a new one under the same wid before the old
        # task's callback fires. Popping unconditionally would let the old
        # task's callback evict the new, still-live task -- dropping the
        # tick loop's only concurrency guard and orphaning the new run.
        # Only pop the slot if it still holds *this* task.
        if app.state.tasks.get(wid) is t:
            app.state.tasks.pop(wid, None)

    task.add_done_callback(_done)
    return task


def spawn(app: FastAPI, wid: str, coro) -> asyncio.Task:
    if task_is_live(app, wid):
        discard(coro)
        raise AlreadyRunning(wid)
    return _start(app, wid, coro)


async def run_stoppable(app: FastAPI, wid: str, coro, *, stopped: str):
    """Await `coro` as `wid`'s own task, so what stops a walk stops it: pause,
    cancel and a server's shutdown all go through `app.state.tasks`. Work a
    route runs inline, in its request, is out of their reach.

    A stop that lands comes back as a 409 saying `stopped`, never as the
    `CancelledError` a route has no answer for; a cancel of the route's own
    request still propagates. The task's own errors propagate as they are."""
    if task_is_live(app, wid):
        discard(coro)
        raise HTTPException(409, "a walk is already running for this work item")
    task = _start(app, wid, coro)
    try:
        return await task
    except asyncio.CancelledError:
        if asyncio.current_task().cancelling():
            raise
        raise HTTPException(409, stopped) from None


async def cancel(app: FastAPI, wid: str, timeout: float | None = None) -> None:
    """Cancel `wid`'s live walk task, if any, and wait for it to actually
    finish before returning.

    A bare `.cancel()` only *schedules* a `CancelledError` at the task's next
    await point -- `task.done()` stays False until the event loop resumes it.
    `skip` cancels the current walk and spawns its replacement in the same
    request, with no `await` in between; without waiting here, `spawn`'s
    `AlreadyRunning` check would see the old task as still live and refuse the
    new one every time. Awaiting the task makes cancellation synchronous from
    the caller's point of view: by the time this returns, `spawn`'s own
    done-callback has already popped `app.state.tasks[wid]`.

    `deps.guard` re-raises `CancelledError` and swallows every other
    exception itself, so `CancelledError` is the only thing `await task` can
    raise here.

    `timeout`, when given, bounds the wait (Kraft-c5ui): a task parked in
    `asyncio.to_thread` (a git/forge call) does not see the cancellation
    until that call returns, so an unbounded wait here can block the whole
    request for as long as that call takes. Past the deadline this returns
    anyway, with the task still cancelling in the background -- its own
    done-callback still pops `app.state.tasks[wid]` whenever it actually
    exits. Only safe for a caller with nothing that depends on the task
    being gone by the time this returns: `skip` still needs the unbounded
    wait, because it spawns a replacement off exactly that assumption.
    `asyncio.shield` keeps the timeout from cancelling anything itself --
    the task already got its `.cancel()` above and is left to finish that on
    its own.
    """
    task = app.state.tasks.get(wid)
    if task is None or task.done():
        return
    task.cancel()
    try:
        if timeout is None:
            await task
        else:
            await asyncio.wait_for(asyncio.shield(task), timeout=timeout)
    except asyncio.CancelledError:
        # The walk's own, unless this caller was cancelled as well
        # (Kraft-1zhnj): a `Task.cancel()` on a caller waiting here reaches
        # the walk instead and comes back looking the same, and swallowing it
        # leaves a shutdown waiting on a task that never ends.
        if asyncio.current_task().cancelling():
            raise
    except TimeoutError:
        logger.warning(
            "cancel: task for %s did not unwind within %.1fs; proceeding anyway", wid, timeout
        )


def skip_lock(app: FastAPI, wid: str) -> asyncio.Lock:
    """A per-`wid` lock serializing `/skip` end to end.

    `/skip` can start from `paused`/`needs_human`, where there is no live task
    yet for `spawn`'s own check to catch, and `claim_for_run`'s `to_status`
    (`"active"`) is also one of `/skip`'s own `from_statuses` -- so two
    concurrent skips both win that claim too and both write `skip_node`
    before either reaches `spawn`. The caller checks `.locked()` before
    entering, refusing a second caller outright rather than queuing it behind
    the first -- a queued second caller would wake up to a state the first
    already advanced, and would then skip the *next* node too instead of
    getting the 409 two callers racing the same node are supposed to get.
    """
    locks = getattr(app.state, "_skip_locks", None)
    if locks is None:
        locks = {}
        app.state._skip_locks = locks
    return locks.setdefault(wid, asyncio.Lock())


def _work_item_row(st, wid):
    row = st.db.read(
        lambda c: c.execute("SELECT * FROM work_items WHERE id = ?", (wid,)).fetchone()
    )
    if row is None:
        raise HTTPException(404, "unknown work item")
    return row


def work_item_answer(st, wid) -> dict:
    """The item as an action or gate route hands it back: its row as it is
    now, in the detail's shape for the override columns
    (`store.work_item_payload`)."""
    return store.work_item_payload(_work_item_row(st, wid))


def worktree_missing(row) -> HTTPException:
    """The 404 for an item whose worktree directory is not on disk. An item
    that never ran (no `current_node_id`) has not made one yet; one that did
    lost it -- reclaimed, or deleted by hand -- and "yet" would mislead."""
    if row["current_node_id"] is None:
        return HTTPException(404, "this work item has not started, so it has no worktree yet")
    return HTTPException(404, "this work item's worktree was removed from disk")


def _live_work_item_row(st, wid):
    """`_work_item_row` for a door onto the item's chain: an ended item
    answers 409 naming its status, because nothing runs its chain again
    (Kraft-dncfg)."""
    row = _work_item_row(st, wid)
    if row["status"] in ENDED:
        raise HTTPException(409, f"work item is {row['status']}; its chain does not run again")
    return row


#: The headers that say who is asking (`routes.gates._decided_by`,
#: `forbid_self_action`). Saved with a queued start request so the start reads
#: the same caller. No credential is among them.
CALLER_HEADERS = ("x-kraft-session-id", "x-kraft-client")


def caller_headers(request) -> dict[str, str]:
    return {h: v for h in CALLER_HEADERS if (v := request.headers.get(h))}


def caller_ref(request) -> tuple[str | None, str] | None:
    """The calling session as `X-Kraft-Session-Id` names it
    (`ids.parse_session_ref`): `(work item id, session id)` for a
    `<wid>/<sid>` reference, `(None, id)` for a bare id from a session started
    before per-item ids (32 characters, and no other length), None with no
    header. A value that is neither is a 400: it is never split some other
    way, or matched by a prefix, to find a session."""
    value = request.headers.get("x-kraft-session-id")
    if not value:
        return None
    try:
        return ids.parse_session_ref(value)
    except ValueError:
        raise HTTPException(
            400,
            f"X-Kraft-Session-Id {value!r} is neither <work item id>/<session id> nor a "
            f"{ids.LEGACY_LENGTH}-character session id from before per-item ids",
        ) from None


def caller_sessions(st, request) -> list:
    """The calling session's rows (`work_item_id`, `id`, `node_id`,
    `hook_point`): the one session a `<wid>/<sid>` reference names, matched
    whole on both; for a bare id, every session with that id. A bare id is
    only ever one minted before per-item ids (`ids.parse_session_ref` refuses
    a bare one of any other length), so that is one, but a caller decides as
    if it could be several: the self-action guard refuses if any of them is
    the target's, and a thread reply takes none."""
    ref = caller_ref(request)
    if ref is None:
        return []
    wid, sid = ref
    cols = "SELECT work_item_id, id, node_id, hook_point FROM worker_sessions"
    if wid is None:
        sql, args = f"{cols} WHERE id = ?", (sid,)
    else:
        sql, args = f"{cols} WHERE work_item_id = ? AND id = ?", (wid, sid)
    return st.db.read(lambda c: c.execute(sql, args).fetchall())


def forbid_self_action(st, request, wid: str, *, escalation_may: bool = True) -> None:
    """403 when the caller names a worker session of `wid` itself: design §6
    rule 2, a worker does not approve, reject, pause, resume, skip, abandon,
    retry, complete, cancel or escalate its own item, nor revise its
    attachments, agent or node overrides, policy or chain draft. Review comments and
    submit-review need no call here: `routes.review._refuse_agents` refuses
    any session header there outright.

    The server-side twin of `client.context._forbid_self_action`, for a
    client other than `kraft` or the MCP server that honestly sends
    `X-Kraft-Session-Id`. Consistency, not a security boundary: a caller
    that leaves the header off passes, and an unsandboxed worker can.

    An escalation turn is no worker (`identify_as_worker=False`), so it may:
    the client lets its `kraft item retry` through (it has no
    `KRAFT_WORK_ITEM_ID`), and so does this -- except where `escalation_may`
    is False, approve and reject (Kraft-9efnk.16): a gate is a human's call,
    and the escalation agent is not the human. The client cannot refuse
    those itself, as nothing in an escalation's environment names its item,
    so this is the only refusal. A sandboxed session reaches
    only `/retry` of these, through its channel (`worker.callback.ROUTES`),
    which sets this header on every call: this is what refuses a sandboxed
    worker's retry of its own item while its escalation's self-retry passes,
    since the channel does not tell the two apart (Kraft-9efnk.14).
    """
    family = st.db.read(lambda c: store.family_ids(c, wid))
    for session in caller_sessions(st, request):
        if session["work_item_id"] in family and (
            not escalation_may or session["hook_point"] != executor.ESCALATION_HOOK
        ):
            raise HTTPException(
                403,
                f"a worker session cannot act on its own work item ({wid}). "
                "Gates are where a human decides; report what you found instead.",
            )


async def refuse_if_taken_over(st, wid: str) -> None:
    """409 while a person has the item's agent session open (`kraft item
    takeover`): two drivers in one worktree. Every door that acts on a stopped
    item calls it, `pause` aside. A lock whose CLI is gone is released here, so
    a killed terminal never wedges the item."""
    from kraft import takeover

    if st.db.read(lambda c: store.takeover_lock(c, wid)) is None:
        return  # nearly always: nothing below is read for an item nobody has taken
    lock = await takeover.held(st.db, st.run_dirs, wid)
    if lock is not None:
        raise HTTPException(
            409,
            f"a person has this item's session open (since {takeover.since(lock)}); "
            f"exit it first, or `kraft item takeover {wid} --release`",
        )


#: How long a door waits for a stopped session a restart adopted to finish exiting.
STOPPED_EXIT_S = 15.0


def adopted_tasks(st, wid: str, *, exited: bool = False) -> list[asyncio.Task]:
    """The undone tasks of `wid`'s sessions a restart adopted, each keyed by its
    session (`ids.qualified`), never by `wid`: so `task_is_live` misses them.
    `exited`: only those whose row is no longer live, still finishing."""
    rows = st.db.read(
        lambda c: c.execute(
            "SELECT id, status FROM worker_sessions WHERE work_item_id = ?", (wid,)
        ).fetchall()
    )
    return [
        task
        for r in rows
        if not (exited and r["status"] in LIVE)
        and (task := st.tasks.get(ids.qualified(wid, r["id"]))) is not None
        and not task.done()
    ]


def leaving(st, wid: str) -> list[asyncio.Task]:
    """The tasks of `wid`'s sessions a restart adopted and something has since stopped, still
    closing their sandbox, syncing refs and sweeping the worktree: the one answer to "is a stopped
    session still leaving?" that every door which starts work in the worktree or removes it asks."""
    return adopted_tasks(st, wid, exited=True)


async def hold(tasks: list[asyncio.Task], coro):
    """`coro` once `tasks` have finished: a walk held, in the item's slot, until the sessions it
    must not overlap have left the worktree. A task's own error is raised (the guard stops the item
    for it) and a cancel while waiting (a pause, a restart) closes `coro` unrun: the start it
    carries is already durable (`store.skip_node` moves the cursor), so nothing is lost."""
    try:
        done, _ = await asyncio.wait(tasks)
        for t in done:
            if not t.cancelled() and (exc := t.exception()) is not None:
                raise exc
    except BaseException:
        discard(coro)
        raise
    return await coro


async def refuse_while_a_stopped_session_exits(st, wid: str) -> None:
    """Wait for every session of `wid` that a restart adopted and something
    has since stopped (its row no longer live) to finish exiting, before a
    door starts work in the worktree. An adopted session runs as its own task
    (`ids.qualified`, never `wid`), and once its process ends that task still
    closes its sandbox, syncs its refs and sweeps the worktree. 409 when one
    is still at it after `STOPPED_EXIT_S`: the door starts nothing (a stop it
    already made stands), and sending it again waits again. An escalation's
    is waited on too: the self-retry it may hand on runs as the item's own
    task (`startup._spawn_escalation_retry`), never in the adopted one."""
    exiting = leaving(st, wid)
    if exiting and (await asyncio.wait(exiting, timeout=STOPPED_EXIT_S))[1]:
        raise HTTPException(
            409, "a session Kraft stopped is still finishing in this item's worktree; try again"
        )


async def end_adopted(st, wid: str) -> None:
    """Stop `wid`'s sessions a restart adopted, then wait up to `CANCEL_TIMEOUT` for their tasks and
    in-flight thread work, for a door about to remove the worktree and the item's folder those
    tasks write to (abandon, archive). A session whose process still runs (whatever its row says)
    gets its group killed first, all of them together, as `_adopt` would after its loop: a
    cancelled watcher drops that kill. The tasks are then given the same bound to finish on their
    own (their exit, ref sync and sweep, whose git threads a cancel cannot stop); any still running
    is cancelled (it closes its sandbox on the way out and skips its capture and sweep)."""
    from kraft.proc_identity import kill_group
    from kraft.worker import reattach

    rows = st.db.read(
        lambda c: c.execute(
            "SELECT id, pid, pid_start_time, runner FROM worker_sessions WHERE work_item_id = ?",
            (wid,),
        ).fetchall()
    )
    tasks = []
    pids = []
    for r in rows:
        task = st.tasks.get(ids.qualified(wid, r["id"]))
        if task is None or task.done():
            continue
        tasks.append(task)
        # Whatever the row says: pause marks it `paused` and SIGINTs the process, and `_adopt`'s
        # loop only kills the group a tick later. Cancelled inside that window the loop unwinds
        # and nothing kills a process that ignored the SIGINT. `launched_group` checks identity
        # and group leadership, so a pid that is not ours, or gone, is skipped.
        if (
            not r["runner"]
            and r["pid"] is not None
            and reattach.launched_group(r["pid"], r["pid_start_time"])
        ):
            pids.append(r["pid"])
    # Together, as `reattach.reap_stopped` does: N sessions cost one grace, not N.
    await asyncio.gather(
        *(
            kill_group(pid, reattach._KILL_GRACE_S, reap=lambda pid=pid: reattach._reap(pid))
            for pid in pids
        )
    )
    # Let the tasks finish on their own first: their leaving work (ref sync, straggler sweep) runs
    # git in `asyncio.to_thread` that nothing registers, and cancelling a task mid-await returns
    # at once while that thread keeps writing. A sweep into a worktree about to go is wasted
    # work; a git thread still running when it is removed is harm.
    if tasks:
        await asyncio.wait(tasks, timeout=CANCEL_TIMEOUT)
    for task in tasks:
        task.cancel()
    pending = [*(t for t in tasks if not t.done()), *reattach.threads_in_flight(wid)]
    if pending:
        await asyncio.wait(pending, timeout=CANCEL_TIMEOUT)


def _begin_reload(st) -> bool:
    """On the loop, before the read: say why addons.yaml and addons.lock do
    not read, and record what is about to be loaded (recorded first, so a file
    edited during the read stays pending). Returns whether the add-on files
    were refused: the add-ons already running stay, and the two files stay
    pending with the reason."""
    from kraft import apply

    st.addons_problem = addons_load.config_problem(st.templates_dir)
    refused = st.addons_problem is not None and st.library is not None
    apply.record_library(st, addon_files=not refused)
    st.reload_generation = getattr(st, "reload_generation", 0) + 1
    return refused


def _read_library(st, refused: bool) -> tuple[TemplateLibrary | None, list[str]]:
    """The heavy half: re-hash every stored file and parse the library. Writes
    nothing on `st`, so it may run in a worker thread."""
    addons = st.library.addons if refused else installed_addons(st, verify=True)
    return load_library(st.templates_dir, st.skills_dir, addons)


def _publish_library(st, library: TemplateLibrary | None, invalid: list[str]) -> None:
    st.library, st.invalid_library = library, invalid
    lint_loaded(st)


def _reload_templates(st) -> None:
    _publish_library(st, *_read_library(st, _begin_reload(st)))


async def reload_templates(st) -> None:
    """`_reload_templates` with its read in a worker thread, for a caller that
    is async anyway: re-hashing every stored file would hold the loop."""
    refused = _begin_reload(st)
    generation = st.reload_generation
    library, invalid = await _in_thread(st, _read_library, st, refused)
    if st.reload_generation != generation:
        # A reload that began during the read has published what is on disk now.
        return
    _publish_library(st, library, invalid)


def read_policy(templates_dir: Path) -> tuple[Policy, InstancePolicy]:
    """`policy.yaml`'s legacy loop-cap `Policy` and V1 instance policy, out of
    one parse (Ruling 37). Raises `PolicyError`."""
    path = templates_dir / "policy.yaml"
    parsed = PolicyInput.from_yaml(path)
    return Policy.from_input(parsed, source=path), parsed.instance_policy()


def apply_policy(st, policy: Policy, instance: InstancePolicy) -> None:
    """Make `policy` the running one: what a Policy save and reload do once
    the file validated."""
    st.policy, st.instance_policy, st.invalid_policy = policy, instance, []
    forge_git.CLI_TIMEOUT_S = policy.forge_cli_timeout_s
    _subprocess.IDLE_MINUTES = policy.agent_idle_minutes
    forge_mr.ATTRIBUTION = policy.mr_attribution
    archive.wake(st)


def reload_policy(st) -> str | None:
    """Reread `policy.yaml` into the running server (Kraft-m86uq). A file that
    does not validate is refused and the running policy kept; the reason is
    returned, not raised."""
    from kraft import apply

    digest = apply._digest(st.templates_dir / "policy.yaml")
    try:
        apply_policy(st, *read_policy(st.templates_dir))
    except PolicyError as exc:
        return str(exc)
    apply.set_loaded(st, "policy.yaml", digest)
    return None


def lint_loaded(st) -> None:
    """Record, per chain id, why each chain of the loaded library does not
    resolve (Kraft-n1zp9). The same `lint` pass `admin templates lint` runs,
    once per load -- and again when `policy.yaml` changes, because a chain past
    a `maxima:` ceiling is one of its issues."""
    issues = st.library.lint(getattr(st, "instance_policy", None)) if st.library else []
    st.invalid_chains = {issue.chain: issue.message for issue in issues}
    refresh_drift(st)


def refresh_drift(st, *, recompute: bool = True) -> None:
    """Recompute the kraft-default drift and tell the webhook once per new state.
    Runs on the event loop: cheap, a metadata lookup and a memoized extract.

    `recompute=False` tells the webhook about the lines `st` already holds, if it holds any:
    for startup, which loads the library (and works the lines out) before the notifier exists,
    and would otherwise scan every add-on again moments later only to send."""
    if not recompute and (held := getattr(st, "kraft_default", None)):
        lines = held["lines"]
    else:
        try:
            lines = drift.lines(st.templates_dir, st.run_dirs.addons)
        except Exception as exc:  # noqa: BLE001 -- drift never breaks a load or startup
            lines = [f"cannot check kraft-default: {exc}"]
    signature = drift.signature(lines)
    st.kraft_default = {"lines": lines, "signature": signature}
    addons = st.run_dirs.addons
    if signature is None:
        drift.mark_notified(addons, None)
        st.kraft_default_sent = None
    elif signature not in (getattr(st, "kraft_default_sent", None), drift.notified(addons)):
        # Only a scheduled notice counts as sent: at startup the library loads before
        # the notifier exists, and a no-loop caller cannot send. Set before the task
        # runs, so two overlapping reloads send once.
        if notifier := getattr(st, "notifier", None):
            text = (
                f"Kraft's own chains need attention: {len(lines)} item(s). Run kraft admin doctor."
            )
            if notifier.send_notice(
                "kraft_default_drift",
                text,
                # A retry can land after a reload moved or cleared the state.
                on_sent=lambda: (
                    drift.mark_notified(addons, signature)
                    if (st.kraft_default or {}).get("signature") == signature
                    else None
                ),
            ):
                st.kraft_default_sent = signature


def invalid_templates(st) -> dict[str, str]:
    """What `/health` and reload report under `invalid_templates`: the library
    that did not load, keyed by its file, and each chain that does not resolve,
    keyed `chain <id>`. One reader, so the two answers cannot differ."""
    invalid = {LIBRARY_FILE: "; ".join(st.invalid_library)} if st.invalid_library else {}
    for id, message in (getattr(st, "invalid_chains", None) or {}).items():
        invalid[f"chain {id}"] = message
    # The instance is not running what its lock says: degraded, like a chain
    # that does not resolve. An add-on left out on purpose is no fault.
    for addon in st.library.addons if st.library else ():
        if addon.left_out is not None and not addon.quiet:
            key = f"repo library {addon.repo_id}" if addon.repo_id else f"add-on {addon.id}"
            invalid[key] = addon.left_out
    if why := getattr(st, "addons_problem", None):
        invalid["addons.yaml"] = why
    return invalid


def installed_addons(st, *, verify: bool = False) -> tuple[addons_load.InstalledAddon, ...]:
    """The add-ons this instance has installed, loadable or not."""
    return addons_load.installed(st.templates_dir, st.run_dirs.addons, verify=verify)


#: One `FETCH_TIMEOUT_S` (60 s, `addons/fetch.py`) plus margin: how long
#: shutdown waits for an add-on worker thread that is mid-fetch.
ADDON_SHUTDOWN_GRACE_S = 70


async def _in_thread(st, fn, *args, **kwargs):
    """`fn(*args, **kwargs)` in a worker thread, recorded in `st.addon_threads`
    and shielded: cancelling the awaiting task leaves the future in the set,
    so shutdown can wait for the thread it cannot interrupt. A fn that takes
    `cancel=` is handed `st.addon_cancel` by its caller."""
    future = asyncio.get_running_loop().run_in_executor(
        None, functools.partial(fn, *args, **kwargs)
    )
    future.kraft_label = getattr(fn, "__name__", repr(fn))
    st.addon_threads.add(future)
    future.add_done_callback(st.addon_threads.discard)
    return await asyncio.shield(future)


async def stop_addon_work(st) -> None:
    """Shutdown: stop every add-on background task, then wait for its thread.
    A thread cannot be interrupted: `addon_cancel` makes it stop between
    add-ons, and one still mid-fetch after the grace is logged and left (the
    process is going; each of its writes is atomic)."""
    st.addon_cancel.set()
    tasks = list(st.addon_tasks)
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    if st.addon_threads:
        _, alive = await asyncio.wait(set(st.addon_threads), timeout=ADDON_SHUTDOWN_GRACE_S)
        for future in alive:
            logger.warning(
                "add-on worker thread still running at shutdown, left to end: %s",
                getattr(future, "kraft_label", "?"),
            )


async def restore_addons(app) -> None:
    """Put back every locked store that is gone (a config directory copied to
    a new machine, a cleared run directory, a teammate's newer lock), then
    load what came back and collect what nothing reads. Off the event loop:
    it may fetch. One that cannot be restored stays left out, with the reason
    under `invalid_templates`."""
    from kraft import apply

    st = app.state
    # `verify`, as the library load reads: a store edited in place stays left
    # out here too, so it never counts as "loads now".
    fresh = await _in_thread(st, installed_addons, st, verify=True)
    missing = tuple(p for p in fresh if not p.quiet and not p.root.is_dir())
    loads = {p.id for p in fresh if p.left_out is None}
    if missing:
        failed = await _in_thread(
            st,
            addons_load.restore_missing,
            missing,
            st.templates_dir,
            st.run_dirs.addons,
            cancel=st.addon_cancel,
        )
        await reload_templates(st)
        apply.notify(app)
        if failed:
            logger.warning("add-on stores not restored: %s", "; ".join(failed.values()))
    elif any(
        # Left out by the running library, loading now. Not an add-on enabled
        # by hand (quiet while disabled): that edit waits for its own reload.
        p.left_out is not None and not p.quiet and p.id in loads
        for p in (st.library.addons if st.library is not None else ())
    ):
        # A launch put the store back (`dispatch.restore_pins`). Load it.
        await reload_templates(st)
        apply.notify(app)
    await collect_addon_stores(st)


async def auto_update_addons(app) -> None:
    """What the server does about add-ons once it is up, in the background so
    a start never waits on the network: restore what is missing, then take
    the updates that add-ons set to auto-update may take on their own, then
    check each accepted repo library and take what an opted-in entry may take
    on its own."""
    from kraft import apply
    from kraft.addons import repo_library
    from kraft.addons import update as addon_update

    st = app.state
    await restore_addons(app)
    outcomes = await _in_thread(
        st,
        addon_update.auto_update,
        st.templates_dir,
        st.run_dirs.addons,
        cancel=st.addon_cancel,
    )
    if any(o["outcome"] == "applied" for o in outcomes.values()):
        await reload_templates(st)
        apply.notify(app)
        await collect_addon_stores(st)
    # A repo library is applied only for an entry that opted in, and only
    # when nothing but text changed; everything else is recorded for doctor.
    checked = await _in_thread(
        st,
        repo_library.check_all,
        st.templates_dir,
        st.run_dirs.addons,
        cancel=st.addon_cancel,
    )
    if any(o["outcome"] == "applied" for o in checked.values()):
        await reload_templates(st)
        apply.notify(app)
        await collect_addon_stores(st)


def in_background(app, work) -> asyncio.Task:
    """Run `work(app)` (one of the two above) as the server's add-on task.
    Nobody awaits it, so what it raises is logged here, never dropped."""

    async def logged() -> None:
        try:
            await work(app)
        except Exception:  # noqa: BLE001 -- a background task must say why it died
            logger.exception("add-on background task failed")

    task = asyncio.ensure_future(logged())
    # A set, not a handle: a reload starts a second task while the first runs,
    # and shutdown must reach both.
    app.state.addon_tasks.add(task)
    task.add_done_callback(app.state.addon_tasks.discard)
    return task


#: Between two auto-update checks of a running server.
AUTO_UPDATE_EVERY_S = 24 * 60 * 60


async def auto_update_daily(app) -> None:
    """Check again once a day: a server run as a service may not restart for
    weeks, and the check at start would be its only one."""
    while True:
        await asyncio.sleep(AUTO_UPDATE_EVERY_S)
        await in_background(app, auto_update_addons)


async def collect_addon_stores(st) -> list[str]:
    """Delete each add-on store that none of these names: the lock, the
    library this server has loaded, or the snapshot of a work item that has
    not ended (a paused or stopped one can still be retried onto it). A
    directory collection's store is the lock's, so it stays while installed.
    Nothing is deleted while the lock cannot be read, while another add-on
    change is running, or when the store cannot be written.

    The database and the loaded library are read here, on the loop (`db.read`
    is not for another thread); the file work runs in a worker thread."""
    from kraft.addons import update as addon_update
    from kraft.addons.config import AddonsLock, RepoLibrariesLock

    ended = sorted(ENDED)
    rows = st.db.read(
        lambda c: c.execute(
            # A retried item runs on `run_chain`, and a revision adds its pins there.
            "SELECT materialized_chain, run_chain FROM work_items "
            f"WHERE status NOT IN ({', '.join('?' * len(ended))})",
            ended,
        ).fetchall()
    )
    kept = {p.root.name for p in (st.library.addons if st.library is not None else ())}
    for stored in (snapshot for row in rows for snapshot in row if snapshot):
        for pin in (json.loads(stored).get("addons") or {}).values():
            kept.add(str(pin["digest"]).removeprefix("sha256:"))

    def keep() -> set[str]:
        # Asked under the update lock: an install that just finished is in the lock.
        locked = AddonsLock.load(st.templates_dir / AddonsLock.FILE).addons.values()
        repos = RepoLibrariesLock.load(st.templates_dir / RepoLibrariesLock.FILE).repos.values()
        return {e.digest.removeprefix("sha256:") for e in (*locked, *repos)} | kept

    try:
        return await _in_thread(st, addons_load.gc, keep, st.run_dirs.addons)
    except (config_mod.ConfigError, addon_update.Busy, OSError):
        return []


def load_library(
    templates_dir: Path,
    skills_dir: Path | None = None,
    addons: tuple[addons_load.InstalledAddon, ...] = (),
) -> tuple[TemplateLibrary | None, list[str]]:
    """The V1 template library for `templates_dir`, and why it is missing.

    Degrades rather than raising, the same way `policy.yaml` does at startup: a
    library that cannot be parsed must still leave the Settings screens
    reachable, because they are how an operator fixes it. Every caller checks
    for `None`; nothing falls back to the legacy loader.
    """
    try:
        library = TemplateLibrary.from_yaml_dir(templates_dir, skills_dir=skills_dir, addons=addons)
        return library, []
    except TemplateLibraryError as exc:
        logger.warning("template library unreadable: %s", exc)
        return None, [str(exc)]


def library_or_503(st):
    """The V1 template library, or the 503 that names the file that broke it.

    One function so every door answers the same way. `TemplateLibrary.
    from_yaml_dir` raises on any single bad file, so one malformed
    `chains/*.yaml` leaves *every* chain unresolvable -- and each door that
    reports that as "unknown chain" tells the operator their chain id
    is wrong. Same posture as `invalid_policy`'s 503: name the file, refuse the
    work, leave the Settings screens reachable.
    """
    if st.library is None:
        detail = "; ".join(getattr(st, "invalid_library", None) or ["config/library.yaml"])
        raise HTTPException(503, f"template library invalid, refusing work: {detail}")
    return st.library


def chain_template_for(
    entry: RepoEntry, chain_template: str | None, library: TemplateLibrary | None = None
) -> str | None:
    """The template an item filed in `entry`'s repo runs, as the row stores it:
    the caller's own; else the repo's `default_chain`, unless that is unset or
    `default`; else `<repo id>:default` when `library` holds the repo
    library's chain of that id; else None -- the `default` template,
    un-chosen (Kraft-cd47). Every intake door asks this one function
    (Kraft-9efnk.11). A workspace item asks its root repo.

    `default` counts as unset: connecting through the API writes it into every
    entry. A repo default other than `default` is stored by name, not as None:
    every reader of the row (the board, the stage graph, analytics) reads None
    as `default`, so a None here would misreport the chain the item runs.
    """
    if chain_template is not None:
        return chain_template
    default = entry.default_chain
    if default not in (None, "default"):
        return default
    own = f"{entry.id}:default" if entry.id else None
    if own and library is not None and own in library.chain_ids:
        return own
    return None


def resolve_chain(st, chain_template: str | None):
    """The resolved V1 chain `chain_template` names, or `None`.

    `None` for `chain_template` means "no explicit template was chosen"
    (Kraft-cd47) and resolves `default`, the same way the legacy lookup did --
    the *stored* value stays `None`, which is the distinction that matters.
    Resolution failures are `None` too: a chain that does not resolve is not
    selectable, and `lint()` is where an author reads why.
    """
    if st.library is None:
        return None
    try:
        return st.library.resolve_chain(chain_template if chain_template is not None else "default")
    except TemplateLibraryError:
        logger.warning("chain %r does not resolve", chain_template, exc_info=True)
        return None


def resolve_chain_or_422(st, chain_template: str | None):
    """`resolve_chain`, as the error every intake door owes its caller. One
    function so the three doors (`POST /work-items`, `POST /triggers`, and the
    auto-intake poller's own check) cannot answer differently.

    **503 when the library itself did not load, 422 only when the chain is
    genuinely unknown.** `TemplateLibrary.from_yaml_dir` raises on any one bad
    file, so a single malformed `chains/*.yaml` leaves `st.library is None` and
    *every* chain id unresolvable -- and "unknown or invalid template" then
    tells the operator their chain id is wrong when the truth is that one file
    does not parse. Same posture and same shape as `invalid_policy`'s 503: name
    the file, refuse the work, and leave the Settings screens reachable.
    """
    library = library_or_503(st)
    name = chain_template if chain_template is not None else "default"
    try:
        return library.resolve_chain(name)
    except TemplateLibraryError as exc:
        # The resolver's own message: it names the unknown id, or the path and
        # reference that broke the chain (Kraft-n1zp9).
        for addon in library.addons:
            # Not "unknown chain": its add-on is installed and its store is on the way back.
            away = not addon.quiet and not addon.root.is_dir()
            named = re.search(rf"(?<![a-z0-9_-]){re.escape(addon.namespace)}:", f"{name} {exc}")
            if away and named:
                raise HTTPException(503, f"add-on {addon.id} is being restored; retry") from exc
        raise HTTPException(422, f"chain {name!r}: {exc}") from exc


def scoped_chain_or_422(st, entry: RepoEntry, chain_template: str | None):
    """`resolve_chain_or_422`, refused (422) when the chain reads another
    repository's repo library: one is visible only to its own repository's
    items (a workspace's root)."""
    chain = resolve_chain_or_422(st, chain_template)
    if why := addons_load.scope_problem(chain.addons, entry.id):
        raise HTTPException(422, f"chain {chain_template or 'default'!r}: {why}")
    return chain


def authored_mapping(text: str, what: str, nodes: int = ADDON_YAML_NODES) -> dict:
    """A chain or library file's text as the mapping a save checks, or the 422
    that says why it cannot be one. `nodes` bounds the YAML it may expand to:
    a one-off chain's default, `LIBRARY_SAVE_YAML_NODES` for a library save."""
    try:
        data = config_mod.bounded_yaml(text, [nodes])
    except config_mod.YamlTooLarge as exc:
        raise HTTPException(422, f"{what} YAML is too large: {exc}") from exc
    except yaml.YAMLError as exc:
        raise HTTPException(422, f"not YAML: {exc}") from exc
    except ValueError as exc:  # a scalar that looks like a date and is not one
        raise HTTPException(422, f"not YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise HTTPException(422, f"a {what} file is a mapping")
    from kraft.api import config_check

    if why := config_check.retired_message(data):
        raise HTTPException(422, why)
    return data


def _is_plain(value: object, depth: int = 64) -> bool:
    """Strings, numbers, booleans, null, lists, and mappings keyed by strings,
    nested at most `depth` deep."""
    if depth == 0:
        return False
    if isinstance(value, dict):
        return all(isinstance(k, str) and _is_plain(v, depth - 1) for k, v in value.items())
    if isinstance(value, list):
        return all(_is_plain(v, depth - 1) for v in value)
    return value is None or isinstance(value, str | int | float | bool)


@dataclass(frozen=True)
class OneOff:
    #: The one-off chain resolved: what an item filed with it materializes.
    chain: object
    #: What the work item stores (`one_off_chain`): authored, custom, provenance, skips, digest.
    record: dict


def plain_one_off_or_422(data: object) -> None:
    """422 unless `data` can be a one-off chain's authored mapping: plain values,
    answerable as JSON, at most 256 KiB. Create and the editor share it, so
    they compute one digest."""
    plain = "a one-off chain holds only plain YAML values: strings, numbers, lists and mappings"
    if not _is_plain(data):
        raise HTTPException(422, plain)
    try:
        size = len(json.dumps(data, allow_nan=False))  # .inf and .nan cannot be answered as JSON
    except ValueError as exc:
        raise HTTPException(422, plain) from exc
    if size > one_off.MAX_TEXT:
        raise HTTPException(422, "a one-off chain is at most 256 KiB")


def own_id_or_422(library, id: str) -> None:
    """422 unless `id` can be a one-off chain's: shaped like a chain id, and not
    a library chain's. The designer loads the chain by this id."""
    from kraft.drafts import store as draft_store

    if not (isinstance(id, str) and draft_store.AREAS["chains"].valid(id)):
        raise HTTPException(
            422,
            "a one-off chain's id is a lowercase letter, then lowercase letters, digits, - or _",
        )
    if id in library.chain_ids:
        raise HTTPException(
            422, f"one-off chain id {id!r} names a library chain; give it its own id"
        )


def one_off_chain_or_422(
    st, repo: str, source: str | dict, *, skips: list[str] | None = None
) -> OneOff:
    """A one-off chain checked exactly as strictly as a library chain: the same
    resolver, lint, policy maxima and add-on scope. Every refusal is a 422 with
    one sentence."""
    from kraft.api import config_check

    library = library_or_503(st)
    entry = connected_or_422(st, repo)
    if isinstance(source, str):
        if len(source) > one_off.MAX_TEXT:
            raise HTTPException(422, "a one-off chain is at most 256 KiB")
        data = authored_mapping(source, "chain")
    else:
        data = source
    plain_one_off_or_422(data)
    if isinstance(source, dict) and (why := config_check.retired_message(data)):
        raise HTTPException(422, why)
    authored, digest = one_off.prepare(data)
    id = authored["id"]
    if not isinstance(id, str):
        raise HTTPException(422, "a one-off chain's id is a string")
    own_id_or_422(library, id)
    try:
        candidate, id = library.with_chain(Path("<unsaved>") / "chains" / f"{id}.yaml", authored)
        resolved = candidate.resolve_chain(id)
        extends = authored.get("extends")
        parent = candidate.resolve_chain(extends) if isinstance(extends, str) else None
    except TemplateLibraryError as exc:
        raise HTTPException(422, f"one-off chain: {exc}") from exc
    if problems := [
        i.message for i in candidate.lint(getattr(st, "instance_policy", None)) if i.chain == id
    ]:
        raise HTTPException(422, f"one-off chain: {problems[0]}")
    if why := addons_load.scope_problem(resolved.addons, entry.id):
        raise HTTPException(422, f"one-off chain: {why}")
    custom = one_off.custom_parts(authored, parent, resolved)
    return OneOff(
        resolved,
        {
            "authored": authored,
            "custom": [p.view() for p in custom],
            "provenance": candidate.provenance(id),
            "skips": list(skips or []),
            "digest": digest,
        },
    )


def intake_chain_or_422(st, repo: str, chain_template: str | None):
    """`(stored, chain)` for an intake door: `chain_template_for`'s value, to
    store, and the chain it resolves in the repository's scope. The library is
    checked first, so a broken one answers 503 before the repo lookup can
    answer 422."""
    library_or_503(st)
    entry = connected_or_422(st, repo)
    stored = chain_template_for(entry, chain_template, st.library)
    return stored, scoped_chain_or_422(st, entry, stored)


def repos_path(st) -> Path:
    return st.templates_dir / "repos.yaml"


def _absolute(path: str) -> bool:
    """Absolute, or `~`-rooted. A string test, not a filesystem one."""
    return os.path.isabs(path) or path.startswith("~")


def _connected(repos: list[RepoEntry], path: str) -> RepoEntry | None:
    """Find a connected repo by path (`config.connected_entry`)."""
    return config_mod.connected_entry(repos, path)


def item_repo_id(st, row) -> str | None:
    """The id of the repository work item `row` was filed in (a workspace's
    root): whose repo library it reads. None when `repos.yaml` cannot be
    read or no longer holds it."""
    try:
        entry = _connected(config_mod.load_repos(repos_path(st)), row["repo"])
    except config_mod.ConfigError:
        return None
    return entry.id if entry is not None else None


def placement_or_422(st, *, runners, repo_entry, in_place: bool, members=()) -> None:
    """422 on the first thing about `runners` a machine cannot take (`kraft.remote.placement`)."""
    from kraft.remote import placement

    problems = placement.filing_problems(
        runners,
        workers=st.workers_hub.file,
        repos=[repo_entry],
        in_place=in_place,
        repo_path=repo_entry.path,
        members=members,
    )
    if problems:
        raise HTTPException(422, problems[0])


def connected_or_422(st, repo: str) -> RepoEntry:
    """`repo`'s entry, or a 422 saying how to connect it (Kraft-ta8nv).

    Both intake doors file only against a connected repo: any directory would
    make the check an existence oracle on the host's filesystem, and an item in
    an unconnected repo has no entry for dispatch to read its config from."""
    try:
        repos = config_mod.load_repos(repos_path(st))
    except config_mod.ConfigError as exc:
        raise HTTPException(422, str(exc)) from exc
    if not _absolute(repo):
        raise HTTPException(422, f"repo must be an absolute path, not {repo!r}")
    entry = _connected(repos, repo)
    if entry is None:
        raise HTTPException(
            422, f"{repo} is not a connected repo; connect it first: kraft repo connect {repo}"
        )
    return entry


async def base_branch_or_422(repo: str, branch: str | None) -> str | None:
    """`branch`, once origin is known to have it (Kraft-v9gbi) -- an item's
    work starts from it, so a branch that is not there would only fail at the
    first node, after the bead is filed. None names no branch: the
    repository's default, which needs no check."""
    if branch is None:
        return None
    path = Path(repo)
    # The model's own rules, checked here first so the refusal is one
    # sentence rather than pydantic's error list, and before any git call.
    if (problem := branch_name_problem(branch)) is not None:
        raise HTTPException(422, f"base branch {branch!r} is not a valid branch name: it {problem}")
    if not config_mod.git_read(path, "remote", "get-url", "origin", expected_failure=True):
        raise HTTPException(
            422, f"base branch {branch!r} cannot be checked: {repo} has no origin remote"
        )
    try:  # an account whose token cannot be read refuses the check, as a 422
        env = await git_auth.remote_env(path, builtins_mod.promptless_git_env(path))
    except ForgeError as exc:
        raise HTTPException(422, f"base branch {branch!r} cannot be checked: {exc}") from None
    try:
        done = await asyncio.to_thread(
            subprocess.run,
            ["git", "ls-remote", "--exit-code", "--heads", "origin", f"refs/heads/{branch}"],
            cwd=path,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
            env=env,
        )
    except subprocess.TimeoutExpired:
        raise HTTPException(
            422, f"could not reach {repo}'s origin to check base branch {branch!r}: timed out"
        ) from None
    if done.returncode == 2:
        raise HTTPException(
            422,
            f"no branch {branch!r} on origin of {repo}; push it first, or name a branch origin has",
        )
    if done.returncode != 0:
        detail = done.stderr.strip() or "failed"
        raise HTTPException(
            422, f"could not reach {repo}'s origin to check base branch {branch!r}: {detail}"
        )
    return branch


def _entry_or_none(st, repo: str) -> RepoEntry | None:
    try:
        return _connected(config_mod.load_repos(repos_path(st)), repo)
    except config_mod.ConfigError as exc:
        raise HTTPException(422, str(exc)) from exc


def in_place_or_422(st, repo: str, asked: bool | None, *, workspace: str | None) -> str | None:
    """`executor.in_place_by` for an item filed in `repo`: the setting that
    runs it in place, or None. A workspace item never runs in place."""
    by = executor.in_place_by(_entry_or_none(st, repo), asked)
    if by is not None and workspace is not None:
        raise HTTPException(422, "a workspace item cannot run in place; file it with --worktree")
    return by


def workspace_target(
    st,
    repo: str,
    *,
    workspace: str | None,
    members: list[str],
    root_pointer_policy: RootPointerPolicy | None,
    base_branch: str | None = None,
) -> WorkItemTarget | None:
    """The workspace target an intake selects, or None for a plain repository
    item. Raises a 422 for a selection that cannot assemble: an undeclared
    workspace, one rooted elsewhere, a member it does not mount. The
    pointer policy defaults to the workspace's own
    (`workspace-root-pointer-update-is-explicit`)."""
    if workspace is None:
        if members:
            raise HTTPException(422, "members are selected, but the item names no workspace")
        return None
    try:
        declared = config_mod.load_workspaces(repos_path(st))
        repos = config_mod.load_repos(repos_path(st))
    except config_mod.ConfigError as exc:
        raise HTTPException(422, str(exc)) from exc
    ws = declared.get(workspace)
    if ws is None:
        raise HTTPException(422, f"no workspace {workspace!r} is declared in repos.yaml")
    root = next(r for r in repos if r.id == ws.root)
    # A string comparison, never a filesystem lookup on the request's path:
    # the stored root is git's own `--show-toplevel`, which is what every
    # client (the intake modal, `kraft item create`) sends back.
    if root.path != os.path.normpath(os.path.expanduser(repo)):
        raise HTTPException(422, f"workspace {workspace!r} is rooted at {root.path}, not at {repo}")
    try:
        return WorkItemTarget.from_selection(
            ws, members=members, root_pointer_policy=root_pointer_policy, base_branch=base_branch
        )
    except TemplateEnvironmentError as exc:
        raise HTTPException(422, str(exc)) from exc


def _repository_layers(st, repo: str, target: WorkItemTarget | None) -> list[tuple[str, RepoEntry]]:
    """`(repository id, entry)` for every repository whose layer binds an item
    filed in `repo`: its own entry, or for a workspace target the root's and
    each selected member's. Raises `PolicyError` on an unreadable file."""
    try:
        repos = config_mod.load_repos(repos_path(st))
    except config_mod.ConfigError as exc:
        raise PolicyError(f"cannot read the repository policy layer: {exc}") from exc
    if target is None or target.kind != "workspace":
        entry = _connected(repos, repo)
        return [(entry.id or "", entry)] if entry is not None else []
    by_id = {r.id: r for r in repos if r.id}
    return [(rid, by_id[rid]) for rid in target.repositories() if rid in by_id]


def _layered(base: InstancePolicy, entry: RepoEntry) -> InstancePolicy:
    override = entry.repository_override()
    if override is None:
        return base
    try:
        return base.apply_template_override(override)
    except PolicyError as exc:
        raise PolicyError(f"repos.yaml: {entry.path}: {exc}", field=exc.field) from exc


def instance_policy(st) -> InstancePolicy:
    """The instance's V1 policy, or the empty one when none was loaded."""
    return getattr(st, "instance_policy", None) or InstancePolicy.from_input(InstancePolicyInput())


def item_policy(st, repo: str, target: WorkItemTarget | None = None) -> InstancePolicy:
    """The policy a work item filed in `repo` starts from: the instance policy
    with that repository's layer on top (`RepoEntry.repository_override`), which
    may only tighten it (`repository-policy-cannot-relax-instance-safety`).
    Every intake door materializes from this, so the layer is frozen into every
    item filed in the repository.

    A workspace `target` runs its ordinary tasks in an assembled checkout that
    holds every selected repository at once, so its layer is the meet of all
    of theirs -- each checked on its own first, so a refusal names the
    repository (Kraft-jc39p; `repository_policies` has each one alone).

    Unlike `launch`, this raises: a `repos.yaml` that cannot be read has
    restrictions nobody can see, and filing an item without them is exactly
    the relaxation the layer exists to prevent. A `PolicyError`, so each door
    answers it the way it answers a chain policy past a ceiling."""
    base = instance_policy(st)
    layers = _repository_layers(st, repo, target)
    for _rid, entry in layers:
        _layered(base, entry)
    overrides = [o for _rid, e in layers if (o := e.repository_override()) is not None]
    if not overrides:
        return base
    return base.apply_template_override(TemplatePolicyOverride.meet(overrides))


def repository_policies(st, target: WorkItemTarget | None) -> dict[str, InstancePolicy]:
    """A workspace item's starting policy per selected repository id -- the
    instance policy with that repository's own layer -- which a task fanned
    out to it runs under (Kraft-jc39p). Empty for a single-repository item,
    whose one repository's layer is already `item_policy`'s."""
    if target is None or target.kind != "workspace":
        return {}
    base = instance_policy(st)
    by_id = dict(_repository_layers(st, "", target))
    return {
        rid: _layered(base, by_id[rid]) if rid in by_id else base for rid in target.repositories()
    }


def item_policy_or_422(st, repo: str, target: WorkItemTarget | None = None) -> InstancePolicy:
    try:
        return item_policy(st, repo, target)
    except PolicyError as exc:
        raise HTTPException(422, str(exc)) from exc


def repository_steering_or_422(st, repo: str, target: WorkItemTarget | None = None) -> dict:
    try:
        return repository_steering(st, repo, target)
    except steering_mod.SteeringError as exc:
        raise HTTPException(422, str(exc)) from exc


def repository_policies_or_422(st, target: WorkItemTarget | None) -> dict[str, InstancePolicy]:
    try:
        return repository_policies(st, target)
    except PolicyError as exc:
        raise HTTPException(422, str(exc)) from exc


def _on_approve(st) -> executor.OnApprove:
    """`apply_approval` bound to this app state — the door `review_gates` calls
    so an agent's `approve` verdict has a human approval's effects."""
    from kraft.api.routes import gates

    return functools.partial(gates.apply_approval, st)


class _PoisonedRepoEntry:
    """Stand-in `repo_entry` (and `repositories`) for a `repos.yaml` that
    failed to load.

    Any read of it -- an attribute (`entry.sandbox`, `entry.env`), a key or
    a membership test on the `repositories` mapping -- raises the original
    `ConfigError` from *inside* the dispatch this entry was actually needed
    for, which is already wrapped in `guard`'s blanket `except Exception` --
    the same needs_human treatment a `SteeringError` raised deep in a
    dispatch already gets. Truthy, so `if launch.repo_entry` never skips it
    for "nothing configured" before that read runs -- a repo config a caller
    can't parse must not quietly resolve to "no sandbox, no deny_tools, no
    steering" instead."""

    def __init__(self, exc: config_mod.ConfigError) -> None:
        self._exc = exc

    def __bool__(self) -> bool:
        return True

    def __getattr__(self, _name):
        raise self._exc

    def __getitem__(self, _key):
        raise self._exc

    def __contains__(self, _key):
        raise self._exc

    def __iter__(self):
        raise self._exc


def max_slices(st) -> int:
    """`max_slices` of the live policy: how many slices a plan may declare."""
    return getattr(getattr(st, "policy", None), "max_slices", 6)


def library_steering(st) -> dict[str, str] | None:
    """The loaded library's steering profiles, name to instructions; `None`
    when no library loaded."""
    library = getattr(st, "library", None)
    if library is None:
        return None
    return {n: p.instructions for n, p in library.steering.items()}


def repository_steering(
    st, repo: str, target: WorkItemTarget | None = None
) -> dict[str, dict[str, str]]:
    """What an item filed in `repo` freezes as its repository steering
    (`MaterializedChain.repository_steering`): each repository it runs in
    that names steering in `repos.yaml`, by path, to those profiles' texts
    from the library. Raises `SteeringError` (a `ValueError`) naming a name
    the library does not define, or an unreadable `repos.yaml`, so an intake
    door refuses the item rather than filing it unsteered."""
    try:
        repos = config_mod.load_repos(repos_path(st))
    except config_mod.ConfigError as exc:
        raise steering_mod.SteeringError(str(exc)) from exc
    entries = [_connected(repos, repo)]
    if target is not None and target.kind == "workspace":
        by_id = {r.id: r for r in repos if r.id}
        entries += [by_id.get(rid) for rid in target.repositories()]
    # Each entry may name its own repo library's steering, and no other's.
    run_dirs = getattr(st, "run_dirs", None)
    ids = set(
        addons_load.connected_ids(
            st.templates_dir, addons_root=run_dirs.addons if run_dirs is not None else None
        )
    )
    for e in entries:
        for name in e.steering if e is not None else ():
            if why := addons_load.out_of_scope(name, e.id, ids):
                raise steering_mod.SteeringError(f"repos.yaml: {e.path}: steering {why}")
    profiles = library_steering(st) or {}
    return {
        e.path: steering_mod.select(e.steering, profiles, where=f"repos.yaml: {e.path}")
        for e in entries
        if e is not None and e.steering
    }


def forges_now(st) -> tuple[forges_mod.ForgesFile | None, str | None]:
    """The running accounts, and why forges.yaml did not load while there are none."""
    forges = getattr(st, "forges", None)
    return forges, getattr(st, "invalid_forges", None) if forges is None else None


def launch(st, repo: str) -> executor.LaunchContext:
    """The repo config for one agent dispatch.

    A malformed `repos.yaml` must not crash `lifespan` on reattach (locking
    an operator out of the Settings UI that would let them fix it) or 500 the
    approve/reject/resume/retry routes, so this itself never raises. But a
    repo entry can carry `sandbox:` now, so silently degrading to
    `repo_entry=None` would run that dispatch's worker unsandboxed on the
    host with nothing but a log line nobody reads -- the exact bare-metal
    fallback the sandbox design rules out. Instead the failure is carried in
    a `_PoisonedRepoEntry` that raises the instant the dispatch that actually
    needed this repo's config reads it, landing in `guard` as needs_human
    the same way a bad `sandbox:` value would if it were only caught then.

    The live library's steering profiles ride along for an item filed before
    repository steering was frozen into its snapshot
    (`steering.for_repository`); every other launch reads its snapshot's.

    `chain_revision_digest` rides along too (Kraft-rndd1): `st.library` bound
    into `revision.artifact_digest`, so a gate's own agent review can capture
    what its artifact resolves to before dispatching, the same way `GET
    .../artifact` does for a person."""
    steering = library_steering(st) or {}
    digest = functools.partial(revision.artifact_digest, library=getattr(st, "library", None))
    outputs_max_bytes = getattr(
        getattr(st, "policy", None), "outputs_max_bytes", DEFAULT_OUTPUTS_MAX_BYTES
    )
    max_slices = globals()["max_slices"](st)
    instance_budget = getattr(getattr(st, "policy", None), "budget", NO_BUDGET)
    try:
        repos = config_mod.load_repos(repos_path(st))
    except config_mod.ConfigError as exc:
        logger.warning("repo config invalid, failing dispatch that reads it: %s", exc)
        # The members' entries too: a fanned-out task must fail the same
        # way, never run with no sandbox because its entry was unreadable.
        return executor.LaunchContext(
            repo_entry=cast("RepoEntry", _PoisonedRepoEntry(exc)),
            skills_dir=st.skills_dir,
            repositories=cast("dict[str, RepoEntry]", _PoisonedRepoEntry(exc)),
            library_steering=steering,
            chain_revision_digest=digest,
            forges=functools.partial(forges_now, st),
            outputs_max_bytes=outputs_max_bytes,
            max_slices=max_slices,
            slice_room=functools.partial(storage.room_for, st),
            budget=instance_budget,
        )
    entry = _connected(repos, repo)
    repo_id = entry.id if entry is not None else None
    return executor.LaunchContext(
        repo_entry=entry,
        skills_dir=st.skills_dir,
        repositories={r.id: r for r in repos if r.id},
        library_steering=steering,
        chain_revision_digest=functools.partial(digest, repo_id=repo_id),
        rebase_conflict_handler=functools.partial(
            revision.rebase_conflict_handler, getattr(st, "library", None)
        ),
        item_repo_id=repo_id,
        forges=functools.partial(forges_now, st),
        outputs_max_bytes=outputs_max_bytes,
        max_slices=max_slices,
        slice_room=functools.partial(storage.room_for, st),
        budget=instance_budget,
    )
