"""Everything that only reads: the board, one item, its documents, its
streams, cross-repo search."""

from __future__ import annotations

import json
import os
import ssl
from collections.abc import AsyncIterator
from pathlib import Path

import httpx

from kraft import auth, ids, logs
from kraft.client import context, transport
from kraft.paths import RunDirs, default_run_dir
from kraft.vocab import DisplayStatus, ThreadState, WorkItemStatus

_STORED = frozenset(s.value for s in WorkItemStatus)

#: What a status filter takes: every stored status, then the words only the
#: displayed status has. Not `archived`: the board leaves archived items off.
STATUS_FILTERS = (
    *(s.value for s in WorkItemStatus),
    *(d.value for d in DisplayStatus if d.value not in _STORED and d is not DisplayStatus.ARCHIVED),
)


async def board_rows(*, include_abandoned: bool = False) -> tuple[list[dict], int]:
    """The board's rows as the server sends them, and the event cursor they
    reflect: what the web board and the console draw from (`display_status`,
    `actions`, `stop`, `updated_at`), where `board()` trims for the CLI and
    MCP."""
    # As a param, not in the path: `_get` always hands httpx a `params` dict,
    # and httpx replaces a query written into the URL with it.
    payload = await transport._get(
        "/work-items", include_abandoned="true" if include_abandoned else None
    )
    return payload["items"], payload["cursor"]


async def board(
    status: str | None = None, *, include_abandoned: bool = False
) -> tuple[list[dict], int]:
    """The trimmed board rows, and the event cursor they reflect.

    The cursor comes back with the rows so a live view can start its stream at
    *now*: connecting at seq 0 replays every event the server ever committed,
    redrawing the board once per historical row. `GET /work-items` has always
    carried it in the envelope; `list_work_items` drops it, which is why
    `_cmd_watch` used to reach for `_get` directly (Kraft-8okl).

    A tuple rather than a `Board` dataclass, and a second function rather than a
    `with_cursor=True` flag on `list_work_items` that returns two different
    types: two fields, one caller that needs both.
    """
    # A cancelled item is stored `abandoned`, so either word needs them on the board.
    wanted = include_abandoned or status in (WorkItemStatus.ABANDONED, DisplayStatus.CANCELLED)
    rows, cursor = await board_rows(include_abandoned=wanted)
    return trim_work_items(rows, status), cursor


async def list_work_items(
    status: str | None = None, *, include_abandoned: bool = False
) -> list[dict]:
    """The board, trimmed to what a caller can act on.

    `GET /work-items` carries the full chain definition per row for the UI's
    progress rendering; forwarding that spends an agent's context on JSON it did
    not ask for.

    Abandoned items are off the board by default. Without the flag there is no
    way to see one again from the CLI, which makes `kraft item abandon` look like a
    delete. Asking for `status="abandoned"` (or `"cancelled"`) turns it on:
    that filter could match nothing otherwise.
    """
    return (await board(status, include_abandoned=include_abandoned))[0]


async def active_items() -> list[dict]:
    """The active items, trimmed as `list_work_items` trims them, each with `in_place`: what a
    server stop asks, because only an item running in place loses its session to a clean stop."""
    rows, _ = await board_rows()
    active = [r for r in rows if r["status"] == WorkItemStatus.ACTIVE]
    return [
        {**item, "in_place": bool(row.get("in_place"))}
        for item, row in zip(trim_work_items(active), active, strict=True)
    ]


async def work_item_ids() -> set[str]:
    """Every work item id the server has a row for: open, ended (cancelled
    and abandoned items included) and archived. The list route answers
    archived and unarchived items separately, so this asks for both."""
    ids: set[str] = set()
    for archived in (None, "true"):
        payload = await transport._get("/work-items", include_abandoned="true", archived=archived)
        ids |= {item["id"] for item in payload["items"]}
    return ids


def _status_matches(row: dict, status: str) -> bool:
    """A stored word matches the stored status, as it always has, so a
    rate-limited item that displays `waiting` is not `waiting`. Any other word
    matches the displayed status, which an older server does not send."""
    if status in _STORED:
        return row["status"] == status
    return row.get("display_status") == status


