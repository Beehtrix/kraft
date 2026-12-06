"""`kraft.takeover`: the lock a person holds on a stopped item's agent session,
what refuses it, and what the exit leaves behind."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psutil
import pytest
from support.harness import IN_PLACE, git, write
from support.pidfile import dead_pid

from kraft import executor, harness, store, takeover
from kraft.acp import log as acp_log
from kraft.executor import dispatch

CHAIN = """
- id: work
  kind: exec
  tasks:
    - {id: impl, kind: agent, harness: fake, prompt: Build it.}
"""

TWO_TASKS = """
- id: work
  kind: exec
  tasks:
    - {id: impl, kind: agent, harness: fake, prompt: Build it.}
    - {id: docs, kind: agent, harness: fake, prompt: Document it.}
"""

JUDGED = """
- id: work
  kind: exec
  tasks:
    - {id: impl, kind: agent, harness: fake, prompt: Build it.}
  fix_loop:
    tasks:
      - {id: repair, kind: agent, harness: fake, prompt: Fix it.}
    judge: {id: judge, kind: agent, harness: fake, prompt: Judge it.}
"""

GATED = """
- id: work
  kind: exec
  tasks:
    - {id: impl, kind: agent, harness: fake, prompt: Build it.}
- id: review
  kind: gate
  reject_to: work
  auto_review: {id: check, kind: agent, harness: fake, prompt: Review it.}
"""

TASK = "work.main.impl"
LAUNCH = executor.LaunchContext(repo_entry=None)
ME = (os.getpid(), psutil.Process().create_time())
#: The bundled harnesses and the example ACP entries (`claude-acp`, `opencode-acp`).
HARNESSES = harness.load(Path(__file__).resolve().parents[1] / "fixtures")


async def _item(item_on, *, status="paused", chain=CHAIN, session="paused", worktree=True):
    """A stopped item on `chain`, its worktree a real git worktree on the item's branch."""
    it = await item_on(chain, "work", status=status)
    if session is not None:
        await it.session("s0", TASK, session)
    if worktree:
        git(it.repo, "worktree", "add", "-q", "-b", store.branch_for(it.row()), str(it.worktree))
    return it


def _log_init(it, sid, provider_id):
    log = it.run_dirs.logs / f"{sid}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(json.dumps({"type": "system", "subtype": "init", "session_id": provider_id}))


def _log_acp_session(it, sid, provider_id):
    """An ACP client log whose `session` event names the agent's session id."""
    log = it.run_dirs.logs / f"{sid}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(acp_log.event("session", session_id=provider_id) + "\n")


async def _on_harness(it, name):
    await it.database.write(lambda c: c.execute("UPDATE worker_sessions SET harness = ?", (name,)))


def _prepare(it, *, pid_of=ME, starting=(), walk_running=False):
    return takeover.prepare(
        it.database,
        it.run_dirs,
        it.row(),
        HARNESSES,
        launch=LAUNCH,
        pid=pid_of[0],
        pid_start=pid_of[1],
        starting=set(starting),
        walk_running=walk_running,
    )


def _lock(it):
    return it.database.read(lambda c: store.takeover_lock(c, it.id))


async def _sandboxed(it, monkeypatch):
    monkeypatch.setattr(dispatch, "item_sandbox", lambda row, launch: {"kind": "docker"})


async def _remote(it, monkeypatch):
    await it.database.write(lambda c: c.execute("UPDATE worker_sessions SET runner = 'box'"))


async def _no_session(it, monkeypatch):
    await it.database.write(lambda c: c.execute("DELETE FROM worker_sessions"))


async def _gemini(it, monkeypatch):
    await _on_harness(it, "gemini")


async def _opencode_acp(it, monkeypatch):
    await _on_harness(it, "opencode-acp")


async def _no_worktree(it, monkeypatch):
    shutil.rmtree(it.worktree)


async def _taken(it, monkeypatch):
    await it.database.write(
        lambda c: store.take_takeover_lock(
            c,
            it.id,
            pid=ME[0],
            pid_start=ME[1],
            session_id="U0",
            resumed_from=None,
            branch="b",
            tip="t",
        )
    )


async def _worker_alive(it, monkeypatch):
    await it.session("s1", TASK, running=ME)


