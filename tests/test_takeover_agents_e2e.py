"""`kraft item takeover` for the agents that can't fork: the interactive command
line the shipped `interactive:` block builds opens the worker's own session and
keeps its id. Each test runs the real CLI, signed in on the operator's machine
(`KRAFT_E2E=1 just test tests/test_takeover_agents_e2e.py --no-testmon`).

Proof: a headless turn starts a session; the interactive command, run on a pty,
is told a codeword; the same session id is then resumed headlessly and asked for
it. A takeover that minted a new session would not remember."""

from __future__ import annotations

import os
import pwd
import secrets
import subprocess
from pathlib import Path

import pytest
from support.interactive_cli import NeedsSetup, drive

from kraft import harness, usage


def _headless(h, log, tmp_path, prompt, *, resume=None, extra=(), options=None):
    argv = harness.build_argv(
        h,
        prompt=prompt,
        context="A smoke test of the command line.",
        options=options or {},
        resume=resume,
        extra=tuple(extra),
    )
    with log.open("a") as out:
        done = subprocess.run(
            argv,
            cwd=tmp_path,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT,
            timeout=300,
        )
    assert done.returncode == 0, log.read_text()[-2000:]


def _continues_in_place(
    h_id, reader, tmp_path, monkeypatch, *, extra=(), options=None, turns=None, quit_keys="\x03\x03"
):
    home = pwd.getpwuid(os.getuid()).pw_dir  # the sign-in lives under the real HOME
    monkeypatch.setenv("HOME", home)
    h = harness.load(None).valid[h_id]
    log = tmp_path / "worker.log"
    _headless(
        h,
        log,
        tmp_path,
        "Reply with the single word OK. Use no tools.",
        extra=extra,
        options=options,
    )
    sid = usage.READERS[reader].session_id(log)
    assert sid, log.read_text()[-2000:]

    argv = harness.build_interactive_argv(h, session_id="unused", resume=sid)
    assert sid in argv  # the worker's own id, not a minted one
    codeword = f"PELICAN-{secrets.token_hex(3)}"
    try:
        drive(
            argv,
            cwd=tmp_path,
            env={**os.environ, "HOME": home},
            turns=turns or [f"Remember the codeword {codeword}. Reply OK. Use no tools."],
            quit_keys=quit_keys,
            trust_keys="\r",  # a folder-trust question: the tmp_path is ours
        )
    except NeedsSetup as stop:
        # Fail, never skip: a skipped e2e would let the block ship unproved. The
        # message is the CLI's own prompt text, for the bead the fallback files.
        pytest.fail(str(stop))

    recall = tmp_path / "recall.log"
    _headless(
        h,
        recall,
        tmp_path,
        "What codeword did I ask you to remember? Reply with the codeword only. Use no tools.",
        resume=sid,
        extra=extra,
        options=options,
    )
    assert usage.READERS[reader].session_id(recall) == sid  # still the worker's id
    assert codeword in recall.read_text(), recall.read_text()[-2000:]


@pytest.mark.e2e("opencode")
def test_opencode_continues_the_workers_session_in_place(tmp_path, monkeypatch):
    # `--standalone`: how a worker under a tool policy runs (permission_rules.py).
    _continues_in_place("opencode", "opencode-json", tmp_path, monkeypatch, extra=("--standalone",))


@pytest.mark.e2e("amp")
def test_amp_continues_the_workers_session_in_place(tmp_path, monkeypatch):
    """Amp's sign-in is under the real HOME (~/.local/share/amp), which
    `_continues_in_place` sets; the thread itself lives on Amp's server."""
    _continues_in_place("amp", "amp-stream-json", tmp_path, monkeypatch)


@pytest.fixture
def agy_trust_restored():
    """Leave agy's folder-trust list as the test found it. Answering agy's trust
    question records the throwaway tmp folder under `trustedWorkspaces` in
    `~/.gemini/antigravity-cli/settings.json` of the real HOME; that one file is
    snapshotted (or its absence noted) and put back in teardown. A setting agy
    itself changed in that file meanwhile is lost with it."""
    path = Path(pwd.getpwuid(os.getuid()).pw_dir) / ".gemini" / "antigravity-cli" / "settings.json"
    before = path.read_bytes() if path.exists() else None
    yield
    if before is None:
        path.unlink(missing_ok=True)
    else:
        path.write_bytes(before)


@pytest.mark.e2e("agy")
def test_agy_continues_the_workers_session_in_place(tmp_path, monkeypatch, agy_trust_restored):
    """agy's sign-in is in the OS keychain and ~/.gemini: the real HOME, which
    `_continues_in_place` sets. Its trust answer is undone by `agy_trust_restored`."""
    _continues_in_place("antigravity", "antigravity-stream-json", tmp_path, monkeypatch)
