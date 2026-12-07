"""The board: list, and the work item detail payload's read-only fields
(deferred findings, concerns, mr_ref, stop_reason, needs_context question,
steerable) and the SPA catch-all."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

import pytest
from support.api import (
    WALK_TIMEOUT,
    _force_node,
    _paused,
    _poll_events,
    _post_default,
    _seed_session,
    _set_status,
    _wait_for_status,
)
from support.api_board import _append, _seed_events, _seed_repo

from kraft import store


def test_list_work_items_shape_and_cursor(client, tmp_path):
    client.post(
        "/api/work-items",
        json={"autostart": True, "title": "make the failing test pass", "repo": str(tmp_path)},
    )
    body = client.get("/api/work-items").json()
    assert set(body) == {"items", "cursor"}
    assert isinstance(body["cursor"], int) and body["cursor"] > 0
    item = body["items"][0]
    assert set(item) >= {
        "id",
        "title",
        "repo",
        "status",
        "chain_template",
        "chain_definition",
        "current_node_id",
        "bead_id",
        "created_at",
        "updated_at",
    }
    assert isinstance(item["chain_definition"], dict)
    assert item["chain_definition"]["nodes"][0]["id"]


def test_list_work_items_empty(client):
    body = client.get("/api/work-items").json()
    assert body == {"items": [], "cursor": 0}


def test_spa_catchall_serves_index_when_dist_present(dist, client):
    assert "<title>kraft</title>" in client.get("/").text
    # browser deep-link on a client-side route -> index.html, regardless of
    # headers, because /work-items/<id> is not a real route: the catch-all
    # is all that's left to answer it.
    html = {"accept": "text/html,application/xhtml+xml"}
    assert "<title>kraft</title>" in client.get("/work-items/abc123", headers=html).text
    assert (
        "<title>kraft</title>"
        in client.get("/work-items/abc123", headers={"accept": "application/json"}).text
    )
    # a genuine 404 under /api/ is always JSON, even from a browser
    # navigation — that prefix is unambiguous, no header can turn it HTML
    r = client.get("/api/work-items/abc123", headers=html)
    assert r.status_code == 404
    assert "detail" in r.json()
    r = client.get("/api/worker-sessions/does-not-exist/log", headers=html)
    assert r.status_code == 404
    assert "detail" in r.json()
    # a bad /api/ path with no matching route at all is also a plain JSON
    # 404, not the shell
    r = client.get("/api/nope", headers=html)
    assert r.status_code == 404
    assert "detail" in r.json()
    # real asset -> that file
    assert client.get("/assets/app.js").text == "console.log(1)"
    # real API routes work
    assert client.get("/api/health").json()["status"] in ("ok", "degraded")
    assert client.get("/api/work-items").json() == {"items": [], "cursor": 0}
    # a forged browser-navigation header on /api/ does nothing: that prefix
    # is unambiguous, so it still answers with real JSON, not the shell
    nav = {"sec-fetch-dest": "document"}
    assert client.get("/api/work-items", headers=nav).json() == {"items": [], "cursor": 0}
    assert client.get("/api/health", headers=nav).json()["status"] in ("ok", "degraded")
    # the same header on a client-side route still fast-paths to the shell,
    # with cache headers so a refresh can't be answered from a stale cache
    shell = client.get("/work-items/abc123", headers=nav)
    assert "<title>kraft</title>" in shell.text
    assert shell.headers["cache-control"] == "no-store"
    assert shell.headers["vary"] == "sec-fetch-dest"


@pytest.mark.parametrize(
    "path",
    ["../secret", "../../etc/passwd", "/etc/passwd", "//etc/passwd", "assets/../../secret"],
)
def test_spa_catchall_never_serves_files_outside_dist(dist, client, tmp_path, path):
    (tmp_path / "secret").write_text("TOP SECRET")
    r = client.get(f"/{path}")
    assert r.status_code == 200
    assert "TOP SECRET" not in r.text
    assert "<title>kraft</title>" in r.text


@pytest.mark.api_client(env={"KRAFT_FRONTEND_DIST": "/nonexistent/kraft-dist"})
def test_spa_catchall_404s_when_dist_absent(client):
    assert client.get("/some/spa/route").status_code == 404
    assert client.get("/api/health").status_code == 200


def test_list_hides_abandoned_items(client, repo):
    wid = _post_default(client, repo)
    _poll_events(client, wid, "gate_requested")
    _set_status(wid, "paused")
    client.post(f"/api/work-items/{wid}/abandon", json={"reason": "test"})

    visible = client.get("/api/work-items").json()["items"]
    everything = client.get("/api/work-items?include_abandoned=true").json()["items"]

    assert wid not in [i["id"] for i in visible]
    assert wid in [i["id"] for i in everything]


@pytest.mark.parametrize("in_place", [False, True], ids=["worktree", "in-place"])
def test_an_item_says_whether_it_runs_in_the_checkout(client, repo, in_place):
    """In place, the board and the item page mark the item, its folder is the
    repo, and its head is its branch's tip even while the person's checkout is
    on another branch."""
    from support.harness import commit_all, git

    wid = _paused(client, repo, in_place=in_place)
    listed = next(i for i in client.get("/api/work-items").json()["items"] if i["id"] == wid)
    git(repo, "checkout", "-q", "-b", listed["branch"])
    tip = commit_all(repo, "the item's commit")
    git(repo, "checkout", "-q", "main")

    detail = client.get(f"/api/work-items/{wid}").json()

    assert listed["in_place"] is detail["in_place"] is in_place
    assert (detail["worktree_path"] == str(repo)) is in_place
    assert detail["head_sha"] == (tip if in_place else None)


def test_deferred_minor_findings_reach_the_detail_payload(client, repo):
    wid = client.post(
        "/api/work-items",
        json={"autostart": True, "repo": str(repo), "title": "t", "chain_template": "quick-task"},
    ).json()["id"]
    nit = {
        "severity": "minor",
        "message": "naming nit",
        "file": "a.py",
        "line": 3,
        "source_plugin": "fake",
    }
    real = {
        "severity": "important",
        "message": "real",
        "file": "a.py",
        "line": 9,
        "source_plugin": "fake",
    }
    payload = {"node_id": "review", "cycle": 0, "findings": [nit, real], "fingerprints": []}
    # twice: the roll-up must deduplicate by fingerprint
    _seed_events(client, wid, [payload, payload])

    body = client.get(f"/api/work-items/{wid}").json()
    assert [f["message"] for f in body["deferred_findings"]] == ["naming nit"]


def _seed_escalation_session(client, wid, *, session_id, thread, status="done"):
    """Write an escalation `worker_sessions` row directly with an explicit
    `thread` and a terminal status -- same reasoning as `_seed_session`, but
    this test needs several rows spread across threads, not the one
    `store.create_session` default `_seed_session` gives."""
    db_path = Path(os.environ["KRAFT_RUN_DIR"]) / "orchestrator.db"
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        store.create_session(
            conn,
            id=session_id,
            work_item_id=wid,
            node_id="implementation",
            hook_point="escalation",
            log_path=f"/tmp/{session_id}.log",
            result_path=f"/tmp/{session_id}.json",
            thread=thread,
        )
        store.session_exited(conn, session_id, status, work_item_id=wid)
        conn.commit()
    finally:
        conn.close()


def test_get_work_item_includes_escalation_threads(client, repo):
    """Kraft-dkb6g: `escalation_threads` projects one entry per thread,
    oldest first, with the shape the UI reads (`thread`, `session_id`,
    `turns`, `started_at`, `ended_at`, `status`)."""
    wid = client.post(
        "/api/work-items",
        json={"autostart": True, "repo": str(repo), "title": "t", "chain_template": "quick-task"},
    ).json()["id"]
    _seed_escalation_session(client, wid, session_id="e1", thread=1, status="done")
    _seed_escalation_session(client, wid, session_id="e2", thread=1, status="done")
    _seed_escalation_session(client, wid, session_id="e3", thread=2, status="needs_context")

    body = client.get(f"/api/work-items/{wid}").json()
    threads = body["escalation_threads"]
    assert [t["thread"] for t in threads] == [1, 2]
    assert [t["turns"] for t in threads] == [2, 1]
    assert threads[0]["session_id"] == "e2"
    assert threads[1]["session_id"] == "e3"
    assert threads[1]["status"] == "needs_context"
    assert threads[0]["started_at"] and threads[0]["ended_at"]


def test_get_work_item_survives_an_invalid_policy(client, repo):
    """startup.py sets app.state.policy to None on a PolicyError; the detail
    route must fall back to NO_BUDGET like every other st.policy reader
    instead of raising AttributeError on st.policy.budget."""
    wid = client.post(
        "/api/work-items",
        json={"autostart": True, "repo": str(repo), "title": "t", "chain_template": "quick-task"},
    ).json()["id"]
    client.app.state.policy = None

    resp = client.get(f"/api/work-items/{wid}")
    assert resp.status_code == 200
    assert resp.json()["id"] == wid


_UNFLAGGED = (
    "An agent resolved a rebase conflict in node `rebase` since a person last approved "
    "this review, and the review has no document Kraft could name it in: look at what "
    "it changed."
)


@pytest.mark.parametrize(
    ("seeded", "concerns"),
    [
        (
            [
                (
                    "worker_session_exited",
                    {"session_id": "s1", "status": "done_with_concerns", "concerns": "untested"},
                )
            ],
            ["untested"],
        ),
        (
            [
                ("gate_requested", {"gate": "final_review", "unflagged_conflicts": ["verify"]}),
                ("gate_requested", {"gate": "final_review", "unflagged_conflicts": ["rebase"]}),
            ],
            [_UNFLAGGED],
        ),
        (
            [
                ("gate_requested", {"gate": "final_review", "unflagged_conflicts": ["rebase"]}),
                ("gate_requested", {"gate": "final_review"}),
            ],
            [],
        ),
        (
            [
                ("gate_requested", {"gate": "final_review", "unflagged_conflicts": ["rebase"]}),
                ("gate_superseded", {"gate": "final_review"}),
            ],
            [],
        ),
    ],
    ids=[
        "a-sessions-concern",
        "a-resolution-the-review-could-not-name",
        "named-since",
        "no-longer-waiting-at-that-gate",
    ],
)
def test_concerns_reach_the_detail_payload(client, repo, seeded, concerns):
    """`done_with_concerns` text rides `worker_session_exited` (written by
    adapters.subprocess.run_task at session exit) — read from the event log,
    the same shape as `deferred_findings`, one entry per session that reported
    a concern. Kraft's own joins them: the newest gate request's resolved
    conflicts its document could not name, while the item still waits there
    (Kraft-ikp81)."""
    wid = client.post(
        "/api/work-items",
        json={"autostart": True, "repo": str(repo), "title": "t", "chain_template": "default"},
    ).json()["id"]
    for kind, payload in seeded:
        _seed_events(client, wid, [payload], event_type=kind)

    body = client.get(f"/api/work-items/{wid}").json()
    assert body["concerns"] == concerns


def test_gate_rounds_reach_the_detail_payload(client, repo):
    """Every round of a gate rides the detail (`store.gate_rounds`), read from
    the events table, so a gate sent back and asked again keeps its first
    round and its note."""
    wid = client.post(
        "/api/work-items",
        json={"autostart": True, "repo": str(repo), "title": "t", "chain_template": "quick-task"},
    ).json()["id"]
    _seed_events(client, wid, [{"gate": "plan_approval"}], event_type="gate_requested")
    _seed_events(
        client,
        wid,
        [{"gate": "plan_approval", "note": "redo", "node": "plan", "by": "human"}],
        event_type="gate_rejected",
    )

    first = client.get(f"/api/work-items/{wid}").json()["gate_rounds"]["plan_approval"][0]
    assert (first["outcome"], first["note"]) == ("rejected", "redo")


def test_mr_ref_reaches_the_detail_payload(client, repo):
    """A single-repo item gets no `work_item_repos` row (`repos_for`), so
    `mr_opened` (Kraft-d2sq) is the only place its merge request lives --
    the detail screen's "Open MR" link reads it from here."""
    wid = client.post(
        "/api/work-items",
        json={"autostart": True, "repo": str(repo), "title": "t", "chain_template": "quick-task"},
    ).json()["id"]
    assert client.get(f"/api/work-items/{wid}").json()["mr_ref"] is None

    _seed_events(
        client,
        wid,
        [{"number": 12, "url": "https://forge.example/mr/12"}],
        event_type="mr_opened",
    )
    body = client.get(f"/api/work-items/{wid}").json()
    assert body["mr_ref"] == {"number": 12, "url": "https://forge.example/mr/12"}

    # A retry that reuses the MR logs a fresh event -- the latest one wins,
    # not the first-open URL for a branch since force-pushed.
    _seed_events(
        client,
        wid,
        [{"number": 12, "url": "https://forge.example/mr/12?refresh"}],
        event_type="mr_opened",
    )
    body = client.get(f"/api/work-items/{wid}").json()
    assert body["mr_ref"]["url"] == "https://forge.example/mr/12?refresh"


