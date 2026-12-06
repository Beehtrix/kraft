"""`GitLabApi` and `GlabCli` run one operation against the same `glab` stub routes and must
return the same result and send the same requests (`GlabOverHttp` renders the HTTP the API
backend sent as the argv glab would have had). One row per behaviour; every `Forge` method
but `push` has one, which `test_every_forge_method_has_a_parity_row` enforces."""

from __future__ import annotations

import json

import pytest
from support.forge_cli_contract import GLAB_API, HEAD, _contract_token  # noqa: F401 -- autouse
from support.forge_run_description import _BOT, _OURS, gl_page
from support.github_parity import ROWS as GITHUB_ROWS
from support.thread_io import _GLAB_NOTE_ANSWER, _GLAB_REPLY, _glab_thread

from kraft.adapters import forge

from . import outputs
from .api_outputs import gql
from .nodes import Api
from .parity import BR, Row, assert_alike, feedback, methods_without_a_row, review

MR54 = forge.MR(54, "u")
QUEUED = forge.MRRef(54, "u", state="open", merge_queued=True)
VIEW = outputs.glab_mr(outputs.GLAB_MR_VIEW)
RUNNING = json.dumps({"iid": 54, "head_pipeline": {"status": "running"}})
TRAIN_PROJECT = json.dumps({"merge_trains_enabled": True, "merge_pipelines_enabled": True})
#: A view with a sha, labels and a discussion-bearing iid, for the review reads.
REVIEWED = json.dumps({"iid": 54, "sha": "c0ffee9", "labels": ["release::minor", "bug"]})
NOTE = {
    "system": False,
    "author": {"username": "bot"},
    "body": "hi",
    "updated_at": "2026-02-01T00:00:00Z",
}
THREAD = {"id": "d1", "notes": [{**NOTE, "resolvable": True, "resolved": False}]}
THREAD_54 = _glab_thread(54)
_NOTE_555 = forge.ForgeNote("555", "555", "k", None, "b", "t", "t")
STATUS = json.dumps([{"id": 1, "name": "c", "status": "failed", "description": "boom"}])
_OLD_CANCEL = "api projects/:id/merge_requests/54/cancel_merge_when_pipeline_succeeds"
MERGE_REF = "refs/merge-requests/54/merge"
PICK = {"api projects/:id/merge_requests": outputs.GLAB_MR_LIST_AUTO_MERGE}


def _version(v: str) -> dict:
    return {"api version": outputs.GITLAB_VERSIONS[v]}


def _merge(f, r):
    return f.merge(repo=r, branch=BR, mr=MR54, head=HEAD)


def _cancel(f, r):
    return f.cancel_merge(repo=r, branch=BR, mr=QUEUED)


def _ci(f, r):
    return f.ci_status(repo=r, mr=forge.MR(0, ""), branch=BR)


_merged_pipeline, _merge_commit_route, _merge_commit = outputs.glab_merged_results(HEAD)
_MERGED_RESULTS_VIEW = json.dumps(
    {
        "iid": 54,
        "state": "opened",
        "detailed_merge_status": "mergeable",
        "head_pipeline": {**_merged_pipeline, "ref": MERGE_REF, "status": "success"},
    }
)
_DROPPED = {
    "api projects/:id": TRAIN_PROJECT,
    **outputs.glab_mr(json.dumps({"iid": 54, "state": "opened", "web_url": "w"})),
    "api projects/:id/merge_trains/merge_requests/54": Api(404, '{"message":"404 Not found"}'),
    "api projects/:id/merge_requests/54/notes": json.dumps(
        [
            {
                "system": True,
                "body": "removed this merge request from the merge train because conflict",
            }
        ]
    ),
}
_MERGE_OK = {**VIEW, "api projects/:id/merge_requests/54": RUNNING}

