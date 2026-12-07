"""`kraft.takeover`: the lock a person holds on a stopped item's agent session,
what refuses it, and what the exit leaves behind."""

from __future__ import annotations

import asyncio
import json
import shutil

import pytest
from support.harness import IN_PLACE
from support.takeover import (
    CHAIN,
    ME,
    TASK,
    _in_place_harnesses,
    _item,
    _lock,
    _log_acp_session,
    _log_codex_thread,
    _log_init,
    _on_harness,
    _prepare,
)

from kraft import store, takeover
from kraft.executor import dispatch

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


async def _sandboxed(it, monkeypatch):
    monkeypatch.setattr(dispatch, "item_sandbox", lambda row, launch: {"kind": "docker"})


async def _remote(it, monkeypatch):
    await it.database.write(lambda c: c.execute("UPDATE worker_sessions SET runner = 'box'"))


async def _no_session(it, monkeypatch):
    await it.database.write(lambda c: c.execute("DELETE FROM worker_sessions"))


async def _gemini(it, monkeypatch):
    await _on_harness(it, "gemini")


async def _acp_without_interactive(it, monkeypatch):
    await _on_harness(it, "fake-acp")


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
            _acp_without_interactive,
            {},
            CHAIN,
            "paused",
            "takeover isn't supported for fake-acp yet: its harness file declares no",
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
            None,
            {"leaving": True},
            CHAIN,
            "paused",
            "last session is still stopping",
            id="adopted-task-leaving",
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
            provider_id="P",
            in_place=True,
            resumed_from="s0",
            branch="kraft/x",
            tip="abc",
        )
    )

    lock = _lock(it)
    assert (lock["takeover_provider_id"], lock["takeover_in_place"]) == ("P", 1)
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
    cleared = it.database.read(
        lambda c: c.execute(
            "SELECT takeover_provider_id, takeover_in_place, takeover_agent_starting, "
            "takeover_agent_pid, takeover_agent_pid_start FROM work_items WHERE id = ?",
            (it.id,),
        ).fetchone()
    )
    assert tuple(cleared) == (None,) * 5
    # The call shape of the callers that name neither: a new lock is never NULL in the flag.
    await db.write(
        lambda c: store.take_takeover_lock(
            c, it.id, pid=42, pid_start=1.5, session_id="U", resumed_from=None, branch="b", tip="t"
        )
    )
    lock = _lock(it)
    assert (lock["takeover_provider_id"], lock["takeover_in_place"]) == (None, 0)


async def test_the_agents_marker_and_pid_land_only_on_the_lock_that_took_them(item_on):
    it = await _item(item_on)
    db = it.database
    await db.write(
        lambda c: store.take_takeover_lock(
            c,
            it.id,
            pid=42,
            pid_start=1.5,
            session_id="U",
            provider_id=None,
            in_place=False,
            resumed_from=None,
            branch="b",
            tip="t",
        )
    )

    assert await db.write(lambda c: store.mark_takeover_agent_starting(c, it.id, "U")) is True
    assert await db.write(lambda c: store.mark_takeover_agent_starting(c, it.id, "OTHER")) is False
    assert (
        await db.write(lambda c: store.set_takeover_agent_pid(c, it.id, "U", pid=7, pid_start=2.5))
        is True
    )
    assert (
        await db.write(
            lambda c: store.set_takeover_agent_pid(c, it.id, "OTHER", pid=8, pid_start=3.5)
        )
        is False
    )
    lock = _lock(it)
    assert (lock["takeover_agent_starting"], lock["takeover_agent_pid"]) == (1, 7)
    assert lock["takeover_agent_pid_start"] == 2.5

    await db.write(lambda c: store.clear_takeover_lock(c, it.id))
    # A late write finds no lock with that token: it lands nowhere.
    assert await db.write(lambda c: store.mark_takeover_agent_starting(c, it.id, "U")) is False

    await db.write(lambda c: store.set_cli_session_id(c, it.id, "s0", "U"))
    assert it.sessions()[0]["cli_session_id"] == "U"


async def test_prepare_forks_a_codex_session_and_names_no_session_id(item_on):
    it = await _item(item_on)
    await _on_harness(it, "codex")
    _log_codex_thread(it, "s0", "X")

    prepared = await _prepare(it)

    assert prepared.argv == ["codex", "fork", "X"]
    assert (prepared.in_place, prepared.agent, prepared.resumed_from) == (False, "Codex", "s0")
    lock = _lock(it)
    assert lock["takeover_provider_id"] is None  # Codex picks its own id; release finds it
    assert lock["takeover_in_place"] == 0


