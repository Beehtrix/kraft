from __future__ import annotations

import asyncio
import dataclasses
import logging
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Annotated, Any, Literal

import psutil
from fastapi import HTTPException, Request
from pydantic import BaseModel, Field

from kraft import builtins as builtins_mod
from kraft import (
    caps,
    ci_reruns,
    escalate,
    events,
    executor,
    inplace,
    item_paths,
    node_runs,
    outputs,
    reviewed_head,
    start_queue,
    storage,
    store,
    takeover,
    when_free,
)
from kraft import harness as harness_mod
from kraft import progress as progress_mod
from kraft.adapters import forge as forge_mod
from kraft.adapters.forge.git import PUSHED_REFS
from kraft.api import api_router, deps, item_ids, perimeter
from kraft.api.routes import board, search
from kraft.api.routes.search import OpenDocument
from kraft.config import git_read
from kraft.executor import dispatch, gates, stops, walk
from kraft.executor import slices as slices_mod
from kraft.policy import NO_CAP, PolicyError
from kraft.remote import runs as remote_runs
from kraft.templates.forks import ChainPath, PathError, override_record
from kraft.templates.models import (
    PATH_SEPARATOR,
    AgentTask,
    GateNode,
    pipeline_variable,
    resolve_reads,
)
from kraft.templates.retry import (
    AGENT_TASK_FIELDS,
    RetryOverrideError,
    validate_retry_override,
)
from kraft.vocab import (
    ENDED,
    HOLDS_SLOT,
    RUNNING,
    ChainEvent,
    EscalationEvent,
    ForgeEvent,
    GateEvent,
    LimitEvent,
    StopKind,
    Verb,
    WorkItemEvent,
    WorkItemStatus,
    admitting,
)
from kraft.worker import backends, reattach

logger = logging.getLogger(__name__)


class Retry(BaseModel):
    steer: str | None = None
    #: What to rerun, by canonical path: `node`, `node.step` or
    #: `node.step.task`. Absent, the node the item stopped on.
    path: str | None = None
    #: Rerun the whole chain from its first node instead
    #: (`work-item-restart-reruns-the-complete-chain`).
    restart: bool = False
    #: Task fields to change for the retried task, and the retried scope's
    #: policy (`retry-overrides-are-policy-bounded`), validated against the
    #: chain and its policy bounds before anything forks.
    task_config: dict[str, Any] | None = None
    policy: dict[str, Any] | None = None
    #: Replace the sandbox frozen in the item's snapshot with the one
    #: `repos.yaml` gives now, before the retry (Kraft-ajzx7). A person's
    #: call only: a worker or an assistant cannot widen its own sandbox.
    sandbox_from_config: bool = False


class Skip(BaseModel):
    note: str | None = None
    #: What to skip, by canonical path: the node the item stands on, or a
    #: `node.step` or `node.step.task` inside it. Absent, the current node or
    #: pending gate.
    path: str | None = None
    #: The head the person was shown at the final gate, as `kraft view show`
    #: printed it (`kraft.reviewed_head.token`). Other nodes need none.
    head: str | None = None


class Progress(BaseModel):
    #: the N of the plan's `## Task N` heading the agent is starting
    task: int


class MrLabels(BaseModel):
    labels: list[str]


class CiRerun(BaseModel):
    #: What the repair saw: a job that died before any check of the code ran.
    reason: str


class Takeover(BaseModel):
    #: The `kraft item takeover` CLI's own process, which holds the lock.
    pid: int
    pid_start_time: float


class TakeoverAgent(BaseModel):
    #: The takeover's token: `session_id` of the begin answer. The write lands only on the
    #: lock that handed it out.
    session_id: str
    #: Absent with `pid_start_time`: the agent is about to start. Both given: its process.
    pid: int | None = None
    pid_start_time: float | None = None


class Steer(BaseModel):
    text: str


class Unblock(BaseModel):
    #: Drop only this dependency. Absent, every one the item still waits on.
    dependency: str | None = None


class Resume(BaseModel):
    #: Reaches every paused agent task (`steer-defaults-to-all-paused-agent-tasks`).
    steer: str | None = None
    #: Individual steers for paused agent tasks, by canonical task path; each
    #: wins over `steer` for the task it names.
    steers: dict[str, str] = {}


class EndWorkItem(BaseModel):
    #: Required (`manual-*-is-an-explicit-work-item-terminal-action`): recorded
    #: on the audit event.
    reason: str


class AbandonWorkItem(BaseModel):
    #: Why the item is being dropped. Optional, so a caller from before reasons
    #: were kept still abandons; the CLI asks for one in a terminal.
    reason: str = ""


class CompleteWorkItem(EndWorkItem):
    #: Close the item's beads as a walked completion would. Off by default.
    close_beads: bool = False


class CancelWorkItem(EndWorkItem):
    #: Close the item's open merge request on the forge once cancel has ended
    #: it (B4). Off by default -- cancel never touches the forge on its own.
    #: `/complete` does not take this: a completed item's MR is the one the
    #: walk's own `merge` node already landed or left open on purpose.
    close_mr: bool = False


class Escalate(BaseModel):
    message: str
    new_thread: bool = False


def _decided_by_caller(request: Request) -> str:
    from kraft.api.routes.gates import _decided_by  # local: it imports this module

    return _decided_by(request)


def refuse_unjoined(st, row, what: str) -> None:
    """409 while `row` is a parent whose slice group has forked and not joined,
    naming the children not ended: `what` is the door that would move past the
    group (a skip, a complete, a rewind behind it)."""
    if not store.group_unjoined(row):
        return
    ids = [c["id"] for c in slices_mod.unended_children(st.db, row["id"])]
    left = f"; its slices {', '.join(ids)} have not ended" if ids else ""
    raise HTTPException(
        409,
        f"{what} is refused while this item's slices are unjoined{left}. End or drop each "
        "slice first (or abandon this item), then the join runs on its own",
    )


def all_dropped(st, row) -> bool:
    """True when the join has begun and every slice of the generation was dropped:
    it stopped for a person, and has nothing to replay however often it is retried."""
    state = st.db.read(lambda c: store.group_state(c, row["id"]))
    if state is None or state.phase != "joining":
        return False
    children = st.db.read(lambda c: store.children_of(c, row["id"], state.generation))
    return bool(children) and not any(c["status"] == WorkItemStatus.COMPLETED for c in children)


def refuse_all_dropped() -> None:
    """A join with nothing to replay stops for a person; retrying changes nothing."""
    raise HTTPException(
        409,
        "every slice was dropped, so a retry has nothing to join: send the plan back "
        "with a retry from the plan node, which builds the slices again, or abandon this item",
    )


def refuse_alone(row, what: str) -> None:
    """A slice's child is archived and restored with its parent, never alone."""
    if store.is_child(row):
        raise HTTPException(
            409,
            f"this item is a slice of {row['parent_id']}: it is {what} with its parent, "
            "not on its own",
        )


def refuse_unapproved_one_off(row) -> None:
    """409 for an item whose one-off chain holds custom content no one approved."""
    if store.one_off_unapproved(row):
        raise HTTPException(
            409,
            "this item's one-off chain has custom content no one has approved: a person "
            "reviews it in the web UI, on a computer or a phone, then starts it",
        )


def chain_or_409(row):
    """The item's frozen chain, for a door that walks it. A legacy row has
    none: `walk.chain_of` would raise LookupError and the route would 500, so
    this refuses with 409 instead."""
    chain = store.materialized_chain_of(row)
    if chain is None:
        raise HTTPException(409, "this work item has no materialized chain to act on")
    return chain


#: The routes' seam: tests stub this name to record what a door signals.
_terminate = reattach.interrupt_group
#: A skip's refusal when something else (a retry, most often) moved the item's
#: status after the skip read it: sending the skip again would act on that.
TAKEN_FIRST = "a retry or another action took the item first; look at it again before skipping"


def _kill_orphans_under(worktree: Path) -> list[int]:
    """SIGTERM any process whose cwd sits inside the worktree, before it is deleted.

    Abandon only stops sessions Kraft itself launched (`_terminate`, via
    `pause`'s own path). A server or other long-lived process an agent started
    by hand from inside the worktree — `just dev`, most often — is invisible to
    that path and outlives the directory removal, still listening on its port
    with an interpreter whose `.venv` no longer exists (Kraft-ugm6). Matched by
    cwd rather than command line: cheap, exact, and does not require guessing
    at argv shapes.

    Best-effort, like the removal beside it: a `psutil` per-process call can
    race the process exiting mid-scan, and a process that ignores SIGTERM
    (Kraft-9oab) is a separate problem this does not try to solve.
    """
    worktree = worktree.resolve()
    killed = []
    for proc in psutil.process_iter(["pid"]):
        try:
            cwd = proc.cwd()
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
        if not cwd:
            continue
        try:
            under = Path(cwd).resolve().is_relative_to(worktree)
        except OSError:
            continue
        if not under:
            continue
        try:
            proc.terminate()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
        killed.append(proc.pid)
    return killed


async def _stop_live_sessions(
    st, wid: str, *, pause_item: bool = True, gate: str | None = None, status: str | None = None
) -> list[str]:
    """Pause and SIGTERM every session running on the item's current node.

    The one thing that can be live on an `awaiting_gate`/`needs_human` item a
    human is about to act on: a gate's own `auto_escalate` review
    (`approve_gate`/`reject_gate`, below) or a `needs_human` stop's own
    `auto_escalate_stuck` escalation turn (`retry_work_item`'s
    non-self-retry branch) (Kraft-vyk8). Same ordering as `pause_work_item`:
    the sessions are marked `paused` in the DB *before* they are signalled,
    so the dying subprocess's exit handler reads the already-updated row
    instead of resolving as a crash. A no-op, returning `[]`, when nothing is
    running on this node -- the common case at both call sites, since most
    gates and stops have nothing auto-dispatched onto them at all.

    `gate` (a gate door's) pauses the item only while that gate still waits,
    checked in the pause's own write: a retry whose claim landed first closed
    the gate, and a pause over it would leave the retry's re-run `paused`. The
    sessions are still stopped then, without the item (the retry stops a
    gate's reviewer only when no walk is behind it), and the door is refused.
    `status` (a skip's, which can pass a gate never requested) does the same
    while the item's status is still the one the door read.
    """
    sessions = st.db.read(lambda c: store.running_sessions_for_node(c, wid))
    ids = [s["id"] for s in sessions]
    overtaken = False
    if ids:
        if pause_item:

            def pause(c) -> bool:
                now = c.execute("SELECT status FROM work_items WHERE id = ?", (wid,)).fetchone()
                if (gate is not None and store.gate_waiting(c, wid) != gate) or (
                    status is not None and now["status"] != status
                ):
                    for sid in ids:
                        store.stop_escalation_session(c, wid, sid)
                    return False
                store.pause_work_item(c, wid, ids)
                return True

            overtaken = not await st.db.write(pause)
        else:
            # `retry` stops the turn without moving the item: it goes on to
            # claim the item out of `needs_human` itself, and a status left
            # at `paused` fails that claim ("work item is not stopped").
            # `stop_escalation_session` is exactly that, per-session half of
            # `pause_work_item` minus the work_items UPDATE.
            for sid in ids:
                await st.db.write(lambda c, sid=sid: store.stop_escalation_session(c, wid, sid))
        for s in sessions:
            _terminate(s["pid"], started=s["pid_start_time"])
    if overtaken:
        raise HTTPException(409, f"gate {gate!r} is not pending" if gate else TAKEN_FIRST)
    if pause_item:
        # One a restart adopted still closes, syncs and sweeps once its process
        # ends. A refusal here leaves the item paused, as `_moved_under_refusal`
        # does. The retry waits itself, once it has cancelled the walk too.
        await deps.refuse_while_a_stopped_session_exits(st, wid)
    return ids


def _moved_under_refusal(
    st, wid: str, gate: str, stopped: list[str], tips, *, verb: str = "approve"
) -> None:
    """Refuse a person's approval or skip of the final gate (`tips` not None:
    what it would pin, `kraft.reviewed_head`) when an agent it just stopped
    (`stopped`: a reviewer, a reply, an escalation turn) may have moved the
    branch since it started: its start tips are not these, or it recorded
    none. The agent is stopped and the item paused, so a second look's
    decision pins what the person saw. An agent that moved nothing costs no
    second look."""
    if not stopped or tips is None or not reviewed_head.moved_under(st.db, wid, stopped, tips):
        return
    raise HTTPException(
        409,
        f"an agent was still at work on this item at gate {gate!r}, and the branch may have "
        f"changed since it started; it is stopped and the item paused: look at it again, "
        f"then {verb}",
    )


def _short_head(head: str | None) -> str:
    """A head token as a person reads it in a refusal."""
    if not head:
        return "unreadable"
    return head[:19] if head.startswith("sha256:") else head[:12]


def head_refusal(
    st, row, gate: str | None, head: str | None, *, verb: str = "approving"
) -> str | None:
    """Why a person's approval or skip of `gate` may not go on before it stops
    anything: at the final gate, a branch tip Kraft cannot read, or no `head`
    to say which one was reviewed (`kraft.reviewed_head.token`). None for any
    other gate. Checked before a live agent is stopped, so a client's mistake
    costs nothing."""
    tips = reviewed_head.pin_for(st.db, row, gate, inplace.item_folder(st.run_dirs, row))
    if tips is None:
        return None
    done = "approved" if verb == "approving" else "skipped"
    if unreadable := next((path for path, tip in tips.items() if tip is None), None):
        return (
            f"Kraft cannot read the branch tip of {unreadable}; nothing can be {done} until it can"
        )
    if behind := reviewed_head.unpushed(tips, store.branch_for(row)):
        # A commit after Kraft's last push (Kraft-i1qvf): the merge request and
        # its CI never saw this head, so a review of it is not one of them.
        node = st.db.read(lambda c: reviewed_head.last_push_node(c, row))
        retry = f"kraft item retry {row['id']}" + (f" --path {node}" if node else "")
        return (
            f"the final review can't be {done} on {_short_head(behind['current'])}: Kraft "
            f"last pushed {_short_head(behind['pushed'])}, so the merge request and its CI "
            f"never saw this head. Run `{retry}` to push it, or reject the review"
        )
    if not head:
        return (
            f"{verb} the final review needs the head you reviewed: "
            "read it with `kraft view show` and pass `--head`"
        )
    return None


def head_moved_refusal(tips, head: str | None) -> str | None:
    """Why a decision naming `head` may not pin `tips`, as read once the
    stop is done: the branch is not the one the person was shown. None when
    it is, or for a gate that pins nothing (`tips` None)."""
    if tips is None or reviewed_head.token(tips) == head:
        return None
    return (
        f"the branch moved since you looked: you reviewed {_short_head(head)}, "
        f"it is now {_short_head(reviewed_head.token(tips))}; look again"
    )


def _forget_sandbox(run_dirs, worktree: Path, wid: str) -> None:
    """Drop what a sandboxed item kept beside its worktree (its code store,
    and the home its agent CLIs wrote caches and chats into), before the
    worktree goes."""
    for backend in backends.every():
        backend.release(run_dirs, worktree, wid)
    if (runs := remote_runs.current()) is not None:
        runs.forget_soon(wid)  # the copy a machine kept of it


def _unpushed_commits(repo: Path, branch: str) -> int | None:
    """How many of `branch`'s commits only `branch` holds in `repo`: on no
    other local branch (the base it merged into, say), no remote-tracking
    branch, no tag, and not in what Kraft last pushed of any branch
    (`forge.git.push`'s record, which still has a squash-merged branch the
    forge has since deleted). 0 for a branch `repo` does not have; None when
    git cannot say, which the caller treats as unpushed."""
    ref = f"refs/heads/{branch}"
    if not git_read(repo, "rev-parse", "--verify", "--quiet", ref, expected_failure=True):
        return 0
    count = git_read(
        repo,
        "rev-list",
        "--count",
        ref,
        "--not",
        f"--exclude={branch}",
        "--branches",
        "--remotes",
        "--tags",
        f"--glob={PUSHED_REFS}/*",
    )
    return int(count) if count and count.isdigit() else None


def _branches_to_keep(repo: Path, branch: str, members: list[Path]) -> dict[str, int]:
    """Archive's guard: each repository (`repo`, then each of `members`) whose
    copy of `branch` holds commits nothing else does, with how many. Archive
    leaves the branch there instead of deleting it with the worktree: an item
    cancelled before it pushed has its work on that branch alone, and the
    auto-archive poller reaches it with nobody watching. A count git could
    not read keeps the branch too, counted as one."""
    kept = {}
    for where in [repo, *(m for m in members if m.is_dir())]:
        count = _unpushed_commits(where, branch)
        if count != 0:
            kept[str(where)] = count or 1
    return kept


def _rescue_detached_head(repo: Path, worktree: Path, wid: str) -> dict:
    """Archive's guard for the commits no branch has: the worktree's HEAD,
    when it is detached and holds commits on no branch, remote-tracking
    branch or tag and not in what Kraft pushed. Those are named
    `kraft/rescued/<wid>` in `repo` before the worktree goes, and returned
    as `rescued_branch` and `rescued_commits`; nothing to rescue is {}.

    A rescue git refuses (a sandboxed item's repository may not have the
    commits at all) returns `worktree_kept` with the reason instead: the
    worktree is then the only copy, and archive must leave it.

    A repository moved or deleted since has no commits to name here, and no
    directory to run git in: nothing to rescue."""
    if not worktree.is_dir() or not repo.is_dir():
        return {}
    if git_read(worktree, "symbolic-ref", "-q", "HEAD", expected_failure=True):
        return {}
    head = git_read(worktree, "rev-parse", "--verify", "--quiet", "HEAD", expected_failure=True)
    if not head:
        return {}
    count = git_read(
        repo,
        "rev-list",
        "--count",
        head,
        "--not",
        "--branches",
        "--remotes",
        "--tags",
        f"--glob={PUSHED_REFS}/*",
    )
    if count == "0":
        return {}
    name = f"kraft/rescued/{wid}"
    done = subprocess.run(
        ["git", "update-ref", f"refs/heads/{name}", head],
        cwd=repo,
        capture_output=True,
        text=True,
    )
    if done.returncode != 0:
        reason = done.stderr.strip() or f"git update-ref exited {done.returncode}"
        logger.warning("archive %s: could not keep detached HEAD %s: %s", wid, head, reason)
        return {"worktree_kept": f"rescue failed: {reason}"}
    return {
        "rescued_branch": name,
        "rescued_commits": int(count) if count and count.isdigit() else 1,
    }


