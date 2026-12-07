"""A forge task's failure in a walk: which stop a failure Kraft runs itself
makes (Kraft-s7c04.24), and the cause (`forge_auth`, `forge_unreachable`) it
names in the stop's facts (Kraft-9d8b2.67)."""

import sys
from datetime import UTC, datetime, timedelta

import pytest
from support.walk import (
    FORGE_REPO,
    _agent,
    _counter,
    _exec,
    _forge_task,
    _loop_policy,
    _stop_reason,
    _sub,
    _walk,
)

from kraft import escalate, store, waits
from kraft.adapters import forge as _forge
from kraft.adapters.forge.models import OPEN_THREADS_NOTE
from kraft.automated_review import as_reviewers
from kraft.builtins import RebaseConflict
from kraft.executor import dispatch, gates

# -- an in-process failure (Kraft-s7c04.24) -------------------------------------------


class _RaisingForge:
    """A forge whose `open_mr` fails with no findings to report -- the shape
    `ForgeError` takes in `run.py`: `findings = None`, so `finish_session`
    writes no result file at all (a blind in-process failure). Every other
    method a test below might touch on is left unimplemented; nothing here
    reaches them."""

    async def find_mr(self, **kwargs):
        return None

    async def open_mr(self, **kwargs):
        raise _forge.ForgeError("boom: no capacity")


