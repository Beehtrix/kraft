"""`kraft.config_schemas`: the committed JSON Schemas are the models' own, in
the form an author writes, and accept every shipped config file."""

from __future__ import annotations

from pathlib import Path

import jsonschema
import pytest
import yaml

from kraft import config_schemas

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = ROOT / "config"


def validator(name: str) -> jsonschema.Draft202012Validator:
    return jsonschema.Draft202012Validator(config_schemas.SCHEMAS[name]())


@pytest.mark.parametrize("name", sorted(config_schemas.SCHEMAS))
def test_the_committed_schema_is_current(name):
    committed = ROOT / config_schemas.SCHEMA_DIR / name
    assert committed.read_text() == config_schemas.render(name), (
        f"{committed} is stale: run `just schemas`"
    )


@pytest.mark.parametrize("name", sorted(config_schemas.SCHEMAS))
def test_every_schema_is_itself_valid(name):
    assert jsonschema.Draft202012Validator.check_schema(config_schemas.SCHEMAS[name]()) is None


@pytest.mark.parametrize(
    "chain", sorted((TEMPLATES / "chains").glob("*.yaml")), ids=lambda p: p.name
)
def test_every_shipped_chain_validates(chain):
    assert not list(validator("chain.schema.json").iter_errors(yaml.safe_load(chain.read_text())))


@pytest.mark.parametrize(
    ("file", "schema"),
    [
        ("library.yaml", "library.schema.json"),
        ("policy.yaml", "policy.schema.json"),
        ("harnesses.yaml", "harnesses.schema.json"),
        ("repos.yaml", "repos.schema.json"),
        ("intake.yaml", "intake.schema.json"),
    ],
)
def test_every_shipped_config_file_validates(file, schema):
    data = yaml.safe_load((TEMPLATES / file).read_text()) or {}
    assert not list(validator(schema).iter_errors(data))


def test_the_packaged_detector_table_validates():
    """The table Kraft ships is the example an operator's detectors.yaml
    copies, so the editor schema must accept it whole."""
    from kraft import detect

    data = yaml.safe_load(detect.PACKAGED.read_text())
    assert not list(validator("detectors.schema.json").iter_errors(data))


def test_a_task_that_only_extends_is_valid_in_authored_form():
    chain = {
        "id": "c",
        "nodes": [{"id": "n", "kind": "exec", "tasks": [{"id": "t", "extends": "implementer"}]}],
    }
    assert not list(validator("chain.schema.json").iter_errors(chain))


def test_a_misspelled_key_is_refused():
    chain = {"id": "c", "nodes": [{"id": "n", "kind": "exec", "taks": []}]}
    assert list(validator("chain.schema.json").iter_errors(chain))


def test_a_misspelled_library_section_is_refused():
    assert list(validator("library.schema.json").iter_errors({"taks": {}}))


def test_the_library_schema_takes_a_repo_librarys_addons_list():
    schema = validator("library.schema.json")
    assert schema.is_valid({"addons": ["base@org"]})
    assert not schema.is_valid({"addons": ["base"]})


@pytest.mark.parametrize(
    ("library", "valid"),
    [
        pytest.param({"remove": {"chains": ["a:b"], "skills": ["s"]}}, True, id="remove-sections"),
        pytest.param({"remove": {"chain": ["a:b"]}}, False, id="remove-unknown-section"),
        pytest.param({"remove": {"chains": "a:b"}}, False, id="remove-not-a-list"),
    ],
)
def test_the_library_schema_takes_a_childs_remove(library, valid):
    assert validator("library.schema.json").is_valid(library) is valid


def test_the_addons_schema_catches_shape_and_typos():
    """What an editor can catch in `addons.yaml`; the rules that compare
    entries are the loader's."""
    schema = validator("addons.schema.json")
    source = {"collections": {"acme": {"git": "https://github.com/acme/kraft-addons.git"}}}
    assert schema.is_valid({**source, "addons": {"release@acme": True, "x@acme": {"as": "y"}}})
    assert not schema.is_valid({**source, "addons": {"release@acme": {"enabeld": False}}})
    assert not schema.is_valid({"collections": {"acme": {"git": "acme/kraft-addons"}}})
    assert not schema.is_valid({**source, "addns": {}})


def test_every_extendable_model_is_in_the_chain_defs():
    defs = config_schemas.SCHEMAS["chain.schema.json"]()["$defs"]
    assert config_schemas.EXTENDABLE <= set(defs)
    for name in config_schemas.EXTENDABLE:
        assert "extends" in defs[name]["properties"]


def test_a_field_named_required_survives_the_authored_transform():
    schema = {
        "type": "object",
        "properties": {"required": {"type": "boolean"}},
        "required": ["required"],
    }
    out = config_schemas.authored(schema)
    assert out["properties"]["required"] == {"type": "boolean"}
    assert "required" not in out


