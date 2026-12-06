"""The review flow's API: pins, compare, threads, reviews, replies."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import time
from pathlib import Path

from support.api import (
    _approve_review,
    _await_gate,
    _held_at,
    _poll_node_started,
    _set_status,
    _slow_at,
    _started,
)
from support.api_review import _REVIEW, _new_thread, _post, _worktree, fixture_gated  # noqa: F401 -- the fixture
from support.permissions import add_session


@_REVIEW
def test_reaching_a_gate_pins_the_node_and_the_gate(client, gated):
    from kraft import store

    db = client.app.state.db
    rows = client.portal.call(db.read, lambda c: store.node_run_rows(c, gated))
    by_node = {r["node_id"]: r for r in rows}
    assert by_node["implementation"]["end_sha"] is not None
    gate = by_node["chain_review"]
    assert gate["attempt"] == 1 and gate["start_sha"] == gate["end_sha"]
    ref = subprocess.run(
        ["git", "rev-parse", f"refs/kraft/{gated}/chain_review/1"],
        cwd=_worktree(client, gated),
        capture_output=True,
        text=True,
    )
    assert ref.stdout.strip() == gate["end_sha"]


@_REVIEW
def test_abandon_drops_the_items_refs(client, gated, repo):
    assert client.post(f"/api/work-items/{gated}/abandon", json={"reason": "t"}).status_code == 200
    refs = subprocess.run(
        ["git", "for-each-ref", "--format=%(refname)", f"refs/kraft/{gated}/"],
        cwd=repo,
        capture_output=True,
        text=True,
    ).stdout
    assert refs.strip() == ""


@_REVIEW
def test_archive_drops_the_items_refs(client, gated, repo):
    """Abandon has its own test; archive reclaims through the same
    `_remove_worktree` and must drop the attempt refs too. Abandon first (only an
    ended item can be archived), plant a ref after it, then archive."""
    assert client.post(f"/api/work-items/{gated}/abandon", json={"reason": "t"}).status_code == 200
    subprocess.run(
        ["git", "update-ref", f"refs/kraft/{gated}/manual/1", "HEAD"], cwd=repo, check=True
    )
    assert client.post(f"/api/work-items/{gated}/archive").status_code == 200
    refs = subprocess.run(
        ["git", "for-each-ref", "--format=%(refname)", f"refs/kraft/{gated}/"],
        cwd=repo,
        capture_output=True,
        text=True,
    ).stdout
    assert refs.strip() == ""


@_REVIEW
def test_compare_base_to_latest_matches_the_whole_change(client, gated):
    r = client.get(f"/api/work-items/{gated}/compare", params={"from": "base", "to": "latest"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["to"]["sha"] is None and body["rebased"] is False
    assert all("touched_by" in f for f in body["files"])


@_REVIEW
def test_compare_rejects_bad_targets(client, gated):
    for params, code in [
        ({"from": "latest", "to": "base"}, 400),
        ({"from": "nope", "to": "latest"}, 400),
        ({"from": "attempt:9", "to": "latest"}, 404),
        ({"from": "last_review", "to": "latest"}, 404),
    ]:
        assert client.get(f"/api/work-items/{gated}/compare", params=params).status_code == code


@_REVIEW
def test_compare_with_a_vanished_sha_is_an_error_not_empty(client, gated):
    """Review Focus 5: a gc'd attempt must not read as 'no changes'."""
    conn = sqlite3.connect(Path(os.environ["KRAFT_RUN_DIR"]) / "orchestrator.db")
    try:
        conn.execute(
            "UPDATE node_runs SET end_sha = ? WHERE work_item_id = ? AND node_id = ?",
            ("0" * 40, gated, "chain_review"),
        )
        conn.commit()
    finally:
        conn.close()
    r = client.get(f"/api/work-items/{gated}/compare", params={"from": "attempt:1", "to": "latest"})
    assert r.status_code == 500


