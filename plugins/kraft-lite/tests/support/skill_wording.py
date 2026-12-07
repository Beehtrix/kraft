"""Helpers from `test_skill_wording.py`, shared with the test files that
import them."""

from __future__ import annotations


def section(body: str, number: int) -> str:
    """One numbered `## N.` section of a skill, whitespace flattened; 0 is the whole skill."""
    return " ".join((body.split(f"## {number}.")[1].split("\n## ")[0] if number else body).split())
