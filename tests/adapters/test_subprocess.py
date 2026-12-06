"""`kraft.adapters.subprocess.run_task` -- one real child process per
session, its row, log, env, sandbox and process-group teardown. Reading a
session's result and exit files is test_subprocess_result_files.py."""

import asyncio
import json
import os
import shlex
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest
from support.harness import entry_of, fails_once, own_files
from support.subprocess_adapter import (  # noqa: F401 -- the fixtures
    DOCKER,
    _cancelled,
    _row,
    _running,
    fixture_docker,
    fixture_run,
)
from support.subprocess_result_files import _REJECTED

from kraft import events, logs, store
from kraft.adapters import subprocess as sp
from kraft.worker import refstore
from kraft.worker.backends import docker as docker_backend

_FAKE_CLAUDE = Path(__file__).resolve().parents[2] / "fixtures" / "fake-claude.sh"


def _writes_result(payload: dict) -> list[str]:
    """A command that writes `payload` to $KRAFT_RESULT_PATH and exits 0."""
    return ["sh", "-c", f'printf %s {shlex.quote(json.dumps(payload))} > "$KRAFT_RESULT_PATH"']


# --- run_task ----------------------------------------------------------------------------


async def test_run_task_result_file_wins(run, database):
    status, row = await run(_writes_result({"status": "failed"}))

    assert (status, row["status"]) == ("failed", "failed")
    assert row["pid"] is not None and row["exited_at"] is not None
    types = [e["type"] for e in database.read(lambda c: events.read_after(c, 0, "w1"))]
    assert types[-2:] == ["worker_session_started", "worker_session_exited"]


@pytest.mark.parametrize(
    "cmd, kw, expected",
    [
        (["true"], {}, "done"),
        (["false"], {}, "failed"),
        # Kraft-avpe: an agent that exits 0 with no result file never reached
        # the end of the contract every agent hook is told to follow. The
        # default is False: on.test.run and every other subprocess hook has no
        # result-file contract (the `true` row above).
        (["true"], {"require_result_file": True}, "failed"),
        (["true"], {"post_resolve": lambda base, log, rc: "failed"}, "failed"),
    ],
    ids=["exit-0", "exit-1", "required-result-file-missing", "post-resolve-downgrades"],
)
async def test_run_task_status_without_a_result_file(run, cmd, kw, expected):
    status, row = await run(cmd, **kw)
    assert (status, row["status"]) == (expected, expected)


async def test_run_task_records_the_command_it_ran(run):
    assert (await run(["true"]))[1]["command"] == "true"


@pytest.mark.parametrize(
    "payload, field",
    [
        ({"status": "done_with_concerns", "concerns": "untested retry path"}, "concerns"),
        ({"status": "needs_context", "question": "which branch?"}, "question"),
    ],
    ids=["concerns", "question"],
)
async def test_run_task_stamps_concerns_and_question_onto_the_exit_event(
    run, database, payload, field
):
    """Read off the result file like `read_summary_ref`, and carried on
    `worker_session_exited` -- the only channel this text has, since there is
    no `concerns` column."""
    status, _ = await run(_writes_result(payload))

    assert status == payload["status"]
    ev = database.read(lambda c: events.read_after(c, 0, "w1"))[-1]
    assert ev["type"] == "worker_session_exited"
    assert {k: ev["payload"].get(k) for k in ("concerns", "question")} == {
        "concerns": None,
        "question": None,
        field: payload[field],
    }
    assert ({"concerns", "question"} - {field}).isdisjoint(ev["payload"])


@pytest.mark.parametrize(
    "result, ref",
    [
        (
            {"status": "done", "session_summary_ref": ".engineering/sessions/s1.md"},
            ".engineering/sessions/s1.md",
        ),
        (None, None),
    ],
    ids=["persisted", "absent-leaves-null"],
)
async def test_run_task_persists_session_summary_ref(run, result, ref):
    """03 §3: session_summary_ref from the result file lands on the session row."""
    _, row = await run(_writes_result(result) if result else ["true"])
    assert row["session_summary_ref"] == ref


