"""Helpers from `tests/api/test_gates.py`, shared with the
test files that import them."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path


def _create_running_session(wid: str, session_id: str, node_id: str, *, pid: int) -> None:
    """A live `worker_sessions` row on `node_id`, `hook_point='gate_review'`
    -- the shape a gate's in-flight `auto_escalate` review leaves, without
    actually dispatching an agent."""
    conn = sqlite3.connect(Path(os.environ["KRAFT_RUN_DIR"]) / "orchestrator.db")
    try:
        conn.execute(
            "INSERT INTO worker_sessions (id, work_item_id, node_id, hook_point, pid, "
            "log_path, result_path, status, created_at) VALUES (?, ?, ?, 'gate_review', ?, "
            "'x', 'x', 'running', datetime('now'))",
            (session_id, wid, node_id, pid),
        )
        conn.commit()
    finally:
        conn.close()
