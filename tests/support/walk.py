"""Helpers from `tests/executor/test_walk.py`, shared with the
test files that import them."""

import shlex

from kraft import executor, store
from kraft import policy as _policy
from support.harness import entry_of

#: A repo that deliberately needs no preparation. Most walk tests are about
#: chain walking, not environments.
NO_SETUP = entry_of({"setup_command": ""})


#: The same, on a forge: a V1 forge task runs on `backend: auto`, which reads
#: the forge off the repo entry. Without one the task fails in-process on the
#: missing forge before the patched `resolve` is ever asked for a backend.
FORGE_REPO = entry_of({"setup_command": "", "forge": "github"})


def _agent(task_id="implement", **fields):
    return {"id": task_id, "kind": "agent", "harness": "fake", "prompt": "Do it.", **fields}


def _sub(task_id, argv):
    return {"id": task_id, "kind": "subprocess", "command": shlex.join(argv)}


def _forge_task(task_id, target):
    return {"id": task_id, "kind": "forge", "target": target}


def _exec(node_id, *tasks, **fields):
    return {"id": node_id, "kind": "exec", "tasks": list(tasks), **fields}


def _walk(it, *, repo_entry=NO_SETUP, **kwargs):
    """`run_once` over the item: one walk of its chain from `start_index`."""
    return executor.run_once(
        it.database,
        it.run_dirs,
        work_item_id=it.id,
        launch=executor.LaunchContext(repo_entry=repo_entry),
        **kwargs,
    )


def _loop_policy(tmp_path, attempts=9):
    path = tmp_path / "policy.yaml"
    path.write_text(f"default: {{ attempts: {attempts}, wall_clock_s: 3600 }}\n")
    return _policy.load_policy(path)


def _stop_reason(it):
    return it.events("work_item_needs_human")[-1]["payload"]["reason"]


def _counter(it, key):
    return it.database.read(lambda c: store.read_counter(c, it.id, key))
