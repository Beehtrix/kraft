"""Helpers from `tests/adapters/forge/replies/test_record.py`, shared with the
test files that import them."""

from __future__ import annotations

_PAYLOAD = {
    "op": "reply",
    "node_id": "n",
    "repo": "/repo",
    "thread": "T1",
    "kind": "declined",
    "body_sha256": "0" * 64,
    "head": "abc123",
    "round": 0,
    "session": "s1",
}
