"""Helpers from `tests/addons/test_review.py`, shared with the
test files that import them."""

from support.addons import AGENT

BASE = {
    "library": {
        "steering": {"house": {"instructions": "Be careful."}},
        "tasks": {
            "base": {
                **AGENT,
                "steering": ["house"],
                "policy": {"time_cap_minutes": 30},
                "fallback": [],
            },
            "open": {"kind": "forge", "target": "mr.open_draft"},
            "sync": {"kind": "forge", "target": "mr.sync"},
        },
    },
    "chains": {
        "ship": {
            "nodes": [
                {
                    "id": "build",
                    "kind": "exec",
                    "tasks": [{"id": "t", "extends": "base"}, {"id": "u", "extends": "base"}],
                    "fix_loop": {
                        "max_attempts": 2,
                        "tasks": [{"id": "fix", "extends": "base"}],
                        "judge": {"id": "judge", "extends": "base"},
                    },
                },
                {"id": "approve", "kind": "gate", "artifact": "plan", "artifact_required": True},
                {
                    "id": "land",
                    "kind": "exec",
                    "read_only": True,
                    "tasks": [{"id": "open", "extends": "open"}],
                },
            ]
        },
        # Its target is `ship`'s only by a string prefix of the chain id.
        "ship2": {
            "nodes": [
                {
                    "id": "n",
                    "kind": "exec",
                    "steps": [
                        {"id": "first", "tasks": [{"id": "s", "extends": "sync"}]},
                        {"id": "then", "tasks": [{"id": "t", "extends": "sync"}]},
                    ],
                }
            ]
        },
    },
    "skills": {"deploy-review": "Check the rollout.\n"},
    "profiles": {"deep": {"model": {"codex": "m1"}}},
    "manifest_fields": {"version": "1.4.0", "requires": {"kraft": "2", "harnesses": ["codex"]}},
}


def _nodes(spec):
    return spec["chains"]["ship"]["nodes"]


def _with_review_task(spec, reviewers=None):
    """`land` gains an `mr.automated_review` task, naming `reviewers` unless None."""
    task = {"id": "review", "kind": "forge", "target": "mr.automated_review"}
    if reviewers is not None:
        task["config"] = {"reviewers": reviewers}
    _nodes(spec)[2]["tasks"].append(task)


def _reviewers_added(spec):
    _with_review_task(spec, [{"bot": "x"}])


_reviewers_added.was = _with_review_task
