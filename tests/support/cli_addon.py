"""Helpers from `tests/cli/test_addon.py`, shared with the
test files that import them."""

import pytest

from support.addons import AGENT, addon_cli_home, chain, install, make_collection
from support.addons import run_addon_cli as _run

GOOD = {"release": {"library": {"tasks": {"base": AGENT}}, "chains": {"ship": chain("base")}}}


ID = "release@acme"


TWO = {**GOOD, "tools": GOOD["release"]}


@pytest.fixture(name="home")
def fixture_home(tmp_path, monkeypatch):
    """This process's Kraft home, no add-on installed, and the collection
    `acme` (publishing `release` and `tools`) not yet added."""
    return addon_cli_home(tmp_path, monkeypatch, TWO)


@pytest.fixture(name="added")
def fixture_added(home, capsys):
    assert _run(capsys, "collection", "add", home.repo.as_uri())[0] == 0
    return home


@pytest.fixture(name="installed")
def fixture_installed(added, capsys):
    assert _run(capsys, "install", ID, "-y")[0] == 0
    added.reloads.clear()
    return added


TEAM = {
    "library": {"tasks": {"scan": {"extends": "release:base"}}},
    "chains": {"scan": chain("scan")},
    "manifest": {"requires": {"kraft": "2", "harnesses": ["codex"], "addons": {ID: "1"}}},
}


def _install_team(home, tmp_path, accepts="1"):
    """`team@payments`, which builds on the `release@acme` versions `accepts`
    takes, installed and enabled."""
    requires = {**TEAM["manifest"]["requires"], "addons": {ID: accepts}}
    team = {**TEAM, "manifest": {"requires": requires}}
    collection = make_collection(tmp_path, {"team": team}, name="payments")
    install(home.config, home.addons, collection, "team")
