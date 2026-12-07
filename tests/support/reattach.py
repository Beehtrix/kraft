"""Helpers from `tests/worker/test_reattach.py`, shared with the
test files that import them."""

from __future__ import annotations

import subprocess
import sys
from contextlib import contextmanager

import psutil

#: An agent node, then a subprocess node: the two kinds `_adopted_status`
#: tells apart.
_CHAIN = """
- id: implementation
  kind: exec
  tasks: [{id: implement, kind: agent, harness: fake, prompt: p}]
- id: verify
  kind: exec
  tasks:
    - {id: check, kind: subprocess, command: "true"}
    - {id: review, kind: agent, harness: fake, prompt: Review it.}
"""


IMPLEMENT = "implementation.main.implement"


#: A definitely-dead pid, with a start time; and whose sessions these are (`item`).
DEAD = (2_000_000_000, 123.0)


@contextmanager
def _child(argv, **popen):
    """A live, detached child and its create_time, reaped on the way out."""
    proc = subprocess.Popen(argv, start_new_session=True, **popen)
    try:
        yield proc, psutil.Process(proc.pid).create_time()
    finally:
        for pipe in (proc.stdin, proc.stdout):
            if pipe:
                pipe.close()
        proc.wait()


def _sleeper(seconds=2):
    return _child([sys.executable, "-c", f"import time; time.sleep({seconds})"])


def _held_open():
    """A child that lives until its stdin closes: a timed sleep raced the scan
    under a loaded parallel run, and the row tore down instead."""
    return _child([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)


def _result(run_dirs, sid, payload='{"status": "done"}'):
    (run_dirs.results / f"{sid}.json").write_text(payload)
