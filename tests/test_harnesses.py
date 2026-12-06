import json

import pytest
from support.harness import write

from kraft import harness, policy
from kraft.templates import environment as template_environment


def test_bundled_harnesses_all_load():
    hs = harness.load(None)
    assert hs.invalid == {}
    assert sorted(hs.valid) == "amp antigravity claude codex cursor gemini opencode".split()


def test_only_cursor_is_refused_under_a_network_policy():
    """Spec §4: cursor-agent reportedly ignores HTTP(S)_PROXY, so it declares
    `proxy_aware: false` and a `network:` launch refuses it by name rather
    than fail closed mysteriously. Flipping it needs an e2e("cursor") proving
    the CLI honours the proxy, not an edit to the YAML alone."""
    hs = harness.load(None).valid
    assert [name for name, h in hs.items() if not h.proxy_aware] == ["cursor"]


def test_the_shipped_harnesses_declare_how_their_keys_are_proxy_managed():
    """Spec §6's declarations, each sentinel shaped like the real key a CLI
    may check the form of; amp, opencode, cursor and antigravity are unverified, so none."""
    declared = {
        name: [
            (c.env, c.sentinel, *((r.domain, r.header, r.format) for r in c.inject))
            for c in h.credentials
        ]
        for name, h in harness.load(None).valid.items()
    }
    anthropic, openai = "api.anthropic.com", "api.openai.com"
    assert declared == {
        "claude": [
            (
                "ANTHROPIC_API_KEY",
                "sk-ant-api03-kraft-proxy-managed",
                (anthropic, "x-api-key", None),
            ),
            (
                "CLAUDE_CODE_OAUTH_TOKEN",
                "sk-ant-oat01-kraft-proxy-managed",
                (anthropic, "authorization", "Bearer %s"),
            ),
        ],
        "codex": [
            ("CODEX_API_KEY", "sk-kraft-proxy-managed", (openai, "authorization", "Bearer %s"))
        ],
        "gemini": [
            (
                "GEMINI_API_KEY",
                "AIzaKraftProxyManaged000000000000000000",
                ("generativelanguage.googleapis.com", "x-goog-api-key", None),
            )
        ],
        "amp": [],
        "opencode": [],
        "cursor": [],
        "antigravity": [],
    }


def test_a_repository_names_a_credential_and_its_harness_says_how():
    """Ruling E2: `- env: NAME` takes the harness's declaration, anything it
    sets itself winning; one this harness does not declare still keeps its
    value out, a sentinel in its place and nothing injecting it."""
    claude = harness.load(None).valid["claude"]
    wanted = (
        policy.SandboxCredential(env="ANTHROPIC_API_KEY", sentinel="mine"),
        policy.SandboxCredential(env="OPENAI_API_KEY"),
    )

    managed = claude.managed_credentials(wanted)

    assert managed[0] == claude.credentials[0].model_copy(update={"sentinel": "mine"})
    assert (managed[1].sentinel, managed[1].inject) == (policy.DEFAULT_SENTINEL, ())
    assert claude.managed_credentials(None) == ()


def test_a_credential_with_inject_rules_takes_its_harness_sentinel():
    """A repository's own credential, saying where it goes, stands as
    written but for a sentinel it does not name: its harness's declared one
    for that env name, else `DEFAULT_SENTINEL`."""
    claude = harness.load(None).valid["claude"]
    [declared] = [c for c in claude.credentials if c.env == "CLAUDE_CODE_OAUTH_TOKEN"]
    registry = [{"domain": "registry.example.com", "header": "authorization"}]
    own = policy.SandboxCredential(env="CLAUDE_CODE_OAUTH_TOKEN", inject=registry)
    other = policy.SandboxCredential(env="REG_TOKEN", inject=registry)

    managed = claude.managed_credentials((own, other))

    assert managed == (
        own.model_copy(update={"sentinel": declared.sentinel}),
        other.model_copy(update={"sentinel": policy.DEFAULT_SENTINEL}),
    )


def test_claude_declares_the_leaked_claude_isms():
    """Spec leaks 1 and 2: Monitor and the permission tool are claude's facts,
    not the chain's, so they must live in claude.yaml as `always:`."""
    claude = harness.load(None).valid["claude"]
    assert claude.capabilities["deny_tools"].always == ("Monitor",)
    assert claude.capabilities["approval_channel"].always == "mcp__kraft__permission_request"


def test_codex_holds_tool_lists_in_its_hook_and_gemini_has_no_resume():
    hs = harness.load(None).valid
    assert hs["codex"].permission_hook == "codex"
    assert hs["codex"].capabilities["deny_tools"].via == "permission_hook"
    assert hs["codex"].tool_names["apply_patch"] == ("Write", "Edit")
    assert not hs["gemini"].supports("resume")
    assert not hs["gemini"].supports("effort")


