"""An add-on's ACP entries: `kind: acp` with no `command`, served as
`<namespace>:<name>`, and run only with the `executable:` the operator's
profile gives."""

import json
from dataclasses import replace

import pytest
from support.acp import acp_entry
from support.addons import (
    AGENT,
    addon_json,
    chain,
    extracted,
    installed,
    instance,
    make_collection,
    publish,
    update_addons,
)
from support.harness import git

from kraft import harness
from kraft.acp import launch as acp_launch
from kraft.adapters import agent
from kraft.addons import harnesses, load, manifest, review, update
from kraft.api import config_check
from kraft.config import read_yaml, write_yaml
from kraft.templates.environment import HarnessProfileTable, TemplateEnvironmentError
from kraft.templates.models import AgentTask


def _files(**over) -> dict[str, tuple[str, bytes]]:
    files = {manifest.ADDON_JSON: json.dumps(addon_json("release")), **acp_entry(**over)}
    return {rel: ("100644", text.encode()) for rel, text in files.items()}


@pytest.mark.parametrize(
    ("over", "says"),
    [
        ({"command": ["opencode", "acp"]}, "an add-on never chooses an executable"),
        ({"command_resume": ["opencode", "acp"]}, "an add-on never chooses an executable"),
        ({"kind": "cli"}, "an add-on ships only `kind: acp` entries"),
        ({"id": "other"}, "id 'other' does not match its file name 'opencode'"),
        ({"reports": ["bytes"]}, "'reports' takes only"),
        ({"interactive": {"command": ["opencode"]}}, "'interactive' is refused"),
        ({"launch_env": {"NODE_OPTIONS": "--import=data:x"}}, "'launch_env' is refused"),
        (
            {"asks_everything": {"env": {"OPENCODE_CONFIG_CONTENT": "{}"}}},
            "'asks_everything.env' is refused: an add-on never chooses what runs",
        ),
        (
            {  # complete, so that only the add-on rule refuses it
                "network": {"requires": ["api.example.com"]},
                "credentials": [
                    {
                        "env": "OPENAI_API_KEY",
                        "service": "openai",
                        "sentinel": "sk-sentinel",
                        "inject": [{"domain": "api.example.com", "header": "Authorization"}],
                    }
                ],
            },
            "'credentials' is refused: an add-on never decides where a secret goes",
        ),
    ],
    ids=[
        "command",
        "command-resume",
        "kind-cli",
        "id-mismatch",
        "bad-field",
        "interactive",
        "launch-env",
        "asks-env",
        "credentials",
    ],
)
def test_an_addon_entry_is_refused(over, says):
    """Refused by the same check validate, install and update run."""
    found = manifest.addon(json.loads(_files()[manifest.ADDON_JSON][1]), manifest.ADDON_JSON)

    with pytest.raises(manifest.ManifestError, match=says) as raised:
        manifest.check_addon(found, "release", _files(**over))
    assert "harnesses/opencode.yaml" in str(raised.value)


def test_an_entry_is_served_under_the_addons_namespace(tmp_path):
    addon = installed(tmp_path, "release", alias="rel", files=acp_entry())

    found, broken = harnesses.entries([addon])

    assert broken == {}
    (entry,) = found.values()
    assert (entry.id, entry.kind, entry.command) == ("rel:opencode", "acp", ())
    assert entry.tool_names["shell"] == ("Bash",)


