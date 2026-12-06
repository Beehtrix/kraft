"""Helpers from `tests/executor/test_entry.py`, shared with the
test files that import them."""

from kraft import executor
from support.harness import isolated_bd, v1_resolved

_IMPLEMENT = """
- id: implementation
  kind: exec
  tasks: [{id: implement, kind: agent, harness: fake, prompt: do it}]
"""


def _quick_task():
    """The smallest V1 chain intake can file: one exec node, one agent task.
    `intake` takes a `ResolvedChain` and writes its `materialized_chain`
    column, which is the executor's only input."""
    return v1_resolved(_IMPLEMENT, chain_id="quick-task")


def _intake(database, run_dirs, tmp_path, chain=None, **kwargs):
    kwargs.setdefault("title", "t")
    kwargs.setdefault("repo", str(tmp_path))
    if "bd_cwd" not in kwargs:
        kwargs["bd_cwd"] = str(isolated_bd(tmp_path))
    return executor.intake(database, run_dirs, chain=chain or _quick_task(), **kwargs)