def trim_work_items(items: list[dict], status: str | None = None) -> list[dict]:
    """The board rows, trimmed to the fields a caller can act on.

    Split out of `list_work_items` so a caller that needs the envelope too — the
    live board wants `cursor` alongside the rows — gets identical shaping rather
    than a second definition of what a work item is.
    """
    keep = ("id", "title", "repo", "status", "current_node_id", "pending_gate")
    trimmed = []
    for item in items:
        row = {
            **{k: item[k] for k in keep},
            # `.get`: an older server sends none, and the CLI then prints `status`.
            "display_status": item.get("display_status"),
            "progress": item.get("progress"),
            "takeover": item.get("takeover"),
        }
        children = item.get("children") or []
        if status is not None and not _status_matches(item, status):
            # A slice is not a board row, so a filter finds it through its
            # parent: the parent is listed with just the children that match.
            children = [k for k in children if _status_matches(k, status)]
            if not children:
                continue
        if children:
            row |= {"slices": item["slices"], "children": children}
        trimmed.append(row)
    return trimmed


def _next_node_id(item: dict) -> str | None:
    """The node after the current one, or None at the end of the chain.

    A NULL `current_node_id` is a work item nobody has started: node zero is what
    comes next, which is the same rule `resume` follows (design §6 rule 1).
    Saying "done" there would be a lie, and this field exists so an agent can say
    where work got to (Kraft-9rs).
    """
    ids = [node["id"] for node in (item.get("chain_definition") or {}).get("nodes") or []]
    current = item.get("current_node_id")
    if current is None:
        after = 0
    elif current in ids:
        after = ids.index(current) + 1
    else:
        after = len(ids)  # a node the chain no longer has: nothing to promise
    return ids[after] if after < len(ids) else None


async def get_work_item(work_item_id: str | None = None, *, full: bool = False) -> dict:
    """One item. Defaults to the item this session is standing in.

    Trimmed so an agent's context is not spent on the chain and its sessions;
    `full` keeps the detail endpoint's whole payload, which is what
    `kraft view show --json` prints (Kraft-w17d)."""
    if work_item_id is None:
        work_item_id, _origin = await context.standing_item()
    if work_item_id is None:
        worktrees = RunDirs(Path(os.environ.get("KRAFT_RUN_DIR") or default_run_dir())).worktrees
        raise transport.ClientError(
            f"no work item: pass an id, or run from a Kraft worktree under {worktrees}",
            kind=transport.Failure.REFUSED,
        )
    item = await transport._get(f"/work-items/{transport.segment(work_item_id)}")
    if full:
        return {**item, "next_node_id": _next_node_id(item)}
    return trim_work_item(item)


def trim_work_item(item: dict) -> dict:
    """The detail endpoint's answer cut to what `get_work_item` hands an agent
    and `kraft view show` prints."""
    keep = (
        "id",
        "title",
        "description",
        "repo",
        "status",
        # the word the board shows; an older server sends none, and is skipped
        "display_status",
        "current_node_id",
        "pending_gate",
        "gate_artifact",
        "worktree_path",
        "bead_id",
        # what an attached spec/plan trimmed, and the trim itself — an agent
        # confirming a handoff landed needs to see both (Kraft-82gz).
        "attachments",
        # where the implementer is in its plan, "3 of 6 · title" (None off that node)
        "progress",
        # why it is stopped, and what the chain suggests doing about it (Kraft-s7c04.27)
        "stop_reason",
        "queued",
        "dependencies",
        "suggested_action",
        # why a person dropped or cancelled it (None off those)
        "ended_reason",
    )
    return {
        **{k: item[k] for k in keep if k in item},
        # what it has spent, each kind of token apart (Ruling 211)
        **({"usage": item["usage"]["total"]} if item.get("usage") else {}),
        # The item's own policy override (Kraft-ab1bh), only when it has one.
        # What the final review's approval or skip must name (`kraft.reviewed_head`),
        # only while that gate is the one pending.
        **({"review_head": item["review_head"]} if item.get("review_head") else {}),
        **({"policy_override": item["policy_override"]} if item.get("policy_override") else {}),
        # What a task flagged about its own work, owed to whoever decides the
        # next gate (Kraft-e6rv7). Only when there is one.
        **({"concerns": item["concerns"]} if item.get("concerns") else {}),
        "next_node_id": _next_node_id(item),
    }