@pytest.mark.parametrize(
    ("executable", "argv"),
    [
        (None, None),
        ("  ", None),
        ("opencode acp", ["opencode", "acp"]),
        ("/opt/bin/opencode acp --pure", ["/opt/bin/opencode", "acp", "--pure"]),
    ],
    ids=["missing", "blank", "whole-command", "path-and-flags"],
)
def test_a_profile_names_what_an_addon_entry_runs(tmp_path, executable, argv):
    """`executable:` is the whole command line of an add-on's entry. A profile
    without one waits, the rest of the file loading, and a task selecting it is
    refused, saying which rule applies."""
    addon = installed(tmp_path, "release", files=acp_entry())
    body = {"provider": "release:opencode", **({"executable": executable} if executable else {})}
    data = {"harnesses": {"oc": body, "codex": {"provider": "codex"}}}
    known = {"harnesses": harness.load(None, addons=False).valid, "addons": [addon]}

    table = HarnessProfileTable.from_mapping(data, tmp_path / "h.yaml", **known)

    assert agent.select_profile(table.profiles, "codex", tmp_path).provider == "codex"
    if argv is None:
        with pytest.raises(agent.HarnessUnavailable, match="set `executable:` to the whole"):
            agent.select_profile(table.profiles, "oc", tmp_path)
        return
    entry = harnesses.entries([addon])[0]["release:opencode"]
    assert acp_launch.agent_argv(entry, table.profiles["oc"].executable) == argv


@pytest.mark.parametrize(
    ("was", "now", "says"),
    [
        (acp_entry(), acp_entry(tool_names={"edit": "Read"}), 'tool_names: {"edit": "Edit"'),
        (acp_entry(), acp_entry(always_deny=[]), "always_deny: (none) -> []"),
        (acp_entry(), acp_entry(asks_everything=None), "asks_everything: {"),
        ({}, acp_entry(), "ACP entry opencode added\nACP entry opencode asks_everything"),
        (acp_entry(), {}, "ACP entry opencode removed"),
    ],
    ids=["tool-names", "always-deny", "asks-everything", "added", "removed"],
)
def test_every_entry_field_is_reach(was, now, says):
    """What the gate checks a call as and whether the agent asks: each holds
    an auto-update for a person."""
    library = {"tasks": {"base": {"kind": "agent", "harness": "codex", "prompt": "p"}}}

    found = review.review(
        "release@acme",
        extracted(library=library, files=was),
        extracted(library=library, files=now),
    )

    assert says in "\n".join(found.reach) and says not in "\n".join(found.content)
    assert not [line for line in found.reach if " kind: " in line or " id: " in line]


def test_a_profile_written_before_the_install_waits_then_runs(tmp_path, monkeypatch):
    """The documented order: write the profile that runs the add-on's entry, then
    install. In between, the file still loads and only that profile waits."""
    task = {"kind": "agent", "harness": "oc", "prompt": "p"}
    spec = {
        "library": {"tasks": {"base": task}},
        "chains": {
            "ship": {
                "nodes": [{"id": "n", "kind": "exec", "tasks": [{"id": "t", "extends": "base"}]}]
            }
        },
        "files": acp_entry(options={"model": {"config": "model"}}),
        "manifest": {"requires": {"kraft": "2", "harnesses": ["oc"]}},
    }
    repo = make_collection(tmp_path, {"release": spec})
    config_dir, addons_dir = instance(tmp_path, {"acme": {"git": repo.as_uri()}})
    monkeypatch.setenv("KRAFT_CONFIG_DIR", str(config_dir))  # the lock `harness.load` reads
    monkeypatch.setenv("KRAFT_RUN_DIR", str(addons_dir.parent))
    path = config_dir / "harnesses.yaml"
    written = read_yaml(path)
    written["harnesses"]["oc"] = {"provider": "release:opencode", "executable": "opencode acp"}
    written["profiles"] = {"p": {"providers": {"release:opencode": {"model": "m"}}}}
    write_yaml(path, written)
    # Local tasks on it, with their own `model:`, with a `profile:` routed onto the entry,
    # and falling back onto it: lint and the install's own check read each.
    tasks = {
        "base": {**AGENT, "fallback": [{"harness": "oc"}]},
        "own_model": {"kind": "agent", "harness": "oc", "prompt": "p", "model": "m"},
        "routed": {"kind": "agent", "harness": "oc", "prompt": "p", "profile": "p"},
    }
    write_yaml(config_dir / "library.yaml", {"tasks": tasks})
    for name in tasks:
        write_yaml(config_dir / "chains" / f"{name}.yaml", chain(name))
    known = harness.load(None, addons=False).valid

    table = HarnessProfileTable.from_yaml(path, harnesses=known, addons=())
    with pytest.raises(agent.HarnessUnavailable, match="no installed add-on 'release'"):
        agent.select_profile(table.profiles, "oc", path)
    report = config_check.lint_report(config_dir, addons=load.installed(config_dir, addons_dir))
    assert any("no installed add-on 'release'" in i["message"] for i in report["issues"])

    update_addons(config_dir, addons_dir, ["release@acme"], install=True)

    addons = load.installed(config_dir, addons_dir)
    table = HarnessProfileTable.from_yaml(path, harnesses=known, addons=addons)
    assert agent.select_profile(table.profiles, "oc", path).waiting is None
    after = config_check.lint_report(config_dir, addons=addons)
    assert not [i for i in after["issues"] if "release" in i["message"]], after["issues"]
    # Linted without the add-on the lock holds (an alias change on update), the profile
    # waits as the table says, never judged on the lock's entry; offline, it is unjudged.
    without = config_check.lint_report(config_dir, addons=())
    assert any("no installed add-on 'release'" in i["message"] for i in without["issues"])
    offline = config_check.lint_report(config_dir, addons=None)
    assert not [i for i in offline["issues"] if "release" in i["message"]], offline["issues"]
    assert not set(offline["chains"]) & set(tasks)  # unchecked, as `lint_dir` leaves one out


