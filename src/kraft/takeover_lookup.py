"""How a takeover finds the session a person used, for an agent that is taken
over as a fork. A lookup is a small function in code that an `interactive:`
block names (`lookup:`); `session_file` is the shorthand for `glob`.

Release calls it on the server, including from the dead-lock sweep on the start
queue's tick, so a lookup reads files only: no subprocess, no network. Part 2
adds `codex_rollout` here."""

from __future__ import annotations

import glob
import os
from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class LookupRequest:
    #: The block's `session_file` glob, `{value}` the provider id.
    pattern: str | None
    #: The id Kraft handed the agent to name its session, or None when the agent
    #: picks its own and the lookup must find it.
    provider_id: str | None


Lookup = Callable[[LookupRequest], str | None]


def glob_lookup(request: LookupRequest) -> str | None:
    """The provider id when the file that proves the session was written exists
    (a person who quit before any turn left none), else None."""
    if not request.pattern or not request.provider_id:
        return None
    found = glob.glob(os.path.expanduser(request.pattern.replace("{value}", request.provider_id)))
    return request.provider_id if found else None


LOOKUPS: dict[str, Lookup] = {"glob": glob_lookup}