def test_context_channel_is_explicit_per_harness():
    hs = harness.load(None).valid
    assert hs["claude"].capabilities["context"].channel == "system_prompt"
    assert hs["codex"].capabilities["context"].channel == "system_prompt"
    # Gemini has no out-of-band channel at all -- the spec's one honest
    # admission of a weaker mechanism, and it must be visible, not inferred.
    assert hs["gemini"].capabilities["context"].channel == "prompt"


def test_values_are_fullmatch_patterns():
    hs = harness.load(None).valid
    claude, codex = hs["claude"], hs["codex"]
    assert claude.value_ok("effort", "low")
    assert not claude.value_ok("effort", "lower")  # fullmatch, not search
    # codex's model list is a real pattern, so it carries the fullmatch case.
    assert codex.value_ok("model", "gpt-5-codex")
    assert not codex.value_ok("model", "sonnet")
    # A capability with no `values:` accepts anything.
    assert claude.value_ok("prompt", "anything at all")


def test_claude_constrains_effort_but_not_model():
    """A model id is an open set Anthropic owns -- aliases, full names and the
    provider-prefixed ids Bedrock and Vertex use. `values:` on `model` is a
    hard gate (load_registry raises, api/startup.py does not catch), so a
    narrow list stops an existing install booting after an upgrade. effort is
    a genuinely closed vocabulary and keeps its list.
    """
    claude = harness.load(None).valid["claude"]
    for model in ("fable", "opus", "opusplan", "claude-opus-5", "sonnet[1m]"):
        assert claude.value_ok("model", model), model
    assert claude.value_ok("model", "us.anthropic.claude-sonnet-4-5-v1:0")
    assert claude.value_ok("effort", "max")
    assert not claude.value_ok("effort", "minimal")  # codex's value, not claude's


def test_codex_effort_values_include_xhigh():
    """Kraft-c1qfa: codex-cli 0.155.0 passes `-c model_reasoning_effort=` straight
    to the model API uninterpreted -- probed 2026-09-22, an invalid value's own
    error names the real vocabulary as 'none', 'minimal', 'low', 'medium',
    'high', 'xhigh', 'max'. codex.yaml's `values:` list (a closed vocabulary
    Kraft ships, not codex's own) had fallen behind that and rejected a legit
    xhigh binding at load with a RegistryError."""
    codex = harness.load(None).valid["codex"]
    assert codex.value_ok("effort", "xhigh")
    assert codex.value_ok("effort", "minimal")  # unaffected by the widening
    assert not codex.value_ok("effort", "bogus")


_MINIMAL = """
id: {id}
kind: cli
command: [{id}]
capabilities:
  context: {{ channel: prompt }}
  usage:   {{ source: result_file }}
  prompt:  {{ cli: ["-p", "{{value}}"] }}
"""


def test_minimal_harness_is_valid(tmp_path):
    write(tmp_path, "harnesses/mini.yaml", _MINIMAL.format(id="mini"))
    hs = harness.load(tmp_path / "harnesses")
    assert hs.invalid == {}
    assert "mini" in hs.valid


#: A valid capability set whose prompt is not a bare positional, so a
#: capability may follow it.
_HOOK_CAPS = (
    "  context: { channel: prompt }\n  usage: { source: result_file }\n"
    "  prompt: { cli: ['-p', '{value}'] }\n"
)