async def test_prepare_forks_the_paused_session(item_on):
    it = await _item(item_on)
    _log_init(it, "s0", "X")

    prepared = await _prepare(it)

    assert prepared.argv[:3] == ["claude", "--resume", "X"]
    assert prepared.argv[-2:] == ["--session-id", prepared.session_id]
    assert prepared.resumed_from == "s0"
    assert (prepared.in_place, prepared.agent, prepared.env) == (False, "Claude Code", {})
    assert prepared.cwd == str(it.worktree)
    lock = _lock(it)
    assert (lock["takeover_pid"], lock["takeover_session_id"]) == (ME[0], prepared.session_id)
    assert lock["takeover_resumed_from"] == "s0"
    assert lock["takeover_provider_id"] == prepared.session_id
    assert lock["takeover_in_place"] == 0
    assert it.events("takeover_started")[0]["payload"] == {
        "session_id": prepared.session_id,
        "resumed_from": "s0",
    }
    assert it.status() == "paused"


@pytest.mark.parametrize(
    ("entry", "fork"),
    [
        # The bridge's ACP session id is Claude Code's own.
        pytest.param("claude-acp", ["claude", "--resume", "X", "--fork-session"], id="claude-acp"),
        # pi-acp's ACP session id is Pi's own; `pi --fork` copies it (measured on pi 1.8.0).
        pytest.param("pi-acp", ["pi", "--fork", "X"], id="pi-acp"),
    ],
)
async def test_prepare_forks_an_acp_session_in_the_agents_own_cli(item_on, entry, fork):
    """The ACP session id Kraft's client logged is what the person's own CLI forks."""
    it = await _item(item_on)
    await _on_harness(it, entry)
    _log_acp_session(it, "s0", "X")

    prepared = await _prepare(it)

    assert prepared.argv == [*fork, "--session-id", prepared.session_id]
    assert prepared.resumed_from == "s0"
    assert prepared.cwd == str(it.worktree)


OPENCODE_LOG = {"type": "step_start", "sessionID": "X"}  # opencode-json
AMP_LOG = {"type": "system", "subtype": "init", "session_id": "X"}  # amp-stream-json
AGY_LOG = {"type": "init", "conversation_id": "X"}  # antigravity-stream-json


@pytest.mark.parametrize(
    ("agent", "seed", "argv"),
    [
        pytest.param(None, "claude-log", ["claude", "--resume", "X"], id="claude"),
        pytest.param(
            "opencode", "row", ["opencode", "--session", "X"], id="opencode-id-on-the-row"
        ),
        pytest.param("amp", "row", ["amp", "threads", "continue", "X"], id="amp-id-on-the-row"),
        pytest.param("antigravity", "row", ["agy", "--conversation", "X"], id="agy-id-on-the-row"),
        pytest.param(
            "opencode", OPENCODE_LOG, ["opencode", "--session", "X"], id="opencode-id-from-the-log"
        ),
        pytest.param("amp", AMP_LOG, ["amp", "threads", "continue", "X"], id="amp-id-from-the-log"),
        pytest.param(
            "antigravity", AGY_LOG, ["agy", "--conversation", "X"], id="agy-id-from-the-log"
        ),
        # OpenCode's ACP session id is its own `ses_...` id (measured on opencode 2.4.5).
        pytest.param("opencode-acp", "acp-log", ["opencode", "--session", "X"], id="opencode-acp"),
        # goose's ACP session id is its own (measured on goose 1.62.0).
        pytest.param(
            "goose-acp",
            "acp-log",
            ["goose", "session", "--resume", "--session-id", "X"],
            id="goose-acp",
        ),
        # Cline's ACP session id is its own (measured on cline 3.0.76).
        pytest.param("cline-acp", "acp-log", ["cline", "--id", "X"], id="cline-acp"),
    ],
)
async def test_prepare_continues_the_workers_session_in_place_when_the_agent_cannot_fork(
    item_on, agent, seed, argv
):
    it = await _item(item_on)
    if agent is None:
        _log_init(it, "s0", "X")
        harnesses = _in_place_harnesses()
    else:
        await _on_harness(it, agent)
        harnesses = None  # the shipped set
        if seed == "row":
            await it.database.write(lambda c: store.set_cli_session_id(c, it.id, "s0", "X"))
        elif seed == "acp-log":  # Kraft's ACP client log names the agent's session id
            _log_acp_session(it, "s0", "X")
        else:  # cli_session_id stays NULL: the log names the provider id
            (it.run_dirs.logs / "s0.log").write_text(json.dumps(seed))

    prepared = await _prepare(it, harnesses=harnesses)

    assert prepared.argv == argv  # the worker's own id, no new one named
    assert (prepared.in_place, prepared.resumed_from) == (True, "s0")
    lock = _lock(it)
    assert (lock["takeover_in_place"], lock["takeover_provider_id"]) == (1, "X")
    assert lock["takeover_session_id"] != "X"  # the token is Kraft's own, not the provider's


