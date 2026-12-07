"""The happy path end to end, and abandon/resume/retry."""

from __future__ import annotations

import asyncio
import dataclasses
import os
import sqlite3
import subprocess
import time
from functools import partial
from pathlib import Path

import pytest
from support.api import (
    _completed_item,
    _create_escalation_session,
    _force_node,
    _paused,
    _poll_events,
    _post_default,
    _set_status,
    _status_of,
    assert_refusal_hides_the_override,
)

from kraft.adapters.forge import ForgeError


def test_happy_path_via_api(client, repo, monkeypatch):
    monkeypatch.setenv("KRAFT_FAKE_CLAUDE", "fix")
    wid = client.post(
        "/api/work-items",
        json={
            "autostart": True,
            "title": "make the failing test pass",
            "repo": str(repo),
            "chain_template": "quick-task",
        },
    ).json()["id"]
    _poll_events(client, wid, "work_item_completed")

    item = client.get(f"/api/work-items/{wid}").json()
    assert item["status"] == "completed"
    # implementation's own agent task and verify's changed-test-scope task.
    # V1 has no `env_setup` node, so no session stands in for one. C1's
    # implementation-time test gate (Kraft-s7c04.8) was reverted
    # 2026-09-16 -- see test_walk.py's test_run_verify_failure_stops_at_verify.
    assert len(item["worker_sessions"]) == 2

    run_dir = Path(client.app.state.run_dirs.base)
    assert "a + b" in (run_dir / "worktrees" / wid / "calc.py").read_text()

    # 4B: each agent session's summary is ingested and linked to the work item
    impl_session = next(s for s in item["worker_sessions"] if s["node_id"] == "implementation")
    assert impl_session["session_summary_ref"] == (
        f"items/{wid}/sessions/{impl_session['id']}/out/summary.md"
    )
    for _ in range(100):
        docs = client.get(f"/api/work-items/{wid}/documents").json()["documents"]
        if docs:
            break
        time.sleep(0.05)
    summaries = [d for d in docs if d["source_kind"] == "session_summary"]
    assert summaries, f"no session summary linked to {wid}"
    assert {d["path"] for d in summaries} >= {impl_session["session_summary_ref"]}
    assert any(d["worker_session_id"] == impl_session["id"] for d in docs)

    # and the summary is searchable, carrying its links inline
    hits = client.get("/api/search", params={"q": "fake-claude session"}).json()["results"]
    assert hits, "session summary not searchable"
    assert any(ln["work_item_id"] == wid for h in hits for ln in h["links"] if ln["work_item_id"])

    # log endpoint returns the agent's stdout
    impl = next(s for s in item["worker_sessions"] if s["node_id"] == "implementation")
    log = client.get(f"/api/worker-sessions/{impl['id']}/log")
    assert log.status_code == 200
    assert "is_error" in log.text


def test_executor_crash_marks_needs_human(client, repo, monkeypatch):
    """A non-task exception in the spawned run task must not wedge the item in 'active'."""
    from kraft import executor

    async def boom(*a, **kw):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(executor, "run", boom)
    wid = client.post(
        "/api/work-items", json={"autostart": True, "title": "x", "repo": str(repo)}
    ).json()["id"]
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        status = client.get(f"/api/work-items/{wid}").json()["status"]
        if status == "needs_human":
            break
        time.sleep(0.2)
    assert status == "needs_human"


def test_retry_refuses_explicit_steer_on_a_node_with_no_agent_task(client, repo):
    """Kraft-bz9b: `post_merge_ci` is forge-kind with no handler and is the
    chain's last node, so nothing downstream of it ever calls `Steer.take()`.
    `--steer` used to be accepted and echoed back as if it would reach the
    next launch, when it was silently dropped. (`open_mr`, this test's node
    before Kraft-cbr, no longer qualifies: `mr_checks` right after it now
    carries `fix_loop`, so a steer given at `open_mr` could reach that; nor
    does `merge`, whose `on_merge_rejected` repair is an agent.)"""
    wid = _post_default(client, repo)
    _poll_events(client, wid, "gate_requested")
    _force_node(wid, "post_merge_ci", "needs_human")

    r = client.post(f"/api/work-items/{wid}/retry", json={"steer": "commit the leftover file"})

    assert r.status_code == 409, r.text
    assert "post_merge_ci" in r.json()["detail"]


