"""Helpers from `tests/executor/test_measurement.py`, shared with the
test files that import them."""


def _agent(task_id, **fields):
    return {"id": task_id, "kind": "agent", "harness": "fake", "prompt": "Do it.", **fields}


def _builtin(task_id):
    return {"id": task_id, "kind": "builtin", "ref": "kraft.verify_changed_test_scopes"}


_NEEDS_CONTEXT_NODE = {
    "id": "verify",
    "kind": "exec",
    "tasks": [_builtin("suite")],
    "fix_loop": {"tasks": [_agent("fix")], "judge": _agent("judge")},
}