@_REVIEW
def test_item_detail_carries_attempts_and_reject_default(client, gated):
    body = client.get(f"/api/work-items/{gated}").json()
    assert [a["n"] for a in body["attempts"]] == [1]
    assert body["reject_default"] == "implementation"
    assert body["last_review_sha"] is None


@_REVIEW
def test_gateless_fix_target_is_the_target_request_changes_then_returns(client, repo, monkeypatch):
    wid = _paused_before_the_gate(client, repo, monkeypatch)
    assert client.get(f"/api/work-items/{wid}").json()["fix_target"] is None
    _target_thread(client, wid, "implementation")

    ft = client.get(f"/api/work-items/{wid}/fix-target").json()
    assert ft["gate"] is None and ft["round"] is None
    assert ft["reason"] == "threads on implementation"
    assert ft["then"] == ["work_item_summary"]
    chosen = client.get(f"/api/work-items/{wid}/fix-target", params={"node": "work_item_summary"})
    assert (chosen.json()["node"], chosen.json()["reason"]) == ("work_item_summary", "requested")

    r = client.post(f"/api/work-items/{wid}/review", json={"outcome": "request_changes"})
    assert r.status_code == 200, r.text
    assert r.json()["target"] == ft["node"]


@_REVIEW
def test_thread_lifecycle_draft_edit_then_locked_after_submit(client, gated):
    r = _new_thread(client, gated)
    assert r.status_code == 201, r.text
    tid = r.json()["id"]
    assert client.patch(f"/api/threads/{tid}", json={"body": "use a frozenset"}).status_code == 200
    client.post(f"/api/work-items/{gated}/gates/chain_review/review", json={"outcome": "comment"})
    assert client.patch(f"/api/threads/{tid}", json={"body": "x"}).status_code == 409
    assert client.delete(f"/api/threads/{tid}").status_code == 409
    assert client.post(f"/api/threads/{tid}/resolve").status_code == 200
    assert client.post(f"/api/threads/{tid}/reopen").status_code == 200


@_REVIEW
def test_bad_ranges_and_suggestions_are_refused_and_write_nothing(client, gated):
    """Review Focus 2."""
    cases = [
        {"start_line": 5, "end_line": 4},
        {"side": None},  # lines without a side
        {
            "start_line": None,
            "end_line": None,
            "side": None,
            "suggestion": {"start_line": 1, "end_line": 1, "replacement": "x"},
        },
        {"suggestion": {"start_line": 2, "end_line": 3, "replacement": "x"}},  # outside 3-4
        {"label": "blocker"},
    ]
    for kw in cases:
        assert _new_thread(client, gated, **kw).status_code == 422, kw
    assert client.get(f"/api/work-items/{gated}/threads").json() == []


@_REVIEW
def test_worker_agents_cannot_use_human_routes(client, gated):
    """Review Focus 3."""
    agent = {"x-kraft-session-id": "s1"}
    assert (
        client.post(
            f"/api/work-items/{gated}/threads", json={"body": "x"}, headers=agent
        ).status_code
        == 403
    )
    tid = _new_thread(client, gated).json()["id"]
    assert client.post(f"/api/threads/{tid}/resolve", headers=agent).status_code == 403
    assert (
        client.post(
            f"/api/work-items/{gated}/gates/chain_review/review",
            json={"outcome": "comment"},
            headers=agent,
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/work-items/{gated}/review",
            json={"outcome": "comment"},
            headers=agent,
        ).status_code
        == 403
    )


def test_threads_can_be_filed_without_a_pending_gate(client, repo, monkeypatch):
    monkeypatch.setenv("KRAFT_FAKE_CLAUDE", "fix")
    wid = _started(client, {"title": "t", "repo": str(repo)})
    r = _new_thread(client, wid, label="question", anchor_sha="0" * 40)
    assert r.status_code == 201, r.text
    assert r.json()["gate"] is None


