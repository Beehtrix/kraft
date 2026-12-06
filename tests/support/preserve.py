"""Helpers from `tests/drafts/test_preserve.py`, shared with the
test files that import them."""

from __future__ import annotations

TASKS = """\
nodes:
  # the node
  - id: feedback
    kind: exec
    tasks:
      # the task
      - id: review
        kind: forge
        target: mr.automated_review
        # who we wait for
        reviewers: [{bot: a}]
        policy: {total_time_cap_minutes: 10}
      # the sibling
      - id: other
        kind: forge
        target: mr.ci
"""


#: The shipped library's shape: `wait` last in the component, a blank line,
#: then the next component's own documentation.
LIBRARY = """\
tasks:
  await_review:
    kind: forge
    target: mr.automated_review
    policy:
      total_time_cap_minutes: 30
    wait:
      grace_period: 60s
      polling:
        initial_interval: 30s

  # Describes the MR.
  describe_mr:
    kind: agent
    prompt: x

  last:
    kind: forge
    target: mr.ci
"""
