"""Helpers from `tests/test_analytics.py`, shared with the
test files that import them."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from kraft.usage import Usage

NOW = datetime(2026, 9, 4, 12, 0, tzinfo=UTC)


def _at(days: float) -> str:
    return (NOW - timedelta(days=days)).isoformat()


CHAIN = {
    "template_id": "default",
    "nodes": [
        {
            "id": "verify",
            "tasks": ["on.test.run"],
            "gate_after": None,
            "fix_loop": "verify_fix_loop",
        },
        {
            "id": "human_review",
            "tasks": ["on.human_review.requested"],
            "gate_after": "human_review_approval",
        },
        {"id": "merge", "tasks": ["on.merge"], "gate_after": None},
    ],
}


def _item(conn, wid, *, repo="/a", template="default", status="active", created):
    conn.execute(
        "INSERT INTO work_items (id, title, repo, chain_template, chain_definition, "
        "status, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (wid, wid, repo, template, json.dumps(CHAIN), status, created, created),
    )


def _session(conn, sid, wid, node, *, round=0, status="done", u: Usage | None = None, wall_ms=1000):
    conn.execute(
        "INSERT INTO worker_sessions (id, work_item_id, node_id, hook_point, log_path, "
        "result_path, status, attempt, created_at, round, tokens_in, tokens_out, cost_usd, "
        "wall_ms, tokens_cache_write, tokens_cache_read) "
        "VALUES (?, ?, ?, ?, 'l', 'r', ?, 1, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            sid,
            wid,
            node,
            f"on.{node}",
            status,
            _at(1),
            round,
            u.tokens_in if u else None,
            u.tokens_out if u else None,
            u.cost_usd if u else None,
            wall_ms,
            u.tokens_cache_write if u else None,
            u.tokens_cache_read if u else None,
        ),
    )


def _event(conn, wid, type_, payload, at):
    conn.execute(
        "INSERT INTO events (work_item_id, type, payload, created_at) VALUES (?, ?, ?, ?)",
        (wid, type_, json.dumps(payload), at),
    )