async def _only_the_judge_ran(it, monkeypatch):
    # A judge's (or a gate reviewer's) session sits on the node but in no step.
    await _no_session(it, monkeypatch)
    await it.session("j1", "work.fix_loop.judge", "done")


async def _at_a_reviewed_gate(it, monkeypatch):
    # The gate's agent review ran last; the gate itself has no step.
    await it.database.write(lambda c: store.enter_node(c, it.id, "review"))
    await it.session("r1", "review.auto_review", "done")


async def _escalating(it, monkeypatch):
    await it.session("e1", "escalation", running=(1, 0.0))


@pytest.mark.parametrize(
    ("setup", "kwargs", "chain", "status", "message"),
    [
        pytest.param(
            None,
            {},
            CHAIN,
            "active",
            "work item is active; takeover needs paused or needs_human",
            id="wrong-status",
        ),
        pytest.param(
            _sandboxed,
            {},
            CHAIN,
            "paused",
            "doesn't support sandboxed items yet \\(docker\\)",
            id="sandboxed",
        ),
        pytest.param(
            _remote,
            {},
            CHAIN,
            "paused",
            "this step ran on box; takeover needs a local worktree",
            id="remote",
        ),
        pytest.param(
            _no_session,
            {},
            CHAIN,
            "paused",
            "nothing has run on this step yet; resume it instead",
            id="no-session",
        ),
        pytest.param(
            _only_the_judge_ran,
            {},
            JUDGED,
            "needs_human",
            "nothing has run on this step yet; resume it instead",
            id="only-the-judge-ran",
        ),
        pytest.param(
            _at_a_reviewed_gate,
            {},
            GATED,
            "needs_human",
            "nothing has run on this step yet; resume it instead",
            id="at-a-reviewed-gate",
        ),
        pytest.param(
            _gemini,
            {},
            CHAIN,
            "paused",
            "takeover isn't supported for gemini yet: its harness file declares no `interactive:`",
            id="no-interactive-block",
        ),
        pytest.param(
            _opencode_acp,
            {},
            CHAIN,
            "paused",
            "takeover isn't supported for opencode-acp yet: its harness file declares no",
            id="acp-without-interactive",
        ),
        pytest.param(
            None,
            {},
            TWO_TASKS,
            "paused",
            r"this step has several tasks \(work.main.impl, work.main.docs\)",
            id="several-tasks",
        ),
        pytest.param(
            _no_worktree,
            {},
            CHAIN,
            "paused",
            "worktree is not on disk",
            id="no-worktree",
        ),
        pytest.param(
            _taken, {}, CHAIN, "paused", "a person has this item's session open", id="already-live"
        ),
        pytest.param(
            _worker_alive, {}, CHAIN, "paused", "last session is still stopping", id="live-worker"
        ),
        pytest.param(
            None,
            {"walk_running": True},
            CHAIN,
            "paused",
            "last session is still stopping",
            id="walk-running",
        ),
        pytest.param(
            None,
            {"starting": {"w1"}},
            CHAIN,
            "paused",
            "last session is still stopping",
            id="start-queue",
        ),
        pytest.param(
            _escalating,
            {},
            CHAIN,
            "paused",
            "an escalation is running on this item",
            id="escalation",
        ),
    ],
)
async def test_prepare_refuses(item_on, monkeypatch, setup, kwargs, chain, status, message):
    it = await _item(item_on, status=status, chain=chain)
    if setup is not None:
        await setup(it, monkeypatch)
    before = _lock(it)

    with pytest.raises(takeover.TakeoverRefused, match=message):
        await _prepare(it, **kwargs)

    # Nothing was taken, and the status is the one it had.
    after = _lock(it)
    assert (after and after["takeover_session_id"]) == (before and before["takeover_session_id"])
    assert it.status() == status
    assert not it.events("takeover_started")


@pytest.mark.parametrize(
    ("status", "setup", "message"),
    [
        ("active", None, "the checkout is in use by the parser; try"),
        # Neither a status nor a session row says a person holds it: the lock does.
        ("paused", _taken, "the checkout is in use by the parser, which a person has taken over"),
    ],
    ids=["its-agent-works", "a-person-took-it-over"],
)
async def test_prepare_refuses_a_checkout_another_item_uses(item_on, status, setup, message):
    """Two in-place items share one checkout: a person's session and the other
    item's agent, or another person's session, would edit one folder at once."""
    other = await item_on(
        CHAIN, "work", wid="a", target=IN_PLACE, status=status, title="the parser"
    )
    if setup is not None:
        await setup(other, None)
    it = await item_on(CHAIN, "work", wid="b", target=IN_PLACE, status="paused")
    await it.session("s0", TASK, "paused")

    with pytest.raises(takeover.TakeoverRefused, match=message):
        await _prepare(it)

    assert _lock(it) is None
    assert not it.events("takeover_started")