@pytest.mark.parametrize(
    "root_mr, expected",
    [(None, None), ({"number": 2, "url": "https://forge.example/mr/2"}, 2)],
    ids=["root-has-none", "root-has-one"],
)
def test_mr_ref_on_a_multi_repo_item_is_the_root_row_s_own(client, repo, root_mr, expected):
    """A multi-repo item's `open_mr` node emits one `mr_opened` per target
    repo with no repo identifier in the payload -- the latest one is as
    likely to be a submodule's as the root's, so it is never read. The root's
    own row records its merge request (Kraft-mjsf); with none there, there is
    no one merge request to link."""
    wid = client.post(
        "/api/work-items",
        json={"autostart": True, "repo": str(repo), "title": "t", "chain_template": "quick-task"},
    ).json()["id"]
    member_mr = {"number": 1, "url": "https://forge.example/mr/1"}
    _seed_repo(client, wid, repo_path="/wt/pkg", role="submodule", merge_rank=0, mr_ref=member_mr)
    _seed_repo(client, wid, repo_path="/wt", role="root", merge_rank=1, mr_ref=root_mr)
    _seed_events(
        client,
        wid,
        [{"number": 3, "url": "https://forge.example/mr/3"}],
        event_type="mr_opened",
    )
    mr_ref = client.get(f"/api/work-items/{wid}").json()["mr_ref"]
    assert (mr_ref or {}).get("number") == expected


