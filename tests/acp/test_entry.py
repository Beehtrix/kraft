import pytest
from support.harness import write

from kraft import harness
from kraft.acp import launch

ACP = {
    "id": "fake-acp",
    "kind": "acp",
    "command": ["fake-acp-agent"],
    "reports": ["tokens", "cost"],
    "tool_names": {"read": "Read", "shell": "Bash"},
    "always_deny": ["Monitor"],
    "settles_itself": ["Read"],
    "asks_everything": {"env": {"X_ASK": "1"}},
    "options": {"model": {"config": "model"}, "effort": {"config": "effort"}},
}


def test_an_acp_entry_loads_with_the_capabilities_kraft_reads():
    h = harness.Harness.from_mapping(ACP, where="t")
    assert (h.kind, h.command) == ("acp", ("fake-acp-agent",))
    assert h.acp.reports == frozenset({"tokens", "cost"})
    assert h.acp.always_deny == ("Monitor",)
    assert h.acp.settles_itself == ("Read",)
    assert h.acp.options == {"model": "model", "effort": "effort"}
    assert h.acp.asks_everything.env == {"X_ASK": "1"}
    assert h.tool_names == {"read": ("Read",), "shell": ("Bash",)}
    usage = h.capabilities["usage"]
    assert (usage.source, usage.reader) == ("envelope", "acp")
    assert h.capabilities["context"].channel == "system_prompt"
    assert {"prompt", "resume", "model", "effort", "structured_log"} <= set(h.capabilities)
    assert not h.supports("deny_tools") and not h.supports("permission_mode")
    assert h.supports("model") and h.value_ok("model", "anything")


def test_an_acp_entry_declares_only_what_the_agent_cannot_tell():
    minimal = {"id": "m", "kind": "acp", "command": ["agent", "acp"]}
    h = harness.Harness.from_mapping(minimal, where="t")
    assert h.command == ("agent", "acp")
    assert (h.acp.reports, h.acp.options, h.acp.asks_everything, h.acp.settles_itself) == (
        frozenset(),
        {},
        None,
        (),
    )
    assert not h.supports("model") and not h.supports("effort")


def test_an_acp_entry_takes_an_interactive_block_for_takeover():
    """Takeover resumes the ACP session id in the agent's own CLI (`kraft item takeover`)."""
    block = {
        "command": ["claude"],
        "resume": {"cli": ["--resume", "{value}"]},
        "session_file": "~/.claude/projects/*/{value}.jsonl",
    }
    h = harness.Harness.from_mapping({**ACP, "interactive": block}, where="t")
    assert h.interactive.command == ("claude",)
    assert harness.build_interactive_argv(h, session_id="U", resume="X") == [
        "claude",
        "--resume",
        "X",
    ]


@pytest.mark.parametrize(
    "source",
    [{"meta": "goose.toolCall.toolName"}, {"title_before": ": "}, None],
    ids=["meta", "title-before", "absent"],
)
def test_an_acp_entry_takes_one_tool_name_source(source, tmp_path):
    raw = ACP if source is None else {**ACP, "tool_name": source}
    h = harness.Harness.from_mapping(raw, where="t")
    assert h.acp.tool_name == source
    spec = launch.spec_for(
        h,
        agent_argv=["a"],
        cwd=tmp_path,
        prompt="p",
        context="c",
        result_path=tmp_path / "r.json",
    )
    assert spec.tool_name == source


def test_a_command_given_as_one_string_is_one_word_not_split():
    # `command` is a list of argv words. A bare string is one word (`Prefix` wraps it, as it does
    # for kind: cli), so `"agent acp"` would try to run a program named `agent acp`: the docs say
    # to write a list, and this pins the behaviour they warn about.
    h = harness.Harness.from_mapping({"id": "m", "kind": "acp", "command": "agent acp"}, where="t")
    assert h.command == ("agent acp",)


@pytest.mark.parametrize(
    ("patch", "expect"),
    [
        ({"reports": ["tokens", "dollars"]}, "reports"),
        ({"reports": "tokens"}, "reports"),
        ({"asks_everything": {"env": {"A": "1"}, "mode": "default"}}, "exactly one"),
        ({"asks_everything": {}}, "exactly one"),
        ({"always_deny": "Monitor"}, "always_deny"),
        ({"settles_itself": "Read"}, "settles_itself"),
        ({"options": {"color": {"config": "c"}}}, "options"),
        ({"options": {"model": {}}}, "options"),
        ({"capabilities": {"prompt": {"cli": ["{value}"]}}}, "capabilities"),
        ({"command_resume": ["x"]}, "command_resume"),
        ({"permission_hook": "codex"}, "permission_hook"),
        ({"permission_rules": "opencode"}, "permission_rules"),
        (
            {"interactive": {"command": ["claude"], "resume": {"via": "command_resume"}}},
            "command_resume",
        ),
        ({"command": []}, "command"),
        ({"tool_name": {"meta": "a", "title_before": ": "}}, "tool_name"),
        ({"tool_name": {}}, "tool_name"),
        ({"tool_name": {"meta": ""}}, "tool_name"),
        ({"tool_name": {"title_before": ""}}, "tool_name"),
        ({"tool_name": {"meta": 3}}, "tool_name"),
        ({"tool_name": {"path": "x"}}, "tool_name"),
        ({"tool_name": "meta"}, "tool_name"),
    ],
    ids=[
        "unknown-report",
        "reports-not-a-list",
        "asks-two-ways",
        "asks-nothing",
        "always-deny-not-a-list",
        "settles-itself-not-a-list",
        "unknown-option",
        "option-without-config",
        "capabilities-given",
        "command-resume",
        "permission-hook",
        "permission-rules",
        "interactive-via-without-its-prefix",
        "no-command",
        "tool-name-two-sources",
        "tool-name-no-source",
        "tool-name-empty-meta",
        "tool-name-empty-separator",
        "tool-name-meta-not-a-string",
        "tool-name-unknown-source",
        "tool-name-not-a-mapping",
    ],
)
def test_a_malformed_acp_entry_is_refused_naming_the_key(patch, expect):
    with pytest.raises(harness.HarnessError, match=expect):
        harness.Harness.from_mapping({**ACP, **patch}, where="t")


def test_a_cli_harness_ignores_the_acp_only_keys_in_any_shape(tmp_path):
    """They were unknown keys to a cli file before ACP, which a harness file ignores: one that
    carries them in some other shape still loads after an upgrade."""
    bundled = (harness.BUNDLED / "codex.yaml").read_text()
    stray = (
        "options: [a]\nreports: tokens\nasks_everything: 1\nalways_deny: x\nsettles_itself: {}\n"
        "tool_name: 1\n"
    )
    write(tmp_path, "harnesses/codex.yaml", bundled + stray)
    loaded = harness.load(tmp_path / "harnesses")
    assert "codex" in loaded.valid and "codex" not in loaded.invalid