@pytest.mark.parametrize(
    "body,expect",
    [
        ("id: x\nkind: wat\ncommand: [x]\ncapabilities: {}\n", "unknown kind"),
        (
            "id: x\nkind: cli\ncommand: [x]\ncapabilities:\n"
            "  context: { channel: prompt }\n  usage: { source: result_file }\n",
            "missing required capability 'prompt'",
        ),
        (
            "id: x\nkind: cli\ncommand: []\ncapabilities:\n  prompt: { cli: ['-p'] }\n",
            "'command' must be a non-empty",
        ),
        (
            "id: x\nkind: cli\ncommand: [x]\ncapabilities:\n"
            "  context: { channel: prompt }\n  usage: { source: result_file }\n"
            "  prompt: { cli: ['-p', '{value}'] }\n  telepathy: { cli: ['-t'] }\n",
            "unknown capability 'telepathy'",
        ),
        (
            "id: x\nkind: cli\ncommand: [x]\ncapabilities:\n"
            "  context: { channel: prompt }\n  usage: { source: result_file }\n"
            "  effort: { cli: ['-e', '{toml}'] }\n  prompt: { cli: ['-p', '{value}'] }\n",
            "placeholder {toml}",
        ),
        (
            "id: x\nkind: cli\ncommand: [x]\ncapabilities:\n"
            "  context: { channel: prompt }\n  usage: { source: result_file }\n"
            "  effort: { cli: ['-e', '{value}'], values: [low], always: high }\n"
            "  prompt: { cli: ['-p', '{value}'] }\n",
            "'always' value 'high' is not accepted",
        ),
        (
            "id: x\nkind: cli\ncommand: [x]\ncapabilities:\n"
            "  context: { channel: prompt }\n"
            "  usage: { source: envelope, reader: claude-stream-json }\n"
            "  prompt: { cli: ['-p', '{value}'] }\n",
            "'structured_log' must be declared",
        ),
        (
            "id: x\nkind: cli\ncommand: [x]\ncapabilities:\n"
            "  context: { channel: prompt }\n  usage: { source: result_file }\n"
            "  prompt: { cli: ['{value}'] }\n  model: { cli: ['-m', '{value}'] }\n",
            "must be the last declared capability",
        ),
        (
            "id: x\nkind: cli\ncommand: [x]\ncapabilities:\n"
            "  context: { channel: system_prompt }\n  usage: { source: result_file }\n"
            "  prompt: { cli: ['-p', '{value}'] }\n",
            "channel 'system_prompt' needs a 'cli' binding",
        ),
        (
            "id: x\nkind: cli\ncommand: [x]\ncapabilities:\n"
            "  context: { channel: prompt }\n  usage: { source: result_file }\n"
            "  resume: { via: command_resume }\n  prompt: { cli: ['-p', '{value}'] }\n",
            "which this harness does not define",
        ),
        (
            "id: x\nkind: cli\ncommand: [x]\ncapabilities:\n"
            + _HOOK_CAPS
            + "  deny_tools: { via: permission_hook }\n",
            "bound via 'permission_hook', which this harness does not define",
        ),
        (
            "id: x\nkind: cli\ncommand: [x]\npermission_hook: nosuch\ncapabilities:\n" + _HOOK_CAPS,
            "unknown permission_hook 'nosuch'",
        ),
        (
            "id: x\nkind: cli\ncommand: [x]\npermission_hook: cursor\ncapabilities:\n"
            + _HOOK_CAPS
            + "  model: { via: permission_hook }\n",
            "'model' cannot be bound via 'permission_hook'",
        ),
        (
            "id: x\nkind: cli\ncommand: [x]\npermission_hook: cursor\ncapabilities:\n"
            + _HOOK_CAPS
            + "  deny_tools: { via: permission_hook, cli: ['--deny', '{csv}'] }\n",
            "must not also carry a 'cli' binding",
        ),
        (
            "id: x\nkind: cli\ncommand: [x]\ncapabilities:\n"
            + _HOOK_CAPS
            + "  deny_tools: { via: permission_rules }\n",
            "bound via 'permission_rules', which this harness does not define",
        ),
        (
            "id: x\nkind: cli\ncommand: [x]\npermission_rules: nosuch\ncapabilities:\n"
            + _HOOK_CAPS,
            "unknown permission_rules 'nosuch'",
        ),
        (
            "id: x\nkind: cli\ncommand: [x]\nnetwork: { requires: ['https://x.io'] }\n"
            "capabilities:\n" + _HOOK_CAPS,
            "'https://x.io' is not a network-policy@1 host",
        ),
        (
            "id: x\nkind: cli\ncommand: [x]\nnetwork: { require: [x.io] }\ncapabilities:\n"
            + _HOOK_CAPS,
            "'network' takes only 'requires', a list of network-policy@1 hosts",
        ),
        (
            "id: x\nkind: cli\ncommand: [x]\ncredentials: [{env: K, inject: x.io}]\n"
            "capabilities:\n" + _HOOK_CAPS,
            "'credentials' must be a list of {env, service, sentinel, inject:",
        ),
        (
            "id: x\nkind: cli\ncommand: [x]\nnetwork: { requires: [x.io] }\n"
            "credentials: [{env: K, service: s, inject: [{domain: x.io, header: k}]}]\n"
            "capabilities:\n" + _HOOK_CAPS,
            "credential 'K' needs a 'service', a 'sentinel' and where to 'inject' it",
        ),
        (
            "id: x\nkind: cli\ncommand: [x]\nnetwork: { requires: [x.io] }\n"
            "credentials: [{env: K, service: s, sentinel: v,"
            " inject: [{domain: y.io, header: k}]}]\n"
            "capabilities:\n" + _HOOK_CAPS,
            "credential 'K' goes to 'y.io', which is not one of its 'network.requires'",
        ),
        *(
            (
                "id: x\nkind: cli\ncommand: [x]\nnetwork: { requires: [x.io] }\n"
                "credentials: [{env: K, service: s, sentinel: v,"
                f" inject: [{{domain: x.io, header: k}}], {field}}}]\n"
                "capabilities:\n" + _HOOK_CAPS,
                "credential 'K' cannot set 'phase' or 'source'",
            )
            for field in ("phase: [runtime]", "source: OTHER_KEY")
        ),
        (
            "id: x\nkind: cli\ncommand: [x]\nmin_version: '2.0'\ncapabilities:\n" + _HOOK_CAPS,
            "min_version '2.0' is not N.N.N",
        ),
    ],
)
def test_malformed_harness_is_quarantined_with_its_reason(tmp_path, body, expect):
    write(tmp_path, "harnesses/x.yaml", body)
    hs = harness.load(tmp_path / "harnesses")
    assert "x" not in hs.valid
    assert expect in hs.invalid["x"]