def test_threads_are_refused_on_a_finished_item(client, repo, monkeypatch):
    from support.api import _set_status

    monkeypatch.setenv("KRAFT_FAKE_CLAUDE", "fix")
    wid = _started(client, {"title": "t", "repo": str(repo)})
    _set_status(wid, "completed")
    assert _new_thread(client, wid, anchor_sha="0" * 40).status_code == 409


@_REVIEW
def test_approve_is_refused_while_a_must_fix_is_open_even_a_draft(client, gated):
    """Review Focus 4, at every human door."""
    tid = _new_thread(client, gated).json()["id"]  # a draft must_fix
    r = client.post(
        f"/api/work-items/{gated}/gates/chain_review/review", json={"outcome": "approve"}
    )
    assert r.status_code == 409 and tid in r.text
    assert client.post(f"/api/work-items/{gated}/gates/chain_review/approve").status_code == 409
    client.post(f"/api/work-items/{gated}/gates/chain_review/review", json={"outcome": "comment"})
    client.post(f"/api/threads/{tid}/resolve")
    r = _approve_review(client, gated)
    assert r.status_code == 200, r.text


@_REVIEW
def test_approve_that_the_gate_refuses_writes_no_review(client, gated):
    """The file's own invariant -- 'a refused review records nothing' -- must
    hold even when the refusal comes from `approve_gate` itself (here: the
    final-review gate's missing artifact), not just from `submit_review`'s
    own must-fix/reject-target checks."""
    tid = _new_thread(client, gated, label="question").json()["id"]
    run_dir = Path(client.app.state.run_dirs.base)
    brief = run_dir / "items" / gated / "docs" / "review_brief.md"
    brief.unlink()

    r = _approve_review(client, gated)
    assert r.status_code == 422, r.text
    body = client.get(f"/api/work-items/{gated}").json()
    assert body["pending_gate"] == "chain_review"
    assert body["last_review_sha"] is None
    # not stamped with a review it never got -- still a draft, still editable
    assert client.patch(f"/api/threads/{tid}", json={"body": "x"}).status_code == 200


@_REVIEW
def test_request_changes_sends_the_threads_as_the_note(client, gated, tmp_path, monkeypatch):
    prompts = tmp_path / "prompts.log"
    monkeypatch.setenv("KRAFT_FAKE_CLAUDE_PROMPT_LOG", str(prompts))
    tid = _new_thread(client, gated, body="evict LRU").json()["id"]
    r = client.post(
        f"/api/work-items/{gated}/gates/chain_review/review",
        json={"outcome": "request_changes", "summary": "Bound the cache."},
    )
    assert r.status_code == 200, r.text
    _poll_node_started(client, gated, "implementation")
    _await_gate(client, gated, "chain_review")
    log = prompts.read_text()
    assert "Bound the cache." in log and f"[{tid}]" in log and "evict LRU" in log
    body = client.get(f"/api/work-items/{gated}").json()
    assert body["last_review_sha"] is not None


@_REVIEW
def test_request_changes_to_a_bad_node_writes_no_review(client, gated):
    r = client.post(
        f"/api/work-items/{gated}/gates/chain_review/review",
        json={"outcome": "request_changes", "node": "nowhere"},
    )
    assert r.status_code == 400
    assert client.get(f"/api/work-items/{gated}").json()["last_review_sha"] is None


def _session_of(client, wid, node_id):
    """`<wid>/<sid>` of `node_id`'s session on `wid`, as an agent's header carries it."""
    body = client.get(f"/api/work-items/{wid}").json()
    return next(f"{wid}/{s['id']}" for s in body["worker_sessions"] if s["node_id"] == node_id)


@_REVIEW
def test_agent_reply_takes_its_author_from_the_session(client, gated):
    tid = _new_thread(client, gated).json()["id"]
    client.post(f"/api/work-items/{gated}/gates/chain_review/review", json={"outcome": "comment"})
    sid = _session_of(client, gated, "implementation")
    r = client.post(
        f"/api/threads/{tid}/replies",
        json={"body": "done", "claim": "fixed"},
        headers={"x-kraft-session-id": sid},
    )
    assert r.status_code == 201, r.text
    assert r.json()["author"] == "implementation" and r.json()["attempt"] == 1
    [t] = client.get(f"/api/work-items/{gated}/threads").json()
    assert t["state"] == "claimed"


