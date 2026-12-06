"""Shared test seams for the split `test_api_*.py` files: a TestClient wired
to a hermetic env, and the polling helpers that wait on the async executor;
and `run_with_app` for the client tests, which reach the app over ASGI.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from urllib.parse import urljoin

from fastapi.testclient import TestClient

from kraft import storage, store
from support import harness
from support.harness import entry_of, fake_templates_dir, isolated_bd

_REPO_ROOT = Path(__file__).resolve().parents[2]
_FAKE_CLAUDE = _REPO_ROOT / "fixtures" / "fake-claude.sh"

#: Poll interval for the wait helpers below. Each keeps its own overall
#: timeout; only the granularity is short, since a 0.2s sleep was ~1/3 of
#: test_gates.py's wall time spent waiting on work already done (Kraft-qmhfc).
_POLL = 0.02

#: How long a test waits for a whole chain to walk on the fake agent (a few
#: seconds when healthy). Well under pyproject's 120s per-test timeout, which
#: also covers the client's lifespan and the rest of the test: a wait at the
#: ceiling can never fail with its own message, only as a killed worker.
WALK_TIMEOUT = 90


def json_body(body: object) -> dict:
    """A request body escaped to ASCII, for `client.post(url, **json_body(b))`:
    JSON can spell a lone surrogate (`\\ud800`), httpx's encoder cannot."""
    return {"content": json.dumps(body), "headers": {"content-type": "application/json"}}


class _LoopbackClient(TestClient):
    """A websocket on the same loopback Host as every HTTP call. Starlette
    joins a relative websocket URL onto ws://testserver, not onto `base_url`,
    and `/ws/events` refuses that name on a loopback bind as the HTTP routes
    do (`perimeter._refusal`)."""

    def websocket_connect(self, url, *args, **kwargs):
        return super().websocket_connect(urljoin("ws://127.0.0.1", url), *args, **kwargs)


def _client(
    tmp_path,
    monkeypatch,
    *,
    templates_dir=None,
    peer=("127.0.0.1", 54321),
    env: dict[str, str] | None = None,
    default_setup: bool = True,
    host: str | None = None,
    bd_workspace: bool = True,
):
    """A `TestClient` on `kraft.api.app` with a hermetic environment: its own
    run dir, bd workspace and templates dir under `tmp_path`, no frontend
    build. Not entered -- use `with _client(...) as client:`, or take the
    `client` fixture (tests/conftest.py), which does this for you.

    - `templates_dir`: defaults to `fake_templates_dir` on the fake agent.
    - `peer`: the client address the app sees (auth reads it).
    - `env`: extra env vars, set before the app starts (e.g. KRAFT_INDEX_REPOS).
    - `default_setup`: give a repo that was never connected a repo entry with
      `setup_command: ""` (see below). `False` for a test about repo config.
    - `host`: what the process binds (`KRAFT_HOST`). Auth follows that, not
      access.yaml, so a test about the locked-down posture sets it here.
    - `bd_workspace`: `False` leaves `KRAFT_BD_CWD` unset -- the installed
      daemon's default, where the bd workspace comes from each item's repo.
    """
    monkeypatch.setenv("KRAFT_RUN_DIR", str(tmp_path / "run"))
    if bd_workspace:
        monkeypatch.setenv("KRAFT_BD_CWD", str(isolated_bd(tmp_path)))
    else:
        monkeypatch.delenv("KRAFT_BD_CWD", raising=False)
    if host:
        monkeypatch.setenv("KRAFT_HOST", host)
    monkeypatch.setenv(
        "KRAFT_CONFIG_DIR",
        str(templates_dir or fake_templates_dir(tmp_path, str(_FAKE_CLAUDE))),
    )
    # Hermetic against a real frontend/dist appearing (3B `npm run build`);
    # a test that already pinned its own dist keeps it.
    monkeypatch.setenv(
        "KRAFT_FRONTEND_DIST", os.environ.get("KRAFT_FRONTEND_DIST") or str(tmp_path / "no-dist")
    )
    for key, value in (env or {}).items():
        monkeypatch.setenv(key, value)
    import kraft.api as api
    from kraft.api import deps

    # `setup_command` has no default (Kraft-kji8w): a repo this suite never
    # connected through `POST /repos` gets no entry at all, and dispatch would
    # stop every one of these tests at `needs_human` before they reach the
    # behavior they actually test. Most of this file is not about repo
    # config -- the handful that are (test_api_repos.py) drive `load_repos`
    # directly rather than through this fixture.
    if default_setup:
        real_connected = deps._connected

        def _connected_or_default(repos, path):
            return real_connected(repos, path) or entry_of({"path": path, "setup_command": ""})

        monkeypatch.setattr(deps, "_connected", _connected_or_default)

    # A loopback Host, as every real client sends: a loopback-bound server
    # refuses any other name (`perimeter._perimeter`, rule 2), and starlette's
    # default is "testserver".
    return _LoopbackClient(api.app, client=peer, base_url="http://127.0.0.1")


