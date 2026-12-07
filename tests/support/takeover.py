"""The helpers `tests/test_takeover.py` and `tests/test_takeover_release.py` share: a
stopped item on a real git worktree, and `takeover.prepare` / the lock read against it."""

from __future__ import annotations

import dataclasses
import json
import os
import time
from pathlib import Path

import psutil
import pytest

from kraft import executor, harness, store, takeover
from kraft.acp import log as acp_log
from support.harness import git

CHAIN = """
- id: work
  kind: exec
  tasks:
    - {id: impl, kind: agent, harness: fake, prompt: Build it.}
"""

TASK = "work.main.impl"
LAUNCH = executor.LaunchContext(repo_entry=None)
ME = (os.getpid(), psutil.Process().create_time())
#: The bundled harnesses and the example ACP entries (`claude-acp`, `opencode-acp`).
HARNESSES = harness.load(Path(__file__).resolve().parents[2] / "fixtures")


async def _item(item_on, *, status="paused", chain=CHAIN, session="paused", worktree=True):
    """A stopped item on `chain`, its worktree a real git worktree on the item's branch."""
    it = await item_on(chain, "work", status=status)
    if session is not None:
        await it.session("s0", TASK, session)
    if worktree:
        git(it.repo, "worktree", "add", "-q", "-b", store.branch_for(it.row()), str(it.worktree))
    return it


@pytest.fixture(name="utc_plus_three")
def fixture_utc_plus_three():
    """The machine's local zone pinned to UTC+3, so a UTC time reads differently."""
    old = os.environ.get("TZ")
    os.environ["TZ"] = "Etc/GMT-3"  # POSIX: the sign is inverted
    time.tzset()
    yield
    if old is None:
        del os.environ["TZ"]
    else:
        os.environ["TZ"] = old
    time.tzset()


def _log_init(it, sid, provider_id):
    log = it.run_dirs.logs / f"{sid}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(json.dumps({"type": "system", "subtype": "init", "session_id": provider_id}))


def _log_codex_thread(it, sid, provider_id):
    """A `codex exec --json` log whose `thread.started` names the thread `codex fork` takes."""
    log = it.run_dirs.logs / f"{sid}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(json.dumps({"type": "thread.started", "thread_id": provider_id}) + "\n")


def _log_acp_session(it, sid, provider_id):
    """An ACP client log whose `session` event names the agent's session id."""
    log = it.run_dirs.logs / f"{sid}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(acp_log.event("session", session_id=provider_id) + "\n")


async def _on_harness(it, name):
    await it.database.write(lambda c: c.execute("UPDATE worker_sessions SET harness = ?", (name,)))


def _in_place_harnesses():
    """The shipped set with `claude` made an agent that cannot fork."""
    base = harness.load(None)
    h = base.valid["claude"]
    i = dataclasses.replace(
        h.interactive,
        fork=False,
        lookup=None,
        session_file=None,
        session_id=None,
        resume=dataclasses.replace(h.interactive.resume, argv=("--resume", "{value}")),
    )
    return dataclasses.replace(
        base, valid={**base.valid, "claude": dataclasses.replace(h, interactive=i)}
    )


def _prepare(it, *, pid_of=ME, starting=(), walk_running=False, leaving=False, harnesses=None):
    return takeover.prepare(
        it.database,
        it.run_dirs,
        it.row(),
        harnesses or HARNESSES,
        launch=LAUNCH,
        pid=pid_of[0],
        pid_start=pid_of[1],
        starting=set(starting),
        walk_running=walk_running,
        leaving=leaving,
    )


def _lock(it):
    return it.database.read(lambda c: store.takeover_lock(c, it.id))