ROWS: dict[str, Row] = {
    "open_mr": Row(
        "open_mr",
        lambda f, r: f.open_mr(repo=r, branch=BR, base="main", title="t", body="b"),
        {"api projects/:id/merge_requests": '{"iid":54,"web_url":"w"}'},
    ),
    "mark_ready": Row(
        "mark_ready",
        lambda f, r: f.mark_ready(repo=r, branch=BR, mr=MR54),
        {"api projects/:id/merge_requests/54": outputs.GLAB_MR_VIEW},
    ),
    "update_mr": Row("update_mr", lambda f, r: f.update_mr(repo=r, branch=BR, body="b"), VIEW),
    "mr_body": Row(
        "mr_body",
        lambda f, r: f.mr_body(repo=r, branch=BR),
        outputs.glab_mr(outputs.GLAB_MR_DETAILS),
    ),
    "mr_description_history": Row(
        "mr_description_history",
        lambda f, r: f.mr_description_history(repo=r, branch=BR),
        {
            **outputs.glab_mr(json.dumps({"iid": 54, "id": 901})),
            "api graphql*MergeRequest/901*": gql(gl_page(_OURS, _BOT)),
        },
    ),
    "ci_status": Row("ci_status", _ci, {**VIEW, outputs.PIPELINES: outputs.GLAB_CI_SUCCESS}),
    "ci_status-merged-results": Row(
        "ci_status",
        _ci,
        {
            **outputs.glab_mr(_MERGED_RESULTS_VIEW),
            _merge_commit_route: _merge_commit,
            outputs.PIPELINES: "[]",
        },
        {"*rev-parse*": HEAD},
    ),
    "branch_ci_status": Row(
        "branch_ci_status",
        lambda f, r: f.branch_ci_status(repo=r, branch="main", head_sha=HEAD),
        {outputs.PIPELINES: outputs.GLAB_CI_SUCCESS},
    ),
    "pipeline_status": Row(
        "pipeline_status",
        lambda f, r: f.pipeline_status(repo=r, pipeline_id="2826926700"),
        outputs.glab_pipeline('{"id":2826926700,"status":"success","sha":"abc"}', "[]"),
    ),
    "merge-17.11": Row("merge", _merge, {**_MERGE_OK, **_version("17.11.0")}),
    "merge-17.10-old-flag": Row("merge", _merge, {**_MERGE_OK, **_version("17.10.4")}),
    "merge-train": Row(
        "merge",
        _merge,
        {
            "api projects/:id": TRAIN_PROJECT,
            "api projects/:id/merge_trains/merge_requests/54": "{}",
        },
    ),
    "cancel_merge-19.5": Row(
        "cancel_merge",
        _cancel,
        {**_version("19.5.0"), "api projects/:id/merge_requests/54/cancel_auto_merge": "{}"},
    ),
    "cancel_merge-19.4-old-endpoint": Row("cancel_merge", _cancel, _version("19.4.2")),
    "cancel_merge-old-201-status-error": Row(
        "cancel_merge",
        _cancel,
        {
            **_version("19.4.2"),
            _OLD_CANCEL: '{"status":"error","message":"no"}',
        },
    ),
    "close_mr": Row("close_mr", lambda f, r: f.close_mr(repo=r, mr=QUEUED), {}),
    "reopen_mr": Row("reopen_mr", lambda f, r: f.reopen_mr(repo=r, mr=QUEUED), {}),
    "set_labels": Row(
        "set_labels",
        lambda f, r: f.set_labels(repo=r, branch=BR, mr=MR54, labels=("release::patch",)),
        {"api projects/:id/merge_requests/54": REVIEWED},
    ),
    "find_mr": Row(
        "find_mr",
        lambda f, r: f.find_mr(repo=r, branch=BR),
        {"api projects/:id/merge_requests": outputs.GLAB_MR_LIST_MERGED},
    ),
    "merge_queue": Row(
        "merge_queue",
        lambda f, r: f.merge_queue(repo=r, branch=BR, base="main"),
        {
            "api projects/:id": TRAIN_PROJECT,
            **VIEW,
            "api projects/:id/merge_trains/merge_requests/54": '{"status":"idle"}',
        },
    ),
    "retry_jobs": Row(
        "retry_jobs",
        lambda f, r: f.retry_jobs(
            repo=r, ci=forge.CIStatus(state="failed", url="", pipeline_ref="901")
        ),
        {},
    ),
    "rerun_after_description_change": Row(
        "rerun_after_description_change",
        lambda f, r: f.rerun_after_description_change(
            repo=r, branch=BR, ci=forge.CIStatus(state="failed", url="")
        ),
        VIEW,
    ),
    "approval_state": Row(
        "approval_state",
        lambda f, r: f.approval_state(repo=r, branch=BR),
        {
            **outputs.glab_mr(outputs.GLAB_MR_VIEW_NOT_APPROVED),
            outputs.PIPELINES: outputs.GLAB_CI_SUCCESS,
        },
    ),
    "removal-note": Row(
        "merge_queue", lambda f, r: f.merge_queue(repo=r, branch=BR, base="main"), _DROPPED
    ),
    "mr_details": Row(
        "mr_details",
        lambda f, r: f.mr_details(repo=r, branch=BR),
        {**PICK, "api projects/:id/merge_requests/54": outputs.GLAB_MR_DETAILS},
    ),
    "pipelines": Row(
        "pipelines",
        lambda f, r: f.pipelines(repo=r, branch=BR, base="main"),
        {**PICK, "api projects/:id/merge_requests/54/pipelines": outputs.GLAB_MR_PIPELINES},
    ),
    "jobs-two-pages": Row(
        "jobs",
        lambda f, r: f.jobs(repo=r, pipeline_id="901"),
        {
            "api projects/:id/pipelines/901/jobs*page=2": outputs.jobs_page(3, 100),
            "api projects/:id/pipelines/901/jobs": outputs.jobs_page(100),
        },
    ),
    "job_log": Row(
        "job_log",
        lambda f, r: f.job_log(repo=r, job_id="7002"),
        {"api projects/:id/jobs/7002/trace": outputs.GLAB_CI_TRACE},
    ),
    "merged-17.2": Row(
        "merged_mrs",
        lambda f, r: f.merged_mrs(repo=r, base="main", limit=5),
        {"api projects/:id/merge_requests": outputs.GLAB_MERGED_LIST},
    ),
    "merged-before-17.2-falls-back": Row(
        "merged_mrs",
        lambda f, r: f.merged_mrs(repo=r, base="main", limit=5),
        {
            "api*order_by=merged_at*": Api(400, '{"error":"order_by does not have a valid value"}'),
            "api projects/:id/merge_requests": outputs.GLAB_MERGED_LIST,
        },
    ),
    "conversation-rule": Row(
        "requires_resolved_threads",
        lambda f, r: f.requires_resolved_threads(repo=r, base="main"),
        {
            "api projects/:id": json.dumps(
                {"only_allow_merge_if_all_discussions_are_resolved": True}
            )
        },
    ),
    "labels-two-pages": Row(
        "labels",
        lambda f, r: f.labels(repo=r),
        {
            "api projects/:id/labels*page=2": outputs.labels_page(2, 100),
            "api projects/:id/labels": outputs.labels_page(100),
        },
    ),
    "bot-review": Row(
        "automated_review",
        review(bot="bot"),
        {
            **VIEW,
            "api projects/:id/merge_requests/54/discussions": json.dumps([THREAD]),
        },
    ),
    "check-review": Row(
        "automated_review",
        review(check="c"),
        {
            "api projects/:id/merge_requests/54": REVIEWED,
            **{"api*state=opened*": '[{"iid":54}]'},
            "api projects/:id/repository/commits/c0ffee9/statuses": STATUS,
        },
    ),
    "bot-feedback": Row(
        "reviewer_feedback",
        feedback(bot="bot"),
        {
            **VIEW,
            "api projects/:id/merge_requests/54/notes": json.dumps([NOTE]),
            "api projects/:id/merge_requests/54/discussions": json.dumps([THREAD]),
        },
    ),
    "viewer": Row(
        "viewer", lambda f, r: f.viewer(repo=r), {"api user": json.dumps({"username": "k"})}
    ),
    "read_thread": Row(
        "read_thread",
        lambda f, r: f.read_thread(repo=r, branch=BR, thread_id="d1"),
        {**VIEW, "api projects/:id/merge_requests/54/discussions/d1": json.dumps(THREAD)},
    ),
    "reply_to_thread": Row(
        "reply_to_thread",
        lambda f, r: f.reply_to_thread(repo=r, thread=THREAD_54, body="Answer: ok"),
        {"api*discussions/d1/notes*": _GLAB_REPLY},
    ),
    "resolve_thread": Row(
        "resolve_thread",
        lambda f, r: f.resolve_thread(repo=r, thread=THREAD_54),
        {"api*discussions/d1*": json.dumps({"id": "d1"})},
    ),
    "mr_comments": Row(
        "mr_comments",
        lambda f, r: f.mr_comments(repo=r, branch=BR),
        {**VIEW, "api projects/:id/merge_requests/54/notes": json.dumps([NOTE])},
    ),
    "upsert_comment": Row(
        "upsert_comment",
        lambda f, r: f.upsert_comment(repo=r, branch=BR, note_id=None, body="summary"),
        {**VIEW, "api*merge_requests/54/notes*": _GLAB_NOTE_ANSWER},
    ),
    "delete_note": Row(
        "delete_note",
        lambda f, r: f.delete_note(repo=r, branch=BR, note=_NOTE_555, in_thread=False),
        {**VIEW, "api*merge_requests/54/notes/555*": ""},
    ),
    "check-feedback": Row(
        "reviewer_feedback",
        feedback(check="c"),
        {
            "api projects/:id/merge_requests/54": REVIEWED,
            "api*state=opened*": '[{"iid":54}]',
            "api projects/:id/repository/commits/c0ffee9/statuses": STATUS,
        },
    ),
}


@pytest.mark.parametrize("name", list(ROWS))
async def test_every_forge_method_answers_alike(cli, tmp_path, name):
    await assert_alike(cli, tmp_path, ROWS[name], GLAB_API)


@pytest.mark.parametrize("rows", [ROWS, GITHUB_ROWS], ids=["glab", "gh"])
def test_every_forge_method_has_a_parity_row(rows):
    """A method added to `Forge` without a row fails: the twin proof must not go stale."""
    assert methods_without_a_row(rows) == set()
