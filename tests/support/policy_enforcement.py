"""Helpers from `tests/executor/test_policy_enforcement.py`, shared with the
test files that import them."""

from __future__ import annotations

import dataclasses

from kraft import escalate, events
from kraft.executor.context import LaunchContext
from support.harness import entry_of, v1_node

NO_SETUP = LaunchContext(repo_entry=entry_of({"setup_command": ""}))


TESTED = dataclasses.replace(
    NO_SETUP, repo_entry=entry_of({"setup_command": "", "test_command": "true"})
)


def _agent(task_id="implement", **fields):
    return {"id": task_id, "kind": "agent", "harness": "fake", "prompt": "Do it.", **fields}


def _node(*tasks, **fields):
    """A chain of one node, `implementation`, running `tasks`."""
    return [v1_node("implementation", tasks=tasks, **fields)]


#: With `network:`: a claude-shaped agent is refused a sandbox without one.
_SANDBOX = {
    "kind": "docker",
    "image": "kraft/policy:1",
    "network": {"runtime": {"allow": ["x.io"]}},
}


_OTHER = {"kind": "docker", "image": "kraft/other:2"}


_BUILTIN = {"id": "run", "kind": "builtin", "ref": "kraft.verify_changed_test_scopes"}


def _reviewed_gate(policy: dict) -> list[dict]:
    return [
        {
            "id": "spec",
            "kind": "exec",
            "tasks": [{"id": "w", "kind": "subprocess", "command": "true"}],
        },
        {
            "id": "spec_approval",
            "kind": "gate",
            "artifact": "spec",
            "policy": policy,
            "auto_review": _agent("reviewer"),
        },
    ]


async def _requested(it):
    await it.database.write(
        lambda c: events.append(
            c, it.id, "gate_requested", {"gate": "spec_approval", "node_id": "spec_approval"}
        )
    )


async def _escalate(it, auto):
    return await escalate.dispatch(
        it.database, it.run_dirs, work_item_id=it.id, message="help", launch=NO_SETUP, auto=auto
    )


def _sandboxed_elsewhere(sandbox: dict | None) -> list[dict]:
    """Four launches, one of which (`first`) may set `sandbox`; none of the
    others sets one of its own."""
    first = _agent("first", **({"policy": {"sandbox": sandbox}} if sandbox else {}))
    return [
        {"id": "a", "kind": "exec", "tasks": [first]},
        {
            "id": "b",
            "kind": "exec",
            "tasks": [{"id": "s", "kind": "subprocess", "command": "true"}],
        },
        {"id": "c", "kind": "exec", "tasks": [_BUILTIN]},
        {"id": "d", "kind": "exec", "tasks": [_agent("later")]},
    ]