async def _remove_worktree(
    repo: Path,
    worktree: Path,
    branch: str,
    wid: str,
    members: list[Path] | None = None,
    *,
    keep_branch_in: frozenset[str] = frozenset(),
) -> dict:
    """Reclaim the worktree and its branch, and the same in each of `members`
    -- the connected repositories its workspace members were checked out
    from (`builtins.member_repositories`, Kraft-ju36l).

    `keep_branch_in` names repositories (by path, `_branches_to_keep`'s keys)
    whose branch, and Kraft's record of pushing it, stay: only their
    worktree goes.

    Takes the branch rather than the work item id: the name is stored on the
    row now, and rebuilding it here would be a second derivation that can
    disagree with the one git actually created (Kraft-nhps).

    Best-effort: the row is already abandoned by the time this runs, and a git
    failure here must not leave the item in a state the board cannot show. The
    prune is between the two because a directory removed out from under git
    leaves an administrative entry that makes the branch delete fail --
    removing the root removes each member's directory with it, so a member
    repository is pruned the same way. Only the root's outcome is returned,
    as `worktree_removed`.

    A repository moved or deleted since leaves git nowhere to run: the
    worktree directory is removed directly instead, since its `.git` link
    points into the missing repository and nothing else could ever reclaim
    it, and the answer names the path as `repo_missing`. Its branch, if the
    repository was only moved, stays there.
    """
    # Lockfiles a server killed mid-rebase left set aside, under the run dir.
    await asyncio.to_thread(shutil.rmtree, builtins_mod.set_aside_dir(worktree), ignore_errors=True)
    if not repo.is_dir():
        logger.warning(
            "abandon %s: repository %s is gone; removing the worktree directory itself",
            branch,
            repo,
        )
        existed = worktree.exists()
        await asyncio.to_thread(shutil.rmtree, worktree, ignore_errors=True)
        await _remove_members(members, branch, keep_branch_in)
        return {
            "worktree_removed": existed and not worktree.exists(),
            "repo_missing": str(repo),
        }
    ok = True
    steps = [
        ["git", "worktree", "remove", "--force", str(worktree)],
        ["git", "worktree", "prune"],
    ]
    if str(repo) not in keep_branch_in:
        steps += [
            ["git", "branch", "-D", branch],
            # What Kraft last pushed of it (`forge.git.push`); absent is fine.
            ["git", "update-ref", "-d", f"{PUSHED_REFS}/{branch}"],
        ]
    for args in steps:
        try:
            done = await asyncio.to_thread(
                subprocess.run, args, cwd=repo, capture_output=True, text=True
            )
        except OSError as exc:
            logger.warning("abandon %s: %s failed: %s", branch, args[1], exc)
            ok = False
            continue
        if done.returncode != 0:
            logger.warning("abandon %s: %s failed: %s", branch, args[1], done.stderr.strip())
            ok = False
    await _remove_members(members, branch, keep_branch_in)
    # The review flow's per-attempt refs (node_runs.pin_ref) die with the branch.
    await asyncio.to_thread(node_runs.drop_refs, repo, wid)
    return {"worktree_removed": ok}


async def _remove_members(
    members: list[Path] | None, branch: str, keep_branch_in: frozenset[str]
) -> None:
    for member in members or []:
        # Best-effort per member, like the rest: a member repository moved or
        # deleted since must not keep the refs and attachments below alive.
        if not member.is_dir():
            logger.warning("abandon %s: member repository %s is gone", branch, member)
            continue
        try:
            await _remove_member_branch(member, branch, keep=str(member) in keep_branch_in)
        except OSError as exc:
            logger.warning("abandon %s in %s: %s", branch, member, exc)


async def _remove_member_branch(member: Path, branch: str, *, keep: bool = False) -> None:
    """Prune `member`'s stale worktree entry and delete `branch` there, and
    Kraft's record of pushing it -- unless `keep`, when only the prune runs."""
    await asyncio.to_thread(
        subprocess.run, ["git", "worktree", "prune"], cwd=member, capture_output=True
    )
    if keep:
        return
    ref = f"refs/heads/{branch}"
    if git_read(member, "rev-parse", "--verify", "--quiet", ref, expected_failure=True):
        done = await asyncio.to_thread(
            subprocess.run,
            ["git", "branch", "-D", branch],
            cwd=member,
            capture_output=True,
            text=True,
        )
        if done.returncode != 0:
            logger.warning("abandon %s in %s: %s", branch, member, done.stderr.strip())
    await asyncio.to_thread(
        subprocess.run,
        ["git", "update-ref", "-d", f"{PUSHED_REFS}/{branch}"],
        cwd=member,
        capture_output=True,
    )


def _connected_members(st, row) -> list[Path]:
    """`row`'s members' connected repositories, read before its worktree goes."""
    connected = builtins_mod.member_repositories(row, deps.launch(st, row["repo"]).repositories)
    return [m for m in connected.values() if m is not None]


# Kraft-x85; reaping what else ran in the worktree: Kraft-ugm6.
@api_router.post("/work-items/{wid}/abandon")
async def abandon_work_item(wid: str, request: Request, body: AbandonWorkItem | None = None):
    """Terminal state plus worktree and branch reclaim, a cancelled item's
    included.

    Refuses while the item is active rather than killing its sessions itself:
    `pause` already owns stopping an attempt, and doing both here would leave
    two places that know how to terminate an agent. That only covers sessions
    Kraft itself launched, though, so anything else started from inside the
    worktree is reaped separately, right before the worktree goes.
    """
    st = request.app.state
    deps.forbid_self_action(st, request, wid)
    await deps.refuse_if_taken_over(st, wid)
    row = deps._work_item_row(st, wid)
    reason = (body.reason if body else "").strip() or None
    if row["status"] not in admitting(Verb.ABANDON):
        raise HTTPException(409, "work item is active; pause it before abandoning")
    if store.group_unjoined(row):
        await _end_family(request, row, "abandon", reason or "the parent was abandoned")
    # Sessions a restart adopted, still leaving: not into what goes.
    await deps.end_adopted(st, wid)
    # An already-abandoned item is a cancelled one (cancel stores `abandoned`
    # and keeps everything) or a second call: either way it is reclaimed
    # again, without a second `work_item_abandoned`. A second call finds
    # nothing left and answers `worktree_removed: false`.
    in_place = inplace.is_in_place(row)
    if in_place:
        # The person's checkout: nothing of theirs in it is killed or removed.
        # Kraft's own sessions (an escalation, a reply) stop, found by their
        # recorded pids, never by a cwd that may be the person's. Before the
        # write, so the event says whether the branch stayed.
        for s in st.db.read(lambda c: store.live_sessions(c, wid)):
            await st.db.write(lambda c, sid=s["id"]: store.stop_escalation_session(c, wid, sid))
            _terminate(s["pid"], started=s["pid_start_time"])
        removed = {"worktree_removed": False, "in_place": True}
        removed |= await asyncio.to_thread(
            inplace.drop_branch, Path(row["repo"]), store.branch_for(row), wid, keep=False
        )
    if row["status"] != WorkItemStatus.ABANDONED:
        kept = removed["branch_kept"] if in_place else None
        await st.db.write(lambda c: store.abandon_work_item(c, wid, reason, branch_kept=kept))
        await executor.settle_beads_on_abandon(row, deps.bd_cwd(), reason)
    if not in_place:
        worktree = st.run_dirs.worktrees / wid
        killed = await asyncio.to_thread(_kill_orphans_under, worktree)
        if killed:
            logger.warning("abandon %s: killed orphaned process(es) %s under worktree", wid, killed)
        await asyncio.to_thread(_forget_sandbox, st.run_dirs, worktree, wid)
        removed = await _remove_worktree(
            Path(row["repo"]), worktree, store.branch_for(row), wid, _connected_members(st, row)
        )
        if not worktree.exists():
            storage.forget(st, wid)
    # Best-effort, like the worktree removal beside it: the row is already
    # abandoned, and a failure to delete a directory must not leave the item in
    # a state the board cannot show. In a thread: a large folder must not hold
    # the event loop.
    await asyncio.to_thread(_remove_item_files, st.run_dirs, wid)
    storage.forget_documents(st, wid)
    storage.forget_outputs(st, wid)
    return {"id": wid, "status": "abandoned", **removed}


def _remove_item_files(run_dirs, wid: str) -> None:
    """An abandoned item's own folder and an older item's attachment copies
    (`item_paths.remove_tree`: no link followed, so a link a worker planted
    in `docs/` or the sandbox home is removed, never what it points at, and a
    read-only folder a tool left, such as a Go module cache, is removed
    too)."""
    item_paths.remove_tree(item_paths.item_dir(run_dirs, wid))
    item_paths.remove_tree(item_paths.filed_dirs(run_dirs, wid)[1])


def _archive_lock(st) -> asyncio.Lock:
    """One archive at a time. Made on first use: the stand-in apps the poller
    tests build have no lifespan to make it in."""
    lock = getattr(st, "_archive_lock", None)
    if lock is None:
        lock = st._archive_lock = asyncio.Lock()
    return lock


async def _archive_one(app, row, by: str, *, reason: str | None = None) -> dict:
    """Shared by the archive route, `archive.poller` and `storage.tick`: reclaim the
    worktree the way `abandon_work_item` does, then flip the row. Returns
    `worktree_removed` (a completed item usually still has one; an
    already-abandoned item does not, and `_remove_worktree`'s git calls fail
    best-effort in that case, same as a second `abandon` call today), plus
    `kept_branch` and `unpushed_commits` when the branch stayed.

    Unlike abandon, archive never deletes commits: a branch with commits
    nothing else holds stays (`_branches_to_keep`), a detached HEAD's get a
    branch of their own (`_rescue_detached_head`), and the attachment copies
    stay too, which "Duplicate as new item" re-snapshots from. Uncommitted
    changes in the worktree go with it.
    """
    st = app.state
    wid = row["id"]
    # The age poller, the storage poller and the route can all hold one row.
    async with _archive_lock(st):
        current = st.db.read(
            lambda c: c.execute(
                "SELECT archived_at, archived_by FROM work_items WHERE id = ?", (wid,)
            ).fetchone()
        )
        if current is None or current["archived_at"]:
            # `archived_by` so the route answers who did archive it, not "you".
            return {"worktree_removed": False, "archived_by": current and current["archived_by"]}
        # Sessions a restart adopted, still leaving: not into what goes.
        await deps.end_adopted(st, wid)
        repo, branch = Path(row["repo"]), store.branch_for(row)
        members = _connected_members(st, row)
        in_place = inplace.is_in_place(row)
        worktree = st.run_dirs.worktrees / wid
        kept = await asyncio.to_thread(_branches_to_keep, repo, branch, members)
        extra = {"kept_branch": branch, "unpushed_commits": sum(kept.values())} if kept else {}
        if in_place:  # before the write, so the event says whether the branch stayed
            dropped = await asyncio.to_thread(
                inplace.drop_branch, repo, branch, wid, keep=bool(kept)
            )
            if dropped["branch_kept"] is not None:
                extra["branch_kept"] = dropped["branch_kept"]
        else:  # an in-place checkout's HEAD is the person's, not the item's
            extra |= await asyncio.to_thread(_rescue_detached_head, repo, worktree, wid)
        await st.db.write(lambda c: store.archive_work_item(c, wid, by, reason=reason, **extra))
        # Archiving keeps an item's logs, results and documents, but not its step outputs: a
        # task wrote them for a reader that will not run again. Ahead of the early returns
        # below, so an in-place item's and one whose worktree stayed are freed too.
        await asyncio.to_thread(item_paths.remove_tree, item_paths.outputs_dir(st.run_dirs, wid))
        storage.forget_outputs(st, wid)
        if in_place:
            return {"worktree_removed": False, "in_place": True, **dropped, **extra}
        for where, count in kept.items():
            logger.info(
                "archive %s kept branch %s in %s: %d unpushed commit(s)", wid, branch, where, count
            )
        if "worktree_kept" in extra:
            # The rescue failed, so the worktree (and a sandbox's ref store beside
            # it) holds the only copy of those commits: archived, but left whole.
            return {"worktree_removed": False, **extra}
        killed = await asyncio.to_thread(_kill_orphans_under, worktree)
        if killed:
            logger.warning("archive %s: killed orphaned process(es) %s under worktree", wid, killed)
        await asyncio.to_thread(_forget_sandbox, st.run_dirs, worktree, wid)
        removed = await _remove_worktree(
            repo, worktree, branch, wid, members, keep_branch_in=frozenset(kept)
        )
        # The directory, not `worktree_removed`: that flag also goes False when the
        # worktree went but deleting its branch or a ref failed (`_remove_worktree`).
        if not worktree.exists():
            storage.forget(st, wid)
        return {**removed, **extra}


# UI v2 · 03.
@api_router.post("/work-items/{wid}/archive")
async def archive_work_item(wid: str, request: Request):
    """Archive a completed/abandoned item: "Ended as" keeps
    reading completed/abandoned -- only `archived_at`/`archived_by` change.
    The answer carries `kept_branch` and `unpushed_commits` when the branch
    stayed because it holds commits nothing else does."""
    st = request.app.state
    row = deps._work_item_row(st, wid)
    if row["status"] not in admitting(Verb.ARCHIVE):
        raise HTTPException(409, "only a completed or abandoned item can be archived")
    refuse_alone(row, "archived")
    if row["archived_at"]:
        # Archived alone (the auto-archive poller's) before its slices were:
        # they still go with it.
        result = {"worktree_removed": False}
        by = row["archived_by"]
    else:
        result = await _archive_one(request.app, row, "you")
        by = "you"
    for child in st.db.read(lambda c: store.children_of(c, wid, every_generation=True)):
        if not child["archived_at"] and child["status"] in admitting(Verb.ARCHIVE):
            await _archive_one(request.app, child, "you")
    return {"id": wid, "archived_by": by, **result}


# UI v2 · 03.
@api_router.post("/work-items/{wid}/restore")
async def restore_work_item(wid: str, request: Request):
    """Put an archived item back under Done."""
    st = request.app.state
    row = deps._work_item_row(st, wid)
    if not row["archived_at"]:
        raise HTTPException(409, "work item is not archived")
    refuse_alone(row, "restored")
    await st.db.write(lambda c: store.restore_work_item(c, wid))
    for child in st.db.read(lambda c: store.children_of(c, wid, every_generation=True)):
        if child["archived_at"]:
            await st.db.write(lambda c, cid=child["id"]: store.restore_work_item(c, cid))
    return {"id": wid, "status": row["status"]}


class Bulk(BaseModel):
    action: Literal["pause", "cancel", "archive", "restore"]
    ids: Annotated[list[str], Field(min_length=1, max_length=200)]
    #: Required when `action` is `cancel` (`EndWorkItem.reason`'s own rule);
    #: unused by the other three.
    reason: str | None = None


# B9.
@api_router.post("/work-items/bulk")
async def bulk_work_items(body: Bulk, request: Request):
    """The single-item route each action already has, called once per id,
    in `ids` order, each in its own write -- a `/retry`-style all-or-nothing
    claim would need a new one of those per action, and nothing here asks for
    one. An id's `HTTPException` becomes a result rather than aborting the
    rest, same posture as a CI matrix: one leg's failure does not cancel its
    siblings. `cancel`'s reason is checked once, up front, so a request that
    cannot possibly succeed touches nothing (`EndWorkItem.reason` would
    otherwise answer the same 422 for the first id and silently skip it for
    the rest).

    An id may be the start of one (`store.match_work_item_ids`): its result
    names the whole id, and a start of several is its own failed result."""
    if body.action == "cancel" and not (body.reason or "").strip():
        raise HTTPException(422, "reason: cancel needs a non-blank reason")
    st = request.app.state
    results = []
    for given in body.ids:
        ids = st.db.read(lambda c, g=given: store.match_work_item_ids(c, g))
        if len(ids) > 1:
            results.append({"id": given, "ok": False, "error": item_ids.ambiguous(given, ids)})
            continue
        wid = ids[0] if ids else given
        results.append(await _bulk_one(request, wid, body.action, body.reason))
    return {"results": results}


async def _bulk_one(request: Request, wid: str, action: str, reason: str | None) -> dict:
    st = request.app.state
    try:
        if action == "pause":
            await pause_work_item(wid, request)
        elif action == "cancel":
            await cancel_work_item(wid, CancelWorkItem(reason=reason or ""), request)
        elif action == "archive":
            await archive_work_item(wid, request)
        else:
            await restore_work_item(wid, request)
    except HTTPException as exc:
        error = "not found" if exc.status_code == 404 else str(exc.detail)
        row = st.db.read(
            lambda c: c.execute("SELECT status FROM work_items WHERE id = ?", (wid,)).fetchone()
        )
        return {"id": wid, "ok": False, "error": error} | (
            {"status": row["status"]} if row is not None else {}
        )
    row = st.db.read(
        lambda c: c.execute("SELECT status FROM work_items WHERE id = ?", (wid,)).fetchone()
    )
    return {"id": wid, "ok": True, "status": row["status"] if row is not None else None}


#: What `pause` answers while the start queue is starting the item.
_STARTING = "work item is being started from the queue: pause it again in a moment"