async def worker_sessions(work_item_id: str | None = None) -> list[dict]:
    """The item's agent sessions, oldest first.

    Reads the untrimmed detail endpoint: `get_work_item` deliberately drops
    `worker_sessions` so an agent's context is not spent on it, which means the
    log verbs cannot reuse it.
    """
    item = await transport._get(
        f"/work-items/{transport.segment(await context.resolve_work_item(work_item_id))}"
    )
    return item.get("worker_sessions", [])


async def events(
    work_item_id: str | None = None,
    after_seq: int = 0,
    *,
    limit: int | None = None,
    before_seq: int | None = None,
) -> list[dict]:
    """The chain's own history: node transitions, gate decisions, escalations.

    This is the "why is it stopped" view, where the log is the "what is it
    saying" view. Oldest first. `before_seq` pages back instead: the last
    `limit` events before it. The server refuses `after_seq` alongside it, so
    only one of the two is sent.
    """
    target = await context.resolve_work_item(work_item_id)
    since = {"before_seq": before_seq} if before_seq is not None else {"after_seq": after_seq}
    return await transport._get(
        f"/work-items/{transport.segment(target)}/events", limit=limit, **since
    )


async def update_available(channel: str | None = None) -> dict:
    """What the About page reads: the installed version, the newest release on
    `channel` (the installed one's when None) and whether this is behind;
    `behind` is None when the feed could not be read."""
    body = await transport._get("/update", channel=channel)
    if not isinstance(body, dict):
        raise transport.ClientError(
            "kraft 200: the answer was not a JSON object", kind=transport.Failure.BAD_RESPONSE
        )
    return body


async def cancel_preview(work_item_id: str | None = None) -> dict:
    """What cancelling would do, changing nothing: what the web's cancel
    dialog shows before the person commits."""
    target = await context.resolve_work_item(work_item_id)
    return await transport._get(f"/work-items/{transport.segment(target)}/cancel-preview")


def _log_path(work_item_id: str | None, session_id: str) -> str:
    """Session `session_id` of `work_item_id`'s log route, or, with no item
    in hand, the flat route, which answers only an id one session has."""
    if work_item_id is None:
        return f"/worker-sessions/{transport.segment(session_id)}/log"
    return (
        f"/work-items/{transport.segment(work_item_id)}"
        f"/sessions/{transport.segment(session_id)}/log"
    )


async def log_backlog(
    work_item_id: str | None,
    session_id: str,
    limit: int | None = None,
    agent: str | None = None,
) -> list[dict]:
    """The lines already written to one worker session's log, oldest first.

    Here rather than in `cli.py` because this module is the only one that is
    supposed to know an API path — and because the MCP door reads a backlog the
    same way, which it could not do without copying the request.

    `limit` is `None` for everything and `0` for none; `0` cannot be spelled as
    a falsy "no limit", which is the bug the slice invites.

    The server bounds what it returns and leads with a `truncated` marker row
    when it had to. `limit` is the reader's own cut, the marker the server's:
    it stays whenever the slice reaches back to it, so the cap is never silent.

    `agent` is a sub-agent's id, or `"main"`: the filter (`logs.in_agent`) runs
    here, over the whole bounded window and before `limit`, so `-n 5` is the
    agent's last five lines and not the agent's share of the log's last five.
    """
    payload = await transport._get(_log_path(work_item_id, session_id), format="jsonl")
    lines = [line for line in payload.get("lines", []) if logs.in_agent(line, agent)]
    if limit is None:
        return lines
    rows = [line for line in lines if "truncated" not in line]
    kept = rows[-limit:] if limit > 0 else []
    if kept and len(kept) == len(rows):
        return [line for line in lines if "truncated" in line] + kept
    return kept


async def log_next_line(work_item_id: str | None, session_id: str) -> int:
    """The number the log's next line will get: a follow's cursor for "only
    what is written from now on", which no backlog line can give when none
    was printed (`-n 0`)."""
    payload = await transport._get(_log_path(work_item_id, session_id), format="jsonl")
    return payload["next_line"]


