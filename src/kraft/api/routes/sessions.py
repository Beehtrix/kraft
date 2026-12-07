from __future__ import annotations

import asyncio
import hmac
import json
import logging
from pathlib import Path
from typing import Literal

from fastapi import HTTPException, Request, WebSocket
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel
from starlette.websockets import WebSocketDisconnect

from kraft import auth as auth_mod
from kraft import escalate, events, inplace, permission_hooks, store
from kraft import harness as harness_mod
from kraft import logs as logs_mod
from kraft.adapters import agent as _agent
from kraft.adapters import hook_install
from kraft.api import api_router, deps, perimeter
from kraft.executor import walk
from kraft.executor.dispatch import ESCALATION_HOOK, scope_policy
from kraft.grants import matching
from kraft.templates.models import AgentTask
from kraft.vocab import LIVE, SessionEvent

logger = logging.getLogger(__name__)


_SESSION_COLUMNS = "id, work_item_id, node_id, hook_point, log_path, status"

#: Where a flat route's 404 points: a session id is unique only within its item.
NESTED_ROUTE = "use /work-items/{wid}/sessions/{sid}"


def _session_row(st, wid: str, sid: str):
    """Session `sid` of work item `wid`, both matched whole. `wid` is whole
    by the time a handler runs (`api.item_ids`, which rewrites only the path
    segment after `/work-items/`, never `{sid}`)."""
    row = st.db.read(
        lambda c: c.execute(
            f"SELECT {_SESSION_COLUMNS} FROM worker_sessions WHERE work_item_id = ? AND id = ?",
            (wid, sid),
        ).fetchone()
    )
    if row is None:
        raise HTTPException(404, "unknown session")
    return row


def _flat_session_row(st, sid: str):
    """The one session whose id is `sid`, for a `/worker-sessions/{sid}/...`
    route a client built before per-item ids calls: every id minted before
    them is unique, and so are most since. An id no session or several
    sessions have is a 404 naming the nested route, never the first match."""
    rows = st.db.read(
        lambda c: c.execute(
            f"SELECT {_SESSION_COLUMNS} FROM worker_sessions WHERE id = ? LIMIT 2", (sid,)
        ).fetchall()
    )
    if len(rows) != 1:
        held = "no session has" if not rows else "more than one work item has a session with"
        raise HTTPException(404, f"{held} the id {sid!r}: {NESTED_ROUTE}")
    return rows[0]


async def _tail(st, wid: str, sid: str, path: Path, *, poll_s: float = 0.4):
    """SSE tail: every structured line, then new ones until the session ends.

    Stops one poll *after* the session stops being pending or running, so the
    lines written between the last poll and the exit are not dropped on the
    floor. That last read is `final`, so a line the agent never finished is
    sent too.

    One `logs.Tail` per stream, read in a worker thread: each poll reads only
    what was written since the last, and never on the loop that serves every
    other request (Kraft-21jy). The status check stays on the loop -- a primary
    key lookup on the reader connection, which belongs to this thread.
    """
    tail = logs_mod.Tail(path)
    running = True
    while True:
        for line in await asyncio.to_thread(tail.read, final=not running):
            yield f"data: {json.dumps(line)}\n\n"
        if not running:
            break
        # not *finished* -- a session still in 'pending' has an agent about to
        # write to this log, and a stream opened on it used to get one poll and
        # an end event
        running = _session_row(st, wid, sid)["status"] in LIVE
        await asyncio.sleep(poll_s)
    yield "event: end\ndata: {}\n\n"


# The jsonl view: design 6c.
@api_router.get("/work-items/{wid}/sessions/{sid}/log")
async def get_log(
    wid: str, sid: str, request: Request, format: str | None = None, follow: bool = False
):
    """Plain text by default (the modal's copy button); `format=text` for the
    same text without its ANSI escapes, as a browser tab shows it; `format=jsonl`
    for the filterable, followable view.

    The jsonl views are bounded (`logs.MAX_LOG_BYTES`, with a marker row when
    they had to be); plain text is the whole file, streamed from disk, which is
    what that marker points a reader at."""
    return await _log(request.app.state, _session_row(request.app.state, wid, sid), format, follow)


