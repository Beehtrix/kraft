"""Helpers from `tests/api/test_review.py`, shared with the
test files that import them."""

from __future__ import annotations

from pathlib import Path

import pytest

from support.api import _await_gate, _review_early, _started

_REVIEW = pytest.mark.api_client(edit_templates=_review_early)


def _post(client, repo):
    return _started(
        client,
        {
            "title": "make the failing test pass",
            "repo": str(repo),
            "chain_template": "review-early",
        },
    )


def _worktree(client, wid) -> Path:
    return Path(client.get(f"/api/work-items/{wid}").json()["worktree_path"])


@pytest.fixture(name="gated")
def fixture_gated(client, repo, monkeypatch):
    """An item parked at its `chain_review` gate, attempt 1."""
    monkeypatch.setenv("KRAFT_FAKE_CLAUDE", "fix")
    wid = _post(client, repo)
    _await_gate(client, wid, "chain_review")
    return wid


def _new_thread(client, wid, **kw):
    body = {
        "body": "use a set",
        "file_path": "a.py",
        "side": "new",
        "start_line": 3,
        "end_line": 4,
        "label": "must_fix",
    }
    body.update(kw)
    return client.post(f"/api/work-items/{wid}/threads", json=body)