def test_stop_reason_reaches_the_detail_payload(client, repo):
    """Kraft-esc: the screen has to tell a loop escalation from a crash that
    happened to stop the item on a fix-loop node, and the reason is the only
    thing that distinguishes them."""
    wid = client.post(
        "/api/work-items",
        json={"autostart": True, "repo": str(repo), "title": "t", "chain_template": "quick-task"},
    ).json()["id"]
    assert client.get(f"/api/work-items/{wid}").json()["stop_reason"] is None

    _seed_events(
        client,
        wid,
        [{"node_id": "verify", "reason": "executor crashed: RuntimeError('boom')"}],
        event_type="work_item_needs_human",
    )
    body = client.get(f"/api/work-items/{wid}").json()
    assert body["stop_reason"] == "executor crashed: RuntimeError('boom')"


def test_concerns_stop_at_the_gate_that_answered_them(client, repo):
    """Kraft-ub2: a concern belongs to the *next* gate. Once a gate is resolved,
    concerns raised before it must not be re-posed at every later gate — only
    what a session reported since then."""
    wid = client.post(
        "/api/work-items",
        json={"autostart": True, "repo": str(repo), "title": "t", "chain_template": "quick-task"},
    ).json()["id"]
    _seed_events(
        client,
        wid,
        [{"session_id": "s1", "status": "done_with_concerns", "concerns": "old worry"}],
        event_type="worker_session_exited",
    )
    _seed_events(client, wid, [{"gate": "spec_approval"}], event_type="gate_approved")
    assert client.get(f"/api/work-items/{wid}").json()["concerns"] == []

    _seed_events(
        client,
        wid,
        [{"session_id": "s2", "status": "done_with_concerns", "concerns": "new worry"}],
        event_type="worker_session_exited",
    )
    assert client.get(f"/api/work-items/{wid}").json()["concerns"] == ["new worry"]


