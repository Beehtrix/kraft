"""Helpers from `tests/test_policy_tool_names.py`, shared with the
test files that import them."""

from __future__ import annotations


def with_a_frozen_rule(raw: str, field: str = "allowed_tools") -> str:
    """`raw`, a stored snapshot, as a build before Kraft-9i6xy could have
    frozen it: its first node's policy lists a scoped rule."""
    import json

    doc = json.loads(raw)
    doc["chain"]["nodes"][0]["policy"] = {field: ["Bash(git *)"]}
    return json.dumps(doc)