@api_router.get("/worker-sessions/{sid}/log")
async def get_log_flat(sid: str, request: Request, format: str | None = None, follow: bool = False):
    """`get_log` for a client built before per-item ids: a session id only one
    session has (`_flat_session_row`)."""
    return await _log(request.app.state, _flat_session_row(request.app.state, sid), format, follow)


@api_router.get("/work-items/{wid}/sessions/{sid}/subagents")
async def get_subagents(wid: str, sid: str, request: Request):
    """The Claude Code sub-agents a session's log shows, first seen first: each
    one's description, type, status, tokens, tool uses, time, last tool and the
    first 500 characters of its answer. Worked out from the last
    `logs.MAX_LOG_BYTES` of the log on each call, so a long session can lose its
    earliest sub-agents. One still running when its session ended is `cut_off`.
    Empty for a session with none, and for any harness but Claude Code."""
    row = _session_row(request.app.state, wid, sid)
    tail = logs_mod.Tail(Path(row["log_path"]))
    await asyncio.to_thread(tail.read, final=True)
    return {
        "session_id": sid,
        "status": row["status"],
        "subagents": tail.subagents(ended=row["status"] not in LIVE),
    }


@api_router.get("/work-items/{wid}/sessions/{sid}/subagents/{agent_id}")
async def get_subagent(wid: str, sid: str, agent_id: str, request: Request):
    """One sub-agent of a session, as in the list, with its whole `prompt`
    (`null` when the part of the log read does not hold it) and its whole
    `answer` (`null` until it has reported back)."""
    row = _session_row(request.app.state, wid, sid)
    tail = logs_mod.Tail(Path(row["log_path"]))
    await asyncio.to_thread(tail.read, final=True)
    found = tail.subagent(agent_id, ended=row["status"] not in LIVE)
    if found is None:
        raise HTTPException(404, "no such sub-agent in this session's log")
    return found


async def _log(st, row, format: str | None, follow: bool):
    wid, sid = row["work_item_id"], row["id"]
    path = Path(row["log_path"])
    if format == "jsonl":
        if follow:
            return StreamingResponse(
                _tail(st, wid, sid, path),
                media_type="text/event-stream",
                headers={"cache-control": "no-cache", "x-accel-buffering": "no"},
            )
        tail = logs_mod.Tail(path)
        lines = await asyncio.to_thread(tail.read, final=True)
        # `next_line`: where a follow resumes when no line was printed to
        # resume after (`kraft view logs -n 0 -f`, Kraft-tbnse).
        return {
            "session_id": sid,
            "status": row["status"],
            "lines": lines,
            "next_line": tail.next_line,
            "subagents": tail.subagents(ended=row["status"] not in LIVE),
        }
    if not path.exists():
        raise HTTPException(404, "log not found")
    if format == "text":
        return StreamingResponse(logs_mod.plain_lines(path), media_type="text/plain")
    return FileResponse(path, media_type="text/plain")


# The before-every-call hook: Kraft-4in7z.
class PermissionAsk(BaseModel):
    """What `--permission-prompt-tool` hands over: the tool the agent wants to
    use, the arguments it wants to use it with, and the CLI's own id for the
    call. A before-every-call hook asks in `enforce` mode."""

    tool_name: str
    input: dict = {}
    tool_use_id: str | None = None
    mode: Literal["prompt", "enforce"] = "prompt"
    #: Which harness's hook asked, and the tool's own name before
    #: `tool_names:` mapped it -- recorded on the event, never decided on.
    harness: str | None = None
    cli_tool: str | None = None
    #: Enforce only: the hook's session is fail-closed (its launch has an
    #: allowlist), so a policy the route cannot resolve is a logged deny, not
    #: `unresolved`.
    fail_closed: bool = False
    #: Kraft tool names this call also is (Cursor's `Write` edits too): denied
    #: if any is denied, allowed under an allowlist only if all are listed.
    also: list[str] = []


