"""`support.interactive_cli.drive`: the pty driver the takeover e2e tests use."""

import sys
import time

import pytest
from support.interactive_cli import NeedsSetup, drive

ECHO = "import sys\nfor line in sys.stdin:\n    print('got ' + line.strip(), flush=True)\n"
# Redraws a spinner forever: the terminal never goes quiet. Exits on the second line it reads.
SPINNER = (
    "import sys, threading, time\n"
    "def spin():\n"
    "    while True:\n"
    "        print('.', end='', flush=True)\n"
    "        time.sleep(0.05)\n"
    "threading.Thread(target=spin, daemon=True).start()\n"
    "sys.stdin.readline()\n"
    "sys.stdin.readline()\n"
    "print('bye', flush=True)\n"
)


def test_drive_types_each_turn_and_returns_what_the_terminal_printed(tmp_path):
    out = drive(
        [sys.executable, "-c", ECHO],
        cwd=tmp_path,
        env={"PATH": ""},
        turns=["one", "two"],
        quit_keys="\x04",
        settle_s=0.4,
        timeout_s=30,
    )
    assert "got one" in out and "got two" in out


def test_drive_ends_a_turn_at_its_cap_when_the_screen_never_goes_quiet(tmp_path):
    began = time.monotonic()
    out = drive(
        [sys.executable, "-c", SPINNER],
        cwd=tmp_path,
        env={"PATH": ""},
        turns=["go"],
        quit_keys="q\n",
        settle_s=0.2,
        turn_cap_s=1.0,
        timeout_s=60,
    )
    assert "bye" in out  # the quit keys were sent
    assert time.monotonic() - began < 20  # not after the whole timeout_s


@pytest.mark.parametrize(
    "screen",
    [
        pytest.param("Do you trust the files in this folder? (y/n)", id="trust-this-folder"),
        pytest.param("You are not signed in. Please sign in to continue.", id="sign-in"),
    ],
)
def test_drive_fails_with_the_first_run_prompt_the_cli_showed(tmp_path, screen):
    child = f"import time\nprint({screen!r}, flush=True)\ntime.sleep(30)\n"
    with pytest.raises(NeedsSetup) as err:
        drive(
            [sys.executable, "-c", child],
            cwd=tmp_path,
            env={"PATH": ""},
            turns=["hi"],
            settle_s=0.4,
            timeout_s=30,
        )
    assert screen in str(err.value)


def test_drive_answers_a_trust_question_with_the_given_keys(tmp_path):
    child = (
        "import sys\n"
        "print('Do you trust the contents of this project?', flush=True)\n"
        "sys.stdin.readline()\n"
        "print('READY', flush=True)\n"
        "for line in sys.stdin:\n"
        "    print('got ' + line.strip(), flush=True)\n"
    )
    out = drive(
        [sys.executable, "-c", child],
        cwd=tmp_path,
        env={"PATH": ""},
        turns=["hi"],
        quit_keys="\x04",
        trust_keys="\r",
        settle_s=0.4,
        timeout_s=30,
    )
    assert "READY" in out and "got hi" in out