def test_concerns_excludes_the_judges_own_reasoning(client, repo):
    """JUDGE_PROMPT/SKILL.md require the judge to write `concerns` on every
    verdict, including a plain `continue`. Without the same `worker_sessions`
    join `walk._diagnosis_bundle` uses to skip the judge's own sessions, that
    routine reasoning would show up here as a concern the human owes an
    answer for."""
    wid = client.post(
        "/api/work-items",
        json={"repo": str(repo), "title": "t", "chain_template": "default", "autostart": False},
    ).json()["id"]
    _seed_session(client, wid, session_id="measure-1", hook_point="verification.tests.check")
    _seed_session(
        client, wid, session_id="judge-1", hook_point="merge_request_feedback.fix_loop.judge"
    )
    _seed_events(
        client,
        wid,
        [
            {
                "session_id": "measure-1",
                "status": "done_with_concerns",
                "concerns": "flaky under load",
            }
        ],
        event_type="worker_session_exited",
    )
    _seed_events(
        client,
        wid,
        [{"session_id": "judge-1", "status": "continue", "concerns": "judge's own reasoning"}],
        event_type="worker_session_exited",
    )

    body = client.get(f"/api/work-items/{wid}").json()
    assert body["concerns"] == ["flaky under load"]


def test_needs_context_question_reaches_the_detail_payload(client, repo, monkeypatch):
    """The agent's question, end to end: fake-claude writes it to the result
    file, the executor folds it into the `needs_context: <question>` reason
    on `work_item_needs_human`, and the detail endpoint reads it back from
    that reason — without ever reading `result_path` off disk itself."""
    monkeypatch.setenv("KRAFT_FAKE_CLAUDE_STATUS", "needs_context")
    monkeypatch.setenv("KRAFT_FAKE_CLAUDE_QUESTION", "which repo does this target?")
    wid = client.post(
        "/api/work-items",
        json={
            "autostart": True,
            "repo": str(repo),
            "title": "needs a decision",
            "chain_template": "quick-task",
        },
    ).json()["id"]
    body = _wait_for_status(client, wid, "needs_human")
    assert body["needs_context_question"] == "which repo does this target?"


