"""Forward migrations: an old database reaches the current schema with its rows intact."""

import sqlite3

import pytest
from support import schema
from support.db_migrations import _build_old_db

from kraft import db


def test_migrations_keys_are_contiguous():
    """Two branches adding a migration under the same key merge as a silent
    last-write-wins dict literal, not a guaranteed git conflict -- nothing else
    catches a collision or a gap in the numbering (Kraft-cd47 hit this)."""
    keys = sorted(db._MIGRATIONS)
    assert keys == list(range(min(keys), db.SCHEMA_VERSION))


def test_migrate_v1_to_v2_adds_retry_counters(tmp_path):
    path = tmp_path / "orchestrator.db"
    conn = db._connect(path)
    _build_old_db(conn, 1)
    schema.insert_item(conn)
    conn.commit()
    conn.close()

    conn2 = db._connect(path)
    db.migrate(conn2)
    assert conn2.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    assert "retry_counters" in schema.tables(conn2)
    assert conn2.execute("SELECT count(*) FROM work_items").fetchone()[0] == 1  # data preserved


def test_migrate_mid_step_failure_rolls_back_whole_run(monkeypatch, tmp_path):
    """A v1 database has two steps to apply. If the second raises, the first must
    be rolled back too and user_version must stay where it started — the runner's
    BEGIN spans the whole range, not one step (Kraft-g5x)."""
    path = tmp_path / "orchestrator.db"
    conn = db._connect(path)
    _build_old_db(conn, 1)
    assert "retry_counters" not in schema.tables(conn)

    broken = dict(db._MIGRATIONS)
    broken[2] = ["INVALID SQL STATEMENT"]
    # Scoped, not `monkeypatch.undo()`: that would also undo the autouse
    # isolation fixtures' patches for the rest of the test.
    with monkeypatch.context() as m:
        m.setattr(db, "_MIGRATIONS", broken)
        with pytest.raises(sqlite3.OperationalError):
            db.migrate(conn)
        # step 1 (retry_counters) must not have survived the failure of step 2
        assert "retry_counters" not in schema.tables(conn)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 1

    # and the database is still migratable once the broken step is gone
    db.migrate(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    assert "retry_counters" in schema.tables(conn)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(worker_sessions)").fetchall()}
    assert "session_summary_ref" in cols


def test_migrate_v4_to_v5_rebuilds_work_items_for_the_paused_status(tmp_path):
    """v4's status CHECK has no 'paused'; SQLite cannot alter a constraint, so the
    table is rebuilt. Rows and the events FK have to survive it."""
    path = tmp_path / "orchestrator.db"
    conn = db._connect(path)
    _build_old_db(
        conn,
        4,
        drop_lines=(
            "pending_steer_context",
            "-- steer text",
            "                     ('active', 'needs_human', 'completed', 'paused', 'abandoned',",
            "                      'rate_limited', 'waiting', 'queued', 'blocked')),",
        ),
        replace=(
            (
                "status           TEXT NOT NULL CHECK (status IN",
                "  status           TEXT NOT NULL CHECK (status IN "
                "('active', 'needs_human', 'completed')),",
            ),
        ),
    )
    schema.insert_item(conn)
    conn.execute(
        "INSERT INTO events (work_item_id, type, payload, created_at) "
        "VALUES ('w1','node_started','{}','now')"
    )
    conn.commit()
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE work_items SET status = 'paused' WHERE id = 'w1'")
    conn.close()

    conn2 = db._connect(path)
    db.migrate(conn2)
    assert conn2.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    assert conn2.execute("SELECT count(*) FROM work_items").fetchone()[0] == 1
    assert conn2.execute("SELECT count(*) FROM events").fetchone()[0] == 1
    conn2.execute("UPDATE work_items SET status = 'paused' WHERE id = 'w1'")
    cols = {r[1] for r in conn2.execute("PRAGMA table_info(work_items)").fetchall()}
    assert "pending_steer_context" in cols
    # the events FK still points somewhere real after the drop/rename
    assert conn2.execute("PRAGMA foreign_key_check").fetchall() == []


def test_migrate_v9_to_v10_widens_worker_sessions_status(tmp_path):
    """v9's worker_sessions CHECK has no 'done_with_concerns'/'needs_context'; SQLite
    cannot alter a constraint, so the table is rebuilt. Every column has to survive
    the rebuild, and the status index has to come back too."""
    path = tmp_path / "orchestrator.db"
    conn = db._connect(path)
    _build_old_db(
        conn,
        9,
        replace=(
            (
                "status         TEXT NOT NULL CHECK (status IN",
                "  status         TEXT NOT NULL CHECK (status IN "
                "('pending', 'running', 'done', 'failed', 'capped_out', 'paused', 'unknown')),",
            ),
            ("'unknown',", ""),
            ("done_with_concerns", ""),
            ("'infra_stop', 'merge_rejected')),", ""),
        ),
    )
    schema.insert_item(conn)
    conn.execute(
        "INSERT INTO worker_sessions (id, work_item_id, node_id, hook_point, pid, "
        "pid_start_time, log_path, result_path, status, attempt, session_summary_ref, "
        "created_at, started_at, round, model, tokens_in, tokens_out, cost_usd, "
        "wall_ms, exited_at) VALUES ('s1', 'w1', 'verify', 'on.test.run', 123, 456.7, "
        "'/l', '/r', 'unknown', 2, '.engineering/sessions/s1.md', 'now', 'started', "
        "3, 'claude', 10, 20, 0.5, 1000, 'exited')"
    )
    conn.commit()
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE worker_sessions SET status = 'done_with_concerns' WHERE id = 's1'")
    conn.close()

    conn2 = db._connect(path)
    db.migrate(conn2)
    assert conn2.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION

    row = conn2.execute("SELECT * FROM worker_sessions WHERE id = 's1'").fetchone()
    assert row["work_item_id"] == "w1"
    assert row["node_id"] == "verify"
    assert row["hook_point"] == "on.test.run"
    assert row["pid"] == 123
    assert row["pid_start_time"] == 456.7
    assert row["log_path"] == "/l"
    assert row["result_path"] == "/r"
    assert row["status"] == "unknown"
    # migration 14 (Kraft-kq8m) recomputes attempt from the real rows rather than
    # carrying the fixture's literal 2 forward: this is the only session in its
    # (work_item_id, node_id, hook_point), so the backfill numbers it 1.
    assert row["attempt"] == 1
    assert row["session_summary_ref"] == ".engineering/sessions/s1.md"
    assert row["created_at"] == "now"
    assert row["started_at"] == "started"
    assert row["round"] == 3
    # migration 29 (Kraft-s7c04.15) empties `model` rather than carry the
    # fixture's value forward: every value ever written to this column came from
    # `usage._model_of` reading the first `modelUsage` key, which is the haiku
    # warm-up. The measured columns beside it are untouched.
    assert row["model"] is None
    assert row["tokens_in"] == 10
    assert row["tokens_out"] == 20
    assert row["cost_usd"] == 0.5
    assert row["wall_ms"] == 1000
    assert row["exited_at"] == "exited"

    # both new statuses are now accepted by the rebuilt CHECK
    conn2.execute("UPDATE worker_sessions SET status = 'done_with_concerns' WHERE id = 's1'")
    conn2.execute("UPDATE worker_sessions SET status = 'needs_context' WHERE id = 's1'")


def test_migrate_v26_to_v27_widens_worker_sessions_status_for_ci_verdicts(tmp_path):
    """v26's worker_sessions CHECK has no 'conflict'/'infra'/'infra_stop' --
    `ci_poll`'s honest verdicts (Kraft-cbr, Kraft-bjjm, Kraft-h81i). SQLite
    cannot alter a constraint, so the table is rebuilt; every column has to
    survive it."""
    path = tmp_path / "orchestrator.db"
    conn = db._connect(path)
    _build_old_db(
        conn,
        26,
        replace=(
            (
                "'infra_stop', 'merge_rejected')),",
                "                    'waiting')),",
            ),
        ),
    )
    schema.insert_item(conn)
    conn.execute(
        "INSERT INTO worker_sessions (id, work_item_id, node_id, hook_point, pid, "
        "pid_start_time, log_path, result_path, status, attempt, session_summary_ref, "
        "created_at, started_at, round, model, tokens_in, tokens_out, cost_usd, "
        "wall_ms, exited_at) VALUES ('s1', 'w1', 'mr_checks', 'on.ci.poll', 123, 456.7, "
        "'/l', '/r', 'waiting', 1, NULL, 'now', 'started', 0, NULL, NULL, NULL, NULL, "
        "NULL, NULL)"
    )
    conn.commit()
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE worker_sessions SET status = 'conflict' WHERE id = 's1'")
    conn.close()

    conn2 = db._connect(path)
    db.migrate(conn2)
    assert conn2.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION

    row = conn2.execute("SELECT * FROM worker_sessions WHERE id = 's1'").fetchone()
    assert row["work_item_id"] == "w1"
    assert row["node_id"] == "mr_checks"
    assert row["status"] == "waiting"

    conn2.execute("UPDATE worker_sessions SET status = 'conflict' WHERE id = 's1'")
    conn2.execute("UPDATE worker_sessions SET status = 'infra' WHERE id = 's1'")
    conn2.execute("UPDATE worker_sessions SET status = 'infra_stop' WHERE id = 's1'")

    index_names = {r[0] for r in conn2.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    assert "idx_worker_sessions_status" in index_names


def test_a_fresh_schema_and_a_fully_migrated_one_agree(tmp_path):
    """SCHEMA_SQL and the migration path must agree -- a fresh install and an
    upgraded one are the same database. Every column of every table, from the
    oldest schema `_build_old_db` can build."""
    fresh = db._connect(tmp_path / "fresh.db")
    db.migrate(fresh)
    old = db._connect(tmp_path / "old.db")
    _build_old_db(old, 1)
    db.migrate(old)

    def shape(conn):
        return {
            table: {
                (r["name"], r["type"], r["notnull"], r["dflt_value"], r["pk"])
                for r in conn.execute(f"PRAGMA table_info({table})")
            }
            for table in schema.tables(conn)
            if not table.startswith("sqlite_")
        }

    def triggers(conn):
        return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}

    assert shape(old) == shape(fresh)
    # What makes a run fork immutable (`db._RUN_FORK_TRIGGERS`) and what clears
    # `stop_kind` are not columns.
    assert (
        triggers(old)
        == triggers(fresh)
        == {
            "run_forks_immutable",
            "run_forks_undeletable",
            "work_items_stop_kind_clear",
            "work_items_one_off_reopen",
        }
    )


ADDED_COLUMNS = [
    (2, "worker_sessions", ("session_summary_ref",), None),
    (7, "work_items", ("attachments",), None),
    # keyed v8 -> v9: origin/main's `attachments` took key 7 first
    (8, "work_items", ("base_ref",), None),
    # an auto-intaken bead's own workspace (Kraft-8mu.5.2); NULL means
    # KRAFT_BD_CWD
    (10, "work_items", ("bead_cwd",), None),
    (12, "work_items", ("description",), None),
    # NULL keeps an in-flight item on the `kraft/<id>` branch its worktree
    # is already checked out on
    (13, "work_items", ("branch",), None),
    # NULL: no sub-beads extracted (Kraft-p8q1)
    (15, "work_items", ("implements_beads",), None),
    (19, "work_items", ("escalation_session_id",), None),
    (20, "work_items", ("auto_gate",), 0),
    (21, "work_items", ("agent_overrides",), None),
    (25, "work_items", ("archived_at", "archived_by"), None),
    (27, "work_items", ("ci_pipeline_ref",), None),
    # 1 for every pre-existing session (Kraft-dkb6g)
    (28, "worker_sessions", ("thread",), 1),
    (30, "worker_sessions", ("command",), None),
    (31, "work_items", ("current_step",), 0),
    # template schema V1 is additive: an existing item keeps the
    # `chain_definition` it has and gains a NULL column (`_MIGRATIONS[32]`)
    (32, "work_items", ("materialized_chain",), None),
    # the current run fork's materialization; NULL until the item's first retry
    (34, "work_items", ("run_chain",), None),
    # a work item's own policy override (Kraft-ab1bh); NULL means none
    (35, "work_items", ("policy_override",), None),
    # NULL: a row written before the split has an unknown one (Ruling 211)
    (36, "worker_sessions", ("tokens_cache_write", "tokens_cache_read"), None),
    # NULL: an older row is read as claude, the only harness it can have had
    (38, "worker_sessions", ("harness",), None),
    # 0: a row written before estimates existed never carried a guess (Kraft-wz83s)
    (40, "worker_sessions", ("cost_estimated",), 0),
    # NULL: an older row names no backend, so every backend is asked to clean it
    (42, "worker_sessions", ("sandbox",), None),
    # NULL: no `network` policy, so an adopted session has no channel to re-open
    (43, "worker_sessions", ("egress",), None),
    # NULL: a row stopped before stop kinds existed has no recorded reason
    (44, "work_items", ("stop_kind",), None),
    # NULL: a row written before fan-out was recorded names no repository
    (51, "worker_sessions", ("repository",), None),
    # NULL: a row written before the queue existed was never queued
    (52, "work_items", ("queued_request",), None),
    # NULL: a row written before dependencies existed comes after nothing
    (53, "work_items", ("depends_on",), None),
    # NULL and 0: a row written before one-off chains has none, and needs no review
    (57, "work_items", ("one_off_chain", "one_off_approval"), None),
    (57, "work_items", ("one_off_pending",), 0),
    # NULL: an item that started before pins has none, and pins at its next forge node
    (58, "work_items", ("forge_pins",), None),
    # NULL and 0: a row written before slice groups is no parent's child, and paused by no one
    (59, "work_items", ("parent_id", "slice_generation", "slice_key", "group_state"), None),
    (59, "work_items", ("docs_commit", "pinned_head"), None),
    (59, "work_items", ("paused_by_parent",), 0),
    (60, "work_items", ("measurement",), None),  # NULL: no measurement open
    (61, "work_items", ("takeover_pid", "takeover_pid_start", "takeover_started_at"), None),
    (61, "worker_sessions", ("cli_session_id",), None),  # NULL: no takeover left a session
    (63, "work_items", ("takeover_provider_id", "takeover_in_place"), None),
    (63, "work_items", ("takeover_agent_starting", "takeover_agent_pid"), None),
    (63, "work_items", ("takeover_agent_pid_start",), None),
]


@pytest.mark.parametrize(
    ("version", "table", "columns", "old_row_value"),
    ADDED_COLUMNS,
    ids=[f"v{v}-{'+'.join(cols)}" for v, _, cols, _ in ADDED_COLUMNS],
)
def test_an_old_db_gains_the_column_and_keeps_its_rows(
    tmp_path, version, table, columns, old_row_value
):
    """Built at `version` (the shape before `_MIGRATIONS[version]`), holding a
    work item and a session, then migrated: the column is there, the rows are
    intact and read the column's value for a row written before it existed."""
    path = tmp_path / "orchestrator.db"
    conn = db._connect(path)
    _build_old_db(conn, version)
    schema.insert_item(conn, chain_definition='{"nodes": []}')
    schema.insert_session(conn, status="done")
    conn.commit()
    conn.close()

    conn = db._connect(path)
    db.migrate(conn)
    assert schema.version(conn) == db.SCHEMA_VERSION
    assert set(columns) <= schema.columns(conn, table)
    item = conn.execute("SELECT * FROM work_items WHERE id = 'w1'").fetchone()
    assert (item["title"], item["status"], item["chain_definition"]) == (
        "t",
        "active",
        '{"nodes": []}',
    )
    assert (
        conn.execute("SELECT status FROM worker_sessions WHERE id = 's1'").fetchone()[0] == "done"
    )
    row = conn.execute(f"SELECT {', '.join(columns)} FROM {table}").fetchone()
    assert [row[c] for c in columns] == [old_row_value] * len(columns)


def test_migrate_v16_to_v17_drops_chain_template_not_null(tmp_path):
    """SQLite cannot alter a column constraint, so v16's `chain_template TEXT
    NOT NULL` is rebuilt the same 4-step way migration 11 was (Kraft-cd47).
    Existing rows keep their value; a new row may now write NULL. The rebuild
    also carries `implements_beads` (migration 15) forward, since v16 already
    has it."""
    path = tmp_path / "orchestrator.db"
    conn = db._connect(path)
    _build_old_db(
        conn,
        16,
        replace=(("chain_template   TEXT,", "chain_template   TEXT NOT NULL,"),),
    )
    schema.insert_item(conn)
    conn.commit()
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO work_items (id, title, repo, chain_template, chain_definition, "
            "status, created_at, updated_at) VALUES ('w2','t','/r',NULL,'{}',"
            "'active','now','now')"
        )
    conn.close()

    conn2 = db._connect(path)
    db.migrate(conn2)
    assert conn2.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    # the pre-existing row survived the rebuild with its value intact
    row = conn2.execute("SELECT chain_template FROM work_items WHERE id='w1'").fetchone()
    assert row["chain_template"] == "quick-task"
    # and implements_beads (migration 15) survived the rebuild too
    cols = {r["name"] for r in conn2.execute("PRAGMA table_info(work_items)")}
    assert "implements_beads" in cols
    # and the column now accepts NULL
    conn2.execute(
        "INSERT INTO work_items (id, title, repo, chain_template, chain_definition, "
        "status, created_at, updated_at) VALUES ('w2','t','/r',NULL,'{}',"
        "'active','now','now')"
    )
    row2 = conn2.execute("SELECT chain_template FROM work_items WHERE id='w2'").fetchone()
    assert row2[0] is None


def test_migration_14_backfills_worker_session_attempts(tmp_path):
    """Every row ever written carried the literal attempt = 1 (Kraft-kq8m), so
    fixing the INSERT alone leaves the observed items wrong for the life of the
    database. The backfill numbers each (work item, node, hook point) 1..N oldest
    first, with (created_at, id) breaking a shared timestamp."""
    path = tmp_path / "orchestrator.db"
    conn = db._connect(path)
    _build_old_db(conn, 13)
    schema.insert_item(conn)
    for sid, hook, created in [
        ("s1", "on.ci.poll", "2026-01-01T00:00:00"),
        ("s2", "on.ci.poll", "2026-01-01T00:00:01"),
        # s3 shares s2's timestamp: the id has to break the tie, or the two
        # collide on one number and the third is never used
        ("s3", "on.ci.poll", "2026-01-01T00:00:01"),
        ("s4", "on.mr.open", "2026-01-01T00:00:00"),
    ]:
        conn.execute(
            "INSERT INTO worker_sessions (id, work_item_id, node_id, hook_point, "
            "log_path, result_path, status, attempt, created_at) "
            "VALUES (?, 'w1', 'mr_checks', ?, '/l', '/r', 'done', 1, ?)",
            (sid, hook, created),
        )
    conn.commit()
    conn.close()

    conn2 = db._connect(path)
    db.migrate(conn2)
    assert conn2.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    got = {r["id"]: r["attempt"] for r in conn2.execute("SELECT id, attempt FROM worker_sessions")}
    assert got == {"s1": 1, "s2": 2, "s3": 3, "s4": 1}


def test_migration_29_clears_the_unreliable_model_column(tmp_path):
    """Every `model` ever written came from `usage._model_of` reading the FIRST
    `modelUsage` key, which is Claude Code's haiku warm-up rather than the model
    that did the work (Kraft-s7c04.15). NULL already means "no model reported"
    to every reader, so the column is emptied rather than left asserting
    something false -- a cost-by-model comparison across this migration has to
    exclude NULL rows, and cannot if a wrong value looks like a right one."""
    path = tmp_path / "orchestrator.db"
    conn = db._connect(path)
    _build_old_db(conn, 29)
    conn.execute("PRAGMA user_version = 29")
    schema.insert_item(conn)
    conn.execute(
        "INSERT INTO worker_sessions (id, work_item_id, node_id, hook_point, log_path, "
        "result_path, status, created_at, model, cost_usd) VALUES "
        "('s1','w1','verify','on.review.local.run','/l','/r','done','now',"
        "'claude-haiku-4-5-20251001', 1.25)"
    )
    conn.commit()
    conn.close()

    conn2 = db._connect(path)
    db.migrate(conn2)
    assert conn2.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    row = conn2.execute("SELECT model, cost_usd, status FROM worker_sessions").fetchone()
    assert row["model"] is None
    # only the model is unreliable; everything measured alongside it survives
    assert row["cost_usd"] == 1.25
    assert row["status"] == "done"


def test_migrate_v16_to_v17_rebuilds_for_rate_limited(tmp_path):
    """v16's CHECKs have no 'rate_limited' and work_items has no retry_at;
    SQLite cannot alter a constraint, so both tables are rebuilt the same
    12-step way migration 4 and 9 used."""
    path = tmp_path / "orchestrator.db"
    conn = db._connect(path)
    _build_old_db(
        conn,
        16,
        drop_lines=(
            "                      'rate_limited', 'waiting', 'queued', 'blocked')),",
            "'infra_stop', 'merge_rejected')),",
        ),
        replace=(
            (
                "'paused', 'abandoned',",
                "                     ('active', 'needs_human', 'completed', 'paused', "
                "'abandoned')),",
            ),
            (
                "'done_with_concerns', 'needs_context', 'rate_limited', 'config_error',",
                "                    'done_with_concerns', 'needs_context')),",
            ),
        ),
    )
    schema.insert_item(conn)
    schema.insert_session(conn)
    conn.commit()
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE work_items SET status = 'rate_limited' WHERE id = 'w1'")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE worker_sessions SET status = 'rate_limited' WHERE id = 's1'")
    conn.close()

    conn2 = db._connect(path)
    db.migrate(conn2)
    assert conn2.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    assert conn2.execute("SELECT count(*) FROM work_items").fetchone()[0] == 1
    assert conn2.execute("SELECT count(*) FROM worker_sessions").fetchone()[0] == 1

    cols = {r["name"] for r in conn2.execute("PRAGMA table_info(work_items)")}
    assert "retry_at" in cols
    row = conn2.execute("SELECT retry_at FROM work_items WHERE id = 'w1'").fetchone()
    assert row["retry_at"] is None  # pre-existing row: NULL, not "not rate limited yet"

    conn2.execute("UPDATE work_items SET status = 'rate_limited', retry_at = 'x' WHERE id = 'w1'")
    conn2.execute("UPDATE worker_sessions SET status = 'rate_limited' WHERE id = 's1'")
    assert conn2.execute("PRAGMA foreign_key_check").fetchall() == []
    index_names = {r[0] for r in conn2.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    assert "idx_worker_sessions_status" in index_names
