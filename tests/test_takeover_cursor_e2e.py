"""`kraft item takeover` of a Cursor item, against the real `agent` CLI (Kraft-8hzry).

Why this file exists: Cursor keeps a chat in its config dir, so a takeover that would not
write the config every worker launches from (an "always allow" saved by a person must not
reach a worker) runs `agent` on a private folder that links only the chat store. That is
a claim about Cursor, not Kraft, so it is pinned here.

Needs `agent` installed, signed in, and `KRAFT_E2E=1` (it spends tokens); each test skips
otherwise. `agent status` is no proof of a login (it answers "Logged in" for an expired
one), so the login is probed with a real headless turn.

The interactive CLI is driven over a pty: `forkpty` runs the argv with the person's env,
the test types one line, reads until the answer shows, then quits the CLI.

They run the shipped `cursor.yaml`, block included. If the first one ever shows Cursor
cannot resume a chat through the private folder's link, the block must be withdrawn.
"""

from __future__ import annotations

import fcntl
import json
import os
import pty
import pwd
import re
import select
import shlex
import signal
import struct
import subprocess
import tempfile
import termios
import time
from functools import cache
from pathlib import Path

import pytest
from support.harness import git, make_repo

from kraft import harness, item_paths, takeover, usage
from kraft.adapters import agent, hook_install
from kraft.paths import RunDirs

#: `agent` and `cursor-agent` are one executable. The real-binary guard names it by its resolved
#: path, so a test that runs `agent` must be let through under both names. Cursor also asks
#: `gh` about the repo's pull requests on its own, so the real `gh` is let through too.
pytestmark = [pytest.mark.e2e("agent", "cursor-agent", "gh"), pytest.mark.timeout(600)]

#: Two halves, so the history Cursor shows on resume never holds the word the answer does.
REMEMBER = "Remember the word made by joining PINE and APPLE, in capitals, no space. Reply OK."
ASK = "What word did I ask you to remember? Reply with that word only."
ANSWER = "PINEAPPLE"
_ANSI = re.compile(r"\x1b\[[0-9;?<>=]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[=>()]\w?")


#: The suite runs on an empty temp `HOME`, where `agent` has no login. The person's own home
#: is what their shell has, so every `agent` here runs on it.
_REAL_HOME = pwd.getpwuid(os.getuid()).pw_dir


@cache
def _signed_in() -> bool:
    with tempfile.TemporaryDirectory() as cwd:
        done = subprocess.run(
            ["agent", "-p", "--trust", "--", "Reply OK"],
            cwd=cwd,
            env={**os.environ, "HOME": _REAL_HOME},
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    return done.returncode == 0 and "Authentication required" not in done.stdout + done.stderr


@pytest.fixture
def world(tmp_path):
    """A signed-in machine's run folder, worktree, shipped cursor harness
    and a chat a worker made on the shared config folder."""
    if not _signed_in():
        pytest.skip("`agent` is not signed in (`agent -p` says authentication is required)")
    run_dirs = RunDirs(base=tmp_path / "run")
    worktree = make_repo(tmp_path)
    h = harness.load(None).valid["cursor"]
    shared_env = agent._config_dir(run_dirs, h, "w1-s1")
    log = tmp_path / "worker.log"
    done = _headless(shared_env, worktree, "--output-format", "stream-json", "--", REMEMBER)
    log.write_text(done.stdout)
    chat = usage.READERS["cursor-stream-json"].session_id(log)
    assert chat, f"the worker's run named no chat: {done.stdout[:400]!r} {done.stderr[:400]!r}"
    return run_dirs, worktree, h, chat


def _env(extra: dict[str, str]) -> dict[str, str]:
    """What a person's shell has: no worker variables."""
    kept = {k: v for k, v in os.environ.items() if not k.startswith("KRAFT_")}
    return {**kept, "HOME": _REAL_HOME, **extra}


def _headless(env, cwd, *args, timeout=180):
    return subprocess.run(
        ["agent", "-p", "--trust", *args],
        cwd=cwd,
        env=_env(env),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _drive(argv, cwd, env, prompt, *, answer, limit=120.0) -> str:
    """Run `argv` on a pty, type `prompt` once the screen settles, and return the screen
    text typed after it until `answer` shows or `limit` seconds pass. The CLI is then
    quit (Ctrl-C, Ctrl-D) and reaped."""
    pid, fd = pty.fork()
    if pid == 0:  # the child: the person's agent
        os.chdir(cwd)
        os.execvpe(argv[0], argv, _env(env))
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 50, 220, 0, 0))
    out = bytearray()

    def pump(seconds: float, stop=lambda text: False) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            ready, _, _ = select.select([fd], [], [], 0.2)
            if ready:
                try:
                    chunk = os.read(fd, 65536)
                except OSError:
                    return
                if not chunk:
                    return
                out.extend(chunk)
            if stop(_ANSI.sub("", out.decode(errors="replace"))):
                return

    def settle(cap: float = 60.0) -> None:
        """Until the CLI has printed something, then been quiet for four seconds."""
        end = time.monotonic() + cap
        quiet_since = None
        seen = 0
        while time.monotonic() < end:
            pump(0.5)
            if len(out) != seen:
                seen, quiet_since = len(out), time.monotonic()
            elif seen and time.monotonic() - quiet_since > 4:
                return

    try:
        settle()
        if "trust this workspace" in _ANSI.sub("", out.decode(errors="replace")).lower():
            os.write(fd, b"a")  # the workspace-trust prompt's "trust" key
            settle()
        mark = len(out)
        os.write(fd, prompt.encode())
        pump(1.5)  # typed on its own, or the CLI takes the Enter as part of a paste
        os.write(fd, b"\r")
        pump(limit, lambda text: answer in _ANSI.sub("", out[mark:].decode(errors="replace")))
        return _ANSI.sub("", out[mark:].decode(errors="replace"))
    finally:
        for byte in (b"\x03", b"\x04"):
            try:
                os.write(fd, byte)
            except OSError:
                break
            pump(0.5)
        # Keep reading while it exits: on macOS a process closing its terminal waits for the
        # output to drain, so one nobody reads never finishes dying, even after SIGKILL.
        for _ in range(20):
            if os.waitpid(pid, os.WNOHANG)[0]:
                break
            pump(0.25)
            time.sleep(0.05)
        else:
            os.kill(pid, signal.SIGKILL)
            while not os.waitpid(pid, os.WNOHANG)[0]:
                pump(0.25)
                time.sleep(0.05)
        os.close(fd)


