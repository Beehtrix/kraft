"""Helpers from `tests/adapters/test_subprocess.py`, shared with the
test files that import them."""

import asyncio
import os
from pathlib import Path

import pytest

from kraft import store
from kraft.adapters import subprocess as sp
from support.harness import fake_docker_bin

DOCKER = {"kind": "docker", "image": "kraft-worker:py"}


@pytest.fixture(name="run")
async def fixture_run(database, run_dirs, tmp_path):
    """`await run(cmd, sid, **run_task_kwargs)` -> `(status, session row)`: one
    real `run_task` for work item `w1`, in `tmp_path`."""
    await database.write(
        lambda c: store.create_work_item(
            c,
            id="w1",
            bead_id="B",
            title="t",
            repo="/r",
            chain_template="quick-task",
            chain_definition="{}",
        )
    )

    async def go(cmd, sid="s1", **kw):
        kw = {"node_id": "verify", "hook_point": "on.test.run", "cwd": tmp_path, **kw}
        status = await sp.run_task(
            database, run_dirs, session_id=sid, work_item_id="w1", cmd=cmd, **kw
        )
        return status, _row(database, sid)

    return go


def _row(database, sid) -> dict | None:
    row = database.read(
        lambda c: c.execute("SELECT * FROM worker_sessions WHERE id = ?", (sid,)).fetchone()
    )
    return dict(row) if row else None


async def _running(database, sid) -> dict:
    """The session row, once its child is running with a pid."""
    for _ in range(250):
        row = _row(database, sid)
        if row and row["status"] == "running" and row["pid"]:
            return row
        await asyncio.sleep(0.02)
    raise AssertionError(f"session {sid} never started")


async def _cancelled(task) -> None:
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


@pytest.fixture(name="docker")
def fixture_docker(tmp_path, monkeypatch) -> Path:
    """A fake `docker` first on PATH; `docker rm` names land in the returned log."""
    monkeypatch.setenv("PATH", f"{fake_docker_bin(tmp_path)}:{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_DOCKER_CALLED", str(tmp_path / "docker-was-called"))
    rm_log = tmp_path / "docker-rm-log"
    monkeypatch.setenv("FAKE_DOCKER_RM_LOG", str(rm_log))
    return rm_log