def _poll_events(client, wid, want, timeout=30, count=1):
    """Wait until `want` has been appended at least `count` times."""
    deadline = time.monotonic() + timeout
    seen = []
    while time.monotonic() < deadline:
        seen = client.get(f"/api/work-items/{wid}/events").json()
        if sum(e["type"] == want for e in seen) >= count:
            return seen
        time.sleep(_POLL)
    raise AssertionError(f"{want} x{count} not seen; got {[e['type'] for e in seen]}")


def _poll_node_started(client, wid, node_id, timeout=30, event="node_started"):
    """Like `_poll_events(..., "node_started")`, but waits for *this* node's
    own start, not just any `node_started` -- a plain type/count check can
    already be satisfied by an earlier node before the gate approval or skip
    that this call follows has actually resumed the walk, since `approve_gate`/
    `skip_node` write their own event synchronously before the continuation
    is spawned in the background (Kraft-tsfpk added one more `await` -- a
    `bd blocked` check -- ahead of every dispatch, widening that race enough
    to make it flake for real).

    `event="worker_session_started"` waits for the node's agent session
    instead: a launch does work after `node_started` (registration reads,
    a `git show`), and a pause before its session exists pauses no session."""
    deadline = time.monotonic() + timeout
    seen = []
    while time.monotonic() < deadline:
        seen = client.get(f"/api/work-items/{wid}/events").json()
        if any(e["type"] == event and e["payload"]["node_id"] == node_id for e in seen):
            return seen
        time.sleep(_POLL)
    raise AssertionError(f"{event} for {node_id!r} not seen; got {[e['type'] for e in seen]}")


def _await_gate(client, wid, gate, timeout=30):
    """Wait for the server to report `gate` as the one waiting on a person."""
    deadline = time.monotonic() + timeout
    item = {}
    while time.monotonic() < deadline:
        item = client.get(f"/api/work-items/{wid}").json()
        if item.get("pending_gate") == gate:
            return item
        time.sleep(_POLL)
    raise AssertionError(f"{gate} never became pending; item={item.get('pending_gate')!r}")


def _wait_for_status(client, wid, status, timeout=30):
    deadline = time.monotonic() + timeout
    body = {}
    while time.monotonic() < deadline:
        body = client.get(f"/api/work-items/{wid}").json()
        if body["status"] == status:
            return body
        time.sleep(_POLL)
    raise AssertionError(f"status never became {status!r}; last body={body}")


def _approve_gate(client, wid, gate, timeout=30):
    """Approve a gate, retrying past a 409.

    An `auto_escalate` node's own walk (final_review, in the shipped `default`
    template) can still be inside its own auto-review agent call when this
    gate first becomes pending -- `deps.spawn`'s `AlreadyRunning` refusal
    (Kraft-11e0) then 409s a manual approve that lands in that window. Retry
    until the in-flight review finishes and frees the task slot, rather than
    every caller re-deriving this.

    At a chain's final gate the approval names the head the item shows, read
    afresh on each attempt. The refusal for a missing head is not retried: it
    is the test's mistake, not a window.
    """
    deadline = time.monotonic() + timeout
    r = None
    while time.monotonic() < deadline:
        shown = client.get(f"/api/work-items/{wid}").json().get("review_head")
        r = client.post(f"/api/work-items/{wid}/gates/{gate}/approve", json={"head": shown})
        if r.status_code != 409 or "kraft view show" in r.text:
            return r
        time.sleep(_POLL)
    raise AssertionError(f"{gate} still 409 after {timeout}s: {r.text if r else '(no attempt)'}")