# 02 §10.2.
@api_router.post("/work-items/{wid}/pause")
async def pause_work_item(wid: str, request: Request):
    """Stop the current node's running sessions.

    There is no stdin channel into a one-shot agent CLI, so pause and steer are
    one mechanism: kill this attempt, carry new context into the next one.
    """
    st = request.app.state
    deps.forbid_self_action(st, request, wid)
    row = deps._work_item_row(st, wid)
    # 'waiting' as well as 'active': a node parked on a pipeline is exactly the
    # thing a human most wants to stop, and it used to 409 (Kraft-tnak). There
    # is no session to signal in that state -- the wait is a row now -- so the
    # write below is the whole operation. 'rate_limited' too (R10b-01's
    # follow-up): the board offers Pause there, and nothing else stops the
    # poller relaunching it -- `store.pause_work_item` clears its `retry_at`.
    if row["status"] not in admitting(Verb.PAUSE):
        if wid in start_queue.starting(request.app) and row["status"] in (
            WorkItemStatus.PAUSED,
            WorkItemStatus.NEEDS_HUMAN,
        ):
            # Taken by the start queue and not yet claimed: the row reads paused
            # or needs_human, but it is about to run.
            raise HTTPException(409, _STARTING)
        raise HTTPException(409, f"work item is {row['status']}, not running")
    if row["status"] in (WorkItemStatus.QUEUED, WorkItemStatus.BLOCKED):
        # Nothing of it runs: pausing withdraws the start it asked for.
        if not await st.db.write(lambda c: store.dequeue_work_item(c, wid, why="paused")):
            # Something took it first: the scheduler, which is starting it, a
            # blocked item's abandoned dependency, or a write that superseded
            # the hold (`store._common._end_overtaken_holds`).
            raise HTTPException(
                409,
                _STARTING
                if wid in start_queue.starting(request.app)
                else "work item status changed; try again",
            )
        return {"id": wid, "paused_sessions": []}
    sessions = st.db.read(lambda c: store.running_sessions_for_node(c, wid))
    ids = [s["id"] for s in sessions]
    # mark first, then signal: the adapter checks the row when its child dies, and
    # a SIGTERM that lands before the row is paused would resolve as 'failed'
    await st.db.write(lambda c: store.pause_work_item(c, wid, ids))
    for s in sessions:
        _terminate(s["pid"], started=s["pid_start_time"])
    if store.group_unjoined(row):
        await slices_mod.pause_family(
            st.db, wid, by=_decided_by_caller(request), cancel=_family_cancel(request.app)
        )
    # Bounded (Kraft-c5ui): pause spawns nothing, so it would rather return
    # late than block the whole request on a git/forge call the old task
    # happens to be parked in -- the sessions above are already SIGTERM'd
    # either way.
    await deps.cancel(request.app, wid, timeout=deps.CANCEL_TIMEOUT)
    return {"id": wid, "paused_sessions": ids}


def _takeover_caller(st, request: Request, wid: str) -> None:
    """A takeover is a person's terminal on this machine: never a worker
    session, never a remote peer."""
    if not perimeter._client_is_local(request):
        raise HTTPException(403, "takeover runs on the machine Kraft runs on")
    deps.forbid_self_action(st, request, wid, escalation_may=False)


@api_router.post("/work-items/{wid}/takeover")
async def takeover_work_item(wid: str, body: Takeover, request: Request):
    """Take the lock a person's own agent session holds on a stopped item, and
    answer with the command to run. The CLI runs it on its terminal and ends the
    takeover with `DELETE`. The item's status does not change; no secret crosses:
    the answer is a command line, a folder, the ids and the extra environment."""
    st = request.app.state
    _takeover_caller(st, request, wid)
    row = deps._live_work_item_row(st, wid)
    try:
        prepared = await takeover.prepare(
            st.db,
            st.run_dirs,
            row,
            harness_mod.load(None),
            launch=deps.launch(st, row["repo"]),
            pid=body.pid,
            pid_start=body.pid_start_time,
            starting=start_queue.starting(request.app),
            walk_running=deps.task_is_live(request.app, wid),
            leaving=bool(deps.leaving(st, wid)),
        )
    except takeover.TakeoverRefused as exc:
        raise HTTPException(409, str(exc)) from exc
    return {
        "argv": prepared.argv,
        "cwd": prepared.cwd,
        "session_id": prepared.session_id,
        "resumed_from": prepared.resumed_from,
        "in_place": prepared.in_place,
        "agent": prepared.agent,
        "env": prepared.env,
        "warnings": prepared.warnings,
    }


@api_router.post("/work-items/{wid}/takeover/agent")
async def takeover_agent(wid: str, body: TakeoverAgent, request: Request):
    """Record the person's agent on the lock: first that it is about to start, then its
    own pid. A lock whose agent runs is not freed by the dead-lock sweep, so a CLI killed
    hard can't leave a worker free to resume a session the agent is still writing."""
    st = request.app.state
    _takeover_caller(st, request, wid)
    deps._work_item_row(st, wid)
    if (body.pid is None) != (body.pid_start_time is None):
        raise HTTPException(422, "pid and pid_start_time go together")

    def write(conn) -> bool:
        if body.pid is None:
            return store.mark_takeover_agent_starting(conn, wid, body.session_id)
        return store.set_takeover_agent_pid(
            conn, wid, body.session_id, pid=body.pid, pid_start=body.pid_start_time
        )

    if not await st.db.write(write):
        raise HTTPException(409, "this takeover is no longer held; nothing was recorded")
    return {"agent": "starting" if body.pid is None else "running"}


@api_router.delete("/work-items/{wid}/takeover")
async def end_takeover(wid: str, request: Request):
    """End the item's takeover: free it, and leave the person's session for the
    next `resume` to continue when one was written. Also the way out of a lock a
    crashed CLI left (`kraft item takeover ID --release`). Answers 200 with
    nothing recorded when no takeover holds the item, and 409 while the agent
    still runs."""
    st = request.app.state
    _takeover_caller(st, request, wid)
    deps._work_item_row(st, wid)
    try:
        released = await takeover.release(st.db, st.run_dirs, wid, harness_mod.load(None))
    except takeover.TakeoverRefused as exc:
        raise HTTPException(409, str(exc)) from exc
    return {
        "status": released.status,
        "recorded": released.recorded,
        "warnings": released.warnings,
        "in_place": released.in_place,
        "session_id": released.session_id,
    }


@api_router.post("/work-items/{wid}/unblock")
async def unblock_work_item(wid: str, request: Request, body: Unblock | None = None):
    """Stop the item coming after what it still waits on, or after the one
    dependency named. It starts nothing: a blocked item with nothing left to
    wait for is released by the scheduler's next pass (`kraft.start_queue`)."""
    st = request.app.state
    deps.forbid_self_action(st, request, wid)
    await deps.refuse_if_taken_over(st, wid)
    row = deps._live_work_item_row(st, wid)
    if row["status"] not in admitting(Verb.UNBLOCK):
        raise HTTPException(
            409,
            f"work item is {row['status']}: only a blocked or paused item's "
            "dependencies can be dropped",
        )
    only = body.dependency if body else None
    if only:
        # Named by the start of an id too, matched against this item's own
        # dependencies rather than every item.
        waits_on = st.db.read(lambda c: [d["id"] for d in store.dependencies_of(c, wid)])
        matched = store.match_ids(waits_on, only)
        if len(matched) > 1:
            raise HTTPException(409, item_ids.ambiguous(only, matched))
        only = matched[0] if matched else only
    dropped = await st.db.write(lambda c: store.drop_dependencies(c, wid, only))
    if only and not dropped:
        raise HTTPException(409, f"{only} is not one of this work item's dependencies")
    return {
        "id": wid,
        "dropped": dropped,
        "waiting_on": st.db.read(lambda c: store.unmet_dependencies(c, wid)),
    }


@api_router.post("/work-items/{wid}/progress")
async def report_progress(wid: str, body: Progress, request: Request):
    """The implementer saying which plan task it is starting. Recorded as a
    `plan_progress` event carrying everything a client needs to show it."""
    st = request.app.state
    row = deps._work_item_row(st, wid)
    node_id = progress_mod.active_implementation_node(row)
    if node_id is None:
        if progress_mod.chain_implementation_node(row) is None:
            raise HTTPException(
                409,
                "no implementing node was found in this chain (a node whose own steps "
                "hold an agent task with no `skill:`), so it has no plan progress",
            )
        raise HTTPException(409, "work item is not running its implementation node")
    if progress_mod.rework_run(st.db, row):
        # Kraft-hj2q9: no event, so no client rebuilds a task bar from one.
        raise HTTPException(
            409, "this run is rework after a gate rejection: it follows the note, not the plan"
        )
    worktree, in_place = inplace.item_folder(st.run_dirs, row), inplace.is_in_place(row)
    tasks = progress_mod.tasks_for(row, worktree, st.run_dirs, in_place=in_place)
    if not tasks:
        raise HTTPException(400, "this work item's plan has no '## Task N' headings")
    if not 1 <= body.task <= len(tasks):
        raise HTTPException(400, f"task must be between 1 and {len(tasks)}")
    payload = {
        "node_id": node_id,
        "task": body.task,
        "total": len(tasks),
        "title": tasks[body.task - 1][0],
    }
    await st.db.write(lambda c: events.append(c, wid, WorkItemEvent.PLAN_PROGRESS, payload))
    p = progress_mod.for_item(st.db, row, worktree, st.run_dirs, in_place=in_place)
    return {"id": wid, "progress": p.model_dump() if p else None}


def steer_reachable(row, node_id: str | None = None) -> bool:
    """Whether a Steer note given at `node_id` -- this item's current node by
    default -- could reach any agent task from there to the end of its chain.

    One entry point, so the `GET /work-items/{id}` field the UI hides a
    control on and the 409 the steer route raises cannot disagree. Answers off
    the item's frozen snapshot. Fails open (`True`) when the current node is
    not in its own chain, or when there is no current node at all -- an
    unmapped edge is not a reason to hide a control that may still work. A row
    with no snapshot was filed by the legacy loader and no V1 walk can run it,
    so nothing on it can ever read a note.
    """
    start_id = node_id if node_id is not None else row["current_node_id"]
    if start_id is None:
        return True
    v1 = store.materialized_chain_of(row)
    if v1 is None:
        return False
    reached = False
    for node in v1.chain.nodes:
        reached = reached or node.id == start_id
        if reached and any(isinstance(t.task, AgentTask) for t in node.tasks()):
            return True
    # Only "not reachable" when the node was actually found: an id that is
    # in no node of this chain takes the fail-open path.
    return not reached


def review_reachable(row) -> bool:
    """Whether review threads given now could be read by anything ahead: an
    agent task (working agents address them, reviewers judge against them)
    or a gate (it shows them, blocks on a must-fix, bounces or launches the
    reply agent). `steer_reachable` widened by gates; fails open the same way."""
    start_id = row["current_node_id"]
    if start_id is None:
        return True
    if store.materialized_chain_of(row) is None:
        # A legacy row: no V1 walk can run it, so nothing can read a thread --
        # the same answer `steer_reachable` gives. `executor.chain_of` would
        # raise LookupError here, and the route would 500 instead of 409.
        return False
    nodes = store.effective_nodes(executor.chain_of(row), store.node_overrides_of(row))
    reached = False
    for n in nodes:
        reached = reached or n.id == start_id
        if reached and (
            isinstance(n.node, GateNode)
            or any(
                isinstance(t.task, AgentTask)
                for s in (*n.steps, *(s for b in n.body for s in b.steps))
                for t in s.tasks
            )
        ):
            return True
    return not reached


def queued_refusal(row) -> str:
    """The 409 every door but pause, cancel and abandon gives a queued item."""
    return (
        "work item is queued for a free slot and starts on its own: "
        f"pause it to take it out of the queue (kraft item pause {row['id']})"
    )


async def slots_answer(st, wid: str) -> dict:
    """The `slots` a queued answer carries. With `storage`, and the item's
    `work_item_storage_held`, when the storage limit and not a busy slot is
    what holds it (`storage.holds`)."""
    limit = st.policy.max_concurrent if st.policy else 1
    slots = {"busy": st.db.read(store.active_count), "limit": limit}
    if storage.holds(st, wid):
        slots["storage"] = storage.figures(st)
        await st.db.write(
            lambda c: events.append(c, wid, WorkItemEvent.STORAGE_HELD, slots["storage"])
        )
    return slots


#: What `queued_answer` says when the item left the statuses its door queues from.
_NOT_QUEUEABLE = {
    "retry": "work item is not stopped",
    "escalate": "work item is not needs_human or paused",
    "reply": "work item is no longer at its gate",
}


async def queued_answer(
    request: Request, wid: str, verb: str, body, from_statuses, *, held_by: str | None = None
) -> dict:
    """Hold a start request that passed every check but capacity, or whose
    checkout the in-place item `held_by` is using, and answer for it.
    `kraft.start_queue` makes the same request again when a slot or the
    checkout frees, so `body` is saved as the caller sent it."""
    st = request.app.state
    queued = await st.db.write(
        lambda c: store.queue_work_item(
            c,
            wid,
            verb=verb,
            body=body.model_dump(mode="json", exclude_defaults=True),
            headers=deps.caller_headers(request),
            from_statuses=from_statuses,
            held_by=held_by,
        )
    )
    if not queued:
        raise HTTPException(409, _NOT_QUEUEABLE.get(verb, "work item is not paused"))
    held = st.db.read(lambda c: store.checkout_reason(c, held_by)) if held_by else {}
    return {
        "id": wid,
        "status": WorkItemStatus.QUEUED,
        "slots": await slots_answer(st, wid),
        **held,
    }


def checkout_refusal(st, wid: str) -> HTTPException | None:
    """The 409 for a door that cannot queue, when another in-place item is
    using this item's checkout."""
    holder = st.db.read(lambda c: store.checkout_holder(c, wid))
    if holder is None:
        return None
    title = st.db.read(lambda c: store.checkout_reason(c, holder))["held_by_title"]
    return HTTPException(409, f"the checkout is in use by {title}; try again when it stops")


async def continue_held(wid: str, body: dict, request: Request) -> None:
    """Kraft's own replay of a gate decision that waited for the checkout
    (`store.hold_for_checkout`): the walk from `body["node"]`, with the
    decision's steer (the item's pending one). Also an auto-intaken item's
    first start (`start`, no `node`): the walk from its cursor. Not a
    person's resume, so no run boundary. Queued again, for its place, while
    the slot or the checkout is still taken."""
    st = request.app.state
    row = deps._live_work_item_row(st, wid)
    refuse_unapproved_one_off(row)
    limit = st.policy.max_concurrent if st.policy else 1
    paused = [WorkItemStatus.PAUSED]
    if deps.task_is_live(request.app, wid):
        # Before the claim and the steer, as `resume` checks: a refusal after
        # them would spend the decision's steer on a walk that never ran.
        raise HTTPException(409, "a walk is already running for this work item")
    async with stops.claimed_or_stopped(
        st.db,
        wid,
        row["current_node_id"],
        reason=f"{'a held gate decision' if 'node' in body else 'a queued start'} claimed "
        "this item but could not start a walk",
        handed_off=lambda: deps.task_is_live(request.app, wid),
    ):
        if not await st.db.write(
            lambda c: store.claim_for_run(c, wid, from_statuses=paused, limit=limit)
        ):
            await st.db.write(
                lambda c: store.queue_work_item(
                    c,
                    wid,
                    verb="continue" if "node" in body else "start",
                    body=body,
                    headers={},
                    from_statuses=paused,
                    held_by=store.checkout_holder(c, wid),
                )
            )
            return
        nodes = store.effective_nodes(executor.chain_of(row), store.node_overrides_of(row))
        if body.get("approved"):
            from kraft.api.routes import gates as gates_route

            # As a direct approval: a clash or a refused checkout stops it.
            if (
                gates_route._before_any_push(nodes, body["node"])
                and inplace.item_folder(st.run_dirs, row).is_dir()
                and await gates_route._refresh_base_at_gate(request, wid, row, body["node"])
            ):
                return
        steer = await st.db.write(lambda c: store.take_steer(c, wid))
        try:
            deps.spawn(
                request.app,
                wid,
                deps.guard(
                    st.db,
                    wid,
                    executor.run(
                        st.db,
                        st.run_dirs,
                        work_item_id=wid,
                        bd_cwd=deps.bd_cwd(),
                        start_index=next(i for i, n in enumerate(nodes) if n.id == body["node"])
                        if "node" in body
                        else None,
                        policy=st.policy,
                        steer=steer,
                        steer_source=body.get("steer_source", "human"),
                        launch=deps.launch(st, row["repo"]),
                        on_approve=deps._on_approve(st),
                    ),
                ),
            )
        except deps.AlreadyRunning:
            raise HTTPException(409, "a walk is already running for this work item") from None


async def self_retry_held(wid: str, body: dict, request: Request) -> None:
    """Kraft's own replay of an escalation's self-retry that waited for the
    checkout: `executor.resume_after_escalation` again, from the same cursor,
    so the retry stays the agent's (counters kept, `escalated`) and its steer
    is not checked as a person's. It queues itself again if the checkout is
    taken by the time it claims."""
    st = request.app.state
    row = deps._live_work_item_row(st, wid)
    deps.spawn(
        request.app,
        wid,
        deps.guard(
            st.db,
            wid,
            executor.resume_after_escalation(
                st.db,
                st.run_dirs,
                work_item_id=wid,
                cursor=body["cursor"],
                policy=st.policy,
                launch=deps.launch(st, row["repo"]),
                bd_cwd=deps.bd_cwd(),
                on_approve=deps._on_approve(st),
            ),
        ),
    )


async def follow_up_held(wid: str, body: dict, request: Request) -> None:
    """Kraft's own agents at a stop, queued for the checkout as `follow_up`
    (`executor.follow_up`): the gate's reply and review, the stop's
    auto-escalation, as the walk that stopped would have run them."""
    st = request.app.state
    row = deps._live_work_item_row(st, wid)
    deps.spawn(
        request.app,
        wid,
        deps.guard(
            st.db,
            wid,
            executor.follow_up(
                st.db,
                st.run_dirs,
                work_item_id=wid,
                policy=st.policy,
                launch=deps.launch(st, row["repo"]),
                bd_cwd=deps.bd_cwd(),
                on_approve=deps._on_approve(st),
            ),
        ),
    )


def blocked_refusal(row) -> str:
    """The 409 every door but pause, cancel, abandon and unblock gives a
    blocked item."""
    return (
        "work item is blocked until the items it comes after complete, and starts "
        f"on its own: pause it to hold it (kraft item pause {row['id']}), or drop "
        f"them (kraft item unblock {row['id']})"
    )


