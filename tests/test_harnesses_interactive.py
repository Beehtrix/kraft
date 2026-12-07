"""`interactive:` in a harness file: how a person runs the CLI themselves
(`kraft item takeover`), and the argv built from it."""

import glob
import json
import os
import subprocess
import uuid
from pathlib import Path

import pytest

from kraft import harness

#: The bundled harnesses and the example ACP entries.
_WITH_EXAMPLES = Path(__file__).resolve().parents[1] / "fixtures"
_FORK = ["claude", "--resume", "X", "--fork-session", "--session-id", "U"]


@pytest.mark.parametrize(
    ("name", "resume", "expected"),
    [
        pytest.param("claude", "X", _FORK, id="forks"),
        pytest.param("claude", None, ["claude", "--session-id", "U"], id="fresh"),
        # The bridge's ACP session id is Claude Code's own: the same fork, of the ACP id.
        pytest.param("claude-acp", "X", _FORK, id="acp-forks"),
        # pi-acp's ACP session id is Pi's own: `pi --fork` copies it under Kraft's id.
        pytest.param("pi-acp", "X", ["pi", "--fork", "X", "--session-id", "U"], id="pi-acp-forks"),
        pytest.param("pi-acp", None, ["pi", "--session-id", "U"], id="pi-acp-fresh"),
        # OpenCode's interactive command has no fork: the person continues the session itself.
        pytest.param("opencode-acp", "X", ["opencode", "--session", "X"], id="opencode-acp"),
        # goose's ACP session id is its own; its `--fork` names the copy itself, so it continues.
        pytest.param(
            "goose-acp",
            "X",
            ["goose", "session", "--resume", "--session-id", "X"],
            id="goose-acp",
        ),
        # Cline's ACP session id is its own, and its CLI has no fork: `--id` continues it.
        pytest.param("cline-acp", "X", ["cline", "--id", "X"], id="cline-acp"),
        pytest.param("cursor", "X", ["agent", "--resume", "X"], id="cursor-continues-the-chat"),
        pytest.param("cursor", None, ["agent"], id="cursor-fresh"),
    ],
)
def test_interactive_argv_for_claude(name, resume, expected):
    h = harness.load(_WITH_EXAMPLES).valid[name]
    argv = harness.build_interactive_argv(h, session_id="U", resume=resume)
    assert argv == expected
    assert not {"-p", "--permission-prompt-tool", "--append-system-prompt"} & set(argv)


@pytest.mark.parametrize(
    ("resume", "expected"),
    [
        pytest.param("X", ["codex", "fork", "X"], id="forks"),
        pytest.param(None, ["codex"], id="fresh"),
    ],
)
def test_interactive_argv_for_codex(resume, expected):
    h = harness.load(None).valid["codex"]
    argv = harness.build_interactive_argv(h, session_id="U", resume=resume)
    assert argv == expected  # no `exec`, no approval flag, no hook `-c`: the person is the policy
    assert (h.interactive.fork, h.interactive.lookup) == (True, "codex_rollout")


def test_interactive_argv_refuses_a_harness_without_the_block():
    h = harness.load(None).valid["gemini"]
    with pytest.raises(harness.HarnessError, match="gemini yet: its harness file declares no"):
        harness.build_interactive_argv(h, session_id="U", resume=None)


_MINI = {
    "id": "x",
    "kind": "cli",
    "command": ["x"],
    "capabilities": {
        "context": {"channel": "prompt"},
        "usage": {"source": "result_file"},
        "prompt": {"cli": ["-p", "{value}"]},
    },
}


@pytest.mark.parametrize(
    ("interactive", "expect"),
    [
        pytest.param(
            {"command": ["x"], "resume": {"via": "command_resume"}},
            "command_resume",
            id="via-needs-the-prefix",
        ),
        pytest.param({"command": []}, "interactive 'command'", id="needs-a-command"),
        pytest.param(
            {"command": ["x"], "session_id": {"cli": ["--id", "{csv}"]}},
            "placeholder {csv}",
            id="only-value-exists",
        ),
        pytest.param(
            {"command": ["x"], "resume": {}}, "needs a 'cli' binding", id="binding-is-required"
        ),
        pytest.param(
            {"command": ["x"], "fork": False, "lookup": "glob", "session_file": "~/s/{value}"},
            "'fork: false'",
            id="no-fork-takes-no-lookup",
        ),
        pytest.param(
            {"command": ["x"], "fork": False, "session_file": "~/s/{value}"},
            "'fork: false'",
            id="no-fork-takes-no-session-file",
        ),
        pytest.param(
            {"command": ["x"]}, "needs 'lookup' or 'session_file'", id="a-fork-needs-a-lookup"
        ),
        pytest.param(
            {"command": ["x"], "lookup": "nope"}, "lookup 'nope' is not one of", id="unknown-lookup"
        ),
        pytest.param(
            {"command": ["x"], "lookup": "glob"},
            "lookup 'glob' needs 'session_file'",
            id="glob-needs-its-pattern",
        ),
        pytest.param(
            {"command": ["x"], "fork": False, "config_dir": "private"},
            "interactive 'config_dir: private' needs the file's own 'config_dir'",
            id="private-config-needs-a-config-dir",
        ),
        pytest.param(
            {"command": ["x"], "fork": False, "config_dir": "shared"},
            "interactive 'config_dir' must be 'private'",
            id="config-dir-only-takes-private",
        ),
    ],
)
def test_a_malformed_interactive_block_is_refused(interactive, expect):
    with pytest.raises(harness.HarnessError, match=expect):
        harness.Harness.from_mapping({**_MINI, "interactive": interactive}, where="t")