def test_cursor_maps_its_shell_to_bash_and_enforces_tool_lists_via_its_hook():
    """Kraft-4in7z. Cursor has no per-launch tool flags: its preToolUse hook
    holds deny_tools and allowed_tools, so neither reaches argv, and its
    `Shell` is checked against policy as `Bash`."""
    cursor = harness.load(None).valid["cursor"]
    assert cursor.tool_names["Shell"] == ("Bash",)
    assert cursor.tool_names["Write"] == ("Write", "Edit")  # Cursor's Write also edits
    assert cursor.unhooked_tools == ("WebFetch", "WebSearch")
    assert cursor.permission_hook == "cursor"
    assert cursor.supports("deny_tools") and cursor.supports("allowed_tools")
    argv = harness.build_argv(
        cursor,
        prompt="p",
        context="c",
        options={"deny_tools": ("Bash",), "allowed_tools": ("Read",)},
    )
    assert "Bash" not in argv and "Read" not in argv


def test_opencode_enforces_tool_lists_through_its_own_config():
    """Kraft-4in7z.4: no hook, so its tool lists are rendered into the
    launch's opencode config, and never reach argv as flags."""
    opencode = harness.load(None).valid["opencode"]
    assert opencode.permission_rules == "opencode"
    assert opencode.tool_names["bash"] == ("Bash",)
    assert opencode.tool_names["execute"] == ("Bash",)  # code mode, the probe's evasion
    assert opencode.supports("deny_tools") and opencode.supports("allowed_tools")
    argv = harness.build_argv(
        opencode, prompt="p", context="c", options={"deny_tools": ("Bash",)}, extra=("--x",)
    )
    assert "Bash" not in argv
    assert argv[:3] == ["opencode", "run", "--x"]  # before `--` and the prompt


#: Harnesses whose CLI already reports its shell tool as `Bash` (codex,
#: probed 2026-09-23) need no mapping; every other hooked one must map it.
NATIVE_BASH = {"codex"}


def test_every_hooked_harness_resolves_its_shell_tool_to_bash():
    hooked = [h for h in harness.load(None).valid.values() if h.permission_hook]
    assert hooked
    for h in hooked:
        if h.id not in NATIVE_BASH:
            assert ("Bash",) in h.tool_names.values(), h.id


_CAPS = "  context: { channel: prompt }\n  usage: { source: result_file }\n"