def test_retry_without_explicit_steer_still_works_on_a_node_with_no_agent_task(client, repo):
    """The guard is for text a caller just typed and expects used, not for
    Kraft's own last-rejection carry-forward (Kraft-ko7j) -- that must keep
    working even on a node with nothing to steer."""
    wid = _post_default(client, repo)
    _poll_events(client, wid, "gate_requested")
    _force_node(wid, "post_merge_ci", "needs_human")

    r = client.post(f"/api/work-items/{wid}/retry", json={})

    assert r.status_code == 200, r.text


#: How each door's item is stopped: `/resume` takes a paused item, `/retry`
#: a stopped one.
_STOPPED = {
    "resume": lambda wid: _set_status(wid, "paused"),
    "retry": lambda wid: _force_node(wid, "implementation", "needs_human"),
}


@pytest.mark.parametrize("verb", ["resume", "retry"])
@pytest.mark.parametrize("busy", [True, False], ids=["all-slots-busy", "a-slot-free"])
def test_a_manual_start_is_bounded_by_the_slot_limit(client, repo, verb, busy):
    """A manual start is bounded by the same limit as auto-intake (Kraft-n2d):
    the limit lived only in the intake tick, so `resume` started an item no
    matter how many were already running, and `/retry` is the same door
    (notes 10). With a slot free the guard must not wedge the ordinary
    single-item case shut."""
    if busy:
        other = _post_default(client, repo)
        _poll_events(client, other, "gate_requested")
        _set_status(other, "active")
    wid = _post_default(client, repo)
    _poll_events(client, wid, "gate_requested")
    _STOPPED[verb](wid)
    client.app.state.policy = dataclasses.replace(client.app.state.policy, max_concurrent=1)

    r = client.post(f"/api/work-items/{wid}/{verb}", json={})

    if busy:
        # Bounded, and held: the request waits for a slot instead of being refused.
        assert r.status_code == 200, r.text
        assert r.json() == {"id": wid, "status": "queued", "slots": {"busy": 1, "limit": 1}}
        assert client.get(f"/api/work-items/{other}").json()["status"] == "active"
        assert client.get(f"/api/work-items/{wid}").json()["status"] == "queued"
    else:
        assert r.status_code == 200, r.text


def _post_past_the_still_finishing_walk(client, path, timeout=10, json=None):
    """Retry a POST past a transient 'a walk is already running' 409.

    `work_item_completed` lands on the timeline a few statements before the
    task carrying it actually returns (`asyncio.Task.done()`), so a test that
    polls for that event and then immediately posts to `/resume` or `/retry`
    can race `deps.task_is_live`'s check. Retry past it rather than add a
    sleep tuned to how long those last few statements take."""
    body = json if json is not None else {}
    deadline = time.monotonic() + timeout
    r = None
    while time.monotonic() < deadline:
        r = client.post(path, json=body)
        if r.status_code != 409 or "already running" not in r.json().get("detail", ""):
            return r
        time.sleep(0.1)
    return r


def _rebase_fails(monkeypatch, error, message="rebase conflict: could not apply"):
    """`refresh_worktree_base` raises `error`; escalations are recorded, not run."""
    monkeypatch.setenv("KRAFT_FAKE_CLAUDE", "fix")
    import kraft.builtins as builtins_mod

    calls = []

    async def fail_refresh(*a, **kw):
        raise error(builtins_mod)(message)

    async def fake_dispatch(database, run_dirs, *, work_item_id, message, launch, auto, evts=None):
        calls.append((work_item_id, auto))
        return "done"

    monkeypatch.setattr(builtins_mod, "refresh_worktree_base", fail_refresh)
    monkeypatch.setattr("kraft.executor.gates.escalate.dispatch", fake_dispatch)
    return calls


