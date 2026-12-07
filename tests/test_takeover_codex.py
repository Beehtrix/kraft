"""`kraft item takeover` on a real `codex`: the interactive command opens the worker's
session, the fork's rollout names it, and the lookup finds it."""

from __future__ import annotations

import fcntl
import os
import pty
import pwd
import re
import select
import struct
import subprocess
import termios
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from kraft import harness, usage
from kraft.takeover_lookup import LOOKUPS, LookupRequest

# Codex's update dialog ("Update available! 0.155.0 -> 0.174.0", "Update now"). The scripted
# keys would answer it, and Enter installs the update: so it fails the test instead.
_UPDATE_DIALOG = re.compile(r"Update available|Update now", re.IGNORECASE)
_PROMPT = "Reply with the single word OK and nothing else. Use no tools."


def _drive(argv, cwd, *, send, quit_after):
    """Run `argv` on a pty like a person: type `send` once the UI is up, then quit with Ctrl-C
    twice (a killed codex leaves its thread's writer lock behind, and the next resume is
    refused). A stuck UI ends the test, never hangs it."""
    parent, child = pty.openpty()
    fcntl.ioctl(child, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 0, 0))
    proc = subprocess.Popen(
        argv,
        cwd=cwd,
        stdin=child,
        stdout=child,
        stderr=child,
        env={**os.environ, "TERM": "xterm-256color"},
        start_new_session=True,
    )
    os.close(child)
    start = time.monotonic()
    out = b""
    # Enter right behind the text reads as part of a paste and adds a line instead of sending.
    keys = [(8, send.encode()), (10, b"\r"), (quit_after, b"\x03"), (quit_after + 1, b"\x03")]
    while time.monotonic() - start < quit_after + 30 and proc.poll() is None:
        ready, _, _ = select.select([parent], [], [], 0.5)
        if ready:
            try:
                chunk = os.read(parent, 65536)
            except OSError:
                break
            if not chunk:
                break
            out += chunk
            seen = out.decode(errors="replace")
            if _UPDATE_DIALOG.search(seen):
                # Answering it would install a new codex on the operator's machine.
                proc.kill()
                proc.wait()
                os.close(parent)
                pytest.fail(f"codex asked to update itself:\n{seen[-1500:]}")
        if keys and time.monotonic() - start > keys[0][0]:
            os.write(parent, keys.pop(0)[1])
    if proc.poll() is None:
        proc.kill()  # it would not quit: the test goes on, and its resume may be refused
    proc.wait()
    os.close(parent)
    return out.decode(errors="replace")


@pytest.fixture
def trust_folder():
    """Marks a folder trusted in the operator's `~/.codex/config.toml`, so the UI opens the
    session instead of asking first (a fork made after that dialog is never written), and
    puts the file back as it was."""
    path = Path(pwd.getpwuid(os.getuid()).pw_dir) / ".codex" / "config.toml"
    before = path.read_bytes() if path.exists() else None

    def trust(folder):
        entry = f'\n[projects."{folder.resolve()}"]\ntrust_level = "trusted"\n'
        path.write_bytes((before or b"") + entry.encode())

    yield trust
    if before is None:
        path.unlink(missing_ok=True)
    else:
        path.write_bytes(before)


@pytest.mark.e2e("codex")
@pytest.mark.timeout(480)  # two real turns, a pty session of about 70 s, and a resume
def test_real_codex_fork_is_found_by_its_rollout(tmp_path, monkeypatch, trust_folder):
    monkeypatch.setenv("HOME", pwd.getpwuid(os.getuid()).pw_dir)  # codex's sign-in lives there
    work = tmp_path / "wt"
    work.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=work, check=True)
    trust_folder(work)
    h = harness.load(None).valid["codex"]
    log = tmp_path / "exec.log"

    # The worker's session: what Kraft's own headless launch makes.
    argv = harness.build_argv(h, prompt=_PROMPT, context="Smoke test.", options={}, resume=None)
    with log.open("w") as out:
        done = subprocess.run(
            argv,
            cwd=work,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT,
            timeout=300,
        )
    assert done.returncode == 0, log.read_text()[-2000:]
    worker_id = usage.READERS["codex-json"].session_id(log)
    assert worker_id

    # The person's session: the shipped interactive argv, one turn, then quit.
    since = datetime.now(UTC)
    interactive = harness.build_interactive_argv(h, session_id="unused", resume=worker_id)
    assert interactive == ["codex", "fork", worker_id]
    # The only flag the test adds: the update check off, so no dialog takes the scripted keys
    # (and the test never updates the operator's codex).
    quiet = [*interactive, "-c", "check_for_update_on_startup=false"]
    transcript = _drive(quiet, work, send=_PROMPT, quit_after=60)
    notes: list[str] = []
    found = LOOKUPS["codex_rollout"](
        LookupRequest(
            pattern=None,
            provider_id=None,
            source_id=worker_id,
            cwd=str(work),
            since=since - timedelta(seconds=5),
            until=datetime.now(UTC),
            notes=notes,
        )
    )
    # Also proves `forked_from_id` is in the fork's rollout on this codex version.
    assert found and found != worker_id, (notes, transcript[-2000:])

    # `codex exec resume` accepts the id found: the next Kraft resume works.
    with log.open("a") as out:
        again = subprocess.run(
            harness.build_argv(h, prompt=_PROMPT, context="Smoke test.", options={}, resume=found),
            cwd=work,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT,
            timeout=300,
        )
    assert again.returncode == 0, log.read_text()[-2000:]