def _approve_review(client, wid, gate="chain_review", timeout=30):
    """A review's `approve` at `gate`, naming the head the final review shows (`review_head`).

    Retried past "a walk is already running": the gate turns pending a moment
    before the walk that reached it lets go of the item, as `_approve_gate` notes.
    """
    deadline = time.monotonic() + timeout
    while True:
        shown = client.get(f"/api/work-items/{wid}").json()["review_head"]
        r = client.post(
            f"/api/work-items/{wid}/gates/{gate}/review", json={"outcome": "approve", "head": shown}
        )
        if (
            r.status_code != 409
            or "walk is already running" not in r.text
            or time.monotonic() > deadline
        ):
            return r
        time.sleep(_POLL)


#: The shipped `default` chain reaches its `chain_finalized` gate only after the
#: draft merge request's automated-review wait, which has no handler until Task
#: 9. This is the shortest V1 chain that reaches one for real: the summary
#: author writes the review brief the gate is about.
_REVIEW_EARLY = """\
id: review-early
nodes:
  - id: implementation
    kind: exec
    tasks:
      - id: implement
        extends: implementer
  - id: work_item_summary
    kind: exec
    tasks:
      - id: author
        extends: write_summary
  - id: chain_review
    kind: gate
    chain_finalized: true
    artifact: review_brief
    reject_to: implementation
"""


def _review_early(tdir):
    """`review-early`: a chain that reaches a final-review gate."""
    (tdir / "chains" / "review-early.yaml").write_text(_REVIEW_EARLY)