async def test_a_takeover_lock_round_trips_and_its_session_lands_on_the_worker_row(item_on):
    it = await _item(item_on)
    db = it.database
    assert _lock(it) is None

    await db.write(
        lambda c: store.take_takeover_lock(
            c,
            it.id,
            pid=42,
            pid_start=1.5,
            session_id="U",
            resumed_from="s0",
            branch="kraft/x",
            tip="abc",
        )
    )

    lock = _lock(it)
    assert (lock["takeover_pid"], lock["takeover_pid_start"], lock["takeover_session_id"]) == (
        42,
        1.5,
        "U",
    )
    assert (lock["takeover_resumed_from"], lock["takeover_branch"], lock["takeover_tip"]) == (
        "s0",
        "kraft/x",
        "abc",
    )
    assert lock["takeover_started_at"]
    await db.write(lambda c: store.clear_takeover_lock(c, it.id))
    assert _lock(it) is None

    await db.write(lambda c: store.set_cli_session_id(c, it.id, "s0", "U"))
    assert it.sessions()[0]["cli_session_id"] == "U"


async def test_prepare_forks_the_paused_session(item_on):
    it = await _item(item_on)
    _log_init(it, "s0", "X")

    prepared = await _prepare(it)

    assert prepared.argv[:3] == ["claude", "--resume", "X"]
    assert prepared.argv[-2:] == ["--session-id", prepared.session_id]
    assert prepared.resumed_from == "s0"
    assert prepared.cwd == str(it.worktree)
    lock = _lock(it)
    assert (lock["takeover_pid"], lock["takeover_session_id"]) == (ME[0], prepared.session_id)
    assert lock["takeover_resumed_from"] == "s0"
    assert it.events("takeover_started")[0]["payload"] == {
        "session_id": prepared.session_id,
        "resumed_from": "s0",
    }
    assert it.status() == "paused"


async def test_prepare_forks_an_acp_session_in_the_agents_own_cli(item_on):
    """The ACP session id Kraft's client logged is what the person's `claude` resumes: the
    bridge's ACP session id is Claude Code's own."""
    it = await _item(item_on)
    await _on_harness(it, "claude-acp")
    _log_acp_session(it, "s0", "X")

    prepared = await _prepare(it)

    assert prepared.argv == [
        "claude",
        "--resume",
        "X",
        "--fork-session",
        "--session-id",
        prepared.session_id,
    ]
    assert prepared.resumed_from == "s0"
    assert prepared.cwd == str(it.worktree)


async def test_prepare_starts_fresh_when_nothing_is_resumable(item_on):
    it = await _item(item_on, status="needs_human", session="failed")
    _log_init(it, "s0", "X")

    prepared = await _prepare(it)

    assert prepared.resumed_from is None
    assert "--resume" not in prepared.argv
    assert prepared.argv == ["claude", "--session-id", prepared.session_id]
    assert _lock(it)["takeover_resumed_from"] is None


async def test_only_one_of_two_concurrent_prepares_wins(item_on):
    it = await _item(item_on)

    results = await asyncio.gather(_prepare(it), _prepare(it), return_exceptions=True)

    won = [r for r in results if isinstance(r, takeover.Prepared)]
    refused = [r for r in results if isinstance(r, takeover.TakeoverRefused)]
    assert (len(won), len(refused)) == (1, 1)
    assert _lock(it)["takeover_session_id"] == won[0].session_id


async def test_live_releases_a_stale_lock(item_on):
    """The CLI was killed hard: the next check finds its pid gone and frees the item."""
    it = await _item(item_on)
    await _prepare(it, pid_of=dead_pid())
    assert _lock(it) is not None

    assert await takeover.live(it.database, it.run_dirs, it.id, HARNESSES) is None

    assert _lock(it) is None
    assert it.events("takeover_ended")
    # The item is free to be taken over again.
    assert await _prepare(it)