@_REVIEW
def test_reply_door_refuses_humans_and_other_items(client, gated, repo):
    tid = _new_thread(client, gated).json()["id"]
    assert client.post(f"/api/threads/{tid}/replies", json={"body": "x"}).status_code == 403
    assert (
        client.post(
            f"/api/threads/{tid}/replies",
            json={"body": "x"},
            headers={"x-kraft-session-id": f"{gated}/nosuch"},
        ).status_code
        == 403
    )
    # a session of another item
    other = _post(client, repo)
    _await_gate(client, other, "chain_review")
    sid = _session_of(client, other, "implementation")
    assert (
        client.post(
            f"/api/threads/{tid}/replies", json={"body": "x"}, headers={"x-kraft-session-id": sid}
        ).status_code
        == 403
    )
    # A bare (pre-upgrade) id two sessions share names neither, even with the
    # thread published and its own item's session first.
    client.post(f"/api/work-items/{gated}/gates/chain_review/review", json={"outcome": "comment"})
    shared = "8cbfe6e27c1044b3e445c0f0d726357d"
    add_session(shared, gated)
    add_session(shared, other)
    r = client.post(
        f"/api/threads/{tid}/replies", json={"body": "x"}, headers={"x-kraft-session-id": shared}
    )
    assert r.status_code == 403, r.text
    assert r.json()["detail"] == "only a Kraft worker session can reply to a thread"


@_REVIEW
def test_an_agent_cannot_reply_to_a_draft(client, gated):
    tid = _new_thread(client, gated).json()["id"]
    sid = _session_of(client, gated, "implementation")
    r = client.post(
        f"/api/threads/{tid}/replies", json={"body": "x"}, headers={"x-kraft-session-id": sid}
    )
    assert r.status_code == 404  # a draft is not visible to agents


@_REVIEW
def test_a_comment_review_gets_answers_and_leaves_the_gate_pending(client, gated):
    _new_thread(client, gated, label="question", body="why a list?")
    r = client.post(
        f"/api/work-items/{gated}/gates/chain_review/review", json={"outcome": "comment"}
    )
    assert r.status_code == 200 and r.json()["reply_agent"] is True
    # The reply agent is spawned in the background and records its session
    # only once its process starts, after the launch's own awaits (the
    # permission-tool lookup among them), so wait for it rather than race it.
    deadline = time.monotonic() + 30
    while True:
        body = client.get(f"/api/work-items/{gated}").json()
        sessions = [s for s in body["worker_sessions"] if s["hook_point"] == "chain_review.reply"]
        if sessions or time.monotonic() > deadline:
            break
        time.sleep(0.05)
    assert body["pending_gate"] == "chain_review" and body["status"] == "needs_human"
    assert sessions and sessions[0]["node_id"] == "chain_review"


@_REVIEW
def test_drafts_are_submitted_before_the_gate_call_runs(client, gated, monkeypatch):
    """Kraft-dl5fl 1: the re-run agent can reply the moment the walk starts, so
    the threads it is told about must already be submitted by then."""
    from kraft import events, store
    from kraft.api.routes import review as review_routes

    tid = _new_thread(client, gated, label="question").json()["id"]
    db = client.app.state.db
    seen = {}

    async def fake_reject(wid, gate, body, request):
        seen["draft"] = db.read(lambda c: store.is_draft_thread(c, tid))
        seen["events"] = [e["type"] for e in db.read(lambda c: events.read_after(c, 0, wid))]
        return {"id": wid}

    monkeypatch.setattr(review_routes.gate_routes, "reject_gate", fake_reject)
    r = client.post(
        f"/api/work-items/{gated}/gates/chain_review/review",
        json={"outcome": "request_changes"},
    )
    assert r.status_code == 200, r.text
    assert seen["draft"] is False
    # published only once the gate call succeeded
    assert "review_submitted" not in seen["events"]
    types = [e["type"] for e in client.get(f"/api/work-items/{gated}/events").json()]
    assert "review_submitted" in types


