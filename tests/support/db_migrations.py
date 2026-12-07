"""Helpers from `tests/test_db_migrations.py`, shared with the
test files that import them."""

from kraft import db

# The worker_sessions columns schema v4 added. Old-schema fixtures are built by
# subtraction from the current SCHEMA_SQL, so `_build_old_db` has to name what
# to remove for every version.
V4_COLS = (
    "-- usage capture",
    "started_at     TEXT,",
    "round          INTEGER",
    "model          TEXT",
    "tokens_in",
    "tokens_out",
    "cost_usd",
    "wall_ms",
)


def _build_old_db(conn, version, *, drop_lines=(), skip_stmts=(), replace=()):
    """Hand-build a pre-current schema: SCHEMA_SQL minus some lines/statements.

    `replace` is (needle, replacement-line) pairs for a line that has to change
    shape rather than disappear — a CHECK constraint that gained a value, say.
    """

    def rewrite(ln):
        for needle, new in replace:
            if needle in ln:
                return new
        return ln

    # columns and tables introduced after `version` were not there yet — decided
    # before the schema is built, or the drop never reaches it
    if version < 3:
        drop_lines = (*drop_lines, "session_summary_ref")
    if version < 4:
        drop_lines = (*drop_lines, *V4_COLS)
    if version < 7:
        drop_lines = (*drop_lines, "submodules", "root_merge_policy", "-- cross-repo")
    if version < 8:
        drop_lines = (*drop_lines, "attachments      TEXT,")
    if version < 9:
        drop_lines = (*drop_lines, "base_ref         TEXT,")
    if version < 11:
        drop_lines = (*drop_lines, "bead_cwd")
    if version < 13:
        drop_lines = (*drop_lines, "description", "-- the brief this work item's")
    if version < 14:
        drop_lines = (
            *drop_lines,
            "branch           TEXT,",
            "-- the git branch this item's",
            "-- Computed once at intake",
            "-- NULL on items created before the column",
        )
    if version < 16:
        drop_lines = (
            *drop_lines,
            "implements_beads TEXT,",
            "-- sub-bead ids this item's description names",
            "-- from `description` at intake",
            "-- alongside `bead_id` on completion",
        )
    if version < 17:
        drop_lines = (*drop_lines, "retry_at         TEXT,", "-- set while status = 'rate_limited'")
    if version < 20:
        drop_lines = (*drop_lines, "escalation_session_id TEXT,")
    if version < 21:
        drop_lines = (*drop_lines, "auto_gate        INTEGER NOT NULL DEFAULT 0,")
    if version < 22:
        drop_lines = (*drop_lines, "agent_overrides TEXT,")
    if version < 25:
        drop_lines = (
            *drop_lines,
            "budget_set INTEGER NOT NULL DEFAULT 0,",
            "budget_usd REAL,",
            "node_overrides TEXT,",
        )
    if version < 26:
        drop_lines = (
            *drop_lines,
            "archived_at      TEXT,",
            "archived_by      TEXT,",
            "-- who and when a completed/abandoned item was archived",
            '-- NULL means "not archived". Never set on any other status',
            "-- does not change `status`",
            "-- abandoned. 'you' | 'auto', enforced in kraft.store, not by a CHECK:",
            "-- the two writers are archive_work_item's only two callers.",
        )
    if version < 28:
        drop_lines = (
            *drop_lines,
            "ci_pipeline_ref  TEXT,",
            "-- GitLab pipeline pinned by the last `on.ci.poll` read",
        )
    if version < 29:
        drop_lines = (*drop_lines, "thread         INTEGER NOT NULL DEFAULT 1,")
    if version < 32:
        drop_lines = (
            *drop_lines,
            "current_step     INTEGER",
            "-- the step group `current_node_id`",
            "-- resumed the node past its first",
        )
    if version < 31:
        drop_lines = (
            *drop_lines,
            "command        TEXT",
            "-- the exact command a subprocess session ran (Kraft-s7c04.35)",
            "-- every non-subprocess kind and for every row written before this column",
            "-- existed",
        )
        # `command` is the last worker_sessions column -- dropping it leaves
        # head_sha's own trailing comma dangling before the closing `);`.
        replace = (*replace, ("head_sha       TEXT,", "head_sha       TEXT"))
    if version < 33:
        drop_lines = (
            *drop_lines,
            "materialized_chain TEXT,",
            "run_chain        TEXT,",
            "-- template schema V1's immutable work-item input",
            "-- Beside `chain_definition`, not replacing it",
        )
    elif version < 35:
        # `_MIGRATIONS[32]` reserved `run_fork_parent`; `_MIGRATIONS[34]` drops
        # it for `run_chain`.
        replace = (*replace, ("run_chain        TEXT,", "run_fork_parent  TEXT,"))
    if version < 35:
        skip_stmts = (*skip_stmts, "run_forks")
    if version < 36:
        drop_lines = (
            *drop_lines,
            "policy_override TEXT,",
            "-- the item's own policy override",
            "-- JSON, item-wide fields plus `paths`",
            "-- none. Layered onto the snapshot",
            "-- (`store.materialized_chain_of`), never written into it.",
        )
    if version < 37:
        drop_lines = (*drop_lines, "tokens_cache_", "-- cache writes and reads, apart")
    if version < 39:
        drop_lines = (
            *drop_lines,
            "harness        TEXT",
            "-- the harnesses.yaml harness an agent session ran on",
            "-- session re-adopted after a restart reads its log",
            "-- NULL for every non-agent session and every row older",
            "-- read as claude, the only harness",
        )
        # `harness` is the last worker_sessions column: `command` loses its comma.
        replace = (*replace, ("command        TEXT,", "command        TEXT"))
    if version < 40:
        skip_stmts = (*skip_stmts, "node_runs", "reviews", "review_threads", "review_comments")
    if version < 41:
        drop_lines = (*drop_lines, "cost_estimated")
        # Harmless when `harness` was already dropped (version < 39): the line
        # is gone by then and this pattern matches nothing. Between 39 and 41
        # `harness` is worker_sessions' last surviving column once
        # `cost_estimated` is dropped, so its own trailing comma must go too.
        replace = (*replace, ("harness        TEXT,", "harness        TEXT"))
    if version < 43:
        drop_lines = (
            *drop_lines,
            "sandbox        TEXT",
            "-- the sandbox backend a session ran in",
            "-- session is cleaned up by the one it used",
            "-- NULL for an unsandboxed session and every row older",
            '-- read as "ask every backend"',
        )
        # Harmless when `cost_estimated` was already dropped (version < 41).
        cost = "cost_estimated INTEGER NOT NULL DEFAULT 0"
        replace = (*replace, (f"{cost},", cost))
    if version < 44:
        drop_lines = (
            *drop_lines,
            "egress         TEXT",
            "-- a sandboxed session's egress lists",
            "-- them, JSON {",
            "-- reattach re-opens its channel",
            "-- NULL: no `network`",
        )
        # Harmless when `sandbox` was already dropped (version < 43).
        replace = (*replace, ("sandbox        TEXT,", "sandbox        TEXT"))
    if version < 45:
        drop_lines = (
            *drop_lines,
            "stop_kind        TEXT,",
            "-- the reason a `needs_human`/`waiting`/`rate_limited` row is stopped",
            "-- (`store.StopKind`, Kraft UI v2",
            "-- column existed. `work_items_stop_kind_clear` clears it",
            "-- row leaves that set, so it can never point at a stop that is over.",
        )
    if version < 46:
        drop_lines = (
            *drop_lines,
            "events.node_id (Kraft UI v2",
            "-- the node this event is about, or NULL for an item-level event",
            "-- (`events.append`, Kraft UI v2",
            "-- `node_id`/`node` key, or passed explicitly by an emitter that knows its",
            "-- node but does not name it in the payload.",
            "CREATE INDEX idx_events_node",
        )
    if version < 51:
        drop_lines = (*drop_lines, "start_side", "quote")
    if version < 52:
        drop_lines = (
            *drop_lines,
            "repository     TEXT",
            "-- the repository a fanned-out run",
            "-- in the item's frozen target. NULL for",
            "-- single-repository item's, and every row",
        )
        # `repository` is the last worker_sessions column: `egress` loses its comma
        # (harmless when `egress` was already dropped, version < 44).
        replace = (*replace, ("egress         TEXT,", "egress         TEXT"))
    if version < 53:
        # `queued` joined the status CHECK; this needle serves versions 23 to 52.
        drop_lines = (*drop_lines, "queued_request", "-- the start request a", "-- {verb, body,")
        drop_lines = (*drop_lines, "(`store.queue_work_item`).")
        replace = (
            *replace,
            ("'waiting', 'queued'", "                      'rate_limited', 'waiting')),"),
        )
    if version < 54:
        # `blocked` joined the status CHECK; this needle serves version 53 only,
        # the earlier ones for this line match first.
        drop_lines = (
            *drop_lines,
            "depends_on       TEXT,",
            "-- the work items this one comes after",
            "-- and only ever shortened",
        )
        replace = (
            *replace,
            ("'queued', 'blocked'", "                      'rate_limited', 'waiting', 'queued')),"),
        )
    if version < 55:
        # The (work item, id) key: older versions keyed a session by `id` alone,
        # with no index on it. `repository` loses its comma (harmless when it was
        # already dropped, version < 52).
        drop_lines = (
            *drop_lines,
            "PRIMARY KEY (work_item_id, id)",
            "-- a session's id is unique only within",
            "-- and a row from before that keeps",
            "idx_worker_sessions_id",
            "-- a flat `/worker-sessions/{sid}` route",
        )
        replace = (
            *replace,
            ("-- unique only with work_item_id", "  id             TEXT PRIMARY KEY,"),
            ("repository     TEXT,", "  repository     TEXT"),
        )
    if version < 57:
        drop_lines = (*drop_lines, "runner         TEXT")
    if version < 58:
        drop_lines = (*drop_lines, "one_off_chain", "one_off_approval", "one_off_pending")
    if version < 59:
        drop_lines = (*drop_lines, "forge_pins", "-- {mount: {account, backend}}")
    if version < 60:
        drop_lines = (*drop_lines, "slice", "parent_id", "docs_commit", "pinned_head")
        drop_lines = (*drop_lines, "group_state", "paused_by_parent", "while a child")
        skip_stmts = (*skip_stmts, "idx_work_items_slice")
    if version < 61:
        drop_lines = (*drop_lines, "measurement")
    if version < 62:
        drop_lines = (*drop_lines, "takeover", "cli_session_id")
    drop_lines += ("(v64)", "provider_id", "_in_place", "takeover_agent") if version < 64 else ()
    drop_lines += ("ran on an ACP", "caps read it", "acp            INT") if version < 63 else ()
    if version < 56:
        old = "                    'waiting', 'conflict', 'infra', 'infra_stop')),"
        replace = (*replace, ("'infra_stop', 'merge_rejected')),", old))
    added = {2: "retry_counters", 6: "auth_sessions", 18: "work_item_repos", 47: "review_viewed"}
    added |= {48: "config_drafts", 49: "item_drafts", 50: "intake_checks"}
    skip_stmts = (*skip_stmts, *(t for since, t in added.items() if version < since))
    schema = "\n".join(
        rewrite(ln) for ln in db.SCHEMA_SQL.splitlines() if not any(d in ln for d in drop_lines)
    )
    conn.execute("BEGIN")
    for stmt in (x.strip() for x in schema.split(";")):
        if stmt and not any(skip in stmt for skip in skip_stmts):
            conn.execute(stmt)
    conn.execute(f"PRAGMA user_version = {version}")
    conn.commit()