def _resolved_tools(st, row) -> tuple[tuple[str, ...] | None, tuple[str, ...], tuple[str, ...]]:
    """`(allowed_tools, deny_tools, grants)` as this session's own launch resolved
    them, or raise naming why they cannot be known.

    From the V1 task at the session's canonical path, under the policy it
    resolves at its scope (`MaterializedChain.policy_for`, Kraft-v4nrd), through
    the same `resolve_agent_task` the launch passed to `--allowedTools`/
    `--disallowed-tools` -- never the legacy registry keyed by hook name, which
    no V1 path matches (Kraft-hwrks). An allowlist of `None` is unbounded: no
    layer set one. An escalation turn is node-scoped (Kraft-l8ype): it is
    answered from the policy of the node its session sits at, as
    `escalate.dispatch` launched it. The library resolver a retry ran as a
    node's `on_conflict` is in no snapshot, so it is looked up beside it
    (`walk.fallback_resolver_task`, Kraft-fese8).
    """
    item = st.db.read(
        lambda c: c.execute(
            "SELECT * FROM work_items WHERE id = ?", (row["work_item_id"],)
        ).fetchone()
    )
    snapshot = store.materialized_chain_of(item) if item is not None else None
    if snapshot is None:
        raise LookupError("its work item has no materialized chain")
    launch = deps.launch(st, item["repo"])
    if row["hook_point"] == ESCALATION_HOOK:
        scope = next((n for n in snapshot.chain.nodes if n.id == row["node_id"]), None)
        if scope is None:
            raise LookupError(f"no node {row['node_id']!r} in its work item's chain")
        agent_task = escalate.ESCALATION_TASK
        policy = escalate.turn_policy(scope_policy(item, scope))
    else:
        scope = next(
            (t for n in snapshot.chain.nodes for t in n.tasks() if t.path == row["hook_point"]),
            None,
        ) or walk.fallback_resolver_task(snapshot, row["hook_point"], launch)
        if scope is None or not isinstance(scope.task, AgentTask):
            raise LookupError(f"{row['hook_point']} is no agent task in its work item's chain")
        agent_task = scope.task
        policy = scope_policy(item, scope)
    harnesses = _agent.item_harnesses(snapshot.chain.addons, launch.item_repo_id)
    inv = _agent.resolve_agent_task(
        agent_task,
        launch.repo_entry,
        launch.library_steering,
        skills_dir=launch.skills_dir,
        harnesses=harnesses,
        steering=snapshot.chain.steering,
        repository_steering=snapshot.repository_steering,
        addons=snapshot.chain.addons,
        # The item's own repo as recorded at intake (Kraft-jzdyp): the tool
        # lists reported here are the item's own launch's, never a fanned-out
        # member's.
        item_repo=item["repo"],
        policy=policy,
        repo_id=launch.item_repo_id,
    )
    return inv.allowed_tools, inv.deny_tools, inv.grants


# Kraft-oor; `enforce` mode is Kraft-4in7z.
@api_router.post("/work-items/{wid}/sessions/{sid}/permission")
async def permission_request(wid: str, sid: str, body: PermissionAsk, request: Request):
    """Answer a worker's permission prompt from its task's grant.

    The grant is the task's resolved policy, as its launch resolved it
    (`_resolved_tools`): a tool in `deny_tools` is denied; otherwise, when no
    layer set `allowed_tools`, every tool is allowed -- an unset
    `maxima.allowed_tools` bounds nothing -- and when one did, only what it
    lists, so an empty allowlist allows nothing. A call that is an instance of
    one of the task's named grants (`kraft.grants`) is allowed unless denied,
    whatever the allowlist. A grant that cannot be resolved at all -- the task
    or its profile gone -- is denied: not knowing is not a grant.

    `enforce` mode (a before-every-call hook) differs twice:
    unbounded is `no_opinion`, so the CLI's own classifier decides, and an
    unresolvable policy is `unresolved` -- unless the hook says its
    session is `fail_closed`, when it is a deny like prompt mode's. Neither
    `no_opinion` nor `unresolved` is a decision, so neither is logged.

    Every decision appends an event. That is the whole point -- it is the only
    way the orchestrator ever learns what a worker decided it was allowed to do.
    """
    return await _permission(request.app.state, _session_row(request.app.state, wid, sid), body)


