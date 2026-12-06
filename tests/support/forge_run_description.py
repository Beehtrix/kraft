"""Helpers from `tests/adapters/forge/test_run_description.py`, shared with the
test files that import them."""

from __future__ import annotations

KRAFT, EDITED = "Kraft's text.", "A save on top of it."


def gl_note(action: str | None, bot: bool = False, text: str | None = None, at: int = 0) -> dict:
    """A note as `glab._DESCRIPTION_NOTES_QUERY` asks for it (GitLab's GraphQL
    `Note`): a comment when `action` is None, else a system note; `at` is its minute."""
    version = None if text is None else {"id": "gid://gitlab/DescriptionVersion/1"}
    meta = action and {
        "action": action,
        "descriptionVersion": version and {**version, "description": text},
    }
    return {
        "system": action is not None,
        "createdAt": f"2026-11-24T10:{at:02d}:00Z",
        "author": {"bot": bot},
        "systemNoteMetadata": meta,
    }


def gl_page(*notes, after: str | None = None) -> dict:
    """One page of a merge request's notes; `after` is the next page's cursor."""
    info = {"hasNextPage": after is not None, "endCursor": after}
    return {"mergeRequest": {"notes": {"pageInfo": info, "nodes": list(notes)}}}


#: Kraft's own write, saved by the person whose token Kraft runs on.
_OURS = gl_note("description", False, KRAFT, 1)


_BOT = gl_note("description", True, EDITED, 4)