@pytest.mark.parametrize(
    "body,expect",
    [
        ("- just\n- a list\n", "x.yaml: expected a top-level mapping"),
        ("id: 7\nkind: cli\ncommand: [x]\n", "missing a string 'id'"),
        ("id: x\nkind: [cli]\ncommand: [x]\n", "unknown kind ['cli']"),
        ("id: x\nkind: cli\ncommand: {a: b}\n", "'command' must be a string or a list"),
        (
            "id: x\nkind: cli\ncommand: [x]\ncommand_resume: [1]\n",
            "'command_resume' must be a string or a list",
        ),
        ("id: x\nkind: cli\ncommand: [x]\ncapabilities: [prompt]\n", "non-empty mapping"),
        (
            "id: x\nkind: cli\ncommand: [x]\ncapabilities:\n" + _CAPS + "  prompt: [-p]\n",
            "capability 'prompt' must be a mapping",
        ),
        (
            "id: x\nkind: cli\ncommand: [x]\ncapabilities:\n" + _CAPS + "  prompt: { cli: -p }\n",
            "capability 'prompt' 'cli' must be a list of strings",
        ),
        (
            "id: x\nkind: cli\ncommand: [x]\ncapabilities:\n"
            + _CAPS
            + "  prompt: { cli: ['-p', '{value}'] }\n"
            + "  effort: { cli: ['-e', '{value}'], values: [1] }\n",
            "capability 'effort' 'values' must be a list of strings",
        ),
        (
            "id: x\nkind: cli\ncommand: [x]\ncapabilities:\n"
            + _CAPS
            + "  effort: { cli: ['-e', '{value}'], always: 3 }\n"
            + "  prompt: { cli: ['-p', '{value}'] }\n",
            "capability 'effort' 'always' must be a string or a list of strings",
        ),
        (
            "id: x\nkind: cli\ncommand: [x]\ncapabilities:\n"
            "  context: { channel: prompt }\n  prompt: { cli: ['-p', '{value}'] }\n"
            "  structured_log: { cli: ['--json'] }\n  usage: { source: envelope, reader: acp }\n",
            "names reader 'acp', which only a kind: acp harness can use",
        ),
    ],
)
def test_a_misshapen_harness_is_refused_in_prose_naming_the_key(tmp_path, body, expect):
    """Kraft-5d510.2: the shape is `HarnessInput`'s, but the reason an operator
    reads is still the one the hand-rolled parser gave, never pydantic's
    "Input should be a valid list"."""
    write(tmp_path, "harnesses/x.yaml", body)
    assert expect in harness.load(tmp_path / "harnesses").invalid["x"]


def test_a_harness_is_built_from_its_input_model():
    """The pattern `HarnessProfileInput`/`HarnessProfile` use: the model holds
    the shape, `from_input` the relationships between capabilities."""
    parsed = harness.HarnessInput.model_validate(
        {
            "id": "mini",
            "kind": "cli",
            "command": "mini",
            "capabilities": {
                "context": {"channel": "prompt"},
                "usage": {"source": "result_file"},
                "prompt": {"cli": ["-p", "{value}"]},
            },
        }
    )
    h = harness.Harness.from_input(parsed, where="test")
    assert (h.id, h.command, list(h.capabilities)) == (
        "mini",
        ("mini",),
        ["context", "usage", "prompt"],
    )
    with pytest.raises(harness.HarnessError, match="test: missing required capability 'prompt'"):
        harness.Harness.from_input(
            parsed.model_copy(
                update={
                    "capabilities": {k: v for k, v in parsed.capabilities.items() if k != "prompt"}
                }
            ),
            where="test",
        )


def test_config_dir_files_are_written_as_json_and_must_stay_in_the_dir():
    """Kraft-bosip. A `config_dir` file is a mapping Kraft writes as JSON into
    a directory it owns, so a name that climbs out of it is refused at load."""
    base = {
        "id": "mini",
        "kind": "cli",
        "command": "mini",
        "capabilities": {
            "context": {"channel": "prompt"},
            "usage": {"source": "result_file"},
            "prompt": {"cli": ["{value}"]},
        },
    }
    h = harness.Harness.from_mapping(
        {**base, "config_dir": {"env": "MINI_DIR", "files": {"c.json": {"a": False}}}},
        where="test",
    )
    assert h.config_env == "MINI_DIR"
    assert json.loads(h.config_files["c.json"]) == {"a": False}
    assert harness.Harness.from_mapping(base, where="test").config_env is None
    for bad in ("../c.json", "sub/c.json", ".."):
        with pytest.raises(harness.HarnessError, match="is not a plain name"):
            harness.Harness.from_mapping(
                {**base, "config_dir": {"env": "MINI_DIR", "files": {bad: {}}}}, where="test"
            )
    with pytest.raises(harness.HarnessError, match="needs an 'env'"):
        harness.Harness.from_mapping({**base, "config_dir": {"files": {}}}, where="test")
    with pytest.raises(harness.HarnessError, match="'config_dir' needs an 'env' string"):
        harness.Harness.from_mapping(
            {**base, "config_dir": {"env": "X", "files": {"c.json": "text"}}}, where="test"
        )


def test_one_bad_file_does_not_take_the_others_down(tmp_path):
    """The `load_templates` precedent: quarantine by name, keep serving."""
    write(tmp_path, "harnesses/good.yaml", _MINIMAL.format(id="good"))
    write(tmp_path, "harnesses/bad.yaml", "id: bad\nkind: nope\ncommand: [b]\ncapabilities: {}\n")
    hs = harness.load(tmp_path / "harnesses")
    assert "good" in hs.valid
    assert "bad" in hs.invalid
    # The bundled ones are still there too.
    assert {"amp", "claude", "codex", "gemini"} <= set(hs.valid)