@pytest.mark.parametrize(
    "cmd, cwd, phrases",
    [
        # Not "failed": a task that never launched is a configuration problem,
        # and a task failure opened a fix cycle no agent could win (Kraft-579).
        # The log has to name what was missing: a 5ms "failed" and a zero-byte
        # log cost an operator the whole diagnosis.
        (["kraft-nonexistent-binary-xyz"], None, ["kraft-nonexistent-binary-xyz", "command"]),
        # Popen raises FileNotFoundError for a missing cwd too, and the two are
        # fixed in different places: do not send anyone hunting for a binary.
        (["echo", "hi"], "no-such-worktree", ["working directory", "no-such-worktree"]),
    ],
    ids=["missing-binary", "missing-cwd"],
)
async def test_run_task_that_cannot_launch_is_a_config_error(
    run, run_dirs, tmp_path, cmd, cwd, phrases
):
    status, row = await run(cmd, "s-mb", **({"cwd": tmp_path / cwd} if cwd else {}))

    assert (status, row["status"]) == ("config_error", "config_error")
    log = own_files(run_dirs, "s-mb").log.read_text()
    for phrase in phrases:
        assert phrase in log


async def test_run_task_builds_the_child_env_instead_of_inheriting_os_environ(
    run, tmp_path, monkeypatch
):
    """Kraft-69atv: `{**os.environ, ...}` gave every worker whatever shell
    started the daemon. The child sees the repo's declared `env` and not a
    repo-scoped leak like VIRTUAL_ENV."""
    monkeypatch.setenv("VIRTUAL_ENV", "/some/other/repo/.venv")
    dumped = tmp_path / "child-env.txt"

    status, _ = await run(
        ["sh", "-c", f'env > "{dumped}"; printf \'{{"status":"done"}}\' > "$KRAFT_RESULT_PATH"'],
        node_id="implementation",
        hook_point="on.implementation.start",
        repo_entry=entry_of({"env": {"MY_REPO": "1"}}),
    )

    assert status == "done"
    child = dict(line.split("=", 1) for line in dumped.read_text().splitlines() if "=" in line)
    assert child["MY_REPO"] == "1"
    assert "VIRTUAL_ENV" not in child
    assert "KRAFT_RESULT_PATH" in child, "the call-site overlay still applies"


async def test_child_stdin_is_devnull(run, monkeypatch):
    """In stream-json mode the CLI waits on stdin before it starts, and the
    child inherits the server's. Measured: `< /dev/null` removes the 3s `no
    stdin data received` wait."""
    seen = {}
    real_popen = subprocess.Popen

    def spy(cmd, **kw):
        seen.update(kw)
        return real_popen(cmd, **kw)

    monkeypatch.setattr(sp.subprocess, "Popen", spy)

    await run(["sh", "-c", "exit 0"])

    assert seen["stdin"] == subprocess.DEVNULL


async def test_require_result_file_does_not_override_a_rate_limited_launch(run):
    """A rejected launch produces no result file by construction, so it must
    still resolve to rate_limited, not be caught as a contract violation. The
    child writes the event a real rejected launch leaves on stdout (which
    run_task redirects to the log) and exits 0."""
    status, _ = await run(
        ["sh", "-c", f"echo '{_REJECTED.strip()}'"],
        node_id="implementation",
        hook_point="on.implementation.start",
        require_result_file=True,
        reader="claude-stream-json",
    )

    assert status == "rate_limited"


async def test_run_task_leaves_the_exit_file_beside_the_result(run, run_dirs):
    """The wiring, not just the helpers: `run_task` passes the wrapped argv to
    `Popen`, which `reattach._adopted_status` depends on."""
    status, _ = await run([sys.executable, "-c", "raise SystemExit(4)"], "s-exit")

    assert status == "failed"
    files = own_files(run_dirs, "s-exit")  # and no result: Kraft-avpe's "no contract"
    assert (sp._resolve_result_file(files.result), files.exit.read_text()) == (None, "4")