@pytest.mark.parametrize(
    (
        "co_task",
        "env",
        "asked",
        "loop_opens",
        "reason_names",
        "reason_lacks",
        "conflicting",
        "fix_loop",
    ),
    [
        # `on.mr.open` fails with nothing a worker commit could ever change: the
        # handler runs in the orchestrator, not the worktree. No fix cycle, no
        # loop counter bumped, and the reason names the in-process cause.
        (None, {}, None, False, ["open [forge]", "Reinstall"], [], False, True),
        # The CI wait's forced rebase hit a conflict: the forge task answered
        # `conflict`, which is the branch's to resolve, not the daemon's. The
        # stop names the files git left unmerged and who can resolve them
        # (Kraft-eamnc).
        (
            None,
            {},
            None,
            False,
            [
                "ci [forge] hit a rebase conflict in node checks, in a.md: ",
                "Could not apply de76ada",
                "Escalate it",
                "worktree",
            ],
            ["Reinstall", "daemon"],
            "raised",
            True,
        ),
        # A forced rebase that rebased nothing: the reason says so, never the
        # pipeline's own first line.
        (
            None,
            {},
            None,
            False,
            ["could not rebase the branch in node checks: rebase onto main did not run"],
            ["Reinstall", "daemon", "pipeline", "hit a rebase conflict"],
            "nothing-rebased",
            True,
        ),
        # The same answer in a node with no fix loop stops as `failed`
        # (`rebase-conflict-requires-explicit-handler`), with git's line in the reason.
        (
            None,
            {},
            None,
            False,
            ["task failed in node checks", "ci [forge]", "Could not apply de76ada"],
            ["Reinstall", "daemon"],
            "raised",
            False,
        ),
        # A co-failing worker-fixable task alone justifies the cycle.
        (
            _sub("suite", [sys.executable, "-c", "import sys; sys.exit(1)"]),
            {},
            None,
            True,
            [],
            [],
            False,
            True,
        ),
        # A co-task's real findings (a review, or the node's own red pipeline)
        # are not discarded by refusing the cycle.
        (
            _agent("review"),
            {"KRAFT_FAKE_AGENT_FINDING": "a real defect a worker can fix"},
            None,
            True,
            [],
            [],
            False,
            True,
        ),
        # Ordering control (review finding): a question a fix agent already
        # asked reaches the human, even on a round whose re-measure looks
        # unwinnable on its own -- placed after `needs_context_question` in
        # `walk_node` for exactly this.
        (
            None,
            {},
            "should I use library X or Y?",
            False,
            ["needs_context: should I use library X or Y?"],
            ["Reinstall"],
            False,
            True,
        ),
    ],
    ids=[
        "blind-failure-alone",
        "a-rebase-conflict-in-the-ci-wait",
        "a-ci-wait-rebase-that-rebased-nothing",
        "a-rebase-conflict-with-no-fix-loop",
        "beside-a-co-failing-subprocess",
        "beside-a-co-tasks-findings",
        "a-pending-question-outranks-it",
    ],
)
async def test_an_in_process_blind_failure_opens_no_fix_cycle_of_its_own(
    item_on,
    tmp_path,
    fake_agent,
    monkeypatch,
    co_task,
    env,
    asked,
    loop_opens,
    reason_names,
    reason_lacks,
    conflicting,
    fix_loop,
):
    monkeypatch.setattr(_forge.run, "resolve", lambda name: _RaisingForge())
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    if asked is not None:
        monkeypatch.setattr(dispatch, "needs_context_question", lambda *a, **k: asked)
    task = _forge_task("open", "mr.open_draft")
    if conflicting:
        fake = _forge.FakeForge(ci_states=["success"], mergeable=False, merge_detail="conflict")
        monkeypatch.setattr(_forge.run, "resolve", lambda name: fake)

        async def conflicts(*args, **kwargs):
            if conflicting == "nothing-rebased":
                return None
            raise RebaseConflict("Could not apply de76adab0... docs(reference)\n", ["a.md"])

        monkeypatch.setattr(_forge.run._builtins, "mr_rebase_forced", conflicts)
        task = _forge_task("ci", "mr.ci")
    tasks = [task, *([co_task] if co_task else [])]
    loop = {"fix_loop": {"tasks": [_agent("repair")]}} if fix_loop else {}
    it = await item_on([_exec("checks", *tasks, **loop)])
    if conflicting:
        await fake.open_mr(
            repo=it.worktree, branch=store.branch_for(it.row()), base="main", title="t", body="b"
        )

    await _walk(it, repo_entry=FORGE_REPO, policy=_loop_policy(tmp_path))

    assert bool(it.events("fix_cycle_started")) is loop_opens
    assert (_counter(it, "checks.fix_loop") is not None) is loop_opens
    if not loop_opens:
        reason = _stop_reason(it)
        assert all(part in reason for part in reason_names), reason
        assert not any(part in reason for part in reason_lacks), reason
        expected_kind = (
            ("conflict" if fix_loop else "failed")
            if conflicting
            else "question"
            if reason.startswith("needs_context:")
            else "infra"
        )
        assert it.row()["stop_kind"] == expected_kind
        # A conflict stops as `failed` does -- an agent can resolve it -- so
        # auto-escalation answers it; an infra stop or a question does not.
        assert gates.stuck_stop(it.events()) is bool(conflicting)
        if conflicting and fix_loop:
            facts = it.events("work_item_needs_human")[-1]["payload"].get("facts")
            named = {"resolved": [], "unresolved": ["a.md"]}
            assert facts == (named if conflicting == "raised" else None)


class _RaisingWith(_RaisingForge):
    def __init__(self, message, **error):
        self.message, self.error = message, error

    async def open_mr(self, **kwargs):
        raise _forge.ForgeError(self.message, **self.error)


