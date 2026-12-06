"""Helpers from `tests/test_waits.py`, shared with the
test files that import them."""

from __future__ import annotations

import pytest

from kraft import executor, policy, store
from kraft.adapters import forge
from support.harness import entry_of

ON_A_FORGE = entry_of({"setup_command": "", "forge": "github"})


def forge_node(node_id: str, target: str, **task) -> dict:
    """A one-task exec node running forge `target` (as tests/adapters/forge/nodes.py)."""
    return {
        "id": node_id,
        "kind": "exec",
        "tasks": [{"id": node_id, "kind": "forge", "target": target, **task}],
    }


@pytest.fixture(name="walk")
def fixture_walk(database, run_dirs, monkeypatch):
    """`await walk(fake, item)`: `executor.run` on `item` from its own cursor,
    with every forge task answered by `fake` -- the same re-entry the scheduler
    makes. Returns the run's status."""

    async def go(fake, it):
        monkeypatch.setattr(forge.run, "resolve", lambda name: fake)
        if it.status() == "waiting":
            await database.write(lambda c: store.mark_reentered(c, it.id))
        return await executor.run(
            database,
            run_dirs,
            work_item_id=it.id,
            # No stuck escalation: the tests that take it are about the stop,
            # not what answers it.
            policy=policy.Policy(
                loops={},
                default=policy.Cap(attempts=3, wall_clock_s=3600),
                auto_escalate_stuck=False,
            ),
            launch=executor.LaunchContext(repo_entry=ON_A_FORGE),
        )

    return go
