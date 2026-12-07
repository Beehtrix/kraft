"""Helpers from `test_chains.py`, shared with the test files that import
them."""

from __future__ import annotations

import textwrap
from pathlib import Path


def write_library(dir: Path, library: str, chains: dict[str, str]) -> Path:
    """A library at `dir`: `library.yaml` holding `library` (none when it is
    empty) and one `chains/<name>.yaml` per entry, each text dedented."""
    dir.mkdir(parents=True, exist_ok=True)
    if library:
        (dir / "library.yaml").write_text(textwrap.dedent(library))
    if chains:
        (dir / "chains").mkdir(exist_ok=True)
    for name, text in chains.items():
        (dir / "chains" / f"{name}.yaml").write_text(textwrap.dedent(text))
    return dir


#: Its `tasks:` section comes last, so a test can append entries to it.
LIBRARY = textwrap.dedent(
    """\
    steering:
      tidy:
        instructions: Keep it tidy.
      short:
        instructions: Keep it short.
    tasks:
      worker:
        kind: agent
        harness: claude
        prompt: Do the work.
    """
)


#: The bundled `default` chain's nodes, in order.
DEFAULT_IDS = """
    spec spec_approval plan plan_approval chain_revision chain_revision_approval
    implementation verification work_brief local_review describe_merge_request
    draft_merge_request merge_request_feedback work_item_summary final_review
    mark_ready external_approval merge post_merge_ci
""".split()
