"""Helpers from `tests/api/test_board_stop.py`, shared with the
test files that import them."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

from kraft import store
from support.harness import v1_chain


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