@_REVIEW
def test_an_unreadable_head_refuses_the_review_and_records_nothing(client, gated, monkeypatch):
    """Kraft-dl5fl 3: `reviews.head_sha` is never '' -- compare would 500 on it."""
    from kraft.api.routes import review as review_routes

    tid = _new_thread(client, gated, label="question").json()["id"]
    monkeypatch.setattr(review_routes.config_mod, "git_read", lambda *a, **k: None)
    r = client.post(
        f"/api/work-items/{gated}/gates/chain_review/review", json={"outcome": "comment"}
    )
    assert r.status_code == 409, r.text
    assert client.get(f"/api/work-items/{gated}").json()["last_review_sha"] is None
    assert client.patch(f"/api/threads/{tid}", json={"body": "x"}).status_code == 200


def test_a_gateless_comment_is_recorded_with_no_gate(client, repo, monkeypatch):
    wid = _held_at(client, repo, "spec", monkeypatch)  # its worktree exists
    _new_thread(client, wid, label="question", anchor_sha="0" * 40)
    r = client.post(f"/api/work-items/{wid}/review", json={"outcome": "comment"})
    assert r.status_code == 200, r.text
    assert r.json()["gate"] is None
    events = [e["type"] for e in client.get(f"/api/work-items/{wid}/events").json()]
    assert "review_submitted" in events


def test_a_reply_to_a_gateless_thread_has_no_attempt_number(client, repo, monkeypatch):
    """`gate_attempts` counts a gate's own attempt refs (review threads
    anywhere §1: threads and reviews may now carry no gate at all). A reply
    on a thread with no gate has nothing to count an attempt against."""
    wid = _held_at(client, repo, "spec", monkeypatch)  # its worktree exists
    tid = _new_thread(client, wid, anchor_sha="0" * 40).json()["id"]
    r = client.post(f"/api/work-items/{wid}/review", json={"outcome": "comment"})
    assert r.status_code == 200, r.text
    sid = _session_of(client, wid, "spec")
    reply = client.post(
        f"/api/threads/{tid}/replies",
        json={"body": "done", "claim": "fixed"},
        headers={"x-kraft-session-id": sid},
    )
    assert reply.status_code == 201, reply.text
    assert reply.json()["attempt"] is None


def test_approve_needs_a_pending_gate(client, repo, monkeypatch):
    wid = _held_at(client, repo, "spec", monkeypatch)  # its worktree exists
    r = client.post(f"/api/work-items/{wid}/review", json={"outcome": "approve"})
    assert r.status_code == 409
    assert "no gate is pending" in r.text


@_REVIEW
def test_the_item_review_route_acts_on_the_pending_gate(client, gated):
    _new_thread(client, gated, label="question")
    r = client.post(f"/api/work-items/{gated}/review", json={"outcome": "comment"})
    assert r.status_code == 200 and r.json()["reply_agent"] is True


def test_a_gateless_comment_is_refused_when_nothing_ahead_can_read_it(client, repo, monkeypatch):
    """`gateless-comment-nothing-downstream-reads-is-refused`, at the API: an
    item forced onto its chain's forge-only tail (past the last gate and the
    last agent task) has nothing ahead that could ever read a thread.

    `KRAFT_FAKE_CLAUDE=slow` holds the walk at `spec`'s agent task -- long
    enough that the worktree exists (so `git rev-parse HEAD` in the route
    resolves) but no gate is ever requested (so `board._pending_gate` reads
    None on its own, with nothing to race)."""
    from support.api import _force_node, _poll_node_started, _post_default

    monkeypatch.setenv("KRAFT_FAKE_CLAUDE", "slow")
    monkeypatch.setenv("KRAFT_FAKE_CLAUDE_DELAY", "5")
    wid = _post_default(client, repo)
    _poll_node_started(client, wid, "spec")
    _force_node(wid, "merge", "needs_human")

    r = client.post(f"/api/work-items/{wid}/review", json={"outcome": "comment"})

    assert r.status_code == 409, r.text
    assert "nothing ahead in this chain will read these threads" in r.text
    assert client.get(f"/api/work-items/{wid}").json()["last_review_sha"] is None


