"""GET /analytics: the aggregates behind design 6b."""

from __future__ import annotations

from datetime import timedelta

import pytest
from support.analytics import NOW, _at, _event, _item, _session

from kraft import analytics, db
from kraft.usage import Usage


def _fixture(path):
    conn = db._connect(path)
    db.migrate(conn)
    # in range
    _item(conn, "w1", repo="/a", status="completed", created=_at(2))
    conn.execute("UPDATE work_items SET updated_at = ? WHERE id = 'w1'", (_at(1),))
    _session(conn, "s1", "w1", "verify", u=Usage(1000, 100, 0.5), wall_ms=60_000)
    _session(
        conn,
        "s2",
        "w1",
        "verify",
        round=1,
        status="capped_out",
        u=Usage(500, 50, 0.25),
        wall_ms=30_000,
    )
    _session(conn, "s3", "w1", "merge", u=Usage(10, 1, 0.01), wall_ms=1_000)
    _event(conn, "w1", "gate_requested", {"gate": "human_review_approval"}, _at(2))
    _event(conn, "w1", "gate_approved", {"gate": "human_review_approval"}, _at(1.5))
    _event(conn, "w1", "node_completed", {"node_id": "merge"}, _at(1.4))
    _event(conn, "w1", "work_item_completed", {}, _at(1.4))
    _event(conn, "w1", "gate_rejected", {"gate": "plan_approval"}, _at(1.9))
    _event(
        conn,
        "w1",
        "work_item_needs_human",
        {"node_id": "verify", "reason": "needs_context: which repo?"},
        _at(1.8),
    )
    _event(
        conn,
        "w1",
        "work_item_needs_human",
        {
            "node_id": "verify",
            "reason": "verify_fix_loop exhausted after 2 fix cycle(s)",
            "capped": {"cycles": 2, "attempts": 3},
        },
        _at(1.7),
    )

    _item(conn, "w2", repo="/b", template="quick-task", status="needs_human", created=_at(3))
    _session(conn, "s4", "w2", "verify", u=Usage(200, 20, 0.1), wall_ms=10_000)

    # out of the 7d range
    _item(conn, "w3", repo="/a", status="completed", created=_at(40))
    _session(conn, "s5", "w3", "merge", u=Usage(9999, 9999, 99.0), wall_ms=999_000)
    _event(conn, "w3", "node_completed", {"node_id": "merge"}, _at(40))

    # in the previous 8-week window (for completed_prev), out of every other range
    _item(conn, "w4", repo="/a", status="completed", created=_at(70))
    conn.commit()
    return conn


@pytest.fixture
def conn(tmp_path):
    c = _fixture(tmp_path / "orchestrator.db")
    yield c
    c.close()


def test_range_excludes_older_items_entirely(conn):
    seven = analytics.compute(conn, range_="7d", now=NOW)
    assert seven["totals"]["work_items"] == 2
    assert seven["totals"]["tokens_in"] == 1000 + 500 + 10 + 200

    everything = analytics.compute(conn, range_="all", now=NOW)
    assert everything["totals"]["work_items"] == 4
    assert everything["totals"]["mrs_merged"] == 2


def test_totals_group_by_status_and_sum_usage(conn):
    t = analytics.compute(conn, range_="7d", now=NOW)["totals"]
    assert t["by_status"] == {"completed": 1, "needs_human": 1}
    assert t["tokens_out"] == 100 + 50 + 1 + 20
    assert t["cost_usd"] == pytest.approx(0.86)
    assert t["capped_out"] == 1
    assert t["wall_ms"] == 60_000 + 30_000 + 1_000 + 10_000
    # w1's verify looped once; w2 never looped
    assert t["rounds"] == 1


