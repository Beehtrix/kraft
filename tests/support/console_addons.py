"""Helpers from `tests/console/test_addons.py`, shared with the
test files that import them."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from textual.widgets import OptionList

from kraft import client
from kraft.addons import fetch, flow
from kraft.addons import update as addon_update
from kraft.config import write_yaml
from kraft.console.dialogs import Confirm
from support.addons import AGENT, chain, edit_addons_yaml, make_collection
from support.console_board import _settled

ID = "release@acme"


GOOD = {"library": {"tasks": {"base": AGENT}}, "chains": {"ship": chain("base")}}


def _asking(app) -> bool:
    """A Confirm done mounting: `#listing`, in a nested scroll, can mount after
    `#question`, and Back focused (the keys pressed start there) ends `on_mount`."""
    d = app.screen
    ready = all(d.query(w) for w in ("#question", "#listing", "#yes"))
    return isinstance(d, Confirm) and ready and getattr(d.focused, "id", None) == "no"


def _never(what: str):
    def called(*args, **kwargs):
        raise AssertionError(f"{what} in a console add-on test")

    return called


@pytest.fixture(name="acme")
def fixture_acme(console, tmp_path, monkeypatch):
    """This test's Kraft home with the collection `acme` added from a
    directory, `[/]` in its path, publishing `release` and `tools`, nothing
    installed. Read from its directory, it is never fetched: a fetch, or a
    question at the terminal, fails the test. The running server's reload is
    recorded in `reloads`."""
    config_dir, addons_dir = flow.home()
    assert tmp_path in config_dir.parents  # never a real Kraft home
    repo = make_collection(tmp_path / "x[/]y", {"release": GOOD, "tools": GOOD})
    write_yaml(
        config_dir / "addons.yaml", {"collections": {"acme": {"path": str(repo)}}, "addons": {}}
    )
    monkeypatch.setattr(fetch, "fetch", _never("a fetch"))
    monkeypatch.setattr("builtins.input", _never("a question at the terminal"))
    reloads: list[None] = []

    async def reload_addons():
        reloads.append(None)
        return {}

    monkeypatch.setattr(client, "reload_addons", reload_addons)

    def install(entry=True) -> None:
        """`release` 1.0.0, as an accepted install leaves it; `entry` is its
        `addons.yaml` entry after."""
        results = addon_update.update(
            [ID],
            accept=lambda _: True,
            entries={ID: True},
            config_dir=config_dir,
            addons_root=addons_dir,
        )
        assert [r.outcome for r in results] == ["applied"]
        if entry is not True:
            edit_addons_yaml(config_dir, lambda written: written["addons"].__setitem__(ID, entry))

    def written() -> tuple[str, str]:
        lock = config_dir / "addons.lock"
        return (config_dir / "addons.yaml").read_text(), lock.read_text() if lock.exists() else ""

    return SimpleNamespace(
        repo=repo, config=config_dir, reloads=reloads, install=install, written=written
    )


def _rows(app) -> list[str]:
    rows = app.default_screen.query_one("#addon-rows", OptionList)
    return [option.prompt.plain for option in rows.options]


async def _shown(console, app, pilot) -> list[str]:
    """Add-ons, once its list is drawn (all at once, by `set_options`)."""
    await _settled(console, app, pilot)
    await pilot.press("3")
    await console.until(pilot, lambda: _rows(app))
    return _rows(app)


def _toasts(app) -> list[tuple[str, bool]]:
    return [(str(toast.render()), toast.has_class("-error")) for toast in app.screen.query("Toast")]
