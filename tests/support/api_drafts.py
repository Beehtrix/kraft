"""Helpers from `tests/api/test_drafts.py`, shared with the
test files that import them."""

from __future__ import annotations

#: About 30,000 nodes: past a one-off chain's bound, well inside a library save's.
WIDE = "a: &a [" + ",".join(["1"] * 1000) + "]\nb: [" + ",".join(["*a"] * 30) + "]\n"