def test_needs_context_question_does_not_resurface_a_stale_answer(client, repo):
    """A second `needs_context` stop whose result file omitted `question`
    (the fallback kraft.executor.dispatch.needs_context_question uses is folded into the
    reason as `"(no question given)"`) must show that fallback, not an
    earlier stop's already-answered question — the bug an unbounded scan of
    `worker_session_exited.question` events would have produced."""
    wid = client.post(
        "/api/work-items",
        json={"autostart": True, "repo": str(repo), "title": "t", "chain_template": "quick-task"},
    ).json()["id"]
    _seed_events(
        client,
        wid,
        [
            {"node_id": "implementation", "reason": "needs_context: which db?"},
            {"node_id": "implementation", "reason": "needs_context: (no question given)"},
        ],
        event_type="work_item_needs_human",
    )

    body = client.get(f"/api/work-items/{wid}").json()
    assert body["needs_context_question"] == "(no question given)"


def test_work_item_detail_reports_steerable_per_current_node(client, repo):
    """Kraft-bz9b: the detail screen drops its steer box on `steerable: false`
    rather than offer text `retry` would 409 on. `post_merge_ci`, not
    `open_mr` (Kraft-cbr): `mr_checks` right after `open_mr` now carries
    `fix_loop`, so a steer given there could reach it, and `merge`'s
    `on_merge_rejected` repair is an agent; `post_merge_ci` is the chain's last
    node and forge-kind with no handler, so nothing downstream can ever steer."""
    wid = _post_default(client, repo)

    _force_node(wid, "merge", "needs_human")
    assert client.get(f"/api/work-items/{wid}").json()["steerable"] is True

    _force_node(wid, "post_merge_ci", "needs_human")
    assert client.get(f"/api/work-items/{wid}").json()["steerable"] is False

    _force_node(wid, "implementation", "needs_human")
    assert client.get(f"/api/work-items/{wid}").json()["steerable"] is True