# --- Task 6: request_changes without a gate ---------------------------------


def _target_thread(client, wid, node_id):
    """A thread that names its node directly, with no line range (a `body.node`-
    free `changes_target` lookup needs nothing else)."""
    return client.post(
        f"/api/work-items/{wid}/threads",
        json={"body": "fix this", "node_id": node_id},
    )


def _poll_node_started_n(client, wid, node_id, n, timeout=30):
    """Like `_poll_node_started`, but for the n-th `node_started` of `node_id`
    -- a rewind's target has already started once for real before the test
    forces the item elsewhere, so "it started" alone would pass immediately."""
    deadline = time.monotonic() + timeout
    seen = []
    while time.monotonic() < deadline:
        seen = client.get(f"/api/work-items/{wid}/events").json()
        count = sum(
            e["type"] == "node_started" and e["payload"]["node_id"] == node_id for e in seen
        )
        if count >= n:
            return seen
        time.sleep(0.02)
    raise AssertionError(f"{node_id} node_started x{n} not seen; got {[e['type'] for e in seen]}")


def _paused_before_the_gate(client, repo, monkeypatch, delay="5"):
    """A `review-early` item paused at `work_item_summary` -- `implementation`
    has already run for real -- well before `chain_review` is ever requested,
    so `board._pending_gate` reads None: exactly the gateless case Task 6
    covers. A *real* pause (not a forced status): `deps.task_is_live` must
    read False by the time this returns, or the retry/resume calls below
    would 409 on a walk "already running" against their own target."""
    wid = _held_at(
        client, repo, "work_item_summary", monkeypatch, delay=delay, chain_template="review-early"
    )
    r = client.post(f"/api/work-items/{wid}/pause")
    assert r.status_code == 200, r.text
    return wid


@_REVIEW
def test_request_changes_on_a_stopped_item_retries_at_the_target(client, repo, monkeypatch):
    wid = _paused_before_the_gate(client, repo, monkeypatch)
    _set_status(wid, "needs_human")  # a stop with no gate; nothing else claims it
    _target_thread(client, wid, "implementation")

    r = client.post(f"/api/work-items/{wid}/review", json={"outcome": "request_changes"})

    assert r.status_code == 200, r.text
    assert r.json()["action"] == "retried"
    assert r.json()["target"] == "implementation"
    _poll_node_started_n(client, wid, "implementation", 2)
    # Straight to the target: `retry_work_item` must itself rewrite a
    # path-less, non-restart `Retry` to the rewind's target -- not retry the
    # stopped node ("work_item_summary") first and let the walk's own
    # completion-honour point redirect it afterwards.
    events = client.get(f"/api/work-items/{wid}/events").json()
    resummary_starts = sum(
        e["type"] == "node_started" and e["payload"]["node_id"] == "work_item_summary"
        for e in events
    )
    assert resummary_starts == 1


@_REVIEW
def test_request_changes_never_resumes_a_paused_item(client, repo, monkeypatch):
    wid = _paused_before_the_gate(client, repo, monkeypatch)
    _target_thread(client, wid, "implementation")

    r = client.post(f"/api/work-items/{wid}/review", json={"outcome": "request_changes"})

    assert r.status_code == 200, r.text
    assert r.json()["action"] == "queued"
    body = client.get(f"/api/work-items/{wid}").json()
    assert body["status"] == "paused"
    assert body["pending_rewind"]["target"] == "implementation"


