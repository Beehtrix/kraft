"""Helpers from `tests/executor/test_walk_early.py`, shared with the
test files that import them."""

import json
import shlex
import sys
from pathlib import Path

import pytest

from kraft import executor
from kraft import policy as _policy
from kraft.executor import dispatch, walk
from support.chain_builders import v1_node, v1_task
from support.harness import entry_of

REVIEWER = Path(__file__).resolve().parents[1] / "support" / "fake_reviewer.py"


CLEAN = {"status": "done", "findings": []}


RED = {"status": "failed", "findings": []}


FIX = shlex.join(["sh", "-c", "echo x >> fixed.txt && git add fixed.txt && git commit -qm fix"])


#: The tasks `script` runs for real: the reporters and the fix.
REAL = frozenset({"bots", "triage", "ci", "fix"})


POLICY = _policy.Policy(loops={}, default=_policy.Cap(9, 3600))


LAUNCH = executor.LaunchContext(repo_entry=entry_of({"setup_command": ""}))


class Judge:
    """What the stand-in judge answers: `verdicts` in turn, the last repeating, and
    the `round` of every call in `rounds`."""

    def __init__(self):
        self.verdicts = ["continue"]
        self.rounds: list[int] = []


@pytest.fixture(name="judge")
def fixture_judge(monkeypatch) -> Judge:
    """`dispatch.judge_verdict` answered by a `Judge` rather than by a session."""
    stand_in = Judge()

    async def fake(*args, round, **kw):
        stand_in.rounds.append(round)
        verdicts = stand_in.verdicts
        return (verdicts.pop(0) if len(verdicts) > 1 else verdicts[0]), "why"

    monkeypatch.setattr(dispatch, "judge_verdict", fake)
    return stand_in


def _found(message, severity="critical", *, status="done", source="reviewer", **extra) -> dict:
    """One result entry holding one finding."""
    finding = {
        "severity": severity,
        "message": message,
        "file": "a.py",
        "line": 1,
        "source_plugin": source,
        **extra,
    }
    return {"status": status, "findings": [finding]}


def _reporting(tmp_path, task_id, entries) -> dict:
    """A task that answers `entries` in turn, one per run."""
    plan = tmp_path / f"{task_id}-plan.json"
    plan.write_text(json.dumps(list(entries)))
    return v1_task(task_id, command=shlex.join([sys.executable, str(REVIEWER), str(plan)]))


def _node(tmp_path, *, bots=(CLEAN,), triage=(CLEAN,), ci=(CLEAN,), on_failure=False, early=True):
    """Node `n`: the bots, the triage, then the CI wait (and a scripted `hold`)."""
    steps = [
        {"id": "wait", "tasks": [_reporting(tmp_path, "bots", bots)]},
        {"id": "review", "tasks": [_reporting(tmp_path, "triage", triage)]},
        {"id": "ci", "tasks": [_reporting(tmp_path, "ci", ci), v1_task("hold")]},
    ]
    fix_loop = {"tasks": [v1_task("fix", command=FIX)], "judge": v1_task("judge"), "early": early}
    extra = {"on_failure": {"tasks": [v1_task("repair")]}} if on_failure else {}
    return v1_node("n", steps=steps, fix_loop=fix_loop, **extra)


async def _walk(it, start_step=0):
    """`walk_node` over the item's only node."""
    return await walk.walk_node(
        it.database,
        it.run_dirs,
        it.id,
        it.chain.chain.nodes[0],
        it.row(),
        it.repo,
        policy=POLICY,
        launch=LAUNCH,
        start_step=start_step,
    )


def _cycles(it) -> list[int]:
    """The cycle of each `findings_measured` event."""
    return [e["payload"]["cycle"] for e in it.events("findings_measured")]