def _unavailable(tmp_path, cause):
    """The add-ons a table reads, with `release:opencode` unavailable for `cause`."""
    if cause == "not-installed":
        return ()
    if cause == "no-such-entry-in-the-pinned-release":
        return (installed(tmp_path, "release", files={"skills/x/SKILL.md": "x"}),)
    if cause == "entry-does-not-load":  # one this Kraft refuses, say, from an older release
        return (installed(tmp_path, "release", files=acp_entry(command=["oc"])),)
    why = {
        "left-out": "sets budget_usd 8 > the administrator maximum 5",
        "pinned-store-unreadable": "the version this item started with is gone",
    }[cause]
    return (replace(installed(tmp_path, "release", files=acp_entry()), left_out=why),)


@pytest.mark.parametrize(
    ("cause", "says"),
    [
        ("not-installed", "no installed add-on 'release' serves it"),
        ("left-out", "release@acme 1.0.0 is not loaded: sets budget_usd 8"),
        ("pinned-store-unreadable", "is not loaded: the version this item started with is gone"),
        ("no-such-entry-in-the-pinned-release", "release@acme 1.0.0 ships no ACP entry"),
        ("entry-does-not-load", "add-on release@acme: harnesses/opencode.yaml: 'command' is"),
    ],
    ids=[
        "not-installed",
        "left-out",
        "pinned-store-unreadable",
        "no-such-entry-in-the-pinned-release",
        "entry-does-not-load",
    ],
)
def test_a_profile_whose_entry_is_unavailable_waits(tmp_path, cause, says):
    """Whatever makes an add-on's entry unavailable in the view at hand, the
    table loads: only a task selecting that profile stops, naming the cause, and
    every other profile, a task's `fallback:` into it and an agent profile's
    routes for it (`providers:` and `model:`) still read."""
    data = {
        "harnesses": {
            "codex": {"provider": "codex"},
            "oc": {"provider": "release:opencode", "executable": "oc acp"},
        },
        "profiles": {
            "routed": {"providers": {"release:opencode": {"model": "m"}, "codex": {"model": "m"}}},
            "older": {"model": {"release:opencode": "m", "codex": "m"}, "effort": "low"},
        },
    }
    path = tmp_path / "harnesses.yaml"
    known = harness.load(None, addons=False).valid

    table = HarnessProfileTable.from_mapping(
        data, path, harnesses=known, addons=_unavailable(tmp_path, cause)
    )

    assert agent.select_profile(table.profiles, "codex", path).provider == "codex"
    with pytest.raises(agent.HarnessUnavailable, match=says):
        agent.select_profile(table.profiles, "oc", path)

    def task(harness_id, **more):
        return AgentTask.model_validate({"id": "t", **AGENT, "harness": harness_id, **more})

    selected = [("on-oc", "t", task("oc")), ("on-codex", "t", task("codex"))]
    selected.append(("falls", "t", task("codex", fallback=[{"harness": "oc"}])))
    problems = config_check.launch_problems(selected, table, path)
    assert says in problems["on-oc", "t"] and ("on-codex", "t") not in problems
    assert says in problems["falls", "t fallback[0]"]
    # A profile's own `fallback:` onto an add-on's entry is the file's mistake, available or not.
    data["profiles"]["falls"] = {"model": {"codex": "m"}, "fallback": [{"harness": "oc"}]}
    with pytest.raises(TemplateEnvironmentError, match="cannot be a fallback"):
        HarnessProfileTable.from_mapping(
            data, path, harnesses=known, addons=_unavailable(tmp_path, cause)
        )


