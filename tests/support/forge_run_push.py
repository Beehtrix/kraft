"""Helpers from `tests/adapters/forge/test_run_push.py`, shared with the
test files that import them."""

from __future__ import annotations

import pytest

from support.harness import commit_all, git, write


@pytest.fixture(name="on_branch")
def fixture_on_branch(repo):
    """`repo` standing on `kraft/w1`, one commit ahead of main."""
    git(repo, "checkout", "-b", "kraft/w1")
    write(repo, "feature.txt", "one\n")
    commit_all(repo, "feature")
    return repo
