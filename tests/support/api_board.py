"""Helpers from `tests/api/test_board.py`, shared with the
test files that import them."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

from kraft import events, store


def _seed_repo(client, wid, **kwargs):
    """Write a `work_item_repos` row directly — same reasoning as `_seed_events`:
    `Database` exposes only an async `write`, and a multi-repo item's row is
    otherwise only ever created by `ensure_worktree`/the §3a submodule scan,
    neither of which a detail-payload test needs to actually run."""
    db_path = Path(os.environ["KRAFT_RUN_DIR"]) / "orchestrator.db"
    conn = sqlite3.connect(db_path)
    mr_ref = kwargs.pop("mr_ref", None)
    try:
        row_id = store.add_repo(conn, work_item_id=wid, **kwargs)
        if mr_ref:
            store.update_repo_state(conn, row_id, merge_state="open", mr_ref=mr_ref)
        conn.commit()
    finally:
        conn.close()


def _seed_events(client, wid, payloads, event_type="findings_measured"):
    """Write events directly — no orchestration needed to test a read path.
    `Database` exposes only an async `write`, so this opens its own sqlite3
    connection to the run directory's database."""
    db_path = Path(os.environ["KRAFT_RUN_DIR"]) / "orchestrator.db"
    conn = sqlite3.connect(db_path)
    try:
        for payload in payloads:
            events.append(conn, wid, event_type, payload)
        conn.commit()
    finally:
        conn.close()


def _append(wid: str, type: str, payload: dict) -> int:
    conn = sqlite3.connect(Path(os.environ["KRAFT_RUN_DIR"]) / "orchestrator.db")
    conn.row_factory = sqlite3.Row
    try:
        seq = events.append(conn, wid, type, payload)
        conn.commit()
        return seq
    finally:
        conn.close()
