"""Helpers from `tests/templates/test_step_outputs.py`, shared with the
test files that import them."""


def node(id: str = "n", **kw) -> dict:
    return {"kind": "exec", "id": id, **kw}
