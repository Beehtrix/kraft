"""Helpers from `tests/adapters/forge/test_run_reply_wait.py`, shared with the
test files that import them."""

from __future__ import annotations


def _ended(run_forge):
    return [e["outcome"] for e in run_forge.events("external_wait_ended")]
