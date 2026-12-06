"""Helpers from `tests/skills/test_gate_review.py`, shared with the
test files that import them."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from kraft import executor, gate_review, item_paths, store
from kraft import policy as _policy
from kraft.executor import walk
from kraft.templates.environment import WorkItemTarget
from support.harness import (
    v1_chain,
    v1_item,
    v1_node,
    v1_task,
    write_harness_profiles,
    write_own_result,
)


@pytest.fixture(autouse=True)
def _claude_profile():
    """`_reviewer` selects profile `claude`, on the provider of that name."""
    write_harness_profiles(
        Path(os.environ["KRAFT_HOME"]) / "config", {"claude": {"provider": "claude"}}
    )


def _reviewer(**extra):
    """The gate's own declared reviewing task (`GateNode.auto_review`). Every
    test that uses it monkeypatches its launch out; `claude` is only what
    `resolve_agent_task` resolves a command from."""
    return {"id": "reviewer", "kind": "agent", "harness": "claude", "prompt": "Review it.", **extra}


def _chain(rd, **keys):
    """spec (exec) -> spec_approval (gate, artifact: spec, reviewed, plus `keys`)."""
    gate = v1_node(
        "spec_approval", "gate", artifact="spec", reject_to="spec", auto_review=_reviewer(), **keys
    )
    return v1_chain([v1_node("spec", tasks=[v1_task("author")]), gate], repo=rd.base)


def _gate(rd, **keys):
    return _chain(rd, **keys).chain.nodes[1]


async def _seed(database, rd, wid):
    await v1_item(
        database,
        _chain(rd),
        repo=rd.base,
        wid=wid,
        title="the widget",
        description="make it stop throwing",
        auto_gate=True,
    )
    await database.write(lambda c: store.enter_node(c, wid, "spec_approval"))
    await database.write(lambda c: store.request_gate(c, wid, "spec_approval", "spec_approval"))
    doc = item_paths.docs_dir(rd, wid) / "spec.md"
    doc.parent.mkdir(parents=True, exist_ok=True)
    doc.write_text("# the design\n")


def _fake_agent(result: dict | None, seen: dict):
    async def fake_run_agent_task(db, run_dirs, *, session_id, **kw):
        seen["kwargs"] = kw
        seen["session_id"] = session_id
        if result is not None:
            write_own_result(run_dirs, kw["work_item_id"], session_id, result)
        return result.get("status", "done") if result else "failed"

    return fake_run_agent_task


def _chain2(rd, *, auto_review=True, target=None, harness="claude", **keys):
    """implementation (exec) -> human_review_approval (gate, reject_to
    implementation, reviewed unless `auto_review=False`, plus `keys`)."""
    gate = v1_node("human_review_approval", "gate", reject_to="implementation", **keys)
    if auto_review:
        gate["auto_review"] = _reviewer(harness=harness)
    return v1_chain(
        [v1_node("implementation", tasks=[v1_task("build")]), gate], repo=rd.base, target=target
    )


_IN_PLACE = WorkItemTarget.for_repository("sample", in_place=True)


POLICY = _policy.Policy(loops={}, default=_policy.Cap(attempts=2, wall_clock_s=3600))


async def _seed_at_gate(database, rd, wid, chain, *, auto_gate, repo=None):
    await v1_item(
        database,
        chain,
        repo=repo or rd.base,
        wid=wid,
        title="the widget",
        description="make it stop throwing",
        auto_gate=auto_gate,
    )
    await database.write(lambda c: store.enter_node(c, wid, "human_review_approval"))
    await database.write(
        lambda c: store.request_gate(c, wid, "human_review_approval", "human_review_approval")
    )


async def _passthrough_approve(row, gate, **_kw):
    """What `kraft.api.routes.gates.apply_approval` returns for a gate with nothing to splice."""
    return walk.chain_of(row).chain.nodes, None


async def _review_from_gate(
    database, rd, chain=None, *, auto_gate, wid="w1", on_approve=_passthrough_approve
):
    """Enter `kraft.executor.gates.review_gates` exactly as `run` does when
    its walk stopped at a gate."""
    await _seed_at_gate(database, rd, wid, chain or _chain2(rd), auto_gate=auto_gate)
    return await _review_gates(database, rd, wid=wid, on_approve=on_approve)


def _review_gates(database, rd, *, wid="w1", on_approve=_passthrough_approve):
    return executor.review_gates(
        "awaiting_gate",
        database,
        rd,
        work_item_id=wid,
        policy=POLICY,
        launch=executor.LaunchContext(repo_entry=None, skills_dir=None),
        bd_cwd=None,
        on_approve=on_approve,
    )


def _stub_review(monkeypatch, verdict, note="because the migration is missing"):
    async def fake_review(db, run_dirs, **kw):
        return verdict, note

    monkeypatch.setattr(gate_review, "review", fake_review)


def _stub_walk(monkeypatch, calls, status="completed"):
    async def fake_run_once(db, run_dirs, **kw):
        calls.append((kw.get("start_index"), kw.get("steer")))
        return status

    monkeypatch.setattr("kraft.executor.walk.run_once", fake_run_once)