def test_work_item_usage_rollup_is_captured_from_the_agent_envelope(client, repo):
    """The whole capture path in one go: the agent reports tokens on its final
    envelope, the adapter prices and stores them, and GET /work-items/{id}
    rolls them up per node and per item."""
    wid = client.post(
        "/api/work-items",
        json={
            "autostart": True,
            "repo": str(repo),
            "title": "make it pass",
            "chain_template": "quick-task",
        },
    ).json()["id"]
    _poll_events(client, wid, "work_item_completed", timeout=WALK_TIMEOUT)

    usage = client.get(f"/api/work-items/{wid}").json()["usage"]
    impl = next(n for n in usage["by_node"] if n["node"] == "implementation")
    # 1000 uncached input, 500 cache-read, 200 output, each apart (Ruling 211)
    kinds = ("tokens_in", "tokens_cache_write", "tokens_cache_read", "tokens_out")
    assert [impl[k] for k in kinds] == [1000, 0, 500, 200]
    assert impl["split_complete"] is True
    # cost is the agent's own number, carried through untouched
    assert impl["cost_usd"] == pytest.approx(0.035)
    assert impl["cost_complete"] is True
    assert impl["wall_ms"] is not None and impl["rounds"] == 1

    # the non-agent node ran but reports no tokens — that is not a hole in
    # the billing, and must not make the total read as a floor. (V1
    # quick-task has no `env_setup` node; `verify` is the non-agent one.)
    verify = next(n for n in usage["by_node"] if n["node"] == "verify")
    assert verify["tokens_in"] == 0
    assert verify["cost_complete"] is True

    assert usage["total"]["tokens_in"] == impl["tokens_in"]
    assert usage["total"]["cost_usd"] == pytest.approx(0.035)
    assert usage["total"]["cost_complete"] is True


def test_judge_stop_note_reaches_the_detail_payload(client, repo):
    wid = client.post(
        "/api/work-items",
        json={"autostart": True, "repo": str(repo), "title": "t", "chain_template": "quick-task"},
    ).json()["id"]
    finding = {
        "severity": "important",
        "message": "still broken",
        "file": "a.py",
        "line": 4,
        "source_plugin": "on.check",
    }
    continued = {
        "node_id": "verify",
        "cycle": 1,
        "verdict": "continue",
        "reasoning": "shrinking, worth another cycle",
        "findings": [finding],
    }
    downgraded = {
        "node_id": "verify",
        "cycle": 2,
        "verdict": "stop_downgrade",
        "reasoning": "real but not worth chasing further",
        "findings": [finding],
    }
    _seed_events(client, wid, [continued, downgraded], event_type="judge_verdict")

    body = client.get(f"/api/work-items/{wid}").json()
    assert len(body["judge_stop_note"]) == 1  # only the stop_downgrade verdict
    note = body["judge_stop_note"][0]
    assert note["node_id"] == "verify"
    assert note["reasoning"] == "real but not worth chasing further"
    assert [f["message"] for f in note["findings"]] == ["still broken"]