def _started(client, body: dict) -> str:
    """POST /work-items with `autostart: true`, which is off by default; the
    new item's id."""
    r = client.post("/api/work-items", json={**body, "autostart": True})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _paused(client, repo, **body) -> str:
    """File a not-yet-started item (`autostart: False`, so no worktree, no
    base commit and no current node yet); its id. `body` adds to or
    overrides the create body (`chain_template`, `attachments`, ...)."""
    r = client.post(
        "/api/work-items", json={"title": "t", "repo": str(repo), "autostart": False, **body}
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


#: A one-off chain with custom content: a library chain plus an inline agent prompt.
CUSTOM_ONE_OFF = """\
extends: default
add:
  - after: verification
    node:
      id: k6
      kind: exec
      tasks:
        - id: run
          kind: agent
          harness: claude
          prompt: run k6
"""


#: The default chain with a `ci.pipeline` wait on pipeline 7 after merge-request feedback.
PIPELINE_ONE_OFF = """\
extends: default
add:
  - after: merge_request_feedback
    node:
      id: pipeline_watch
      kind: exec
      tasks:
        - id: wait
          kind: forge
          target: ci.pipeline
          pipeline: '7'
"""


LIBRARY_ONLY_ONE_OFF = "extends: default\nremove: [work_brief]\n"
#: The caller headers `routes.gates._decided_by` reads as an MCP session and as a worker.
MCP_HEADERS = {"X-Kraft-Client": "mcp"}
WORKER_HEADERS = {"X-Kraft-Session-Id": "other/abc123"}


def _review(client, wid) -> dict:
    """`GET /work-items/{wid}/one-off`: what a person reads before starting it."""
    r = client.get(f"/api/work-items/{wid}/one-off")
    assert r.status_code == 200, r.text
    return r.json()


def _approve(client, wid, digest=None, headers=None, **body):
    """Approve the item's one-off chain as shown (`digest` defaults to the one now shown)."""
    return client.post(
        f"/api/work-items/{wid}/one-off/approve",
        json={"digest": digest or _review(client, wid)["digest"], **body},
        headers=headers or {},
    )


def _one_off(client, repo, text, **body) -> str:
    """File a not-yet-started item with the one-off chain `text` (a chain file's
    text); its id. `body` adds to or overrides the create body."""
    return _paused(client, repo, one_off_chain=text, **body)


def _slow_at(monkeypatch, node_id, delay="5") -> None:
    """Every fake agent task of `node_id` sleeps `delay` seconds first
    (`KRAFT_FAKE_CLAUDE=slow`, the one sleep trigger: a `KRAFT_SLOW` title as
    well would sleep twice). The nodes before it run at once, so a test that
    holds an item there does not also wait out each of their delays."""
    monkeypatch.setenv("KRAFT_FAKE_CLAUDE", "slow")
    monkeypatch.setenv("KRAFT_FAKE_CLAUDE_DELAY", delay)
    monkeypatch.setenv("KRAFT_FAKE_CLAUDE_SLOW_NODE", node_id)


def _held_at(client, repo, node_id, monkeypatch, *, delay="5", **body) -> str:
    """Start an item and return its id once `node_id` has started, its agent
    tasks sleeping `delay` seconds first (`_slow_at`). Held there, the item's
    worktree exists and no gate is pending yet."""
    _slow_at(monkeypatch, node_id, delay)
    wid = _started(client, {"title": "t", "repo": str(repo), **body})
    _poll_node_started(client, wid, node_id)
    return wid


def _completed_item(client, repo, *, timeout=WALK_TIMEOUT) -> str:
    """A `quick-task` item (no gate on any node) started and walked to
    `work_item_completed`; its id. Quick-task rather than the default chain:
    a `gate_requested` left open by force-writing status past it reads to
    `gates.pending_gate` as a still-open gate."""
    wid = _started(
        client, {"title": "make it pass", "repo": str(repo), "chain_template": "quick-task"}
    )
    _poll_events(client, wid, "work_item_completed", timeout=timeout)
    return wid


def _post_default(client, repo):
    return client.post(
        "/api/work-items",
        json={
            "title": "make the failing test pass",
            "repo": str(repo),
            "chain_template": "default",
            "autostart": True,
            # The default chain's gates have a reviewer; these tests act at the gate.
            "auto_gate": False,
        },
    ).json()["id"]


def _hold_storage(client, *, used: int = 2, limit: int = 1) -> None:
    """Put the app over its worktree storage limit, as a measurement would."""
    st = client.app.state
    # The app's own poller would measure the real, tiny run folder over this.
    client.portal.call(st.storage_task.cancel)
    st.policy = dataclasses.replace(
        st.policy, storage_limit_bytes=limit, storage_quota_bytes=limit * 8 // 10
    )
    st.storage_usage = storage.Usage("2026-01-01T00:00:00+00:00", used, {}, {})


def _set_status(wid: str, status: str) -> None:
    """Force a work item's status. The states this test needs — one item wedged
    active while another waits paused — are transient under real orchestration,
    so they are written directly rather than raced for."""
    conn = sqlite3.connect(Path(os.environ["KRAFT_RUN_DIR"]) / "orchestrator.db")
    try:
        conn.execute("UPDATE work_items SET status = ? WHERE id = ?", (status, wid))
        conn.commit()
    finally:
        conn.close()


def _come_after(wid: str, deps: list[str]) -> None:
    """Make `wid` come after `deps`, written directly: dependencies are set at
    intake only, and these tests need them on an item already in some state."""
    with closing(sqlite3.connect(Path(os.environ["KRAFT_RUN_DIR"]) / "orchestrator.db")) as c, c:
        c.execute("UPDATE work_items SET depends_on = ? WHERE id = ?", (json.dumps(deps), wid))


def _blocked_after(client, repo) -> tuple[str, str]:
    """(dep, wid): `wid` started while `dep` is unfinished, so it is blocked."""
    dep = _paused(client, repo, chain_template="default")
    wid = _paused(client, repo, chain_template="default")
    _come_after(wid, [dep])
    assert client.post(f"/api/work-items/{wid}/resume", json={}).json()["status"] == "blocked"
    return dep, wid


def _item_row(wid: str) -> dict:
    """The work item's row as stored, every column."""
    with _orchestrator_db() as c:
        c.row_factory = sqlite3.Row
        return dict(c.execute("SELECT * FROM work_items WHERE id = ?", (wid,)).fetchone())


def _orchestrator_db():
    """The running client's database, opened directly: `with _orchestrator_db() as c, c:`."""
    return closing(sqlite3.connect(Path(os.environ["KRAFT_RUN_DIR"]) / "orchestrator.db"))


def _statements(client) -> int:
    """How many SQL statements one `GET /work-items` runs."""
    ran: list[str] = []

    def count(c):
        c.set_trace_callback(ran.append)
        return c.execute("SELECT 1").fetchone()

    # The reader belongs to the server's loop thread.
    client.portal.call(lambda: client.app.state.db.read(count))
    client.get("/api/work-items")
    client.portal.call(lambda: client.app.state.db.read(lambda c: c.set_trace_callback(None)))
    return len(ran)


def _queue_tick(client) -> list[str]:
    """One pass of the start queue (`kraft.start_queue.tick`); the ids it started."""
    from functools import partial

    from kraft import start_queue

    return client.portal.call(partial(start_queue.tick, client.app))


def _status_of(client, wid: str) -> str:
    return client.get(f"/api/work-items/{wid}").json()["status"]


def _force_node(wid: str, node_id: str, status: str) -> None:
    """Force a work item onto a given node and status, without walking the
    chain to get there for real (Kraft-bz9b's repro needs a task failure at
    `open_mr` specifically, which the test registry's noop binding never
    produces on its own)."""
    conn = sqlite3.connect(Path(os.environ["KRAFT_RUN_DIR"]) / "orchestrator.db")
    try:
        conn.execute(
            "UPDATE work_items SET status = ?, current_node_id = ? WHERE id = ?",
            (status, node_id, wid),
        )
        conn.commit()
    finally:
        conn.close()


def _budget_stopped_item(client, repo, breach: dict, **fields) -> str:
    """An item stopped at `implementation` by the spend cap `breach` names,
    the way `executor.stops.stop_for_budget` records one. `fields` go into
    the create body (a `policy` override, say)."""
    from kraft import store

    wid = client.post(
        "/api/work-items",
        json={
            "title": "t",
            "repo": str(repo),
            "chain_template": "quick-task",
            "autostart": False,
            **fields,
        },
    ).json()["id"]
    # `closing` closes; the inner `conn` commits (a bare `with connect()` only commits).
    db = Path(os.environ["KRAFT_RUN_DIR"]) / "orchestrator.db"
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "UPDATE work_items SET current_node_id = 'implementation' WHERE id = ?", (wid,)
        )
        store.mark_needs_human(
            conn, wid, "implementation", "budget cap reached", None, breach, kind="budget"
        )
    return wid