@pytest.mark.parametrize(
    ("message", "cause", "reason_ends", "error"),
    [
        (
            "gh pr create failed: HTTP 401: Bad credentials",
            "forge_auth",
            "Fix them, then retry.",
            {},
        ),
        (
            "git push failed: fatal: Authentication failed for 'https://x'",
            "forge_auth",
            "Fix them, then retry.",
            {},
        ),
        (
            "gh pr create failed: dial tcp: Could not resolve host: github.com",
            "forge_unreachable",
            "Check its network, then retry.",
            {},
        ),
        ("boom: no capacity", None, "Reinstall and restart, or skip the node.", {}),
        # The record the task left decides, not its log's wording.
        ("boom: no capacity", "forge_auth", "Fix them, then retry.", {"reason": "forbidden"}),
        (
            "401 Unauthorized",
            None,
            "Reinstall and restart, or skip the node.",
            {"reason": "conflict"},
        ),
    ],
    ids=[
        "gh-401",
        "git-push-auth",
        "unreachable",
        "neither",
        "record-forbidden",
        "record-beats-text",
    ],
)
@pytest.mark.parametrize(
    ("fix_loop", "stop_kind"), [(True, "infra"), (False, "failed")], ids=["fix-loop", "no-loop"]
)
async def test_a_forge_task_failure_names_its_cause_in_the_stops_facts(
    item_on,
    tmp_path,
    fake_agent,
    monkeypatch,
    message,
    cause,
    reason_ends,
    error,
    fix_loop,
    stop_kind,
):
    """Kraft-9d8b2.67: a forge CLI failure is a failed task, not a stop of its
    own -- an `infra` one when its node has a fix loop (a worker commit cannot
    change it), else `failed`. Either way `facts.cause` carries what its log
    says, which is what the card's action is chosen from. An `infra` stop's
    reason ends with what to do about that cause, never with "Reinstall and
    restart" beside a credential the forge refused."""
    monkeypatch.setattr(_forge.run, "resolve", lambda name: _RaisingWith(message, **error))
    extra = {"fix_loop": {"tasks": [_agent("repair")]}} if fix_loop else {}
    it = await item_on([_exec("checks", _forge_task("open", "mr.open_draft"), **extra)])

    await _walk(it, repo_entry=FORGE_REPO, policy=_loop_policy(tmp_path))

    stop = it.events("work_item_needs_human")[-1]["payload"]
    assert (stop["kind"], stop.get("facts", {}).get("cause")) == (stop_kind, cause)
    if stop_kind == "infra":
        assert stop["reason"].endswith(reason_ends)
        assert ("Reinstall" in stop["reason"]) == (cause is None)
        # Plain text on the card: a backtick would show literally.
        assert "`" not in stop["reason"]


class _RefusedOnThreads(_forge.FakeForge):
    """A forge that refuses the merge in words that name no cause."""

    async def merge(self, *, repo, branch="", mr, head=""):
        raise _forge.ForgeError("GraphQL: Pull request is not mergeable")


@pytest.mark.parametrize(
    ("file", "fields", "kept"),
    [
        ("docs/403 forbidden.md", {}, None),
        ("notes/connection refused.txt", {}, None),
        ("docs/a\n403 forbidden.md", {}, None),
        ("src/calc.py", {}, None),
        (
            "src/calc.py",
            {"fix_loop": {"tasks": [_agent("repair")]}},
            "a worker commit cannot change them. Reinstall and restart",
        ),
        ("docs/plan.md", {"escalation": _agent("esc")}, "(stuck escalation spent"),
    ],
    ids=[
        "auth-words",
        "network-words",
        "a-line-break-in-the-name",
        "plain",
        "an-infra-stop",
        "a-stuck-escalation",
    ],
)
async def test_a_file_name_in_a_merge_stops_threads_is_never_its_cause(
    item_on, tmp_path, fake_agent, monkeypatch, file, fields, kept
):
    """The stop names the thread, and a thread's file name is repository content: it
    must not read as a refused credential or an unreachable forge. The thread comes
    last, so the escalation prompt, which cuts the reason there, keeps the stop's
    advice (Kraft-6c4js)."""
    bot = as_reviewers([{"bot": "coderabbitai"}])[0]
    thread = {"id": "t1", "file": file, "line": 3, "body": "b"}
    fake = _RefusedOnThreads(merge_detail="MERGEABLE/BLOCKED", resolved_rule=True)
    fake.feedback_script = [[_forge.ReviewerFeedback(bot, None, threads=(thread,))]]
    monkeypatch.setattr(_forge.run, "resolve", lambda name: fake)
    wait = {**_forge_task("wait", "mr.automated_review"), "reviewers": [{"bot": "coderabbitai"}]}
    it = await item_on(
        [_exec("review", wait), _exec("land", _forge_task("merge", "mr.merge"), **fields)], "land"
    )
    await fake.open_mr(
        repo=it.worktree, branch=store.branch_for(it.row()), base="main", title="t", body="b"
    )

    await _walk(it, repo_entry=FORGE_REPO, policy=_loop_policy(tmp_path))

    stop = it.events("work_item_needs_human")[-1]["payload"]
    assert (stop.get("facts") or {}).get("cause") is None
    assert "GraphQL: Pull request is not mergeable" in stop["reason"]
    named = " ".join(file.split())
    assert stop["reason"].endswith(f"{named}:3 (coderabbitai)"), "the person sees the thread"
    escalated = escalate._reason_line(stop, "needs_human")
    assert named not in escalated
    assert kept is None or kept in escalated, "what Kraft says before the thread is kept"
    # The node's own escalation can push too: it is told of the threads, not their files.
    started = it.events("stuck_escalation_started")
    assert bool(started) is ("escalation" in fields)
    assert not any(named in e["payload"]["reason"] for e in started)
    told = fake_agent.prompts()
    assert not any(named in p for p in told)
    assert any(OPEN_THREADS_NOTE in p for p in told) is ("escalation" in fields)


