"""Helpers from `tests/console/test_server.py`, shared with the
test files that import them."""

from __future__ import annotations

import asyncio

from kraft import client

RELEASE = {"installed": "2.4.0", "latest": "v2.5.0", "behind": True}


UP_TO_DATE = {"installed": "2.4.0", "latest": "v2.4.0", "behind": False}


ACTIVE = [
    {
        "id": "a1b2c3d4",
        "title": "Fix the [/] parser",
        "current_node_id": "implement",
        "in_place": True,
    }
]


def _quiet(monkeypatch, releases=(UP_TO_DATE,)) -> list:
    """No health poll answers, so each test hands the view its health; the
    release feed answers `releases` in turn, the last one again after.
    Returns the feed's calls."""
    calls: list[None] = []

    async def health():
        await asyncio.Event().wait()

    async def update_available(channel=None):
        calls.append(None)
        answer = releases[min(len(calls), len(releases)) - 1]
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(client, "health", health)
    monkeypatch.setattr(client, "update_available", update_available)
    return calls