async def await_gate(wid: str, timeout: float = 30) -> str:
    """Wait for the server to report a gate waiting on a person for `wid`, and
    name it: `_await_gate` for a scenario running inside `run_with_app`, over
    `kraft.client` rather than a `TestClient`."""
    from kraft import client as kraft_client

    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    item: dict = {}
    while loop.time() < deadline:
        item = await kraft_client.get_work_item(wid)
        if item.get("pending_gate"):
            return item["pending_gate"]
        await asyncio.sleep(_POLL)
    raise AssertionError(f"no gate became pending; item={item.get('status')!r}")


def run_with_app(api, scenario):
    """Run the coroutine `scenario()` with `api.app`'s lifespan entered, in one
    event loop: the Database the lifespan opens is bound to the loop that
    opened it. For the `wired` fixture (`tests/conftest.py`), whose ASGI
    transport does not run the lifespan itself."""

    async def wrapper():
        async with api.app.router.lifespan_context(api.app):
            return await scenario()

    return asyncio.run(wrapper())


def _take_lock(c, wid: str, pid_of: tuple[int, float]) -> None:
    """A person's takeover lock on `wid`, held by the pid `pid_of` names."""
    store.take_takeover_lock(
        c,
        wid,
        pid=pid_of[0],
        pid_start=pid_of[1],
        session_id=f"take-{wid}",
        resumed_from=None,
        branch="b",
        tip="t",
    )


def _create_escalation_session(
    wid: str,
    session_id: str,
    node_id: str,
    *,
    pid: int | None = None,
    hook_point: str = "escalation",
    status: str = "running",
) -> None:
    """A `worker_sessions` row for `wid`, by default a live escalation turn
    (`hook_point='escalation'`, `status='running'`) -- the shape `retry`'s
    self-retry check reads, without actually dispatching an agent."""
    conn = sqlite3.connect(Path(os.environ["KRAFT_RUN_DIR"]) / "orchestrator.db")
    try:
        conn.execute(
            "INSERT INTO worker_sessions (id, work_item_id, node_id, hook_point, pid, "
            "log_path, result_path, status, created_at) VALUES (?, ?, ?, ?, ?, "
            "'x', 'x', ?, datetime('now'))",
            (session_id, wid, node_id, hook_point, pid, status),
        )
        conn.commit()
    finally:
        conn.close()


