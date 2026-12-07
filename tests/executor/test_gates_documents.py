"""Which document a gate is about: the item's `docs/` copy, else the one an
older run left in its worktree's `.engineering/` (spec "Item files and IDs",
part 2). `test_gates.py` is over its line budget, so this is its own file."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from support.harness import write

from kraft import events, item_paths
from kraft.executor import gates

#: A node that writes the spec, and the gate that decides it.
_CHAIN = [
    {
        "id": "spec",
        "kind": "exec",
        "tasks": [
            {"id": "write", "kind": "agent", "harness": "fake", "prompt": "p", "produces": "spec"}
        ],
    },
    {"id": "spec_approval", "kind": "gate", "artifact": "spec"},
]


@pytest.mark.parametrize(
    ("written", "name"),
    [
        (["items/{w}/docs/spec.md", ".engineering/specs/{w}.md"], "items/{w}/docs/spec.md"),
        ([".engineering/specs/{w}.md"], ".engineering/specs/{w}.md"),
        ([], None),
    ],
    ids=["new-place", "older-worktree", "nothing-yet"],
)
async def test_the_gate_names_the_document_where_it_is(item_on, run_dirs, written, name):
    it = await item_on(_CHAIN, "spec_approval")
    for each in written:
        rel = each.format(w=it.id)
        write(*item_paths.locate(run_dirs, it.id, rel), "# spec\n")

    want = name.format(w=it.id) if name else None
    assert gates.gate_artifact(run_dirs, it.row(), "spec_approval") == want


_RESOLVED = {"node_id": "draft_merge_request", "files": ["calc.py"], "lent": True}
_DECLARED = {"node_id": "draft_merge_request", "files": ["calc.py"], "lent": False}
#: A workspace member's conflict, resolved by the node's own handler (Kraft-uf9ul).
_MEMBER = {**_DECLARED, "member": "repos/pkg"}


def _approved(gate, by):
    return ("gate_approved", {"gate": gate, "by": by})


def _final(chain_finalized=True, artifact="spec"):
    return SimpleNamespace(
        id="final_review", node=SimpleNamespace(chain_finalized=chain_finalized, artifact=artifact)
    )


@pytest.mark.parametrize(
    ("history", "gate", "flagged"),
    [
        ([_approved("spec_approval", "human"), _RESOLVED], _final(), True),
        ([_RESOLVED, _approved("final_review", "human")], _final(), False),
        ([_RESOLVED, _approved("spec_approval", "human")], _final(), True),
        ([_RESOLVED, _approved("final_review", "assistant")], _final(), True),
        ([_RESOLVED, _approved("final_review", "agent")], _final(), True),
        ([_DECLARED], _final(), True),
        ([_MEMBER], _final(), True),
        ([], _final(), False),
        ([_RESOLVED], _final(chain_finalized=False), None),
        ("planted", _final(), True),
        ("in-the-worktree", _final(), None),
        ("no-document", _final(), None),
        ([_RESOLVED], _final(artifact=None), None),
    ],
    ids=[
        "resolved-since-a-person-approved-an-earlier-gate",
        "a-person-approved-the-final-review-since",
        "a-person-approved-another-gate-since",
        "only-an-assistant-approved-the-final-review-since",
        "only-an-agent-approved-the-final-review-since",
        "resolved-by-the-nodes-own-handler",
        "resolved-in-a-workspace-member",
        "nothing-resolved",
        "a-gate-that-is-not-the-final-review",
        "a-worker-planted-the-temp-name-it-could-guess",
        "the-document-is-a-workers",
        "there-is-no-document",
        "a-final-review-with-no-artifact",
    ],
)
async def test_the_final_review_names_a_conflict_no_approval_covers(
    item_on, run_dirs, history, gate, flagged
):
    """Kraft-1l7se: a resolved rebase conflict since a person last approved
    the final review is named at the top of its document, replacing the
    section an earlier request wrote; with none, an old one is removed. Any
    other gate's document is left as it is (flagged None). A section it
    cannot write, in a worker's document or none, it returns the nodes of
    instead, for the gate's request to name (Kraft-ikp81)."""
    it = await item_on(_CHAIN, "spec_approval")
    name = item_paths.document_name(it.id, "spec")
    stale = f"{gates._RESOLVED_OPEN}\n> old\n{gates._RESOLVED_CLOSE}\n\n"
    where = history if history in ("in-the-worktree", "no-document") else None
    if where == "in-the-worktree":
        name = f".engineering/specs/{it.id}.md"
    root, rel = item_paths.locate(run_dirs, it.id, name)
    if where != "no-document":
        write(root, rel, stale + "# brief\n")
    if history == "planted":
        write(root, str(Path(rel).with_name(f".{Path(rel).name}.kraft-{os.getpid()}")), "")
    if isinstance(history, str):
        history = [_RESOLVED]
    for each in history:
        kind, payload = each if isinstance(each, tuple) else ("rebase_conflict_resolved", each)
        await it.database.write(lambda c, k=kind, p=payload: events.append(c, it.id, k, p))

    unflagged = gates.flag_resolved_conflicts(it.database, run_dirs, it.id, gate)

    nowhere = where or gate.node.artifact is None
    assert unflagged == (["draft_merge_request"] if nowhere else [])
    if where == "no-document":
        return
    text = item_paths.read_document(run_dirs, it.id, name)
    if flagged is None:
        assert text == stale + "# brief\n"
        return
    assert text.endswith("# brief\n") and "> old" not in text
    assert text.startswith(gates._RESOLVED_OPEN) == flagged
    if flagged:
        lent = _RESOLVED in history
        by = "the library's resolver" if lent else "its `on_conflict`"
        assert f"node `draft_merge_request`, by {by}" in text
        assert "`calc.py`" in text
        assert ("in workspace member `repos/pkg`;" in text) == (_MEMBER in history)
