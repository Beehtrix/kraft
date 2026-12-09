"""The entries an operator copies into config/harnesses/ (spec §13 part 4)."""

import json
import re
from pathlib import Path

import pytest

from kraft import harness
from kraft.acp import launch, tools
from kraft.yamlload import safe_load

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"
DOCS = FIXTURES.parent / "docsite" / "content" / "5.reference" / "05.harnesses"


def load(name: str) -> harness.Harness:
    path = FIXTURES / f"{name}.yaml"
    return harness.Harness.from_mapping(safe_load(path.read_text()), where=str(path), path=path)


def test_the_claude_entry_asks_in_manual_mode_and_always_denies_monitor():
    h = load("claude-acp")
    entry = h.acp
    assert (h.kind, h.command) == ("acp", ("claude-agent-acp",))
    asks = entry.asks_everything
    assert (asks.mode, asks.env, asks.config) == ("default", {}, {})  # the bridge's "Manual"
    assert entry.always_deny == ("Monitor",)
    assert entry.reports == frozenset({"tokens", "cost"})
    assert entry.options == {"model": "model", "effort": "effort"}
    # measured by the probe (plan task 5): the tools the bridge runs unasked in Manual mode
    assert entry.settles_itself == ("Read", "Bash", "ToolSearch")


def test_the_opencode_entry_asks_through_its_config_env():
    h = load("opencode-acp")
    env = h.acp.asks_everything.env
    assert json.loads(env["OPENCODE_CONFIG_CONTENT"]) == {"permission": {"*": "ask"}}
    assert (h.command, h.tool_names["shell"], h.tool_names["write"]) == (
        ("opencode", "acp"),
        ("Bash",),
        ("Write",),
    )


@pytest.mark.parametrize(
    ("limits", "refused"),
    [
        ({}, False),
        ({"deny_tools": ["Bash"]}, True),
        ({"allowed_tools": ["Read", "Write", "Edit", "Bash"]}, True),
    ],
    ids=["no-limit", "deny-list", "allowlist"],
)
def test_the_pi_entry_never_asks_so_any_tool_policy_refuses(limits, refused):
    h = load("pi-acp")
    assert (h.kind, h.command, h.acp.asks_everything, h.acp.reports) == (
        "acp",
        ("pi-acp",),
        None,
        frozenset(),
    )
    # measured by the probe: pi-acp's `model` and `thought_level` config options take them
    assert h.acp.options == {"model": "model", "effort": "thought_level"}
    # measured: pi-acp names no tool, only a kind; write and edit share `edit`, and grep, find,
    # ls (and any extension's tool) are `other`, which names no Kraft tool
    assert h.tool_names["edit"] == ("Write", "Edit")
    assert "other" not in h.tool_names
    got = launch.tool_limit_refusal(
        h, **{"allowed_tools": None, "deny_tools": (), "permission_mode": None, **limits}
    )
    assert (got is not None) is refused
    if refused:
        assert "declares no `asks_everything`" in got


@pytest.mark.parametrize(
    "limits",
    [{}, {"deny_tools": ["Bash"]}, {"allowed_tools": ["Read", "Write", "Edit", "Bash"]}],
    ids=["no-limit", "deny-list", "allowlist"],
)
def test_the_goose_entry_names_each_call_from_its_title_so_a_tool_policy_launches(limits):
    h = load("goose-acp")
    assert (h.kind, h.command) == ("acp", ("goose", "acp"))
    # measured: `mode: approve` asks before each call; a call is `other`, and the title names it,
    # on a sub-agent's ask too, which carries no `_meta`
    assert h.acp.asks_everything.config == {"mode": "approve"}
    shell = {"kind": "other", "title": "shell · echo kraft-sub > sub-out.txt"}
    assert tools.resolve(shell, h.tool_names, h.acp.tool_name) == tools.Tool("shell", ("Bash",))
    # measured: a call with no arguments is titled with the bare name; `delegate` maps to nothing
    for title, names in (("tree", ("Glob",)), ("delegate", ())):
        call = {"kind": "other", "title": title}
        assert tools.resolve(call, h.tool_names, h.acp.tool_name) == tools.Tool(title, names)
    # measured: a running cost; the prompt's `usage` is the last request's context, not the spend
    assert h.acp.reports == frozenset({"cost"})
    assert h.acp.options == {"model": "model", "effort": "thinking_effort"}
    # measured: with no goose config, `session/new` fails without the provider and the model
    assert {"GOOSE_PROVIDER", "GOOSE_MODEL"} <= set(h.launch_env)
    got = launch.tool_limit_refusal(
        h, **{"allowed_tools": None, "deny_tools": (), "permission_mode": None, **limits}
    )
    assert got is None