# --- the log, live -------------------------------------------------------------------


def _eventually(check, timeout=5.0):
    """True as soon as `check()` is true, False if it never is. The watcher runs
    on its own thread, so a fixed sleep is either flaky or slow."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.02)
    return False


def test_log_time_sidecar_holds_back_a_partial_line(tmp_path):
    """A line without its newline is not a line yet. The sidecar is keyed by
    line number, so stamping a number before the line is complete gives that
    timestamp to whatever text lands next."""
    log = tmp_path / "s.log"
    log.write_text("")
    times = logs.times_path(log)
    stop = threading.Event()
    watcher = threading.Thread(
        target=sp._watch_log, args=(log, times, stop), kwargs={"poll_s": 0.02}, daemon=True
    )
    watcher.start()
    try:
        with open(log, "a") as fh:
            fh.write("first\nsecond")  # 'second' has no newline yet
            fh.flush()
            assert _eventually(lambda: sorted(logs.read_times(times)) == [0])
            time.sleep(0.1)
            assert sorted(logs.read_times(times)) == [0], "a partial line was stamped"
            fh.write("\n")
            fh.flush()
            assert _eventually(lambda: sorted(logs.read_times(times)) == [0, 1])
    finally:
        stop.set()
        watcher.join(timeout=2)
    assert [row["n"] for row in logs.jsonl(log)] == [0, 1]
    assert all(row["t"] is not None for row in logs.jsonl(log))


async def test_log_is_readable_while_the_child_is_still_running(run, run_dirs):
    """Kraft-77z: the log was 0 bytes for the whole node, so `kraft view logs
    -f` streamed nothing. Driven through `fixtures/fake-claude.sh`, not a
    shell one-liner: a shell writes its first line immediately whatever the
    adapter does, so it would pass against the very bug this pins."""
    task = asyncio.create_task(
        run(
            [str(_FAKE_CLAUDE), "-p", "do it", "--append-system-prompt", "ctx"],
            env={"KRAFT_FAKE_CLAUDE": "noop", "KRAFT_FAKE_CLAUDE_STREAM_DELAY": "3"},
        )
    )
    early = []
    deadline = time.monotonic() + 10
    while not task.done() and time.monotonic() < deadline:
        early = list(logs.jsonl(own_files(run_dirs, "s1").log))
        if early:
            break
        await asyncio.sleep(0.05)

    assert (await task)[0] == "done"
    assert early, "the log was empty while the child was still running"
    assert "init" in early[0]["text"]


@pytest.mark.parametrize("seam", [None, "read", "write"], ids=["clean", "bad-read", "bad-write"])
async def test_running_session_row_carries_tokens_before_exit(
    run, database, monkeypatch, caplog, seam
):
    """Kraft-54dk / Kraft-2r8s: usage was harvested once, at exit, so a live
    node's row held NULL tokens and model for its whole run -- and
    `usage_rollup` reports 0 for exactly the node a human is watching.

    Kraft-0jpb, pinning Kraft-41f7: a tick that raises -- reading the log
    (`_progress_usage`) or writing the row (`store.session_progress`) -- is
    logged with its traceback, and the next tick still lands."""
    if seam == "read":
        monkeypatch.setattr(sp, "_progress_usage", fails_once(sp._progress_usage))
    elif seam == "write":
        monkeypatch.setattr(store, "session_progress", fails_once(store.session_progress))
    script = (
        'printf \'{"type":"system","subtype":"init","model":"claude-opus-5"}\\n\'; '
        'printf \'{"type":"assistant","request_id":"req_1","message":'
        '{"model":"claude-opus-5","usage":{"input_tokens":1000,"output_tokens":200}}}\\n\'; '
        "sleep 3; "
        'printf \'{"type":"result","is_error":false,'
        '"usage":{"input_tokens":1000,"output_tokens":200}}\\n\''
    )
    task = asyncio.create_task(
        run(["sh", "-c", script], progress_s=0.2, reader="claude-stream-json")
    )
    live = None
    deadline = time.monotonic() + 10
    while not task.done() and time.monotonic() < deadline:
        row = _row(database, "s1")
        if row and row["status"] == "running" and row["tokens_in"]:
            live = {k: row[k] for k in ("status", "model", "tokens_in", "tokens_out")}
            break
        await asyncio.sleep(0.05)

    assert (await task)[0] == "done"
    # tokens_out stays unknown (None) while the session runs (Kraft-wz83s): the
    # `assistant` line's `output_tokens` is only that message's count as of
    # when it was written, not its final one, so `session_progress` never
    # publishes it live -- only the exit envelope, read once `task` finishes.
    assert live == {
        "status": "running",
        "model": "claude-opus-5",
        "tokens_in": 1000,
        "tokens_out": None,
    }
    failed = [r for r in caplog.records if "usage progress tick failed" in r.getMessage()]
    assert [r.exc_info[1].args for r in failed] == ([] if seam is None else [("poison tick",)])


# --- the process group ---------------------------------------------------------------------


async def test_run_task_child_is_detached(run, database):
    """start_new_session=True: the child sits in its own process group."""
    task = asyncio.create_task(run(["sleep", "5"], "s-d"))
    row = await _running(database, "s-d")
    try:
        # psutil's create_time() is captured for a live child, not silently
        # None -- Chunk C's PID-reuse guard depends on it.
        assert row["pid_start_time"] is not None
        assert os.getpgid(row["pid"]) != os.getpgid(0)
    finally:
        await _cancelled(task)
        try:
            os.kill(row["pid"], signal.SIGKILL)
        except ProcessLookupError:
            pass


def _gone(pid: int, within: float = 2.0) -> bool:
    """`_kill_group` returns the instant it sends SIGKILL, not once the kernel
    has reaped -- a loaded CI box can still see the process for a few ms."""
    deadline = time.monotonic() + within
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.02)
    return False


@pytest.mark.parametrize(
    "script, kw",
    [
        # A worker that backgrounds a child (a fixture server, `just dev`) must
        # not outlive the session (Kraft-1nye).
        ("sleep 30 & echo $! > {pidfile}", {}),
        # SIGTERM first, SIGKILL for what ignores it (serve.py:_terminate's
        # two stages). SIG_IGN on TERM is inherited across fork+exec.
        ("trap '' TERM; sleep 30 & echo $! > {pidfile}", {"group_kill_grace": 0.3}),
    ],
    ids=["sigterm", "sigkill-when-sigterm-is-ignored"],
)
async def test_run_task_kills_a_backgrounded_grandchild_when_the_session_ends(
    run, tmp_path, script, kw
):
    pidfile = tmp_path / "grandchild.pid"

    status, _ = await run(["bash", "-c", script.format(pidfile=pidfile)], **kw)

    assert status == "done"
    assert _gone(int(pidfile.read_text().strip()))


async def test_run_task_group_kill_does_not_delay_a_session_with_no_survivors(run):
    """No backgrounded children, no grace paid: `killpg` on an empty group raises at
    once. The grace is long enough that no load stretches a `true` to half of it."""
    start = time.monotonic()
    assert (await run(["true"], group_kill_grace=30.0))[0] == "done"
    assert time.monotonic() - start < 15.0, "paid the group-kill grace"


async def test_cancelling_run_task_reaps_the_leader_instead_of_paying_the_grace(run, database):
    """Kraft-rki: a pause or skip cancels `run_task` mid-poll, so its `finally`
    SIGTERMs a leader that nothing then reaps. Linux counts an unreaped zombie
    as a live group member, so `_kill_group` waited out the whole grace -- 10s
    per cancel in CI -- while macOS passed. Both halves are asserted so this
    fails for the real reason on either platform."""
    # A grace far past any load-stretched cancel: paying it is then unmistakable, and half of
    # it is the margin (a tight wall-clock bound flaked under parallel load, Kraft-4fi4v).
    grace = 100.0
    task = asyncio.create_task(run(["sleep", "30"], "s-cancel", group_kill_grace=grace))
    pid = (await _running(database, "s-cancel"))["pid"]

    start = time.monotonic()
    await _cancelled(task)
    elapsed = time.monotonic() - start

    assert elapsed < grace / 2, f"cancel paid the grace ({elapsed:.1f}s)"
    try:
        leftover = psutil.Process(pid).status()
    except psutil.NoSuchProcess:
        leftover = None
    assert leftover is None, f"leader {pid} left unreaped ({leftover})"


async def test_run_task_records_usage_when_a_pause_cancels_it(run, database, run_dirs):
    """Kraft-s7c04.18: `deps.cancel` raises CancelledError out of the poll loop,
    so nothing after the `finally` runs -- `session_exited` is never reached and
    neither is any usage read. This is the only place the paused path passes."""
    task = asyncio.create_task(
        run(["sleep", "5"], "s-paused", flush_grace=0, reader="claude-stream-json")
    )
    await _running(database, "s-paused")
    # What the agent flushed on its way out, written where run_task looks.
    own_files(run_dirs, "s-paused").log.write_text(
        json.dumps(
            {
                "type": "result",
                "total_cost_usd": 0.42,
                "usage": {"input_tokens": 0, "output_tokens": 0},
                "modelUsage": {"claude-opus-5": {"inputTokens": 1000, "outputTokens": 20}},
            }
        )
        + "\n"
    )
    await database.write(lambda c: store.pause_work_item(c, "w1", ["s-paused"]))
    await _cancelled(task)

    row = _row(database, "s-paused")
    assert (row["status"], row["tokens_in"]) == ("paused", 1000)
    assert row["cost_usd"] == pytest.approx(0.42)


async def test_run_task_waits_for_the_flush_only_when_the_row_is_paused(run, monkeypatch):
    """The wait exists because `_kill_group` SIGTERMs the group the instant the
    poll loop leaves, milliseconds after the route's SIGINT. It must not be
    paid on a normal exit."""
    slept = []

    async def fake_sleep(s):
        slept.append(s)

    monkeypatch.setattr(sp, "_flush_sleep", fake_sleep)

    assert (await run(["true"], flush_grace=2.0))[0] == "done"
    assert slept == []


# --- the docker sandbox ------------------------------------------------------------------


async def test_run_task_runs_sandboxed_through_docker_and_removes_the_container_by_name(
    run, docker, tmp_path
):
    """Not just "the command ran" (it would have, unwrapped, too): it ran
    *through docker*. And Kraft-rki: the pid Kraft tracks is `docker run`'s own
    client, not the container, which survives a SIGKILLed client because the
    docker daemon parents it -- so `run_task` reaches it a second way, by the
    name `docker_argv` gave it."""
    status, _ = await run(_writes_result({"status": "done"}), "s-sandbox", sandbox=DOCKER)

    assert status == "done"
    assert (tmp_path / "docker-was-called").exists()
    assert docker.read_text().splitlines() == ["kraft-w1-s-sandbox"]


@pytest.mark.parametrize("host_moved", [False, True], ids=["published", "host-moved"])
async def test_run_task_publishes_the_branch_a_sandboxed_session_committed(
    run, docker, repo, run_dirs, database, tmp_path, host_moved
):
    """The worker commits into its ref store, never the repository; the
    branch reaches the repository only through the sync when the session
    ends, and never over a move made in the repository meanwhile -- that one
    is left alone and recorded, the only trace a person gets of it. The fake
    docker runs the command on the host, so the command writes the store's
    loose ref itself, as git in the container would."""
    await run(["true"], "s-setup")
    branch = database.read(lambda c: store.branch_of(c, "w1"))
    wt = tmp_path / "wt"
    subprocess.run(["git", "worktree", "add", "-q", "-b", branch, str(wt)], cwd=repo, check=True)
    tree = subprocess.check_output(["git", "rev-parse", "main^{tree}"], cwd=repo, text=True).strip()

    def commit(message):
        return subprocess.check_output(
            ["git", "commit-tree", tree, "-p", "main", "-m", message], cwd=repo, text=True
        ).strip()

    work, host = commit("w"), commit("host")
    gitdir = (repo / ".git" / "worktrees" / "wt").resolve()
    loose = refstore.shadow_dir(run_dirs.base, gitdir) / "refs" / "heads" / branch
    script = f"mkdir -p {loose.parent} && echo {work} > {loose}"
    if host_moved:
        script += f" && git -C {repo} update-ref refs/heads/{branch} {host}"

    status, _ = await run(["sh", "-c", script], "s-refs", sandbox=DOCKER, cwd=wt)

    assert status == "done"
    head = subprocess.check_output(["git", "rev-parse", branch], cwd=repo, text=True)
    assert head.strip() == (host if host_moved else work)
    unsynced = [
        e["payload"]
        for e in database.read(lambda c: events.read_after(c, 0, "w1"))
        if e["type"] == "sandbox_branch_not_synced"
    ]
    assert [u["session_id"] for u in unsynced] == (["s-refs"] if host_moved else [])


async def test_an_image_without_the_command_stops_as_config_error(run, docker):
    """Exit 127 from a container that exists read as the agent failing, and
    opened a fix loop no agent can win by editing source."""
    status, row = await run(["kraft-no-such-cli"], "s-noexe", sandbox=DOCKER)

    assert (status, row["status"]) == ("config_error", "config_error")
    assert "has no 'kraft-no-such-cli'" in Path(row["log_path"]).read_text()


@pytest.mark.parametrize(
    ("cmd", "inspect", "status", "confirmed"),
    [
        (["sh", "-c", "exit 137"], "true 33554432 137", "config_error", True),
        (["sh", "-c", "exit 137"], "false 33554432 137", "config_error", False),
        (["sh", "-c", "exit 137"], "false 0 137", "failed", None),
        (_writes_result({"status": "done"}), "true 33554432 0", "done", True),
    ],
    ids=["oom-killed", "unconfirmed", "exit-137-without-a-limit", "survived-a-killed-child"],
)
async def test_a_session_its_memory_limit_killed_stops_naming_the_limit(
    run, docker, database, tmp_path, monkeypatch, cmd, inspect, status, confirmed
):
    """The same limit kills a retry the same way: a stop for a person, not a fix loop.
    Docker on cgroup v2 can drop its flag, so 137 under a limit is an unconfirmed kill."""
    monkeypatch.setattr(docker_backend, "OOM_FLAG_GRACE_S", 0)
    (answer := tmp_path / "inspect").write_text(inspect + "\n")
    monkeypatch.setenv("FAKE_DOCKER_INSPECT", str(answer))

    got, row = await run(cmd, "s-oom", sandbox={**DOCKER, "resources": {"memory": "32m"}})

    assert (got, row["status"]) == (status, status)
    logged = database.read(lambda c: events.read_after(c, 0, "w1"))
    recorded = {"session_id": "s-oom", "memory": "32m", "confirmed": confirmed}
    oom = [e["payload"] for e in logged if e["type"] == "sandbox_oom_killed"]
    assert oom == ([] if confirmed is None else [recorded])
    if status == "config_error":
        last = Path(row["log_path"]).read_text().strip().splitlines()[-1]
        said = "by its memory limit (32m)" if confirmed else "under its 32m memory limit (the"
        assert last.startswith(f"kraft: a process in the sandbox was killed {said}")
        assert confirmed or "the runtime did not confirm it was the limit)" in last


@pytest.mark.parametrize(
    ("status", "ends"),
    [
        (None, "config_error"),
        ("failed", "config_error"),
        ("unknown", "config_error"),
        ("done_with_concerns", "done_with_concerns"),
    ],
    ids=["no-word", "failed", "unknown", "reported"],
)
async def test_an_oom_kill_overrides_only_a_session_without_a_result(
    run, database, tmp_path, status, ends
):
    """`run` files work item `w1`. A session that reported a result keeps it."""
    log = tmp_path / "s.log"
    log.touch()
    assert (
        await sp.record_oom_kill(
            database, "w1", "s", log, docker_backend.OomKill("32m", True), status
        )
        == ends
    )


async def test_a_sandbox_client_runs_outside_the_worktree(run, docker, tmp_path, monkeypatch):
    """Podman leaves an `oom` file where its client runs; in the worktree a
    later session could commit it. The client's directory goes with it."""
    popen, started = sp.subprocess.Popen, []
    monkeypatch.setattr(
        sp.subprocess, "Popen", lambda *a, **kw: started.append(kw.get("cwd")) or popen(*a, **kw)
    )
    status, _ = await run(["true"], "s-cwd", sandbox=DOCKER)

    assert status == "done"
    assert str(docker_backend.client_dir("w1-s-cwd")) in started and str(tmp_path) not in started
    assert not docker_backend.client_dir("w1-s-cwd").exists()