def test_cache_tokens_are_summed_apart_and_still_counted(tmp_path):
    """Ruling 211: the totals sum each kind of input apart, and every
    "tokens" figure (per node, per repo) still counts cache reads and writes
    -- including a row written before the split, whose NULL cache kinds leave
    its `tokens_in` the whole input and the split marked incomplete."""
    c = db._connect(tmp_path / "orchestrator.db")
    db.migrate(c)
    _item(c, "w1", created=_at(1))
    _session(c, "new", "w1", "verify", u=Usage(10, 5, 0.1, None, 20, 300))
    _session(c, "old", "w1", "verify", u=Usage(1000, 1, 0.1))
    c.execute(
        "UPDATE worker_sessions SET tokens_cache_write = NULL, tokens_cache_read = NULL "
        "WHERE id = 'old'"
    )
    a = analytics.compute(c, range_="7d", now=NOW)
    c.close()
    t = a["totals"]
    assert (t["tokens_in"], t["tokens_cache_write"], t["tokens_cache_read"]) == (1010, 20, 300)
    assert t["split_complete"] is False
    assert a["by_node"][0]["tokens"] == 10 + 20 + 300 + 5 + 1000 + 1
    assert a["by_repo"][0]["tokens"] == 10 + 20 + 300 + 5 + 1000 + 1


def test_a_merge_is_a_completed_node_that_ran_on_merge(conn):
    a = analytics.compute(conn, range_="7d", now=NOW)
    assert a["totals"]["mrs_merged"] == 1
    assert a["weekly_merged"] == [{"week_start": "2026-08-31", "n": 1}]
    repo_a = next(r for r in a["by_repo"] if r["repo"] == "/a")
    assert repo_a["mrs"] == 1


def test_human_wait_is_counted_apart_from_wall_time(conn):
    t = analytics.compute(conn, range_="7d", now=NOW)["totals"]
    # gate_requested at -2d, approved at -1.5d
    assert t["human_wait_ms"] == pytest.approx(12 * 3600 * 1000, rel=1e-6)
    assert t["wall_ms"] < t["human_wait_ms"]  # the reviewer, not the agents


def test_gate_waits_name_the_gate_each_stop_waited_at(conn):
    # w1: gate_requested -2d, approved -1.5d. A stop that is no gate (w2's, retried
    # 2h later) adds to the human wait but to no gate's.
    _event(conn, "w2", "work_item_needs_human", {"reason": "needs_context: x"}, _at(1.0))
    _event(conn, "w2", "work_item_retried", {}, _at(1.0 - 2 / 24))
    a = analytics.compute(conn, range_="7d", now=NOW)
    assert a["gate_waits"] == [
        {
            "gate": "human_review_approval",
            "n": 1,
            "median_ms": 12 * 3600 * 1000,
            "total_ms": 12 * 3600 * 1000,
        }
    ]


def test_by_node_ranks_by_cost_and_averages_its_runs(conn):
    nodes = analytics.compute(conn, range_="7d", now=NOW)["by_node"]
    assert [n["node"] for n in nodes] == ["verify", "merge"]
    verify = nodes[0]
    assert verify["runs"] == 3  # two on w1, one on w2
    assert verify["avg_ms"] == (60_000 + 30_000 + 10_000) // 3
    assert verify["capped_out"] == 1
    # w1 ran rounds 0 and 1; w2 ran round 0 — three distinct (item, round) pairs
    assert verify["rounds"] == 3


def test_repo_and_template_filters_narrow_the_whole_report(conn):
    only_b = analytics.compute(conn, range_="7d", repo="/b", now=NOW)
    assert only_b["totals"]["work_items"] == 1
    assert [r["repo"] for r in only_b["by_repo"]] == ["/b"]
    assert only_b["totals"]["mrs_merged"] == 0

    quick = analytics.compute(conn, range_="7d", template="quick-task", now=NOW)
    assert quick["totals"]["work_items"] == 1

    none = analytics.compute(conn, range_="7d", repo="/nope", now=NOW)
    assert none["totals"]["work_items"] == 0
    assert none["by_node"] == [] and none["weekly_merged"] == []


