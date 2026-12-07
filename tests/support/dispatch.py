"""Helpers from `tests/executor/test_dispatch.py`, shared with the
test files that import them."""

from kraft.executor import dispatch
from support.harness import NO_SETUP_LAUNCH, v1_chain, v1_walk


def _agent(task_id="implement", **fields):
    return {"id": task_id, "kind": "agent", "harness": "fake", "prompt": "Do it.", **fields}


def _exec(node_id, *tasks):
    return {"id": node_id, "kind": "exec", "tasks": list(tasks)}


async def _dispatch_each_node(it, *, launch=None, **kwargs):
    """`dispatch_node` on the first task of each of the item's nodes, in order."""
    for node in it.chain.chain.nodes:
        await dispatch.dispatch_node(
            it.database,
            it.run_dirs,
            node.steps[0].tasks[0],
            node,
            it.row(),
            it.repo,
            launch=launch,
            **kwargs,
        )


async def _dispatch_one(it, launch=NO_SETUP_LAUNCH):
    node = it.chain.chain.nodes[0]
    return await dispatch.dispatch_node(
        it.database, it.run_dirs, node.steps[0].tasks[0], node, it.row(), it.repo, launch=launch
    )


def _one_task(raw, node_id="verify", step_id="checks"):
    return [{"id": node_id, "kind": "exec", "steps": [{"id": step_id, "tasks": [raw]}]}]


def _walk(tmp_path, repo, chain, **kwargs):
    """File `chain` (node list or `ResolvedChain`) on `repo` and walk it once."""
    return v1_walk(tmp_path, v1_chain(chain, repo=repo), repo=repo, **kwargs)