async def stream_log(
    work_item_id: str | None, session_id: str, after_line: int = 0, agent: str | None = None
) -> AsyncIterator[dict]:
    """Follow one worker session's log until the session stops.

    The server's `_tail` sends `data: {json}` frames and one terminal
    `event: end` when the session is no longer running, so the iterator ends on
    its own — a follow that outlives the agent is worse than no follow.

    `after_line` is applied here rather than sent: the follow endpoint replays
    the log's bounded tail (a `truncated` marker row, `n` -1, first when it
    had to cut) and takes no offset, so skipping is the client's
    job. Cheap, and it keeps the resume semantics in one place. `agent` filters
    each streamed row, as `log_backlog` does.

    Not an MCP tool: a tool returns a value and a generator has none. An agent
    that wants history calls `events()`.
    """
    async with transport.http() as session:
        try:
            async with session.stream(
                "GET",
                transport._api(_log_path(work_item_id, session_id)),
                params={"format": "jsonl", "follow": "true"},
                timeout=None,
            ) as response:
                if response.status_code >= 400:
                    await response.aread()
                    raise transport.status_error(response.status_code, transport._detail(response))
                async for raw in response.aiter_lines():
                    if raw.startswith("event: end"):
                        return
                    if raw.startswith("data: "):
                        payload = raw[6:].strip()
                        if payload and payload != "{}":
                            line = json.loads(payload)
                            if line.get("n", 0) >= after_line and logs.in_agent(line, agent):
                                yield line
        except httpx.ConnectError as exc:
            raise transport._unreachable() from exc
        except httpx.HTTPError as exc:
            # a follow outlives its request: a read error mid-stream is the
            # server going away, and reads as a sentence like any other failure
            raise transport.ClientError(
                f"the Kraft server at {transport.base_url()} closed the log stream",
                kind=transport.Failure.INTERRUPTED,
            ) from exc


#: Seconds an enforce-mode ask waits: under Cursor's 10 s hook timeout.
ENFORCE_TIMEOUT = 5


async def permission_request(
    tool_name: str,
    input: dict,
    tool_use_id: str | None = None,
    *,
    mode: str = "prompt",
    harness: str | None = None,
    cli_tool: str | None = None,
    fail_closed: bool = False,
    also: tuple[str, ...] = (),
) -> dict:
    """Ask Kraft whether this worker session may use `tool_name` (Kraft-oor).

    Fails closed in `prompt` mode, and returns rather than raises: the caller
    is an MCP tool the agent CLI is waiting on, and every failure has to come
    back in the CLI's own contract shape. An unreachable server is a denial --
    exactly what an unanswered ask is today, where failing open would make a
    Kraft outage a permission grant.

    In `enforce` mode a failure is reported as `unavailable` instead of
    `deny`: an enforce-mode hook (Kraft-4in7z) decides for itself whether an
    unreachable Kraft is a fail-open (no opinion) or fail-closed (deny) case
    via its own fail-closed setting, which is not this function's call to
    make. An enforce ask gives up after `ENFORCE_TIMEOUT` seconds, inside
    Cursor's 10 s hook timeout, so the hook answers rather than being killed.
    """
    failure = "unavailable" if mode == "enforce" else "deny"
    ref = os.environ.get("KRAFT_SESSION_ID")
    if not ref:
        return {"behavior": failure, "message": "not a Kraft worker session"}
    try:
        wid, sid = ids.parse_session_ref(ref)
    except ValueError as exc:
        return {"behavior": failure, "message": f"KRAFT_SESSION_ID: {exc}"}
    # `<wid>/<sid>` since per-item ids; a session launched before them has a
    # bare id, unique on its own, which the flat route still answers.
    path = (
        f"/worker-sessions/{transport.segment(sid)}/permission"
        if wid is None
        else f"/work-items/{transport.segment(wid)}/sessions/{transport.segment(sid)}/permission"
    )
    try:
        status, body = await transport._post(
            path,
            {
                "tool_name": tool_name,
                "input": input,
                "tool_use_id": tool_use_id,
                "mode": mode,
                "harness": harness,
                "cli_tool": cli_tool,
                "fail_closed": fail_closed,
                "also": list(also),
            },
            **({"timeout": ENFORCE_TIMEOUT} if mode == "enforce" else {}),
        )
    # `_send` turns every transport error into a ClientError (a ValueError), so
    # the `httpx.HTTPError` catch only meets decoding and redirect errors.
    # Both failures read as the one line a refused call reads as everywhere
    # (`transport.refusal`): `kraft: 404: unknown session`, never `kraft 404:`.
    except (ValueError, httpx.HTTPError) as exc:
        return {"behavior": failure, "message": transport.refusal(exc)}
    if status >= 400 or not isinstance(body, dict) or "behavior" not in body:
        return {
            "behavior": failure,
            "message": f"kraft: {status}: {transport.detail_of(body)}",
        }
    return body


