"""Every work item's launch hands `resolve_agent_task` the item's repository
id: one that passes None, or nothing, reads no repo library, so an item would
silently lose its own repository's skills and profiles at that site alone."""

import ast
from pathlib import Path

import pytest

import kraft

#: Sites that launch for no work item: doctor previews each chain on its own
#: pins, with no repository to scope to.
_NO_ITEM = {"doctor.py"}

#: Every site that launches for a work item, or previews one in a repository.
_SITES = [
    "executor/dispatch.py",
    "gate_review.py",
    "escalate.py",
    "review_reply.py",
    "api/routes/sessions.py",
    "api/routes/settings.py",
]


def _launches():
    source = Path(kraft.__file__).parent
    for file in sorted(source.rglob("*.py")):
        for node in ast.walk(ast.parse(file.read_text())):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "resolve_agent_task"
            ):
                yield file.relative_to(source).as_posix(), node


@pytest.mark.parametrize("site", _SITES)
def test_an_items_launch_passes_its_repository_id(site):
    calls = [node for file, node in _launches() if file == site]
    assert calls, f"{site} no longer launches; drop its row"
    for call in calls:
        (value,) = [k.value for k in call.keywords if k.arg == "repo_id"] or [None]
        assert value is not None, f"{site}:{call.lineno} passes no repo_id"
        assert not (isinstance(value, ast.Constant) and value.value is None), (
            f"{site}:{call.lineno} passes repo_id=None"
        )


def test_every_launch_site_is_listed():
    """A new launch site is a new row above, or one with no item."""
    assert {file for file, _ in _launches()} - _NO_ITEM == set(_SITES)


#: The sites that launch an item's agent: each runs the ACP entry the item pinned.
_ITEM_LAUNCHES = [
    "executor/dispatch.py",
    "gate_review.py",
    "escalate.py",
    "review_reply.py",
    # The permission route: it answers an ACP session's asks under its launch's policy.
    "api/routes/sessions.py",
]


@pytest.mark.parametrize("site", _ITEM_LAUNCHES)
def test_an_items_launch_runs_its_pinned_acp_entries(site):
    """An add-on update that lands mid-item never changes the `tool_names` its
    gate checks: the site builds its harnesses from the item's pins
    (`item_harnesses`), and both the resolve and the launch use them."""
    tree = ast.parse((Path(kraft.__file__).parent / site).read_text())
    built = [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        and isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Attribute)
        and node.value.func.attr == "item_harnesses"
    ]
    assert built, f"{site} no longer builds the item's harnesses with item_harnesses"
    for call in built:  # from the item's own pins, never none
        assert "addons" in ast.unparse(call.args[0]), f"{site}:{call.lineno}"
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in ("resolve_agent_task", "run_agent_task")
        ):
            given = [k.value for k in node.keywords if k.arg == "harnesses"]
            assert given and isinstance(given[0], ast.Name), (
                f"{site}:{node.lineno} {node.func.attr} reads the lock's harnesses"
            )


#: The sites that judge one work item against a harness profile table: each reads
#: the add-on versions the item pinned, as its launch will. `resolve_agent_task`
#: among them: its caller hands it the item's harnesses, with no default.
_ITEM_JUDGES = ["overrides.py", "gate_review.py", "executor/dispatch.py", "adapters/agent.py"]

#: Tables read on the instance view on purpose: doctor previews each chain on
#: that chain's own pins; policy checks the instance-wide escalation harness;
#: `adapters/profiles.py` holds the helper `harness_profile`.
_INSTANCE_TABLES = {"doctor.py", "policy.py", "adapters/profiles.py"}


def _table_calls():
    source = Path(kraft.__file__).parent
    for file in sorted(source.rglob("*.py")):
        for node in ast.walk(ast.parse(file.read_text())):
            if isinstance(node, ast.Call) and ast.unparse(node.func).endswith("harness_table"):
                yield file.relative_to(source).as_posix(), node


def test_every_harness_table_site_is_listed():
    """A new site is an item judge below, or one on the instance view above."""
    assert {file for file, _ in _table_calls()} == set(_ITEM_JUDGES) | _INSTANCE_TABLES


@pytest.mark.parametrize("site", _ITEM_JUDGES)
def test_an_items_judgement_reads_its_pinned_acp_entries(site):
    """An override, a gate's auto-review and a re-run's profile list are judged
    against the entry the item's launch runs, never the lock's (Kraft-flktg.2)."""
    calls = [node for file, node in _table_calls() if file == site]
    assert calls, f"{site} no longer reads a table; drop its row"
    for call in calls:
        harnesses, pins = call.args[0], call.args[1:2]
        inline = isinstance(harnesses, ast.Call) and ast.unparse(harnesses.func).endswith(
            "item_harnesses"
        )
        assert inline or isinstance(harnesses, ast.Name), f"{site}:{call.lineno}"
        if inline:
            assert ast.unparse(harnesses.args[0]) != "None", f"{site}:{call.lineno} on the lock"
        assert pins and ast.unparse(pins[0]) != "None", f"{site}:{call.lineno} names no pins"