def test_overlay_wins_and_takes_ownership(tmp_path):
    write(tmp_path, "harnesses/claude.yaml", _MINIMAL.format(id="claude"))
    hs = harness.load(tmp_path / "harnesses")
    # The operator's file replaces the shipped one entirely -- it does not
    # merge -- so the shipped `always: [Monitor]` is gone.
    assert not hs.valid["claude"].supports("deny_tools")
    assert hs.valid["claude"].capabilities["context"].channel == "prompt"


def test_id_must_match_file_name(tmp_path):
    write(tmp_path, "harnesses/wrong.yaml", _MINIMAL.format(id="right"))
    hs = harness.load(tmp_path / "harnesses")
    assert "does not match its file name" in hs.invalid["wrong"]


def _argv(hid, **kw):
    kw.setdefault("prompt", "do the thing")
    kw.setdefault("context", "CTX")
    return harness.build_argv(harness.load(None).valid[hid], **kw)


def test_claude_argv_matches_todays_invocation():
    argv = _argv("claude", options={"model": "sonnet", "effort": "medium"})
    assert argv[:2] == ["claude", "-p"]
    assert argv[2] == "do the thing"
    assert "--append-system-prompt" in argv
    assert argv[argv.index("--append-system-prompt") + 1] == "CTX"
    assert argv[argv.index("--model") + 1] == "sonnet"
    assert argv[argv.index("--effort") + 1] == "medium"
    # `always:` reaches argv with no binding asking -- spec leaks 1 and 2.
    assert argv[argv.index("--disallowed-tools") + 1] == "Monitor"
    assert argv[argv.index("--permission-mode") + 1] == "auto"
    assert argv[argv.index("--permission-prompt-tool") + 1] == "mcp__kraft__permission_request"


def test_codex_argv_puts_the_bare_prompt_last():
    argv = _argv("codex", options={"effort": "high"})
    assert argv[:2] == ["codex", "exec"]
    assert argv[-1] == "do the thing"
    assert "-c" in argv
    assert "developer_instructions=CTX" in argv
    assert "model_reasoning_effort=high" in argv
    # `always: workspace-write`, unasked, as `--approve-for-me`'s three keys.
    for key in ("sandbox_mode=workspace-write", "approval_policy=on-request"):
        assert key in argv
    assert "approvals_reviewer=auto_review" in argv


def test_gemini_folds_context_into_the_prompt():
    """channel: prompt -- the weaker channel, and the whole contract must
    still arrive. `prompt` is declared last in gemini.yaml (not a
    bare-positional, so no ordering requirement forces it earlier), so this
    checks content rather than position. `--skip-trust` on every launch:
    every worktree is a folder gemini has never trusted (Kraft-6vvf3)."""
    argv = _argv("gemini")
    assert argv[:2] == ["gemini", "--skip-trust"]
    assert argv[argv.index("-p") + 1] == "CTX\n\ndo the thing"
    assert "--append-system-prompt" not in argv


def test_cursor_argv_runs_auto_review_and_ends_options_before_the_prompt():
    """Kraft-bosip. The argv below is what cursor-agent 2026.09.18-9a7762b ran,
    logged in. `--auto-review` (Cursor's classifier) on every launch, unasked:
    without a mode print mode applies no edits. `force` is the override. `--`
    ahead of the prompt, which carries the context: a dash-led prompt is
    otherwise an unknown option."""
    argv = _argv("cursor", prompt="-x", options={"model": "gpt-5"}, resume="chat-1")
    assert argv[:3] == ["agent", "-p", "--trust"]
    assert "--auto-review" in argv
    assert "--force" not in argv
    assert argv[argv.index("--model") + 1] == "gpt-5"
    assert argv[argv.index("--resume") + 1] == "chat-1"
    assert argv[-2:] == ["--", "CTX\n\n-x"]
    forced = _argv("cursor", options={"permission_mode": "force"})
    assert "--force" in forced
    assert "--auto-review" not in forced
    cursor = harness.load(None).valid["cursor"]
    assert not cursor.value_ok("permission_mode", "auto")
    assert cursor.value_ok("model", "claude-opus-4-8[effort=high]")
    for absent in ("effort", "restrict_tools", "rate_limit_signal"):
        assert not cursor.supports(absent), absent


def test_monitor_does_not_appear_for_a_harness_without_deny_tools():
    """The spec's clearest leak: `Monitor` was appended unconditionally in
    `agent.py:388`, so it would have reached every harness."""
    assert "Monitor" not in _argv("codex")
    assert "Monitor" not in _argv("gemini")


