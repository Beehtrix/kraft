"""The board's `display_status` (B.1), `stop` detail (B.3/B.4) and `test_result`,
including B6's rate-limit fallback facts. A sibling of test_board.py."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

import pytest
from support.api import _seed_session
from support.harness import v1_chain

from kraft import events, store
from kraft import policy as policy_mod
from kraft.api.routes import board


@pytest.mark.parametrize(
    ("stored", "status", "gate", "payload", "want"),
    [
        (None, "active", None, None, None),
        (None, "completed", None, None, None),
        (None, "waiting", None, None, "wait"),
        (None, "rate_limited", None, None, "rate_limit"),
        (None, "needs_human", None, None, "failed"),
        ("cap", "needs_human", None, None, "cap"),
        (None, "needs_human", "plan", None, "gate"),
    ],
    ids=[
        "active-none",
        "completed-none",
        "waiting",
        "rate_limited",
        "legacy-needs_human-failed",
        "stored",
        "gate",
    ],
)
def test_stop_kind_for_a_row(stored, status, gate, payload, want):
    assert board._stop_kind(stored, status, gate, payload) == want


# ── display_status (B.1) ──────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("row", "stop_kind", "escalated", "pending_gate", "expected"),
    [
        # archived wins over everything, even a needs_human row that would
        # otherwise read as escalated or failed (rule 1 order).
        pytest.param(
            {"archived_at": "t", "status": "needs_human"},
            "failed",
            True,
            "g",
            "archived",
            id="archived-wins",
        ),
        pytest.param(
            {"archived_at": None, "status": "completed"}, None, False, None, "done", id="done"
        ),
        pytest.param(
            {"archived_at": None, "status": "abandoned"},
            None,
            False,
            None,
            "cancelled",
            id="cancelled",
        ),
        pytest.param(
            {"archived_at": None, "status": "paused"}, None, False, None, "paused", id="paused"
        ),
        pytest.param(
            {"archived_at": None, "status": "active"}, None, False, None, "running", id="running"
        ),
        pytest.param(
            {"archived_at": None, "status": "waiting"},
            None,
            False,
            None,
            "waiting",
            id="waiting-status",
        ),
        pytest.param(
            {"archived_at": None, "status": "rate_limited"},
            None,
            False,
            None,
            "waiting",
            id="rate-limited-status",
        ),
        # A pending gate wins over an escalation and a failing kind both.
        pytest.param(
            {"archived_at": None, "status": "needs_human"},
            "infra",
            True,
            "code_review",
            "needs_you",
            id="gate-wins",
        ),
        # An escalation wins over the kind grouping.
        pytest.param(
            {"archived_at": None, "status": "needs_human"},
            "infra",
            True,
            None,
            "escalated",
            id="escalated-wins",
        ),
        *[
            pytest.param(
                {"archived_at": None, "status": "needs_human"},
                k,
                False,
                None,
                "failed",
                id=f"kind-{k}",
            )
            for k in ("failed", "config", "infra")
        ],
        *[
            pytest.param(
                {"archived_at": None, "status": "needs_human"},
                k,
                False,
                None,
                "needs_you",
                id=f"kind-{k}",
            )
            for k in ("question", "cap", "budget", "conflict", "mr_closed", "stuck")
        ],
        pytest.param(
            {"archived_at": None, "status": "needs_human"},
            None,
            False,
            None,
            "needs_you",
            id="kind-null",
        ),
        # A live takeover lock (`taken_over` in the row) wins over all but archived.
        pytest.param(
            {"archived_at": None, "status": "paused", "taken_over": True},
            None,
            False,
            None,
            "taken_over",
            id="taken-over-paused",
        ),
        pytest.param(
            {"archived_at": None, "status": "needs_human", "taken_over": True},
            "stuck",
            True,
            None,
            "taken_over",
            id="taken-over-beats-escalated",
        ),
        pytest.param(
            {"archived_at": "t", "status": "paused", "taken_over": True},
            None,
            False,
            None,
            "archived",
            id="archived-beats-taken-over",
        ),
    ],
)
def test_display_status_branches(row, stop_kind, escalated, pending_gate, expected):
    """One case per branch of B.1 rule 1, plus the three ordering cases
    (archived-wins, gate-wins, escalated-wins) that prove the `if`s are
    checked in the stated order rather than independently."""
    row = dict(row)
    taken_over = row.pop("taken_over", False)
    got = board.display_status(row, stop_kind, escalated, pending_gate, taken_over=taken_over)
    assert got == expected


# ── stop (B.3/B.4) and B6's rate-limit facts ───────────────────────────────


def _run(fn) -> None:
    """Run a store writer directly against the orchestrator db -- like
    `_append`, but for a writer that needs more than one statement
    (`mark_needs_human`, `create_session`, ...) committed together."""
    conn = sqlite3.connect(Path(os.environ["KRAFT_RUN_DIR"]) / "orchestrator.db")
    conn.row_factory = sqlite3.Row
    try:
        fn(conn)
        conn.commit()
    finally:
        conn.close()


def _paused_item(client, repo, *, wid="w1", materialized_chain: str | None = None) -> str:
    """A work item with no chain run yet -- `store.create_work_item` directly,
    like the API's own create route, so a test can drive it onto a stop by
    hand rather than through a real walk."""
    _run(
        lambda c: store.create_work_item(
            c,
            id=wid,
            bead_id=None,
            title="t",
            repo=str(repo),
            chain_template="t",
            chain_definition="{}",
            status="paused",
            materialized_chain=materialized_chain,
        )
    )
    return wid


def test_stop_detail_needs_human(client, repo):
    """`stop` on a `needs_human` detail: `task`/`attempt` from the node's
    latest non-escalation session, `resume_at` null (no `retry_at` on a
    needs_human stop), `reason` and `facts` from the event."""
    wid = _paused_item(client, repo)
    _run(lambda c: store.load_chain(c, wid, "implement"))
    _seed_session(
        client, wid, session_id="s1", hook_point="implement.main.implement", node_id="implement"
    )
    _seed_session(
        client, wid, session_id="s2", hook_point="implement.main.implement", node_id="implement"
    )
    _run(lambda c: store.mark_needs_human(c, wid, "implement", "task failed", kind="failed"))

    body = client.get(f"/api/work-items/{wid}").json()
    assert body["display_status"] == "failed"
    assert body["stop"] == {
        "kind": "failed",
        "node": "implement",
        "task": "implement.main.implement",
        "attempt": 2,
        "resume_at": None,
        "reason": "task failed",
        "facts": {},
    }


@pytest.mark.parametrize(
    ("reason", "reentered"),
    [(None, False), ("waiting for gpu-box (full)", False), ("waiting for gpu-box (full)", True)],
    ids=["external-wait", "machine-wait-says-why", "machine-wait-ends-when-reentered"],
)
def test_stop_detail_waiting(client, repo, reason, reentered):
    wid = _paused_item(client, repo)
    _run(lambda c: store.load_chain(c, wid, "ci_poll"))
    _seed_session(client, wid, session_id="s1", hook_point="ci_poll.main.poll", node_id="ci_poll")
    _run(
        lambda c: store.mark_waiting(c, wid, "ci_poll", "2026-10-01T00:10:00+00:00", reason=reason)
    )
    if reentered:  # the wait scheduler's re-entry writes no event: the status ends the stop
        _run(lambda c: store.mark_reentered(c, wid))

    body = client.get(f"/api/work-items/{wid}").json()
    row = next(i for i in client.get("/api/work-items").json()["items"] if i["id"] == wid)
    if reentered:
        assert (body["stop"], body["stop_reason"], row["stop"]) == (None, None, None)
        return
    assert body["display_status"] == "waiting"
    assert body["stop"] == {
        "kind": "wait",
        "node": "ci_poll",
        "task": "ci_poll.main.poll",
        "attempt": 1,
        "resume_at": "2026-10-01T00:10:00+00:00",
        "reason": reason,
        "facts": {},
    }
    assert body["stop_reason"] == reason
    assert body["retry_at"] == body["stop"]["resume_at"]
    assert row["stop"]["reason"] == reason


def test_stop_detail_rate_limited(client, repo):
    wid = _paused_item(client, repo)
    _run(lambda c: store.load_chain(c, wid, "implement"))
    _seed_session(
        client, wid, session_id="s1", hook_point="implement.main.implement", node_id="implement"
    )
    _run(lambda c: store.mark_rate_limited(c, wid, "implement", "2026-10-01T00:05:00+00:00"))

    body = client.get(f"/api/work-items/{wid}").json()
    assert body["display_status"] == "waiting"
    stop = body["stop"]
    assert stop["kind"] == "rate_limit"
    assert stop["node"] == "implement"
    assert stop["task"] == "implement.main.implement"
    assert stop["attempt"] == 1
    assert stop["resume_at"] == "2026-10-01T00:05:00+00:00" == body["retry_at"]
    assert stop["facts"]["retries"] == {"count": 0, "cap": 5}
    assert "fallback" not in stop["facts"]  # no AgentTask to resolve: no chain was loaded


def _stopped_item(client, repo, wid="w1") -> str:
    wid = _paused_item(client, repo, wid=wid)
    _run(lambda c: store.load_chain(c, wid, "implement"))
    _run(lambda c: store.mark_needs_human(c, wid, "implement", "task failed", kind="failed"))
    return wid


def _escalation_turn(wid: str, session: str | None, status: str = "pending") -> None:
    """An `escalation_message` after the stop, and the turn's session (none
    yet when `session` is None) in `status`."""
    _run(lambda c: events.append(c, wid, "escalation_message", {"session_id": "e1", "thread": 1}))
    if session is None:
        return
    _seed_session(None, wid, session_id="e1", hook_point="escalation", node_id="implement")
    _run(
        lambda c: c.execute(
            "UPDATE worker_sessions SET status = ? WHERE work_item_id = ? AND id = 'e1'",
            (status, wid),
        )
    )


def _displays(client, wid: str) -> tuple[str, str]:
    """`display_status` on the detail and on the list: they must agree."""
    detail = client.get(f"/api/work-items/{wid}").json()["display_status"]
    row = next(i for i in client.get("/api/work-items").json()["items"] if i["id"] == wid)
    return detail, row["display_status"]


@pytest.mark.parametrize("status", ["pending", "running"])
def test_display_status_escalated_while_the_turn_is_working(client, repo, status):
    """An `escalation_message` after the stop turns it `escalated` -- even a
    kind that would otherwise read as `failed` (B.1 rule 1.5's check runs first)
    -- for as long as the turn's session is pending or running."""
    wid = _stopped_item(client, repo)
    _escalation_turn(wid, "e1", status)

    assert _displays(client, wid) == ("escalated", "escalated")


@pytest.mark.parametrize("status", ["failed", "done", "capped_out", "needs_context"])
def test_display_status_is_the_stops_own_once_the_escalation_turn_has_exited(client, repo, status):
    """An escalation whose agent has exited leaves nothing running: the item is
    back with the person, under the stop's own status, so it offers Retry
    (Kraft-9d8b2.48)."""
    wid = _stopped_item(client, repo)
    _escalation_turn(wid, "e1", status)

    assert _displays(client, wid) == ("failed", "failed")


def test_each_item_reads_its_own_escalation_turn_of_a_shared_session_id(client, repo):
    """A session id is unique only within its item: two items' turns may both
    be `e1`, and each item's badge, on the detail and the list, follows its
    own turn's session."""
    _escalation_turn(_stopped_item(client, repo, "w1"), "e1", "done")
    _escalation_turn(_stopped_item(client, repo, "w2"), "e1", "running")

    assert _displays(client, "w1") == ("failed", "failed")
    assert _displays(client, "w2") == ("escalated", "escalated")


def test_a_turn_with_no_session_row_yet_reads_escalated_only_while_it_is_new(client, repo):
    """The message is recorded before the turn launches, and the session row
    follows: a fresh message with no row is a turn starting; an old one is not."""
    wid = _stopped_item(client, repo)
    _escalation_turn(wid, None)
    assert _displays(client, wid) == ("escalated", "escalated")

    _run(
        lambda c: c.execute(
            "UPDATE events SET created_at = '2020-01-01T00:00:00+00:00' "
            "WHERE type = 'escalation_message'"
        )
    )
    assert _displays(client, wid) == ("failed", "failed")


def test_display_status_escalation_before_stop_does_not_count(client, repo):
    """An `escalation_message` from an *earlier*, already-superseded stop must
    not make a fresh stop read as escalated."""
    wid = _paused_item(client, repo)
    _run(lambda c: store.load_chain(c, wid, "implement"))
    _run(lambda c: events.append(c, wid, "escalation_message", {"session_id": "stale"}))
    _run(lambda c: store.mark_needs_human(c, wid, "implement", "task failed", kind="failed"))

    assert client.get(f"/api/work-items/{wid}").json()["display_status"] == "failed"


def test_list_display_status_and_stop_without_facts(client, repo):
    """The list carries `display_status` and a `stop` without `facts`,
    `task` or `attempt` -- it reads no sessions per row (B.4)."""
    wid = _paused_item(client, repo)
    _run(lambda c: store.load_chain(c, wid, "implement"))
    _seed_session(
        client, wid, session_id="s1", hook_point="implement.main.implement", node_id="implement"
    )
    _run(lambda c: store.mark_needs_human(c, wid, "implement", "task failed", kind="failed"))

    row = next(i for i in client.get("/api/work-items").json()["items"] if i["id"] == wid)
    assert row["display_status"] == "failed"
    assert row["stop"] == {
        "kind": "failed",
        "node": "implement",
        "resume_at": None,
        "reason": "task failed",
    }


def test_rate_limit_fallback_facts(client, repo):
    """B6: a rate-limited stop's `facts.fallback` is the stopped task's
    declared fallback list, and `fallback_allowed` the subset its resolved
    policy still permits -- the item's own policy override here, narrowed
    *after* the chain materialized (`MaterializedChain.policy_for`, the same
    resolution `fallback-never-escapes-allowed-harnesses` checks at lint)."""
    nodes = [
        {
            "id": "implement",
            "kind": "exec",
            "tasks": [
                {
                    "id": "implement",
                    "kind": "agent",
                    "harness": "codex",
                    "prompt": "Implement it.",
                    "fallback": [{"harness": "claude"}, {"harness": "gemini"}],
                }
            ],
        }
    ]
    chain = v1_chain(nodes, repo=repo)
    wid = _paused_item(client, repo, materialized_chain=chain.to_json())
    _run(lambda c: store.load_chain(c, wid, "implement"))
    _seed_session(
        client, wid, session_id="s1", hook_point="implement.main.implement", node_id="implement"
    )
    _run(lambda c: store.mark_rate_limited(c, wid, "implement", "2026-10-01T00:05:00+00:00"))
    override = policy_mod.WorkItemPolicy.model_validate({"allowed_harnesses": ["codex", "claude"]})
    _run(lambda c: store.set_policy_override(c, wid, override))

    facts = client.get(f"/api/work-items/{wid}").json()["stop"]["facts"]
    assert facts["fallback"] == ["claude", "gemini"]
    assert facts["fallback_allowed"] == ["claude"]


@pytest.mark.parametrize(
    ("status", "node", "expected"),
    [("waiting", "ci_poll", "wait"), ("rate_limited", "implement", "rate_limit")],
)
def test_stop_kind_falls_back_on_a_pre_migration_row(client, repo, status, node, expected):
    """A `waiting`/`rate_limited` row stopped before migration 44 (B1) carries
    no `stop_kind`; `stop.kind` on both the list and the detail falls back to
    what the status itself says."""
    wid = _paused_item(client, repo)
    _run(lambda c: store.load_chain(c, wid, node))
    if status == "waiting":
        _run(lambda c: store.mark_waiting(c, wid, node, "2026-10-01T00:10:00+00:00"))
    else:
        _run(lambda c: store.mark_rate_limited(c, wid, node, "2026-10-01T00:10:00+00:00"))
    _run(lambda c: c.execute("UPDATE work_items SET stop_kind = NULL WHERE id = ?", (wid,)))

    assert client.get(f"/api/work-items/{wid}").json()["stop"]["kind"] == expected
    row = next(i for i in client.get("/api/work-items").json()["items"] if i["id"] == wid)
    assert row["stop"]["kind"] == expected


@pytest.mark.parametrize(
    ("reason", "extra", "kind", "display"),
    [
        ("task failed in node implementation: implement [agent]", {}, "failed", "failed"),
        ("needs_context: which schema?", {}, "question", "needs_you"),
        (
            "verify.fix_loop exhausted after 3 fix cycle(s)",
            {"capped": {"cycles": 3, "attempts": 3}},
            "cap",
            "needs_you",
        ),
        (
            "budget cap reached",
            {"budget": {"scope": "usd", "spent_usd": 5.0, "cap_usd": 5.0}},
            "budget",
            "needs_you",
        ),
    ],
)
def test_a_needs_human_row_with_no_stop_kind_is_read_off_its_stop_event(
    client, repo, reason, extra, kind, display
):
    """A `needs_human` row stopped on 1.4.0 has no `stop_kind` (and its event no
    `kind`). It is never called a rate limit: the kind comes off the event, and
    `display_status` follows it, so a failed task reads `failed` on the list and
    the detail (Kraft-9d8b2.49)."""
    wid = _paused_item(client, repo)
    _run(lambda c: store.load_chain(c, wid, "implement"))
    _run(lambda c: store.mark_needs_human(c, wid, "implement", reason, kind="failed", **extra))
    _run(lambda c: c.execute("UPDATE work_items SET stop_kind = NULL WHERE id = ?", (wid,)))
    _run(
        lambda c: c.execute(
            "UPDATE events SET payload = json_remove(payload, '$.kind') "
            "WHERE type = 'work_item_needs_human'"
        )
    )

    detail = client.get(f"/api/work-items/{wid}").json()
    row = next(i for i in client.get("/api/work-items").json()["items"] if i["id"] == wid)
    assert (detail["stop"]["kind"], row["stop"]["kind"]) == (kind, kind)
    assert (detail["display_status"], row["display_status"]) == (display, display)


def _capped_item(client, repo, maxima: dict, limit: dict | None, listed: bool = False) -> dict:
    from support.harness import v1_resolved

    from kraft.policy import InstancePolicy, InstancePolicyInput
    from kraft.templates.environment import WorkItemTarget

    nodes = [
        {
            "id": "implement",
            "kind": "exec",
            "tasks": [{"id": "t", "kind": "subprocess", "command": "true"}],
        }
    ]
    chain = v1_resolved(nodes).materialize(
        target=WorkItemTarget.for_repository("target"),
        effective_policy=InstancePolicy.from_input(
            InstancePolicyInput.model_validate({"maxima": maxima})
        ),
    )
    wid = _paused_item(client, repo, materialized_chain=chain.to_json())
    _run(lambda c: store.mark_needs_human(c, wid, "implement", "capped", kind="cap", limit=limit))
    if listed:
        rows = client.get("/api/work-items").json()["items"]
        return next(i for i in rows if i["id"] == wid)["stop"]
    return client.get(f"/api/work-items/{wid}").json()["stop"]


@pytest.mark.parametrize(
    ("maxima", "limit", "maximum"),
    [
        pytest.param(
            {"max_attempts": 7},
            {"path": "implement", "key": "max_attempts", "value": 3},
            7,
            id="fix-loop-attempts",
        ),
        pytest.param(
            {"timeout_minutes": 90},
            {"path": "implement", "key": "timeout_minutes", "value": 30},
            90,
            id="fix-loop-wall-clock",
        ),
        pytest.param(
            {"work_item": {"time_cap_minutes": 300}},
            {"path": "", "key": "time_cap_minutes", "value": 60},
            300,
            id="work-item-cap",
        ),
        pytest.param(
            {"work_item": {"time_cap_minutes": 300}, "tasks": {"time_cap_minutes": 100}},
            {"path": "", "key": "time_cap_minutes", "value": 60},
            300,
            id="a-narrower-levels-maximum-does-not-bound-the-work-item",
        ),
        pytest.param(
            {}, {"path": "", "key": "total_time_cap_minutes", "value": 60}, None, id="no-maximum"
        ),
        pytest.param(
            {"work_item": {"budget_usd": 25}},
            {"path": "", "key": "budget_usd", "value": 5.0},
            25,
            id="budget-usd",
        ),
    ],
)
def test_a_cap_stop_names_the_limit_that_raises_it_with_the_administrator_maximum(
    client, repo, maxima, limit, maximum
):
    assert _capped_item(client, repo, maxima, limit)["limit"] == {**limit, "maximum": maximum}


def test_a_cap_stop_with_no_raisable_limit_has_no_limit_key(client, repo):
    assert "limit" not in _capped_item(client, repo, {}, None)


@pytest.mark.parametrize(
    ("limit", "raisable"),
    [
        pytest.param(
            {"path": "", "key": "time_cap_minutes", "value": 60}, True, id="work-item-cap"
        ),
        pytest.param(None, False, id="node-time-cap"),
    ],
)
def test_a_listed_cap_stop_says_whether_it_has_a_limit_to_raise(client, repo, limit, raisable):
    assert _capped_item(client, repo, {}, limit, listed=True).get("raisable", False) is raisable


@pytest.mark.parametrize(
    "budget",
    [
        {"scope": "work_item", "spent_usd": 5.0, "cap_usd": 5.0},
        {"scope": "daily", "spent_usd": 50.0, "cap_usd": 50.0},
        {
            "scope": "usd",
            "path": "implement",
            "spent_usd": 2.0,
            "cap_usd": 1.0,
            "unknown_launches": 0,
        },
        {"scope": "tokens", "path": "", "spent_tokens": 9, "cap_tokens": 8},
    ],
    ids=lambda b: b["scope"],
)
def test_a_budget_stop_names_the_cap_that_stopped_it(client, repo, budget):
    """`stop.scope` on the detail: `/budget/raise` takes only `work_item`, so a
    client offers that raise by it, not by guessing from the item's spend -- a
    node's `budget_usd` can stop an item that has also reached its own cap."""
    wid = _paused_item(client, repo)
    _run(lambda c: store.load_chain(c, wid, "implement"))
    _run(
        lambda c: store.mark_needs_human(
            c, wid, "implement", "budget", kind="budget", budget=budget
        )
    )
    assert client.get(f"/api/work-items/{wid}").json()["stop"]["scope"] == budget["scope"]


# ── test_result: the latest verification run's per-scope results ────────────

_VERIFY = [
    {
        "id": "verify",
        "kind": "exec",
        "tasks": [{"id": "t", "kind": "builtin", "ref": "kraft.verify_changed_test_scopes"}],
    }
]
_SCOPES = [
    {"paths": ["frontend/**"], "command": "fe-cmd"},
    {"paths": ["backend/**"], "command": "be-cmd"},
    {"paths": ["docs/**"], "command": "docs-cmd"},
]


def _exit_session(wid, sid, result, command, status, code, round=0, repository=None) -> None:
    result.with_suffix(".exit").write_text(f"{code}\n")
    _run(
        lambda c: store.create_session(
            c,
            id=sid,
            work_item_id=wid,
            node_id="verify",
            hook_point="verify.main.t",
            log_path="/l",
            result_path=str(result),
            head_sha="abc",
            command=command,
            round=round,
            repository=repository,
        )
    )
    _run(lambda c: store.session_exited(c, sid, status, work_item_id=wid))


def _verified_item(client, repo, tmp_path, runs: list[tuple[str, str, int]], **fields) -> str:
    """An item on the verify builtin whose latest run exited each `(command,
    status, exit code)` as one session, as the builtin leaves them."""
    from support.harness import connect_repo

    connect_repo(repo, **({"test_scopes": _SCOPES} | fields))
    wid = _paused_item(client, repo, materialized_chain=v1_chain(_VERIFY, repo=repo).to_json())
    _run(lambda c: store.load_chain(c, wid, "verify"))
    for i, run in enumerate(runs):
        _exit_session(wid, f"s{i}", tmp_path / f"s{i}.json", *run)
    return wid


@pytest.mark.parametrize(
    ("runs", "expected"),
    [
        pytest.param([], None, id="no-run"),
        pytest.param(
            [("fe-cmd", "done", 0), ("be-cmd", "done", 0), ("docs-cmd", "done", 0)],
            {
                "passed": True,
                "scopes": [
                    {"command": "fe-cmd", "scope": "frontend/**", "passed": True, "exit_code": 0},
                    {"command": "be-cmd", "scope": "backend/**", "passed": True, "exit_code": 0},
                    {"command": "docs-cmd", "scope": "docs/**", "passed": True, "exit_code": 0},
                ],
            },
            id="every-scope-passed",
        ),
        pytest.param(
            [("fe-cmd", "done", 0), ("be-cmd", "failed", 1), ("docs-cmd", "done", 0)],
            {
                "passed": False,
                "scopes": [
                    {"command": "fe-cmd", "scope": "frontend/**", "passed": True, "exit_code": 0},
                    {"command": "be-cmd", "scope": "backend/**", "passed": False, "exit_code": 1},
                    {"command": "docs-cmd", "scope": "docs/**", "passed": True, "exit_code": 0},
                ],
            },
            id="one-scope-failed",
        ),
        pytest.param(
            [("fe-cmd", "done", 0), ("be-cmd", "running", 0)],
            {
                "passed": True,
                "scopes": [
                    {"command": "fe-cmd", "scope": "frontend/**", "passed": True, "exit_code": 0}
                ],
            },
            id="a-scope-still-running-is-not-reported",
        ),
    ],
)
def test_detail_test_result(client, repo, tmp_path, runs, expected):
    wid = _verified_item(client, repo, tmp_path, runs)

    result = client.get(f"/api/work-items/{wid}").json()["test_result"]

    if expected is not None:
        for i, scope in enumerate(expected["scopes"]):
            scope["session_id"] = f"s{i}"
    assert result == expected


def test_detail_test_result_survives_an_unreadable_repos_yaml(client, repo, tmp_path):
    """The scope names come off `repos.yaml`; without it the detail still
    answers, with the results and no scope names."""
    import os

    wid = _verified_item(client, repo, tmp_path, [("fe-cmd", "failed", 2)])
    (Path(os.environ["KRAFT_CONFIG_DIR"]) / "repos.yaml").write_text("repos: [not, a, mapping")

    response = client.get(f"/api/work-items/{wid}")

    assert response.status_code == 200
    assert response.json()["test_result"] == {
        "passed": False,
        "scopes": [
            {
                "command": "fe-cmd",
                "scope": None,
                "passed": False,
                "exit_code": 2,
                "session_id": "s0",
            }
        ],
    }


@pytest.mark.parametrize(
    ("setup_status", "scopes"),
    [
        pytest.param("done", [("web-test", True)], id="a-passed-setup-is-not-a-scope"),
        pytest.param("failed", [("npm ci", False), ("web-test", True)], id="a-failed-setup-is"),
    ],
)
def test_detail_test_result_counts_an_area_setup_only_when_it_failed(
    client, repo, tmp_path, setup_status, scopes
):
    area = {
        "web": {
            "paths": ["web/**"],
            "setup": "npm ci",
            "verification": {"test_scopes": [{"paths": ["web/**"], "command": "web-test"}]},
        }
    }
    wid = _verified_item(
        client,
        repo,
        tmp_path,
        [("npm ci", setup_status, 0), ("web-test", "done", 0)],
        areas=area,
        test_scopes=None,
    )

    result = client.get(f"/api/work-items/{wid}").json()["test_result"]

    assert [(s["command"], s["passed"]) for s in result["scopes"]] == scopes
