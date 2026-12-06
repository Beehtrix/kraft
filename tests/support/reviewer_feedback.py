"""Helpers from `tests/adapters/forge/test_reviewer_feedback.py`, shared with the
test files that import them."""

from __future__ import annotations

import json

from kraft.automated_review import BotReviewer

BOT = BotReviewer(bot="coderabbitai")


GH_ISSUE_COMMENTS = "api repos/{owner}/{repo}/issues/7/comments"


GH_REVIEWS = "api repos/{owner}/{repo}/pulls/7/reviews"


GLAB_NOTES = "api projects/:id/merge_requests/9/notes"


GLAB_DISCUSSIONS = "api projects/:id/merge_requests/9/discussions"


def _gh_comment_node(id, login, body, at, **extra):
    return {
        "id": f"C_{id}",
        "fullDatabaseId": "901",
        "author": {"login": login, "__typename": "Bot"},
        "body": body,
        "path": "calc.py",
        "line": None,
        "originalLine": 3,
        "createdAt": at,
        "updatedAt": at,
        "state": "SUBMITTED",
        "replyTo": None,
        "pullRequestReview": {"fullDatabaseId": "51"},
        **extra,
    }


def _gh_threads(*nodes, more_after=None):
    page = {"hasNextPage": more_after is not None, "endCursor": more_after}
    pull = {"reviewThreads": {"pageInfo": page, "nodes": list(nodes)}}
    return json.dumps({"data": {"repository": {"pullRequest": pull}}})


def _glab_note(id, username, body, at, **extra):
    return {
        "id": id,
        "author": {"username": username},
        "body": body,
        "created_at": at,
        "updated_at": at,
        **extra,
    }


def _glab_discussion(id, *notes):
    return {"id": id, "notes": list(notes)}
