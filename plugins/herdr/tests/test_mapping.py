"""The state mapping: Kraft's display status to a state Herdr accepts."""

from __future__ import annotations

import os
import time
from datetime import datetime, timedelta, timezone

import pytest

import kraft_herdr


@pytest.mark.parametrize(
    ("status", "state"),
    [
        ("running", "working"),
        ("escalated", "working"),
        ("taken_over", "working"),
        ("needs_you", "blocked"),
        ("failed", "blocked"),
        ("paused", "idle"),
        ("waiting", "idle"),
        ("queued", "idle"),
        ("blocked", "idle"),
        ("done", "idle"),
        ("cancelled", "idle"),
        ("archived", "idle"),
    ],
)
def test_state_for(status, state):
    assert kraft_herdr.state_for({"display_status": status, "title": "t"})[0] == state


@pytest.mark.parametrize(
    ("row", "label"),
    [
        ({"display_status": "running", "current_node_id": "implementation"}, "implementation"),
        ({"display_status": "running"}, "running"),
        ({"display_status": "needs_you", "pending_gate": "plan_review"}, "plan_review"),
        ({"display_status": "blocked"}, "after another item"),
        ({"display_status": "done"}, "merged"),
        ({"display_status": "a-status-from-the-future"}, "a-status-from-the-future"),
    ],
)
def test_state_for_label(row, label):
    assert kraft_herdr.state_for(row)[1] == label


@pytest.fixture
def utc_plus_three():
    """The machine's local zone pinned to UTC+3, so a UTC time reads differently."""
    old = os.environ.get("TZ")
    os.environ["TZ"] = "Etc/GMT-3"  # POSIX: the sign is inverted
    time.tzset()
    yield
    if old is None:
        del os.environ["TZ"]
    else:
        os.environ["TZ"] = old
    time.tzset()


NOW = datetime(2026, 11, 27, 18, 0, tzinfo=timezone(timedelta(hours=3)))


@pytest.mark.parametrize(
    ("takeover", "label"),
    [
        pytest.param({"since": "2026-11-27T11:02:00+00:00"}, "taken over since 14:02", id="today"),
        pytest.param(
            {"since": "2026-11-26T11:02:00+00:00"},
            "taken over since 2026-11-26 14:02",
            id="yesterday",
        ),
        pytest.param(None, "taken over", id="no-since"),
        pytest.param({"since": "not-a-time"}, "taken over", id="malformed"),
    ],
)
def test_a_taken_over_label_says_since_when(utc_plus_three, monkeypatch, takeover, label):
    monkeypatch.setattr(kraft_herdr, "_now", lambda: NOW)
    row = {"display_status": "taken_over", "takeover": takeover}
    assert kraft_herdr.state_for(row) == ("working", label)


def test_a_status_it_has_never_heard_of_is_unknown_not_a_crash():
    assert kraft_herdr.state_for({"display_status": "from-the-future"})[0] == "unknown"
    assert kraft_herdr.state_for({})[0] == "unknown"


def test_every_kraft_display_status_is_mapped():
    display = pytest.importorskip("kraft.vocab.display")
    assert set(kraft_herdr.STATES) == {s.value for s in display.DisplayStatus}


def test_no_state_is_done():
    assert set(kraft_herdr.STATES.values()) <= {"idle", "working", "blocked", "unknown"}