@pytest.mark.parametrize(
    ("chain", "valid"),
    [
        (
            {
                "id": "team",
                "extends": "default",
                "remove": ["x"],
                "overrides": {"a.main.t": {"model": "m"}},
            },
            True,
        ),
        ({"id": "team", "extends": "default", "nodes": [{"id": "n", "kind": "gate"}]}, False),
        ({"id": "team", "remove": ["x"], "nodes": [{"id": "n", "kind": "gate"}]}, False),
        # Only chain revision makes a group; a chain file the editor checks may not hold one.
        ({"id": "team", "nodes": [{"id": "g", "kind": "group", "nodes": [{"id": "n"}]}]}, False),
    ],
    ids=["extending", "extends-and-nodes", "edits-without-extends", "group"],
)
def test_the_chain_schema_takes_an_extending_chain(chain, valid):
    errors = list(validator("chain.schema.json").iter_errors(chain))
    assert (not errors) is valid, errors


def _library_task(**task) -> dict:
    return {"tasks": {"t": {"kind": "forge", **task}}}


@pytest.mark.parametrize(
    ("task", "valid"),
    [
        ({"target": "mr.automated_review", "config": {"watch_ci": True}}, True),
        ({"target": "mr.ci", "config": {"watch_ci": True}}, False),
        ({"target": "mr.ci", "config": {"watch_ci": False}}, True),
        ({"target": "mr.automated_review", "config": {"watch_cl": False}}, False),
        ({"target": "ci.pipeline", "config": {"pipeline": "1", "reviewers": None}}, True),
        ({"extends": "base", "config": {"pipeline": "1"}}, True),
        (
            {
                "target": "mr.automated_review",
                "reviewers": [{"bot": "a"}],
                "wait": {"grace_period": "60s"},
            },
            True,
        ),
        ({"target": "ci.pipeline", "config": {"pipeline": 12345}}, True),
        (
            {
                "target": "mr.automated_review",
                "config": {"reviewers": [{"check": "c", "bot": None}]},
            },
            True,
        ),
        ({"target": "mr.automated_review", "watch_ci": True}, True),
    ],
    ids=[
        "own-key",
        "another-targets-key",
        "another-targets-clear",
        "typo",
        "pipeline-with-a-clear",
        "inherited-target",
        "the-v2.6-form",
        "an-unquoted-pipeline-id",
        "a-stored-reviewer-entry",
        "flat-watch-ci-as-on-main",
    ],
)
def test_a_forge_tasks_config_is_checked_against_its_target(task, valid):
    """Never stricter than the loader: a clear and the deprecated flat form validate."""
    errors = list(validator("library.schema.json").iter_errors(_library_task(**task)))
    assert (not errors) is valid


HARNESS_FILES = [
    *sorted((ROOT / "src/kraft/harnesses").glob("*.yaml")),
    *sorted((ROOT / "fixtures").glob("*-acp.yaml")),
]


@pytest.mark.parametrize("path", HARNESS_FILES, ids=lambda p: p.name)
def test_every_shipped_harness_file_validates(path):
    errors = list(validator("harness.schema.json").iter_errors(yaml.safe_load(path.read_text())))
    assert not errors, errors


ACP = {"id": "a", "kind": "acp", "command": ["agent"]}
CLAUDE = yaml.safe_load((ROOT / "src/kraft/harnesses/claude.yaml").read_text())


@pytest.mark.parametrize(
    ("entry", "valid"),
    [
        pytest.param(ACP, True, id="acp-minimal"),
        pytest.param({**ACP, "reports": ["tokens", "cost"]}, True, id="acp-reports"),
        pytest.param({**ACP, "reports": ["tokns"]}, False, id="acp-misspelt-report"),
        pytest.param(
            {**ACP, "options": {"modle": {"config": "m"}}}, False, id="acp-unknown-option"
        ),
        pytest.param({**ACP, "asks_everything": {"mood": "x"}}, False, id="acp-asks-typo"),
        pytest.param(
            {**ACP, "interactive": {"command": ["x"], "session_file": "~/s/{value}"}},
            True,
            id="acp-interactive",
        ),
        pytest.param(
            {**ACP, "interactive": {"command": ["x"], "fork": False}},
            True,
            id="acp-interactive-in-place",
        ),
        pytest.param({**ACP, "capabilities": {"prompt": {}}}, False, id="acp-capabilities"),
        pytest.param({**ACP, "unhooked_tools": []}, True, id="acp-a-clear-loads"),
        pytest.param({**ACP, "kind": "acpp"}, False, id="unknown-kind"),
        pytest.param({"id": "a", "command": ["x"]}, False, id="no-kind"),
        pytest.param({"id": "c", "kind": "cli", "command": ["c"]}, False, id="cli-no-capabilities"),
        pytest.param({**CLAUDE, "reports": ["x"]}, True, id="cli-ignores-acp-keys"),
        pytest.param({**ACP, "command": "agent"}, True, id="command-as-a-string"),
        pytest.param(
            {**ACP, "reports": None, "always_deny": None, "settles_itself": None, "options": None},
            True,
            id="acp-null-keys",
        ),
        pytest.param({**ACP, "interactive": {"command": 5}}, False, id="acp-malformed-interactive"),
    ],
)
def test_the_harness_schema_branches_on_kind(entry, valid):
    """Each verdict is the loader's: `Harness.from_input` agrees on every row."""
    from kraft.harness import Harness, HarnessError, HarnessInput

    assert validator("harness.schema.json").is_valid(entry) is valid
    try:
        Harness.from_input(HarnessInput.model_validate(entry), where="t")
        loads = True
    except (HarnessError, ValueError):
        loads = False
    assert loads is valid
