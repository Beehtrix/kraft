"""`kraft admin doctor` rows for ACP harnesses."""

from __future__ import annotations

import asyncio
import shutil
import sys

import pytest
import yaml
from support.acp import FAKE, acp_entry
from support.addons import installed
from support.harness import write_harness_profiles

from kraft import doctor
from kraft.addons import load as addons_load
from kraft.paths import config_dir, default_harnesses_dir

# `app` fixture: tests/conftest.py. It points KRAFT_CONFIG_DIR at a hermetic library.


def _arrange(
    command: list[str], reports: list[str] | None = None, launch_env: dict | None = None
) -> None:
    """One chain whose one task runs the `fake-acp` profile over an ACP entry at `command`."""
    live = config_dir()
    shutil.rmtree(live / "chains")
    (live / "chains").mkdir()
    task = {"kind": "agent", "harness": "fake-acp", "prompt": "p"}
    (live / "library.yaml").write_text(yaml.safe_dump({"tasks": {"t": task}}))
    node = {"id": "t", "kind": "exec", "tasks": [{"id": "t", "extends": "t"}]}
    (live / "chains" / "c.yaml").write_text(yaml.safe_dump({"id": "c", "nodes": [node]}))
    write_harness_profiles(live, {"fake-acp": {"provider": "fake-acp"}})
    default_harnesses_dir().mkdir(parents=True, exist_ok=True)
    entry = {"id": "fake-acp", "kind": "acp", "command": command}
    if reports is not None:
        entry["reports"] = reports
    if launch_env is not None:
        entry["launch_env"] = launch_env
    (default_harnesses_dir() / "fake-acp.yaml").write_text(yaml.safe_dump(entry))


def _rows() -> dict[str, dict]:
    return {r["name"]: r for r in asyncio.run(doctor.run_checks())}


def test_doctor_shows_what_an_acp_agent_offers_and_flags_unreported_cost(app):
    _arrange([sys.executable, str(FAKE)])
    rows = _rows()
    assert rows["acp: fake-acp"]["ok"] and "resume=yes" in rows["acp: fake-acp"]["detail"]
    assert "options=model,effort" in rows["acp: fake-acp"]["detail"]
    cost = rows["acp-cost: fake-acp"]
    assert cost["warn"] and "unknown spend" in cost["detail"]


def test_an_entry_that_reports_cost_gets_no_cost_warning(app):
    _arrange([sys.executable, str(FAKE)], reports=["tokens", "cost"])
    rows = _rows()
    assert rows["acp: fake-acp"]["ok"] and "acp-cost: fake-acp" not in rows


def test_a_missing_agent_program_is_an_agent_row_and_is_not_probed(app):
    _arrange(["/no/such/agent"])
    rows = _rows()
    assert not rows["agent: fake-acp"]["ok"]
    assert not [n for n in rows if n.startswith("acp")]


@pytest.mark.parametrize("via", ["environment", "launch-env"])
def test_an_agent_that_asks_for_a_login_fails_its_row(app, monkeypatch, via):
    # launch-env: doctor starts the agent with its entry's `launch_env`, as a launch does
    launch_env = {"KRAFT_FAKE_ACP": "auth"} if via == "launch-env" else None
    _arrange([sys.executable, str(FAKE)], launch_env=launch_env)
    if via == "environment":
        monkeypatch.setenv("KRAFT_FAKE_ACP", "auth")
    row = _rows()["acp: fake-acp"]
    assert not row["ok"] and "log in" in row["detail"]


@pytest.fixture(autouse=True)
def _no_ambient_fake_flags(monkeypatch):
    monkeypatch.delenv("KRAFT_FAKE_ACP", raising=False)


@pytest.mark.parametrize(
    ("program", "found"),
    [([sys.executable, str(FAKE)], True), (["/no/such/agent", "acp"], False)],
    ids=["on-path", "missing"],
)
def test_an_addon_entry_runs_the_profiles_whole_executable(
    app, tmp_path, monkeypatch, program, found
):
    """An add-on's entry names no command: doctor runs and checks the profile's
    `executable:` as the whole command line, and says so on the row."""
    _arrange(["/unused"])
    executable = " ".join(program)
    write_harness_profiles(
        config_dir(), {"fake-acp": {"provider": "release:opencode", "executable": executable}}
    )
    addon = installed(tmp_path, "release", files=acp_entry())
    monkeypatch.setattr(addons_load, "installed", lambda *a, **k: (addon,))

    rows = _rows()

    agent = rows["agent: fake-acp"]
    assert agent["ok"] is found and "`executable:` is its whole command line" in agent["detail"]
    assert ("acp: fake-acp" in rows and rows["acp: fake-acp"]["ok"]) is found


@pytest.mark.parametrize(
    "provider, executable, defaults, says",
    [
        ("absent:opencode", "x", {}, "no installed add-on 'absent'"),
        ("fake-acp", 'x "y', {}, "executable: unbalanced quote"),
        (
            "release:opencode",
            f"{sys.executable} {FAKE}",
            {"model": "m"},
            "'model' is not a capability",
        ),
    ],
    ids=["addon-entry-not-installed", "local-unbalanced-quote", "does-not-fit-its-entry"],
)
def test_a_profile_that_waits_is_its_own_failed_row(
    app, tmp_path, monkeypatch, provider, executable, defaults, says
):
    """It waits: its agent row says why, the file and every other row still load,
    and no handshake runs for it, even when its agent is on PATH."""
    _arrange([sys.executable, str(FAKE)])
    profile = {"provider": provider, "executable": executable, "defaults": defaults}
    write_harness_profiles(config_dir(), {"fake-acp": profile})
    addon = installed(tmp_path, "release", files=acp_entry())
    monkeypatch.setattr(addons_load, "installed", lambda *a, **k: (addon,))

    rows = _rows()

    assert says in rows["agent: fake-acp"]["detail"]
    assert not rows["agent: fake-acp"]["ok"] and "harnesses.yaml" not in rows  # it loads
    assert "acp: fake-acp" not in rows
