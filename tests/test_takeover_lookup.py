"""`kraft.takeover_lookup`: how release finds the session a person's agent used."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
from support.harness import write
from support.takeover import fixture_utc_plus_three  # noqa: F401 -- the `utc_plus_three` fixture

from kraft.takeover_lookup import LOOKUPS, LookupRequest

SINCE = datetime(2026, 12, 6, 10, 0, tzinfo=UTC)
UNTIL = SINCE + timedelta(hours=1)


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    return tmp_path


@pytest.fixture
def worktree(tmp_path):
    path = tmp_path / "wt"
    path.mkdir()
    return path


def _rollout(home, folder, name, *, forked_from="X", cwd, at, sid):
    """A rollout whose first line is Codex's `session_meta`; `forked_from=None` omits the key."""
    payload = {"id": sid, "timestamp": at.strftime("%Y-%m-%dT%H:%M:%S.000Z"), "cwd": str(cwd)}
    if forked_from is not None:
        payload["forked_from_id"] = forked_from
    line = json.dumps({"type": "session_meta", "payload": payload})
    write(home, f".codex/sessions/{folder}/rollout-{name}.jsonl", line + "\n{}\n")


def _find(worktree, notes=None, **over):
    request = LookupRequest(
        pattern=None,
        provider_id=None,
        source_id="X",
        cwd=str(worktree),
        since=SINCE,
        until=UNTIL,
        notes=[] if notes is None else notes,
        **over,
    )
    return LOOKUPS["codex_rollout"](request)


def _at(minutes):
    return SINCE + timedelta(minutes=minutes)


def _row(rollouts, want, note, *, id, started=True):
    """One case; `started` is whether the agent's pid was recorded (`agent_started`)."""
    return pytest.param(rollouts, want, note, started, id=id)


@pytest.mark.parametrize(
    ("rollouts", "want", "note", "started"),
    [
        _row([dict(at=_at(5), sid="F1")], "F1", None, id="one-match"),
        _row([], None, "wrote no session", id="no-rollout"),
        _row([], None, "did not start", id="agent-never-started", started=False),
        _row(
            [dict(at=_at(5), sid="F1"), dict(at=_at(6), sid="F2")],
            None,
            "more than one",
            id="two-matches",
        ),
        _row(
            [dict(at=SINCE - timedelta(minutes=1), sid="F1")],
            None,
            "wrote no session",
            id="before-the-window",
        ),
        _row(
            [dict(at=UNTIL + timedelta(minutes=1), sid="F1")],
            None,
            "wrote no session",
            id="after-the-window",
        ),
        _row(
            [dict(at=_at(5), sid="F1", forked_from=None)],
            None,
            "wrote no session",
            id="no-forked-from-id",
        ),
        _row(
            [dict(at=_at(5), sid="F1", forked_from="other")],
            None,
            "wrote no session",
            id="forked-from-another-session",
        ),
        _row(
            [dict(at=_at(5), sid="F1", cwd="elsewhere")],
            None,
            "wrote no session",
            id="another-folder",
        ),
        _row(
            [dict(at=_at(5), sid="F1", cwd="")],
            None,
            "wrote no session",
            id="empty-cwd-is-not-the-servers-folder",
        ),
    ],
)
def test_codex_rollout(home, worktree, monkeypatch, rollouts, want, note, started):
    monkeypatch.chdir(worktree)  # what realpath("") resolves to: an empty cwd must not match it
    for n, r in enumerate(rollouts):
        folder = f"{SINCE:%Y/%m/%d}"
        _rollout(home, folder, f"r{n}", **{"cwd": worktree, **r})
    notes: list[str] = []

    assert _find(worktree, notes, agent_started=started) == want

    assert (note is None) == (notes == [])
    assert note is None or note in notes[0]


def test_codex_rollout_compares_folders_by_realpath(home, worktree, tmp_path):
    link = tmp_path / "link"
    link.symlink_to(worktree)
    _rollout(home, f"{SINCE:%Y/%m/%d}", "r", cwd=link, at=_at(5), sid="F1")

    assert _find(worktree) == "F1"


def test_codex_rollout_searches_the_folders_across_midnight(home, worktree, utc_plus_three):
    """A lock taken at 22:30 UTC (01:30 local, the 7th) and released at 23:30 UTC: the rollout
    is in the folder of the local date, and the lock began the day before another folder."""
    since = datetime(2026, 12, 6, 22, 30, tzinfo=UTC)
    until = since + timedelta(hours=1)
    _rollout(home, "2026/12/07", "r", cwd=worktree, at=since + timedelta(minutes=5), sid="F1")
    request = LookupRequest(
        pattern=None, provider_id=None, source_id="X", cwd=str(worktree), since=since, until=until
    )

    assert LOOKUPS["codex_rollout"](request) == "F1"


@pytest.mark.parametrize(
    ("missing", "note"),
    [
        pytest.param("source_id", "names no Codex thread", id="no-source-id"),
        pytest.param("cwd", "no folder", id="no-cwd"),
        pytest.param("since", "no start time", id="no-since"),
        pytest.param("until", "no end time", id="no-until"),
    ],
)
def test_codex_rollout_says_what_it_lacks_to_match_on(home, worktree, missing, note):
    _rollout(home, f"{SINCE:%Y/%m/%d}", "r", cwd=worktree, at=_at(5), sid="F1")
    notes: list[str] = []
    have = dict(source_id="X", cwd=str(worktree), since=SINCE, until=UNTIL)
    have[missing] = None
    request = LookupRequest(pattern=None, provider_id=None, notes=notes, **have)

    assert LOOKUPS["codex_rollout"](request) is None
    assert len(notes) == 1 and note in notes[0]


def test_codex_rollout_skips_a_file_that_is_not_a_rollout(home, worktree):
    write(home, f".codex/sessions/{SINCE:%Y/%m/%d}/rollout-bad.jsonl", "not json\n")
    _rollout(home, f"{SINCE:%Y/%m/%d}", "good", cwd=worktree, at=_at(5), sid="F1")

    assert _find(worktree) == "F1"