_SSO = "https://github.com/orgs/acme/sso?authorization_request=abc"
_SSO_FIX = "The forge CLI's token needs single sign-on authorization."
_TODAYS_FIX = (
    "The forge refused the credentials on the Kraft server's machine. Fix them, then retry."
)


_WHO = {"account": "corp-gl", "source": "env CORP_GL"}
_TICK = {"account": "corp`gl", "source": "env CORP_GL"}
_TOKEN_FIX = (
    "Forge account corp-gl could not sign in with its token, or its token could not be read."
)
_ACCOUNT_SSO_FIX = "Forge account corp-gl's token needs single sign-on authorization."
_UNNAMED_SSO_FIX = "The forge account's token needs single sign-on authorization."
_DENIED_FIX = "Forge account corp-gl: its token lacks the rights this needs."


@pytest.mark.parametrize(
    ("sso_url", "who", "facts", "fix"),
    [
        (_SSO, {}, {"cause": "forge_auth", "sso_url": _SSO}, _SSO_FIX),
        ("", {}, {"cause": "forge_auth"}, _TODAYS_FIX),
        ("http://github.com/sso", {}, {"cause": "forge_auth"}, _TODAYS_FIX),
        ("javascript:alert(1)", {}, {"cause": "forge_auth"}, _TODAYS_FIX),
        ("https://github.com/sso then run it", {}, {"cause": "forge_auth"}, _TODAYS_FIX),
        ("https://github.com/sso`id`", {}, {"cause": "forge_auth"}, _TODAYS_FIX),
        ("", _WHO, {"cause": "forge_auth", **_WHO}, _DENIED_FIX),
        ("", {**_WHO, "reason": "auth"}, {"cause": "forge_auth", **_WHO}, _TOKEN_FIX),
        (_SSO, _WHO, {"cause": "forge_auth", "sso_url": _SSO, **_WHO}, _ACCOUNT_SSO_FIX),
        (_SSO, _TICK, {"cause": "forge_auth", "sso_url": _SSO, **_TICK}, _UNNAMED_SSO_FIX),
    ],
    ids=[
        "sso-on-a-cli-account",
        "cli-account-unchanged",
        "non-https-dropped",
        "other-scheme-dropped",
        "whitespace-dropped",
        "backtick-dropped",
        "api-account-forbidden",
        "api-account-refused",
        "api-account-with-sso",
        "api-account-with-sso-unprintable-name",
    ],
)
@pytest.mark.parametrize(
    ("fix_loop", "stop_kind"), [(True, "infra"), (False, "failed")], ids=["fix-loop", "no-loop"]
)
async def test_a_refused_token_stop_carries_the_sso_address_only_when_it_is_safe(
    item_on, tmp_path, fake_agent, monkeypatch, sso_url, who, facts, fix, fix_loop, stop_kind
):
    """The forge's SSO address reaches the stop's facts, never the reason (the
    screens show it once, as the hint): only as a plain `https://` address.
    Anything else is dropped and the stop reads as it always did."""
    error = {"reason": "forbidden", "sso_url": sso_url, **who}
    monkeypatch.setattr(_forge.run, "resolve", lambda name: _RaisingWith("HTTP 403", **error))
    extra = {"fix_loop": {"tasks": [_agent("repair")]}} if fix_loop else {}
    it = await item_on([_exec("checks", _forge_task("open", "mr.open_draft"), **extra)])

    await _walk(it, repo_entry=FORGE_REPO, policy=_loop_policy(tmp_path))

    stop = it.events("work_item_needs_human")[-1]["payload"]
    assert (stop["kind"], stop["facts"]) == (stop_kind, facts)
    if stop_kind == "infra":
        assert stop["reason"].endswith(fix)
        assert "`" not in stop["reason"]
        # Shown once, as the hint under the reason, from the facts.
        assert "https://" not in stop["reason"]
        # The cause alone: the banner joins it to the hint, so "below" would point at nothing.
        assert "below" not in stop["reason"]


