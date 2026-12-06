"""Helpers from `tests/adapters/forge/test_thread_io.py`, shared with the
test files that import them."""

from __future__ import annotations

import json

from adapters.forge.api_outputs import gql

from kraft.adapters import forge

_AT = "2026-01-01T12:00:00Z"


_GH_COMMENT = {
    "id": "PRRC_1",
    "fullDatabaseId": "901",
    "author": {"__typename": "Bot", "login": "coderabbitai"},
    "body": "unused x",
    "path": "calc.py",
    "line": 3,
    "originalLine": 3,
    "createdAt": _AT,
    "updatedAt": _AT,
    "state": "SUBMITTED",
    "replyTo": None,
    "pullRequestReview": {"fullDatabaseId": "51"},
}


def _gh_thread_node(number=7, *comments):
    return gql(
        {
            "node": {
                "id": "PRT_1",
                "isResolved": False,
                "isOutdated": False,
                "viewerCanReply": True,
                "viewerCanResolve": True,
                "pullRequest": {"number": number},
                "comments": {
                    "pageInfo": {"hasNextPage": False, "endCursor": None},
                    "nodes": list(comments) or [_GH_COMMENT],
                },
            }
        }
    )


_GH_THREAD = _gh_thread_node(
    7, _GH_COMMENT, {**_GH_COMMENT, "id": "PRRC_2", "state": "PENDING", "body": "draft"}
)


_GH_REPLY = json.dumps(
    {"id": 1234, "node_id": "PRRC_x", "created_at": _AT, "body": "Answer:\n\nok"}
)


_GH_COMMENT_ANSWER = json.dumps(
    {"id": 555, "node_id": "IC_555", "created_at": _AT, "body": "summary"}
)


_GH_LAST = json.dumps(
    [
        {
            "id": 999,
            "node_id": "IC_999",
            "user": {"login": "coderabbitai[bot]", "type": "Bot"},
            "body": "walkthrough",
            "created_at": _AT,
            "updated_at": _AT,
        }
    ]
)


_GLAB_REPLY = json.dumps({"id": 77, "created_at": _AT, "body": "Answer:\n\nok"})


_GLAB_NOTE_ANSWER = json.dumps({"id": 555, "created_at": _AT, "body": "summary"})


def _thread(mr=7, notes=None, **kw):
    note = forge.ForgeNote("PRRC_1", "901", "coderabbitai", "Bot", "unused x", _AT, _AT)
    return forge.ForgeThread(
        "PRT_1", mr, False, False, True, True, "calc.py", 3, notes or (note,), **kw
    )


def _gh_note():
    return forge.ForgeNote("IC_555", "555", "k", "User", "b", _AT, _AT)


def _glab_thread(mr=9):
    note = forge.ForgeNote("3", "3", "coderabbitai", None, "unused x", _AT, _AT)
    return forge.ForgeThread("d1", mr, False, False, True, True, "calc.py", 3, (note,))
