"""Driving a work item from a session: gates, pause, resume."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest
from support.api import await_gate, run_with_app
from support.harness import connected_repo, make_repo

from kraft import client


def test_resume_starts_a_paused_item(wired, tmp_path, monkeypatch):
    """A created-paused item is the phase 2 output; resume is how it begins:
    the item is claimed `active` and a walk starts carrying the steer. The walk
    is recorded rather than run, so the status read back is the resume's own,
    not wherever a walk got to."""
    import kraft.executor

    walks = []

    async def walk(_db, _run_dirs, **kwargs):
        walks.append(kwargs)

    monkeypatch.setattr(kraft.executor, "run", walk)
    repo = connected_repo(tmp_path)

    async def scenario():
        created = await client.create_work_item("drive me", repo=str(repo))
        resumed = await client.resume(" go left ", work_item_id=created["id"])
        evts = await client.events(created["id"])
        return created, resumed, evts, await client.get_work_item(created["id"])

    created, resumed, evts, item = run_with_app(wired, scenario)
    assert (resumed["id"], resumed["steer"]) == (created["id"], "go left")
    assert item["status"] == "active"
    # The log records the stripped steer, the way the board and `view events` read it.
    assert [e["payload"] for e in evts if e["type"] == "work_item_resumed"] == [
        {"steer": "go left"}
    ]
    assert [(w["work_item_id"], w["steer"]) for w in walks] == [(created["id"], "go left")]


def test_pause_refuses_an_item_that_is_not_running(wired, tmp_path):
    repo = connected_repo(tmp_path)

    async def scenario():
        created = await client.create_work_item("already paused", repo=str(repo))
        return await client.pause(work_item_id=created["id"])

    with pytest.raises(ValueError, match="409"):
        run_with_app(wired, scenario)


def test_approving_a_gate_that_is_not_pending_is_refused(wired, tmp_path):
    repo = connected_repo(tmp_path)

    async def scenario():
        created = await client.create_work_item("no gate yet", repo=str(repo))
        return await client.approve_gate("spec_approval", work_item_id=created["id"])

    with pytest.raises(ValueError, match="409"):
        run_with_app(wired, scenario)


def test_an_unknown_gate_name_is_refused(wired, tmp_path):
    repo = connected_repo(tmp_path)

    async def scenario():
        created = await client.create_work_item("bad gate", repo=str(repo))
        return await client.approve_gate("not_a_gate", work_item_id=created["id"])

    with pytest.raises(ValueError, match="404"):
        run_with_app(wired, scenario)


def test_rejecting_without_a_note_is_refused_before_the_request(wired, tmp_path):
    """A rejection with no reason strands whoever picks the work up next."""
    repo = connected_repo(tmp_path)

    async def scenario():
        created = await client.create_work_item("no note", repo=str(repo))
        return await client.reject_gate("   ", "spec_approval", work_item_id=created["id"])

    with pytest.raises(ValueError, match="note"):
        run_with_app(wired, scenario)


def test_approve_gate_defaults_to_the_pending_gate(wired, tmp_path):
    """Naming the gate is the caller repeating what the item already knows."""
    repo = connected_repo(tmp_path)

    async def scenario():
        created = await client.create_work_item("default gate", repo=str(repo))
        # nothing is pending on a never-started item, so this reports that
        return await client.approve_gate(work_item_id=created["id"])

    with pytest.raises(ValueError, match="no gate is pending"):
        run_with_app(wired, scenario)


@pytest.mark.parametrize(
    ("call", "decided"),
    [
        (lambda wid: client.approve_gate(work_item_id=wid), "gate_approved"),
        (lambda wid: client.reject_gate("redo it", work_item_id=wid), "gate_rejected"),
    ],
    ids=["approve", "reject"],
)
def test_a_gate_decision_with_no_gate_named_decides_the_pending_one(wired, tmp_path, call, decided):
    """`kraft item approve` with no `--gate`, the common case: the item says
    which gate it waits on, and that is the one decided. The item walks to
    its first gate for real; nothing names the gate but the item. `auto_gate`
    is off so the decision is a person's whatever the chain's gate declares,
    and the walk the decision starts is cancelled, not left for teardown."""
    from kraft.api import deps

    repo = connected_repo(tmp_path)

    async def scenario():
        created = await client.create_work_item("at a gate", repo=str(repo), auto_gate=False)
        wid = created["id"]
        await client.resume(work_item_id=wid)
        gate = await await_gate(wid)
        await call(wid)
        evts = await client.events(wid)
        await deps.cancel(wired.app, wid)
        return gate, evts

    gate, evts = run_with_app(wired, scenario)
    assert gate == "spec_approval"
    assert [e["payload"]["gate"] for e in evts if e["type"] == decided] == [gate]


@pytest.mark.parametrize(
    "call",
    [
        lambda wid: client.approve_gate("spec_approval", work_item_id=wid),
        lambda wid: client.reject_gate("no good", "spec_approval", work_item_id=wid),
        lambda wid: client.pause(work_item_id=wid),
        lambda wid: client.resume(work_item_id=wid),
        lambda wid: client.skip(work_item_id=wid),
        lambda wid: client.takeover_begin(wid, pid=os.getpid(), pid_start=0.0),
        lambda wid: client.takeover_agent(wid, session_id="U"),
        lambda wid: client.takeover_end(wid),
        lambda wid: client.raise_budget(50.0, work_item_id=wid),
        lambda wid: client.submit_review("comment", work_item_id=wid),
        lambda wid: client.add_review_comment("hi", work_item_id=wid),
    ],
    ids=[
        "approve",
        "reject",
        "pause",
        "resume",
        "skip",
        "takeover_begin",
        "takeover_agent",
        "takeover_end",
        "raise_budget",
        "submit_review",
        "add_review_comment",
    ],
)
def test_every_act_function_refuses_a_worker_acting_on_itself(wired, tmp_path, monkeypatch, call):
    """The guard has to be wired into all four, not just the one that was
    written first — a single unguarded act function is the whole hole."""
    repo = connected_repo(tmp_path)

    async def scenario():
        created = await client.create_work_item("mine", repo=str(repo))
        monkeypatch.setenv("KRAFT_WORK_ITEM_ID", created["id"])
        return await call(created["id"])

    with pytest.raises(PermissionError, match="its own work item"):
        run_with_app(wired, scenario)


def test_takeover_calls_reach_the_takeover_route(wired, tmp_path):
    """Begin is the POST and end the DELETE of `/work-items/{id}/takeover`: an
    item nothing ran on is refused in words, and freeing one nobody holds
    answers with nothing recorded."""
    repo = connected_repo(tmp_path)

    async def scenario():
        wid = (await client.create_work_item("never ran", repo=str(repo)))["id"]
        with pytest.raises(client.ClientError, match="nothing has run on this step yet"):
            await client.takeover_begin(wid, pid=os.getpid(), pid_start=0.0)
        with pytest.raises(client.ClientError, match="409"):  # nobody holds it: no lock to write on
            await client.takeover_agent(wid, session_id="U")
        return await client.takeover_end(wid)

    ended = run_with_app(wired, scenario)
    assert ended == {
        "status": "paused",
        "recorded": False,
        "warnings": [],
        "in_place": False,
        "session_id": None,
    }


def test_retry_on_an_item_that_is_not_stopped_is_a_readable_409(wired, tmp_path):
    """A 409 proves the route resolved: a wrong URL would be a 404. `/retry` is
    the only door back onto a `needs_human` stop — resume wants `paused`, pause
    wants `running`, approve/reject want a pending gate (Kraft-5lpl)."""
    repo = connected_repo(tmp_path)

    async def scenario():
        created = await client.create_work_item("not stopped", repo=str(repo))
        return await client.retry(work_item_id=created["id"])

    with pytest.raises(ValueError, match="409"):
        run_with_app(wired, scenario)


def test_raise_budget_reaches_the_raise_route(wired, tmp_path):
    """The route's own 409 proves both the URL (a wrong one is a 404) and the
    body (a missing `budget_usd` is a 422)."""
    repo = connected_repo(tmp_path)

    async def scenario():
        created = await client.create_work_item("not stopped", repo=str(repo))
        return await client.raise_budget(None, work_item_id=created["id"])

    with pytest.raises(ValueError, match="409.*not stopped"):
        run_with_app(wired, scenario)


def test_skip_on_an_item_that_has_not_started_is_a_readable_409(wired, tmp_path):
    repo = connected_repo(tmp_path)

    async def scenario():
        created = await client.create_work_item("not started", repo=str(repo))
        return await client.skip(work_item_id=created["id"])

    with pytest.raises(ValueError, match="409"):
        run_with_app(wired, scenario)


def test_escalate_refuses_an_item_that_is_not_needs_human(wired, tmp_path):
    repo = connected_repo(tmp_path)

    async def scenario():
        created = await client.create_work_item("not stuck", repo=str(repo))
        return await client.escalate("help", work_item_id=created["id"])

    with pytest.raises(ValueError, match="409"):
        run_with_app(wired, scenario)


def test_escalate_on_a_needs_human_item_schedules_a_turn(wired, tmp_path):
    from kraft import store

    repo = connected_repo(tmp_path)

    async def scenario():
        created = await client.create_work_item("stuck", repo=str(repo))
        wid = created["id"]
        import kraft.api as api

        await api.app.state.db.write(lambda c: store.enter_node(c, wid, "implementation"))
        await api.app.state.db.write(
            lambda c: store.mark_needs_human(
                c, wid, "implementation", "task failed in node implementation", kind="failed"
            )
        )
        return await client.escalate("please look at this", work_item_id=wid)

    result = run_with_app(wired, scenario)
    assert result["status"] == "escalating"


def test_a_worker_reports_progress_on_its_own_item(monkeypatch):
    """Every other act verb refuses a worker's own item; reporting where you
    are is not deciding anything, so this one must not."""
    seen = {}

    async def fake_act(path, payload=None):
        seen.update(path=path, payload=payload)
        return {"id": "w1"}

    monkeypatch.setenv("KRAFT_WORK_ITEM_ID", "w1")
    monkeypatch.setattr(client.transport, "_act", fake_act)
    asyncio.run(client.report_progress(2))
    assert seen == {"path": "/work-items/w1/progress", "payload": {"task": 2}}


def test_gate_actions_encode_custom_gate_names(monkeypatch):
    seen = []

    async def fake_act(path, payload=None):
        seen.append((path, payload))
        return {"id": "w1"}

    monkeypatch.setattr(client.transport, "_act", fake_act)
    asyncio.run(client.approve_gate("release/ready#1", work_item_id="w1"))
    asyncio.run(client.reject_gate("redo", "release/ready#1", work_item_id="w1"))

    assert seen == [
        ("/work-items/w1/gates/release%2Fready%231/approve", None),
        ("/work-items/w1/gates/release%2Fready%231/reject", {"note": "redo"}),
    ]


def test_the_board_and_the_item_keep_progress(monkeypatch):
    p = {"current": 2, "total": 3, "title": "serve"}
    row = {
        "id": "w1",
        "title": "t",
        "repo": "/r",
        "status": "active",
        "current_node_id": "implementation",
        "pending_gate": None,
        "progress": p,
    }
    assert client.trim_work_items([row])[0]["progress"] == p

    async def fake_get(path):
        return {**row, "chain_definition": {"nodes": []}}

    monkeypatch.setattr(client.transport, "_get", fake_get)
    assert asyncio.run(client.get_work_item("w1"))["progress"] == p


def test_review_verbs_send_the_payloads_the_thread_api_accepts(wired, tmp_path):
    """Kraft-q5tj2: `add_review_comment` and `submit_review` turn the CLI's
    flags into the thread and review API's payloads (a single `--lines`
    number is a one-line range, `--side` defaults to `new`, `--suggest` spans
    the thread's lines). The CLI and MCP tests stub these functions, so this
    is the one place the shape meets the real routes."""
    repo = connected_repo(tmp_path)

    async def scenario():
        wid = (await client.create_work_item("review me", repo=str(repo)))["id"]
        # a thread anchors to the worktree's HEAD; this item never started
        make_repo(Path(os.environ["KRAFT_RUN_DIR"]) / "worktrees", name=wid)
        opened = await client.add_review_comment(
            "use a set",
            work_item_id=wid,
            file_path="a.py",
            start_line=3,
            label="must_fix",
            suggestion="s = set()",
        )
        await client.add_review_comment("and here", thread_id=opened["id"])
        review = await client.submit_review("comment", work_item_id=wid, summary="one thing")
        return review, await client.threads(wid)

    review, threads = run_with_app(wired, scenario)
    [thread] = threads
    assert (thread["file_path"], thread["side"], thread["start_line"], thread["end_line"]) == (
        "a.py",
        "new",
        3,
        3,
    )
    assert thread["label"] == "must_fix"
    first, reply = thread["comments"]
    assert first["suggestion"] == {"start_line": 3, "end_line": 3, "replacement": "s = set()"}
    assert reply["body"] == "and here"
    # submitted: both comments are published, by a review with no gate
    assert not first["draft"] and not reply["draft"]
    assert (review["outcome"], review["gate"]) == ("comment", None)