_STOP_STATUS = {"resume": "paused", "retry": "needs_human"}


@pytest.mark.parametrize(
    ("message", "cause", "error"),
    [
        ("rebase conflict: could not apply", "git", RuntimeError),
        ("fatal: Authentication failed for 'https://x/r.git'", "forge_auth", RuntimeError),
        ("fatal: Could not resolve host: x", "forge_unreachable", RuntimeError),
        ("boom", "forge_auth", partial(ForgeError, reason="forbidden")),
        ("401 Unauthorized", "git", partial(ForgeError, reason="not_found")),
    ],
    ids=["git", "auth", "unreachable", "reason-forbidden", "reason-beats-text"],
)
@pytest.mark.parametrize("verb", ["resume", "retry"])
def test_a_non_conflict_rebase_failure_goes_to_a_human_even_when_armed(
    client, repo, monkeypatch, verb, message, cause, error
):
    """A failure that is not a `RebaseConflict` stops for a human naming it, and
    no agent is dispatched even with `auto_escalate_stuck` armed (Ruling 176)."""
    calls = _rebase_fails(monkeypatch, lambda b: error, message)
    wid = _completed_item(client, repo)
    _force_node(wid, "verify", _STOP_STATUS[verb])

    r = _post_past_the_still_finishing_walk(client, f"/api/work-items/{wid}/{verb}")

    assert r.status_code == 200, r.text
    item = client.get(f"/api/work-items/{wid}").json()
    assert item["status"] == "needs_human"
    stops = [
        e
        for e in _poll_events(client, wid, "work_item_needs_human")
        if e["type"] == "work_item_needs_human"
    ]
    assert stops[-1]["payload"]["reason"] == message
    assert stops[-1]["payload"]["kind"] == "infra"
    assert stops[-1]["payload"]["facts"] == {"cause": cause}
    assert item["stop"]["facts"] == {"cause": cause}
    assert calls == []


@pytest.mark.parametrize("verb", ["resume", "retry"])
def test_a_rebase_conflict_does_not_escalate_when_disarmed(client, repo, monkeypatch, verb):
    """Regression guard: `auto_escalate_stuck: false` must still no-op here
    exactly like it does on the walk-driven path -- converted to raise
    `RebaseConflict` specifically (Kraft-s7c04.23 review finding: the old
    bare-`RuntimeError` version kept passing after this change landed while
    silently no longer covering the conflict path it is named for). The
    steer restore is unconditional and must still fire even disarmed;
    `/retry` never persists a steer ahead of the rebase, so for it this is
    the assertion that the helper writes it at all. A retry hands its
    conflict to the library's resolver first (Kraft-fese8), which fails here;
    the steer was for the retried node, not the resolver, so it still waits."""
    calls = _rebase_fails(monkeypatch, lambda b: b.RebaseConflict)
    wid = _completed_item(client, repo)
    # `implementation`, not wherever the walk left it: that node has an agent
    # task downstream to steer, unlike `verify`'s subprocess-only tasks, which
    # `_steer_reachable` refuses on principle.
    _force_node(wid, "implementation", _STOP_STATUS[verb])
    if verb == "resume":
        # As `/pause` leaves it: a paused item's steer needs a paused agent
        # task to reach (Ruling 183).
        conn = sqlite3.connect(Path(os.environ["KRAFT_RUN_DIR"]) / "orchestrator.db")
        conn.execute("UPDATE worker_sessions SET status = 'paused' WHERE work_item_id = ?", (wid,))
        conn.commit()
        conn.close()
    client.app.state.policy = dataclasses.replace(
        client.app.state.policy, auto_escalate_stuck=False
    )

    r = _post_past_the_still_finishing_walk(
        client, f"/api/work-items/{wid}/{verb}", json={"steer": "watch the auth module"}
    )

    assert r.status_code == 200, r.text
    # The stop is recorded inside the spawned conflict-resolution task, not
    # synchronously before the route returns (Kraft-s7c04.23 review finding:
    # awaiting it inline blocked the response and hid it from `task_is_live`,
    # reopening Kraft-s7c04.20).
    _poll_events(client, wid, "work_item_needs_human")
    item = client.get(f"/api/work-items/{wid}").json()
    assert item["status"] == "needs_human"
    assert calls == [], "disarmed must not dispatch the resolver or the escalation"
    assert item["pending_steer_context"] == "watch the auth module"


