"""Helpers from `tests/test_pause_resume.py`, shared with the
test files that import them."""

from __future__ import annotations

import time

import pytest

#: quick-task's implementer, by its canonical path.
_IMPLEMENT = "implementation.main.implement"


# ponytail: the four "resumed item to complete" waits in `tests/test_pause_resume.py` run real git
# worktree/rebase ops -- CI-load-fragile (Kraft-6dqk, Kraft-x527: passes in
# ~7s locally, ate the full prior 120s budget twice on a loaded shared
# runner). Bumped to 300s rather than making the wait event-driven; revisit
# if it still times out. The seeded library's verification builtin is an
# inert `true` in the test library (`seed_v1_library`), so the verify node
# is not what these waits are paying for.
#
# Each test that waits so carries `_PAST_THE_RESUME_WAIT`: pyproject's 120s
# per-test timeout would otherwise kill it long before its own 300s wait ran
# out, so the bump changed nothing and a slow run read as a killed worker
# instead of "timed out waiting for the resumed item to complete". 480s
# covers that wait and the two 60s ones before it.
_PAST_THE_RESUME_WAIT = pytest.mark.timeout(480)


def _wait(fn, what, timeout=60):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        got = fn()
        if got:
            return got
        time.sleep(0.15)
    raise AssertionError(f"timed out waiting for {what}")


def _running_agent(client, wid):
    def check():
        rows = client.get(f"/api/work-items/{wid}").json()["worker_sessions"]
        return next(
            (s for s in rows if s["hook_point"] == _IMPLEMENT and s["status"] == "running"),
            None,
        )

    return _wait(check, "a running agent session")