def _in_state(client, repo, state: dict, **body) -> str:
    """A default-chain item put in `state` (a `lifecycle_doors.json` row)
    directly. `body` adds to the create body (`in_place`, `title`, ...)."""
    from kraft import events, store
    from kraft.templates.models import AgentTask
    from kraft.vocab import ThreadLabel

    # A `ci.pipeline` wait is in no library chain: a one-off adds one (`pipeline`:
    # True, or the one-off's own text), approved below.
    one_off = state.get("pipeline")
    chain = (
        {"one_off_chain": one_off if isinstance(one_off, str) else PIPELINE_ONE_OFF}
        if one_off
        else {}
    )
    wid = _paused(client, repo, **(chain or {"chain_template": "default"}), **body)
    dep = _paused(client, repo, chain_template="default") if state.get("depends_on") else None
    kid = _paused(client, repo, chain_template="default") if state.get("slices") else None
    with closing(sqlite3.connect(Path(os.environ["KRAFT_RUN_DIR"]) / "orchestrator.db")) as c, c:
        c.execute(
            "UPDATE work_items SET status = ?, current_node_id = ? WHERE id = ?",
            (state["status"], state["node"], wid),
        )
        if chain:
            c.execute("UPDATE work_items SET one_off_pending = 0 WHERE id = ?", (wid,))
        if "stop" in state:
            kw = {"budget": state["budget"]} if "budget" in state else {}
            store.mark_needs_human(c, wid, state["node"], state["reason"], kind=state["stop"], **kw)
        if "gate" in state:
            events.append(c, wid, "gate_requested", {"gate": state["gate"]}, node_id=state["node"])
        if "queued_from" in state:
            c.execute(
                "UPDATE work_items SET queued_request = ? WHERE id = ?",
                (
                    json.dumps(
                        {
                            "verb": "resume",
                            "body": {},
                            "headers": {},
                            "from": state["queued_from"],
                            "stop_kind": None,
                            "at": "2026-01-01T00:00:00+00:00",
                        }
                    ),
                    wid,
                ),
            )
        if dep:
            c.execute("UPDATE work_items SET depends_on = ? WHERE id = ?", (json.dumps([dep]), wid))
            if state["depends_on"] == "abandoned":
                c.execute("UPDATE work_items SET status = 'abandoned' WHERE id = ?", (dep,))
        if state.get("slices"):
            # A parent at a forked group, with one child that has not ended.
            c.execute(
                "UPDATE work_items SET parent_id = ?, slice_generation = 1, slice_key = 1 "
                "WHERE id = ?",
                (wid, kid),
            )
            c.execute(
                "UPDATE work_items SET group_state = ?, stop_kind = COALESCE(stop_kind, ?) "
                "WHERE id = ?",
                (
                    store.GroupState(group="slices", phase="forked", generation=1).to_json(),
                    "slices" if state["status"] == "waiting" else None,
                    wid,
                ),
            )
        if state.get("must_fix"):
            store.create_thread(
                c, wid=wid, gate=state["gate"], anchor_sha="x", body="b", label=ThreadLabel.MUST_FIX
            )
        if state.get("archived"):
            c.execute("UPDATE work_items SET archived_at = datetime('now') WHERE id = ?", (wid,))
        if state.get("takeover"):
            from support.pidfile import this_pid

            _take_lock(c, wid, this_pid())
        if state.get("mr"):
            events.append(c, wid, "mr_opened", {"number": 7, "url": "u"}, node_id=state["node"])
    if state.get("worktree") and not body.get("in_place"):
        # Its worktree on its branch, as a started item has one. An in-place item
        # has none: its branch is forced below, in the checkout.
        from support.harness import git

        branch = client.get(f"/api/work-items/{wid}").json()["branch"]
        worktree = Path(os.environ["KRAFT_RUN_DIR"]) / "worktrees" / wid
        git(Path(repo), "worktree", "add", "-b", branch, str(worktree))
    if state.get("escalation"):
        _create_escalation_session(wid, f"esc-{wid}", state["node"])
        with (
            closing(sqlite3.connect(Path(os.environ["KRAFT_RUN_DIR"]) / "orchestrator.db")) as c,
            c,
        ):
            events.append(c, wid, "escalation_message", {"session_id": f"esc-{wid}"})
    if agent := state.get("agent_session") or ("paused" if state.get("paused_agent") else None):
        # A session of the node's first agent task, paused as a pause leaves it
        # (`paused_agent`) or ended as `agent_session` says.
        with closing(sqlite3.connect(Path(os.environ["KRAFT_RUN_DIR"]) / "orchestrator.db")) as c:
            c.row_factory = sqlite3.Row
            row = c.execute("SELECT * FROM work_items WHERE id = ?", (wid,)).fetchone()
        chain = store.materialized_chain_of(row).chain
        node = next(n for n in chain.nodes if n.id == state["node"])
        task = next(t for s in node.steps for t in s.tasks if isinstance(t.task, AgentTask))
        _create_escalation_session(
            wid, f"agent-{wid}", state["node"], hook_point=task.path, status=agent
        )
    if body.get("in_place") and state["node"]:
        # Started in place: its branch is there, as taking the checkout leaves it.
        from support.harness import git

        git(Path(repo), "branch", "-f", client.get(f"/api/work-items/{wid}").json()["branch"])
    return wid