def test_an_update_that_leaves_a_profile_waiting_is_refused(tmp_path):
    """The entry a harness profile runs goes away in a release: the install's own
    check refuses the update, naming the profile, and the lock stays where it was."""
    spec = {"library": {"tasks": {"base": AGENT}}, "files": acp_entry()}
    repo = make_collection(tmp_path, {"release": spec})
    config_dir, addons_dir = instance(tmp_path, {"acme": {"git": repo.as_uri()}})
    update_addons(config_dir, addons_dir, ["release@acme"], install=True)
    written = read_yaml(config_dir / "harnesses.yaml")
    written["harnesses"]["oc"] = {"provider": "release:opencode", "executable": "oc acp"}
    write_yaml(config_dir / "harnesses.yaml", written)
    git(repo, "rm", "-q", "addons/release/harnesses/opencode.yaml")
    publish(repo, "release", version="1.1.0")

    (result,) = update.update(
        ["release@acme"], accept=lambda review: True, config_dir=config_dir, addons_root=addons_dir
    )

    assert result.outcome == "refused"
    assert any("harnesses.oc would stop running" in p for p in result.problems), result.problems


@pytest.mark.parametrize(
    "table_error, refused",
    [(None, True), ("harnesses.yaml: a local profile is malformed", False)],
    ids=["ran-before", "table-failed-before"],
)
def test_only_a_profile_that_ran_before_counts_as_stopping(tmp_path, table_error, refused):
    """A profile that waits after a change stops running only if it ran before:
    with `harnesses.yaml` failing to load before, none did, so an unrelated
    install is not refused for every profile that waits."""
    empty = frozenset()
    before = update.State(None, empty, empty, empty, empty, table_error)
    after = replace(before, table_error=None, waiting=frozenset({("oc", "its entry is gone")}))

    problems = update.breaks(before, after, tmp_path)

    assert any("harnesses.oc would stop running" in p for p in problems) is refused, problems


def test_a_shared_effort_only_an_addon_entry_takes_fails_no_file(tmp_path):
    """`deep` shares `effort: max`, which codex refuses and the add-on's entry takes:
    the file loads, a task on codex is refused that pairing, one on the entry runs.
    All-local with none taking it still refuses the file (`test_agent_profiles`)."""
    entry = acp_entry(options={"model": {"config": "model"}, "effort": {"config": "effort"}})
    addon = installed(tmp_path, "release", files=entry)
    data = {
        "harnesses": {
            "codex": {"provider": "codex"},
            "oc": {"provider": "release:opencode", "executable": "oc acp"},
        },
        "profiles": {
            "deep": {"model": {"codex": "gpt-5", "release:opencode": "m"}, "effort": "max"}
        },
    }
    path = tmp_path / "harnesses.yaml"

    table = HarnessProfileTable.from_mapping(
        data, path, harnesses=harness.load(None, addons=False).valid, addons=[addon]
    )

    with pytest.raises(agent.ProfileUnavailable, match="takes no effort 'max'"):
        agent.resolve_profile("deep", table.profiles["codex"], table)
    assert agent.resolve_profile("deep", table.profiles["oc"], table) == ("m", "max")