async def blocked_answer(request: Request, wid: str, verb: str, body, from_statuses) -> dict | None:
    """Hold a start whose item comes after something unfinished, and answer for
    it. None when nothing is unmet: the door goes on to its capacity check.

    An abandoned dependency will never be met, so that start is refused: Kraft
    does not guess whether the work still makes sense without it."""
    st = request.app.state
    unmet = st.db.read(lambda c: store.unmet_dependencies(c, wid))
    if not unmet:
        return None
    dead = [d for d in unmet if d["status"] == WorkItemStatus.ABANDONED]
    if dead:
        names = ", ".join(f"{d['id']} ({d['title']})" for d in dead)
        raise HTTPException(
            409,
            f"work item comes after {names}, which was abandoned and will never complete: "
            f"drop it (kraft item unblock {wid}) or abandon this item",
        )
    blocked = await st.db.write(
        lambda c: store.block_work_item(
            c,
            wid,
            verb=verb,
            body=body.model_dump(mode="json", exclude_defaults=True),
            headers=deps.caller_headers(request),
            from_statuses=from_statuses,
        )
    )
    if not blocked:
        raise HTTPException(
            409, "work item is not stopped" if verb == "retry" else "work item is not paused"
        )
    return {"id": wid, "status": WorkItemStatus.BLOCKED, "waiting_on": unmet}


def held_refusal(row) -> str | None:
    """What a queued or blocked item answers a door that does not take it, or
    None in any other status."""
    if row["status"] == WorkItemStatus.QUEUED:
        return queued_refusal(row)
    if row["status"] == WorkItemStatus.BLOCKED:
        return blocked_refusal(row)
    return None


def _not_stopped(row) -> str:
    """The 409 a retry on an item that is not stopped gets. A paused one is
    told its way on, since Resume, not Retry, is what picks it up (R10b-01)."""
    if held := held_refusal(row):
        return held
    if row["status"] == WorkItemStatus.PAUSED:
        return "work item is paused, not stopped: resume it instead, or skip what it would run"
    return "work item is not stopped"


def not_paused(row, gate: str | None = None) -> str:
    """The 409 a steer or resume on an item that is not paused gets. A running
    one is told what to do (Ruling 183: a steer never reaches a running item),
    and so is one waiting for a person: at a `gate`, approve or reject it;
    stopped anywhere else, retry it, which takes a steer too (R11a)."""
    if held := held_refusal(row):
        return held
    if row["status"] in RUNNING:
        return f"work item is {row['status']}: it is running, so pause it first"
    if row["status"] == WorkItemStatus.NEEDS_HUMAN and gate is not None:
        return (
            f"work item is waiting at its {gate} gate, not paused: approve or reject it "
            f"(kraft item approve {row['id']}, or kraft item reject {row['id']} --note ...)"
        )
    if row["status"] == WorkItemStatus.NEEDS_HUMAN:
        return (
            "work item is needs_human, not paused: it stopped, so retry it instead "
            f"(kraft item retry {row['id']}, which takes --steer too)"
        )
    return f"work item is {row['status']}, not paused"


def paused_steer_refusal(db, row) -> str | None:
    """Why a steer given to this paused item would reach no agentic work, or
    None when an agent task of its node is paused to take it (Ruling 183,
    Kraft-5d3sy). A pause that stopped a subprocess or a CI wait has no agent
    task to resume with the text, and handing it to whichever agent runs next
    is not steering the work the operator stopped. An item filed paused and
    never started stopped nothing: its steer is a note to its first agent, as
    `steer_reachable` already fails open on no current node."""
    if row["current_node_id"] is None or executor.resume_steer(db, row, None, {}):
        return None
    return (
        f"no agent task is paused at node {row['current_node_id']!r}, and a steer reaches "
        "only an agent task a pause stopped; resume without one"
    )


def steerable(st, row) -> bool:
    """`GET /work-items/{id}`'s `steerable`: what the door this item's status
    offers would accept -- a paused item's own agent task, else (a retry or a
    needs_context answer) an agent task downstream (`steer_reachable`)."""
    if row["status"] == WorkItemStatus.PAUSED:
        return paused_steer_refusal(st.db, row) is None
    return steer_reachable(row)


@api_router.post("/work-items/{wid}/steer")
async def steer_work_item(wid: str, body: Steer, request: Request):
    """Send a note to the agent of a paused item or one that needs context, so its next run
    reads it."""
    st = request.app.state
    await deps.refuse_if_taken_over(st, wid)
    row = deps._live_work_item_row(st, wid)
    if row["status"] not in admitting(Verb.STEER) or (
        row["status"] == WorkItemStatus.NEEDS_HUMAN and not board._needs_context_stop(st, wid)
    ):
        raise HTTPException(409, not_paused(row, board._pending_gate(st, wid)))
    chain_or_409(row)  # no walk would ever read the note
    text = body.text.strip()
    if not text:
        raise HTTPException(400, "steer text is required")
    if row["status"] == WorkItemStatus.PAUSED and (why := paused_steer_refusal(st.db, row)):
        raise HTTPException(409, why)
    await st.db.write(lambda c: store.set_steer(c, wid, text))
    return {"id": wid, "steer": text}


@api_router.post("/work-items/{wid}/resume")
async def resume_work_item(wid: str, body: Resume, request: Request):
    """Relaunch the paused node, carrying the steer into the next agent launch."""
    when_free.refuse_if_claimed()
    st = request.app.state
    deps.forbid_self_action(st, request, wid)
    await deps.refuse_if_taken_over(st, wid)
    await deps.refuse_while_a_stopped_session_exits(st, wid)
    row = deps._live_work_item_row(st, wid)
    if row["current_node_id"] is None:
        # #1198: an agent does not start a person's item on a disabled repo.
        from kraft.api.routes.work_items import refuse_agent_on_disabled_repo  # imports this

        filed = store.materialized_chain_of(row)
        refuse_agent_on_disabled_repo(st, request, row["repo"], filed.target if filed else None)
    from_statuses = [
        s
        for s in admitting(Verb.RESUME)
        if s != WorkItemStatus.NEEDS_HUMAN
        or (row["status"] == WorkItemStatus.NEEDS_HUMAN and board._needs_context_stop(st, wid))
    ]
    if row["status"] not in from_statuses:
        # Same reason as retry: claim_for_run below still decides, but an item
        # that was never paused should hear that, not a complaint about its
        # steer text or a busy slot.
        raise HTTPException(409, not_paused(row, board._pending_gate(st, wid)))
    # Ahead of the claim: a walk spawned for a legacy row would raise in
    # `walk.chain_of` and `claimed_or_stopped` would stop it `needs_human`.
    chain_or_409(row)
    refuse_unapproved_one_off(row)
    running = escalate.escalation_running(st.db, wid)
    if running is not None:
        raise HTTPException(409, f"an escalation turn ({running}) is already running")
    # The one door that starts new work. Deliberately not on `approve` or
    # `retry`: those continue an item that is already underway, and refusing
    # them would strand a human mid-chain with no way to finish (Kraft-n2d).
    # `st.policy` can be None when policy.yaml is invalid (`st.invalid_policy`
    # non-empty) — fall back to the same "1" resume already used rather than
    # crash a path that used to degrade gracefully.
    limit = st.policy.max_concurrent if st.policy else 1
    # A pending gateless rewind (review threads anywhere §1) outranks the
    # paused node: the walk is about to jump to its target, not resume where
    # it stopped, so the typed steer's checks run against the target and
    # nothing paused is being steered.
    rewind = st.db.read(lambda c: store.pending_rewind(c, wid))
    steer_text = None
    if body.steer and body.steer.strip():
        steer_text = body.steer.strip()
        if rewind is not None:
            if not steer_reachable(row, rewind["target"]):
                raise HTTPException(
                    409,
                    f"node {rewind['target']!r} has no agent task downstream to steer; "
                    "this text would be dropped",
                )
        else:
            if row["status"] == WorkItemStatus.PAUSED and (why := paused_steer_refusal(st.db, row)):
                raise HTTPException(409, why)
            found = row["current_node_id"] in store.chain_node_ids(row)
            if found and not steer_reachable(row):
                raise HTTPException(
                    409,
                    f"node {row['current_node_id']!r} has no agent task downstream to steer; "
                    "this text would be dropped",
                )

    individual = {p: t.strip() for p, t in body.steers.items() if t.strip()}
    if rewind is not None:
        # The rewind's target may not be the paused node at all; nothing there
        # is paused to address individually, and the joined note below is the
        # whole steer.
        steer_to = None
    else:
        try:
            steer_to = executor.resume_steer(st.db, row, steer_text, individual)
        except executor.SteerError as exc:
            raise HTTPException(422, str(exc)) from None

    if deps.task_is_live(request.app, wid):
        # Checked before the claim and the rebase below: a paused/needs_human
        # item can still have a live walk task behind it (the brief window
        # while that walk's own request_gate/mark_needs_human is unwinding),
        # and catching spawn's own refusal only after those writes would
        # strand the item claimed 'active' with no walk behind it.
        raise HTTPException(409, "a walk is already running for this work item")
    # Bracketed from *before* the claim to the hand-off (the claim-then-return
    # class). A claim makes this item read `active`, which means "a walk is
    # behind this"; any exit from here that neither spawns one nor leaves a
    # status a selector re-picks would leave it claimed and unowned.
    # `stops.claimed_or_stopped` performs that stop once, for every exit --
    # including the ones no static sweep can enumerate, and including the
    # failed-claim 409s below. Those are *nearly* inert, not inert: a claim fails
    # either because no slot was free -- and then the status is still one
    # `from_statuses` names, which the bracket ignores -- or because the status is
    # not one it claims from, and that one *can* be `active`, for an item a restart
    # left claimed with no walk behind it. In that case the bracket writes
    # `needs_human` on the way out of the 409, which is the right answer for an
    # orphan (the `task_is_live` refusal above already ran, so no walk owns it) but
    # is a refusal path that now moves the status. The comment this replaces said it
    # could not.
    if (held := await blocked_answer(request, wid, "resume", body, from_statuses)) is not None:
        return held
    if storage.holds(st, wid):
        return await queued_answer(request, wid, "resume", body, from_statuses)
    async with stops.claimed_or_stopped(
        st.db,
        wid,
        row["current_node_id"],
        reason="resume claimed this item but could not start a walk",
        handed_off=lambda: deps.task_is_live(request.app, wid),
    ):
        claimed = await st.db.write(
            lambda c: store.claim_for_run(c, wid, from_statuses=from_statuses, limit=limit)
        )
        if not claimed:
            if holder := st.db.read(lambda c: store.checkout_holder(c, wid)):
                return await queued_answer(
                    request, wid, "resume", body, from_statuses, held_by=holder
                )
            if st.db.read(store.active_count) >= limit:
                return await queued_answer(request, wid, "resume", body, from_statuses)
            raise HTTPException(409, "work item is not paused")
        if store.group_unjoined(row):
            # Only once the parent's own claim has held, so a 409 never leaves its
            # slices woken: the ones its pause stopped wake with it.
            await slices_mod.resume_family(st.db, wid)
        # The claim moves before this awaited rebase deliberately (Kraft-11e0):
        # the up-to-60s network call now happens on an item already marked
        # `active`, and no second caller can pass the claim while it runs.
        if steer_text is not None:
            await st.db.write(lambda c: store.set_steer(c, wid, steer_text))
        steer = await st.db.write(lambda c: store.take_steer(c, wid))
        # A person's review note joined onto it makes the steer theirs.
        steer_source = (
            "human"
            if rewind is not None and rewind["note"]
            else st.db.read(lambda c: store.steer_source(c, wid, steer))
        )
        start_index = None
        if rewind is not None:
            steer = "\n\n".join(filter(None, [rewind["note"], steer]))
            target_nodes = store.effective_nodes(
                executor.chain_of(row), store.node_overrides_of(row)
            )
            start_index = next(
                (i for i, n in enumerate(target_nodes) if n.id == rewind["target"]), None
            )
        # Not item_folder: an in-place item is never sandboxed, and
        # `refresh_base` rebases it through `inplace.rebase`.
        worktree = st.run_dirs.worktrees / wid
        conflict = None
        try:
            # The refresh runs host git in the worktree and its members (Kraft-ju36l).
            stops.refuse_planted_repos(row, deps.launch(st, row["repo"]), worktree)
            # Left to a starting node that rebases itself, which then restarts
            # its span on the move (`walk.rebases_itself`).
            start = rewind["target"] if rewind is not None else row["current_node_id"]
            new_base = (
                None
                if walk.rebases_itself(row, start)
                else await refresh_base(request, wid, row, start)
            )
        except builtins_mod.RebaseConflict as exc:
            # Handed to the walk, which gives it to the node's `on_conflict`
            # handler as it would a task's, or stops for a human (Kraft-e7anb).
            new_base, conflict = None, str(exc)
        except (inplace.AutostashClash, inplace.CheckoutRefused) as exc:
            await inplace.stop_refused(st.db, wid, row["current_node_id"], exc)
            return deps.work_item_answer(st, wid)
        except RuntimeError as exc:
            # The claim already flipped this item to 'active'; a failed rebase
            # must not leave it stranded there with no walk behind it.
            reason = str(exc)
            cause = (
                forge_mod.failure_cause(
                    reason,
                    {"reason": exc.reason} if isinstance(exc, forge_mod.ForgeError) else None,
                )
                or "git"
            )
            await st.db.write(
                lambda c: store.mark_needs_human(
                    c,
                    wid,
                    row["current_node_id"],
                    reason,
                    kind=StopKind.INFRA,
                    facts={"cause": cause},
                )
            )
            # Not escalated: a git failure is not in the stuck set (Ruling 176).
            return deps.work_item_answer(st, wid)
        # `refresh_worktree_base` now reports the upstream head even when the
        # branch already contained it (Kraft-jypzx), which is the common case
        # on an ordinary resume -- compare against what was already recorded
        # so that case doesn't log a redundant event and DB write every time.
        if new_base and new_base != row["base_ref"]:
            worktree_head = git_read(worktree, "rev-parse", "HEAD", expected_failure=True)
            await st.db.write(
                lambda c: events.append(
                    c,
                    wid,
                    ChainEvent.WORKTREE_REBASE_VERIFIED,
                    {"reported_head": new_base, "worktree_head": worktree_head},
                    node_id=row["current_node_id"],
                )
            )
            await st.db.write(lambda c: store.set_base_ref(c, wid, new_base))
        await st.db.write(lambda c: store.resume_work_item(c, wid, steer))
        # Every paused agent task gets the steer, or its own; a steer left
        # through `/steer` stands in for the one this request did not type.
        targets = {p: t or steer for p, t in (steer_to or {}).items()}
        targets = {p: t for p, t in targets.items() if t} or None

        try:
            deps.spawn(
                request.app,
                wid,
                deps.guard(
                    st.db,
                    wid,
                    executor.run(
                        st.db,
                        st.run_dirs,
                        work_item_id=wid,
                        bd_cwd=deps.bd_cwd(),
                        policy=st.policy,
                        # Addressed to the paused agent tasks when there are
                        # any; otherwise the note the next agent launch takes.
                        steer=None if targets else steer,
                        steer_source=steer_source,
                        steer_to=targets,
                        launch=deps.launch(st, row["repo"]),
                        on_approve=deps._on_approve(st),
                        conflict=conflict,
                        # No position: the walk resumes at the item's own
                        # cursor, so work that completed before the pause is
                        # not rerun (Kraft-c3dab). An item that never started
                        # stands at the start of its chain. Except when a
                        # gateless rewind is pending: it names its own target.
                        **({"start_index": start_index} if start_index is not None else {}),
                    ),
                ),
            )
        except deps.AlreadyRunning:
            raise HTTPException(409, "a walk is already running for this work item") from None
        return {
            "id": wid,
            "node_id": row["current_node_id"],
            "steer": steer,
            "steered": sorted(targets or {}),
        }


_STOPPED_DURING_REFRESH = (
    "the work item was stopped while its branch was being brought up to date; nothing was resumed"
)


async def refresh_base(
    request: Request,
    wid: str,
    row,
    node_id: str | None,
    *,
    stopped: str = _STOPPED_DURING_REFRESH,
    force: bool = False,
) -> str | None:
    """`builtins_mod.refresh_worktree_base` for `wid`'s worktree, run as the
    item's own task (`deps.run_stoppable`) under the tightest time cap its item
    and node carry, so a pause, a cancel or a server stop ends the rebase
    instead of waiting behind it, and a hung checkout filter cannot hold the
    request forever. Answers 409 when the item was paused or ended meanwhile -- a stop
    that landed between the claim and here is not a reason to rebase. An
    in-place item goes through `inplace.rebase`, which waits a stop out
    rather than kill git in the person's checkout. `force` rebases a branch
    already pushed too (`refresh_worktree_base`'s own `force`), and a
    workspace item's changed members first, onto their own bases, under the
    same task and cap (`builtins.rebase_with_members`, Kraft-ite53).

    None, and nothing rebased, for a slice's child and for a parent whose group
    is unjoined: their base never moves, since the fork commit is what the
    children are cut from and the join replays onto."""
    st = request.app.state
    if store.is_child(row) or store.group_unjoined(row):
        return None
    repo = Path(row["repo"])
    base = await builtins_mod.base_branch(st.db, wid, repo)
    hit = st.db.read(lambda c: caps.for_turn(c, row, node_id)) if node_id else None
    # A spent cap is the walk's to refuse, not a rebase that dies at once.
    timeout = hit.remaining_s if hit is not None and hit.remaining_s > 0 else None

    def active() -> None:
        # Paused or ended: what pause, cancel and abandon write. Not any other
        # status, so a stop the claim's own bracket wrote over a racing 409
        # (and the resume then undoes) stays what it was.
        status = deps._work_item_row(st, wid)["status"]
        if status == WorkItemStatus.PAUSED or status in ENDED:
            raise HTTPException(409, stopped)

    # Read before the rebase: Kraft's own, clean, so a head the final review
    # approved stays the approved one, rebased (`reviewed_head.repin`).
    folder = inplace.item_folder(st.run_dirs, row)
    before = reviewed_head.tips(st.db, wid, row, folder)
    deadline = None if timeout is None else time.monotonic() + timeout

    def remaining() -> float | None:
        return None if deadline is None else max(0.0, deadline - time.monotonic())

    # A forced rebase takes the move the retried node's own would have made:
    # a member's is held for it as the root's is (`retry_work_item`), so its
    # walk still restarts the span its `on_base_changed` names.
    hold_for = node_id if force and node_id and walk.restarts_on_base_change(row, node_id) else None
    # No await between this read and the spawn: a stop from here on finds the task.
    active()
    # Forced, a workspace item's members go first, as before its draft opens
    # (`builtins.mr_rebase`): a member's conflict names the member (Kraft-ite53).
    rebasing = builtins_mod.rebase_with_members(
        st.db,
        st.run_dirs,
        row,
        folder,
        repo,
        store.branch_for(row),
        base=base,
        remaining=remaining,
        members=force,
        force=force,
        hold_for=hold_for,
    )
    try:
        _, moved = await deps.run_stoppable(request.app, wid, rebasing, stopped=stopped)
    except inplace.AutostashClash:
        # Even over a stop: the person's edits are in a stash only this names.
        raise
    except RuntimeError:
        # A conflict or a failure of an item stopped meanwhile is not the
        # walk's to be handed.
        active()
        raise
    await reviewed_head.repin(
        st.db, wid, before, reviewed_head.tips(st.db, wid, row, folder), cause="rebase"
    )
    # A stop that came after the rebase ended found no task to cancel.
    active()
    return moved


