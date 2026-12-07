"""How a takeover finds the session a person used, for an agent that is taken
over as a fork. A lookup is a small function in code that an `interactive:`
block names (`lookup:`); `session_file` is the shorthand for `glob`.

Release calls it on the server, including from the dead-lock sweep on the start
queue's tick, so a lookup reads files only: no subprocess, no network.
`codex_rollout` finds a Codex fork by its rollout file."""

from __future__ import annotations

import glob
import json
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path


@dataclass(frozen=True)
class LookupRequest:
    #: The block's `session_file` glob, `{value}` the provider id.
    pattern: str | None
    #: The id Kraft handed the agent to name its session, or None when the agent
    #: picks its own and the lookup must find it.
    provider_id: str | None
    #: The provider id of the session the takeover forked (the worker's own).
    source_id: str | None = None
    #: The folder the agent ran in.
    cwd: str | None = None
    #: When the lock was taken, and when it is being released (both aware).
    since: datetime | None = None
    until: datetime | None = None
    #: Whether the agent's process was recorded (`takeover_agent_pid`); False when it never
    #: started, which changes what a lookup that finds nothing says.
    agent_started: bool = True
    #: A lookup that records nothing says why here; release shows it as a warning.
    notes: list[str] = field(default_factory=list)


Lookup = Callable[[LookupRequest], str | None]


def glob_lookup(request: LookupRequest) -> str | None:
    """The provider id when the file that proves the session was written exists
    (a person who quit before any turn left none), else None."""
    if not request.pattern or not request.provider_id:
        return None
    found = glob.glob(os.path.expanduser(request.pattern.replace("{value}", request.provider_id)))
    return request.provider_id if found else None


_CODEX_SESSIONS = "~/.codex/sessions"


def _session_meta(path: Path) -> dict | None:
    """The `payload` of a rollout's first line when that line is `session_meta`."""
    try:
        with path.open(encoding="utf-8") as f:
            first = json.loads(f.readline())
    except (OSError, ValueError):
        return None
    if not isinstance(first, dict):
        return None
    payload = first.get("type") == "session_meta" and first.get("payload")
    return payload if isinstance(payload, dict) else None


def _utc(text: object) -> datetime | None:
    """A Codex timestamp (`2026-12-06T10:05:00.000Z`) as an aware datetime."""
    if not isinstance(text, str):
        return None
    try:
        t = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def _days(first: date, last: date):
    while first <= last:
        yield first
        first += timedelta(days=1)


def codex_rollout(request: LookupRequest) -> str | None:
    """The id of the Codex session a `codex fork X` made, or None. Searches the rollouts
    from the day before the lock to the day of the release (the folders are named by local
    date) for one whose `session_meta` has `forked_from_id` X, the item's `cwd` (by
    realpath) and a start inside the lock-to-release window. Exactly one match is recorded;
    none or several are not, and `notes` says which: no rollout when the agent was recorded as
    started means Codex was closed before it opened the fork (it writes the rollout at once,
    before any turn), a launch-failed text when it was not. A request missing what it matches
    on says what is missing."""
    missing = [
        what
        for what, value in (
            ("the worker's log names no Codex thread", request.source_id),
            ("the takeover recorded no folder", request.cwd),
            ("the takeover recorded no start time", request.since),
            ("the takeover recorded no end time", request.until),
        )
        if not value
    ]
    if missing:
        request.notes.append(f"{'; '.join(missing)}, so nothing was recorded")
        return None
    root = Path(os.path.expanduser(_CODEX_SESSIONS))
    want_cwd = os.path.realpath(request.cwd)
    found: list[str] = []
    for day in _days(
        request.since.astimezone().date() - timedelta(days=1), request.until.astimezone().date()
    ):
        folder = root / f"{day:%Y}" / f"{day:%m}" / f"{day:%d}"
        for path in sorted(folder.glob("rollout-*.jsonl")):
            meta = _session_meta(path)
            started = _utc(meta.get("timestamp")) if meta else None
            if (
                meta
                and meta.get("cwd")  # realpath("") is the server's own folder, which could match
                and started
                and meta.get("forked_from_id") == request.source_id
                and os.path.realpath(str(meta.get("cwd") or "")) == want_cwd
                and request.since <= started <= request.until
                and meta.get("id")
            ):
                found.append(str(meta["id"]))
    if len(found) == 1:
        return found[0]
    if found:
        note = "more than one Codex session matches your takeover, so none was recorded"
    elif request.agent_started:
        note = (
            "Codex wrote no session for your fork, though it writes one as soon as it opens "
            "(before any turn), so it was closed before then, so nothing was recorded"
        )
    else:
        note = (
            "Codex did not start (its launch failed, or the takeover's terminal closed first), "
            "so nothing was recorded"
        )
    request.notes.append(note)
    return None


LOOKUPS: dict[str, Lookup] = {"glob": glob_lookup, "codex_rollout": codex_rollout}