@api_router.post("/worker-sessions/{sid}/permission")
async def permission_request_flat(sid: str, body: PermissionAsk, request: Request):
    """`permission_request` for a session whose `KRAFT_SESSION_ID` is a bare
    id, from before per-item ids: an id only one session has
    (`_flat_session_row`)."""
    return await _permission(request.app.state, _flat_session_row(request.app.state, sid), body)


async def _permission(st, row, body: PermissionAsk) -> dict:
    sid = row["id"]
    task = row["hook_point"]
    grant = None
    # The exception behind an unresolvable policy: for the log and the
    # timeline only, never the reply the worker reads.
    detail = None
    try:
        allowed, denied, grants = _resolved_tools(st, row)
    except Exception as exc:  # noqa: BLE001 -- fail closed on any resolution failure
        logger.warning("permission gate: cannot resolve %s's policy: %s", task, exc)
        if body.mode == "enforce" and not body.fail_closed:
            # A fail-open hook renders this as no opinion: not a decision,
            # so not logged.
            return {"behavior": "unresolved", "message": f"cannot resolve {task}'s policy"}
        decision, reason = "deny", f"cannot resolve {task}'s policy"
        detail = f"cannot resolve {task}'s allowed_tools: {exc}"
    else:
        names = (body.tool_name, *body.also)
        item = st.db.read(
            lambda c: c.execute(
                "SELECT * FROM work_items WHERE id = ?", (row["work_item_id"],)
            ).fetchone()
        )
        grant = matching(grants, body.tool_name, body.input, store.branch_for(item))
        worktree = inplace.item_folder(st.run_dirs, item)
        if body.harness == "cursor" and hook_install.touches_hook_file(names, body.input, worktree):
            decision, reason = "deny", hook_install.HOOK_FILE_REASON
        elif hit := next((n for n in names if n in denied), None):
            decision, reason = "deny", f"{hit} is in {task}'s deny_tools"
        elif grant is not None:
            decision, reason = "allow", f"{task} holds the {grant} grant"
        elif allowed is None:
            if body.mode == "enforce":
                return {"behavior": "no_opinion"}
            decision, reason = "allow", f"no layer of {task}'s policy sets allowed_tools"
        elif all(n in allowed for n in names):
            decision, reason = "allow", f"{'/'.join(names)} is in {task}'s allowed_tools"
        else:
            missing = next(n for n in names if n not in allowed)
            decision, reason = (
                "deny",
                f"{missing} is not in {task}'s allowed_tools ({', '.join(allowed)})",
            )
    await st.db.write(
        lambda c: events.append(
            c,
            row["work_item_id"],
            SessionEvent.PERMISSION_DECISION,
            {
                "session_id": sid,
                "node_id": row["node_id"],
                "tool": body.tool_name,
                "decision": decision,
                "reason": detail or reason,
                "harness": body.harness,
                "cli_tool": body.cli_tool,
                "grant": grant,
            },
        )
    )
    if decision == "allow":
        return {"behavior": "allow", "updatedInput": body.input}
    return {"behavior": "deny", "message": reason}


class HookCall(BaseModel):
    #: A `permission_hooks.TRANSLATORS` key.
    harness: str
    #: What the harness piped to its hook, as it was.
    stdin: str


# Sandbox part 2, P5.
@api_router.post("/work-items/{wid}/sessions/{sid}/permission-hook")
async def permission_hook(wid: str, sid: str, body: HookCall, request: Request):
    """`kraft admin permission-hook`, run by the daemon for a session whose
    hook cannot run Kraft itself: a sandboxed one, through the worker API's
    `kraft` shim. The same `permission_hooks.answer`
    the host's hook runs, asking this server's gate in-process; the reply
    is its `(body, code)` pair.

    Fail-closed is the session's, never the caller's: its task's policy
    holds an allowlist (what sets `KRAFT_PERMISSION_FAIL_CLOSED` on a host
    launch), or cannot be resolved at all -- not knowing is not a grant."""
    return await _permission_hook(
        request.app.state, _session_row(request.app.state, wid, sid), body
    )