async def test_prepare_of_cursor_gives_the_person_a_private_config_folder(item_on):
    it = await _item(item_on)
    await _on_harness(it, "cursor")
    _log_init(it, "s0", "X")

    prepared = await _prepare(it)

    private = it.run_dirs.base / "items" / it.id / "takeover-config" / prepared.session_id
    shared = it.run_dirs.base / "harness-config" / "cursor"
    assert prepared.argv == ["agent", "--resume", "X"]
    assert (prepared.agent, prepared.in_place) == ("Cursor", True)
    assert prepared.env == {"CURSOR_CONFIG_DIR": str(private)}
    assert (private / "cli-config.json").is_file()
    assert not (private / "cli-config.json").is_symlink()
    assert (private / "chats").is_symlink()
    assert (private / "chats").resolve() == (shared / "chats").resolve()
    assert sorted(p.name for p in private.iterdir()) == ["chats", "cli-config.json"]
    assert not (shared / "cli-config.json").exists()  # the shared config is never written here


async def test_prepare_warns_of_a_broken_cursor_hook(item_on):
    it = await _item(item_on)
    await _on_harness(it, "cursor")
    _log_init(it, "s0", "X")
    (it.worktree / ".cursor").mkdir()
    (it.worktree / ".cursor" / "hooks.json").write_text(
        json.dumps(
            {
                "version": 1,
                "hooks": {
                    "preToolUse": [
                        {
                            "command": "/gone/python -I -m kraft admin permission-hook cursor",
                            "failClosed": True,
                        }
                    ]
                },
            }
        )
    )

    prepared = await _prepare(it)

    assert len(prepared.warnings) == 1
    assert "/gone/python" in prepared.warnings[0]


async def test_prepare_of_claude_has_no_warnings(item_on):
    it = await _item(item_on)
    _log_init(it, "s0", "X")

    assert (await _prepare(it)).warnings == []


async def test_prepare_clears_a_crashed_takeovers_stale_folder_first(item_on):
    it = await _item(item_on)
    await _on_harness(it, "cursor")
    _log_init(it, "s0", "X")
    stale = it.run_dirs.base / "items" / it.id / "takeover-config" / "crashed-token"
    stale.mkdir(parents=True)
    (stale / "left-over").write_text("x")

    prepared = await _prepare(it)

    root = it.run_dirs.base / "items" / it.id / "takeover-config"
    assert [p.name for p in root.iterdir()] == [prepared.session_id]


async def test_a_failed_private_folder_clears_the_lock_and_ends_the_takeover(item_on, monkeypatch):
    it = await _item(item_on)
    await _on_harness(it, "cursor")
    _log_init(it, "s0", "X")

    def boom(*a, **kw):
        raise OSError("disk full")

    monkeypatch.setattr(takeover, "_private_config", boom)
    with pytest.raises(takeover.TakeoverRefused, match="private config folder"):
        await _prepare(it)

    assert _lock(it) is None
    assert len(it.events("takeover_started")) == len(it.events("takeover_ended")) == 1


async def test_prepare_of_an_in_place_agent_with_nothing_to_resume_starts_fresh(item_on):
    it = await _item(item_on, status="needs_human", session="failed")
    _log_init(it, "s0", "X")

    prepared = await _prepare(it, harnesses=_in_place_harnesses())

    assert prepared.argv == ["claude"] and prepared.resumed_from is None
    lock = _lock(it)
    assert (lock["takeover_in_place"], lock["takeover_provider_id"]) == (1, None)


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