def test_interactive_resume_via_command_resume_replaces_the_prefix():
    h = harness.Harness.from_mapping(
        {
            **_MINI,
            "interactive": {
                "command": ["x"],
                "command_resume": ["x", "resume", "{value}"],
                "resume": {"via": "command_resume"},
                "session_file": "~/s/{value}",
            },
        },
        where="t",
    )
    assert harness.build_interactive_argv(h, session_id="U", resume="X") == ["x", "resume", "X"]
    assert harness.build_interactive_argv(h, session_id="U", resume=None) == ["x"]


@pytest.mark.parametrize(
    ("interactive", "fork", "lookup"),
    [
        pytest.param(
            {"command": ["x"], "session_file": "~/s/{value}"}, True, "glob", id="shorthand"
        ),
        pytest.param(
            {"command": ["x"], "lookup": "glob", "session_file": "~/s/{value}"},
            True,
            "glob",
            id="explicit-glob",
        ),
        pytest.param({"command": ["x"], "fork": False}, False, None, id="continue-in-place"),
    ],
)
def test_interactive_fork_and_lookup_resolve(interactive, fork, lookup):
    h = harness.Harness.from_mapping({**_MINI, "interactive": interactive}, where="t")
    assert (h.interactive.fork, h.interactive.lookup) == (fork, lookup)


def test_a_private_config_dir_resolves_when_the_file_has_one():
    h = harness.Harness.from_mapping(
        {
            **_MINI,
            "config_dir": {"env": "X_CONFIG_DIR", "files": {}},
            "interactive": {"command": ["x"], "fork": False, "config_dir": "private"},
        },
        where="t",
    )
    assert h.interactive.private_config is True
    assert (
        harness.Harness.from_mapping(
            {**_MINI, "interactive": {"command": ["x"], "fork": False}}, where="t"
        ).interactive.private_config
        is False
    )


def test_the_shipped_cursor_block_continues_in_place_on_a_private_config():
    i = harness.load(None).valid["cursor"].interactive
    assert (i.fork, i.lookup, i.private_config) == (False, None, True)


def test_the_shipped_claude_block_still_forks_through_the_glob_lookup():
    i = harness.load(None).valid["claude"].interactive
    assert (i.fork, i.lookup) == (True, "glob")


@pytest.mark.parametrize(
    ("name", "binary"),
    [
        pytest.param("opencode", "opencode", id="opencode"),
        pytest.param("amp", "amp", id="amp"),
        pytest.param("antigravity", "agy", id="agy"),
    ],
)
def test_interactive_argv_for_agents_that_continue_in_place(name, binary):
    h = harness.load(None).valid[name]
    assert (h.interactive.fork, h.interactive.lookup, h.interactive.session_id) == (
        False,
        None,
        None,
    )
    argv = harness.build_interactive_argv(h, session_id="U", resume=None)
    assert argv == [binary]  # "U" (Kraft's token) is never passed: the agent keeps its own id
    headless = {
        "run",
        "-x",
        "-p",
        "--stream-json",
        "--output-format",
        "--auto",
        "--no-archive-after-execute",
        "--dangerously-skip-permissions",
    }
    assert not headless & set(argv)


@pytest.mark.e2e("claude")
def test_claude_forks_into_the_minted_session_id(tmp_path):
    """The contract `kraft item takeover` relies on, against the real CLI (claude
    2.1.328): `--resume X --fork-session --session-id U` makes a session `U`, written as
    the harness's `session_file` says, and leaves X's transcript as it was."""
    if not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("CLAUDE_CODE_OAUTH_TOKEN")):
        pytest.skip("export ANTHROPIC_API_KEY or CLAUDE_CODE_OAUTH_TOKEN (claude setup-token)")
    h = harness.load(None).valid["claude"]
    home = tmp_path / "home"
    work = tmp_path / "work"
    work.mkdir()
    env = {**os.environ, "HOME": str(home)}

    def claude(*argv: str) -> dict:
        done = subprocess.run(
            ["claude", *argv, "--output-format", "json", "--model", "haiku"],
            cwd=work,
            env=env,
            capture_output=True,
            text=True,
            timeout=300,
        )
        assert done.returncode == 0, done.stderr
        return json.loads(done.stdout)

    def written(session_id: str) -> list[Path]:
        pattern = h.interactive.session_file.replace("{value}", session_id)
        return [Path(p) for p in glob.glob(str(home / pattern.removeprefix("~/")))]

    first = claude("-p", "say hi")["session_id"]
    [original] = written(first)
    before = (original.stat().st_mtime_ns, original.read_bytes())
    minted = str(uuid.uuid4())
    argv = harness.build_interactive_argv(h, session_id=minted, resume=first)

    forked = claude(*argv[1:], "-p", "say bye")

    assert forked["session_id"] == minted
    assert len(written(minted)) == 1
    assert (original.stat().st_mtime_ns, original.read_bytes()) == before