async def stream_events(after_seq: int = 0) -> AsyncIterator[dict]:
    """The live event bus — the same stream the board's UI redraws from.

    The bearer goes in a header: the websocket handler accepts it as of the
    /ws/events auth fix, because a CLI has no session cookie to offer.
    """
    from websockets.asyncio.client import connect
    from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidStatus

    target = transport.target()
    base = transport.base_url()
    ws_base = (
        base.replace("https://", "wss://", 1)
        if base.startswith("https://")
        else base.replace("http://", "ws://", 1)
    )
    url = ws_base + transport._api(f"/ws/events?after_seq={after_seq}")
    if target is not None:
        # The session cookie only; this machine's mcp-token is never read.
        headers = transport.session_headers(target)
    else:
        run_dir = Path(os.environ.get("KRAFT_RUN_DIR") or default_run_dir())
        token = auth.read_mcp_token(run_dir)
        headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        async with connect(url, additional_headers=headers) as socket:
            async for message in socket:
                yield json.loads(message)
    except InvalidStatus as exc:
        # The server refuses a bad or missing token by closing the handshake,
        # which reaches here as 403. That is a refusal, not a server gone: the
        # console must name the token, not say there is no server.
        status = exc.response.status_code
        if target is not None and status in (401, 403):
            # A refused handshake is 403 whether the session ended or the
            # perimeter said no: one HTTP call tells them apart.
            await _confirm_session()  # raises when the session ended
            raise transport.ClientError(
                f"kraft {status}: the server refused the event stream",
                kind=transport.Failure.REFUSED,
                status=status,
            ) from exc
        if status not in (401, 403):
            raise transport._unreachable() from exc
        raise transport.ClientError(
            f"kraft {status}: the server refused this machine's token for the event stream",
            kind=transport.Failure.UNAUTHORIZED,
            status=status,
        ) from exc
    except ssl.SSLCertVerificationError as exc:
        raise (transport.tls_error(exc) or exc) from exc
    except (OSError, InvalidHandshake) as exc:
        raise transport._unreachable() from exc
    except ConnectionClosed as exc:
        # mid-stream: the server went away while we were watching, which is a
        # sentence like any other failure, not a traceback out of the event loop
        raise transport.ClientError(
            f"the Kraft server at {transport.base_url()} closed the event stream",
            kind=transport.Failure.INTERRUPTED,
        ) from exc


async def _confirm_session() -> None:
    """One HTTP call that needs a session: 401 means it ended. Called once per
    refused handshake, and `Live` re-enters the stream only after its backoff."""
    response = await transport._send("GET", "/sessions")
    if response.status_code == 401:
        raise transport.status_error(401, transport._detail(response))


async def threads(work_item_id: str | None = None, open_only: bool = False) -> list:
    """Review threads on a work item, drafts included, oldest first."""
    wid = await context.resolve_work_item(work_item_id)
    out = await transport._get(f"/work-items/{transport.segment(wid)}/threads")
    return [t for t in out if t["state"] != ThreadState.RESOLVED] if open_only else out


async def compare(
    work_item_id: str | None = None,
    from_: str = "base",
    to: str = "latest",
    nodes: str | None = None,
    ignore_whitespace: bool = False,
) -> dict:
    """Any two review targets diffed: base | attempt:N | last_review | latest."""
    wid = await context.resolve_work_item(work_item_id)
    return await transport._get(
        f"/work-items/{transport.segment(wid)}/compare",
        **{"from": from_, "to": to, "nodes": nodes, "ignore_whitespace": ignore_whitespace or None},
    )