def test_judge_stop_note_stops_at_the_last_resolved_gate(client, repo):
    """A note the human already saw at the gate they approved must not be
    re-posed at every later gate — the same Kraft-ub2 boundary `_concerns`
    keeps."""
    wid = client.post(
        "/api/work-items",
        json={"autostart": True, "repo": str(repo), "title": "t", "chain_template": "quick-task"},
    ).json()["id"]
    finding = {
        "severity": "important",
        "message": "still broken",
        "file": "a.py",
        "line": 4,
        "source_plugin": "on.check",
    }
    answered = {
        "node_id": "verify",
        "cycle": 2,
        "verdict": "stop_downgrade",
        "reasoning": "the human already approved this one",
        "findings": [finding],
    }
    _seed_events(client, wid, [answered], event_type="judge_verdict")
    _seed_events(client, wid, [{"gate": "human_review_approval"}], event_type="gate_approved")

    assert client.get(f"/api/work-items/{wid}").json()["judge_stop_note"] == []

    later = dict(answered, node_id="mr_checks", reasoning="new, after the gate")
    _seed_events(client, wid, [later], event_type="judge_verdict")
    notes = client.get(f"/api/work-items/{wid}").json()["judge_stop_note"]
    assert [n["reasoning"] for n in notes] == ["new, after the gate"]


@pytest.mark.parametrize(
    ("node", "steerable"),
    [("implementation", True), ("merge", False)],
    ids=["an-agent-task-follows", "a-forge-only-tail"],
)
async def test_steerable_is_answered_off_the_v1_snapshot(item_on, repo, node, steerable):
    """Kraft-bz9b on a V1 row. `chain_definition` is `"{}"` now, so a reader
    that still looked there would either 500 on a missing `nodes` key or fail
    open for every item -- offering a steer box on a node whose remaining chain
    runs no agent at all, and then 409ing the text. Both ends of the answer
    are pinned: a node with an agent task after it is steerable, one whose
    tail is forge-only is not."""
    from support.harness import v1_chain

    from kraft.api.routes import lifecycle

    chain = v1_chain(
        [
            {
                "id": "implementation",
                "kind": "exec",
                "tasks": [{"id": "build", "kind": "subprocess", "command": "true"}],
            },
            {
                "id": "review",
                "kind": "exec",
                "tasks": [{"id": "look", "kind": "agent", "harness": "fake", "prompt": "review"}],
            },
            {
                "id": "merge",
                "kind": "exec",
                "tasks": [{"id": "go", "kind": "forge", "target": "mr.merge"}],
            },
        ],
        repo=repo,
    )
    it = await item_on(chain, node)
    assert lifecycle.steer_reachable(it.row()) is steerable


def test_a_legacy_row_is_never_steerable():
    """Kraft-z07kv. A row the legacy loader filed has no materialized chain,
    and no V1 walk can run it (`walk.chain_of` raises), so nothing on it will
    ever read a steer -- even at a node whose legacy chain named an agent hook.
    Offering the steer box there takes text that is then dropped."""
    import json

    from kraft.api.routes import lifecycle

    legacy = {
        "nodes": [
            {"id": "implementation", "tasks": ["on.implementation.start"], "gate_after": None}
        ]
    }
    row = {
        "current_node_id": "implementation",
        "materialized_chain": None,
        "run_chain": None,
        "chain_definition": json.dumps(legacy),
    }
    assert lifecycle.steer_reachable(row) is False


