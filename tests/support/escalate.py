"""Helpers from `tests/test_escalate.py`, shared with the
test files that import them."""

from __future__ import annotations

import pytest

from kraft import store
from support.harness import v1_chain, write_harness_profiles

#: The chain the escalation tests' items are on: an escalation turn runs under the policy of
#: the node its item stopped at, read from the item's snapshot (Kraft-l8ype).
_NODE = {
    "id": "implementation",
    "kind": "exec",
    "tasks": [{"id": "work", "kind": "subprocess", "command": "true"}],
}


_CHAIN = v1_chain([_NODE], repo="/r")


@pytest.fixture(autouse=True, name="escalation_profile")
def fixture_escalation_profile(tmp_path, monkeypatch):
    """The profile `escalate.ESCALATION_TASK` selects, in the test's own
    templates dir: an escalation turn resolves its harness like any agent task,
    so without one every escalation turn would stop as a config error."""
    templates = tmp_path / "escalation-templates"
    write_harness_profiles(
        templates, {"claude": {"provider": "claude", "defaults": {"model": "sonnet"}}}
    )
    monkeypatch.setenv("KRAFT_CONFIG_DIR", str(templates))
    return templates


async def _seed_needs_human(database, rd, wid: str, chain=None, node="implementation") -> None:
    await database.write(
        lambda c: store.create_work_item(
            c,
            id=wid,
            bead_id=None,
            title="the thing that broke",
            description="fix the widget so it stops throwing",
            repo=str(rd.base),
            chain_template="quick-task",
            chain_definition="{}",
            materialized_chain=(chain or _CHAIN).to_json(),
        )
    )
    await database.write(lambda c: store.enter_node(c, wid, node))
    await database.write(
        lambda c: store.mark_needs_human(
            c, wid, node, "task failed in node implementation", kind="failed"
        )
    )