def test_retry_defers_instead_of_racing_its_own_still_running_escalation_session(client, repo):
    """The escalation agent calling `kraft item retry` on itself must not run
    the rebase/spawn inline: its own session is still `running` (it is
    mid-tool-call, blocked on this very response), so racing a `git rebase`
    and a fresh spawn into the worktree it is still live in is exactly the
    collision `escalation_running` exists to prevent everywhere else."""
    wid = _post_default(client, repo)
    _poll_events(client, wid, "gate_requested")
    _force_node(wid, "implementation", "needs_human")
    _create_escalation_session(wid, "s1", "implementation")

    r = client.post(
        f"/api/work-items/{wid}/retry",
        json={},
        headers={"x-kraft-session-id": f"{wid}/s1"},
    )

    assert r.status_code == 200, r.text
    # Deferred, not run: the item is still parked at needs_human, and no
    # `work_item_retried` (the rebase+spawn path) has fired yet.
    assert client.get(f"/api/work-items/{wid}").json()["status"] == "needs_human"
    events_seen = client.get(f"/api/work-items/{wid}/events").json()
    types = [e["type"] for e in events_seen]
    assert "work_item_self_retry_requested" in types
    assert "work_item_retried" not in types


def test_retry_kills_a_strangers_running_escalation_and_proceeds(client, repo, monkeypatch):
    """A caller that is *not* the live escalation session (no header, or a
    different one) now gets through: that session is killed first, then the
    retry proceeds the same way it would against a plain needs_human stop --
    distinct from the self-retry deferral path above, which stays a defer,
    not a kill."""
    terminated = []
    monkeypatch.setattr(
        "kraft.api.routes.lifecycle._terminate", lambda pid, **_: terminated.append(pid)
    )
    wid = _post_default(client, repo)
    _poll_events(client, wid, "gate_requested")
    _force_node(wid, "implementation", "needs_human")
    _create_escalation_session(wid, "s1", "implementation", pid=4242)

    r = client.post(f"/api/work-items/{wid}/retry", json={})

    assert r.status_code == 200, r.text
    assert terminated == [4242]
    types = [e["type"] for e in client.get(f"/api/work-items/{wid}/events").json()]
    assert "work_item_retried" in types
    # The turn is stopped, not the item: `retry` claims the item out of
    # `needs_human` itself a few lines later, which a `pause_requested`
    # (status -> paused) would have made impossible.
    assert "worker_session_paused" in types
    assert "pause_requested" not in types


def test_abandon_sets_terminal_status_and_removes_the_worktree(client, repo):
    """A rejected or dead item stayed on the board forever, worktree and all."""
    wid = _post_default(client, repo)
    _poll_events(client, wid, "gate_requested")
    worktree = Path(os.environ["KRAFT_RUN_DIR"]) / "worktrees" / wid
    assert worktree.is_dir(), "fixture never made a worktree; the test would prove nothing"
    _set_status(wid, "paused")

    r = client.post(f"/api/work-items/{wid}/abandon", json={"reason": "test"})

    assert r.status_code == 200, r.text
    assert r.json()["status"] == "abandoned"
    assert not worktree.exists()


def test_abandon_reclaims_a_cancelled_items_worktree_and_branch(client, repo):
    """Cancel stores `abandoned` and keeps everything; abandon on it then
    does what it says, rather than answering a no-op."""
    wid = _post_default(client, repo)
    _poll_events(client, wid, "gate_requested")
    branch = client.get(f"/api/work-items/{wid}").json()["branch"]
    worktree = Path(os.environ["KRAFT_RUN_DIR"]) / "worktrees" / wid
    client.post(f"/api/work-items/{wid}/cancel", json={"reason": "later"})

    r = client.post(f"/api/work-items/{wid}/abandon", json={"reason": "test"})

    assert r.json() == {"id": wid, "status": "abandoned", "worktree_removed": True}
    assert not worktree.exists()
    listed = subprocess.run(["git", "branch", "--list", branch], cwd=repo, capture_output=True)
    assert listed.stdout == b""