async def test_a_forge_rate_limit_parks_the_item_until_the_forge_allows_it(
    item_on, tmp_path, fake_agent, monkeypatch
):
    """The walk routes a forge task's `rate_limited` session to
    `stops.stop_for_rate_limit`: the item is rate limited with the retry time the
    forge named, not failed and not waiting on a person."""
    moment = datetime(2026, 10, 30, 12, 0, tzinfo=UTC)
    monkeypatch.setattr(waits, "now", lambda: moment)
    error = {"status": 403, "reason": "rate_limited", "retry_after": 30}
    monkeypatch.setattr(_forge.run, "resolve", lambda name: _RaisingWith("slow down", **error))
    it = await item_on([_exec("checks", _forge_task("open", "mr.open_draft"))])

    assert await _walk(it, repo_entry=FORGE_REPO, policy=_loop_policy(tmp_path)) == "rate_limited"

    row = it.row()
    assert (row["status"], row["stop_kind"]) == ("rate_limited", "rate_limit")
    assert row["retry_at"] == (moment + timedelta(seconds=30)).isoformat()
    assert not it.events("work_item_needs_human")


@pytest.mark.parametrize(
    ("fix_loop", "blind", "names"),
    [
        (False, False, "task failed in node checks: await_ci [forge]"),
        (True, True, "await_ci [forge] failed in node checks"),
    ],
    ids=["no-fix-loop", "blind-in-a-fix-loop-node"],
)
async def test_a_stop_on_red_ci_the_review_wait_saw_names_the_ci_wait(
    item_on, tmp_path, fake_agent, monkeypatch, fix_loop, blind, names
):
    # Reads: pending while the bots are pending (the wait parks), then red.
    fake = _forge.FakeForge(
        ci_states=["pending", "failed"],
        ci_failed_jobs=[(), (_forge.FailedJob("test", "failed", "script_failure"),)],
        review_results=["pending"],
    )
    monkeypatch.setattr(_forge.run, "resolve", lambda name: fake)
    if blind:
        # What a multi-repo item's red leaves the walk: a failed review wait
        # with no findings, so no result file, as there.
        monkeypatch.setattr(_forge.run, "_job_findings", lambda *a, **k: None)
    review = {**_forge_task("review", "mr.automated_review"), "config": {"watch_ci": True}}
    node = {
        "id": "checks",
        "kind": "exec",
        "steps": [
            {"id": "settle", "tasks": [review]},
            {"id": "ci", "tasks": [_forge_task("await_ci", "mr.ci")]},
        ],
        **({"fix_loop": {"tasks": [_agent("repair")]}} if fix_loop else {}),
    }
    it = await item_on([node])
    await _walk(it, repo_entry=FORGE_REPO, policy=_loop_policy(tmp_path))
    assert it.status() == "waiting"  # the red lands in a log that already has lines
    await it.database.write(lambda c: store.mark_reentered(c, it.id))
    await _walk(it, repo_entry=FORGE_REPO, policy=_loop_policy(tmp_path))

    reason = _stop_reason(it)
    assert names in reason and f"{_forge.run.CI_RED_LINE}test failed" in reason, reason
    assert "review [forge]" not in reason