# Design 4b, handoff spec §8.
@api_router.post("/work-items/{wid}/open-worktree")
async def open_worktree(wid: str, body: OpenDocument, request: Request):
    """Open the item's worktree in an editor.

    Local-only by nature: the path means nothing to a browser on another
    machine, which is why the UI only offers this when the server can act on it.
    """
    st = request.app.state
    row = deps._work_item_row(st, wid)
    path = inplace.item_folder(st.run_dirs, row)
    if not path.is_dir():
        raise deps.worktree_missing(row)
    return search._launch_editor(request, body.editor, path)


def _sandbox_reread(st, row) -> tuple[dict | None, dict | None, str, str | None]:
    """The item's sandbox as frozen and as `repos.yaml` gives it now, each a
    `model_dump` or None, and the intake and run-fork snapshots with only the
    new one written in (Kraft-ajzx7). The same layering and refusals as
    intake (`deps.item_policy`), a workspace item's members included: 422
    for a sandbox the instance policy, the chain or an in-place target
    refuses. Ruling 105 stands: only a person's explicit retry re-reads."""
    from kraft.config import ConfigError
    from kraft.executor import entry
    from kraft.templates.models import MaterializedChain

    override = store.policy_override_of(row)

    def reread(raw: str) -> MaterializedChain:
        frozen = dataclasses.replace(MaterializedChain.from_json(raw), item_policy=override)
        chain, target = frozen.chain, frozen.target

        def sandboxed(policy, live):
            # The chain's own layer over the live one, as intake builds it,
            # but only its sandbox is kept: nothing else here is re-read.
            return dataclasses.replace(policy, sandbox=chain.chain_policy(live).sandbox)

        members = deps.repository_policies(st, target)
        out = dataclasses.replace(
            frozen,
            policy=sandboxed(frozen.policy, deps.item_policy(st, row["repo"], target)),
            repository_policies={
                rid: sandboxed(p, members[rid]) if rid in members else p
                for rid, p in frozen.repository_policies.items()
            },
        )
        chain.check_scopes(out.policy, override)
        if problem := entry.in_place_sandbox_problem(out, out.policy, None):
            raise PolicyError(problem, field="sandbox")
        if out.item_sandbox() is not None and out.harness_egress is None:
            out = entry.with_frozen_reach(out, row["repo"])  # as intake freezes it
        return out

    try:
        intake = reread(row["materialized_chain"])
        run = reread(row["run_chain"]) if row["run_chain"] else None
        old = store.materialized_chain_of(row).item_sandbox()
        new = (run or intake).item_sandbox()
    except (PolicyError, ConfigError) as exc:
        raise HTTPException(422, f"sandbox from repos.yaml: {exc}") from exc

    def dump(sandbox):
        return sandbox.model_dump() if sandbox is not None else None

    return dump(old), dump(new), intake.to_json(), run.to_json() if run else None


@api_router.get("/work-items/{wid}/sandbox-from-config")
async def sandbox_from_config(wid: str, request: Request):
    """What `retry --sandbox-from-config` would change, changing nothing:
    the sandbox frozen in the item's snapshot and the one `repos.yaml`
    gives now. 422 as the retry would refuse it."""
    st = request.app.state
    row = deps._live_work_item_row(st, wid)
    chain_or_409(row)
    old, new, _, _ = _sandbox_reread(st, row)
    return {"id": wid, "old": old, "new": new, "changed": old != new}


async def _reread_before_retry(wid: str, request: Request) -> dict | None:
    """Apply `sandbox_from_config` ahead of the retry it rides on: 403 for a
    worker or an assistant, 422 for a refused sandbox, and nothing written
    unless the sandbox changes. None when the item is not one a retry
    takes, which `_retry` then refuses itself."""
    from kraft.api.routes.gates import _decided_by  # local: it imports this module

    if (who := _decided_by(request)) != "human":
        raise HTTPException(
            403,
            f"sandbox_from_config is a person's call, not an {who}'s: "
            "a sandbox cannot be widened from inside the work it wraps",
        )
    st = request.app.state
    row = deps._live_work_item_row(st, wid)
    if held_refusal(row) or row["status"] not in admitting(Verb.RETRY):
        return None
    chain_or_409(row)
    await dispatch.restore_pins(row)  # a re-freeze reads the pinned entries' reach
    old, new, intake, run = _sandbox_reread(st, row)
    if old != new:
        await st.db.write(lambda c: store.replace_sandbox(c, wid, intake, run, old=old, new=new))
    return {"changed": old != new, "old": old, "new": new}


# Design 4b. No route back without it: Kraft-bzwi. reopen-mr: B8.
@api_router.post("/work-items/{wid}/retry")
async def retry_work_item(wid: str, body: Retry, request: Request):
    """Re-run the stopped node, steer text in hand, clearing a breached
    loop cap if there was one.

    This is the only door back onto an item stopped by a task failure. It used
    to refuse a node with no fix loop, on the grounds that only a capped node
    can be capped — true, and beside the point: resume wants `paused`, pause
    wants `running`, and approve/reject want a pending gate, so refusing here
    stranded the item with no route at all. A missing fix loop now
    just means there is no counter to clear.

    An escalated agent calling this on itself (its own `X-Kraft-Session-Id`
    matches the escalation session still live for this item) is deferred
    rather than run inline -- see the `work_item_self_retry_requested`
    branch below.

    The body of this route is `_retry`, so `POST /work-items/{id}/reopen-mr`
    can retry the same stopped node through the exact same function
    after it reopens the merge request, instead of a second copy of this
    logic that could drift from it.

    `sandbox_from_config` re-reads the sandbox first (`_reread_before_retry`)
    and is then dropped from the body: a queued or blocked retry made again
    later must not re-read it a second time.
    """
    when_free.refuse_if_claimed()
    if not body.sandbox_from_config:
        return await _retry(wid, body, request)
    sandbox = await _reread_before_retry(wid, request)
    out = await _retry(wid, body.model_copy(update={"sandbox_from_config": False}), request)
    return {**out, "sandbox": sandbox} if sandbox is not None else out


def _claim_closing_the_gate(c, wid: str, limit) -> bool:
    """Claim the item for a retry and, in the same write, close the gate it
    waits at: the retry re-runs what the gate reviewed, and the walk asks the
    gate again when it gets there. Left open, the gate could be approved
    during the re-run, and the approve door cancels the walk to do it."""
    if not store.claim_for_run(c, wid, from_statuses=admitting(Verb.RETRY), limit=limit):
        return False
    if gate := store.gate_waiting(c, wid):
        events.append(c, wid, GateEvent.SUPERSEDED, {"gate": gate, "by": "retry"})
    return True


async def _retry(wid: str, body: Retry, request: Request):
    from kraft.api.routes.gates import _decided_by  # local: it imports this module

    st = request.app.state
    deps.forbid_self_action(st, request, wid)
    await deps.refuse_if_taken_over(st, wid)
    await deps.refuse_while_a_stopped_session_exits(st, wid)
    row = deps._live_work_item_row(st, wid)
    asked = body  # as the caller sent it: a queued retry is made again from this
    if held := held_refusal(row):
        # Ahead of the node check: an item held before it ever started has none.
        raise HTTPException(409, held)
    refuse_unapproved_one_off(row)
    if store.node_index(row, row["current_node_id"]) is None:
        raise HTTPException(409, "work item has no current node to retry")
    if row["status"] not in admitting(Verb.RETRY):
        # Cheap precondition, ahead of the steer and slot checks: claim_for_run
        # below is still the authoritative gate, but reaching it only after
        # those meant an item that was never stopped got told its steer text
        # was unreachable instead of that it is not stopped.
        raise HTTPException(409, _not_stopped(row))
    if body.path is None and not body.restart:
        rewind = st.db.read(lambda c: store.pending_rewind(c, wid))
        if rewind is not None:
            body = body.model_copy(
                update={
                    "path": rewind["target"],
                    "steer": "\n\n".join(filter(None, [rewind["note"], body.steer])),
                }
            )
    chain = chain_or_409(row)
    if body.path is None and not body.restart:
        body = body.model_copy(update={"path": _stopped_step(st, wid, chain, row)})
    target = _retry_target(chain, row, body)
    if store.group_unjoined(row):
        # `retry --restart` has no target: it rewinds to the first node.
        behind = (0 if target is None else target.node_index) < store.node_index(
            row, row["current_node_id"], default=0
        )
        if all_dropped(st, row):
            # The way on is a rewind to the plan or earlier, which slices again.
            if not behind:
                refuse_all_dropped()
        elif behind:
            refuse_unjoined(st, row, "a retry from an earlier node")
    override = _retry_override(chain, target, body)
    # After the bounds, so a structural field is still the 422 it is for anyone.
    beyond = sorted(set(body.task_config or {}) - AGENT_TASK_FIELDS)
    if beyond and (who := _decided_by(request)) != "human":
        raise HTTPException(
            403,
            f"task_config: changing a task's {', '.join(beyond)} is a person's call, not an "
            f"{who}'s; an {who}'s retry may change only the task's model and effort",
        )
    # The node the rerun starts at: what a steer has to reach from, whose
    # findings seed one, and which counters the retry clears (Kraft-bzwi: a
    # node with no fix loop just has none to clear).
    node = target.node if target is not None else chain.chain.nodes[0]
    node_id = node.id
    is_gate = isinstance(node.node, GateNode)
    key = None if is_gate or getattr(node.node, "fix_loop", None) is None else walk._loop_key(node)
    gate_key = gates.reject_loop_key(node.id) if is_gate else None
    # The caller as this item's session, bare, as every event records one:
    # `<wid>/<sid>` names it only when `wid` is this item, and a bare id is
    # unique on its own: `deps.caller_ref` takes one only at the 32
    # characters of a session from before per-item ids.
    caller = deps.caller_ref(request)
    caller_session_id = caller[1] if caller is not None and caller[0] in (None, wid) else None
    running = escalate.escalation_running(st.db, wid)
    # A session still at work with no walk behind it: a gate's reviewer a
    # restart adopted runs as its own task, never the item's, so neither
    # `escalation_running` nor `task_is_live` below sees it. Stopped the same
    # way as a stranger's escalation turn. A reviewer whose walk is live stays
    # the `task_is_live` refusal below.
    left_running = (
        running is None
        and not deps.task_is_live(request.app, wid)
        and bool(st.db.read(lambda c: store.running_sessions_for_node(c, wid)))
    )
    if left_running or (running is not None and running != caller_session_id):
        # Not the escalation calling on itself -- a stranger's retry (a human,
        # via the UI/API) outranks a still-running escalation turn the same
        # way a human's gate decision outranks a live auto_escalate review
        # (`_stop_live_sessions`, gates.py): kill it and let this retry
        # proceed, instead of refusing the human outright (Kraft-vyk8).
        #
        # The steer check below still refuses this same retry further down --
        # run it *before* the kill, not after: `_stop_live_sessions` SIGTERMs
        # the escalation turn and moves the item needs_human -> paused, and
        # that doesn't undo itself just because the request goes on to 409. A
        # human who gets an error must find the item exactly as it was
        # (code-review finding). The atomic claim below is still the only
        # place that authoritatively decides capacity (Kraft-m43g,
        # Kraft-nxht), but a cheap advisory check here, ahead of the kill,
        # keeps a full board from paying for a live turn's death (SIGTERM
        # plus a cancelled walk task): a full board queues the retry ahead of
        # the kill, which belongs to the start (code-review finding).
        precheck_steer = (body.steer or "").strip() or None
        if precheck_steer is not None and not steer_reachable(row, node_id):
            raise HTTPException(
                409,
                f"node {node_id!r} has no agent task downstream to steer; "
                "this text would be dropped",
            )
        if (
            held := await blocked_answer(request, wid, "retry", asked, admitting(Verb.RETRY))
        ) is not None:
            return held
        limit = st.policy.max_concurrent if st.policy else 1
        if st.db.read(store.active_count) >= limit or storage.holds(st, wid):
            # Queued with the turn left running: the kill below belongs to the
            # start, which makes this same request again.
            return await queued_answer(request, wid, "retry", asked, admitting(Verb.RETRY))
        # `running_sessions_for_node` matches an escalation session by
        # hook_point, not node, so the session `escalation_running` just
        # found above is always among the ones killed here -- including a
        # stale row whose node_id drifted from current_node_id (code review
        # finding). Clearing `running` unconditionally is sound because of
        # that, not in spite of it.
        await _stop_live_sessions(st, wid, pause_item=False)
        # The escalation turn also holds this item's task slot, and the
        # `task_is_live` 409 further down would otherwise refuse this very
        # retry *after* the kill above already changed the item. Unbounded,
        # for the reason `skip` gives at its own `deps.cancel`: this request
        # spawns the replacement walk itself, so the old task has to be gone
        # rather than merely cancelled-and-unwinding, or `spawn` refuses it.
        await deps.cancel(request.app, wid)
        await deps.refuse_while_a_stopped_session_exits(st, wid)
        running = None
    if running is not None:
        # The escalation agent calling `kraft item retry` on itself: its own
        # session is still `running`/`pending` in the DB, mid-tool-call, and
        # will not exit until this very response returns -- so the rebase and
        # spawn below cannot run yet without racing a live agent in the same
        # worktree, the exact collision `escalation_running` exists to
        # prevent everywhere else. Record the request instead and let
        # `gates.auto_escalate_stuck` perform it once its `await` on this
        # session's run actually returns (Kraft code-review finding).
        steer = (body.steer or "").strip() or None
        if steer is not None and not steer_reachable(row, node_id):
            raise HTTPException(
                409,
                f"node {node_id!r} has no agent task downstream to steer; "
                "this text would be dropped",
            )
        seeded = False
        if steer is None:
            steer = executor.unresolved_findings_steer(st.db, wid, node_id, st.policy)
            if steer is not None:
                seeded = True
            else:
                last = st.db.read(lambda c: store.last_rejection(c, wid))
                steer = (last or {}).get("note") or None
        await st.db.write(
            lambda c: events.append(
                c,
                wid,
                EscalationEvent.WORK_ITEM_SELF_RETRY_REQUESTED,
                {
                    "session_id": caller_session_id,
                    "node_id": node_id,
                    "path": target.path if target is not None else None,
                    "restart": body.restart,
                    # Validated above, carried as validated (Kraft-vvj32).
                    "override": override_record(override) if override is not None else None,
                    "key": key,
                    "gate_key": gate_key,
                    "steer": steer,
                    "seeded": seeded,
                },
            )
        )
        return {"id": wid, "node_id": node_id, "loop": key, "steer": steer}

    limit = st.policy.max_concurrent if st.policy else 1

    steer = (body.steer or "").strip() or None
    if steer is not None and not steer_reachable(row, node_id):
        # Explicit only: the seeded-findings and last-rejection fallbacks
        # below are Kraft's own carry-forward, not something the caller just
        # typed and needs told.
        raise HTTPException(
            409,
            f"node {node_id!r} has no agent task downstream to steer; this text would be dropped",
        )
    seeded = False
    if steer is None:
        # The last review's unresolved findings (Kraft-7sec, second half) --
        # ahead of last_rejection, which is a human's own note and covers a
        # rejection only; a fix-loop cap breach has none.
        steer = executor.unresolved_findings_steer(st.db, wid, node_id, st.policy)
        if steer is not None:
            seeded = True
        else:
            # The reason the human already typed at the gate. Without this a
            # rejection that exhausted its cap makes them type it twice for it
            # to reach an agent at all (Kraft-ko7j).
            last = st.db.read(lambda c: store.last_rejection(c, wid))
            steer = (last or {}).get("note") or None

    if deps.task_is_live(request.app, wid):
        # Checked before the claim, the rebase, and retry_after_cap below: a
        # needs_human item can still have a live walk task behind it (a
        # pending gate under auto_escalate review, or the brief window while
        # the walk that just called request_gate/mark_needs_human is still
        # unwinding), and catching spawn's own refusal only after those
        # writes would strand the item claimed 'active' with the cap already
        # cleared and no walk behind it.
        raise HTTPException(409, "a walk is already running for this work item")
    # Bracketed from *before* the claim to the hand-off (the claim-then-return
    # class). A claim makes this item read `active`, which means "a walk is
    # behind this"; any exit from here that neither spawns one nor leaves a
    # status a selector re-picks would leave it claimed and unowned.
    # `stops.claimed_or_stopped` performs that stop once, for every exit --
    # including the ones no static sweep can enumerate, and including the
    # failed-claim 409s below. Those are *nearly* inert, not inert: a claim fails
    # either because no slot was free -- and then the status is still one
    # `from_statuses` names, which the bracket ignores -- or because the status is
    # not one it claims from, and that one *can* be `active`, for an item a restart
    # left claimed with no walk behind it. In that case the bracket writes
    # `needs_human` on the way out of the 409, which is the right answer for an
    # orphan (the `task_is_live` refusal above already ran, so no walk owns it) but
    # is a refusal path that now moves the status. The comment this replaces said it
    # could not.
    if (
        held := await blocked_answer(request, wid, "retry", asked, admitting(Verb.RETRY))
    ) is not None:
        return held
    if storage.holds(st, wid):
        return await queued_answer(request, wid, "retry", asked, admitting(Verb.RETRY))
    async with stops.claimed_or_stopped(
        st.db,
        wid,
        node_id,
        reason="retry claimed this item but could not start a walk",
        handed_off=lambda: deps.task_is_live(request.app, wid),
    ):
        claimed = await st.db.write(lambda c: _claim_closing_the_gate(c, wid, limit))
        if not claimed:
            if holder := st.db.read(lambda c: store.checkout_holder(c, wid)):
                return await queued_answer(
                    request, wid, "retry", asked, admitting(Verb.RETRY), held_by=holder
                )
            if st.db.read(store.active_count) >= limit:
                return await queued_answer(request, wid, "retry", asked, admitting(Verb.RETRY))
            raise HTTPException(409, "work item is not stopped")
        if store.group_unjoined(row):
            # Only once the parent's own claim has held, so a 409 never leaves its
            # slices woken: the ones its pause or its cap stopped wake with it.
            await slices_mod.resume_family(st.db, wid)
        # Not item_folder: an in-place item is never sandboxed, and
        # `refresh_base` rebases it through `inplace.rebase`.
        worktree = st.run_dirs.worktrees / wid
        conflict, force = None, False
        try:
            # The refresh runs host git in the worktree and its members (Kraft-ju36l).
            stops.refuse_planted_repos(row, deps.launch(st, row["repo"]), worktree)
            # A conflict stop is the branch's to rebase, pushed or not, where
            # the walk will lend it the library's resolver (Kraft-fa14l): never
            # past a final review, whose approval would stand over the result.
            force = row["stop_kind"] == StopKind.CONFLICT and walk.lends_resolver(
                row, node_id, deps.launch(st, row["repo"])
            )
            # Left to a node that rebases itself (`walk.rebases_itself`).
            new_base = (
                None
                if walk.rebases_itself(row, node_id)
                else await refresh_base(request, wid, row, node_id, force=force)
            )
        except builtins_mod.RebaseConflict as exc:
            # The retry still forks; the walk hands the conflict to the
            # starting node's `on_conflict` handler, or stops for a human
            # (Kraft-e7anb). A member's travels whole, so the handler is
            # briefed on the member and checked there (Kraft-ite53).
            new_base, conflict = None, exc if exc.member else str(exc)
        except (inplace.AutostashClash, inplace.CheckoutRefused) as exc:
            await inplace.stop_refused(st.db, wid, node_id, exc)
            return deps.work_item_answer(st, wid)
        except RuntimeError as exc:
            reason = str(exc)
            cause = (
                forge_mod.failure_cause(
                    reason,
                    {"reason": exc.reason} if isinstance(exc, forge_mod.ForgeError) else None,
                )
                or "git"
            )
            await st.db.write(
                lambda c: store.mark_needs_human(
                    c, wid, node_id, reason, kind=StopKind.INFRA, facts={"cause": cause}
                )
            )
            # Not escalated: a git failure is not in the stuck set (Ruling 176).
            return deps.work_item_answer(st, wid)
        # See the matching comment in `resume_work_item` (Kraft-jypzx): an
        # ordinary retry finds the branch already containing the upstream
        # head, so gate the write on this actually changing base_ref.
        if new_base and new_base != row["base_ref"]:
            worktree_head = git_read(worktree, "rev-parse", "HEAD", expected_failure=True)
            await st.db.write(
                lambda c: events.append(
                    c,
                    wid,
                    ChainEvent.WORKTREE_REBASE_VERIFIED,
                    {"reported_head": new_base, "worktree_head": worktree_head},
                    node_id=node_id,
                )
            )

            def moved(c) -> None:
                store.set_base_ref(c, wid, new_base)
                if force and walk.restarts_on_base_change(row, node_id):
                    # The move the node's own forced rebase would have made:
                    # held for it, so its walk still restarts the span its
                    # `on_base_changed` names, as it would have (R11E-06). A
                    # gate has none: it asks again, on the moved branch.
                    before = {"node_id": node_id, "before": row["base_ref"] or ""}
                    events.append(c, wid, ChainEvent.BASE_MOVE_HELD, before, node_id=node_id)

            await st.db.write(moved)

        # Computed ahead of `spawn`, which only schedules the walk task: a
        # session for it may or may not exist by the time this request
        # returns, so reading the count after would be a race either way --
        # read it now, while it is still a clean prediction.
        attempt = _retry_attempt(st.db, wid, node, target)
        try:
            deps.spawn(
                request.app,
                wid,
                deps.guard(
                    st.db,
                    wid,
                    executor.retry(
                        st.db,
                        st.run_dirs,
                        work_item_id=wid,
                        target=target,
                        # Only a person's retry resets a cap counter
                        # (Kraft-s7c04.22): not a worker's, not an MCP
                        # assistant's.
                        by_person=_decided_by(request) == "human",
                        override=override,
                        bd_cwd=deps.bd_cwd(),
                        policy=st.policy,
                        steer=steer,
                        seeded=seeded,
                        launch=deps.launch(st, row["repo"]),
                        on_approve=deps._on_approve(st),
                        conflict=conflict,
                    ),
                ),
            )
        except deps.AlreadyRunning:
            raise HTTPException(409, "a walk is already running for this work item") from None
        return {
            "id": wid,
            "node_id": node_id,
            "path": target.path if target is not None else None,
            "loop": key,
            "steer": steer,
            "attempt": attempt,
        }