async def diff(work_item_id: str | None = None, ignore_whitespace: bool = False) -> dict:
    """What the agent changed, against the item's `base_ref`.

    The payload is passed through untouched — `truncated` and `untracked` are
    the two fields a renderer must not drop, and passing the dict whole is how
    that is guaranteed rather than remembered.
    """
    wid = await context.resolve_work_item(work_item_id)
    return await transport._get(
        f"/work-items/{transport.segment(wid)}/diff", ignore_whitespace=ignore_whitespace or None
    )


async def artifact(work_item_id: str | None = None) -> dict:
    """The document the item's pending gate is a decision about.

    404s when there is no pending gate or the hook produced no document —
    reading a gate's artifact is only meaningful while the gate is open.
    """
    return await transport._get(
        f"/work-items/{transport.segment(await context.resolve_work_item(work_item_id))}/artifact"
    )


async def documents(work_item_id: str | None = None) -> list[dict]:
    """The specs, plans and summaries the indexer linked to this item. No
    content: that is one `document()` call per id."""
    payload = await transport._get(
        f"/work-items/{transport.segment(await context.resolve_work_item(work_item_id))}/documents"
    )
    return payload.get("documents", [])


async def attachment(kind: str, work_item_id: str | None = None) -> dict:
    """The spec or plan attached when the item was filed (`kind`), read from
    the copy Kraft stored then: before the item starts, nothing is indexed and
    there is no worktree, so this is the only way to read it."""
    wid = await context.resolve_work_item(work_item_id)
    return await transport._get(
        f"/work-items/{transport.segment(wid)}/attachments/{transport.segment(kind)}"
    )


async def document(doc_id: str) -> dict:
    return await transport._get(f"/documents/{transport.segment(doc_id)}")


async def open_document(doc_id: str, editor: str | None = None) -> dict:
    """Hand the document to an editor on the server's machine.

    Reuses the server's editor table and its 501-when-headless answer rather
    than growing a second launcher here.
    """
    return await transport._act(
        f"/documents/{transport.segment(doc_id)}/open", {"editor": editor} if editor else {}
    )


async def repos() -> list[dict]:
    """Every connected repo, as the API shapes it.

    This and `resolve_repo` are the only readers of the repo list on the client
    side, and neither parses `repos.yaml`: a local YAML read would work with the
    server down, but would drift from the API's shaping (spec D §4).
    """
    return (await transport._get("/repos")).get("repos", [])


async def silent_reviewers() -> dict:
    """Review bots that have never posted in a repository across at least `run`
    items: `{"reviewers": [{"repo", "bot", "items"}], "run": N}`."""
    return await transport._get("/repos/silent-reviewers")


async def health() -> dict:
    """The server's own view of itself: invalid config, index state, reattach.

    Raises when the server's run_dir does not match this client's -- the CLI
    resolved a live server on host:port, but it is not the instance
    KRAFT_HOME/KRAFT_RUN_DIR says it should be (Kraft-kquf: "status ok,
    documents 2" from somebody's e2e fixture on the same port). Reporting
    somebody else's index as this machine's is exactly the failure this
    guards against -- loud and naming both paths, not a quiet wrong answer.
    """
    payload = await transport._get("/health")
    if transport.is_remote():
        # A session works only on the server that issued it: a different server
        # answers 401, the mix-up this check exists for.
        return payload
    expected = str(Path(os.environ.get("KRAFT_RUN_DIR") or default_run_dir()).resolve())
    actual = payload.get("run_dir")
    if actual != expected:
        cause = (
            "probably an older kraft daemon still running on this port - restart it"
            if actual is None
            else "probably a different KRAFT_HOME/KRAFT_RUN_DIR, or something "
            "else already on this port"
        )
        raise transport.ClientError(
            f"kraft: the server at {transport.base_url()} is a different instance "
            f"(run_dir {actual!r}, expected {expected!r}) - {cause}",
            kind=transport.Failure.OTHER_INSTANCE,
        )
    return payload


