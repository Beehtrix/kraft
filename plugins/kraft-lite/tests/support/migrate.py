"""Helpers from `test_migrate.py`, shared with the test files that import
them."""

from __future__ import annotations

import json
from pathlib import Path

import kl
import kl_migrate

TEMPLATE = "kl-aaaaaaaa"


NODES = list(kl_migrate.LEGACY_NODES)


def snapshot(cwd: Path) -> dict[str, bytes]:
    return {str(p.relative_to(cwd)): p.read_bytes() for p in sorted(cwd.rglob("*")) if p.is_file()}


def legacy_run(
    cwd: Path,
    *,
    at: str = "implementation",
    state: str = "open",
    gate: str | None = None,
    attempt: int = 0,
    note: str | None = None,
    waited: int | None = None,
    template: str = "default",
    chain_id: str = TEMPLATE,
    sliced: bool = False,
    keep_epic: bool = True,
) -> str:
    """A run as the pre-V1 plugin left it: frozen on the legacy `template`, the
    nodes before `at` closed, `at` in `state`, the rest open. Its gate node
    carries the gate it is blocked at, its attempts and any rejection note."""
    nodes = [{"id": n, "tasks": [], "gate_after": None, "fix_loop": None} for n in NODES]
    frozen = cwd / ".kraft-lite" / "chains" / f"{chain_id}.json"
    frozen.parent.mkdir(parents=True, exist_ok=True)
    frozen.write_text(json.dumps({"id": template, "nodes": nodes, "loops": {}}))
    epic = {
        "_type": "issue",
        "id": chain_id,
        "title": "A feature",
        "status": "closed",
        "description": f"Kraft Lite chain run of template {template!r}.",
        "labels": [f"{kl.CHAIN_LABEL}{template}"],
        "dependencies": [],
    }
    records, previous = [epic], chain_id
    for number, node in enumerate(NODES):
        status = "closed" if number < NODES.index(at) else "open"
        labels = [f"{kl.NODE_LABEL}{node}"]
        description = f"hooks: on.{node}"
        if node == at:
            status = state
            labels += [f"{kl.ATTEMPT_LABEL}{attempt}", f"{kl.SPENT_LABEL}{attempt}"]
            if gate:
                labels += [f"{kl.GATE_LABEL}{gate}", f"{kl.BLOCKED_LABEL}2026-10-20T10:00:00Z"]
            if waited is not None:
                labels.append(f"{kl.WAITED_LABEL}{waited}")
            if note:
                description += f"\n{note}"
        node_id = f"{chain_id}.{node}"
        records.append(
            {
                "_type": "issue",
                "id": node_id,
                "title": node,
                "status": status,
                "description": description,
                "labels": labels,
                "dependencies": [kl._dep(node_id, previous)],
            }
        )
        previous = node_id
    if sliced:
        records.append(
            {
                "_type": "issue",
                "id": "ksr-aaaaaaaa",
                "title": "run",
                "status": "open",
                "labels": [f"{kl.RUN_LABEL}{chain_id}", f"{kl.MODE_LABEL}feature"],
                "dependencies": [],
            }
        )
    kl.append_jsonl(cwd / ".kraft-lite" / "chain.jsonl", records if keep_epic else records[1:])
    return chain_id


def stored(cwd: Path) -> dict[str, dict]:
    return {r["id"]: r for r in kl.read_jsonl(cwd / ".kraft-lite" / "chain.jsonl")}