def _retry_attempt(db, wid: str, node, target: ChainPath | None) -> int:
    """B2: the attempt number the task this retry launches will run as.

    A `path` naming a task retries just that one; a `path` naming a step
    retries every task in it; no `path` (and a `restart`, which also hands in
    `target=None`) retries the whole node, so every one of its own tasks is a
    candidate -- the highest next-attempt among them is the one that will
    actually be reported once a session exists (`walk` dispatches the first
    one that is not already `done`, and `next_attempt` is monotonic in
    whichever that turns out to be). The dedicated escalation task is never a
    candidate: its sessions are never written under its own path (they use
    the literal hook_point `"escalation"`), so counting it would only ever
    read a stale, always-empty 1.
    """
    if target is not None and target.task is not None:
        paths = [target.task.path]
    elif target is not None and target.step is not None:
        paths = [t.path for t in target.step.tasks]
    else:
        paths = [t.path for t in node.tasks() if t is not node.escalation]
    if not paths:
        return 1
    return max(db.read(lambda c, p=p: store.next_attempt(c, wid, node.id, p)) for p in paths)


def _retry_target(chain, row, body: Retry) -> ChainPath | None:
    """What a retry reruns: `body.path`, the whole chain on `restart`, or the
    node the item stopped on. A retry reruns its target and everything after
    it, so a target past where the item stands would skip the work between --
    that is `skip`'s job, and refused here."""
    if body.restart:
        if body.path is not None:
            raise HTTPException(422, "path: a restart reruns the whole chain; give one, not both")
        return None
    try:
        target = ChainPath.parse(chain, body.path or row["current_node_id"])
    except PathError as exc:
        raise HTTPException(422, f"path: {exc}") from None
    here = store.node_index(row, row["current_node_id"])
    if target.node_index > here:
        raise HTTPException(
            409,
            f"path: {target.path!r} is after the node the item stands on "
            f"({row['current_node_id']!r}); a retry reruns work, it does not skip ahead",
        )
    return target


def _stopped_step(st, wid: str, chain, row) -> str | None:
    """A plain retry's path after a cap or budget stop: the step the item was
    in (`current_step`), not its node's first. Running out of time, money or
    rate-limit retries says nothing about the steps already passed, so they
    are not paid for again. None -- the whole node -- for a loop cap
    (`capped`), a verdict on the node, and once its fix loop has run, since a
    fix can break what an earlier step passed (`fix-loop-remeasures-the-whole-
    node`)."""
    if row["stop_kind"] not in (StopKind.CAP, StopKind.BUDGET) or not row["current_step"]:
        return None
    if ((board._current_stop(st, wid) or {}).get("capped")) is not None:
        return None
    node = chain.chain.nodes[store.node_index(row, row["current_node_id"])]
    if isinstance(node.node, GateNode) or row["current_step"] >= len(node.steps):
        return None
    if getattr(node.node, "fix_loop", None) is not None and st.db.read(
        lambda c: store.read_counter(c, wid, walk._loop_key(node))
    ):
        return None
    return node.steps[row["current_step"]].path


def _retry_override(chain, target: ChainPath | None, body: Retry):
    """The validated override, or a 422 naming the field it was refused for
    (`retry-overrides-are-policy-bounded`). Refused before the claim, so a
    refusal forks nothing."""
    if not body.task_config and not body.policy:
        return None
    if target is None:
        field = "task_config" if body.task_config else "policy"
        raise HTTPException(422, f"{field}: a work-item restart carries no override")
    try:
        return validate_retry_override(
            chain, target.path, task_config=body.task_config, policy=body.policy
        )
    except RetryOverrideError as exc:
        raise HTTPException(422, str(exc)) from None


class RaiseBudget(BaseModel):
    #: The new cap; `None` means "no cap" (UI v2 · 04 point 5, Prototype
    #: `raiseBudget`). Omitting the field entirely is a 422 -- there is no
    #: sensible "raise by nothing".
    budget_usd: float | None


#: `set-policy` replaces the item's whole policy override, so a hint that
#: sends someone there has to say so, or the fields it already set are lost.
_SET_POLICY_KEEPS_NOTHING = (
    "set-policy replaces the item's whole policy override, so pass every field it "
    "already sets too (policy_override in `kraft view show ID --json`)"
)

#: Why raising here would not help, per breach scope (`kraft.caps.Breach`),
#: and what does (docs: caps-and-budgets).
_NOT_ITEM_CAP = {
    "usd": (
        "a budget_usd on a node, step or task stopped this item: raise it with "
        "`kraft item set-policy ID --policy budget_usd=N` (item-wide, up to "
        "maxima.work_item; a cap the chain set on that node still binds), then "
        f"retry -- {_SET_POLICY_KEEPS_NOTHING}; policy.yaml only applies to items "
        "filed after it changes"
    ),
    "tokens": (
        "a token_budget stopped this item, not a dollar cap: raise it with "
        "`kraft item set-policy ID --policy token_budget=N` (item-wide, up to "
        f"maxima.work_item), then retry -- {_SET_POLICY_KEEPS_NOTHING}; policy.yaml "
        "only applies to items filed after it changes"
    ),
    "daily": (
        "the daily cap stopped this item, not its own cap: raise budget.daily_usd "
        "in policy.yaml, or wait for local midnight, then retry"
    ),
}
#: A `budget_usd` stop on unknown spend, which no higher cap passes
#: (Kraft-tugdf.12).
_UNKNOWN_SPEND = (
    "a budget_usd stopped this item on spend a harness never reported, which no "
    "higher cap passes: clear it item-wide with `kraft item raise-budget ID --usd none` "
    "(refused under a maxima.work_item.budget_usd; a cap the chain set on a node, "
    "step or task stays), or skip the node"
)


# Point 5. The escalation refusal: Kraft-9efnk.29; another cap's stop: Kraft-9efnk.28.
@api_router.post("/work-items/{wid}/budget/raise")
async def raise_budget(wid: str, body: RaiseBudget, request: Request):
    """Raise a work item's spend cap and continue it from wherever its budget
    stopped it -- the composed action the "Raise budget" button in a `budget`
    `needs_human` card takes. Sets the item's own cap
    (`store.raise_budget`, its own `budget_raised` event so the timeline
    reads "raised the cap", not a generic PATCH) and retries the stopped node
    the same way `POST .../retry` does.

    Refuses a worker's own item before the write: the retry below would
    refuse it anyway, but only after the cap had already moved. An
    escalation turn is refused too: a spending cap is a person's call,
    like a gate.

    A stop on the item-wide `budget_usd` of the item's policy raises that
    one instead: `budget_usd` is merged into the item's stored policy
    override, every other field it sets kept, and checked as a `PATCH` of
    it would be (a 422 under `maxima.work_item`). Spend a harness never
    reported is passed only by no cap at all, so that stop takes only
    `null`. This is the composed action the interface's Raise cap takes in
    two calls.

    Refuses, before the write, any other stop: a node, step or task's
    `budget_usd`, a `token_budget` or `budget.daily_usd` would stop the
    item again right after. And refuses, before the write too, a retry that
    could not start (no chain, a walk still running), so a 409
    never leaves the cap raised and the item stopped. With every slot busy the
    cap is raised and the retry is queued. The retry's own claim
    is still what decides: if it refuses after all, the answer says the cap
    was raised and the retry was not.
    """
    when_free.refuse_if_claimed()
    st = request.app.state
    deps.forbid_self_action(st, request, wid, escalation_may=False)
    await deps.refuse_if_taken_over(st, wid)
    row = deps._live_work_item_row(st, wid)
    if store.is_child(row):
        raise HTTPException(
            409,
            f"this slice shares its parent's cap: raise it on {row['parent_id']} "
            f"(`kraft item raise-budget {row['parent_id']} --usd N`), which wakes the slices "
            "it stopped",
        )
    if row["status"] not in admitting(Verb.RAISE_BUDGET):
        raise HTTPException(409, held_refusal(row) or "work item is not stopped")
    stop = (board._current_stop(st, wid) or {}).get("budget") or {}
    scope = stop.get("scope")
    item_wide = scope == "usd" and stop.get("path") == ""
    if item_wide and stop.get("unknown_launches") and body.budget_usd is not None:
        raise HTTPException(409, _UNKNOWN_SPEND)
    if scope != "work_item" and not item_wide:
        raise HTTPException(
            409,
            _UNKNOWN_SPEND
            if stop.get("unknown_launches")
            else _NOT_ITEM_CAP.get(scope, "work item was not stopped by a spend cap"),
        )
    spent = stop.get("spent_usd")
    if body.budget_usd is not None and spent is not None and body.budget_usd <= spent:
        # It would stop again at once, as the cap it replaces did (R12E-06).
        raise HTTPException(
            422,
            f"the item has already spent {_usd(spent)}; a cap of {_usd(body.budget_usd)} "
            "would stop it again at once: raise it above that, or to none",
        )

    # The slices share the parent's cap (`store.share_cap`, in the same write), and
    # the retry wakes the ones it stopped.
    write = (
        _raise_policy_budget(wid, body.budget_usd)
        if item_wide
        else (lambda c: store.raise_budget(c, wid, body.budget_usd))
    )
    if item_wide and stop.get("unknown_launches"):
        # An item-wide stop on unknown spend comes from the policy's `budget_usd` or, for an
        # ACP session's, from the item's own cap (`budget.work_item_usd`), and only no cap on
        # both passes that. A `kind: cli` session's counts as $0 under the own cap: kept.
        policy_write = write

        def write(c):
            policy_write(c)
            if store.unknown_acp_launches(c, wid)[0]:
                store.raise_budget(c, wid, None)

    _refuse_a_retry_that_cannot_start(request, wid, row)
    await st.db.write(write)
    try:
        return await retry_work_item(wid, Retry(steer=None), request)
    except HTTPException as exc:
        raise HTTPException(
            exc.status_code,
            f"the cap was raised to {_usd(body.budget_usd)}, but the retry was refused: "
            f"{exc.detail}. Retry it with `kraft item retry` once that is resolved",
        ) from exc


def _usd(value: float | None) -> str:
    return "no cap" if value is None else f"${value:g}"


def _raise_policy_budget(wid: str, budget_usd: float | None):
    """The write that sets the item-wide `budget_usd` in the item's own
    policy override, keeping every other field it sets: `set-policy` and a
    `PATCH` replace the whole override, so the caller would otherwise have to
    resend it. 422 when the merged override is refused (a maxima bound, say).

    The override is read inside the write, not from the row the route read
    first: a `PATCH` of `policy` queued in between would otherwise land and
    then be overwritten by a merge of the older override."""

    def write(c):
        row = c.execute("SELECT * FROM work_items WHERE id = ?", (wid,)).fetchone()
        stored = store.policy_override_of(row)
        merged = stored.model_dump(exclude_none=True, exclude_defaults=True) if stored else {}
        merged["budget_usd"] = NO_CAP if budget_usd is None else budget_usd
        chain = store.materialized_chain_of(row)
        if chain is None:
            raise HTTPException(
                409, "this work item has no chain snapshot to hold a policy override"
            )
        try:
            override = chain.with_item_policy(merged).item_policy
        except PolicyError as exc:
            raise HTTPException(422, str(exc)) from exc
        store.set_policy_override(c, wid, override)
        events.append(
            c, wid, LimitEvent.BUDGET_RAISED, {"budget_usd": budget_usd, "key": "policy.budget_usd"}
        )

    return write


def _refuse_a_retry_that_cannot_start(request: Request, wid: str, row) -> None:
    """`_retry`'s refusals that do not depend on the cap, asked before
    `raise_budget` writes it: a legacy row with no chain, a walk still
    running. A full board is not one: the cap is raised and the retry is
    queued."""
    chain_or_409(row)
    if deps.task_is_live(request.app, wid):
        raise HTTPException(
            409, "a walk is already running for this work item; the cap was not changed"
        )