def test_abandon_reclaims_the_attachment_storage(client, repo):
    """The worktree is already reclaimed; the documents that fed it should not
    outlive it in $KRAFT_HOME."""
    doc = repo / ".engineering" / "specs" / "s.md"
    doc.parent.mkdir(parents=True, exist_ok=True)
    doc.write_text("# s\n")
    wid = client.post(
        "/api/work-items",
        json={
            "autostart": True,
            "title": "x",
            "repo": str(repo),
            "attachments": [{"kind": "spec", "path": ".engineering/specs/s.md"}],
        },
    ).json()["id"]
    stored = client.app.state.run_dirs.items / wid / "filed"
    assert stored.is_dir()
    _poll_events(client, wid, "gate_requested")
    _set_status(wid, "paused")

    client.post(f"/api/work-items/{wid}/abandon", json={"reason": "test"})

    assert not stored.exists()


def test_abandon_reclaims_what_a_sandbox_kept_beside_the_worktree(client, repo):
    """A sandboxed item's ref store and its agent CLIs' home (caches, chats)
    would otherwise outlive it in $KRAFT_HOME."""
    from kraft.worker import refstore

    wid = client.post(
        "/api/work-items", json={"autostart": True, "title": "x", "repo": str(repo)}
    ).json()["id"]
    _poll_events(client, wid, "gate_requested")
    _set_status(wid, "paused")
    run_dirs = client.app.state.run_dirs
    store = refstore.prepare(run_dirs.base, run_dirs.worktrees / wid, None)
    home = run_dirs.base / "sandbox-home" / wid
    home.mkdir(parents=True)

    client.post(f"/api/work-items/{wid}/abandon", json={"reason": "test"})

    assert not store.shadow.exists()
    assert not home.exists()


def test_abandon_refuses_an_active_item(client, repo):
    """Pause first. Otherwise this races a running agent's writes."""
    wid = _post_default(client, repo)
    _poll_events(client, wid, "gate_requested")
    _set_status(wid, "active")

    r = client.post(f"/api/work-items/{wid}/abandon", json={"reason": "test"})

    assert r.status_code == 409, r.text
    assert "active" in r.json()["detail"]


@pytest.mark.parametrize("in_place", [False, True], ids=["worktree", "in-place-checkout-kept"])
def test_abandon_kills_a_process_left_running_from_the_worktree(client, repo, in_place):
    """Kraft-ugm6: a server (or anything else) an agent started by hand from
    inside the worktree is invisible to `pause`'s session teardown and used to
    outlive the directory it was launched from. An in-place item's folder is
    the person's own checkout: abandoning it kills nothing there and removes
    nothing."""
    if in_place:
        wid, folder = _paused(client, repo, in_place=True), repo
    else:
        wid = _post_default(client, repo)
        _poll_events(client, wid, "gate_requested")
        folder = Path(os.environ["KRAFT_RUN_DIR"]) / "worktrees" / wid
    orphan = subprocess.Popen(["sleep", "60"], cwd=folder, start_new_session=True)
    try:
        _set_status(wid, "paused")

        r = client.post(f"/api/work-items/{wid}/abandon", json={"reason": "test"})

        assert r.status_code == 200, r.text
        for _ in range(5 if in_place else 50):
            if orphan.poll() is not None:
                break
            time.sleep(0.1)
        assert (orphan.poll() is None) is in_place, "the abandon killed the wrong process"
        assert folder.is_dir() is in_place
    finally:
        if orphan.poll() is None:
            orphan.kill()
        orphan.wait()