@api_router.post("/worker-sessions/{sid}/permission-hook")
async def permission_hook_flat(sid: str, body: HookCall, request: Request):
    """`permission_hook` for a session launched before per-item ids, by an id
    only one session has (`_flat_session_row`)."""
    return await _permission_hook(
        request.app.state, _flat_session_row(request.app.state, sid), body
    )


async def _permission_hook(st, row, body: HookCall) -> dict:
    if body.harness not in permission_hooks.TRANSLATORS:
        raise HTTPException(422, f"no permission hook for harness {body.harness!r}")
    try:
        fail_closed = _resolved_tools(st, row)[0] is not None
    except Exception:  # noqa: BLE001 -- the gate logs why when it is asked
        fail_closed = True
    provider = harness_mod.load(None).valid.get(body.harness)

    async def ask(tool, input, tool_use_id, **kw) -> dict:
        asked = PermissionAsk(tool_name=tool, input=input, tool_use_id=tool_use_id, **kw)
        return await _permission(st, row, asked)

    out, code = await permission_hooks.answer(
        body.harness,
        body.stdin,
        provider.tool_names if provider is not None else {},
        fail_closed=fail_closed,
        ask=ask,
        sandboxed=True,
    )
    return {"body": out, "code": code}


@api_router.websocket("/ws/events")
async def ws_events(websocket: WebSocket, after_seq: int = 0, live: bool = False):
    # `_perimeter`'s rules, asked directly: HTTP middleware does not run for
    # websockets, so without this the live event stream is the one route that
    # answers a remote peer on a password-less server, a rebound name, or a
    # page on another site.
    if perimeter._refusal(websocket, check_origin=True) is not None:
        await websocket.close(code=1008)
        return
    # HTTP middleware does not run for websockets, so the session check has to be
    # here too — otherwise a LAN bind would leave the live event stream open.
    #
    # Both credentials, for the same reason the HTTP middleware takes both: a
    # browser has a session cookie, and a non-browser client (`kraft view watch`, an
    # agent) has the bearer token from run/. Accepting only the cookie made the
    # live stream the one endpoint a CLI could not reach.
    if perimeter._requires_auth(websocket.app, websocket):
        bearer = websocket.headers.get("authorization", "")
        expected = getattr(websocket.app.state, "mcp_token", None)
        authorised = bool(
            expected and bearer.startswith("Bearer ") and hmac.compare_digest(bearer[7:], expected)
        )
        if not authorised:
            token = websocket.cookies.get(auth_mod.COOKIE)
            authorised = bool(
                token
                and await websocket.app.state.db.write(
                    lambda c, token=token: auth_mod.touch_session(c, token)
                )
            )
        if not authorised:
            await websocket.close(code=1008)
            return
    st = websocket.app.state
    bc = st.broadcaster
    client = bc.register(live=live)
    live_start = bc.cursor
    await websocket.accept()
    # Uvicorn's graceful shutdown asks every open connection to close and then
    # waits for its handler to return; Starlette delivers that ask as a
    # `websocket.disconnect` message to `receive()`. A handler that only ever
    # sends never sees it, so one browser with the board open kept the server
    # alive indefinitely and `kraft admin stop` reported a false failure
    # (Kraft-9oab). Any completion of this future means the connection is going
    # away -- which is also how a tab closed without a close frame stops
    # leaking a Client into the broadcaster's set until a send happens to fail.
    closing = asyncio.ensure_future(websocket.receive())
    try:
        for ev in st.db.read(lambda c: events.read_after(c, after_seq)):
            if ev["seq"] <= live_start:
                await websocket.send_json(ev)
        while True:
            if closing.done() or client.dropped:
                if client.dropped:
                    await websocket.close(code=1011)
                return
            try:
                ev = await asyncio.wait_for(client.queue.get(), timeout=1.0)
            except TimeoutError:
                continue
            if ev.get("frame") != "live" and ev["seq"] <= live_start:
                continue
            await websocket.send_json(ev)
    except WebSocketDisconnect:
        pass
    finally:
        closing.cancel()
        bc.unregister(client)