# Spec: docs/superpowers/specs/2026-09-11-skip-step-design.md.
@api_router.post("/work-items/{wid}/skip")
async def skip_work_item(wid: str, body: Skip, request: Request):
    """Advance past the current node or pending gate without running or
    approving it.

    Works from any status the other doors cover between them — active/waiting
    (kills the running session first, same ordering as pause), paused, or
    needs_human, gate or no gate — because unlike retry/resume/approve/reject,
    skip does not care what state stopped the item, only what node is current.
    """
    when_free.refuse_if_claimed()
    st = request.app.state
    deps.forbid_self_action(st, request, wid)
    await deps.refuse_if_taken_over(st, wid)
    await deps.refuse_while_a_stopped_session_exits(st, wid)
    refuse_unjoined(st, deps._work_item_row(st, wid), "skip")
    # /skip has no live task to gate a race the way spawn does for every other
    # door: paused/needs_human have none yet, and claim_for_run's to_status
    # ("active") is also one of skip's own from_statuses, so two concurrent
    # skips both win that claim and would both write skip_node before either
    # reached spawn. A plain `async with` here would queue the second caller
    # behind the first instead of refusing it -- by the time it woke up the
    # first would already have skipped forward, so the second would just skip
    # the *next* node too (a real operation, but not the 409 two callers
    # racing the same node are supposed to get). Checking `locked()` first
    # makes this a refusal, not a queue: whichever caller's synchronous burst
    # reaches the lock first wins outright.
    if deps.skip_lock(request.app, wid).locked():
        raise HTTPException(409, "a walk is already running for this work item")
    async with deps.skip_lock(request.app, wid):
        row = deps._work_item_row(st, wid)
        if row["status"] not in admitting(Verb.SKIP):
            raise HTTPException(
                409, held_refusal(row) or f"work item is {row['status']}, cannot skip"
            )
        running = escalate.escalation_running(st.db, wid)
        if running is not None:
            raise HTTPException(409, f"an escalation turn ({running}) is already running")
        if row["status"] not in RUNNING and deps.task_is_live(request.app, wid):
            # active/waiting's own live task is the walk this skip is about to
            # cancel below, so it's expected there -- but paused/needs_human
            # are supposed to have none, and occasionally still do (a pending
            # gate under auto_escalate review, or the brief window while the
            # walk that just called request_gate/mark_needs_human is still
            # unwinding). Catching spawn's own refusal only after claim_for_run
            # and skip_node below would leave the item 'active' with the node
            # already recorded skipped and no walk behind it.
            raise HTTPException(409, "a walk is already running for this work item")

        target = _skip_target(row, body.path)
        if target is not None and target.task is None and target.step is None:
            target = None if target.node.id == _skip_node_id(st, wid, row) else target
            if target is not None:
                raise HTTPException(
                    409,
                    f"path: {body.path!r} is not the node the item stands on "
                    f"({row['current_node_id']!r}) or its pending gate",
                )
        if target is not None:
            return await _skip_within_node(st, request, wid, row, target, body.note)
        pending = board._pending_gate(st, wid)
        if refused := head_refusal(st, row, pending, body.head, verb="skipping"):
            raise HTTPException(409, refused)
        if row["status"] in RUNNING:
            # Cancel the old walk *first*, before the claim and before
            # skip_node. Cancelling afterwards left a window -- every await
            # between here and there is a chance for the event loop to resume
            # the old walk, which then dispatches the next node and orphans
            # its agent in the worktree. The old walk also has to be gone --
            # not merely cancelled-and-still-unwinding -- before the
            # replacement is spawned, or spawn's own AlreadyRunning check
            # would refuse it. Only for active/waiting: paused/needs_human
            # have no live task of their own to begin with.
            await deps.cancel(request.app, wid)
            # The walk may have moved the item on before it died, so the
            # node this skip is about is whatever is current now, not what
            # the pre-cancel read said.
            row = deps._work_item_row(st, wid)

        node_ids = store.chain_node_ids(row)
        gate = board._pending_gate(st, wid)
        # Both branches over the shared reader, which answers for either chain
        # shape and never raises. This runs after `cancel` above, so a raise
        # here would strand an item whose walk is already gone.
        node_index = (
            store.gate_node_index(row, gate)
            if gate is not None
            else store.node_index(row, row["current_node_id"])
        )
        if node_index is None or node_index >= len(node_ids):
            raise HTTPException(409, "work item has no current node to skip")
        node_id = node_ids[node_index]
        if board.next_skippable_node(row, gate) != node_id:
            raise HTTPException(409, f"path: {node_id!r} does not allow skipping")

        if refused := head_refusal(st, row, node_id, body.head, verb="skipping"):
            raise HTTPException(409, refused)
        sessions = st.db.read(lambda c: store.running_sessions_for_node(c, wid))
        # A person passing the final gate passes the head as it stands
        # (`kraft.reviewed_head`; None for any other node). An agent still at
        # work there (a reviewer, a reply) may be moving it: stopped before
        # the head is read, as `approve_gate` does, and one that moved the
        # branch since it started refuses the skip, leaving the item paused.
        # Every write below holds the item to the status read here: a retry
        # claiming it meanwhile owns it, and a skip over it would pause its
        # re-run or record the node skipped under it.
        status = row["status"]
        stopped: list[str] = []
        if sessions and node_id == reviewed_head.final_gate(row):
            stopped, sessions = await _stop_live_sessions(st, wid, status=status), []
            status = WorkItemStatus.PAUSED
        tips = reviewed_head.pin_for(st.db, row, node_id, inplace.item_folder(st.run_dirs, row))
        _moved_under_refusal(st, wid, node_id, stopped, tips, verb="skip")
        if refused := head_moved_refusal(tips, body.head):
            raise HTTPException(409, refused)

        # Bracketed from *before* the claim to the hand-off (the claim-then-return
        # class). A claim makes this item read `active`, which means "a walk is
        # behind this"; any exit from here that neither spawns one nor leaves a
        # status a selector re-picks would leave it claimed and unowned.
        # `stops.claimed_or_stopped` performs that stop once, for every exit --
        # including the ones no static sweep can enumerate. A failed claim is
        # not one: it claims only from the status read above, so it fails when
        # something else moved the status (a retry's claim, whose walk may not
        # be spawned yet) or a checkout holder refused it, and either way this
        # request owns nothing to stop. An item a restart left claimed with no
        # walk is read `active` above and claimed from it, so it is still walked.
        # None until the claim answers: a request cancelled while its claim
        # commits has claimed, and the bracket must still stop that.
        claimed = None
        async with stops.claimed_or_stopped(
            st.db,
            wid,
            node_id,
            reason="skip could not start a walk for the node after the skipped one",
            # A refused claim claimed nothing: whoever moved the status owns the item.
            handed_off=lambda: claimed is False or deps.task_is_live(request.app, wid),
        ):
            claim = asyncio.ensure_future(
                st.db.write(
                    lambda c: store.claim_for_run(
                        c, wid, from_statuses=[s for s in admitting(Verb.SKIP) if s == status]
                    )
                )
            )
            try:
                claimed = await asyncio.shield(claim)
            except asyncio.CancelledError:
                # The write goes on regardless: its answer, not the cancel, says whether this
                # request owns the item, or a retry that claimed first does.
                claimed = await deps.answer_through_cancels(claim)
                raise
            if not claimed:
                raise checkout_refusal(st, wid) or HTTPException(409, TAKEN_FIRST)
            note = (body.note or "").strip() or None
            session_ids = [s["id"] for s in sessions]
            # mark first, then signal: same race pause_work_item guards against —
            # a SIGTERM landing before the row says 'paused' resolves as 'failed'.
            await st.db.write(
                lambda c: store.skip_node(
                    c,
                    wid,
                    node_id,
                    gate,
                    note,
                    session_ids=session_ids,
                    tips=tips,
                    next_node_id=node_ids[node_index + 1]
                    if node_index + 1 < len(node_ids)
                    else None,
                )
            )
            for s in sessions:
                _terminate(s["pid"], started=s["pid_start_time"])
            await _clear_outputs(st, wid, row, node_id)

            run = executor.run(
                st.db,
                st.run_dirs,
                work_item_id=wid,
                bd_cwd=deps.bd_cwd(),
                start_index=node_index + 1,
                policy=st.policy,
                launch=deps.launch(st, row["repo"]),
                on_approve=deps._on_approve(st),
            )
            if exiting := deps.leaving(st, wid):
                # Sessions a restart adopted, which this skip just stopped: their tasks still close,
                # sync and sweep in the worktree. The walk holds the slot meanwhile, so every door
                # sees it, and starts once they have left. A pause cancels it; the cursor
                # (`skip_node`) already stands past the skipped node.
                run = deps.hold(exiting, run)
            try:
                deps.spawn(request.app, wid, deps.guard(st.db, wid, run))
            except deps.AlreadyRunning:
                raise HTTPException(409, "a walk is already running for this work item") from None
            return deps.work_item_answer(st, wid)


async def _clear_outputs(st, wid: str, row, node_id: str, under: str | None = None) -> None:
    """A skip supersedes the step outputs of the writers it skips (`under` a
    path, else the whole node), a running writer included: a later reader sees
    nothing of them."""
    chain = store.materialized_chain_of(row)
    if chain is None:
        return
    for writer in outputs.writers_in(chain, node_id, under):
        await asyncio.to_thread(outputs.clear, st.run_dirs, wid, writer)


def _skip_node_id(st, wid: str, row) -> str | None:
    """The node a node skip would skip: the pending gate, or the current node."""
    return board._pending_gate(st, wid) or row["current_node_id"]


def _skip_target(row, path: str | None) -> ChainPath | None:
    """`path` resolved against the item's chain, refused when it names nothing
    there or a component that does not allow skipping
    (`task-step-and-node-are-skippable-by-default`)."""
    if path is None:
        return None
    try:
        target = ChainPath.parse(chain_or_409(row), path)
    except PathError as exc:
        raise HTTPException(422, f"path: {exc}") from None
    if not target.skippable:
        raise HTTPException(409, f"path: {path!r} does not allow skipping")
    return target


async def _skip_within_node(st, request: Request, wid: str, row, target: ChainPath, note):
    """Skip a task or a step of the node the item stands on
    (`skip-stops-only-the-selected-scope`).

    Only the sessions inside the scope stop; a sibling keeps running. On an
    active item the walk that owns them goes on and counts the scope as done
    (`dispatch.measure_node`). A stopped or paused item is walked again from its
    cursor, where the skipped scope now counts as done.
    """
    if target.node.id != row["current_node_id"]:
        raise HTTPException(
            409,
            f"path: {target.path!r} is not inside the node the item stands on "
            f"({row['current_node_id']!r})",
        )
    note = (note or "").strip() or None
    sessions = st.db.read(lambda c: store.running_sessions_under(c, wid, target.path))
    session_ids = [s["id"] for s in sessions]
    if row["status"] in HOLDS_SLOT:
        # mark first, then signal: the same race `pause_work_item` guards against.
        await st.db.write(
            lambda c: store.skip_scope(c, wid, target.path, note, session_ids=session_ids)
        )
        for s in sessions:
            _terminate(s["pid"], started=s["pid_start_time"])
        await _clear_outputs(st, wid, row, target.node.id, target.path)
        return deps.work_item_answer(st, wid)
    # As the node skip's: a refused claim claimed nothing, and whoever moved
    # the status (a retry, whose walk may not be spawned yet) owns the item.
    claimed = None
    async with stops.claimed_or_stopped(
        st.db,
        wid,
        target.node.id,
        reason="skip could not start a walk past the skipped scope",
        handed_off=lambda: claimed is False or deps.task_is_live(request.app, wid),
    ):
        claim = asyncio.ensure_future(
            st.db.write(
                lambda c: store.claim_for_run(
                    c, wid, from_statuses=[s for s in admitting(Verb.SKIP) if s == row["status"]]
                )
            )
        )
        try:
            claimed = await asyncio.shield(claim)
        except asyncio.CancelledError:
            claimed = await deps.answer_through_cancels(claim)  # as the node skip's
            raise
        if not claimed:
            raise checkout_refusal(st, wid) or HTTPException(409, TAKEN_FIRST)
        await st.db.write(lambda c: store.skip_scope(c, wid, target.path, note))
        await _clear_outputs(st, wid, row, target.node.id, target.path)
        try:
            deps.spawn(
                request.app,
                wid,
                deps.guard(
                    st.db,
                    wid,
                    executor.run(
                        st.db,
                        st.run_dirs,
                        work_item_id=wid,
                        bd_cwd=deps.bd_cwd(),
                        policy=st.policy,
                        launch=deps.launch(st, row["repo"]),
                        on_approve=deps._on_approve(st),
                    ),
                ),
            )
        except deps.AlreadyRunning:
            raise HTTPException(409, "a walk is already running for this work item") from None
        return deps.work_item_answer(st, wid)


# Beads stay open: Ruling 167.
@api_router.post("/work-items/{wid}/complete")
async def complete_work_item(wid: str, body: CompleteWorkItem, request: Request):
    """Mark the item complete by hand, with a reason. Its beads stay open
    unless `close_beads` says otherwise: work completed by hand
    may have landed somewhere else, or not at all."""
    row = await _end_work_item(request, wid, "complete", body.reason)
    if body.close_beads:
        await executor.close_beads(
            request.app.state.db, row, deps.bd_cwd(), request.app.state.run_dirs, by_hand=True
        )
    return deps.work_item_answer(request.app.state, wid)


# close_mr: B4.
@api_router.post("/work-items/{wid}/cancel")
async def cancel_work_item(wid: str, body: CancelWorkItem, request: Request):
    """Cancel the item, with a reason. Unlike `abandon` the worktree stays:
    archiving reclaims it later, the same as for any ended item. The item's
    bead is closed with the reason, and the beads it implements are noted, as
    for `abandon`.

    `body.close_mr` closes the item's open merge request once the cancel
    itself has landed -- a forge failure never undoes it, it only shows up in
    the response's `close_mr`.
    """
    row = await _end_work_item(request, wid, "cancel", body.reason)
    await executor.settle_beads_on_abandon(
        row, deps.bd_cwd(), body.reason.strip(), ended="cancelled"
    )
    result = deps.work_item_answer(request.app.state, wid)
    if body.close_mr:
        result["close_mr"] = await _close_cancelled_mr(request.app.state, wid, row)
    return result


async def _close_cancelled_mr(st, wid: str, row) -> dict:
    """B4: close the just-cancelled item's open merge request. `{ok: True}`
    on success; `{ok: False, error}` for no open MR or a forge failure --
    cancel itself already stands by the time this runs, so neither undoes it.
    """
    ref = board._mr_ref(st, wid)
    if ref is None:
        return {"ok": False, "error": "no open merge request"}
    try:
        state = await board._mr_state(st, row)
    except forge_mod.ForgeError as exc:
        return {"ok": False, "error": str(exc)}
    if state != "open":
        return {"ok": False, "error": "no open merge request"}
    worktree = inplace.item_folder(st.run_dirs, row)
    mr_ref = forge_mod.MRRef(number=ref["number"], url=ref["url"], state="open")
    repo_entry = deps.launch(st, row["repo"]).repo_entry
    try:
        forge = await forge_mod.item_forge(st.db, row, repo_entry, *deps.forges_now(st))
        await forge.close_mr(repo=worktree, mr=mr_ref)
    except forge_mod.ForgeError as exc:
        return {"ok": False, "error": str(exc)}
    await st.db.write(
        lambda c: events.append(
            c,
            wid,
            ForgeEvent.MR_CLOSED,
            {"ref": ref["number"], "url": ref["url"], "by": "cancel"},
            node_id=row["current_node_id"],
        )
    )
    return {"ok": True}


# B8.
@api_router.post("/work-items/{wid}/reopen-mr")
async def reopen_mr(wid: str, request: Request):
    """Undo the MR-closed stop the poller wrote (`mr_poller.py`) by
    reopening the merge request on the forge, then retrying the stopped node
    the way `POST /retry` with no `path` does -- the same `_retry` function,
    not a copy, so the two can never answer a retry differently.

    409 unless the item is actually stopped on a closed merge request; a
    forge failure answers 502 and leaves the item stopped, same posture as
    `_close_cancelled_mr`'s close.
    """
    when_free.refuse_if_claimed()
    st = request.app.state
    deps.forbid_self_action(st, request, wid)
    await deps.refuse_if_taken_over(st, wid)
    row = deps._live_work_item_row(st, wid)
    if row["stop_kind"] != StopKind.MR_CLOSED:
        raise HTTPException(
            409, held_refusal(row) or "work item is not stopped on a closed merge request"
        )
    ref = board._mr_ref(st, wid)
    if ref is None:
        raise HTTPException(409, "work item has no merge request to reopen")
    # Before the forge: `_retry` refuses a legacy row, after the reopen.
    chain_or_409(row)
    worktree = inplace.item_folder(st.run_dirs, row)
    mr_ref = forge_mod.MRRef(number=ref["number"], url=ref["url"], state="closed")
    repo_entry = deps.launch(st, row["repo"]).repo_entry
    try:
        # A repo with no forge recorded fails here, a forge failure too.
        forge = await forge_mod.item_forge(st.db, row, repo_entry, *deps.forges_now(st))
        await forge.reopen_mr(repo=worktree, mr=mr_ref)
    except forge_mod.ForgeError as exc:
        raise HTTPException(502, str(exc)) from None
    await st.db.write(
        lambda c: events.append(
            c,
            wid,
            ForgeEvent.MR_REOPENED,
            {"ref": ref["number"], "url": ref["url"]},
            node_id=row["current_node_id"],
        )
    )
    return await _retry(wid, Retry(), request)


def _family_cancel(app):
    """What `pause_family` ends a child's walk task with: the pause door's own
    bounded `deps.cancel`."""

    async def cancel(wid: str) -> None:
        await deps.cancel(app, wid, timeout=deps.CANCEL_TIMEOUT)

    return cancel


async def _end_family(request: Request, row, action: str, reason: str) -> None:
    """Abandon or cancel every child of the parent's current generation that has
    not ended: running ones are paused first (abandon refuses an active item),
    then each goes through its own door. The parent follows."""
    st = request.app.state
    await slices_mod.pause_family(
        st.db, row["id"], by=_decided_by_caller(request), cancel=_family_cancel(request.app)
    )
    for child in slices_mod.unended_children(st.db, row["id"]):
        if action == "abandon":
            await abandon_work_item(child["id"], request, AbandonWorkItem(reason=reason))
        else:
            await _end_work_item(request, child["id"], "cancel", reason)