async def _spawn_never_returning(app, wid):
    """Register a walk task for `wid` that never finishes: a gate under an
    agent's review, as `task_is_live` sees it. Run it on the client's loop,
    `client.portal.call(lambda: _spawn_never_returning(client.app, wid))`,
    and undo it with `_cancel_task`."""
    from kraft.api import deps

    deps.spawn(app, wid, asyncio.Event().wait())


async def _cancel_task(app, wid):
    """Cancel and drop `wid`'s registered walk task, if any, and wait for it."""
    task = app.state.tasks.pop(wid, None)
    if task is not None:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def _seed_session(client, wid, *, session_id, hook_point, node_id="verify", runner=None):
    """Write a `worker_sessions` row directly — same reasoning as `_seed_repo`:
    a judge session normally comes from `dispatch.launch_hook`, which a
    detail-payload test needs no more than it needs `ensure_worktree`."""
    db_path = Path(os.environ["KRAFT_RUN_DIR"]) / "orchestrator.db"
    conn = sqlite3.connect(db_path)
    try:
        store.create_session(
            conn,
            id=session_id,
            work_item_id=wid,
            node_id=node_id,
            hook_point=hook_point,
            log_path=f"/tmp/{session_id}.log",
            result_path=f"/tmp/{session_id}.json",
            runner=runner,
        )
        conn.commit()
    finally:
        conn.close()


def _fake_forge(monkeypatch, **fields):
    """Every backend resolves to one shared FakeForge (built with `fields`), so
    a test can read back what the route called on it."""
    from kraft.adapters import forge as forge_mod

    fake = forge_mod.FakeForge(**fields)
    monkeypatch.setattr("kraft.adapters.forge.run.backend_for", lambda *a, **k: "fake")
    monkeypatch.setattr("kraft.adapters.forge.run.resolve", lambda name: fake)
    return fake


def _on_api_account(
    client, repo, monkeypatch, wid: str, *, pinned: bool = True, forge: str = "github"
) -> None:
    """Put `wid` on a `client: api` account (`corp-gh` on GitHub, `corp-gl` on GitLab):
    pinned to its API backend, or only configured (its repo's origin on the account's
    host, the account that host's default). Any CLI forge resolution after this fails the
    test."""
    from kraft.forges import ForgeAccount, ForgesFile

    name, web = (
        ("corp-gh", "https://github.com")
        if forge == "github"
        else (
            "corp-gl",
            "https://gitlab.example",
        )
    )

    def never(name):
        raise AssertionError(f"the CLI forge {name} was resolved")

    monkeypatch.setattr("kraft.adapters.forge.run.resolve", never)
    if pinned:
        client.portal.call(
            client.app.state.db.write,
            lambda c: store.set_forge_pin(c, wid, "", name, f"{forge}-api"),
        )
    else:
        harness.git(repo, "remote", "add", "origin", f"{web}/o/r.git")
        assert (
            client.post("/api/repos", json={"path": str(repo), "enabled": False}).status_code == 201
        )
        assert client.patch(f"/api/repos?path={repo}", json={"forge": forge}).status_code == 200
    client.app.state.forges = ForgesFile(
        accounts={
            name: ForgeAccount(
                forge=forge,
                web_url=web,
                client="api",
                default_for_host=True,
                token={"from": "git-credential"},
            )
        }
    )


def assert_refusal_hides_the_override(response) -> None:
    """An agent reads its refusals; one that names how to be recorded as a person gets used."""
    assert response.status_code == 403, response.text
    text = response.text.lower()
    assert "kraft_client" not in text
    assert "override" not in text
