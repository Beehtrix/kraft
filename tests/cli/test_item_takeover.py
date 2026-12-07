"""`kraft item takeover`: the CLI runs the agent in the foreground on the person's
terminal between taking the lock and giving it back."""

from __future__ import annotations

import os

import pytest
from support.pidfile import dead_pid

from kraft import cli

BEGAN = {
    "argv": ["claude", "--session-id", "U"],
    "cwd": "/work/tree",
    "session_id": "U",
    "resumed_from": "s0",
    "in_place": False,
    "agent": "Claude Code",
    "env": {},
}

ENDED = {"status": "paused", "recorded": True, "warnings": [], "in_place": False, "session_id": "U"}


@pytest.fixture
def takeover(monkeypatch):
    """The three server calls and the child process, recorded: `calls` is what the
    CLI did, in order; `ran` the child's arguments."""
    calls: list[str] = []
    ran: dict = {}
    # Before `Popen` is faked: `dead_pid` starts a real process, and a test that wants a
    # child `psutil` can no longer read names this one.
    answers = {"began": BEGAN, "ended": ENDED, "gone_pid": dead_pid()[0]}

    async def begin(wid, *, pid, pid_start):
        calls.append("begin")
        ran["lock_holder"] = (pid, pid_start)
        return answers["began"]

    async def agent(wid, *, session_id, pid=None, pid_start=None):
        calls.append("agent-pid" if pid is not None else "starting")
        ran.setdefault("agent_writes", []).append((session_id, pid))
        if pid is not None and "pid_write_raises" in answers:
            raise answers["pid_write_raises"]
        return {}

    async def end(wid=None):
        calls.append("end")
        return answers["ended"]

    class Child:
        # a process psutil can read the start time of, unless a test names a vanished one
        @property
        def pid(self):
            return answers.get("child_pid", os.getpid())

        def wait(self):
            calls.append("wait")

    def popen(argv, **kwargs):
        calls.append("run")
        ran.update(argv=argv, **kwargs)
        if "raises" in answers:
            raise answers["raises"]
        return Child()

    monkeypatch.setattr(cli.item.client, "takeover_begin", begin)
    monkeypatch.setattr(cli.item.client, "takeover_agent", agent)
    monkeypatch.setattr(cli.item.client, "takeover_end", end)
    monkeypatch.setattr(cli.item.subprocess, "Popen", popen)
    monkeypatch.delenv("KRAFT_WORK_ITEM_ID", raising=False)
    monkeypatch.delenv("KRAFT_SESSION_ID", raising=False)
    return calls, ran, answers


def test_takeover_refused_inside_a_worker(takeover, monkeypatch, capsys):
    calls, _, _ = takeover
    monkeypatch.setenv("KRAFT_WORK_ITEM_ID", "w1")

    with pytest.raises(SystemExit) as stopped:
        cli.main(["item", "takeover", "w1"])

    assert stopped.value.code == 1
    assert "a worker does not take over an item" in capsys.readouterr().err
    assert calls == []


def test_takeover_runs_the_agent_between_the_lock_and_its_release(takeover, capsys):
    calls, ran, _ = takeover

    cli.main(["item", "takeover", "w1"])

    assert calls == ["begin", "starting", "run", "agent-pid", "wait", "end"]
    assert ran["agent_writes"][0] == ("U", None)  # the marker first, with the token
    assert ran["agent_writes"][1][0] == "U"
    assert ran["argv"] == BEGAN["argv"] and ran["cwd"] == BEGAN["cwd"]
    assert ran["lock_holder"][0] == os.getpid()  # the CLI holds the lock, not the agent
    assert "forking your session from s0" in capsys.readouterr().out


def test_takeover_says_when_it_starts_fresh(takeover, capsys):
    _, _, answers = takeover
    answers["began"] = {**BEGAN, "resumed_from": None}

    cli.main(["item", "takeover", "w1"])

    assert "starting a fresh session (nothing to resume)" in capsys.readouterr().out


def test_takeover_strips_worker_env_from_the_child(takeover, monkeypatch):
    """Review Focus 5: the person's own `kraft item ...` calls from inside the session
    are not a worker acting on its own item."""
    _, ran, _ = takeover
    monkeypatch.setenv("KRAFT_HOME", "/kept")
    # Taken after the CLI's own check: a worker would have been refused before this.
    monkeypatch.setattr(
        cli.item.os,
        "environ",
        {"KRAFT_SESSION_ID": "w1/s1", "KRAFT_PERMISSION_FAIL_CLOSED": "1", "KRAFT_HOME": "/kept"},
    )

    cli.main(["item", "takeover", "w1"])

    assert ran["env"] == {"KRAFT_HOME": "/kept"}


def test_takeover_releases_when_the_child_fails(takeover, capsys):
    calls, _, answers = takeover
    answers["raises"] = FileNotFoundError("claude")

    with pytest.raises(SystemExit) as stopped:
        cli.main(["item", "takeover", "w1"])

    assert stopped.value.code == 1
    assert "could not start claude" in capsys.readouterr().err
    assert calls == ["begin", "starting", "run", "end"]