def test_the_default_filter_counts_items_stored_with_no_chain_named(conn):
    """An unchosen `default` is stored as NULL (Kraft-cd47); filtering on
    `default` still counts it, in both windows (Kraft-9efnk.38)."""
    before = analytics.compute(conn, range_="7d", template="default", now=NOW)["totals"]
    _item(conn, "n1", template=None, created=_at(1))
    _item(conn, "n2", template=None, status="completed", created=_at(10))
    after = analytics.compute(conn, range_="7d", template="default", now=NOW)["totals"]
    assert after["work_items"] == before["work_items"] + 1
    assert after["completed_prev"] == before["completed_prev"] + 1


def test_the_one_off_bucket_is_filtered_by_its_raw_key_not_its_label(conn):
    """The board labels `@one-off` as "one-off"; the filter stays on the stored key."""
    _item(conn, "o1", template="@one-off", created=_at(1))
    raw = analytics.compute(conn, range_="7d", template="@one-off", now=NOW)["totals"]
    label = analytics.compute(conn, range_="7d", template="one-off", now=NOW)["totals"]
    assert (raw["work_items"], label["work_items"]) == (1, 0)


def test_endpoint_serves_it_and_rejects_a_bad_range(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from support.harness import fake_templates_dir, isolated_bd

    monkeypatch.setenv("KRAFT_RUN_DIR", str(tmp_path / "run"))
    monkeypatch.setenv("KRAFT_BD_CWD", str(isolated_bd(tmp_path)))
    monkeypatch.setenv("KRAFT_CONFIG_DIR", str(fake_templates_dir(tmp_path, "claude")))
    monkeypatch.setenv("KRAFT_FRONTEND_DIST", str(tmp_path / "no-dist"))
    import kraft.api as api

    with TestClient(api.app, client=("127.0.0.1", 54321), base_url="http://127.0.0.1") as client:
        body = client.get("/api/analytics?range=30d").json()
        assert set(body) == {
            "totals",
            "weekly_merged",
            "by_node",
            "by_repo",
            "rejected_gates_by_gate",
            "gate_waits",
            "stop_reasons",
        }
        assert body["totals"]["work_items"] == 0
        assert client.get("/api/analytics?range=nope").status_code == 400


def test_an_unpriced_session_makes_the_cost_a_floor_not_a_total(conn):
    """Kraft stores only the cost an agent reported. A session with tokens and no
    cost leaves the sum short, and every level of the report says so."""
    conn.execute(
        "INSERT INTO worker_sessions (id, work_item_id, node_id, hook_point, log_path, "
        "result_path, status, attempt, created_at, round, tokens_in, tokens_out, "
        "cost_usd, wall_ms) VALUES ('s9', 'w1', 'verify', 'on.verify', 'l', 'r', "
        "'done', 1, ?, 0, 5000, 500, NULL, 1000)",
        (_at(1),),
    )
    conn.commit()

    a = analytics.compute(conn, range_="7d", now=NOW)
    assert a["totals"]["cost_complete"] is False
    assert a["totals"]["tokens_in"] == 1000 + 500 + 10 + 200 + 5000  # tokens still exact
    verify = next(n for n in a["by_node"] if n["node"] == "verify")
    assert verify["cost_complete"] is False
    merge = next(n for n in a["by_node"] if n["node"] == "merge")
    assert merge["cost_complete"] is True
    repo_a = next(r for r in a["by_repo"] if r["repo"] == "/a")
    assert repo_a["cost_complete"] is False


def test_cost_per_item_counts_only_items_that_ran(tmp_path):
    """The Cost tile's subtitle divides money by items. An item that never
    started a node contributed nothing to the numerator, so counting it in the
    denominator understates the average by exactly the size of the backlog."""
    conn = db._connect(tmp_path / "orchestrator.db")
    db.migrate(conn)
    _item(conn, "ran", repo="/a", status="completed", created=_at(1))
    _item(conn, "idle1", repo="/a", status="paused", created=_at(1))
    _item(conn, "idle2", repo="/a", status="paused", created=_at(1))
    _session(conn, "s1", "ran", "verify", u=Usage(1000, 100, 4.0))
    conn.commit()
    try:
        t = analytics.compute(conn, range_="7d", now=NOW)["totals"]
    finally:
        conn.close()

    assert t["work_items"] == 3, "every item in the range, unchanged"
    assert t["work_items_run"] == 1, "only the one with a worker_sessions row"
    assert t["cost_usd"] == pytest.approx(4.0)
    assert t["cost_usd"] / t["work_items_run"] == pytest.approx(4.0)


def test_work_items_run_is_zero_when_nothing_ran(tmp_path):
    """Zero, not a missing key: the view reads it on every render, including
    the empty-range early return that never reaches the session loop."""
    conn = db._connect(tmp_path / "orchestrator.db")
    db.migrate(conn)
    _item(conn, "idle", repo="/a", status="paused", created=_at(1))
    _item(conn, "old", repo="/a", status="completed", created=_at(40))
    _session(conn, "s-old", "old", "verify", u=Usage(1, 1, 9.0))
    conn.commit()
    try:
        in_range = analytics.compute(conn, range_="7d", now=NOW)["totals"]
        # nothing at all inside the range: the early return at analytics.py:116
        empty = analytics.compute(conn, range_="7d", now=NOW + timedelta(days=60))["totals"]
    finally:
        conn.close()

    assert (in_range["work_items"], in_range["work_items_run"]) == (1, 0)
    assert (empty["work_items"], empty["work_items_run"]) == (0, 0)


def test_completed_and_previous_period_delta(conn):
    t = analytics.compute(conn, range_="7d", now=NOW)["totals"]
    assert t["completed"] == 1  # w1
    # "all" has no previous window
    assert analytics.compute(conn, range_="all", now=NOW)["totals"]["completed_prev"] is None


@pytest.mark.parametrize(
    ("first_start", "lead_days"),
    [
        pytest.param(None, 0.6, id="no-node-started-counts-from-filing"),
        # filed at 2.5d, sat blocked, first node at 2d, completed at 1.4d
        pytest.param(2.0, 0.6, id="counts-from-first-node-started"),
    ],
)
def test_median_lead_time_and_human_wait_pct(conn, first_start, lead_days):
    if first_start is not None:
        conn.execute("UPDATE work_items SET created_at = ? WHERE id = 'w1'", (_at(2.5),))
        _event(conn, "w1", "node_started", {"node_id": "verify"}, _at(first_start))
        _event(conn, "w1", "node_started", {"node_id": "merge"}, _at(1.5))
        conn.commit()
    t = analytics.compute(conn, range_="7d", now=NOW)["totals"]
    assert t["median_lead_ms"] == round(lead_days * 86_400_000)
    assert 0 <= t["human_wait_pct"] <= 100


def test_fix_cycles_reads_the_verify_node(conn):
    t = analytics.compute(conn, range_="7d", now=NOW)["totals"]
    # w1 repaired once (round 1); w2's lone round 0 is no repair
    assert t["fix_cycles"] == pytest.approx(1.0)
    assert t["fix_cycles_capped"] == 1


@pytest.mark.parametrize(
    ("items", "overview", "by_repo"),
    [
        pytest.param({"w1": ("/a", [0, 1])}, 1.0, {"/a": 1.0}, id="first-pass-and-one-repair"),
        pytest.param({"w1": ("/a", [0, -1])}, 0.0, {"/a": 0.0}, id="repair-pass-is-no-repair"),
        pytest.param(
            {"w1": ("/a", [0, 1, 2]), "w2": ("/a", [0])},
            2.0,
            {"/a": 2.0},
            id="item-without-repair-left-out",
        ),
        pytest.param(
            {"w1": ("/a", [0, 1, 2]), "w2": ("/b", [0, 1]), "w3": ("/a", [0])},
            1.5,
            {"/a": 2.0, "/b": 1.0},
            id="by-repo-uses-the-overview-definition",
        ),
    ],
)
def test_repairs_per_item_that_needed_one(tmp_path, items, overview, by_repo):
    conn = db._connect(tmp_path / "orchestrator.db")
    db.migrate(conn)
    for wid, (repo, rounds) in items.items():
        _item(conn, wid, repo=repo, created=_at(1))
        for rnd in rounds:
            _session(conn, f"{wid}-{rnd}", wid, "verify", round=rnd)
    conn.commit()
    try:
        a = analytics.compute(conn, range_="7d", now=NOW)
    finally:
        conn.close()
    assert a["totals"]["fix_cycles"] == pytest.approx(overview)
    assert {r["repo"]: r["cycles"] for r in a["by_repo"]} == pytest.approx(by_repo)


def test_fix_cycles_capped_counts_items_not_sessions(tmp_path):
    """mark_sessions_capped_out flags every measuring task in the node (verify
    has on.test.run + on.review.local.run), so one capped item leaves two
    capped_out sessions. fix_cycles_capped must still read 1."""
    conn = db._connect(tmp_path / "orchestrator.db")
    db.migrate(conn)
    _item(conn, "w1", created=_at(1))
    _session(conn, "s1", "w1", "verify", round=0, status="capped_out")
    _session(conn, "s2", "w1", "verify", round=0, status="capped_out")
    conn.commit()
    try:
        t = analytics.compute(conn, range_="7d", now=NOW)["totals"]
    finally:
        conn.close()
    assert t["fix_cycles_capped"] == 1


def test_rejected_gates_and_stop_reasons_come_from_events(conn):
    a = analytics.compute(conn, range_="7d", now=NOW)
    assert a["totals"]["rejected_gates"] >= 1
    assert {"gate": "plan_approval", "n": 1} in a["rejected_gates_by_gate"]
    labels = {s["label"] for s in a["stop_reasons"]}
    assert "task failure" in labels
    assert "cap breach" in labels


def _episode_conn(tmp_path, events_for_item):
    """A minimal db with one completed work item and exactly the events
    `events_for_item` gives it, in order. Shared by the four episode tests
    below -- each supplies the exact event sequence the bead's own comment
    describes for one real historical episode."""
    conn = db._connect(tmp_path / "orchestrator.db")
    db.migrate(conn)
    _item(conn, "e1", status="completed", created=_at(2))
    for i, (type_, payload) in enumerate(events_for_item):
        _event(conn, "e1", type_, payload, _at(2 - i * 0.01))
    _event(conn, "e1", "work_item_completed", {}, _at(0.5))
    conn.commit()
    return conn


def test_episode_777c21c4_cap_breach_auto_escalated_is_zero_touches(tmp_path):
    conn = _episode_conn(
        tmp_path,
        [
            (
                "work_item_needs_human",
                {
                    "node_id": "verify",
                    "reason": "verify_fix_loop exhausted after 3 fix cycle(s)",
                    "capped": {"cycles": 3, "attempts": 3},
                },
            ),
            ("work_item_retried", {"escalated": True}),
        ],
    )
    try:
        t = analytics.compute(conn, range_="all")["totals"]
    finally:
        conn.close()
    assert t["unplanned_touches_per_item"] == 0


def test_episode_c7446dca_plan_stop_auto_escalated_is_zero_touches(tmp_path):
    """Pre-Part-1 shape: a plain task-failure reason, indistinguishable from
    a real failure without reading the session transcript -- but it
    auto-resolved, so it still counts zero."""
    conn = _episode_conn(
        tmp_path,
        [
            (
                "work_item_needs_human",
                {"node_id": "plan", "reason": "blocked on Kraft-abc, not merged yet"},
            ),
            ("work_item_retried", {"escalated": True}),
        ],
    )
    try:
        t = analytics.compute(conn, range_="all")["totals"]
    finally:
        conn.close()
    assert t["unplanned_touches_per_item"] == 0


def test_episode_resume_defect_always_counts_one_touch(tmp_path):
    conn = _episode_conn(
        tmp_path,
        [
            (
                "work_item_needs_human",
                {
                    "node_id": "implementation",
                    "reason": "resume: current-node session did not resolve cleanly",
                },
            ),
            ("work_item_retried", {}),
        ],
    )
    try:
        report = analytics.compute(conn, range_="all")
    finally:
        conn.close()
    assert report["totals"]["unplanned_touches_per_item"] == 1
    assert any(s["label"] == "orchestrator/infra defect" for s in report["stop_reasons"])


def test_episode_cap_breach_resolved_by_a_human_counts_one_touch(tmp_path):
    conn = _episode_conn(
        tmp_path,
        [
            (
                "work_item_needs_human",
                {
                    "node_id": "verify",
                    "reason": "verify_fix_loop exhausted after 2 fix cycle(s)",
                    "capped": {"cycles": 2, "attempts": 3},
                },
            ),
            ("work_item_retried", {}),
        ],
    )
    try:
        t = analytics.compute(conn, range_="all")["totals"]
    finally:
        conn.close()
    assert t["unplanned_touches_per_item"] == 1


def test_by_repo_done_and_cycles(conn):
    repo_a = next(
        r for r in analytics.compute(conn, range_="7d", now=NOW)["by_repo"] if r["repo"] == "/a"
    )
    assert repo_a["done"] == 1  # w1 is completed
    assert repo_a["cycles"] == pytest.approx(1.0)  # w1's own max round is 1


def test_unplanned_touches_and_open_mr_to_green_are_zero_safe_with_no_completed_items(tmp_path):
    conn = db._connect(tmp_path / "orchestrator.db")
    db.migrate(conn)
    _item(conn, "w1", status="active", created=_at(1))
    conn.commit()
    try:
        t = analytics.compute(conn, range_="7d", now=NOW)["totals"]
    finally:
        conn.close()
    assert t["unplanned_touches_per_item"] == 0
    assert t["open_mr_to_green_ci_ms"] == 0


def test_unplanned_touches_per_item_breaks_out_by_chain_template(tmp_path):
    """Same slicing mechanism `repo`/`template` already give every other
    total -- filtered, not grouped, exactly like `by_repo`'s own filter args."""
    conn = db._connect(tmp_path / "orchestrator.db")
    db.migrate(conn)
    _item(conn, "a1", template="alpha", status="completed", created=_at(2))
    _event(
        conn,
        "a1",
        "work_item_needs_human",
        {"node_id": "verify", "reason": "resume: current-node session did not resolve cleanly"},
        _at(1.5),
    )
    _event(conn, "a1", "work_item_retried", {}, _at(1.4))
    _event(conn, "a1", "work_item_completed", {}, _at(1.0))

    _item(conn, "b1", template="beta", status="completed", created=_at(2))
    _event(conn, "b1", "work_item_completed", {}, _at(1.0))
    conn.commit()
    try:
        alpha = analytics.compute(conn, range_="all", template="alpha")["totals"]
        beta = analytics.compute(conn, range_="all", template="beta")["totals"]
    finally:
        conn.close()
    assert alpha["unplanned_touches_per_item"] == 1
    assert beta["unplanned_touches_per_item"] == 0


def test_a_paused_session_s_time_reaches_the_node_and_the_totals(tmp_path):
    """Kraft-s7c04.18: this rollup is the one a human reads as "minutes per
    node" (`Analytics.tsx`, `Math.round(n.avg_ms / 60_000)`). `wall_ms or 0`
    dropped every session that never reached session_exited -- 71 of them on
    the live DB, all paused."""
    conn = db._connect(tmp_path / "orchestrator.db")
    db.migrate(conn)
    _item(conn, "w1", created=_at(1))
    # recorded: session_exited wrote 60s onto the row
    _session(conn, "s1", "w1", "verify", wall_ms=60_000)
    # paused: NULL wall_ms, two stamps 120s apart
    _session(conn, "s2", "w1", "verify", status="paused", wall_ms=None)
    conn.execute(
        "UPDATE worker_sessions SET started_at = '2026-09-03T10:00:00+00:00', "
        "exited_at = '2026-09-03T10:02:00+00:00' WHERE id = 's2'"
    )
    conn.commit()
    try:
        report = analytics.compute(conn, range_="all")
    finally:
        conn.close()

    verify = next(n for n in report["by_node"] if n["node"] == "verify")
    assert verify["wall_ms"] == 180_000  # 60s recorded + 120s derived
    assert verify["avg_ms"] == 90_000
    assert report["totals"]["wall_ms"] == 180_000


@pytest.mark.parametrize(
    ("by", "touches"),
    [("assistant", 1), ("agent", 0)],
    ids=["an-assistant-is-a-human-touch", "a-worker-agent-is-not"],
)
def test_who_cleared_a_gate_decides_whether_it_was_a_human_touch(tmp_path, by, touches):
    """Kraft-s7c04.43 added a third `by` value, and the tempting change is to
    treat `assistant` like `agent` here. It is the wrong change. `agent` is
    Kraft's own gate auto-review -- the machinery unblocking itself, the run
    closed without anyone being paged; an assistant cleared this gate because a
    person told it to, and this metric counts stops that needed a person. Same
    reasoning pins `executor.gates._auto_dispatch_count`.
    """
    conn = _episode_conn(
        tmp_path,
        [
            (
                "work_item_needs_human",
                {
                    "node_id": "verify",
                    "reason": "verify_fix_loop exhausted after 2 fix cycle(s)",
                    "capped": {"cycles": 2, "attempts": 3},
                },
            ),
            ("gate_approved", {"gate": "human_review_approval", "by": by}),
        ],
    )
    try:
        t = analytics.compute(conn, range_="all")["totals"]
    finally:
        conn.close()
    assert t["unplanned_touches_per_item"] == touches


def _v1_item(conn, wid, resolved, *, created):
    """A V1 row: `chain_definition` is `"{}"` (as `executor.entry.intake` writes
    it) and the chain lives only in `materialized_chain`."""
    from kraft.policy import InstancePolicy, InstancePolicyInput
    from kraft.templates.environment import WorkItemTarget

    materialized = resolved.materialize(
        target=WorkItemTarget.for_repository("a"),
        effective_policy=InstancePolicy.from_input(InstancePolicyInput()),
    )
    _item(conn, wid, status="completed", created=created)
    conn.execute(
        "UPDATE work_items SET chain_definition = '{}', materialized_chain = ? WHERE id = ?",
        (materialized.to_json(), wid),
    )


def test_merges_and_fix_cycles_are_read_off_a_v1_items_materialized_chain(tmp_path):
    """Kraft-hicln: V1 rows have no `on.merge` in `chain_definition` and no node
    named `verify`, so Insights read 0 merges and 0 fix cycles for every one.
    Both now come from what a node DOES in the materialized chain: a forge task
    targeting `mr.merge`, a declared `fix_loop`. `w2` names its merge node `land`
    and has a `verify` node with no loop, so a by-name reading gets it wrong."""
    from pathlib import Path

    from support.harness import v1_resolved

    from kraft.templates.library import TemplateLibrary

    seed = TemplateLibrary.from_yaml_dir(Path(__file__).resolve().parents[1] / "config")
    custom = v1_resolved(
        [
            {
                "id": "verify",
                "kind": "exec",
                "tasks": [{"id": "t", "kind": "agent", "harness": "fake", "prompt": "p"}],
            },
            {
                "id": "land",
                "kind": "exec",
                "tasks": [{"id": "m", "kind": "forge", "target": "mr.merge"}],
            },
        ]
    )
    conn = db._connect(tmp_path / "orchestrator.db")
    db.migrate(conn)
    _v1_item(conn, "w1", seed.resolve_chain("default"), created=_at(2))
    _v1_item(conn, "w2", custom, created=_at(2))
    # w1: the seed's fix-loop nodes are `verification` and
    # `merge_request_feedback`; `spec` has none and must not count.
    _session(conn, "s1", "w1", "spec")
    _session(conn, "s2", "w1", "verification", round=0)
    _session(conn, "s3", "w1", "verification", round=1)
    _session(conn, "s4", "w1", "merge_request_feedback", round=0, status="capped_out")
    _session(conn, "s9", "w1", "merge_request_feedback", round=1)
    # the repair pass is no round: it must not add to the 2
    _session(conn, "s6", "w1", "verification", round=-1)
    _event(conn, "w1", "node_completed", {"node_id": "merge"}, _at(1))
    # w2: a loopless `verify` is not a fix cycle, and `land` is a merge.
    _session(conn, "s5", "w2", "verify", round=0, status="capped_out")
    _session(conn, "s10", "w2", "verify", round=1)
    _event(conn, "w2", "node_completed", {"node_id": "verify"}, _at(1))
    _event(conn, "w2", "node_completed", {"node_id": "land"}, _at(1))
    # w3: a clean pass. `merge_request_feedback`'s wait on CI runs a session at
    # round 1 but does no work, so it is no repair (R19a-01).
    _v1_item(conn, "w3", seed.resolve_chain("default"), created=_at(2))
    _session(conn, "s7", "w3", "verification", round=0)
    _session(conn, "s8", "w3", "merge_request_feedback", round=1)
    _event(conn, "w3", "external_wait_observed", {"session_id": "s8"}, _at(1))
    conn.commit()
    try:
        t = analytics.compute(conn, range_="7d", now=NOW)["totals"]
    finally:
        conn.close()

    assert t["mrs_merged"] == 2
    assert t["fix_cycles"] == pytest.approx(2.0)  # 2 repairs, 1 item that needed one
    assert t["fix_cycles_capped"] == 1


_OPEN, _CI = "draft_merge_request", "merge_request_feedback"


def _span(started, completed, *, chain="default"):
    """One completed item: `(chain, [(event type, node, days ago)])`."""
    return chain, [("node_started", n, d) for n, d in started] + [
        ("node_completed", n, d) for n, d in completed
    ]


@pytest.mark.parametrize(
    ("items", "expected_days"),
    [
        pytest.param([_span([(_OPEN, 1.5)], [(_CI, 1.0)])], 0.5, id="default"),
        # The ids this figure once read: no shipped chain has them, and a
        # node's name is not what says it opens a merge request.
        pytest.param([_span([("open_mr", 1.5)], [("mr_checks", 1.0)])], 0, id="old-ids"),
        pytest.param([_span([(_OPEN, 1.5)], [(_CI, 1.0)], chain="quick-task")], 0, id="no-mr"),
        # A restart (`on_base_changed`) enters the open node and completes the
        # CI node again: the first of each is the span.
        pytest.param(
            [_span([(_OPEN, 1.5), (_OPEN, 1.2)], [(_CI, 1.0), (_CI, 0.95)])], 0.5, id="first-pair"
        ),
        # Spans of 0.5, 0.1 and 2 days: the median is 0.5, the mean is not.
        pytest.param(
            [
                _span([(_OPEN, 1.5)], [(_CI, 1.0)]),
                _span([(_OPEN, 1.5)], [(_CI, 1.4)]),
                _span([(_OPEN, 3.0)], [(_CI, 1.0)]),
            ],
            0.5,
            id="median",
        ),
    ],
)
def test_open_mr_to_green_ci_reads_what_a_node_does_not_its_id(tmp_path, items, expected_days):
    """Kraft-05b5i: from the node running `mr.open_draft` starting to the node
    running `mr.ci` completing, read off the materialized chain, so a shipped
    chain does not read 0s. `quick-task` has neither node and adds nothing."""
    from pathlib import Path

    from kraft.templates.library import TemplateLibrary

    seed = TemplateLibrary.from_yaml_dir(Path(__file__).resolve().parents[1] / "config")
    conn = db._connect(tmp_path / "orchestrator.db")
    db.migrate(conn)
    for n, (chain, events) in enumerate(items):
        wid = f"w{n}"
        _v1_item(conn, wid, seed.resolve_chain(chain), created=_at(4))
        for type_, node, days in events:
            _event(conn, wid, type_, {"node_id": node}, _at(days))
        _event(conn, wid, "work_item_completed", {}, _at(0.9))
    conn.commit()
    try:
        t = analytics.compute(conn, range_="7d", now=NOW)["totals"]
    finally:
        conn.close()
    assert t["open_mr_to_green_ci_ms"] == pytest.approx(expected_days * 24 * 3600 * 1000)