async def reindex(repo: str | None = None) -> dict:
    """Rescan one repo's documents, or every repo's. Returns the change counts.

    Not through `_act`: `/index/rescan` takes `repo` as a query parameter, and
    `_post` only sends JSON bodies.
    """
    response = await transport._send(
        "POST", "/index/rescan", params={"repo": context.absolute_path(repo)} if repo else None
    )
    if response.status_code >= 400:
        raise transport.status_error(response.status_code, transport._detail(response))
    return transport._json(response)


async def search(q: str, limit: int = 20) -> dict:
    """Cross-repo search over specs, plans, and session summaries."""
    return await transport._get("/search", q=q, limit=limit)


async def lint_templates() -> dict:
    """The installed template library, linted as it is on disk: the chains that
    resolve and every issue with the rest. Reads only; nothing is reloaded."""
    return await transport._get("/templates/lint")


async def template(template_id: str) -> dict:
    """One chain template's file, as its author wrote it."""
    return await transport._get(f"/templates/chains/{transport.segment(template_id)}")


async def resolved_template(template_id: str) -> dict:
    """One saved chain with its library components expanded, before any work
    item materializes it."""
    return await transport._get(f"/templates/chains/{transport.segment(template_id)}/resolved")


async def library() -> dict:
    """The template library's components: each one's definition as written,
    the chains that use it, and the lint issues that name it."""
    return await transport._get("/templates/library")


async def library_component(component_id: str) -> dict:
    """One library component, by `tasks.implementer` or a bare unique name."""
    return await transport._get(f"/templates/library/{transport.segment(component_id)}")


async def harnesses() -> dict:
    """`harnesses.yaml`'s profiles, each with the library tasks and chains
    that select it (Kraft-archr)."""
    return await transport._get("/harnesses/profiles")


async def harness(profile_id: str) -> dict:
    """One harness profile."""
    return await transport._get(f"/harnesses/profiles/{transport.segment(profile_id)}")


async def storage_usage() -> dict:
    """What the worktrees use against the quota and limit, item by item
    (`GET /storage`). Answers from the last measurement; measures first when
    there is none."""
    return await transport._get("/storage")


async def budget_today() -> dict:
    """The instance's spend since local midnight and the daily cap
    (`GET /budget/today`): `{spent_usd, cap_usd}`, the cap None when there is none."""
    return await transport._get("/budget/today")


async def harness_status() -> list[dict]:
    """Each harness provider, with whether its CLI is on the server's PATH
    (`GET /harnesses`, `executable_found`)."""
    return await transport._get("/harnesses")


async def _forge(work_item_id: str | None, tail: str, **params):
    wid = await context.resolve_work_item(work_item_id)
    return await transport._get(f"/work-items/{transport.segment(wid)}/forge/{tail}", **params)


async def forge_mr(work_item_id: str | None = None, repo: str | None = None) -> dict:
    """The item's merge request as the forge has it: title, body, labels, state, branches."""
    return await _forge(work_item_id, "mr", repo=repo)


async def forge_pipelines(work_item_id: str | None = None, repo: str | None = None) -> list:
    """The item's pipelines (or workflow runs), newest first as the forge lists them."""
    return await _forge(work_item_id, "pipelines", repo=repo)


async def forge_jobs(
    pipeline: str, work_item_id: str | None = None, repo: str | None = None
) -> list:
    """The jobs of one of the item's pipelines."""
    return await _forge(work_item_id, f"pipelines/{transport.segment(pipeline)}/jobs", repo=repo)


async def forge_job_log(
    pipeline: str,
    job: str,
    work_item_id: str | None = None,
    lines: int = 200,
    repo: str | None = None,
) -> dict:
    """The last `lines` lines of one job's log: `{"log": str, "truncated": bool}`."""
    tail = f"pipelines/{transport.segment(pipeline)}/jobs/{transport.segment(job)}/log"
    return await _forge(work_item_id, tail, lines=lines, repo=repo)


async def forge_merged_mrs(
    work_item_id: str | None = None, limit: int = 20, repo: str | None = None
) -> list:
    """The most recently merged merge requests into the item's base branch."""
    return await _forge(work_item_id, "merged", limit=limit, repo=repo)


async def forge_labels(work_item_id: str | None = None, repo: str | None = None) -> list:
    """The labels the project defines."""
    return await _forge(work_item_id, "labels", repo=repo)