def test_post_triggers_files_a_paused_item(client, repo):
    r = client.post(
        "/api/triggers",
        json={"repo": str(repo), "title": "from a trigger", "description": "d"},
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["status"] == "paused"
    assert body["title"] == "from a trigger"


def _seed_counter(wid: str, key: str, *, count: int = 2) -> None:
    """A retry_counters row, as if the node had already re-entered a wait or
    an infra retry a couple of times (Kraft-cs4s)."""
    import sqlite3

    conn = sqlite3.connect(Path(os.environ["KRAFT_RUN_DIR"]) / "orchestrator.db")
    try:
        conn.execute(
            "INSERT INTO retry_counters (work_item_id, key, count, cap_attempts, "
            "cap_wall_s, started_at, updated_at) VALUES (?, ?, ?, 60, 1800, ?, ?)",
            (wid, key, count, "2020-01-01T00:00:00+00:00", "2020-01-01T00:00:00+00:00"),
        )
        conn.commit()
    finally:
        conn.close()


def _counter_exists(wid: str, key: str) -> bool:
    import sqlite3

    conn = sqlite3.connect(Path(os.environ["KRAFT_RUN_DIR"]) / "orchestrator.db")
    try:
        row = conn.execute(
            "SELECT 1 FROM retry_counters WHERE work_item_id = ? AND key = ?", (wid, key)
        ).fetchone()
        return row is not None
    finally:
        conn.close()


def test_retry_clears_the_ci_counter_for_the_current_node(client, repo):
    """A `ci_infra:<node>` counter (one kick short of the cap): after a retry
    the row is gone, so an infra-red poll gets a fresh budget, not an instant
    breach."""
    wid = _post_default(client, repo)
    _poll_events(client, wid, "gate_requested")
    _force_node(wid, "merge_request_feedback", "needs_human")
    _seed_counter(wid, "ci_infra:merge_request_feedback")

    r = client.post(f"/api/work-items/{wid}/retry", json={})

    assert r.status_code == 200, r.text
    assert not _counter_exists(wid, "ci_infra:merge_request_feedback")


@pytest.mark.parametrize(
    ("headers", "by_person"),
    [
        ({}, True),
        ({"X-Kraft-Session-Id": "w-other/s-worker"}, False),
        ({"X-Kraft-Client": "mcp"}, False),
        ({"X-Kraft-Client": "agent-shell"}, False),
    ],
    ids=["person", "worker", "mcp-assistant", "shell-agent"],
)
def test_only_a_persons_retry_resets_a_cap_counter(client, repo, headers, by_person):
    """`only-a-person-resets-a-cap-counter` (Kraft-s7c04.22): the route asks
    who is calling the way a gate decision does. A person's retry resets the
    counter and records what it reset; a worker's or an MCP assistant's leaves
    it standing and records no reset."""
    wid = _post_default(client, repo)
    _poll_events(client, wid, "gate_requested")
    _force_node(wid, "merge_request_feedback", "needs_human")
    _seed_counter(wid, "ci_infra:merge_request_feedback")

    r = client.post(f"/api/work-items/{wid}/retry", json={}, headers=headers)

    assert r.status_code == 200, r.text
    evts = _poll_events(client, wid, "run_forked")
    assert _counter_exists(wid, "ci_infra:merge_request_feedback") is not by_person
    resets = [e["payload"] for e in evts if e["type"] == "cap_counters_reset"]
    expected = {"by": "human", "counters": {"ci_infra:merge_request_feedback": 2}}
    assert resets == ([expected] if by_person else [])


@pytest.mark.parametrize(
    ("method", "url", "body"),
    [
        (
            "post",
            lambda wid, repo: f"/api/work-items/{wid}/retry",
            lambda wid, repo: {"sandbox_from_config": True},
        ),
        (
            "put",
            lambda wid, repo: f"/api/work-items/{wid}/draft",
            lambda wid, repo: {
                "ops": [
                    {
                        "op": "override",
                        "path": "work_brief.main.author",
                        "task_config": {"prompt": "x"},
                    }
                ]
            },
        ),
        (
            "patch",
            lambda wid, repo: f"/api/repos?path={repo}",
            lambda wid, repo: {"forge_account": "corp"},
        ),
    ],
    ids=["retry-sandbox-from-config", "chain-draft", "repo-forge-account"],
)
def test_a_refused_person_only_call_does_not_name_the_override(client, repo, method, url, body):
    wid = _post_default(client, repo)
    # Connected by a person, so a PATCH reaches the guard instead of a 404.
    connected = client.post("/api/repos", json={"path": str(repo), "test_command": "pytest"})
    path = connected.json()["path"]
    r = getattr(client, method)(
        url(wid, path), json=body(wid, path), headers={"X-Kraft-Client": "agent-shell"}
    )
    assert_refusal_hides_the_override(r)


def test_retry_with_no_steer_seeds_the_last_measurements_findings(client, repo):
    """Kraft-7sec, second half: a retry after a fix-loop cap breach with no
    explicit steer must seed the agent with the last measurement's unresolved
    findings, not start blind."""
    from kraft import events as kraft_events

    wid = _post_default(client, repo)
    _poll_events(client, wid, "gate_requested")
    _force_node(wid, "implementation", "needs_human")

    conn = sqlite3.connect(Path(os.environ["KRAFT_RUN_DIR"]) / "orchestrator.db")
    try:
        kraft_events.append(
            conn,
            wid,
            "findings_measured",
            {
                "node_id": "implementation",
                "cycle": 0,
                "findings": [
                    {
                        "severity": "important",
                        "message": "missing null check",
                        "file": "a.py",
                        "line": 10,
                        "source_plugin": "reviewer",
                    }
                ],
                "fingerprints": ["x"],
                "noop_hooks": [],
            },
        )
        conn.commit()
    finally:
        conn.close()

    r = client.post(f"/api/work-items/{wid}/retry", json={})
    assert r.status_code == 200, r.text
    assert "missing null check" in r.json()["steer"]

    evts = client.get(f"/api/work-items/{wid}/events").json()
    retried = next(e for e in evts if e["type"] == "work_item_retried")
    assert retried["payload"]["seeded"] is True


def test_resume_retry_and_skip_do_not_strand_a_v1_item_claimed(client, repo):
    """H1, and the reason it is high severity rather than a 500.

    `chain_definition` is `"{}"` on a V1 row, and `resume`/`retry`/`skip` read
    the start index from it **after** `resume_work_item`/`retry_after_cap`/
    `claim_for_skip` have already written the row. So the `KeyError: 'nodes'`
    did not merely fail the request: it left the item claimed `active` with no
    walk behind it, which looks running and is not -- the worst shape a failure
    can take here.

    All three now read the index through `store.node_index`, which answers over
    either chain shape and cannot raise. Asserted on the *status afterwards*,
    not only on the response code, because a 200 with a stranded row was never
    the failure mode.
    """
    wid = _post_default(client, repo)
    _poll_events(client, wid, "gate_requested")

    _set_status(wid, "paused")
    r = client.post(f"/api/work-items/{wid}/resume", json={})
    assert r.status_code == 200, r.text
    _poll_events(client, wid, "gate_requested", count=2)

    _set_status(wid, "needs_human")
    r = client.post(f"/api/work-items/{wid}/retry", json={})
    assert r.status_code == 200, r.text
    _poll_events(client, wid, "gate_requested", count=3)

    # And skip, whose own read runs after `cancel` has taken the walk away.
    r = client.post(f"/api/work-items/{wid}/skip", json={"note": "by hand"})
    assert r.status_code == 200, r.text
    assert (
        _status_of(client, wid) != "active" or client.get(f"/api/work-items/{wid}/events").json()
    ), "skip left the item claimed with nothing behind it"


def test_resume_of_an_item_that_never_reached_a_node_starts_at_the_chain_head(client, repo):
    """`store.node_index(..., default=0)`'s reason for existing: a paused item
    with a null `current_node_id` has no index to find, and the honest fallback
    is node 0 rather than a refusal or a raise."""
    wid = client.post(
        "/api/work-items",
        json={"title": "t", "repo": str(repo), "chain_template": "default", "autostart": False},
    ).json()["id"]
    assert client.get(f"/api/work-items/{wid}").json()["current_node_id"] is None

    r = client.post(f"/api/work-items/{wid}/resume", json={})

    assert r.status_code == 200, r.text
    evts = _poll_events(client, wid, "node_started")
    first = next(e for e in evts if e["type"] == "node_started")
    assert first["payload"]["node_id"] == "spec"


def _counter(wid: str, key: str) -> int | None:
    conn = sqlite3.connect(Path(os.environ["KRAFT_RUN_DIR"]) / "orchestrator.db")
    try:
        row = conn.execute(
            "SELECT count FROM retry_counters WHERE work_item_id = ? AND key = ?", (wid, key)
        ).fetchone()
        return row[0] if row else None
    finally:
        conn.close()


def test_resume_does_not_consume_a_retry_attempt(client, repo, monkeypatch):
    """`resume-does-not-consume-a-retry-attempt`: a human pausing and resuming
    is an interruption, not a failure, so the resume itself spends nothing --
    not the paused node's fix-loop attempts, and not a gate's reject loop.
    The walk the resume hands off to is held back, so what is measured is the
    resume alone."""
    from kraft.api import deps

    wid = _post_default(client, repo)
    _poll_events(client, wid, "gate_requested")
    _force_node(wid, "verification", "paused")
    _seed_counter(wid, "verification.fix_loop", count=2)
    _seed_counter(wid, "spec_approval_reject_loop", count=1)
    handed: list[str] = []

    def held(app, item, coro):
        deps.discard(coro)
        handed.append(item)
        # Stands in for the live walk the claim bracket checks for.
        app.state.tasks[item] = asyncio.get_event_loop().create_future()

    monkeypatch.setattr(deps, "spawn", held)
    r = client.post(f"/api/work-items/{wid}/resume", json={})

    assert r.status_code == 200, r.text
    assert handed == [wid]
    assert _counter(wid, "verification.fix_loop") == 2
    assert _counter(wid, "spec_approval_reject_loop") == 1


async def test_review_reachable_counts_agents_and_gates_ahead_but_not_behind(item_on, repo):
    """`gateless-comment-nothing-downstream-reads-is-refused`'s unit half.
    `review_reachable` is `steer_reachable` widened by gates: a gate ahead of
    the current node reads threads too (it shows them, blocks on a must-fix,
    or launches the reply agent), even where no agent task follows."""
    from support.harness import v1_chain

    from kraft.api.routes import lifecycle

    # current node check_ci, nothing but subprocess nodes after it -> False
    subprocess_only = v1_chain(
        [
            {
                "id": "check_ci",
                "kind": "exec",
                "tasks": [{"id": "run", "kind": "subprocess", "command": "true"}],
            },
            {
                "id": "merge",
                "kind": "exec",
                "tasks": [{"id": "go", "kind": "forge", "target": "mr.merge"}],
            },
        ],
        repo=repo,
    )
    it = await item_on(subprocess_only, "check_ci", wid="w1")
    assert lifecycle.review_reachable(it.row()) is False

    # current node implementation (an agent task) -> True
    agent_ahead = v1_chain(
        [
            {
                "id": "implementation",
                "kind": "exec",
                "tasks": [{"id": "build", "kind": "agent", "harness": "fake", "prompt": "build"}],
            },
            {
                "id": "check_ci",
                "kind": "exec",
                "tasks": [{"id": "run", "kind": "subprocess", "command": "true"}],
            },
        ],
        repo=repo,
    )
    it = await item_on(agent_ahead, "implementation", wid="w2")
    assert lifecycle.review_reachable(it.row()) is True

    # a gate after check_ci -> True
    gate_ahead = v1_chain(
        [
            {
                "id": "check_ci",
                "kind": "exec",
                "tasks": [{"id": "run", "kind": "subprocess", "command": "true"}],
            },
            {"id": "hold", "kind": "gate"},
        ],
        repo=repo,
    )
    it = await item_on(gate_ahead, "check_ci", wid="w3")
    assert lifecycle.review_reachable(it.row()) is True