@pytest.mark.parametrize(
    ("status", "recorded", "in_place", "expect"),
    [
        pytest.param(
            "paused",
            True,
            False,
            ["kraft item resume w1", "continues your conversation", "kraft item skip w1"],
            id="paused",
        ),
        pytest.param(
            "paused",
            True,
            True,
            ["kraft item resume w1", "you continued the worker's own conversation"],
            id="paused-in-place",
        ),
        pytest.param(
            "needs_human",
            False,
            False,
            ["kraft item retry w1", "won't carry over", "kraft item skip w1"],
            id="needs-human",
        ),
    ],
)
def test_takeover_prints_next_steps(takeover, capsys, status, recorded, in_place, expect):
    _, _, answers = takeover
    answers["ended"] = {
        "status": status,
        "recorded": recorded,
        "in_place": in_place,
        "warnings": ["HEAD is not on b"],
    }

    cli.main(["item", "takeover", "w1"])

    out = capsys.readouterr().out
    assert "warning: HEAD is not on b" in out
    for text in expect:
        assert text in out
    # Only the verbs that fit the status: `retry` never restores the conversation.
    assert ("kraft item retry" in out) == (status == "needs_human")


def test_takeover_release_flag_only_frees_the_lock(takeover, capsys):
    calls, _, _ = takeover

    cli.main(["item", "takeover", "w1", "--release"])

    assert calls == ["end"]
    assert "released w1" in capsys.readouterr().out


def test_takeover_warns_before_it_continues_the_workers_session_in_place(takeover, capsys):
    calls, _, answers = takeover
    answers["began"] = {**BEGAN, "in_place": True, "agent": "Cursor"}

    cli.main(["item", "takeover", "w1"])

    out = capsys.readouterr().out
    assert (
        "Cursor can't fork: you'll continue the worker's own conversation, "
        "and it keeps what you do." in out
    )
    assert "forking your session" not in out
    assert calls[:3] == ["begin", "starting", "run"]  # said before the agent starts


def test_takeover_of_an_in_place_agent_with_nothing_to_resume_does_not_warn(takeover, capsys):
    _, _, answers = takeover
    answers["began"] = {**BEGAN, "in_place": True, "agent": "Cursor", "resumed_from": None}

    cli.main(["item", "takeover", "w1"])

    out = capsys.readouterr().out
    assert "can't fork" not in out
    assert "starting a fresh session (nothing to resume)" in out


def test_takeover_gives_the_agent_the_environment_the_server_names(takeover, monkeypatch):
    _, ran, answers = takeover
    monkeypatch.setattr(cli.item.os, "environ", {"KRAFT_HOME": "/kept"})
    answers["began"] = {**BEGAN, "env": {"SOME_CONFIG_DIR": "/private"}}

    cli.main(["item", "takeover", "w1"])

    assert ran["env"] == {"KRAFT_HOME": "/kept", "SOME_CONFIG_DIR": "/private"}


def test_takeover_prints_the_begin_warnings_before_the_agent_starts(takeover, capsys):
    calls, _, answers = takeover
    answers["began"] = {**BEGAN, "warnings": ["the hook is gone"]}

    cli.main(["item", "takeover", "w1"])

    assert "warning: the hook is gone" in capsys.readouterr().out
    assert calls[:3] == ["begin", "starting", "run"]


_UNRECORDED = "the session won't be recorded, so the next resume carries no takeover note"


@pytest.mark.parametrize("in_place", [False, True], ids=["fork", "in-place"])
def test_takeover_of_an_agent_that_exits_before_its_process_is_read_keeps_the_marker(
    takeover, capsys, in_place
):
    calls, _, answers = takeover
    answers["began"] = {**BEGAN, "in_place": in_place}
    answers["child_pid"] = answers["gone_pid"]  # gone before `create_time()` can read it
    answers["ended"] = {"status": "paused", "recorded": False, "in_place": False, "warnings": []}

    cli.main(["item", "takeover", "w1"])

    err = capsys.readouterr().err
    assert calls == ["begin", "starting", "run", "wait", "end"]  # marker kept, no pid written
    assert "exited before its process could be recorded" in err
    assert (_UNRECORDED in err) is in_place  # a fork is still found by its session file
    assert "nothing was recorded" not in err


@pytest.mark.parametrize("in_place", [False, True], ids=["fork", "in-place"])
def test_takeover_goes_on_when_the_agents_pid_cannot_be_recorded(takeover, capsys, in_place):
    calls, _, answers = takeover
    answers["began"] = {**BEGAN, "in_place": in_place}
    answers["pid_write_raises"] = RuntimeError("server gone")

    cli.main(["item", "takeover", "w1"])

    err = capsys.readouterr().err
    assert calls == ["begin", "starting", "run", "agent-pid", "wait", "end"]
    assert "could not record the agent's process" in err
    assert (_UNRECORDED in err) is in_place