def test_a_v1_item_lists_and_renders_its_chain_nodes(client, repo):
    """H1's other half. `chain_definition` is `"{}"` on a V1 row, and the board
    draws its stage bar and names the current node from
    `chain_definition.nodes` -- so the raw column made every board row blank
    and `PeekPane`/`Board`'s unguarded `.nodes` a crash. Both the list and the
    detail route project the frozen snapshot into the same envelope instead, so
    the board is *correct* for a V1 item and not merely non-crashing.

    A V1 gate node reports **itself** under `gate_after`, and carries
    `kind: "gate"` beside it. Eleven SPA consumers ask one of three questions of
    `gate_after` -- is this a gate, what is it called, which node owns gate X --
    and for a gate node the answer to all three is its own id: a V1 gate is
    where its own document lives. Leaving the field null answered all three with
    "this chain has no gates", which is why `ItemCard.gateNodeId` returned null
    for every V1 item and the gate's document door disappeared.
    """
    created = client.post(
        "/api/work-items",
        json={"title": "t", "repo": str(repo), "chain_template": "default", "autostart": False},
    ).json()
    wid = created["id"]

    listed = next(i for i in client.get("/api/work-items").json()["items"] if i["id"] == wid)
    detail = client.get(f"/api/work-items/{wid}").json()

    for payload in (listed, detail):
        nodes = payload["chain_definition"]["nodes"]
        assert [n["id"] for n in nodes[:2]] == ["spec", "spec_approval"]
        assert nodes[0]["kind"] == "exec" and nodes[1]["kind"] == "gate"
        # A gate declares no execution shape; an exec node's tasks are
        # canonical paths, which is what V1 has instead of hook names.
        assert nodes[0]["tasks"] == ["spec.main.author"] and nodes[1]["tasks"] == []
        assert nodes[0]["gate_after"] is None, "an exec node is not a gate"
        assert nodes[1]["gate_after"] == "spec_approval"
        assert nodes[1]["reject_to"] == "spec"
        # `gateNodeId`'s question -- "which node owns gate `spec_approval`"
        # -- resolves, which is the door to the gate's document.
        assert [n["id"] for n in nodes if n["gate_after"] == "spec_approval"] == ["spec_approval"]
        # The fields the Config tab renders, where a blank reads as
        # "not configured": the fix-loop *cap key*, and whether the gate
        # declares a reviewing task.
        verification = next(n for n in nodes if n["id"] == "verification")
        assert verification["fix_loop"] == "verification.fix_loop"
        assert verification["steps"] == [
            ["verification.tests.test_changed_scopes"],
            ["verification.review.code_review"],
        ]
        assert nodes[1]["auto_escalate"] is True
        assert payload["chain_definition"]["template_id"] == "default"

    # And the third door: `POST /work-items`' own 201 body, which only
    # carries a chain on the autostart branch. It shipped the raw column, so
    # `kraft item create --json` printed a chain with no nodes.
    started = client.post(
        "/api/work-items",
        json={"autostart": True, "title": "t2", "repo": str(repo), "chain_template": "default"},
    ).json()
    assert [n["id"] for n in started["chain_definition"]["nodes"][:2]] == [
        "spec",
        "spec_approval",
    ]
    assert started["current_node_id"] == "spec"


def test_a_card_marks_an_item_whose_last_launch_ran_on_a_fallback(client, tmp_path):
    """`every-fallback-switch-is-logged`: the board card carries the switch
    while the item's latest launch is the fallback's, and drops it once a
    later launch starts. The detail carries the same `fallback`."""
    wid = client.post(
        "/api/work-items", json={"autostart": True, "title": "t", "repo": str(tmp_path)}
    ).json()["id"]
    _set_status(wid, "paused")  # keep the executor off this item

    def card():
        listed = next(i for i in client.get("/api/work-items").json()["items"] if i["id"] == wid)
        assert client.get(f"/api/work-items/{wid}").json()["fallback"] == listed["fallback"]
        return listed

    assert card()["fallback"] is None
    switch = {
        "node_id": "n",
        "task": "n.main.t",
        "from": {"harness": "claude", "model": "opus", "effort": None},
        "to": {"harness": "codex", "model": "gpt-5.6-sol", "effort": None},
        "reason": "rate_limit_hit",
        "resets_at_iso": "2026-09-22T13:40:00+00:00",
        "session_id": "s2",
        "override_not_carried": False,
    }
    _append(wid, "worker_session_started", {"session_id": "s1", "node_id": "n"})
    _append(wid, "launch_fallback", switch)
    _append(wid, "worker_session_started", {"session_id": "s2", "node_id": "n"})
    assert card()["fallback"] == switch

    _append(wid, "worker_session_started", {"session_id": "s3", "node_id": "m"})
    assert card()["fallback"] is None
