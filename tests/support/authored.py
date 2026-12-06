"""Helpers from `tests/drafts/test_authored.py`, shared with the
test files that import them."""

from __future__ import annotations

from pathlib import Path

TEMPLATES = Path(__file__).resolve().parents[2] / "config"


SLOTS = """\
id: slots
nodes:
  - id: a
    kind: exec
    tasks:
      - {id: t, kind: subprocess, command: x, on_failure: {tasks: [{id: r, kind: subprocess, command: x}]}}
    on_failure: {tasks: [{id: x, kind: subprocess, command: x}]}
    fix_loop:
      tasks: [{id: f, kind: subprocess, command: x}]
      judge: {id: j, kind: subprocess, command: x}
    escalation: {id: e, kind: subprocess, command: x}
    on_base_changed: {restart_from: a, on_conflict: {tasks: [{id: c, kind: subprocess, command: x}]}}
  - id: b
    kind: exec
    steps:
      - {id: s, tasks: [{id: u, kind: subprocess, command: x}], on_failure: {tasks: [{id: v, kind: subprocess, command: x}]}}
  - id: g
    kind: gate
    auto_review: {id: rv, kind: agent, harness: claude, prompt: p}
  - id: m
    kind: exec
    tasks: [{id: merge, kind: forge, target: mr.merge}]
    on_merge_rejected: {restart_from: a, repair: {tasks: [{id: rp, kind: subprocess, command: x}]}}
"""  # noqa: E501