def test_deny_tools_unions_always_with_the_bindings_own():
    argv = _argv("claude", options={"deny_tools": ("WebFetch", "Monitor")})
    # Deduplicated, `always` first, one comma-joined value.
    assert argv[argv.index("--disallowed-tools") + 1] == "Monitor,WebFetch"


def test_resume_uses_command_resume_as_the_whole_prefix():
    argv = _argv("codex", resume="abc-123")
    assert argv[:4] == ["codex", "exec", "resume", "abc-123"]
    assert argv[-1] == "do the thing"


def test_resume_as_a_flag_when_that_is_how_the_harness_spells_it():
    argv = _argv("claude", resume="abc-123")
    assert argv[0] == "claude"
    assert argv[argv.index("--resume") + 1] == "abc-123"


def test_resume_is_ignored_by_a_harness_that_cannot_do_it():
    """Gemini's --resume takes an index, not an id, so it declares no resume
    capability. Escalation falls back to a fresh thread (spec: the gaps
    fail-at-load cannot reach); argv must simply not carry a foreign id."""
    argv = _argv("gemini", resume="abc-123")
    assert "abc-123" not in argv
    assert "--resume" not in argv


def test_command_override_replaces_the_executable_slot():
    argv = _argv("codex", command="/opt/fixtures/codex", resume="x1")
    assert argv[:4] == ["/opt/fixtures/codex", "exec", "resume", "x1"]


def test_a_multiword_override_is_shlex_split():
    """tests/support/harness.py builds `command` as "<python> <script>" and
    agent.py shlex.splits it today. Breaking that breaks every dispatch test."""
    argv = _argv("codex", command="/usr/bin/python3 /t/fake_agent.py")
    assert argv[:3] == ["/usr/bin/python3", "/t/fake_agent.py", "exec"]


def test_an_option_a_harness_does_not_support_is_never_emitted():
    """Defence in depth. Task 3 rejects such a binding at load; if one ever
    reaches here it must not become a malformed command line -- the latent
    bug at agent.py:473."""
    argv = _argv("gemini", options={"deny_tools": ("Write",)})
    assert "Write" not in argv
    assert "--disallowed-tools" not in argv


# ── HarnessProfile: a configured instance, validated against its provider's
# own declared capability surface (provider-declares-harness-capabilities,
# harness-profile-has-safe-instance-configuration,
# agent-task-selects-capability-compatible-runtime-options) ──


def test_harness_profile_selects_only_provider_declared_options():
    claude = harness.load(None).valid["claude"]
    parsed = template_environment.HarnessProfileInput(
        provider="claude", executable="claude", defaults={"effort": "low"}
    )
    profile = template_environment.HarnessProfile.from_input("claude", parsed, harness=claude)
    assert profile.defaults == {"effort": "low"}
    assert profile.provider == "claude"


def test_harness_profile_rejects_an_option_the_provider_does_not_declare():
    """A profile selects only from what `provider-declares-harness-
    capabilities` -- it does not invent its own runtime option."""
    claude = harness.load(None).valid["claude"]
    parsed = template_environment.HarnessProfileInput(provider="claude", defaults={"network": "on"})
    with pytest.raises(template_environment.TemplateEnvironmentError, match="network"):
        template_environment.HarnessProfile.from_input("bad", parsed, harness=claude)


def test_harness_profile_rejects_a_value_the_provider_rejects():
    claude = harness.load(None).valid["claude"]
    parsed = template_environment.HarnessProfileInput(
        provider="claude", defaults={"effort": "minimal"}
    )
    with pytest.raises(template_environment.TemplateEnvironmentError, match="effort"):
        template_environment.HarnessProfile.from_input("bad", parsed, harness=claude)


def test_harness_profile_reports_unavailable_when_disabled():
    """`unavailable-selected-harness-needs-human` needs to know this fact;
    it does not itself decide what happens next -- that is Phase 6's."""
    claude = harness.load(None).valid["claude"]
    parsed = template_environment.HarnessProfileInput(provider="claude", enabled=False)
    profile = template_environment.HarnessProfile.from_input("claude", parsed, harness=claude)
    assert profile.is_available() is False


def test_harness_profile_provider_must_be_the_harness_it_configures():
    """A profile is one configured instance of a provider, and the provider id
    IS the `Harness.id` -- there is no second registry a mapping could point
    at (`provider-profile-and-agent-task-are-distinct`)."""
    claude = harness.load(None).valid["claude"]
    parsed = template_environment.HarnessProfileInput(provider="codex")
    with pytest.raises(template_environment.TemplateEnvironmentError, match="codex"):
        template_environment.HarnessProfile.from_input("mismatched", parsed, harness=claude)