@pytest.mark.parametrize(
    ("limits", "refused"),
    [
        ({}, False),
        ({"deny_tools": ["Bash"]}, True),
        ({"allowed_tools": ["Read", "Write", "Edit", "Bash"]}, True),
    ],
    ids=["no-limit", "deny-list", "allowlist"],
)
def test_the_cline_entry_cannot_hold_a_sub_agent_so_any_tool_policy_refuses(limits, refused):
    h = load("cline-acp")
    assert (h.kind, h.command) == ("acp", ("cline", "--acp"))
    # measured: Cline asks for its own calls, but a sub-agent's run unasked, and `ux_verifier` is
    # `other`, so a deny list couldn't hold either: no `asks_everything`
    assert h.acp.asks_everything is None
    # measured: no `usage_update` and no prompt `usage`; and no effort option, only `model`
    assert (h.acp.reports, h.acp.options) == (frozenset(), {"model": "model"})
    assert h.launch_env == {"CLINE_PROVIDER": "anthropic"}  # the key comes by env_passthrough
    # measured: calls carry only a kind; Cline's sub-agent tool `spawn_agent` is `think`
    assert (h.tool_names["think"], h.tool_names["edit"]) == (("Agent",), ("Write", "Edit"))
    # measured: no `name`, but the title starts with Cline's own tool name and ": "
    run = {"kind": "execute", "title": "run_commands: echo kraft-probe"}
    assert tools.resolve(run, h.tool_names, h.acp.tool_name) == tools.Tool(
        "run_commands", ("Bash",)
    )
    assert "other" not in h.tool_names
    got = launch.tool_limit_refusal(
        h, **{"allowed_tools": None, "deny_tools": (), "permission_mode": None, **limits}
    )
    assert (got is not None) is refused
    if refused:
        assert "declares no `asks_everything`" in got


@pytest.mark.parametrize(
    ("limits", "reason"),
    [
        ({"allowed_tools": ["Write", "Bash"]}, "runs Read without asking"),
        ({"permission_mode": "auto"}, "permission_mode"),
        ({"allowed_tools": ["Read", "Write", "Bash"]}, "runs ToolSearch without asking"),
        ({"deny_tools": ["Bash"]}, "runs Bash without asking"),
        ({"allowed_tools": ["Read", "Write", "Bash", "ToolSearch"]}, None),
        ({"deny_tools": ["Write"]}, None),
        ({"deny_tools": ["Monitor"]}, None),
        ({}, None),
    ],
    ids=[
        "allowlist-omits-a-settled-tool",
        "permission-mode",
        "allowlist-omits-toolsearch",
        "deny-bash",
        "allowlist-keeps-them",
        "deny-list",
        "deny-monitor",
        "no-limit",
    ],
)
def test_the_claude_entry_refuses_a_limit_that_denies_a_tool_the_bridge_settles(limits, reason):
    got = launch.tool_limit_refusal(
        load("claude-acp"),
        **{"allowed_tools": None, "deny_tools": (), "permission_mode": None, **limits},
    )
    assert (got is None) if reason is None else (reason in got)


@pytest.mark.parametrize("name", ["claude-acp", "opencode-acp"])
def test_the_docs_show_each_example_entry_exactly_as_the_file_has_it(name):
    page = (DOCS / "8.claude-over-acp.md").read_text()
    shown = rf"```yaml \[config/harnesses/{name}\.yaml\]\n(.*?)```"
    blocks = re.findall(shown, page, re.S)
    assert blocks, f"{name} is not shown on the page"
    assert safe_load(blocks[0]) == safe_load((FIXTURES / f"{name}.yaml").read_text())


def test_no_other_page_shows_a_second_copy_of_an_example_entry():
    content = DOCS.parents[1]  # docsite/content
    shown = re.compile(r"```yaml \[config/harnesses/(claude|opencode)-acp\.yaml\]")
    pages = [p for p in content.rglob("*.md") if shown.search(p.read_text())]
    assert [p.name for p in pages] == ["8.claude-over-acp.md"]