async def _end_work_item(request: Request, wid: str, action: str, reason: str):
    """The terminal actions' one door: a work-item action only, it needs a
    reason, stops whatever runs -- sessions, an escalation turn, the walk --
    and leaves the item where no door leads back onto its chain."""
    st = request.app.state
    deps.forbid_self_action(st, request, wid)
    await deps.refuse_if_taken_over(st, wid)
    row = deps._work_item_row(st, wid)
    reason = reason.strip()
    if not reason:
        raise HTTPException(422, "reason: a terminal action needs a reason")
    if row["status"] in ENDED:
        raise HTTPException(409, f"work item is already {row['status']}")
    if action == "cancel" and store.group_unjoined(row):
        await _end_family(request, row, "cancel", reason)
    sessions = st.db.read(lambda c: store.running_sessions_for_node(c, wid))
    ids = [s["id"] for s in sessions]
    if action == "complete":
        refuse_unjoined(st, row, "complete")
        if store.is_child(row) and deps.caller_sessions(st, request):
            raise HTTPException(
                403,
                f"a worker session cannot complete a slice ({wid}) by hand: "
                "the join replays it untested, which is a person's call",
            )
    if action == "complete" and store.is_child(row):
        # Completed by hand, a child still has its head pinned: the join replays
        # exactly this, as it does for one the walk completed.
        head = git_read(inplace.item_folder(st.run_dirs, row), "rev-parse", "HEAD")
        if head:
            await st.db.write(lambda c: store.pin_head(c, wid, head))
    await st.db.write(lambda c: store.end_work_item(c, wid, action, reason, session_ids=ids))
    for s in sessions:
        _terminate(s["pid"], started=s["pid_start_time"])
    # Bounded, as pause's is: the status is already terminal, so a walk that
    # outlives the wait stops at its next node on its own.
    await deps.cancel(request.app, wid, timeout=deps.CANCEL_TIMEOUT)
    return row


# Spec: docs/superpowers/specs/2026-09-10-escalate-to-kraft-agent-design.md.
@api_router.post("/work-items/{wid}/escalate")
async def escalate_work_item(wid: str, body: Escalate, request: Request):
    """Send a message into this item's escalation thread, starting one if
    none exists yet. Only door onto a `needs_human` stop meant for
    back-and-forth with an agent rather than a one-shot retry.
    """
    when_free.refuse_if_claimed()
    st = request.app.state
    deps.forbid_self_action(st, request, wid)
    await deps.refuse_if_taken_over(st, wid)
    await deps.refuse_while_a_stopped_session_exits(st, wid)
    row = deps._live_work_item_row(st, wid)
    if row["status"] not in admitting(Verb.ESCALATE):
        raise HTTPException(409, held_refusal(row) or "work item is not needs_human or paused")
    # A `paused` item that has never started (current_node_id is NULL, per
    # /work-items' "it lands paused" default) has no node/context to
    # escalate about -- dispatch reads row["current_node_id"] straight into
    # the session it creates, which is NOT NULL (Kraft-k5ol widened this
    # check to admit `paused`; a never-started item is `paused` too, and
    # was never the case that widening was meant to cover).
    if row["current_node_id"] is None:
        raise HTTPException(409, "work item has not started")
    budget = (board._current_stop(st, wid) or {}).get("budget") or {}
    if row["status"] == WorkItemStatus.NEEDS_HUMAN and budget:
        # The escalation's agent spends against the same cap, which refused
        # its session with nothing on the item to say so (R12E-05). Every
        # budget stop, the daily cap's too (`tests/api/lifecycle_doors.json`).
        how = (
            "raise budget.daily_usd on Settings › Policy or in policy.yaml, or wait for "
            "local midnight"
            if budget.get("scope") == "daily"
            else f"raise it with `kraft item raise-budget {wid} --usd N` where that takes "
            f"it (`kraft view show {wid}` names the cap)"
        )
        raise HTTPException(
            409,
            f"a spend cap stopped this item, and an escalation's agent would hit it too: "
            f"{how}, then escalate",
        )
    message = body.message.strip()
    if not message:
        raise HTTPException(400, "message is required")
    running = escalate.escalation_running(st.db, wid)
    if running is not None:
        raise HTTPException(409, f"an escalation turn ({running}) is already running")
    # Kraft-s7c04.20: `escalation_running` only catches another *escalation*.
    # A gate's own auto-review (`gates.review_gates`) is a live walk task
    # under this same `wid`, holds the worktree, and is invisible to that
    # check -- this is the guard `/retry` (line ~654) and `/resume` (line
    # ~392) already have and this route was missing, which is how 43717ee6
    # got two agents committing to one worktree.
    if deps.task_is_live(request.app, wid):
        raise HTTPException(409, "a walk is already running for this work item")
    if holder := st.db.read(lambda c: store.checkout_holder(c, wid)):
        return await queued_answer(
            request, wid, "escalate", body, admitting(Verb.ESCALATE), held_by=holder
        )

    headers = deps.caller_headers(request)

    async def _run_escalation() -> None:
        cursor_evts = st.db.read(lambda c: events.read_after(c, 0, wid))
        cursor = cursor_evts[-1]["seq"] if cursor_evts else 0
        try:
            await escalate.dispatch(
                st.db,
                st.run_dirs,
                work_item_id=wid,
                message=message,
                launch=deps.launch(st, row["repo"]),
                new_thread=body.new_thread,
            )
        except store.CheckoutBusy as exc:
            # Taken since the check above: waits for it as if found then.
            holder = exc.holder
            await st.db.write(
                lambda c: store.queue_work_item(
                    c,
                    wid,
                    verb="escalate",
                    body=body.model_dump(mode="json", exclude_defaults=True),
                    headers=headers,
                    from_statuses=admitting(Verb.ESCALATE),
                    held_by=holder,
                )
            )
            return
        except inplace.CheckoutRefused as exc:
            await inplace.stop_refused(st.db, wid, row["current_node_id"], exc)
            return
        # The agent may have called `kraft item retry` on itself mid-turn
        # (lifecycle.py's `work_item_self_retry_requested` deferral above) --
        # consume it the same way `gates.auto_escalate_stuck` does, or a
        # human-escalated agent that fixes the problem and retries silently
        # stays `needs_human` forever (Kraft code-review finding).
        await executor.resume_after_escalation(
            st.db,
            st.run_dirs,
            work_item_id=wid,
            cursor=cursor,
            policy=st.policy,
            launch=deps.launch(st, row["repo"]),
            bd_cwd=deps.bd_cwd(),
            on_approve=deps._on_approve(st),
        )

    try:
        # Registered under `wid`, not a separate `f"{wid}:escalate"` key
        # (Kraft-s7c04.20): sharing the walk's own task-registry slot is what
        # lets `task_is_live` above -- and `/retry`'s existing
        # `deps.cancel(request.app, wid)` preemption -- actually see this
        # turn. `stop_escalation` (below) doesn't use this registry at all,
        # so nothing else depended on the old key.
        deps.spawn(
            request.app,
            wid,
            deps.guard(st.db, wid, _run_escalation()),
        )
    except deps.AlreadyRunning:
        raise HTTPException(409, "a walk is already running for this work item") from None
    return {"id": wid, "status": "escalating"}


# UI v2 · 06, "Stop agent".
@api_router.post("/work-items/{wid}/escalate/stop")
async def stop_escalation(wid: str, request: Request):
    """Kill the running escalation turn. The item stays
    needs_human at whatever it was stopped for -- only the turn ends."""
    st = request.app.state
    deps._work_item_row(st, wid)
    running = escalate.escalation_running(st.db, wid)
    if running is None:
        raise HTTPException(409, "no escalation turn is running")
    row = st.db.read(
        lambda c: c.execute(
            "SELECT pid, pid_start_time FROM worker_sessions WHERE work_item_id = ? AND id = ?",
            (wid, running),
        ).fetchone()
    )
    await st.db.write(lambda c: store.stop_escalation_session(c, wid, running))
    _terminate(row and row["pid"], started=row and row["pid_start_time"])
    return {"id": wid, "session_id": running, "status": WorkItemStatus.PAUSED}


# Kraft-xh0q layer 3. The human-gate model: design §6 rule 2.
@api_router.post("/work-items/{wid}/mr-labels")
async def set_mr_labels(wid: str, body: MrLabels, request: Request):
    """Label this item's merge request and re-create its pipeline.

    The mechanism, not the policy: this is the thing an `on_failure` repair
    agent calls once it has read a red `on.ci.poll` and decided which labels
    the trace is asking for. No `_forbid_self_action` here on purpose — that
    guard exists for gates, where a worker deciding for itself would collapse
    the human-gate model. This is the opposite shape: the
    chain fixing metadata on its own merge request is exactly what `open_mr`
    and `ci_poll` already do from inside the same worktree, just triggered by
    an agent's judgement call instead of the executor's own dispatch.
    """
    st = request.app.state
    row = deps._work_item_row(st, wid)
    worktree = inplace.item_folder(st.run_dirs, row)
    if not worktree.is_dir():
        raise deps.worktree_missing(row)
    labels = tuple(label.strip() for label in body.labels if label.strip())
    if not labels:
        raise HTTPException(422, "no labels given")
    repo_entry = deps.launch(st, row["repo"]).repo_entry
    try:
        forge = await forge_mod.item_forge(st.db, row, repo_entry, *deps.forges_now(st))
        await forge.set_labels(
            repo=worktree,
            branch=store.branch_for(row),
            mr=forge_mod.MR(number=0, url=""),
            labels=labels,
        )
    except forge_mod.ForgeError as exc:
        raise HTTPException(502, str(exc)) from exc

    # `set_labels` re-creates the pipeline, so the pipeline `on.ci.poll`
    # pinned for this same head sha (Kraft-ivh1) is now the stale, red one --
    # and the pin survives a same-sha re-poll by design. Left alone, the next
    # poll re-reads the pipeline that failed for the missing label, reports
    # the identical finding, and the fix loop calls the item stuck having
    # never looked at the pipeline this repair created.
    def _record(c):
        store.set_ci_pipeline_ref(c, wid, "")
        events.append(
            c,
            wid,
            ForgeEvent.MR_LABELS_SET,
            {"labels": list(labels)},
            node_id=row["current_node_id"],
        )

    await st.db.write(_record)
    return {"work_item_id": wid, "labels": list(labels)}


async def _rerun_pipeline(st, wid: str, row, node, reason: str, request: Request):
    """A person's re-run of the pipeline a `ci.pipeline` wait stopped on, then
    a retry of the node, whose wait reads that same pipeline again. Only a
    person's: the id is one a worker chose, and a re-run is a write with the
    server's token (#1301), so neither the item's sessions, an escalation turn
    nor an assistant may ask for it. Not when the id's writer is in this node:
    a plain Retry runs it again, and it starts a fresh pipeline."""
    node_id = node.id
    if not ci_reruns.pipeline_stopped_for_a_person(row):
        raise HTTPException(
            409,
            f"{node_id} waits on a pipeline by id, which only a person re-runs, "
            "and only once the item has stopped for them",
        )
    when_free.refuse_if_claimed()
    # The item's own sessions are refused here too: none of them is a person.
    if (who := _decided_by_caller(request)) != "human":
        raise HTTPException(
            403,
            f"re-running a pipeline a worker named is a person's call, not an {who}'s",
        )
    ids = []
    for wait in ci_reruns.pipeline_waits(node):
        pipeline = wait.task.pipeline
        name = pipeline_variable(pipeline)
        if name is not None:
            reads = resolve_reads(node_id, wait.task.reads)
            if any(r.startswith(f"{node_id}{PATH_SEPARATOR}") for r in reads):
                raise HTTPException(
                    409,
                    f"{wait.path} reads its pipeline id from a task in {node_id}: "
                    "Retry runs that task again, and it starts a fresh pipeline",
                )
            declared = dispatch.declared_variables(row, reads)
            pipeline = await asyncio.to_thread(
                outputs.lookup_variable, st.run_dirs, wid, reads, name, declared
            )
        if pipeline and not re.fullmatch(r"[0-9]+", pipeline):
            # As the wait refuses it: a worker's value goes into a forge API path
            # read with the server's token, and is never echoed.
            raise HTTPException(409, f"{wait.path}: the pipeline id must be digits only")
        if pipeline:
            ids.append(pipeline)
    if not ids:
        raise HTTPException(409, f"no pipeline id is set for {node_id}'s wait")
    repos = st.db.read(
        lambda c: c.execute(
            "SELECT repo_path FROM work_item_repos WHERE work_item_id = ? AND role = 'root'",
            (wid,),
        ).fetchone()
    )
    # The repository the wait reads with: a workspace's root, else the item's folder.
    repo = Path(repos["repo_path"]) if repos else inplace.item_folder(st.run_dirs, row)
    if not repo.is_dir():
        raise deps.worktree_missing(row)
    repo_entry = deps.launch(st, row["repo"]).repo_entry
    jobs: list[str] = []
    reran: list[str] = []
    try:
        forge = await forge_mod.item_forge(st.db, row, repo_entry, *deps.forges_now(st))
        for pipeline in ids:
            ci = await forge.pipeline_status(repo=repo, pipeline_id=pipeline)
            # Nothing failed (or nothing ran, which fails no job): GitLab's
            # retry would answer a pipeline with no failed job as if it had re-run one.
            if ci.state != "failed" or not ci.failed_jobs:
                continue
            reran += await forge.retry_jobs(repo=repo, ci=ci)
            jobs += [j.name for j in ci.failed_jobs]
    except forge_mod.ForgeError as exc:
        raise HTTPException(502, str(exc)) from exc
    if not reran:
        raise HTTPException(
            409, f"pipeline {', '.join(ids)}: no failed job here can be re-run by Kraft"
        )
    payload = {
        "node_id": node_id,
        "cycle": None,
        "reason": reason,
        "pipelines": ids,
        "jobs": jobs,
        "reran": reran,
    }
    await st.db.write(lambda c: events.append(c, wid, ForgeEvent.CI_RERUN_REQUESTED, payload))
    return await _retry(wid, Retry(), request)


@api_router.post("/work-items/{wid}/ci-rerun")
async def ci_rerun(wid: str, body: CiRerun, request: Request):
    """Re-run the CI jobs that failed outside the code.

    What a `merge_request_feedback` repair calls once it has read the failed
    job's log and found it died before any test or check of the code ran (a
    download 504, a runner that went away). It changes nothing in the
    checkout, so the event this records is how the fix loop knows the round was
    not a no-op (`walk._changed_nothing`). Like `set_mr_labels`, no
    `_forbid_self_action`: this is an item acting on its own merge request.

    One re-run per fix attempt, and only inside an open one: `max_attempts`
    bounds how often a real code failure could be re-run. This shares no state
    with the forge-flagged self-retry (`ci_infra:<node_id>`).

    A person calls it too, on an item whose fix loop stopped for them on that
    node (`ci_reruns.stopped_for_a_person`): the failed jobs re-run, then the
    node retries the way `POST /retry` with no `path` does, so it waits on
    that run. Like `reopen_mr`, the item's own worker session may not make
    that call; an escalation turn may, as it may retry.
    """
    st = request.app.state
    reason = body.reason.strip()
    if not reason:
        raise HTTPException(422, "a re-run needs a reason")
    row = deps._work_item_row(st, wid)
    await deps.refuse_if_taken_over(st, wid)
    node_id = row["current_node_id"]
    node = ci_reruns.node_of(store.materialized_chain_of(row), node_id)
    if not ci_reruns.waits_on_mr_ci(node) and ci_reruns.pipeline_waits(node):
        return await _rerun_pipeline(st, wid, row, node, reason, request)
    # Ahead of the worktree: an item on any other node is a 409, not a 404.
    if not ci_reruns.waits_on_mr_ci(node):
        raise HTTPException(
            409,
            f"{node_id} does not wait on merge-request CI; only its fix loop can re-run CI",
        )
    by_person = ci_reruns.stopped_for_a_person(row)
    if by_person:
        when_free.refuse_if_claimed()
        deps.forbid_self_action(st, request, wid)
        cycle = None
    else:
        cycle = st.db.read(lambda c: ci_reruns.open_fix_cycle(c, wid, node_id))
        if cycle is None:
            raise HTTPException(409, f"no fix attempt is running on {node_id}")
        if st.db.read(lambda c: ci_reruns.reruns(c, wid, node_id, after_seq=cycle["seq"])):
            raise HTTPException(409, "CI was already re-run in this fix attempt")
    worktree = inplace.item_folder(st.run_dirs, row)
    if not worktree.is_dir():
        raise deps.worktree_missing(row)

    branch = store.branch_for(row)
    repo_entry = deps.launch(st, row["repo"]).repo_entry
    try:
        forge = await forge_mod.item_forge(st.db, row, repo_entry, *deps.forges_now(st))
        head = await forge_mod.git._head_sha(worktree, branch)
        # The pipeline `ci_poll` pinned for this head, if it did (Kraft-ivh1).
        pinned = row["ci_pipeline_ref"] or ""
        pipeline_id = ""
        if ":" in pinned:
            pinned_sha, pinned_id = pinned.split(":", 1)
            if pinned_sha == head:
                pipeline_id = pinned_id
        ci = await forge.ci_status(
            repo=worktree, mr=forge_mod.MR(number=0, url=""), branch=branch, pipeline_id=pipeline_id
        )
        if ci.sha and head and ci.sha != head:
            raise HTTPException(409, "CI is not for the branch's current head")
        if ci.state != "failed":
            raise HTTPException(409, f"CI is {ci.state}: nothing failed to re-run")
        reran = await forge.retry_jobs(repo=worktree, ci=ci)
    except forge_mod.ForgeError as exc:
        raise HTTPException(502, str(exc)) from exc
    if not reran:
        raise HTTPException(409, "no failed job here can be re-run by Kraft")

    payload = {
        "node_id": node_id,
        # None for a person's: no fix attempt is open.
        "cycle": cycle["payload"].get("cycle") if cycle else None,
        "reason": reason,
        "jobs": [j.name for j in ci.failed_jobs],
        "reran": list(reran),
    }
    await st.db.write(lambda c: events.append(c, wid, ForgeEvent.CI_RERUN_REQUESTED, payload))
    if by_person:
        return await _retry(wid, Retry(), request)
    return {"work_item_id": wid, "reran": list(reran), "jobs": payload["jobs"]}