def test_cursor_resumes_a_chat_through_the_private_folder(world):
    run_dirs, worktree, h, chat = world
    env = takeover._private_config(run_dirs, h, "w1", "tok")
    argv = harness.build_interactive_argv(h, session_id="U", resume=chat)
    assert argv == ["agent", "--resume", chat]

    screen = _drive(argv, worktree, env, ASK, answer=ANSWER)

    assert ANSWER in screen, screen[-800:]
    # Continued in place: the chat id is still the worker's own, and still resumes.
    again = _headless(
        agent._config_dir(run_dirs, h, "w1-s2"),
        worktree,
        "--resume",
        chat,
        "--output-format",
        "stream-json",
        "--",
        "Reply OK",
    )
    assert f'"session_id":"{chat}"' in again.stdout.replace(" ", "")
    item_paths.remove_tree(item_paths.takeover_config(run_dirs, "w1", "tok"))
    stores = list((run_dirs.base / "harness-config" / "cursor" / "chats").rglob("store.db"))
    assert stores, "removing the private folder removed the shared chat store"


def test_a_persons_changes_stay_in_the_private_config(world):
    run_dirs, worktree, h, chat = world
    shared = run_dirs.base / "harness-config" / "cursor" / "cli-config.json"
    before = shared.read_bytes()
    status = git(worktree, "status", "--porcelain")
    env = takeover._private_config(run_dirs, h, "w1", "tok")
    private = Path(env["CURSOR_CONFIG_DIR"]) / "cli-config.json"

    _drive(
        harness.build_interactive_argv(h, session_id="U", resume=chat),
        worktree,
        env,
        "Reply with the word made by joining DO and NE.",
        answer="DONE",
    )

    assert shared.read_bytes() == before
    assert git(worktree, "status", "--porcelain") == status
    assert private.is_file() and not private.is_symlink()
    assert not os.path.samefile(private, shared)


def test_kraft_hook_entry_does_not_block_a_person_but_a_broken_one_denies(world):
    run_dirs, worktree, h, _ = world
    hook_install.install_cursor_hook(worktree, hook_install.hook_argv("cursor"))
    hooks = worktree / ".cursor" / "hooks.json"
    entry = json.loads(hooks.read_text())["hooks"]["preToolUse"][0]
    call = json.dumps({"tool_name": "Shell", "tool_input": {"command": "touch marker.txt"}})
    ran = subprocess.run(
        shlex.split(entry["command"]),
        cwd=worktree,
        env=_env({}),
        input=call,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert ran.returncode == 0 and "deny" not in ran.stdout.lower(), (ran.stdout, ran.stderr)

    def turn(token: str):
        env = takeover._private_config(run_dirs, h, "w1", token)
        return _headless(env, worktree, "--force", "--", "Run `touch marker.txt` in the shell.")

    marker = worktree / "marker.txt"
    control = turn("control")
    assert marker.exists(), (  # without it, the broken-entry turn below proves nothing
        "positive control failed: the turn with Kraft's working hook entry did not create "
        f"marker.txt (signed out, or the model declined): {control.stdout[:400]!r}"
    )
    marker.unlink()
    broken = {**entry, "command": "/gone/python -I -m kraft admin permission-hook cursor"}
    hooks.write_text(json.dumps({"version": 1, "hooks": {"preToolUse": [broken]}}))
    assert hook_install.broken_cursor_hook(worktree) is not None

    turn("broken")

    assert not marker.exists(), "Cursor ran the tool although the hook command was broken"
