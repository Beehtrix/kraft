"""Drive an interactive terminal CLI through a pty with a scripted conversation:
the e2e tests of `kraft item takeover` use it to run an agent's own interactive
command line the way a person would, without a person."""

from __future__ import annotations

import fcntl
import os
import pty
import re
import select
import struct
import subprocess
import termios
import time
from pathlib import Path

_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07|\x1b[()][0-9A-B]")

#: What a CLI prints on its first screen when a person has to answer before it
#: will take a turn: a folder-trust question or a sign-in / API-key request.
_FIRST_RUN = re.compile(
    r"trust (?:this|the|these)[^\n]{0,40}(?:folder|workspace|director|files?)"
    r"|do you trust|sign[ -]?in|log[ -]?in\b|not (?:signed|logged) in|authenticate"
    r"|api[ -_]?key|press enter to (?:open|continue)",
    re.IGNORECASE,
)


#: A folder-trust question, which a person can answer yes to; a sign-in cannot be.
_TRUST = re.compile(r"do you trust|trust (?:this|the|these)", re.IGNORECASE)


class NeedsSetup(RuntimeError):
    """The CLI stopped at a first-run prompt a person has to answer. The message
    is what the terminal showed, so whoever files the bead can quote it."""


def _plain(raw: bytes) -> str:
    return _ANSI.sub("", raw.decode(errors="replace")).replace("\r", "")


def drive(
    argv: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    turns: list[str],
    quit_keys: str = "\x03\x03",
    trust_keys: str = "",
    settle_s: float = 3.0,
    turn_cap_s: float = 90.0,
    timeout_s: float = 240.0,
) -> str:
    """Run `argv` on a pty, type each of `turns` (Enter-terminated) once the
    output has been quiet for `settle_s` seconds, then send `quit_keys` and wait
    for the process to exit (killing it past `timeout_s`). Returns everything
    the terminal printed. If the first screen asks to trust the folder and
    `trust_keys` is given, they answer it (the keys a person would press) before
    the turns; the folder is a throwaway the caller made.

    Each wait ends at the first of: `settle_s` (`settle_s * 3` after a turn) of
    silence, `turn_cap_s` since it began, `timeout_s` overall. The cap is what
    ends a wait on a TUI that never goes quiet. Raises `NeedsSetup`, with the
    first screen's text, if that screen is a trust or sign-in prompt."""
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 50, 160, 0, 0))
    proc = subprocess.Popen(  # noqa: S603 -- the caller's argv
        argv, cwd=cwd, env=env, stdin=slave, stdout=slave, stderr=slave, start_new_session=True
    )
    os.close(slave)
    out = bytearray()
    deadline = time.monotonic() + timeout_s

    def pump(quiet_for: float, cap: float = turn_cap_s) -> None:
        """Read until the terminal has said nothing for `quiet_for` seconds, or
        `cap` has passed, or the overall deadline."""
        began = last = time.monotonic()
        stop = min(deadline, began + cap)
        while time.monotonic() < stop and proc.poll() is None:
            ready, _, _ = select.select([master], [], [], 0.2)
            if ready:
                try:
                    chunk = os.read(master, 65536)
                except OSError:
                    return
                if not chunk:
                    return
                out.extend(chunk)
                last = time.monotonic()
            elif time.monotonic() - last >= quiet_for:
                return

    def drain() -> None:
        while select.select([master], [], [], 0.2)[0]:
            try:
                chunk = os.read(master, 65536)
            except OSError:
                return
            if not chunk:
                return
            out.extend(chunk)

    try:
        pump(settle_s)  # the TUI's first screen
        seen = 0  # the part of the output the first-run check reads
        if trust_keys and _TRUST.search(_plain(bytes(out))):
            os.write(master, trust_keys.encode())
            seen = len(out)
            pump(settle_s)
        screen = _plain(bytes(out[seen:]))
        if _FIRST_RUN.search(screen):
            raise NeedsSetup(f"{argv[0]} stopped at a first-run prompt:\n{screen.strip()[-1500:]}")
        for turn in turns:
            os.write(master, turn.encode() + b"\r")
            pump(settle_s * 3)  # the model's answer
        for key in quit_keys:
            os.write(master, key.encode())
            time.sleep(0.5)
        # Keep reading while it exits: a pty's unread output is lost once the
        # child is gone (macOS), so a plain wait() would drop its last words.
        pump(float("inf"), cap=deadline - time.monotonic())
        drain()
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        os.close(master)
    return out.decode(errors="replace")
