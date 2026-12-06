"""Helpers from `tests/drafts/test_harnesses.py`, shared with the
test files that import them."""

from __future__ import annotations

URL = "/api/drafts/harnesses/harnesses"


def ops(client, *batch, query=""):
    return client.post(f"{URL}/ops{query}", json={"ops": list(batch)})


def access(state_of: dict[str, str]):
    return [{"op": "set_access", "harness": h, "state": s} for h, s in state_of.items()]