async def test_live_keeps_a_lock_whose_cli_is_running(item_on):
    it = await _item(item_on)
    await _prepare(it)

    assert await takeover.live(it.database, it.run_dirs, it.id, HARNESSES) is not None
    assert _lock(it) is not None


@pytest.mark.parametrize(
    ("resumed", "written", "recorded", "on"),
    [
        pytest.param(True, True, True, "claude", id="forked-and-written"),
        pytest.param(True, False, False, "claude", id="forked-but-quit-before-a-turn"),
        pytest.param(False, True, False, "claude", id="fresh"),
        pytest.param(True, True, True, "claude-acp", id="acp-forked-and-written"),
    ],
)
async def test_release_records(item_on, tmp_path, monkeypatch, resumed, written, recorded, on):
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    it = await _item(
        item_on,
        status="paused" if resumed else "needs_human",
        session="paused" if resumed else "failed",
    )
    if on == "claude":
        _log_init(it, "s0", "X")
    else:
        await _on_harness(it, on)
        _log_acp_session(it, "s0", "X")
    prepared = await _prepare(it)
    if written:
        write(home, f".claude/projects/some-folder/{prepared.session_id}.jsonl", "{}\n")

    released = await takeover.release(it.database, it.run_dirs, it.id, HARNESSES)

    assert released.recorded is recorded
    assert released.status == it.status()
    row = it.sessions()[0]
    assert row["cli_session_id"] == (prepared.session_id if recorded else None)
    assert _lock(it) is None
    assert it.events("takeover_ended")[0]["payload"] == {"recorded": recorded, "warnings": []}


def _uncommit(it):
    write(it.worktree, "scratch.txt", "left behind\n")


def _switch(it):
    git(it.worktree, "checkout", "-q", "-b", "other")


def _rewrite(it):
    git(it.worktree, "commit", "-q", "--amend", "--allow-empty", "-m", "rewritten")


@pytest.mark.parametrize(
    ("change", "warning"),
    [
        pytest.param(_uncommit, "uncommitted changes in the worktree", id="uncommitted"),
        pytest.param(_switch, "HEAD is not on ", id="other-branch"),
        pytest.param(_rewrite, "history was rewritten since the takeover started", id="rewritten"),
    ],
)
async def test_release_warns(item_on, change, warning):
    it = await _item(item_on)
    await _prepare(it)
    change(it)

    released = await takeover.release(it.database, it.run_dirs, it.id, HARNESSES)

    assert len(released.warnings) == 1
    assert released.warnings[0].startswith(warning)


async def test_release_of_a_clean_return_warns_of_nothing(item_on):
    it = await _item(item_on)
    await _prepare(it)
    git(it.worktree, "commit", "-q", "--allow-empty", "-m", "person's work")

    released = await takeover.release(it.database, it.run_dirs, it.id, HARNESSES)

    assert released.warnings == []


@pytest.fixture
def utc_plus_three():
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


NOW = datetime(2026, 11, 27, 18, 0, tzinfo=timezone(timedelta(hours=3)))


@pytest.mark.parametrize(
    ("iso", "want"),
    [
        pytest.param("2026-11-27T14:02:00+03:00", "14:02", id="today"),
        pytest.param("2026-11-26T14:02:00+03:00", "2026-11-26 14:02", id="yesterday"),
        pytest.param("2026-11-27T11:02:00+00:00", "14:02", id="utc-input"),
    ],
)
def test_since_text(utc_plus_three, iso, want):
    assert takeover.since_text(iso, now=NOW) == want


@pytest.mark.parametrize(
    ("started", "want"),
    [("2026-11-26T11:02:00+00:00", "2026-11-26 14:02"), (None, "earlier")],
    ids=["an-earlier-day-in-local-time", "no-start-recorded"],
)
def test_the_refusal_says_since_when_in_local_time(utc_plus_three, started, want):
    assert takeover.since({"takeover_started_at": started}) == want


@pytest.mark.parametrize(
    ("pid", "want"),
    [
        pytest.param((None, None), False, id="no-lock"),
        pytest.param(ME, True, id="this-process"),
        pytest.param("dead", False, id="dead-pid"),
    ],
)
def test_lock_live(pid, want):
    pid, start = dead_pid() if pid == "dead" else pid
    assert takeover.lock_live({"takeover_pid": pid, "takeover_pid_start": start}) is want