@_REVIEW
def test_a_pending_rewind_is_honoured_by_the_next_resume(client, repo, monkeypatch):
    wid = _paused_before_the_gate(client, repo, monkeypatch)
    _target_thread(client, wid, "implementation")
    r = client.post(f"/api/work-items/{wid}/review", json={"outcome": "request_changes"})
    assert r.status_code == 200, r.text

    r = client.post(f"/api/work-items/{wid}/resume", json={})
    assert r.status_code == 200, r.text
    _poll_node_started_n(client, wid, "implementation", 2)
    # Straight to the target, not by way of re-running the paused node first
    # and letting the walk's own completion-honour point catch it afterwards
    # (that would also produce a second "implementation" start, just later
    # and by the wrong mechanism -- `resume_work_item` must read the rewind
    # itself and pass its target as `start_index`).
    events = client.get(f"/api/work-items/{wid}/events").json()
    resummary_starts = sum(
        e["type"] == "node_started" and e["payload"]["node_id"] == "work_item_summary"
        for e in events
    )
    assert resummary_starts == 1


@_REVIEW
def test_request_changes_for_an_earlier_node_does_not_stop_the_running_one(
    client, repo, monkeypatch
):
    """Review Focus 1/2 at the API: a request_changes at an earlier node while
    a later one is running must not touch the running node at all -- it is
    only recorded as a pending rewind, honoured when that node completes
    (`walk.run_once`), never by pausing what is in flight."""
    _slow_at(monkeypatch, "work_item_summary")
    wid = _started(client, {"title": "t", "repo": str(repo), "chain_template": "review-early"})
    # Implementation already ran; the summary's own session is what a pause would find.
    _poll_node_started(client, wid, "work_item_summary", event="worker_session_started")
    _target_thread(client, wid, "implementation")

    r = client.post(f"/api/work-items/{wid}/review", json={"outcome": "request_changes"})

    assert r.status_code == 200, r.text
    assert r.json()["action"] == "queued"
    events = client.get(f"/api/work-items/{wid}/events").json()
    assert not any(e["type"] == "worker_session_paused" for e in events)
    body = client.get(f"/api/work-items/{wid}").json()
    assert body["pending_rewind"]["target"] == "implementation"


@_REVIEW
def test_request_changes_on_the_running_node_reruns_it(client, repo, monkeypatch):
    _slow_at(monkeypatch, "work_item_summary")
    wid = _started(client, {"title": "t", "repo": str(repo), "chain_template": "review-early"})
    _poll_node_started(client, wid, "work_item_summary", event="worker_session_started")

    r = client.post(
        f"/api/work-items/{wid}/review",
        json={"outcome": "request_changes", "node": "work_item_summary"},
    )

    assert r.status_code == 200, r.text
    assert r.json()["action"] == "rerun"
    events = client.get(f"/api/work-items/{wid}/events").json()
    types = [e["type"] for e in events]
    paused_at = next(i for i, t in enumerate(types) if t == "worker_session_paused")
    starts = [
        i
        for i, e in enumerate(events)
        if e["type"] == "node_started" and e["payload"]["node_id"] == "work_item_summary"
    ]
    assert len(starts) >= 2 and paused_at < starts[1]


