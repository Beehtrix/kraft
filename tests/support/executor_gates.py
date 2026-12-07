"""Helpers from `tests/executor/test_gates.py`, shared with the
test files that import them."""

from kraft import events, executor
from kraft import policy as _policy
from kraft.executor import gates as gates_module
from support.harness import NO_SETUP_LAUNCH


def _no_review(monkeypatch, why):
    def _boom(*a, **kw):
        raise AssertionError(why)

    monkeypatch.setattr(gates_module.gate_review, "review", _boom)


def _exec(node_id, task_id="run"):
    return {
        "id": node_id,
        "kind": "exec",
        "tasks": [{"id": task_id, "kind": "subprocess", "command": "true"}],
    }


def _agent_task(id="reviewer", **kw):
    return {"id": id, "kind": "agent", "harness": "fake", "prompt": "review it", **kw}


def _reviewed(*, declare=True):
    """spec -> spec_approval, whose gate declares an agent reviewer (or not)."""
    return [
        _exec("spec", "write"),
        {
            "id": "spec_approval",
            "kind": "gate",
            "artifact": "spec",
            "reject_to": "spec",
            **({"auto_review": _agent_task()} if declare else {}),
        },
    ]


def _cap(attempts):
    return _policy.Policy(loops={}, default=_policy.Cap(attempts=attempts, wall_clock_s=3600))


async def _requested(it, gate="spec_approval"):
    await it.database.write(
        lambda c: events.append(c, it.id, "gate_requested", {"gate": gate, "node_id": gate})
    )


def _review(it, **kwargs):
    return gates_module.review_gates(
        "awaiting_gate", it.database, it.run_dirs, work_item_id=it.id, **kwargs
    )


async def _resolved(value):
    return value


def _walk(it, **kwargs):
    return executor.run_once(
        it.database, it.run_dirs, work_item_id=it.id, launch=NO_SETUP_LAUNCH, **kwargs
    )
