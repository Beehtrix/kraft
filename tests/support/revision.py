"""Helpers from `tests/templates/test_revision.py`, shared with the
test files that import them."""


def _run(id: str, **kw) -> dict:
    return {
        "id": id,
        "kind": "exec",
        "tasks": [{"id": "run", "kind": "subprocess", "command": "true"}],
        **kw,
    }