@_REVIEW
def test_a_resume_that_fails_then_succeeds_on_retry_reports_success(client, repo, monkeypatch):
    """Task 6 / rerun branch: if the first `resume_work_item` raises after
    `pause_work_item` already landed but the best-effort retry actually
    succeeds, the item is genuinely running the rewind -- the route must
    report that success (200, action 'rerun') rather than re-raising the
    first call's failure and telling the caller a 409 refusal happened when
    it didn't (docstring: a refused action 'never actually landed', which
    cuts both ways -- a landed action must never be reported as refused)."""
    from fastapi import HTTPException

    from kraft.api.routes import review as review_routes

    _slow_at(monkeypatch, "work_item_summary")
    wid = _started(client, {"title": "t", "repo": str(repo), "chain_template": "review-early"})
    _poll_node_started(client, wid, "work_item_summary")

    real_resume = review_routes.lifecycle.resume_work_item
    calls = {"n": 0}

    async def _flaky_resume(wid, body, request):
        calls["n"] += 1
        if calls["n"] == 1:
            raise HTTPException(409, "max_concurrent slots busy")
        return await real_resume(wid, body, request)

    monkeypatch.setattr(review_routes.lifecycle, "resume_work_item", _flaky_resume)

    r = client.post(
        f"/api/work-items/{wid}/review",
        json={"outcome": "request_changes", "node": "work_item_summary"},
    )

    assert r.status_code == 200, r.text
    assert r.json()["action"] == "rerun"
    assert calls["n"] == 2  # the failed call, then the retry that landed
    body = client.get(f"/api/work-items/{wid}").json()
    assert body["status"] != "paused"
    assert body["last_review_sha"] is not None  # the review was recorded, not undone
    assert body["pending_rewind"] is None  # spent by the rerun's node_started
    events = client.get(f"/api/work-items/{wid}/events").json()
    starts = [
        i
        for i, e in enumerate(events)
        if e["type"] == "node_started" and e["payload"]["node_id"] == "work_item_summary"
    ]
    assert len(starts) >= 2  # the retry actually reran the node


@_REVIEW
def test_a_resume_that_fails_on_both_tries_in_the_rerun_branch_is_refused(
    client, repo, monkeypatch
):
    """Task 6 / rerun branch, the other half: if the best-effort retry also
    fails, the original failure must still be reported and nothing must be
    left behind for a later door to honour -- the rewind and review, unlike
    the pause (which a resume that keeps failing has no way to undo), never
    actually landed."""
    from fastapi import HTTPException

    from kraft.api.routes import review as review_routes

    _slow_at(monkeypatch, "work_item_summary")
    wid = _started(client, {"title": "t", "repo": str(repo), "chain_template": "review-early"})
    _poll_node_started(client, wid, "work_item_summary")

    calls = {"n": 0}

    async def _always_fails(wid, body, request):
        calls["n"] += 1
        raise HTTPException(409, "max_concurrent slots busy")

    monkeypatch.setattr(review_routes.lifecycle, "resume_work_item", _always_fails)

    r = client.post(
        f"/api/work-items/{wid}/review",
        json={"outcome": "request_changes", "node": "work_item_summary"},
    )

    assert r.status_code == 409, r.text
    assert calls["n"] == 2  # the failed call, then the failed retry
    body = client.get(f"/api/work-items/{wid}").json()
    assert body["last_review_sha"] is None
    assert body["pending_rewind"] is None


@_REVIEW
def test_a_refused_request_changes_records_nothing_and_cancels_the_rewind(
    client, repo, monkeypatch
):
    """Review Focus 4: the retry this route calls into 409s (a walk already
    running, say) -- nothing must be left behind for a later door to honour."""
    from fastapi import HTTPException

    from kraft import store
    from kraft.api.routes import review as review_routes

    async def _boom(wid, body, request):
        raise HTTPException(409, "a walk is already running for this work item")

    monkeypatch.setattr(review_routes.lifecycle, "retry_work_item", _boom)
    wid = _paused_before_the_gate(client, repo, monkeypatch)
    _set_status(wid, "needs_human")
    tid = _target_thread(client, wid, "implementation").json()["id"]

    r = client.post(f"/api/work-items/{wid}/review", json={"outcome": "request_changes"})

    assert r.status_code == 409, r.text
    body = client.get(f"/api/work-items/{wid}").json()
    assert body["last_review_sha"] is None
    assert body["pending_rewind"] is None
    db = client.app.state.db
    assert client.portal.call(db.read, lambda c: store.is_draft_thread(c, tid)) is True


@_REVIEW
def test_request_changes_to_a_later_node_is_400(client, repo, monkeypatch):
    wid = _paused_before_the_gate(client, repo, monkeypatch)

    r = client.post(
        f"/api/work-items/{wid}/review",
        json={"outcome": "request_changes", "node": "chain_review"},
    )

    assert r.status_code == 400, r.text
    assert client.get(f"/api/work-items/{wid}").json()["last_review_sha"] is None