async def test_a_ref_store_that_cannot_be_prepared_stops_as_config_error(
    run, docker, monkeypatch, tmp_path
):
    """Never launched without its ref store: that would be a sandbox whose
    worker cannot commit, or worse, one given the repository's refs."""

    def refuse(*a, **kw):
        raise RuntimeError("not on a branch")

    monkeypatch.setattr(refstore, "prepare", refuse)
    status, row = await run(["true"], "s-norefs", sandbox=DOCKER)

    assert (status, row["status"]) == ("config_error", "config_error")
    assert not (tmp_path / "docker-was-called").exists()
    assert "not on a branch" in Path(row["log_path"]).read_text()


async def test_run_task_tears_down_the_container_on_cancel(run, docker, database):
    """Kraft-rki: a pause or skip cancels `run_task` from inside the poll loop,
    which used to propagate straight past the container teardown. A container
    is parented by the docker daemon, not Kraft's process group, so that
    teardown is its only kill switch."""
    task = asyncio.create_task(run(["sleep", "5"], "s-sandbox-cancel", sandbox=DOCKER))
    for _ in range(200):
        row = _row(database, "s-sandbox-cancel")
        if row and row["status"] == "running":
            break
        await asyncio.sleep(0.02)
    await _cancelled(task)

    assert docker.read_text().splitlines() == ["kraft-w1-s-sandbox-cancel"]


