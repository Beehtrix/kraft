"""The `merge` node against a merge train or merge queue that drops the merge
request after Kraft asked for it: seen, classified, and handed back as
`merge_rejected` with findings and a `merge_queue_dropped` event."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest
from support.forge_run_merge_queue import BRANCH, _on_branch, _open
from support.harness import commit_all, git, write

from kraft import events
from kraft.adapters import forge
from kraft.adapters.forge import ci
from kraft.executor.context import UNREVIEWED_HEAD

from .nodes import back_half

URL = "http://fake.forge/pipelines/9"


def _dropped(cause: str, reason: str, *jobs: forge.FailedJob) -> forge.QueueRead:
    failure = forge.CIStatus(
        state="failed",
        url=URL,
        jobs=tuple(f"job {j.name}: failed ({j.failure_reason})" for j in jobs),
        failed_jobs=jobs,
    )
    return forge.QueueRead(
        kind="train",
        state="dropped",
        cause=cause,
        reason=reason,
        failure=failure if jobs else None,
        url=URL,
    )


CODE = _dropped("code", "pipeline failed", forge.FailedJob("unit", "failed", "script_failure"))
INFRA = _dropped(
    "code", "pipeline failed", forge.FailedJob("build", "failed", "runner_system_failure")
)
CONFLICT = _dropped("conflict", "merge conflict with main")
NOT_ADDED = _dropped("not_added", "aborted automatic add to merge train")
#: Taken off by a person, as GitLab's cancel note reads.
BY_HAND = _dropped("other", "removed this merge request from the merge train")
#: Gone from the train with no note or event saying why yet: the forge may
#: not have written it, or the merge request is about to show merged.
NOT_YET = _dropped("other", "")


class _Unanswered(forge.FakeForge):
    """A merge call that neither lands nor queues anything the forge reports:
    the merge request is open, Kraft asked, and `merge_queued` is false."""

    async def merge(self, *, repo, branch="", mr, head=""):
        self.merge_calls.append(1)


class _QueueUnreadable(_Unanswered):
    """The train or queue cannot be read: a GraphQL 5xx, a rate limit, a GHES
    with no merge queue."""

    async def merge_queue(self, *, repo, branch, base):
        raise forge.ForgeError("GraphQL: 502 Bad Gateway")


class _SeenQueued(forge.FakeForge):
    """The forge holds the merge for the first `held` reads after `merge`
    (`merge_queued`), and only then lets the scripted drop show."""

    held = 2

    async def find_mr(self, *, repo, branch):
        ref = await super().find_mr(repo=repo, branch=branch)
        if ref is None or not self.merge_calls or self.held == 0:
            return ref
        self.held -= 1
        return dataclasses.replace(ref, merge_queued=True)


def _findings(run_forge) -> list[dict] | None:
    """The findings the last finished merge session handed back, if any."""
    path = Path(run_forge.sessions()[-1]["result_path"])
    return json.loads(path.read_text())["findings"] if path.exists() else None


def _train(*drops: forge.QueueRead, **kw) -> forge.FakeForge:
    return forge.FakeForge(queue_kind="train", queue_drops=list(drops), ci_states=["success"], **kw)


@pytest.mark.parametrize(
    "make, upstream, rebased, expected, causes, asks, pushes, phrase, messages",
    [
        # No train or queue: exactly today's wait, byte for byte, no event.
        pytest.param(
            lambda: _Unanswered(ci_states=["success"]),
            *(None, False, ["waiting", "waiting"], [], 1, 1),
            "!1 is still open; waiting for the merge to land\n",
            None,
            id="no-queue-unchanged",
        ),
        # A train still reading the merge request: pending, and the log says
        # what the train said.
        pytest.param(
            lambda: _Unanswered(queue_kind="train", ci_states=["success"]),
            *(None, False, ["waiting", "waiting"], [], 1, 1),
            "waiting for the merge to land (merge train: absent)\n",
            None,
            id="train-state-logged",
        ),
        # A train or queue that cannot be read says nothing about the merge:
        # still waiting, as before the read existed, and the log says why.
        pytest.param(
            lambda: _QueueUnreadable(queue_kind="queue", ci_states=["success"]),
            *(None, False, ["waiting", "waiting"], [], 1, 1),
            "waiting for the merge to land\ncould not read the merge train or queue: GraphQL: 502",
            None,
            id="queue-unreadable",
        ),
        # The train's pipeline went red on the code: handed back for repair,
        # one finding per failed job. The fake drops it at once, so Kraft never
        # read it as queued (`merge_queued` was never true): the wait's own
        # record that it asked is what makes the drop a drop -- the plan's
        # `drop-before-first-queued-read`. The branch already holds the
        # target's tip: the rebase moves nothing (though it re-pushes).
        pytest.param(
            lambda: _train(CODE),
            *(None, False, ["waiting", "merge_rejected"], ["code"], 1, 2),
            "dropped from the merge train: pipeline failed\n",
            ["job unit: failed (script_failure)"],
            id="code-red",
        ),
        # A conflict with the target that a rebase takes away cleanly; with no
        # failed job, the forge's reason is the finding.
        pytest.param(
            lambda: _train(CONFLICT),
            *("upstream.txt", True, ["waiting", "merge_rejected"], ["conflict"], 1, 2),
            "re-pushed",
            ["merge conflict with main"],
            id="conflict-clean-rebase",
        ),
        # A textual conflict the rebase cannot take: aborted, nothing pushed,
        # the head unmoved, for the repair agent to resolve.
        pytest.param(
            lambda: _train(CONFLICT),
            *("feature.txt", False, ["waiting", "merge_rejected"], ["conflict"], 1, 1),
            "rebase onto main failed",
            ["merge conflict with main"],
            id="conflict-textual",
        ),
        # A conflict the forge reports, giving no reason, while the branch
        # already holds the target's tip: nothing to rebase, so not rebased.
        pytest.param(
            lambda: _train(_dropped("conflict", "")),
            *(None, False, ["waiting", "merge_rejected"], ["conflict"], 1, 2),
            "dropped from the merge train: no reason given\n",
            ["no reason given"],
            id="conflict-already-on-tip",
        ),
        # The train's runners broke: the same head is queued again, never
        # rebased or pushed, no rewind.
        pytest.param(
            lambda: _train(INFRA),
            *(None, False, ["waiting", "waiting"], ["infra"], 2, 1),
            "queue the same head again",
            None,
            id="infra-requeues",
        ),
        # ... until `ci_infra:<node>` is spent, which stops for a person.
        pytest.param(
            lambda: _train(*[INFRA] * (ci._INFRA_RETRY_CAP + 1)),
            None,
            False,
            ["waiting"] * (ci._INFRA_RETRY_CAP + 1) + ["infra_stop"],
            ["infra"] * (ci._INFRA_RETRY_CAP + 1),
            *(ci._INFRA_RETRY_CAP + 1, 1),
            "queue the same head again",
            None,
            id="infra-cap-spent",
        ),
        # Taken off by a person, or for a reason Kraft cannot read: never
        # re-queued, never rebased; handed back as a rejection no recovery
        # answers, for the walk to stop on.
        pytest.param(
            lambda: _train(BY_HAND),
            *(None, False, ["waiting", "merge_rejected"], ["other"], 1, 1),
            "dropped from the merge train: removed this merge request from the merge train; "
            "Kraft does not re-queue",
            None,
            id="removed-by-person",
        ),
        # Gone, and nothing on the forge says why yet: read again at the next
        # observation, recording nothing, rather than stopping for good on a
        # removal note the forge has not written.
        pytest.param(
            lambda: _train(NOT_YET),
            *(None, False, ["waiting", "waiting", "waiting"], [], 1, 1),
            "the forge has recorded no reason for it yet; reading it again at the next poll\n",
            None,
            id="no-reason-recorded-yet",
        ),
        # It never reached the train: the merge request's own pipeline failed
        # after Kraft asked. Rebased, then repaired, as code red is.
        pytest.param(
            lambda: _train(NOT_ADDED),
            *("upstream.txt", True, ["waiting", "merge_rejected"], ["not_added"], 1, 2),
            "re-pushed",
            ["aborted automatic add to merge train"],
            id="never-added",
        ),
        # Read as queued first -- the cheap signal says the forge holds it, so
        # the train is not read -- and dropped later.
        pytest.param(
            lambda: _SeenQueued(queue_kind="train", queue_drops=[CODE], ci_states=["success"]),
            *(None, False, ["waiting", "waiting", "merge_rejected"], ["code"], 1, 2),
            "!1 is still open; waiting for the merge to land\ndropped from the merge train",
            ["job unit: failed (script_failure)"],
            id="queued-then-dropped",
        ),
    ],
)
async def test_merge_handles_a_dropped_queue(
    run_forge, repo, make, upstream, rebased, expected, causes, asks, pushes, phrase, messages
):
    """One merge node, entered once per scheduler observation: the first asks
    for the merge, every later one reads whether it landed. `asks` is how
    often the forge was asked to merge, `pushes` how often the branch was
    pushed (once before the merge, once more after a rebase that did not
    conflict). `rebased`: whether the head actually moved."""
    before = _on_branch(repo, upstream=upstream)
    fake = await _open(make(), repo)
    drops = list(fake.queue_drops)

    results = [
        (await run_forge(fake, "merge", f"m{i}", repo=repo))[0] for i in range(len(expected))
    ]

    assert results == expected
    assert fake.merge_calls == [1] * asks
    assert fake.pushed == [BRANCH] * pushes
    assert fake.merged == ([1] if causes == ["infra"] else []), "landed only once re-queued"
    log = run_forge.log("m0")
    assert phrase in log, log
    findings = _findings(run_forge)
    assert ([f["message"] for f in findings] if findings else None) == messages
    assert all(f["source_plugin"] == "on.ci.poll" for f in findings or [])
    dropped = run_forge.events("merge_queue_dropped")
    assert [e["cause"] for e in dropped] == causes
    head = git(repo, "rev-parse", BRANCH)
    assert [(e["head_sha"], e["url"]) for e in dropped] == [(head, URL)] * len(dropped)
    assert [e["failed_jobs"] for e in dropped] == [
        [j.name for j in (d.failure.failed_jobs if d.failure else ())] for d in drops
    ][: len(dropped)]
    assert [e["rebased"] for e in dropped] == [rebased] * len(dropped)
    assert (head != before) is rebased
    if "infra_stop" in expected:
        assert run_forge.events("ci_infra_exhausted")


async def test_a_drop_is_seen_after_a_restart_of_the_wait_reader(run_forge, repo):
    """A daemon restart rebuilds the forge object and forgets everything in
    memory. The wait's last observation, in the database, still says Kraft
    asked, so the drop is read rather than the merge asked for again."""
    _on_branch(repo)
    asked = await _open(_Unanswered(queue_kind="train", ci_states=["success"]), repo)
    assert (await run_forge(asked, "merge", "m0", repo=repo))[0] == "waiting"

    restarted = await _open(
        forge.FakeForge(queue_kind="train", queue_drops=[CODE], ci_states=["success"]), repo
    )
    # The forge's own record of the drop, which outlives Kraft's restart.
    await restarted.merge(repo=repo, branch=BRANCH, mr=forge.MR(number=0, url=""), head="a" * 40)
    restarted.merge_calls.clear()

    assert (await run_forge(restarted, "merge", "m1", repo=repo))[0] == "merge_rejected"
    assert restarted.merge_calls == [], "a restart must not ask for the merge again"


async def test_an_infra_drop_never_queues_a_head_the_final_review_did_not_see_again(
    run_forge, item_on, repo
):
    """The train's own runners broke, so the same head is queued again -- but
    only the head the final review approved: one committed while the train
    held the merge request is not queued, and the walk is told why."""
    reviewed = _on_branch(repo)
    run_forge.item = await item_on(back_half(), repo=repo)
    pin = {"gate": "final", "by": "human", "tips": {str(repo): reviewed}}
    await run_forge.database.write(lambda c: events.append(c, "w1", "gate_approved", pin))
    fake = await _open(_train(INFRA), repo)
    assert (await run_forge(fake, "merge", "m0", repo=repo))[0] == "waiting"
    write(repo, "unseen.txt", "committed while the train held it\n")
    unseen = commit_all(repo, "after the approval")

    assert (await run_forge(fake, "merge", "m1", repo=repo))[0] == UNREVIEWED_HEAD

    # The same wait's session, ended: it did not merge.
    assert [s["status"] for s in run_forge.sessions()] == ["failed"]
    assert fake.merge_calls == [1], "asked once, for the approved head"
    assert run_forge.events("merge_refused_unreviewed") == [
        {
            "node_id": "mr_checks",
            "repo": str(repo),
            "reviewed": reviewed,
            "current": unseen,
            "source": "local",
        }
    ]