def test_harness_profile_id_must_be_nameable_by_a_task():
    """`AgentTask.harness` is an `Identifier`; a profile id that pattern rejects
    could be defined and never referenced."""
    claude = harness.load(None).valid["claude"]
    parsed = template_environment.HarnessProfileInput(provider="claude")
    with pytest.raises(template_environment.TemplateEnvironmentError, match="Claude-Review"):
        template_environment.HarnessProfile.from_input("Claude-Review", parsed, harness=claude)


def test_codex_reads_usage_and_rate_limits_off_its_json_log():
    """Kraft-w3kot: codex.yaml used to say `usage: result_file`, so a codex
    run recorded no tokens, no session id and no rate-limit signal."""
    codex = harness.load(None).valid["codex"]
    assert codex.capabilities["usage"].source == "envelope"
    assert codex.capabilities["usage"].reader == "codex-json"
    assert codex.capabilities["rate_limit_signal"].reader == "codex-json"


def test_amp_argv_folds_context_into_the_execute_prompt():
    """Kraft-gvrke: Amp has no system-prompt flag and picks its own model, so
    context rides in `-x` and effort is `-m` (The Dial); no model flag at all."""
    argv = _argv("amp", options={"effort": "high"})
    assert argv[:2] == ["amp", "--no-archive-after-execute"]
    assert argv[argv.index("-x") + 1] == "CTX\n\ndo the thing"
    assert "--stream-json" in argv
    assert argv[argv.index("-m") + 1] == "high"
    amp = harness.load(None).valid["amp"]
    assert not amp.supports("model")
    assert amp.value_ok("effort", "ultra")
    assert not amp.value_ok("effort", "xhigh")


def test_amp_resumes_a_thread_with_threads_continue():
    """`-x` archives a thread unless told not to, and an archived thread
    refuses `threads continue`: both command lines keep it open."""
    argv = _argv("amp", resume="T-abc")
    assert argv[:5] == ["amp", "threads", "continue", "T-abc", "--no-archive-after-execute"]
    assert argv[argv.index("-x") + 1] == "CTX\n\ndo the thing"


def test_amp_reads_usage_with_its_own_reader_and_claims_no_rate_limit_signal():
    amp = harness.load(None).valid["amp"]
    assert amp.capabilities["usage"].reader == "amp-stream-json"
    assert not amp.supports("rate_limit_signal")


def test_opencode_argv_every_flag_from_run_help():
    """Kraft-nv1f1: every flag is in `opencode run --help` of 2.0.15. Context
    has no flag, so it is folded into the prompt; `--auto` is on every launch,
    or `run` rejects every permission ask; the prompt goes after `--`. 2.x
    refuses `--log-level ERROR` and has no `--variant`, so effort is absent."""
    argv = _argv("opencode", options={"model": "opencode/big-pickle"}, resume="ses_1")
    assert argv[:2] == ["opencode", "run"]
    assert argv[-2:] == ["--", "CTX\n\ndo the thing"]
    assert argv[argv.index("--format") + 1] == "json"
    assert argv[argv.index("-m") + 1] == "opencode/big-pickle"
    assert argv[argv.index("--log-level") + 1] == "error"
    assert "--variant" not in argv
    assert argv[argv.index("--session") + 1] == "ses_1"
    assert "--auto" in argv
    opencode = harness.load(None).valid["opencode"]
    assert opencode.capabilities["usage"].reader == "opencode-json"
    assert opencode.capabilities["rate_limit_signal"].reader == "opencode-json"
    assert not opencode.value_ok("permission_mode", "default")
    assert not opencode.supports("effort")


@pytest.mark.parametrize(
    "caps, mode, ok",
    [
        ({"permission_mode": {"cli": ["-m", "{value}"], "values": ["a", "b"]}}, "b", True),
        ({"permission_mode": {"cli": ["-m", "{value}"], "values": ["a", "b"]}}, "c", False),
        ({}, "a", False),
    ],
    ids=["accepted", "not-a-value", "no-permission-mode"],
)
def test_container_permission_mode_must_be_a_mode_the_harness_accepts(caps, mode, ok):
    data = {
        "id": "mini",
        "kind": "cli",
        "command": "mini",
        "capabilities": {
            "context": {"channel": "prompt"},
            "usage": {"source": "result_file"},
            **caps,
            "prompt": {"cli": ["{value}"]},
        },
        "container_permission_mode": mode,
    }
    if ok:
        assert harness.Harness.from_mapping(data, where="t").container_permission_mode == mode
    else:
        with pytest.raises(harness.HarnessError, match="container_permission_mode"):
            harness.Harness.from_mapping(data, where="t")