@pytest.mark.parametrize(
    ("filed", "late"),
    [(None, ["GIT_AUTHOR_NAME"]), ({"/repo": ("MY_REPO", "OPENAI_API_KEY")}, [])],
    ids=["live", "names-as-filed"],
)
async def test_run_task_passes_env_through_to_docker_argv(
    run, docker, monkeypatch, run_dirs, filed, late
):
    """Kraft-rki: `env=` was silently dropped once `sandbox` was set -- only
    `FORWARDED_ENV` crosses into the container bare. `dispatch.py` passes
    `PYTHONDONTWRITEBYTECODE=1` for `on.test.run` so a fix-loop re-measure
    cannot import a stale `.pyc`. `docker_argv` itself (backends/test_docker.py) turns
    `env=` into `-e` flags; this checks `run_task` forwards it at all. An item
    sandboxed at filing passes only the names it was filed with (Kraft-8g7fp)."""
    snapshot = SimpleNamespace(repository_env_names=filed)
    reader = SimpleNamespace(materialized_chain_of=lambda row: snapshot)  # dispatch's alone
    monkeypatch.setattr("kraft.executor.dispatch.store", reader)
    seen = {}
    real_docker_argv = docker_backend.docker_argv

    def fake_docker_argv(cmd, cwd, sandbox, results_dir, **kw):
        seen.update(kw)
        return real_docker_argv(cmd, cwd, sandbox, results_dir, **kw)

    monkeypatch.setattr(docker_backend, "docker_argv", fake_docker_argv)

    monkeypatch.setenv("GIT_AUTHOR_NAME", "Daemon")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "Daemon")
    # Done only if the fake docker, run in the client's own env (what a bare
    # `-e MY_REPO` copies from), handed the value on.
    writes = _writes_result({"status": "done"})
    writes[-1] = '[ "$MY_REPO" = 1 ] && ' + writes[-1]
    repo = {"env": {"MY_REPO": "1", "GIT_AUTHOR_NAME": "R"}, "env_passthrough": ["OPENAI_API_KEY"]}
    status, _ = await run(
        writes, sandbox=DOCKER, env={"PYTHONDONTWRITEBYTECODE": "1"}, repo_entry=entry_of(repo)
    )

    assert status == "done"
    # The container has no ~/.gitconfig: the identity crosses as env, under a
    # repository's own `env:`. That, and a credential, cross by name only
    # (Kraft-1u0hp); the CLI gets a home that outlives --rm.
    # A repository name it was not filed with leaves the daemon's identity in place.
    identity = {} if late else {"GIT_AUTHOR_NAME": "Daemon"}
    assert seen["env"] == {
        **identity,
        "GIT_COMMITTER_NAME": "Daemon",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    assert list(seen["passthrough"]) == ["OPENAI_API_KEY", "MY_REPO", *late]
    assert seen["home"] == run_dirs.base / "items" / "w1" / "sandbox-home"


async def test_run_task_sandboxed_with_the_daemon_down_is_a_config_error(
    run, run_dirs, tmp_path, monkeypatch
):
    """Kraft-nc9gm: `docker run` itself failing to launch (daemon down, or an
    image pull failure) is the same infra-not-agent class as
    `test_run_task_that_cannot_launch_is_a_config_error`, one step later.
    Told by docker never writing `--cidfile`, not by its wording (Kraft-6ltwh),
    so this fake prints what docker-cli 29.7.2 does and writes no cidfile."""
    message = "failed to connect to the docker API; check if the daemon is running"
    bin_dir = tmp_path / "fake-docker-daemon-down"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text(f"#!/usr/bin/env bash\necho {shlex.quote(message)} >&2\nexit 1\n")
    docker.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    # An earlier launch's container id is not this launch's (Kraft-6ltwh).
    own_files(run_dirs, "s-daemon-down").folder.mkdir(parents=True)
    own_files(run_dirs, "s-daemon-down").cid.write_text("old-id")
    status, row = await run(["echo", "hi"], "s-daemon-down", sandbox=DOCKER)
    assert (status, row["status"]) == ("config_error", "config_error")
    assert "daemon" in own_files(run_dirs, "s-daemon-down").log.read_text()


async def test_run_task_sandboxed_command_printing_dockers_words_is_its_own_failure(
    run, docker, run_dirs
):
    """Kraft-6ltwh: the log holds the sandboxed command's own output too. A
    task that itself prints docker's daemon-down wording (a test exercising
    docker, a worker echoing it) ran in a container docker did create, so its
    failure is its own -- the fix loop's, not a launch failure."""
    cmd = ["sh", "-c", "echo 'Cannot connect to the Docker daemon. Is it running?' >&2; exit 1"]

    status, row = await run(cmd, "s-says-docker", sandbox=DOCKER)

    assert (status, row["status"]) == ("failed", "failed")
    assert "Docker daemon" in own_files(run_dirs, "s-says-docker").log.read_text()


async def test_run_task_nets_a_resumed_session_with_its_own_reader(run):
    """Kraft-wge0e: `run_task` hands `session_exited` the reader it read the
    usage with, so a second session on a codex thread records only what it
    added to the thread's running total, not the whole thread again."""

    def codex(total_in):
        lines = [
            {"type": "thread.started", "thread_id": "thread-1"},
            {"type": "turn.completed", "usage": {"input_tokens": total_in, "output_tokens": 1}},
        ]
        return ["printf", "%s\n", *(json.dumps(line) for line in lines)]

    await run(codex(100), "s-first", reader="codex-json")
    _, row = await run(codex(160), "s-resumed", reader="codex-json")

    assert row["tokens_in"] == 60


async def test_run_task_opens_the_session_log_private(run, run_dirs):
    """Kraft-9efnk.18: a session log is a whole agent session."""
    await run(["true"], "s-private")
    assert own_files(run_dirs, "s-private").log.stat().st_mode & 0o777 == 0o600
