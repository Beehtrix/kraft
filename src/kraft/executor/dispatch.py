from __future__ import annotations

import asyncio
import contextlib
import fnmatch
import json
import logging
import re
import shlex
import sqlite3
import stat
import traceback
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import NamedTuple

from kraft import builtins as _builtins
from kraft import caps as _caps
from kraft import carried as _carried
from kraft import ci_reruns, events, ids, inplace, item_paths, node_runs, outputs, store
from kraft import config as _config
from kraft import findings as _findings
from kraft import overrides as _overrides
from kraft import policy as _policy
from kraft import skill as _skill
from kraft import usage as _usage
from kraft.adapters import agent as _agent
from kraft.adapters import forge as _forge
from kraft.adapters import subprocess as _subprocess
from kraft.adapters.forge import open_threads
from kraft.adapters.forge.replies import owed as _owed
from kraft.addons import load as _addons_load
from kraft.automated_review import Reviewers, as_reviewers
from kraft.config import RepoEntry
from kraft.executor import entry, prompts, stops
from kraft.executor import fallback as _fallback
from kraft.executor import read_only as _read_only
from kraft.executor import reply_round as _reply_round
from kraft.executor.context import (
    _ADVANCING,
    BASE_MOVED,
    BUDGET,
    CHECKOUT_REFUSED,
    CONFIG_ERROR,
    CONFLICT,
    ENDED_EARLY,
    INFRA_STOP,
    LANDED_UNREVIEWED,
    MERGE_REJECTED,
    RATE_LIMITED,
    READ_ONLY_VIOLATED,
    REPAIR_DOUBTED,
    SCOPE,
    TIME_CAPPED,
    UNREVIEWED_HEAD,
    WAIT_TIMED_OUT,
    WAITING,
    LaunchContext,
    Steer,
)
from kraft.remote import launch as _remote_launch
from kraft.remote import local_link as _local_link
from kraft.remote import placement
from kraft.remote import protocol as _remote_protocol
from kraft.remote import runs as _remote_runs
from kraft.store import _now as _now
from kraft.templates import revision
from kraft.templates.models import (
    PATH_SEPARATOR,
    AgentInput,
    AgentTask,
    BuiltinAction,
    BuiltinTask,
    ExecutionMode,
    ForgeAction,
    ForgeTask,
    ResolvedNode,
    ResolvedStep,
    ResolvedTask,
    SubprocessTask,
    TaskScope,
    TestSuite,
    resolve_reads,
)
from kraft.vocab import (
    ADVANCING,
    COMMAND_FINISHED,
    LIVE,
    UNFINISHED,
    ChainEvent,
    GateEvent,
    LimitEvent,
    RemoteEvent,
    SandboxEvent,
    SessionEvent,
    SessionStatus,
    StopKind,
    WorkItemEvent,
    WorkItemStatus,
)
from kraft.worker import kit as _kit
from kraft.worker import sandbox as _sandbox
from kraft.worker import steering as _steering
from kraft.worker.env import TEST_ENV
from kraft.worker.worktree_read import read_no_follow

logger = logging.getLogger(__name__)

#: How long a local step waits at placement for the local worker before it parks.
LOCAL_WORKER_WAIT_S = 10.0


def _current_base_ref(db, work_item_id: str) -> str | None:
    row = db.read(
        lambda c: c.execute(
            "SELECT base_ref FROM work_items WHERE id = ?", (work_item_id,)
        ).fetchone()
    )
    return row["base_ref"] if row else None


async def _effective_base(db, work_item_row, worktree, *, member: bool) -> str | None:
    """The commit verification measures the whole branch from: where the branch
    now forks from the base branch's remote-tracking ref, when the stored
    `base_ref` is an ancestor of that fork point -- an agent that rebased in its
    own session took in newer base commits, which are not the item's own -- else
    the stored `base_ref`.

    No fetch (verification must not wait on the network; an agent that rebased
    fetched first) and no write (`base_ref` is unchanged, so a diff does not
    change under an item nothing touched). Any failure keeps the stored value,
    never `None`: `None` reads as "no diff" and runs the full suite. A workspace
    member keeps it too -- the root's `base_ref` says nothing of its history.
    """
    stored = _current_base_ref(db, work_item_row["id"])
    if stored is None or member:
        return stored
    try:
        branch = await _builtins.base_branch(db, work_item_row["id"], Path(work_item_row["repo"]))
        cwd = Path(worktree)
        fork = _config.git_read(
            cwd, "merge-base", "HEAD", f"refs/remotes/origin/{branch}", expected_failure=True
        )
        if fork and (
            _config.git_read(
                cwd, "merge-base", "--is-ancestor", stored, fork, expected_failure=True
            )
            is not None
        ):
            return fork
    except Exception:
        logger.debug("could not read the fork point for %s", work_item_row["id"], exc_info=True)
    return stored


def _is_member_run(work_item_row, repository: str | None) -> bool:
    """Whether a fanned-out run is for a workspace member, not the item's root."""
    snapshot = store.materialized_chain_of(work_item_row)
    return repository is not None and snapshot is not None and repository != snapshot.target.root


def _path_matches(path: str, patterns: list[str]) -> bool:
    """Gitignore-style precedence over one scope's own `paths` list: the last
    pattern `path` matches wins, so a later `!excl/**` overrides an earlier
    inclusive glob (test-scope design §3.4)."""
    matched = False
    for pattern in patterns:
        if pattern.startswith("!"):
            if fnmatch.fnmatchcase(path, pattern[1:]):
                matched = False
        elif fnmatch.fnmatchcase(path, pattern):
            matched = True
    return matched


def _matched_scopes(scopes: list[dict], changed_paths: list[str]) -> list[dict]:
    """Scopes covering `changed_paths`, deduped and in `scopes`' own order.

    Fails open in both directions the design calls out: a changed path
    matching no scope at all, or an empty diff to begin with, runs every
    scope rather than guess. Under-testing is the bug this exists to close;
    it must never reopen it here (test-scope design §3.5).
    """
    hit: set[int] = set()
    for path in changed_paths:
        path_hit = {i for i, scope in enumerate(scopes) if _path_matches(path, scope["paths"])}
        if not path_hit:
            return list(scopes)
        hit |= path_hit
    return [scopes[i] for i in sorted(hit)] if hit else list(scopes)


#: Statuses a scope-loop iteration can return that say nothing about the code
#: under test -- a human paused the item, the scope's own command could not
#: launch, or a rate limit was hit. C2 (Kraft-s7c04.9) stops the scope loop
#: from short-circuiting on a genuine test failure, but these three still end
#: it early: none of them are evidence a later scope would tell us anything
#: about, and for `paused`/`CONFIG_ERROR` running more subprocesses after one
#: would be actively wrong (a human asked everything to stop; the next
#: scope's binary may be missing too).
_SCOPE_STOP_STATUSES = frozenset(s for s, tier in SCOPE.items() if tier == "stop")


def _last_own_round_head(
    db, work_item_id: str, node_id: str, task_hook: str, round: int
) -> str | None:
    """The head `round - 1`'s dispatch of `task_hook` on this exact `node_id`
    ran at, if every scope in that dispatch finished `done` -- otherwise
    `None` (C7 review fix, Kraft-s7c04.14).

    `prompts.last_review_session` is the wrong source for this: it is keyed
    on `(work_item_id, hook_point)` alone, not `node_id`, and takes the
    latest `done` row regardless of its siblings. For a while (C1,
    Kraft-s7c04.8, reverted 2026-09-16) `on.test.run` was dispatched by both
    `implementation` and `verify` under that one hook_point, with one
    session row per scope -- so that query would have let one node's head
    stand in for the other's (verify's round 0 reading C1's head and seeing
    an empty diff, breaking the spec's "first round selects from the full
    branch diff"). That reason for scoping to `node_id` is gone with C1, but
    the other one is independent and still live: it also stops one passing
    scope's row from standing in for a dispatch whose sibling scope failed
    (the `retry_after_cap` path: scope A failed, scope B passed, the counter
    reset wipes the round, and a later HEAD move would otherwise be missed
    because a passing B's row still reads as "reviewed"). Scoping to this
    node's own previous round, and requiring every row in it to be `done`
    with the same `head_sha`, closes both. Coarser than tracking exactly
    which scope(s) failed: precise per-scope identity would need scope
    identity persisted on the session row, which this batch does not add.
    Treating *any* failure (or an inconsistent head across siblings) as "not
    clean" can only over-select, matching `_matched_scopes`' own fail-open
    posture.
    """
    rows = [
        r
        for r in db.read(lambda c: store.sessions_for_round(c, work_item_id, node_id, round - 1))
        if r["hook_point"] == task_hook
    ]
    if not rows or any(r["status"] != SessionStatus.DONE for r in rows):
        return None
    heads = {r["head_sha"] for r in rows}
    return heads.pop() if len(heads) == 1 else None


def _scope_table(repo_entry: RepoEntry | None) -> list[dict]:
    """The repository's test scopes as verify runs them, before any selection:
    `{paths, cmd, targeted_cmd, area, setup, group}` each, the commands and `setup`
    split into argv; `targeted_cmd` is None for a scope that declares none, and
    `group` its `concurrency_group`, or None."""
    if repo_entry is None:
        return []
    repo_scopes = [s.model_dump() for s in repo_entry.test_scopes or ()]
    if not repo_scopes and repo_entry.test_command:
        # Wrapped here, at the point of use, never in the loaded entry: a
        # re-save would persist it (`config.TestScope`, Kraft-9wzy).
        repo_scopes = [{"paths": ["**"], "command": repo_entry.test_command}]
    # One table after resolution: the repository's scopes, then each area's,
    # every area scope carrying the setup it needs first
    # (`repository-area-can-declare-setup-and-test-scopes`).
    area_scopes = [
        {**scope, "area": name, "setup": area.get("setup")}
        for name, area in repo_entry.areas.items()
        for scope in (area.get("verification") or {}).get("test_scopes") or []
    ]
    return [
        {
            "paths": s["paths"],
            "cmd": shlex.split(s["command"]),
            "targeted_cmd": shlex.split(s["targeted_command"])
            if s.get("targeted_command")
            else None,
            "area": s.get("area"),
            "setup": shlex.split(s["setup"]) if s.get("setup") else None,
            "group": s.get("concurrency_group"),
        }
        for s in [*repo_scopes, *area_scopes]
    ]


def _select_scopes(
    db,
    work_item_id: str,
    worktree,
    node_id: str,
    task_hook: str,
    round: int,
    repo_entry: RepoEntry | None,
    *,
    base: str | None = None,
) -> tuple[list[dict], list[str] | None]:
    """The scopes the `kraft.verify_changed_test_scopes` builtin should run
    (test-scope design §3.2-3.3, C7 Kraft-s7c04.14), and the changed paths
    they were selected from: `None` when there is no diff at all (no base
    commit, or git cannot diff it), `[]` for a diff that is empty, and
    `([], None)` for a repo with no scopes. Their sandbox is the item's
    (`item_sandbox`).

    Pulled out of `dispatch_node`'s subprocess branch (batch-c1 spec Task 3).
    C1 briefly gave `implementation` its own `on.test.run` dispatch through
    this same function, so the two computed scopes identically by
    construction; C1 was reverted (Kraft-s7c04.8, 2026-09-16) because a gate
    dispatched after the session exits cannot be acted on by it. `verify` is
    this function's only caller now, and the same-selection property C1 was
    after is no longer conveyed to the implementation agent: its prompt note
    (`prompts.scope_note`) tells it to run its own tests by path and leave the
    suite to verify (Kraft-jl7un).

    The commands are the repo's, and only the repo's. V1 has no registry to
    fall back to and deliberately no command on the task: the task names an
    action Kraft owns, and what that action runs is a property of the
    repository (`repository-area-can-declare-setup-and-test-scopes`). A
    hardcoded single command is how verify ends up running something CI does
    not, or the wrong stack's suite entirely (Kraft-579, Kraft-9wzy).
    A bare `test_command` is read as a single `["**"]` scope, so this is one
    shape regardless of which field an operator set; a repo that declares
    neither returns no scopes at all and the caller stops for a human rather
    than inventing a command.

    C7: round 0 (and a round-0 re-entry, e.g. after `retry_after_cap` wipes
    the round counter) always selects from the whole branch diff since
    `base_ref` -- the spec's first acceptance criterion, and the only choice
    that can't mistake a different node's gate dispatch, or a still-open
    round, for "already reviewed". Only a round that follows this exact
    `(node_id, task_hook)`'s own fully clean previous round (`done`, every
    sibling scope, one shared `head_sha` -- `_last_own_round_head`) narrows
    the diff to what changed since then, because `6c712ea8` ran a
    13-minute `just ci-test` for a frontend-only fix. That alone would
    under-test once C2 lets a round go red on more than one scope: a round
    following any failure at this hook does not trust the incremental diff
    at all and falls back to the whole-branch diff (`_last_own_round_head`
    itself returns `None` for an unclean round, which collapses to
    `base_ref` below), unioning in every scope from that round rather than
    only the one(s) that failed. Selecting less is only ever safe for a
    scope that passed.
    """
    scopes = _scope_table(repo_entry)
    if not scopes:
        return [], None
    # `base` is the effective base the async caller worked out; without one,
    # the stored `base_ref`.
    base_ref = base if base is not None else _current_base_ref(db, work_item_id)
    # `since` is the diff's lower bound: round <= 0 always measures the whole
    # branch (never reads another round or another node's head), and only a
    # round that follows this exact node's own fully clean previous round at
    # this hook narrows it -- everything else (an unclean previous round, a
    # `since` `git` no longer knows about, no previous round at all) falls
    # through to the whole branch.
    since = _last_own_round_head(db, work_item_id, node_id, task_hook, round) if round > 0 else None
    if (
        since
        and _config.git_read(Path(worktree), "rev-parse", "--verify", f"{since}^{{commit}}") is None
    ):
        since = None
    since = since or base_ref
    # `--no-renames`: a path moved out of a scope lists both sides, so a
    # scope-less destination cannot hide the source from selection or from a
    # targeted command. `core.quotePath=false`: a non-ASCII name reaches the
    # list as itself, not git's quoted `"caf\303\251.py"`. `strip=False`: the
    # default strip eats a leading space in the first file name.
    diff = (
        _config.git_read(
            Path(worktree),
            "-c",
            "core.quotePath=false",
            "diff",
            "--name-only",
            "--no-renames",
            f"{since}...HEAD",
            strip=False,
        )
        if since
        else None
    )
    paths = None if diff is None else diff.splitlines()
    to_run = scopes if paths is None else _matched_scopes(scopes, paths)
    return to_run, paths


async def config_error_session(db, run_dirs, common: dict, log: str) -> str:
    """A task that could not start, recorded as its own session (Kraft-579).

    `CONFIG_ERROR` is terminal at every tier (`context.SCOPE`), so the row is
    what a human reads to find out why -- without it the stop would name a task
    with no session to open.
    """
    _, log_path, result_path = await _builtins.start_session(db, run_dirs, **common)
    return await _builtins.finish_session(
        db,
        log_path,
        result_path,
        session_id=common["session_id"],
        work_item_id=common["work_item_id"],
        status=CONFIG_ERROR,
        log=log,
    )


#: `just`'s own error for a recipe its justfile lacks, as it starts a line of its stderr.
_NO_RECIPE = re.compile(r"^error: justfile does not contain recipe `([^`]+)`", re.I | re.M)
#: The line Kraft appends naming it, which the stop then reads as its cause.
NO_RECIPE_LINE = "kraft: no just recipe"


def _no_recipe(task_path: str, base: str) -> Callable[[str, Path, int], str]:
    """`post_resolve` for a `just` test scope: a recipe the item's justfile
    lacks is configuration, not a test failure (Kraft-3y2o1). A repair session
    cannot add a recipe the scope's base never had, so the scope ends
    `config_error` and the item stops naming the recipe and its base."""

    def resolve(status: str, log_path: Path, _returncode: int) -> str:
        if status != "failed":
            return status
        with open(log_path, "rb") as fh:
            fh.seek(max(0, fh.seek(0, 2) - 65536))
            found = _NO_RECIPE.search(fh.read().decode(errors="replace"))
        if found is None:
            return status
        with open(log_path, "a") as fh:
            fh.write(
                f"\n{NO_RECIPE_LINE} `{found[1]}` in this item's justfile (its base is {base}): "
                "rebase it onto a base that has the recipe, "
                "or change the test scope in repos.yaml\n"
            )
        return CONFIG_ERROR

    return resolve


def _is_group(runner: str | None) -> bool:
    return _remote_launch.is_group(runner)


async def _place_group(
    db, run_dirs, stack, task, node, row, launch, runner, common, t, *, resume: bool
):
    """`(blocked, placed)`: `blocked` is None to go on, else the status that stops or parks the
    step; `placed` the `Placement` holding the slot a step on a group was given. A scope-running
    step holds none here: each scope places itself."""
    blocked = await _check_filing(db, run_dirs, task, row, launch, runner, common)
    if blocked is not None:
        return blocked, None
    if isinstance(t, BuiltinTask):
        return None, None
    repos = [launch.repo_entry] if launch and launch.repo_entry else []
    p = await stack.enter_async_context(
        _remote_launch.placed(
            db,
            row,
            node.id,
            task.path,
            runner,
            repos,
            session_key=ids.session_ref(row["id"], common["session_id"]),
            resume=resume,
            can_park=True,
        )
    )
    if p.refusal:
        return await config_error_session(db, run_dirs, common, f"{task.path}: {p.refusal}\n"), None
    if p.wait:
        await _note_waiting(db, row, node, task, p.wait)
        return WAITING, None
    return None, p


async def _check_filing(db, run_dirs, task, row, launch, runner, common):
    """A `config_error` session's status for a runner that cannot hold, else None."""
    runs = _remote_runs.current()
    if runs is None:
        return await config_error_session(
            db,
            run_dirs,
            common,
            f"{task.path}: runner {runner!r} needs machines, and this process has none\n",
        )
    repos = [launch.repo_entry] if launch and launch.repo_entry else []
    problems = placement.filing_problems(
        [runner],
        workers=runs.hub.file,
        repos=repos,
        in_place=inplace.is_in_place(row),
        repo_path=row["repo"],
        members=_builtins.item_mounts(row),
    )
    if problems:
        return await config_error_session(db, run_dirs, common, f"{task.path}: {problems[0]}\n")
    return None


async def _place(db, run_dirs, task, node, row, launch, runner, common):
    """None to go on; otherwise the status that stops or parks the step: a `config_error` session
    for a placement that cannot hold, `WAITING` while the machine is offline or full."""
    blocked = await _check_filing(db, run_dirs, task, row, launch, runner, common)
    if blocked is not None:
        return blocked
    runs = _remote_runs.current()
    repos = [launch.repo_entry] if launch and launch.repo_entry else []
    pinned = (
        db.read(lambda c: store.pinned_machine(c, row["id"], node.id))
        if runner == placement.ANY
        else None
    )
    verdict = runs.hub.decide(runner, repos, pinned=pinned)
    if verdict.refusal:
        return await config_error_session(db, run_dirs, common, f"{task.path}: {verdict.refusal}\n")
    if verdict.wait:
        await _note_waiting(db, row, node, task, verdict.wait)
        return WAITING
    return None


async def _note_waiting(db, row, node, task, reason: str) -> None:
    """Say on the board that this step is waiting, once per reason: a walk re-entered while
    the wait goes on writes nothing new."""
    payload = {"task": task.path, "node_id": node.id, "reason": reason}

    def write(c):
        last = c.execute(
            "SELECT payload FROM events WHERE work_item_id = ? AND type = ? "
            "ORDER BY seq DESC LIMIT 1",
            (row["id"], RemoteEvent.STEP_WAITING),
        ).fetchone()
        if last is None or json.loads(last["payload"]) != payload:
            events.append(c, row["id"], RemoteEvent.STEP_WAITING, payload, node_id=node.id)

    await db.write(write)


async def _await_local_worker(db, row, node, task) -> str | None:
    """`WAITING` when the local worker is not connected (it is starting, or being restarted) and
    does not come up within `LOCAL_WORKER_WAIT_S`; else None. Before any session row, lease or
    egress exists, so the wait costs the item nothing and a server restart during it parks nothing.
    A local step never runs in this process instead."""
    link = _local_link.current()
    if link is None or link.connected:
        return None
    try:
        await asyncio.wait_for(link.wait_connected(), LOCAL_WORKER_WAIT_S)
    except TimeoutError:
        await _note_waiting(db, row, node, task, "waiting for local")
        return WAITING
    return None


async def skipped_session(db, run_dirs, common: dict, log: str) -> str:
    """A task with nothing to do, recorded as a session that finished clean with
    no findings. It carries no head: a session at a head is a review of it
    (`prompts.last_review_session`), and this one reviewed nothing, so it must
    not stand in for the previous review of a later round."""
    _, log_path, result_path = await _builtins.start_session(
        db, run_dirs, **{**common, "head_sha": None}
    )
    return await _builtins.finish_session(
        db,
        log_path,
        result_path,
        session_id=common["session_id"],
        work_item_id=common["work_item_id"],
        status="done",
        log=log,
        findings=[],
    )


async def time_capped_session(db, run_dirs, common: dict, hit: _caps.Hit) -> str:
    """A launch a spent time cap refused, recorded as its own session: it
    exits `capped_out`, and `LimitEvent.TIME_CAP_REACHED` names the scope and the cap, so the
    stop and analytics read it the same as a run killed at its deadline."""
    _, log_path, result_path = await _builtins.start_session(db, run_dirs, **common)
    await _builtins.finish_session(
        db,
        log_path,
        result_path,
        session_id=common["session_id"],
        work_item_id=common["work_item_id"],
        status="capped_out",
        log=f"not started: {hit.reason}\n",
    )
    await db.write(
        lambda c: events.append(
            c,
            common["work_item_id"],
            LimitEvent.TIME_CAP_REACHED,
            hit.payload(
                node_id=common["node_id"],
                task=common["hook_point"],
                session_id=common["session_id"],
            ),
        )
    )
    return TIME_CAPPED


def scope_policy(
    row, scope: ResolvedNode | ResolvedStep | ResolvedTask, repository: str | None = None
) -> _policy.InstancePolicy:
    """The effective policy `scope` runs under, from its item's snapshot
    (`MaterializedChain.policy_for`) -- `repository`'s own when the task is
    fanned out to one (Kraft-jc39p). A V1 walk only ever runs a chain read out
    of that snapshot, so a row without one has no policy anyone could know --
    and running it unbounded is the silent reading this refuses."""
    snapshot = store.materialized_chain_of(row)
    if snapshot is None:
        raise LookupError(f"work item {row['id']} has no materialized chain to read policy from")
    return snapshot.policy_for(scope, repository)


class SandboxUnresolved(RuntimeError):
    """`item_sandbox` could not tell which sandbox an item runs in (Kraft-9t2dp).
    A `RuntimeError`, so the walk's entry keeps stopping on it as before; every
    launch door (`dispatch_node`, `gate_review.review`, `escalate.dispatch`)
    catches this type and records a `config_error` session naming the cause,
    never a host launch and never an unattributed crash."""


class InPlaceSandboxed(SandboxUnresolved, _config.ConfigError):
    """A sandbox reached an in-place item after filing, from a repository's
    live entry: refused like an unresolved one at every launch door, and a
    `config` stop on the walk."""


def item_sandbox(row, launch: LaunchContext | None) -> dict | None:
    """`_item_policy` as every launch runs it: a `kind: kit` lowered from
    the cache to the `kind: docker` policy that runs it, plus `kit: <ref>`
    (spec §9.4). A Kit never fetched (`ensure_kit`) or refused is
    `SandboxUnresolved` naming it, so nothing launches."""
    policy = _item_policy(row, launch)
    if policy is not None and store.is_in_place(row):
        snapshot = store.materialized_chain_of(row)
        where = (
            "its chain or its own policy"
            if snapshot is not None and snapshot.item_sandbox() is not None
            else "'sandbox' on its repos.yaml entry"
        )
        raise InPlaceSandboxed(f"in-place items run unsandboxed; {where} turns a sandbox on")
    if policy is None or policy.kind != "kit":
        return policy.model_dump() if policy is not None else None
    try:
        lowered = _kit.lowered(policy.kit)
    except (_kit.KitRefused, _config.ConfigError) as exc:
        raise SandboxUnresolved(f"the Kit {policy.kit} cannot be used: {exc}") from exc
    if lowered is None:
        raise SandboxUnresolved(
            f"the Kit {policy.kit} has not been fetched here yet; retry the item to fetch it"
        )
    return {**lowered.policy.model_dump(), "kit": policy.kit}


def frozen_repo_entry(row, entry: RepoEntry | None) -> RepoEntry | None:
    """`entry` as a launch of this item passes it to a worker: for an item
    sandboxed at filing, its `env:` and `env_passthrough` cut to the names it
    was filed with (`MaterializedChain.repository_env_names`), so a later
    `repos.yaml` edit can drop a name but never add one (Kraft-8g7fp). A
    repository with no frozen entry passes none. Anything else: `entry`."""
    snapshot = store.materialized_chain_of(row) if row is not None else None
    frozen = snapshot.repository_env_names if snapshot is not None else None
    if entry is None or frozen is None:
        return entry
    names = set(frozen.get(entry.path, ()))
    return entry.model_copy(
        update={
            "env": {k: v for k, v in entry.env.items() if k in names},
            "env_passthrough": [n for n in entry.env_passthrough if n in names],
        }
    )


async def ensure_kit(row, launch: LaunchContext | None) -> tuple[_kit.Fetched, _kit.Lowered] | None:
    """Fetch and lower the item's Kit, if it runs in one, before anything
    reads its sandbox: the walk before the worktree, dispatch before a
    launch (spec §9.5). `SandboxUnresolved` naming the Kit and why."""
    policy = _item_policy(row, launch)
    if policy is None or policy.kind != "kit":
        return None
    try:
        return await _kit.resolve(policy.kit)
    except (_kit.KitRefused, _config.ConfigError, OSError) as exc:
        raise SandboxUnresolved(f"the Kit {policy.kit} cannot be used: {exc}") from exc


async def record_kit(db, work_item_id: str, fetched: _kit.Fetched, lowered: _kit.Lowered) -> None:
    """`sandbox_kit_resolved`, once per item and Kit: what it was read from,
    and what of it Kraft skipped or ignored (SPEC §7.3's record)."""

    def write(conn) -> None:
        if conn.execute(
            "SELECT 1 FROM events WHERE work_item_id = ? AND type = ? "
            "AND json_extract(payload, '$.kit') = ?",
            (work_item_id, SandboxEvent.KIT_RESOLVED, lowered.kit),
        ).fetchone():
            return
        events.append(
            conn,
            work_item_id,
            SandboxEvent.KIT_RESOLVED,
            {
                "kit": lowered.kit,
                "manifest": fetched.manifest,
                "skipped": list(lowered.skipped),
                "ignored": list(lowered.ignored),
            },
        )

    await db.write(write)


def _item_policy(row, launch: LaunchContext | None) -> _policy.SandboxPolicy | None:
    """The sandbox every project-controlled launch of this item runs in, or
    None for an item nothing sandboxes -- the one resolution (Ruling 189).
    Every task, recovery, judge, escalation turn, gate review, test scope,
    area setup and the repository's `setup_command` reads it here: a sandbox
    wraps the item, not the scope that set it, because once one task has run
    in it the worktree is the worker's to write (Kraft-p8nem, Kraft-h10e5).

    Whichever scope of the snapshot froze one wins, and the entry's live value
    -- `false` included -- cannot turn it off (Ruling 105: `sandbox` only
    tightens); without one, the entry's live value applies.
    `SandboxUnresolved` when that cannot be told: a snapshot freezing two
    (filed before the ruling), repositories setting two live, or a poisoned
    `repos.yaml` -- unreadable is never "no sandbox"."""
    snapshot = store.materialized_chain_of(row)
    try:
        frozen = snapshot.item_sandbox() if snapshot is not None else None
        if frozen is not None:
            return frozen
        # Every repository the item launches against, members included: a
        # member's live sandbox wraps the root's runs too.
        entries = [launch.repo_entry, *launch.repositories.values()] if launch else []
        live = list(dict.fromkeys(s for e in entries if e and (s := e.effective_sandbox)))
    except (_policy.PolicyError, _config.ConfigError) as exc:
        raise SandboxUnresolved(f"cannot tell whether {row['id']} runs sandboxed: {exc}") from exc
    if len(live) > 1:
        raise SandboxUnresolved(
            f"{row['id']}'s repositories set different sandboxes "
            f"{[s.model_dump() for s in live]!r} in repos.yaml: "
            "a sandbox wraps the whole work item, so they must agree"
        )
    return live[0] if live else None


def frozen_steering(row) -> dict:
    """What `resolve_agent_task` takes from this item's snapshot, frozen at
    intake: the task steering, the repository steering, and the add-on
    versions its chain was resolved through."""
    snapshot = store.materialized_chain_of(row)
    if snapshot is None:
        return {"steering": None, "repository_steering": None, "addons": None}
    return {
        "steering": snapshot.chain.steering,
        "repository_steering": snapshot.repository_steering,
        "addons": snapshot.chain.addons,
    }


#: One restore at a time: two launches that need the same store wait for the
#: one restore of it, and the second finds it there.
_restoring = asyncio.Lock()


async def restore_pins(row) -> None:
    """Put back any add-on store this item pinned that is gone, before a
    launch reads it. Off the event loop: it may fetch. A store that cannot be
    restored is left missing, and the launch that needs it stops and says why
    (`resolve_agent_task`)."""
    pins = frozen_steering(row)["addons"]
    if not pins:
        return
    pinned = tuple(p for p in _addons_load.for_item(pins, repo_id=None) if p.namespace in pins)
    if any(not p.root.is_dir() for p in pinned):
        async with _restoring:
            await asyncio.to_thread(_addons_load.restore_missing, pinned)


def _item_root(row, worktree, repository: str | None) -> Path:
    """The item's own worktree: `worktree` itself, or for a run `_fan_out`
    made for a member `repository`, the root its mount sits in."""
    snapshot = store.materialized_chain_of(row)
    mounts = snapshot.target.mounts.values() if snapshot is not None and repository else ()
    path = next((m.path for m in mounts if m.repository == repository), None)
    return Path(worktree) if path is None else Path(worktree).parents[len(Path(path).parts) - 1]


def _fan_out(row, worktree, launch: LaunchContext | None) -> list[tuple[str, Path, LaunchContext]]:
    """Where a `scope: each_repository` task runs: once per repository the
    item's frozen target selects -- the root in the assembled checkout, each
    member in its own mount -- with that repository's own entry
    (`task-may-explicitly-fan-out-by-repository`). One repository is one
    run, in the ordinary context: returns `[]`."""
    snapshot = store.materialized_chain_of(row)
    if snapshot is None or snapshot.target.kind != "workspace":
        return []
    target = snapshot.target
    entries = launch.repositories if launch is not None else {}
    base = launch or LaunchContext(repo_entry=None)
    runs = [(target.root, Path(worktree), base)] if target.root else []
    for mount in target.mounts.values():
        entry = entries.get(mount.repository)
        runs.append(
            (mount.repository, Path(worktree) / mount.path, replace(base, repo_entry=entry))
        )
    return runs


#: Why a scope that declares a `targeted_command` ran its full `command`,
#: on the round's `test_scopes_selected` event (`full_reason`).
FULL_NO_DIFF = "no changed-file list: the item has no base commit, or git could not diff it"
FULL_BY_SUITE = "the task's suite is full"


def _selected_commands(to_run: list[dict]) -> list[str]:
    """The commands a selection runs, in order: each area's setup once, ahead of its first scope."""
    out: list[str] = []
    for scope in to_run:
        for argv in (scope["setup"], scope["cmd"]):
            if argv and (command := shlex.join(argv)) not in out:
                out.append(command)
    return out


async def _save_carried(
    run_dirs,
    row,
    worktree,
    repo_entry: RepoEntry | None,
    *,
    suite: TestSuite,
    results: list[str],
    sandbox: dict | None,
    runner: str | None,
    base: str | None,
) -> None:
    """Save the item's carried files as the repo's newest copy, after a round
    that may have updated them. Only when every guard holds: a targeted round in
    which every scope passed, on this machine, outside a sandbox (its agent code
    could plant a record the host then trusts), in the item's own worktree (an
    in-place item's folder is the person's checkout, a workspace member's a
    mount below the root). `kraft.carried.save` itself saves only when a carried
    file differs from the baseline and `base`, the commit the branch forks from
    (`_effective_base`), is not older than the saved copy's. A failed save never
    fails verification."""
    if not (repo_entry and repo_entry.carry):
        return
    if suite is not TestSuite.TARGETED or not results or any(r != "done" for r in results):
        return
    if sandbox is not None or runner is not None:
        return
    if Path(worktree).resolve() != (run_dirs.worktrees / row["id"]).resolve():
        return
    try:
        saved = await asyncio.to_thread(
            _carried.save,
            run_dirs,
            row["repo"],
            Path(worktree),
            repo_entry.carry,
            item_paths.carried_record(run_dirs, row["id"]),
            base=base,
        )
    except OSError as exc:
        logger.warning("carried files of %s were not saved: %s", row["id"], exc)
        return
    if saved:
        logger.info("saved %s's carried files as %s's newest copy", row["id"], row["repo"])


async def _run_changed_test_scopes(
    db,
    run_dirs,
    task: ResolvedTask,
    node: ResolvedNode,
    work_item_row,
    worktree,
    *,
    common: dict,
    execution: ExecutionMode,
    suite: TestSuite,
    launch: LaunchContext | None,
    round: int,
    sandbox: dict | None,
    checkout: _sandbox.Checkout | None = None,
    time_cap: _caps.Deadline | None = None,
    runner: str | None = None,
    member: bool = False,
) -> str:
    """`kraft.verify_changed_test_scopes`: run the repo's own test scopes that
    the branch's changed paths select, and report one aggregate result.

    Every selected scope runs, not just the ones before the first failure (C2,
    Kraft-s7c04.9): on 49c0cefd the third scope -- ruff + 2,294 tests + intent
    -- never ran until 5h49m into verify because an earlier scope's failure
    short-circuited it, and every commit before that point was silently
    unverified. The aggregate still fails the node on any scope's failure; it
    just no longer costs a whole extra round to find out about a second,
    unrelated failure.

    Infra-level statuses are the one exception (`_SCOPE_STOP_STATUSES`): they
    say nothing about the code, and running further scopes after one cannot be
    trusted either -- a human paused the item, the next scope's own binary may
    be missing too, a rate limit applies to every scope alike.

    Sequential unless the task asks for parallel
    (`changed-test-scope-verification-is-sequential-by-default`): the scopes
    share one worktree, and two suites writing the same build artifacts is a
    flake nobody can reproduce. `parallel` is bounded by the number of selected
    scopes, which the repo's own table bounds.

    A selected scope that declares a `targeted_command` runs it in place of its
    `command` (`suite: targeted`, the default) whenever the round has a
    changed-file list, empty or not; with no list at all, or `suite: full`, it
    runs `command`, and the event says why (`full_reason`). The targeted
    command is handed `KRAFT_TEST_BASE`, the item's whole-branch base, and
    `KRAFT_CHANGED_FILES`, a file in the item's run folder (never the
    worktree) naming the paths the round was selected from.
    """
    repo_entry = launch.repo_entry if launch else None
    base = await _effective_base(db, work_item_row, worktree, member=member)
    to_run, paths = _select_scopes(
        db, work_item_row["id"], worktree, node.id, task.path, round, repo_entry, base=base
    )
    if not to_run and repo_entry is not None and repo_entry.test_command == "":
        # Declared, not missing: `test_command: ""` is a repository that has
        # no tests to run (a docs or infrastructure repo), as `setup_command:
        # ""` is one with nothing to prepare. Nothing runs, and the session
        # says so rather than passing silently.
        _, log_path, result_path = await _builtins.start_session(db, run_dirs, **common)
        return await _builtins.finish_session(
            db,
            log_path,
            result_path,
            session_id=common["session_id"],
            work_item_id=common["work_item_id"],
            status="done",
            log=f'{work_item_row["repo"]} declares test_command: "" (no tests) — nothing to run\n',
        )
    if not to_run:
        return await config_error_session(
            db,
            run_dirs,
            common,
            f"{task.path} verifies changed test scopes, but {work_item_row['repo']} declares "
            "neither test_scopes nor test_command in repos.yaml — there is nothing to run "
            'and Kraft will not guess a command (test_command: "" declares a repo with no '
            "tests)\n",
        )

    # Scope identity -> the targeted argv it runs this round. Empty when no
    # scope runs targeted: `suite: full`, no changed-file list, or none declares one.
    picks: dict[str, list[str]] = {}
    if suite is TestSuite.TARGETED and paths is not None:
        picks = {shlex.join(s["cmd"]): s["targeted_cmd"] for s in to_run if s["targeted_cmd"]}
    declares_one = any(s["targeted_cmd"] for s in to_run)
    full_reason = (
        None
        if picks or not declares_one
        else FULL_BY_SUITE
        if suite is TestSuite.FULL
        else FULL_NO_DIFF
    )
    # Refused here and not at load: loading would stop every item on an entry
    # that has one before its operator could read why.
    for scope in to_run:
        for argv in (scope["setup"], picks.get(shlex.join(scope["cmd"]), scope["cmd"])):
            if argv and (op := _config.shell_operator_in(argv)) is not None:
                shown = " ".join(w if w == op else shlex.quote(w) for w in argv)
                return await config_error_session(
                    db,
                    run_dirs,
                    common,
                    f"{task.path}: test command {shown!r} runs without a shell, so {op!r} is "
                    "passed to it as an argument and the rest never runs; write it as "
                    "sh -c '...' in repos.yaml\n",
                )
    no_recipe = None
    commands = (a for s in to_run for a in (s["setup"], s["cmd"], s["targeted_cmd"]))
    if any(a and Path(a[0]).name == "just" for a in commands):
        branch = await _builtins.base_branch(
            db,
            work_item_row["id"],
            Path(worktree) if member else Path(work_item_row["repo"]),
            member=member,
        )
        no_recipe = _no_recipe(task.path, branch)
    changed_files = item_paths.changed_files(run_dirs, work_item_row["id"], node.id, task.path)
    if picks:
        changed_files.parent.mkdir(parents=True, exist_ok=True)
        changed_files.write_text("".join(f"{p}\n" for p in paths or ()), encoding="utf-8")

    async def _run(cmd: list[str], targeted: bool = False, group: str | None = None) -> str:
        scope_common = {
            **common,
            "session_id": db.read(lambda c, w=common["work_item_id"]: store.new_session_id(c, w)),
        }

        def abandon() -> bool:
            return _item_paused(db, work_item_row["id"])

        async def go(on: str | None, claim, time_cap: _caps.Deadline | None) -> str:
            return await _subprocess.run_task(
                db,
                run_dirs,
                cmd=cmd,
                cwd=worktree,
                repo_entry=repo_entry,
                env={
                    **TEST_ENV,
                    **(
                        {
                            "KRAFT_CHANGED_FILES": str(changed_files),
                            **({"KRAFT_TEST_BASE": base} if base else {}),
                        }
                        if targeted
                        else {}
                    ),
                },
                # A sandbox does not mount the item's run folder: the list goes in read-only.
                ro_paths=(str(changed_files),) if targeted else (),
                sandbox=sandbox,
                checkout=checkout,
                time_cap=time_cap,
                runner=on,
                placed_claim=claim,
                post_resolve=no_recipe if Path(cmd[0]).name == "just" else None,
                concurrency_group=group,
                abandon=abandon,
                **scope_common,
            )

        try:
            if not _is_group(runner):
                return await go(runner, None, time_cap)

            async def attempt(on, claim, waited_s):
                return await go(on, claim, _remote_launch.extend(time_cap, waited_s))

            # Each scope places itself: one may run remote while the next runs locally.
            return await _remote_launch.run_placed(
                db,
                work_item_row,
                node.id,
                task.path,
                runner,
                [repo_entry] if repo_entry is not None else [],
                session_id=scope_common["session_id"],
                resume=False,
                attempt=attempt,
                concurrency_group=group,
                abandon=abandon,
            )
        except _remote_protocol.StepAbandoned:
            # A queued scope's item was paused (a broken base cannot cancel the walk): SCOPE
            # tier `stop`, so the round ends `paused` and `resume` runs the node again.
            return "paused"

    # What the round picked, before any of it runs: a node's view draws the scopes still to
    # come beside the ones that have started. One per repository, in the order they run, an
    # area's setup ahead of its first scope.
    await db.write(
        lambda c: events.append(
            c,
            work_item_row["id"],
            ChainEvent.TEST_SCOPES_SELECTED,
            {
                "node_id": node.id,
                "hook_point": task.path,
                "repository": common.get("repository"),
                "round": round,
                "commands": _selected_commands(to_run),
                "targeted": {identity: shlex.join(argv) for identity, argv in picks.items()},
                "full_reason": full_reason,
            },
        )
    )

    # An area's setup runs once, before the first of its scopes -- including
    # an area nobody chose at intake that the changed paths selected anyway
    # (`selected-test-scope-activates-its-area-setup`, `unexpected-area-
    # changes-are-tested`). A setup that does not finish is its scopes' result.
    setups: dict[str, asyncio.Task] = {}

    async def _scope(scope: dict) -> str:
        if scope["setup"]:
            if scope["area"] not in setups:
                setups[scope["area"]] = asyncio.ensure_future(_run(scope["setup"]))
            ready = await setups[scope["area"]]
            if ready != "done":
                return ready
        identity = shlex.join(scope["cmd"])
        return await _run(
            picks.get(identity, scope["cmd"]), targeted=identity in picks, group=scope.get("group")
        )

    if execution is ExecutionMode.PARALLEL:
        results = list(await asyncio.gather(*(_scope(s) for s in to_run)))
    else:
        results = []
        for scope in to_run:
            status = await _scope(scope)
            results.append(status)
            if status in _SCOPE_STOP_STATUSES:
                break
    await _save_carried(
        run_dirs,
        work_item_row,
        worktree,
        repo_entry,
        suite=suite,
        results=results,
        sandbox=sandbox,
        runner=runner,
        base=base,
    )
    stopped = next((s for s in results if s in _SCOPE_STOP_STATUSES), None)
    if stopped is not None:
        return stopped
    return next((s for s in results if s != "done"), "done")


def failed_test_scopes(
    db, work_item_id: str, node_id: str, task_hook: str, repo_entry: RepoEntry | None
) -> list[dict]:
    """What `scope_results` reports as failed, without its `passed`, `identity`
    and `targeted` keys: the stop's facts, naming the command that ran."""
    return [
        {k: v for k, v in entry.items() if k not in ("passed", "identity", "targeted")}
        for entry in scope_results(db, work_item_id, node_id, task_hook, repo_entry)
        if not entry["passed"]
    ]


def scope_results(
    db, work_item_id: str, node_id: str, task_hook: str, repo_entry: RepoEntry | None
) -> list[dict]:
    """The changed-test-scope builtin's latest run of `task_hook`, in the order
    it ran: `{command, identity, targeted?, scope?, exit_code?, area?, setup?,
    passed, session_id}` per scope that finished, `setup` marking an area's
    setup. `command` is the command that ran; `identity` is the scope's full
    command, which a scope that ran its targeted command (`targeted: True`)
    keeps, so the scope is one scope whichever command a round ran. A command
    still running or paused is neither passed nor failed and is left out.

    A stop names these so a person reads the command that went red, not the
    builtin's own id (R12a-03). The latest run is the rows created since the
    node was last entered (its newest `node_started`: a retry, or a
    re-measure after the node's repair) that share the newest row's round and
    head_sha, which one dispatch stamps once. A retry at an unchanged head
    measures at the same round and head as the attempt before it, so the
    entry is what keeps a command the operator has since replaced out of it.
    A scope run twice in the run, a task's own retry, counts by its later
    row, whichever of its commands that was.

    The row records the command it ran, not its scope or area, so both are
    read back off the repo's table by that command, and two scopes that share
    one command read as one: their later row, both scopes' paths, and an area
    only when they agree on it. A command the table no longer declares is read
    through the targeted commands the node's rounds recorded picking
    (`_picked_targeted`); one neither knows names no scope."""
    rows = db.read(
        lambda c: c.execute(
            "SELECT ws.id, ws.status, ws.round, ws.head_sha, ws.command, ws.log_path, "
            "ws.result_path "
            "FROM worker_sessions ws JOIN events e ON e.work_item_id = ws.work_item_id "
            "AND e.type = ? "
            "AND json_extract(e.payload, '$.session_id') = ws.id "
            "WHERE ws.work_item_id = ? AND ws.node_id = ? AND ws.hook_point = ? "
            "AND e.seq > (SELECT COALESCE(MAX(seq), 0) FROM events WHERE work_item_id = ? "
            "AND type = ? AND node_id = ?) ORDER BY e.seq",
            (
                SessionEvent.WORKER_SESSION_CREATED,
                work_item_id,
                node_id,
                task_hook,
                work_item_id,
                ChainEvent.NODE_STARTED,
                node_id,
            ),
        ).fetchall()
    )
    if not rows:
        return []
    newest = rows[-1]
    table = _scope_table(repo_entry)
    picked = _picked_targeted(
        p
        for p in (
            json.loads(payload)
            for (payload,) in db.read(
                lambda c: c.execute(
                    "SELECT payload FROM events WHERE work_item_id = ? AND type = ? "
                    "AND node_id = ? ORDER BY seq",
                    (work_item_id, ChainEvent.TEST_SCOPES_SELECTED, node_id),
                ).fetchall()
            )
        )
        if p.get("hook_point") == task_hook
    )
    latest: dict[str, sqlite3.Row] = {}
    for row in rows:
        if row["command"] and (row["round"], row["head_sha"]) == (
            newest["round"],
            newest["head_sha"],
        ):
            identity = _scope_identity(table, row["command"], picked)
            latest.pop(identity, None)
            latest[identity] = row
    results = []
    for row in latest.values():
        if row["status"] not in COMMAND_FINISHED:
            continue
        entry: dict = {"command": row["command"], **_scope_facts(table, row["command"], picked)}
        if (code := _exit_code(row)) is not None:
            entry["exit_code"] = code
        entry["passed"] = row["status"] == SessionStatus.DONE
        entry["session_id"] = row["id"]
        results.append(entry)
    return results


def _picked_targeted(payloads: Iterable[dict]) -> dict[str, str]:
    """The targeted command to the scope it stood for, from the `targeted`
    maps (`{identity: targeted command}`) of `test_scopes_selected` payloads.
    A payload without the key is an older event: every scope ran in full."""
    return {
        targeted: identity
        for p in payloads
        for identity, targeted in (p.get("targeted") or {}).items()
    }


def _scope_identity(table: list[dict], command: str, picked: Mapping[str, str] = {}) -> str:
    """The scope a recorded command belongs to, as its full command: itself,
    the scope that declares it as its targeted command, the scope a round
    recorded picking it for (`picked`, for one the table no longer declares),
    else the command alone (an area's setup, or a command nothing names)."""
    for s in table:
        if shlex.join(s["cmd"]) == command:
            return command
    for s in table:
        if s["targeted_cmd"] and shlex.join(s["targeted_cmd"]) == command:
            return shlex.join(s["cmd"])
    return picked.get(command, command)


def _scope_facts(table: list[dict], command: str, picked: Mapping[str, str] = {}) -> dict:
    """What the repo's table says a command is: its `identity` (the scope's full
    command), `targeted` when it is not that, `scope` (the paths the scope covers),
    `area` when the scopes sharing it agree on one, and `setup` when it is an
    area's setup and no scope's own. A command the table no longer declares keeps
    only what `picked` says of it."""
    identity = _scope_identity(table, command, picked)
    scopes = [s for s in table if shlex.join(s["cmd"]) == identity]
    setups = [s for s in table if s["setup"] and shlex.join(s["setup"]) == command]
    facts: dict = {"identity": identity}
    if identity != command:
        facts["targeted"] = True
    if scopes:
        facts["scope"] = ", ".join(p for s in scopes for p in s["paths"])
    areas = {s["area"] for s in scopes or setups}
    if len(areas) == 1 and (area := areas.pop()):
        facts["area"] = area
    if setups and not scopes:
        facts["setup"] = True
    return facts


def _scope_order(table: list[dict], command: str, picked: Mapping[str, str] = {}) -> float | None:
    """Where the table lists a command's scope: its index, or half before its
    area's first scope for that area's setup, which runs ahead of it. None for
    a command the table no longer declares."""
    identity = _scope_identity(table, command, picked)
    for i, s in enumerate(table):
        if shlex.join(s["cmd"]) == identity:
            return i
    for i, s in enumerate(table):
        if s["setup"] and shlex.join(s["setup"]) == command:
            return i - 0.5
    return None


def _scope_passed(status: str) -> bool | None:
    """Whether a command passed: None until it finishes, False for every way of not passing."""
    if status in ADVANCING:
        return True
    return None if status in UNFINISHED else False


def scope_runs(
    db,
    work_item_id: str,
    node_id: str,
    task_hook: str,
    entries: Callable[[str | None], RepoEntry | None],
    *,
    live: bool = True,
    passes: tuple[dict[str, int], dict[str, list[dict]]] = ({}, {}),
) -> list[dict]:
    """Every command the changed-test-scope builtin ran for `task_hook`, in the order it started,
    across the node's passes, their rounds and its repositories:
    `{session_id, pass, repository, round, command, identity, targeted?, passed, exit_code?, scope?,
    area?, setup?, order?, selected?}`. `passed` is None while the command is not finished.
    `command` is the command that ran and `identity` the scope's full command, which a round that
    ran the scope's targeted command (`targeted: True`) shares with one that ran it in full.
    `order` is where the table lists it, so a round's scopes draw in its order.

    `passes` is `store.session_passes`' answer for the item: a pass counts its rounds on its own,
    so a round of one is not the same-numbered round of another. A dispatch's picks belong to the
    pass of the first command started after them, and to the node's newest when none has.

    A scope its round picked (`test_scopes_selected`) and has not started comes last, `pending`
    with no session, named by the targeted command the round picked for it, if any, while the run
    `live`s on; `selected` marks every entry of a round that recorded its picks, so what it
    dropped is known before it ends. Only the latest dispatch of a repository
    and round counts: its picks, and the sessions after them. A command it picked that never started
    (an area's setup failed, a stop ended the loop) is not pending once the run has moved on, to the
    node's next round or past the node.

    `scope_results` says the same for the latest run only. This is what a node's view reads to draw
    each round's scopes beside the one before it: which repository ran which scope, and which scope
    a round picked that the round before did not. `entries` maps a session's repository (None: the
    item's own) to the entry whose table names its commands, read as today's table, as
    `scope_results` reads it."""
    rows = db.read(
        lambda c: c.execute(
            "SELECT ws.id, ws.status, ws.round, ws.command, ws.repository, ws.log_path, "
            "ws.result_path, e.seq "
            "FROM worker_sessions ws JOIN events e ON e.work_item_id = ws.work_item_id "
            "AND e.type = ? "
            "AND json_extract(e.payload, '$.session_id') = ws.id "
            "WHERE ws.work_item_id = ? AND ws.node_id = ? AND ws.hook_point = ? "
            "AND ws.command IS NOT NULL ORDER BY e.seq",
            (SessionEvent.WORKER_SESSION_CREATED, work_item_id, node_id, task_hook),
        ).fetchall()
    )
    selections = [
        (seq, json.loads(payload))
        for seq, payload in db.read(
            lambda c: c.execute(
                "SELECT seq, payload FROM events WHERE work_item_id = ? "
                "AND type = ? AND node_id = ? ORDER BY seq",
                (work_item_id, ChainEvent.TEST_SCOPES_SELECTED, node_id),
            ).fetchall()
        )
    ]
    selections = [(seq, p) for seq, p in selections if p.get("hook_point") == task_hook]
    session_pass, node_passes = passes

    def ran_in(row) -> int:
        return session_pass.get(row["id"], 1)

    newest_pass = len(node_passes.get(node_id, [None]))
    # Every pick, in order, with the pass it belongs to.
    dispatches: list[tuple[int, int, str | None, int, list[str], dict[str, str]]] = []
    for seq, p in selections:
        # shortcut: picks carry no pass, so ones that started nothing before the node was sent
        # back are read as the next pass's; stamp the pass on the event if that ever shows.
        n = next((ran_in(r) for r in rows if r["seq"] > seq), newest_pass)
        dispatches.append(
            (seq, n, p.get("repository"), p["round"], p["commands"], p.get("targeted") or {})
        )
    # What each round of a pass picked in a repository, from its latest dispatch.
    picked: dict[tuple[int, str | None, int], tuple[int, list[str], dict[str, str]]] = {
        (n, repo, rnd): (seq, commands, targeted)
        for seq, n, repo, rnd, commands, targeted in dispatches
    }
    # Every targeted command any round picked, to the scope it stood for: a session that ran
    # one the repo's table has since dropped still belongs to its scope.
    was_targeted = _picked_targeted(p for _, p in selections)
    # A dispatch replaces the one before it only when no other round was picked between the two: a
    # round measured again straight away (a resume cut it short) is one dispatch, but a round the
    # loop came back to after another one ran (the recovery's re-measure, then a fix cycle's, then
    # the recovery's again on a resumed entry) is a second run of it, and the first is still a run.
    superseded: set[int] = set()
    last_pick: dict[tuple[int, str | None], tuple[int, int]] = {}
    for seq, n, repo, rnd, _commands, _targeted in dispatches:
        before = last_pick.get((n, repo))
        if before is not None and before[1] == rnd:
            superseded.add(before[0])
        last_pick[(n, repo)] = (seq, rnd)

    def owner(row) -> int:
        """The dispatch a session ran under: the latest pick of its round before it started, 0 when
        there is none."""
        key = (ran_in(row), row["repository"], row["round"])
        return max(
            (
                seq
                for seq, n, repo, rnd, _, _ in dispatches
                if (n, repo, rnd) == key and seq < row["seq"]
            ),
            default=0,
        )

    # A session from before every pick of its round is replaced by them.
    rows = [
        r
        for r in rows
        if (o := owner(r)) not in superseded
        and (o or (ran_in(r), r["repository"], r["round"]) not in picked)
    ]
    tables: dict[str | None, list[dict]] = {}
    out = []

    def facts(repo: str | None, command: str) -> dict:
        if repo not in tables:
            tables[repo] = _scope_table(entries(repo))
        found = _scope_facts(tables[repo], command, was_targeted)
        if (order := _scope_order(tables[repo], command, was_targeted)) is not None:
            found["order"] = order
        return found

    # (pass, repository, round, scope, dispatch) of every session: a scope started is not pending.
    started = set()
    for row in rows:
        repo = row["repository"]
        entry: dict = {
            "session_id": row["id"],
            "pass": ran_in(row),
            "repository": repo,
            "round": row["round"],
            "command": row["command"],
            "passed": _scope_passed(row["status"]),
            **facts(repo, row["command"]),
        }
        if (ran_in(row), repo, row["round"]) in picked:
            entry["selected"] = True
        if (code := _exit_code(row)) is not None:
            entry["exit_code"] = code
        out.append(entry)
        started.add((ran_in(row), repo, row["round"], entry["identity"], owner(row)))
    # What a round picked and has not started: no session yet, so nothing but the command.
    # Only the round of the node's latest pick can still start what it picked.
    newest = max(((seq, n, rnd) for (n, _, rnd), (seq, _, _) in picked.items()), default=(0,))[1:]
    for (n, repo, rnd), (pick_seq, commands, targeted) in picked.items():
        for command in commands:
            if live and (n, rnd) == newest and (n, repo, rnd, command, pick_seq) not in started:
                # A scope is named by the command it will run: its targeted one, if it picked it.
                shown = targeted.get(command, command)
                out.append(
                    {
                        "session_id": None,
                        "pass": n,
                        "repository": repo,
                        "round": rnd,
                        "passed": None,
                        "pending": True,
                        "selected": True,
                        **facts(repo, command),
                        "command": shown,
                        **({"targeted": True} if shown != command else {}),
                    }
                )
    return out


def _exit_code(row) -> int | None:
    """The code a session exited with, off the sidecar its launch wrapper
    writes (`subprocess._wrap_with_exit_file`, `item_paths.exit_file`), or
    None when there is none to read."""
    try:
        # No link followed, no wait on a FIFO: an older escalation thread's
        # exit file is beside `results/`, which its codex turns may write.
        raw = (
            read_no_follow(item_paths.exit_file(row["log_path"], row["result_path"]))
            .decode()
            .strip()
            if row["result_path"]
            else ""
        )
    except (OSError, UnicodeDecodeError):
        return None
    return item_paths.exit_code(raw)


def _reviewers(task: ForgeTask, node_id: str, row, launch: LaunchContext | None) -> Reviewers:
    """The reviewers an `mr.automated_review` task waits for (Ruling 171): the
    item's node override, else the repository's `automated_review:`, else the
    task's own `reviewers` -- the nearest layer that names any, `[]` included."""
    override = store.node_overrides_of(row).get(node_id, {}).get("reviewers")
    repo = launch.repo_entry.automated_review if launch and launch.repo_entry else None
    return next(
        (as_reviewers(layer) for layer in (override, repo, task.reviewers) if layer is not None),
        (),
    )


def _chain_bots(row, launch: LaunchContext | None) -> Reviewers:
    """The bots any review wait of the item's chain names, once each."""
    snapshot = store.materialized_chain_of(row)
    if snapshot is None:  # a legacy row has no chain to name a bot
        return ()
    found: dict = {}
    for node in snapshot.chain.nodes:
        for t in node.tasks():
            if isinstance(t.task, ForgeTask) and t.task.target is ForgeAction.MR_AUTOMATED_REVIEW:
                for r in _reviewers(t.task, node.id, row, launch):
                    if r.bot is not None:
                        found.setdefault(r.bot.lower(), r)
    return tuple(found.values())


def _forge_reviewers(task: ForgeTask, node_id: str, row, launch: LaunchContext | None) -> Reviewers:
    """The merge names open bot threads when it stops on them, and those bots are
    configured on the chain's review wait, not on the merge."""
    if task.target is ForgeAction.MR_MERGE:
        return _chain_bots(row, launch)
    return _reviewers(task, node_id, row, launch)


async def _open_threads_note(db, row, launch: LaunchContext | None, worktree, run_dirs) -> str:
    """Write what the brief states about open bot threads and name the file; "" with
    no configured bot, before any forge call. Never raises: the brief goes on."""
    try:
        path = item_paths.item_dir(run_dirs, row["id"]) / item_paths.OPEN_THREADS_REPORT
        path.unlink(missing_ok=True)  # a re-run with the bots removed names no old file
        bots = _chain_bots(row, launch)
        if not bots:
            return ""
        try:
            forges, error = launch.forges() if launch and launch.forges else (None, None)
            repo_entry = launch.repo_entry if launch else None
            async with asyncio.timeout(open_threads.READ_LIMIT_S):
                forge = await _forge.item_forge(db, row, repo_entry, forges, error)
                base = await _builtins.base_branch(db, row["id"], Path(row["repo"]))
        except Exception:  # noqa: BLE001 -- no forge to ask is an unknown answer
            logger.warning("no forge to read open bot threads for %s", row["id"], exc_info=True)
            found = open_threads.OpenThreads(None, "unknown")
        else:
            found = await open_threads.read(
                forge, repo=worktree, branch=store.branch_for(row), base=base, bots=bots
            )
        path.parent.mkdir(parents=True, exist_ok=True)
        report = {
            "open_bot_threads": None if found.threads is None else len(found.threads),
            "threads": list(found.threads or ()),
            "requires_resolved_conversations": found.rule,
            # shortcut: the root's merge request only; read each member if asked for.
            "members_not_read": [mount for mount, _ in _builtins.item_members(row)],
        }
        path.write_text(json.dumps(report, indent=2) + "\n")
    except Exception:  # noqa: BLE001 -- never stops or delays the item
        logger.exception("could not write the open bot threads for %s", row["id"])
        return ""
    return prompts.OPEN_THREADS_NOTE.format(path=path)


def _item_paused(db, work_item_id: str) -> bool:
    """Whether the item reads `paused` right now. A broken base's pause
    (`store.pause_for_broken_base`) cannot cancel the item's walk, so whatever is queued or
    about to launch asks this."""
    row = db.read(
        lambda c: c.execute(
            "SELECT status FROM work_items WHERE id = ?", (work_item_id,)
        ).fetchone()
    )
    return row is not None and row["status"] == WorkItemStatus.PAUSED


async def _reply_round_of(db, row, node, worktree):
    """The reply round `node` is in, or None. The head is asked for only once an open round is
    found: a repository that never starts one pays a DB read and no `git rev-parse`."""
    return await _reply_round.current(
        db, row["id"], node.id, lambda: _reply_round.item_head(row, worktree)
    )


async def dispatch_node(
    db, run_dirs, task: ResolvedTask, node: ResolvedNode, work_item_row, worktree, **kw
) -> str:
    """`_dispatch_task`, and a session row for whatever it raised.

    `measure_node` folds a raised exception into the node's verdict, so the
    chain stops correctly -- but a task that raised before its session row
    existed (a rebase conflict, a git error) left nothing for `kraft view
    logs` or the Tasks tab, and one that raised after left its row running
    (Kraft-s7c04.55; forge/run.py's Kraft-41b is the same wound). One door
    for every task kind: the rows this dispatch made that are still open are
    closed, or one is made, with the traceback as the log. Then it re-raises,
    so the verdict is unchanged.
    """
    # A paused item launches no more of its walk. The pause route cancels the
    # walk outright; a broken base's pause (`store.pause_for_broken_base`)
    # comes from another item's forge node and cannot, so between two tasks of
    # one node, with nothing running for it to signal, this is what stops it.
    # Escalations and gate replies, which a paused item does run, have doors
    # of their own.
    if _item_paused(db, work_item_row["id"]):
        return "paused"
    since = db.read(
        lambda c: c.execute("SELECT COALESCE(MAX(rowid), 0) FROM worker_sessions").fetchone()[0]
    )
    try:
        return await _dispatch_task(db, run_dirs, task, node, work_item_row, worktree, **kw)
    except Exception as exc:
        try:
            await _record_raised(db, run_dirs, task, node, work_item_row, worktree, kw, since, exc)
        except Exception:
            logger.exception("could not record the session %s raised", task.path)
        raise


async def _record_raised(db, run_dirs, task, node, work_item_row, worktree, kw, since, exc) -> None:
    status = "conflict" if isinstance(exc, _builtins.RebaseConflict) else "failed"
    log = "".join(traceback.format_exception(exc))
    # This dispatch's own rows, and the `waiting` row a forge wait resumes
    # rather than mints (Kraft-ivh1): older than `since`, but this episode's
    # (Kraft-evyc7).
    rows = db.read(
        lambda c: c.execute(
            "SELECT id, status, log_path, result_path FROM worker_sessions "
            "WHERE work_item_id = ? AND hook_point = ? AND (rowid > ? OR "
            "(status = 'waiting' AND node_id = ? AND round = ?)) ORDER BY rowid",
            (work_item_row["id"], task.path, since, node.id, kw.get("round", 0)),
        ).fetchall()
    )
    open_rows = [r for r in rows if r["status"] in (*LIVE, SessionStatus.WAITING)]
    if not rows:
        sid, log_path, result_path = await _builtins.start_session(
            db,
            run_dirs,
            session_id=db.read(lambda c: store.new_session_id(c, work_item_row["id"])),
            work_item_id=work_item_row["id"],
            node_id=node.id,
            hook_point=task.path,
            round=kw.get("round", 0),
            head_sha=_config.git_read(Path(worktree), "rev-parse", "HEAD"),
            repository=kw.get("repository"),
        )
        open_rows = [{"id": sid, "log_path": log_path, "result_path": result_path}]
    for r in open_rows:
        await _builtins.finish_session(
            db,
            Path(r["log_path"]),
            Path(r["result_path"]),
            session_id=r["id"],
            work_item_id=work_item_row["id"],
            status=status,
            log=log,
            reused=True,
        )


def _takes_the_checkout(t) -> bool:
    """Whether an in-place item's task runs in its checkout, so takes it
    first: an agent, a command or the changed-test-scopes builtin; never a
    forge task, which a CI poll re-enters."""
    return isinstance(t, AgentTask | SubprocessTask) or (
        isinstance(t, BuiltinTask) and t.ref is BuiltinAction.VERIFY_CHANGED_TEST_SCOPES
    )


async def _dispatch_task(
    db, run_dirs, task: ResolvedTask, node: ResolvedNode, work_item_row, worktree, **kw
) -> str:
    """`_dispatch_task_in`, holding the slot of a step placed on a group until it ends."""
    async with contextlib.AsyncExitStack() as stack:
        return await _dispatch_task_in(
            db, run_dirs, task, node, work_item_row, worktree, stack=stack, **kw
        )


async def _dispatch_task_in(
    db,
    run_dirs,
    task: ResolvedTask,
    node: ResolvedNode,
    work_item_row,
    worktree,
    *,
    stack: contextlib.AsyncExitStack,
    instruction_override: str | None = None,
    round: int = 0,
    steer: Steer | None = None,
    launch: LaunchContext | None = None,
    budget: _policy.Budget = _policy.NO_BUDGET,
    escalate: bool = False,
    loop_severities: frozenset[str] = _policy.DEFAULT_LOOP_SEVERITIES,
    #: The repository a fanned-out run is for (`_fan_out`): its policy is
    #: that repository's, and it does not fan out again.
    repository: str | None = None,
) -> str:
    """Run one resolved task and report its status.

    The task's *type* chooses the adapter (`task-kinds-are-discriminated`):
    there is no name to look up and no binding to resolve, so a task Kraft
    cannot run is unrepresentable rather than a `KeyError` at dispatch. Every
    adapter still does its own side effects; this function only picks one and
    hands it the task's own fields.

    The task is identified everywhere by its canonical path --
    `worker_sessions.hook_point`, every event payload, every steering and
    session lookup. A path is unique within a resolved chain
    (`component-identifiers-are-qualified-by-node-instance`), which a hook name
    reused by two nodes never was.
    """
    t = task.task
    # The policy this task runs under, resolved at the scope it sits in
    # (`MaterializedChain.policy_for`): its sandbox, tool lists, harness
    # allowlist and token budget are all read from here.
    if t.scope is TaskScope.EACH_REPOSITORY and repository is None and not isinstance(t, ForgeTask):
        # A forge task is exempt: `forge.run_task` already walks every
        # selected repository itself, in publication order.
        runs = _fan_out(work_item_row, worktree, launch)
        if runs:
            status = "done"
            for rid, cwd, member_launch in runs:
                status = await dispatch_node(
                    db,
                    run_dirs,
                    task,
                    node,
                    work_item_row,
                    cwd,
                    instruction_override=instruction_override,
                    round=round,
                    steer=steer,
                    launch=member_launch,
                    budget=budget,
                    escalate=escalate,
                    loop_severities=loop_severities,
                    repository=rid,
                )
                if status != "done":
                    break
            return status
    task_policy = scope_policy(work_item_row, task, repository)
    session_id = db.read(lambda c: store.new_session_id(c, work_item_row["id"]))
    # The commit the measurement is about (Kraft-lu2). Resolved here, once, at
    # dispatch: a sha read later would be whatever HEAD moved to while the task
    # ran, which is the opposite of the question the gate asks. `git_read`
    # never raises.
    common = dict(
        session_id=session_id,
        work_item_id=work_item_row["id"],
        node_id=node.id,
        hook_point=task.path,
        round=round,
        head_sha=_config.git_read(Path(worktree), "rev-parse", "HEAD"),
        # Only a fanned-out run names its repository: a forge task is never
        # fanned out, and the rest take it as a keyword like the others here.
        **({"repository": repository} if repository is not None else {}),
    )
    # A Kit fetched again if its cache went (a retry), before anything below
    # reads the sandbox; a Kit that cannot be used launches nothing.
    try:
        resolved = await ensure_kit(work_item_row, launch)
    except SandboxUnresolved as exc:
        return await config_error_session(db, run_dirs, common, f"{task.path}: {exc}\n")
    if resolved is not None:
        await record_kit(db, work_item_row["id"], *resolved)
    # Before any task runs host git here: a sandboxed worker earlier in this
    # walk may have left a repository of its own in the worktree (Kraft-nx4id).
    # `rev-parse` above reads HEAD alone and never looks at a gitlink.
    try:
        # What it checked is what a sandboxed launch below mounts (Kraft-ju36l).
        verified = stops.refuse_planted_repos(
            work_item_row, launch, _item_root(work_item_row, worktree, repository)
        )
    except RuntimeError as exc:
        return await config_error_session(db, run_dirs, common, f"{task.path}: {exc}\n")
    # Every enclosing scope's time cap, and this task's own (`kraft.caps`):
    # spent already refuses the launch; otherwise the one run is killed at
    # the tightest deadline. One deadline for every process the task starts.
    hit = db.read(lambda c: _caps.at_launch(c, work_item_row, task))
    if hit is not None and hit.remaining_s <= 0:
        return await time_capped_session(db, run_dirs, common, hit)
    time_cap = _caps.Deadline(_caps.monotonic() + hit.remaining_s, hit) if hit else None
    # Nothing for a task reading what the review bots said means nothing to
    # spend on: no checkout taken, no sandbox, no session started
    # (`bot-feedback-with-nothing-to-judge-starts-no-agent`).
    if (
        isinstance(t, AgentTask)
        and AgentInput.BOT_FEEDBACK in t.inputs
        and prompts.bot_feedback_source(
            db,
            run_dirs,
            work_item_row["id"],
            node,
            round,
            await _reply_round_of(db, work_item_row, node, worktree),
        )
        is None
    ):
        return await skipped_session(
            db,
            run_dirs,
            common,
            "nothing in the bot feedback could need a change; no agent started\n",
        )
    if not isinstance(t, ForgeTask):
        # Resolved here, once, for every launch this task makes (Ruling 189):
        # a sandbox nobody can resolve stops this task for a human, recorded
        # as its session, and nothing launches (Kraft-9t2dp).
        try:
            sandbox = item_sandbox(work_item_row, launch)
        except SandboxUnresolved as exc:
            return await config_error_session(db, run_dirs, common, f"{task.path}: {exc}\n")
        # The whole checkout a sandboxed launch mounts, members included:
        # exactly the one the drift check above passed, not a second reading.
        checkout = verified if sandbox else None
    # Where the step runs. A placed one waits for its machine or stops: it must never run on the
    # server instead (the anti-goal of `kraft.remote`).
    runner = placement.LOCAL
    placed = None  # the `Placement` of a step on a group, holding its slot until the stack ends
    group_runner = None
    if _takes_the_checkout(t):
        runner = placement.runner_for(work_item_row, task.runner, node.id)
        if _is_group(runner):
            group_runner = runner
            # A session to `--resume` goes back to its machine; whether the harness can resume
            # it is settled later, so a harness that cannot still waits for that machine.
            resume = (
                isinstance(t, AgentTask)
                and instruction_override is None
                and db.read(
                    lambda c: store.resumable_agent_session(
                        c, work_item_row["id"], node.id, task.path
                    )
                )
                is not None
            )
            blocked, placed = await _place_group(
                db, run_dirs, stack, task, node, work_item_row, launch, runner, common, t,
                resume=resume,
            )  # fmt: skip
            if placed is not None:
                runner = placed.runner
        elif runner != placement.LOCAL:
            blocked = await _place(db, run_dirs, task, node, work_item_row, launch, runner, common)
        else:
            blocked = await _await_local_worker(db, work_item_row, node, task)
        if blocked is not None:
            return blocked
    # Right before a task that needs the folder, never on the walk's entry; a
    # forge task or a rebase does not run in it here.
    if inplace.is_in_place(work_item_row) and _takes_the_checkout(t):
        try:
            await inplace.take(
                db,
                run_dirs,
                work_item_row,
                attachments=entry.attachments_of(work_item_row),
                walk=True,
            )
        except inplace.NotRunning:
            return "paused"
        except inplace.CheckoutRefused as exc:
            await config_error_session(db, run_dirs, common, f"{exc}\n")
            return CHECKOUT_REFUSED
        # The take may have moved HEAD onto the branch.
        common["head_sha"] = _config.git_read(Path(worktree), "rev-parse", "HEAD")
    # A command checked like an agent task: a checkout moved under it was
    # measured on someone else's code, so its verdict never counts.
    after_check = (
        inplace.is_in_place(work_item_row)
        and _takes_the_checkout(t)
        and not isinstance(t, AgentTask)
    )
    if after_check:
        try:
            await inplace.mark_task(db, run_dirs, work_item_row, Path(worktree), node.id, task.path)
        except inplace.CheckoutRefused as exc:
            await config_error_session(db, run_dirs, common, f"{exc}\n")
            return CHECKOUT_REFUSED

    async def checked(verdict):
        if after_check and await inplace.check_task(
            db, run_dirs, work_item_row, Path(worktree), node.id, task.path, command=True
        ):
            return CHECKOUT_REFUSED
        return verdict

    if isinstance(t, BuiltinTask):
        # Exhaustive on purpose (`builtin-task-references-code-owned-actions`:
        # Kraft owns this vocabulary): a third `BuiltinAction` member added
        # later without a branch here fails loudly at dispatch, not by
        # silently running as `verify_changed_test_scopes`.
        match t.ref:
            case BuiltinAction.MR_REBASE:
                # Pure local git (`builtins.mr_rebase`, Kraft-3llig): rebase
                # the worktree onto the item's base branch, and persist the
                # moved `base_ref` itself -- same helper `/retry` and
                # `/resume` already use. `has_rebase_bounce` is this *task's
                # own node*, the same rule the forge branch below applies:
                # only a node that itself declares `on_base_changed` reports
                # `BASE_MOVED` rather than completing ordinarily.
                #
                # No `prepare_runtime` re-run after this rebase, even though
                # it can land a new lockfile: `mr_rebase_forced`'s own
                # mid-walk rebase (`ci_poll`/`merge`'s conflict path) has
                # never re-prepared either, and `merge_request_feedback`'s
                # tasks all read forge/CI state rather than running a local
                # build, so a stale local environment feeds nothing into what
                # they report (Kraft-gncrj is the pre-existing gap, not one
                # this task opens).
                try:
                    return await _builtins.mr_rebase(
                        db,
                        run_dirs,
                        repo=work_item_row["repo"],
                        worktree=str(worktree),
                        branch=store.branch_for(work_item_row),
                        has_rebase_bounce=getattr(node.node, "on_base_changed", None) is not None,
                        time_cap=time_cap,
                        **common,
                    )
                except (inplace.AutostashClash, inplace.CheckoutRefused) as exc:
                    await config_error_session(db, run_dirs, common, f"{exc}\n")
                    await inplace.stop_refused(db, work_item_row["id"], node.id, exc)
                    return CHECKOUT_REFUSED
            case BuiltinAction.VERIFY_CHANGED_TEST_SCOPES:
                return await checked(
                    await _run_changed_test_scopes(
                        db,
                        run_dirs,
                        task,
                        node,
                        work_item_row,
                        worktree,
                        common=common,
                        execution=t.execution,
                        suite=t.suite,
                        launch=launch,
                        round=round,
                        sandbox=sandbox,
                        checkout=checkout,
                        time_cap=time_cap,
                        runner=placement.remote(runner),
                        member=_is_member_run(work_item_row, repository),
                    )
                )
            case _:  # pragma: no cover -- the type already refuses this
                raise RuntimeError(f"{task.path}: no dispatch branch for builtin ref {t.ref!r}")

    if isinstance(t, SubprocessTask):
        try:
            cmd = shlex.split(t.command)
        except ValueError as exc:
            # Never started, so not a failure a fix loop could repair
            # (Kraft-hr0xr): it stops naming the command it could not read.
            return await config_error_session(
                db, run_dirs, common, f"{task.path}: cannot parse command {t.command!r}: {exc}\n"
            )
        env = dict(TEST_ENV)
        reads_ro, reads_env = _reads_mounts(run_dirs, work_item_row, node.id, t)
        env |= reads_env
        if t.outputs is not None:
            files = item_paths.session_files(run_dirs, work_item_row["id"], common["session_id"])
            folder = await asyncio.to_thread(outputs.declare, files, _output_decl(t, task, launch))
            env["KRAFT_OUTPUT_DIR"] = str(folder)
        return await checked(
            await _subprocess.run_task(
                db,
                run_dirs,
                cmd=cmd,
                cwd=worktree,
                repo_entry=launch.repo_entry if launch else None,
                env=env,
                ro_paths=reads_ro,
                sandbox=sandbox,
                checkout=checkout,
                time_cap=time_cap,
                runner=placement.remote(runner),
                placed_claim=placed.held if placed is not None else None,
                **common,
            )
        )

    if isinstance(t, ForgeTask):
        forges, forges_error = launch.forges() if launch and launch.forges else (None, None)
        # Only a `ci.pipeline` wait reads a step output; `declared_variables`
        # re-validates the item's whole chain, so no other forge dispatch (each
        # `mr.ci` poll, `mr.open_draft`) pays for it.
        reads: tuple[str, ...] = ()
        declared: dict[str, tuple[str, ...]] = {}
        if t.target is ForgeAction.CI_PIPELINE:
            reads = resolve_reads(node.id, t.reads)
            declared = await asyncio.to_thread(declared_variables, work_item_row, reads)
        # The review wait of a node in a reply round waits for the answers in the round's
        # threads, each bounded by the review task's own `reply_timeout_minutes`. Only an open
        # round asks (`current` reads the head only then), so a node with none pays a DB read.
        # The CI look of such a round takes it too: pending past the round's deadline completes
        # the node on the head's earlier green measurement instead of stopping the item.
        reply = None
        if t.target in (ForgeAction.MR_AUTOMATED_REVIEW, ForgeAction.MR_CI):
            round_ = await _reply_round_of(db, work_item_row, node, worktree)
            if round_ is not None:
                reply = _owed.ReplyWait(
                    round_.threads,
                    timedelta(minutes=task_policy.reply_timeout_minutes),
                    round_.deadline,
                )
        return await _forge.run_task(
            db,
            run_dirs,
            handler=_forge.handler_for(t.target.value),
            # The forge is a property of the repo (repos.yaml), never of the
            # template: one install's chains run against whatever forge each
            # repo is on.
            backend="auto",
            repo_forge=launch.repo_entry.forge if launch and launch.repo_entry else None,
            repo_entry=launch.repo_entry if launch else None,
            repositories=launch.repositories if launch else None,
            forges=forges,
            forges_error=forges_error,
            reviewers=_forge_reviewers(t, node.id, work_item_row, launch),
            ci_checks=launch.repo_entry.ci_checks if launch and launch.repo_entry else True,
            post_merge_publish_jobs=(
                launch.repo_entry.post_merge_publish_jobs if launch and launch.repo_entry else ()
            ),
            # The item's folder: for a worktree item, not the repo, whose
            # checkout is on whatever the human has. Every forge call names
            # the branch, so an in-place item's folder serves as well.
            repo=worktree,
            # The original repo path, not the worktree: a confirmed-conflict
            # rebase (Kraft-9h7v) needs origin's current default branch tip,
            # which `refresh_worktree_base` fetches from here.
            orig_repo=Path(work_item_row["repo"]),
            branch=store.branch_for(work_item_row),
            title=work_item_row["title"],
            # A node that declares `on_base_changed` restarts its span when a
            # rebase moves the base, so the forge may report the move instead
            # of re-verifying the rebased head itself (`merge`'s conflict
            # rebase leans on this).
            has_rebase_bounce=getattr(node.node, "on_base_changed", None) is not None,
            check_clean=not inplace.is_in_place(work_item_row),
            # Resolved through this task's own policy (Kraft-5p69g); already
            # checked against its maximum when the item was filed.
            wait=t.wait_bounds(task_policy) if t.target.waits else None,
            # A review wait collects and settles only when a task of its node
            # will read what it collected; otherwise it fails on feedback now
            # (`automated-review-collects-when-a-later-task-reads-it`).
            reads_feedback=any(
                AgentInput.BOT_FEEDBACK in getattr(other.task, "inputs", ())
                for other in node.tasks()
            ),
            grace=t.grace,
            watch_ci=t.watch_ci,
            reply=reply,
            ci_task=(
                ci.path
                if t.watch_ci and (ci := node.ci_wait_after(task.path)) is not None
                else None
            ),
            pipeline=t.pipeline,
            reads=reads,
            declared=declared,
            **common,
        )

    if not isinstance(t, AgentTask):  # pragma: no cover -- the union is closed
        raise RuntimeError(f"unhandled task kind for {task.path!r}: {t!r}")

    # Only agent tasks. A subprocess or builtin costs nothing, and stopping
    # verification for a budget would strand the item mid-node for no saving.
    # Checked again before every fallback launch (`executor.fallback`).
    async def over_budget() -> bool:
        breach = stops.budget_breach(
            db, work_item_row["id"], budget, row=work_item_row, path=task.path
        )
        if breach is None:
            return False
        # A scope's own cap (Ruling 195) is known only here, where the scope
        # is: recorded for the stop to name.
        if isinstance(breach, _caps.TokenBreach | _caps.UsdBreach):
            await db.write(
                lambda c: events.append(
                    c,
                    work_item_row["id"],
                    LimitEvent.SCOPE_BUDGET_REACHED,
                    {**breach.model_dump(), "task": task.path},
                    node_id=node.id,
                )
            )
        return True

    if await over_budget():
        return BUDGET
    # A harness the runtime cannot offer stops for a human and never silently
    # substitutes another (`unavailable-selected-harness-needs-human`): the
    # profile lookup in `resolve_agent_task` raises `HarnessUnavailable`,
    # caught below, rather than a `ValueError` from `run_agent_task` that
    # would surface as a crash in whatever gathered this task.
    # Authorship travels with the note, not with the caller: a seeded
    # steer is Kraft's own recap of the last review's unresolved findings,
    # and the human templates in `steer_prefix` would tell the agent a
    # person wrote it (the same misattribution `Steer.human` keeps out of
    # the fix-loop judge). Read before `take()`, and on `is not None`, not
    # truthiness: `Steer.__bool__` is about having text left, and `take()`
    # has just emptied it.
    note_source = steer.source if steer is not None else "human"
    note = steer.take(task.path) if steer else None
    # A task with a `skill:` already states its own job, so it must not also be
    # told to implement the work item from the plan. A task without one is the
    # one doing the work from the brief, and gets the implementer's notes.
    method_is_own = t.skill is not None
    instruction = (
        instruction_override
        or (
            f"{t.prompt}\n\n"
            + prompts.brief(work_item_row)
            + prompts.attachment_note(
                entry.attachments_of(work_item_row), method_is_own=method_is_own
            )
            + (prompts.METHOD_NOTE if method_is_own else "")
            + prompts.scope_note(t, launch.repo_entry if launch else None)
            + prompts.progress_note(t, work_item_row, worktree, db, sandbox, run_dirs=run_dirs)
            + prompts.slice_skips_note(t, work_item_row, db)
            + prompts.review_threads_note(t, work_item_row, db, note, sandbox)
        )
    ) + prompts.BEAD_NOTE
    # The findings that never entered the fix loop, for the brief the human
    # actually reads (Kraft-s7c04.4). `skills/review-brief/SKILL.md` already
    # promises them -- "the local review findings, including the ones ruled
    # minor" -- and the dispatch gave the agent no way to know them, so on
    # 6c712ea8 four real minor defects never reached the brief and a human
    # later hand-filed three different ones. Keyed on the artifact the task
    # produces, not on its path, so a chain that writes the brief from a
    # differently-named task still gets them.
    if t.produces == "review_brief":
        instruction += prompts.deferred_findings_note(
            deferred_findings(db, work_item_row["id"], loop_severities)
        ) + prompts.mr_description_note(
            db, work_item_row["id"], run_dirs=run_dirs, worktree=worktree
        )
    if t.produces == revision.CHAIN_REVISION:
        instruction += revision.context_note(store.materialized_chain_of(work_item_row), node.id)
    # A reviewing task's continuity, delivered only when it declares it
    # (`AgentTask.inputs`): what the node's last measurement found, tagged so a
    # repeat keeps its identity (the tags `walk` then trusts, and no others --
    # `findings.resolve_identity`), and where its own last review wrote. Only on
    # its own pass: a fix loop's or recovery's override is a new job.
    if instruction_override is None:
        if AgentInput.CARRIED_FINDINGS in t.inputs:
            carried, _, _ = last_measurement(db, work_item_row["id"], node.id)
            instruction += prompts.carried_findings_note(carried or [])
        if AgentInput.PREVIOUS_REVIEW in t.inputs:
            instruction += prompts.previous_review_note(
                prompts.last_review_session(db, work_item_row["id"], task.path),
                run_dirs=run_dirs,
            )
        if AgentInput.TRIAGE_VERDICT in t.inputs:
            instruction += prompts.triage_verdict_note(
                db, work_item_row["id"], work_item_row, run_dirs=run_dirs
            )
            instruction += await _open_threads_note(db, work_item_row, launch, worktree, run_dirs)
    # On every pass, a fix loop's override included: a repair is exactly the
    # job the repo's pull-request rules are written for.
    if AgentInput.PR_RULES in t.inputs:
        instruction += prompts.pr_rules_note(worktree, work_item_row)
    item_override = (
        json.loads(work_item_row["agent_overrides"]) if work_item_row["agent_overrides"] else {}
    )
    node_override = store.node_overrides_of(work_item_row).get(node.id, {})
    refusal = _overrides.stored_model_refusal(
        work_item_row["id"], item_override, node_override, node.id
    )
    if refusal is not None:
        return await config_error_session(db, run_dirs, common, f"{task.path}: {refusal}\n")
    instruction += _overrides.extra_prompt_note(node_override.get("extra_prompt"))
    keys = ("model", "escalate_model", "effort")
    merged_override = {**item_override, **{k: v for k, v in node_override.items() if k in keys}}
    # The task's own launch, then its `fallback:` entries (`executor.fallback`,
    # Kraft-0a3h8). Without a list this loop runs once, exactly as before
    # (`fallback-is-opt-in`); with one, a candidate that is unavailable or
    # known to be rate-limited is skipped and a rate-limited launch moves on,
    # every skip or switch logged. Overrides and escalation are the task's own
    # launch's; a fallback entry runs as written.
    # Before the table is read: a pinned add-on's profile, and the `fallback:`
    # list it carries, are only there once its store is.
    await restore_pins(work_item_row)
    # After the restore: a pinned add-on's ACP entry is read from its store.
    harnesses = _agent.item_harnesses(
        frozen_steering(work_item_row)["addons"], launch.item_repo_id if launch else None
    )
    try:
        # A profile's own list is live configuration, like the profile body;
        # a file that does not load has none, and the launch below says why.
        table = (
            _agent.harness_table(
                harnesses,
                frozen_steering(work_item_row)["addons"],
                launch.item_repo_id if launch else None,
            )[0]
            if t.fallback is None and t.profile
            else None
        )
    except _agent.HarnessUnavailable:
        table = None
    if t.produces:
        # A re-run revises its document in place, so keep the one a gate or a
        # person last saw first (`a-revised-document-keeps-its-earlier-
        # version`); on a first run there is none and nothing is written. Once
        # per dispatch, before any candidate: a fallback relaunch is the same
        # revision, and the steer note below must name the `docs/` copy this
        # seeds from an older worktree's.
        item_paths.keep_version(run_dirs, work_item_row["id"], t.produces, worktree=worktree)
    if inplace.is_in_place(work_item_row):
        try:
            await inplace.mark_task(db, run_dirs, work_item_row, Path(worktree), node.id, task.path)
        except inplace.CheckoutRefused as exc:
            await config_error_session(db, run_dirs, common, f"{exc}\n")
            return CHECKOUT_REFUSED
    cands = _fallback.candidates(t, table)
    listed = len(cands) > 1
    tried = _fallback.Attempts(
        db, work_item_row["id"], node.id, task.path, overridden=bool(merged_override)
    )
    status = None
    for i, cand in enumerate(cands):
        primary = i == 0
        try:
            inv = _agent.resolve_agent_task(
                cand,
                launch.repo_entry if launch else None,
                launch.library_steering if launch else None,
                skills_dir=launch.skills_dir if launch else None,
                escalate=escalate and primary,
                item_override=(merged_override or None) if primary else None,
                harnesses=harnesses,
                **frozen_steering(work_item_row),
                # The item's own repo as recorded at intake (Kraft-jzdyp),
                # only for this run's own repository: a fanned-out member
                # repository's frozen key is its own path, not the item's.
                item_repo=work_item_row["repo"] if repository is None else None,
                policy=task_policy,
                repo_id=launch.item_repo_id if launch else None,
            )
            if listed and not sandbox:
                _fallback.require_on_path(inv, harnesses)
            if not primary:
                _fallback.refuse_acp_fallback(inv, harnesses)
        except (_agent.HarnessUnavailable, _fallback.Unavailable) as exc:
            if not listed:
                why = (
                    f"{task.path}: {exc}"  # its harness is there; its agent profile is not
                    if isinstance(exc, _agent.ProfileUnavailable)
                    else f"{task.path} selects harness {t.harness!r}, which is not available: {exc}"
                )
                return await config_error_session(db, run_dirs, common, why + "\n")
            await tried.skip(_fallback.describe(cand), "unavailable", detail=str(exc))
            continue
        except (_skill.SkillError, _steering.SteeringError) as exc:
            # A selected skill the environment cannot load stops for a human and
            # never substitutes a method (`selected-skill-must-be-available`). A
            # reference to another tool's plugin is not checked here -- Kraft
            # cannot read that tool's plugin cache, so `skill.UNAVAILABLE` tells
            # the agent to stop with `needs_context` instead (an add-on's skill is
            # read from its store, so it is checked). A steering selection the
            # snapshot cannot supply stops the same way rather than run unsteered.
            return await config_error_session(db, run_dirs, common, f"{task.path}: {exc}\n")
        here = _fallback.describe(cand, inv)
        until = (
            db.read(lambda c, h=cand.harness, m=inv.model: _fallback.known_limited(c, h, m))
            if listed
            else None
        )
        if until is not None:
            await tried.skip(here, "known_limited", resets_at_iso=until)
            continue
        if not primary:
            if await over_budget():
                await tried.flush()
                return BUDGET
            common = {
                **common,
                "session_id": db.read(
                    lambda c, w=common["work_item_id"]: store.new_session_id(c, w)
                ),
            }
        await tried.launching(here, common["session_id"])
        # A step on a group holds one slot per session: the first launch has the one dispatch
        # took; a fallback's new session is placed by `run_agent_task` itself.
        if not primary and placed is not None:
            placed.release()
        slot = placed if primary else None
        while True:
            try:
                status, final = await _launch_agent(
                    db,
                    run_dirs,
                    t,
                    node,
                    work_item_row,
                    worktree,
                    task=task,
                    inv=inv,
                    harness_id=cand.harness,
                    harnesses=harnesses,
                    sandbox=sandbox,
                    checkout=checkout,
                    launch=launch,
                    common=common,
                    # A resumed provider session is the task's own launch's, never a
                    # fallback's: no `--resume` across a switch.
                    resumable=primary and instruction_override is None,
                    instruction=instruction + tried.note,
                    note=note,
                    note_source=note_source,
                    time_cap=time_cap,
                    runner=slot.runner if slot is not None else group_runner or runner,
                    placed_claim=slot.held if slot is not None else None,
                    budget=budget,
                )
                break
            except _remote_launch.PlaceAgain as again:
                # The member it was given cannot take this launch (a codex hook it cannot
                # trust): another, or the local worker, or the wait.
                await slot.choose(again.needs)
                if slot.wait:
                    await _note_waiting(db, work_item_row, node, task, slot.wait)
                    return WAITING
        if final:
            return status
        if status != RATE_LIMITED or not listed:
            break
        hit = stops.latest_rate_limit(db, work_item_row["id"]) or {}
        await tried.skip(here, "rate_limit_hit", resets_at_iso=hit.get("resets_at_iso"))
    else:
        # No candidate left. Limited somewhere: park until the earliest reset
        # (`stops.stop_for_rate_limit`), and the poller's relaunch starts from
        # the top. Only unavailable: stop for a human naming each.
        await tried.flush()
        if tried.resets:
            earliest = min(tried.resets)
            await db.write(
                lambda c, e=earliest: events.append(
                    c,
                    work_item_row["id"],
                    LimitEvent.LAUNCH_FALLBACK_EXHAUSTED,
                    {"node_id": node.id, "task": task.path, "resets_at_iso": e},
                )
            )
            if status is None:
                return RATE_LIMITED
        else:
            return await config_error_session(
                db,
                run_dirs,
                common,
                f"{task.path}: no launch candidate is available:\n"
                + "".join(f"  - {why}\n" for why in tried.unavailable),
            )
    refused = await sweep_stragglers(
        db,
        work_item_row,
        worktree,
        node_id=node.id,
        task_path=task.path,
        launch=launch,
        sandboxed=bool(sandbox),
        repository=repository,
        run_dirs=run_dirs,
    )
    # Even over a pause: both need a person, and only this stop names what it found.
    if refused:
        return CHECKOUT_REFUSED
    return status


async def sweep_stragglers(
    db,
    work_item_row,
    worktree,
    *,
    node_id: str,
    task_path: str,
    launch: LaunchContext | None,
    sandboxed: bool,
    repository: str | None = None,
    run_dirs=None,
) -> str | None:
    """Commit what an agent task left uncommitted in `worktree`, and name
    what the commit left out. Run after every agent task `_dispatch_task`
    launches, and after one a restart re-adopted
    (`worker.reattach`): its work is no less the item's for the server
    having restarted under it (R11E-03).

    In place it commits nothing (`inplace.check_task`) and answers the reason
    for a `checkout` stop, or None."""
    # The agent is told to commit everything it changes before it exits.
    # When it does not, the work is still on disk -- so verification passes,
    # and only `_assert_clean` two nodes later notices, by which point the
    # failure names a task rather than the cause and a human has to type
    # `git commit` in someone else's worktree (Kraft-7fip). Kraft owns the
    # worktree, so it takes the work rather than reporting it missing.
    #
    # Never in place: the person's own edits sit in the checkout beside the
    # agent's, and `restore_branch` forces a checkout.
    if store.is_in_place(work_item_row):
        return await inplace.check_task(
            db, run_dirs, work_item_row, Path(worktree), node_id, task_path
        )
    # Nor after a group's join conflict handler (`<group>.on_conflict`, never a
    # node's `on_base_changed.on_conflict`): a commit of its leftovers would be
    # one the applied-check cannot match, so the join clears them itself
    # (`join._clear_leftovers`) and names them.
    if task_path.startswith(f"{node_id}{PATH_SEPARATOR}on_conflict{PATH_SEPARATOR}"):
        return None
    #
    # Never at the cost of the run itself: an index lock a co-task holds, a
    # submodule that `add -A` finds nothing to stage in -- either of those
    # would turn a *successful* agent task into a failed node, and on the
    # fix-loop's direct dispatch would escape `run()` entirely. (Unset
    # `user.email` used to be on this list too; `ensure_worktree` now pins
    # identity before any node dispatches, so it is structurally prevented
    # rather than tolerated here -- Kraft-cppp.) Losing the sweep only puts
    # us back where Kraft-7fip found us: the work is still on disk and
    # `_assert_clean` names it at open_mr.
    # Before the sweep, not after: a straggler committed while HEAD sat on
    # a diagnostic branch an agent forgot to check out of would land on
    # that branch instead of the item's own (Kraft-v5qd).
    # A fanned-out member run stands in the member's checkout, whose base is
    # its own default branch; every other run is on the item's base branch.
    member = _is_member_run(work_item_row, repository)
    base = await _builtins.base_branch(
        db, work_item_row["id"], Path(worktree if member else work_item_row["repo"]), member=member
    )
    #
    # Not after a sandboxed session that left a repository of its own in the
    # worktree (Kraft-nx4id): the checkout and the commit would both read its
    # config. The next dispatch, or the door a human uses, stops the item on
    # the same check and names the paths.
    #
    # Nor while a sandboxed co-task is still live (Kraft-69rwp): it can write
    # the worktree under the sweep. The last task of the step to finish
    # sweeps for all of them.
    try:
        stops.refuse_live_sandboxed_session(db, work_item_row, launch, what="the straggler sweep")
    except RuntimeError as exc:
        await db.write(
            lambda c, exc=exc: events.append(
                c,
                work_item_row["id"],
                ChainEvent.SWEEP_FAILED,
                {"node_id": node_id, "task": task_path, "error": f"deferred: {exc}"},
            )
        )
        return None
    try:
        if sandboxed:
            stops.refuse_planted_repos(
                work_item_row, launch, _item_root(work_item_row, worktree, repository)
            )
        planted = False
    except RuntimeError:
        planted = True
    if planted:
        await db.write(
            lambda c: events.append(
                c,
                work_item_row["id"],
                ChainEvent.SWEEP_FAILED,
                {
                    "node_id": node_id,
                    "task": task_path,
                    "error": "skipped: the sandboxed worktree holds a git repository "
                    "Kraft did not create",
                },
            )
        )
        return None
    try:
        _builtins.restore_branch(Path(worktree), store.branch_for(work_item_row), base)
        await _forge.commit_stragglers(
            Path(worktree),
            branch=store.branch_for(work_item_row),
            base=base,
            message=f"wip: uncommitted work from {node_id}",
            mounts=_builtins.item_mounts(work_item_row),
            identity=_builtins.item_identity(db, work_item_row["id"]),
        )
        # Said, not silent: every path the commit left out -- a lockfile the
        # setup command wrote, a virtualenv or `node_modules` -- is named, so
        # a person reading the item can see it. Once, not after every task:
        # only when the set differs from what the item's last such event
        # named.
        dropped = sorted(await _forge.environment_paths(Path(worktree), base))
        if dropped and dropped != _last_left_out(db, work_item_row["id"]):
            await db.write(
                lambda c: events.append(
                    c,
                    work_item_row["id"],
                    ChainEvent.SWEEP_LEFT_OUT,
                    {"node_id": node_id, "task": task_path, "paths": dropped},
                )
            )
    except RuntimeError as exc:  # ForgeError included
        logger.warning("could not commit stragglers after %s: %r", task_path, exc)
        # A log line only reaches whoever is tailing the server at the
        # time. The failure it describes doesn't surface again until
        # `_assert_clean` refuses `open_mr`, nodes later, with no trail
        # back to why the work was left uncommitted (Kraft-hf12) -- so a
        # human debugging that refusal has something to find.
        await db.write(
            lambda c, exc=exc: events.append(
                c,
                work_item_row["id"],
                ChainEvent.SWEEP_FAILED,
                {"node_id": node_id, "task": task_path, "error": str(exc)},
            )
        )


def kept_past_checkout_stop(c, wid: str, node_id: str, task_path: str, round: int) -> str | None:
    """The status a retry keeps for an in-place task its after-task check
    stopped (`inplace.check_task`) without asking it to run again: once, for the
    same round's measurement, while that stop is the item's last and the walk
    has not moved on since -- a fix cycle started after it is moving on."""
    stop = c.execute(
        "SELECT seq, payload FROM events WHERE work_item_id = ? AND type = ? "
        "ORDER BY seq DESC LIMIT 1",
        (wid, WorkItemEvent.NEEDS_HUMAN),
    ).fetchone()
    if stop is None:
        return None
    p = json.loads(stop["payload"])
    facts = p.get("facts") or {}
    if (
        p.get("kind") != StopKind.CHECKOUT
        or p.get("node_id") != node_id
        or facts.get("task") != task_path
        or facts.get("rerun", True)
        or facts.get("round") != round
    ):
        return None
    moved_on = c.execute(
        "SELECT 1 FROM events WHERE work_item_id = ? AND seq > ? AND ("
        "(type = ? AND json_extract(payload, '$.node_id') != ?) "
        "OR (type = ? AND json_extract(payload, '$.node_id') = ?) "
        "OR type IN (?, ?, ?, ?, ?)) LIMIT 1",
        (
            wid,
            stop["seq"],
            ChainEvent.NODE_STARTED,
            node_id,
            ChainEvent.NODE_COMPLETED,
            node_id,
            GateEvent.REJECTED,
            ChainEvent.RUN_FORKED,
            ChainEvent.BASE_CHANGE_RESTART,
            ChainEvent.MERGE_REJECTION_RESTART,
            ChainEvent.FIX_CYCLE_STARTED,
        ),
    ).fetchone()
    if moved_on:
        return None
    s = c.execute(
        "SELECT status FROM worker_sessions WHERE work_item_id = ? AND id = ?",
        (wid, facts.get("session")),
    ).fetchone()
    return s["status"] if s is not None and s["status"] in _ADVANCING else None


def _last_left_out(db, work_item_id: str) -> list[str] | None:
    """The paths the item's newest `sweep_left_out` named, if any."""
    row = db.read(
        lambda c: c.execute(
            "SELECT payload FROM events WHERE work_item_id = ? AND type = ? "
            "ORDER BY seq DESC LIMIT 1",
            (work_item_id, ChainEvent.SWEEP_LEFT_OUT),
        ).fetchone()
    )
    return json.loads(row["payload"]).get("paths") if row is not None else None


async def _launch_agent(
    db,
    run_dirs,
    t: AgentTask,
    node,
    work_item_row,
    worktree,
    *,
    task,
    inv,
    harness_id: str,
    harnesses,
    sandbox,
    checkout,
    launch,
    common: dict,
    resumable: bool,
    instruction: str,
    note,
    note_source: str,
    time_cap,
    runner: str | None = None,
    placed_claim=None,
    budget: _policy.Budget = _policy.NO_BUDGET,
) -> tuple[str, bool]:
    """One candidate's launch for `dispatch_node`: `(status, final)`, `final`
    when the launch never started and the status is the task's answer as it
    stands (a refusal is a configuration stop, not a straggler to sweep)."""
    # A task an operator paused mid-turn resumes its own provider session when
    # it can, told to carry on with any steer in hand; otherwise it restarts
    # with its original instruction (`resumed-agent-task-preserves-its-
    # session-when-possible`). Never on a fix loop's or a recovery's own
    # instruction, which is a new job, not the paused one.
    resumed = (
        _resumable_session(db, work_item_row["id"], node, task, harnesses.valid.get(inv.harness))
        if resumable
        else None
    )
    if resumed is not None:
        await db.write(
            lambda c: events.append(
                c,
                work_item_row["id"],
                SessionEvent.AGENT_SESSION_RESUMED,
                {"task": task.path, "session_id": resumed[0]},
                node_id=node.id,
            )
        )
    # Delivered only to a task that declares it (`AgentTask.inputs`, Ruling 47):
    # the change under review, written out for this session.
    package = None
    if AgentInput.REVIEW_PACKAGE in t.inputs:
        # The package is read off the worktree with host git, which must not
        # race a sandboxed co-task still writing it (Kraft-69rwp).
        try:
            stops.refuse_live_sandboxed_session(
                db, work_item_row, launch, what="the review package"
            )
        except RuntimeError as exc:
            status = await config_error_session(db, run_dirs, common, f"{task.path}: {exc}\n")
            return status, True
        package = prompts.review_package(
            db, run_dirs, work_item_row["id"], worktree, task.path, common["session_id"]
        )
    # And the review bots' feedback to a task that declares that: copied for this
    # session, so a fallback launch's own session is handed it too.
    feedback = None
    if AgentInput.BOT_FEEDBACK in t.inputs:
        feedback = prompts.bot_feedback(
            db,
            run_dirs,
            work_item_row["id"],
            node,
            common["round"],
            common["session_id"],
            reply=await _reply_round_of(db, work_item_row, node, worktree),
        )
    # Step outputs: this candidate's own session gets its own output folder, and
    # is told about it after whatever instruction it runs (`AGENT_RESUMED_NOTE`
    # included, and an override that replaced the task's own), the way the repo's
    # PR rules are.
    extra_env: dict[str, str] = {}
    notes = ""
    extra_ro, reads_env = _reads_mounts(run_dirs, work_item_row, node.id, t)
    extra_env |= reads_env
    if reads_env:
        # Only a writer that left a snapshot is named: there is nothing of the others.
        present = [
            writer
            for writer in resolve_reads(node.id, t.reads)
            if str(item_paths.snapshot_dir(run_dirs, work_item_row["id"], writer)) in extra_ro
        ]
        notes += prompts.reads_note(present, declared_variables(work_item_row, present))
    if t.outputs is not None:
        decl = _output_decl(t, task, launch)
        files = item_paths.session_files(run_dirs, work_item_row["id"], common["session_id"])
        folder = await asyncio.to_thread(outputs.declare, files, decl)
        extra_env["KRAFT_OUTPUT_DIR"] = str(folder)
        if resumed is not None:
            await asyncio.to_thread(
                outputs.carry_over,
                item_paths.session_files(run_dirs, work_item_row["id"], resumed[0]),
                files,
                decl,
            )
        notes += prompts.outputs_note(decl)
    try:
        status = await _agent.run_agent_task(
            db,
            run_dirs,
            command=inv.command,
            harness=inv.harness,
            harnesses=harnesses,
            budget=budget,
            model=inv.model,
            deny_tools=inv.deny_tools,
            effort=inv.effort,
            allowed_tools=inv.allowed_tools,
            grants=inv.grants,
            permission_mode=inv.permission_mode,
            sandbox=sandbox,
            checkout=checkout,
            steering_texts=inv.steering_texts,
            artifact=t.produces,
            method_text=inv.method_text,
            title=work_item_row["title"],
            task_instruction=(
                prompts.steer_prefix(
                    t.produces,
                    work_item_row,
                    worktree,
                    note,
                    run_dirs=run_dirs,
                    source=note_source,
                )
                if note
                else ""
            )
            + (
                (
                    prompts.TAKEOVER_RESUMED_NOTE
                    if resumed.taken_over
                    else prompts.AGENT_RESUMED_NOTE
                )
                if resumed is not None
                else instruction
            )
            + notes,
            extra_env=extra_env,
            extra_ro=extra_ro,
            resume_session_id=resumed[1] if resumed is not None else None,
            repo_path=work_item_row["repo"],
            cwd=worktree,
            repo_entry=launch.repo_entry if launch else None,
            review_package=package,
            read_only=node.checks_read_only(task),
            bot_feedback=feedback,
            time_cap=time_cap,
            harness_id=harness_id,
            runner=placement.remote(runner),
            placed_claim=placed_claim,
            **common,
        )
    except _agent.LaunchRefused as exc:
        # Refused before anything started (Kraft-hr0xr): the same stop as an
        # unavailable harness, never a failed task for a fix loop to relaunch
        # into the same refusal.
        return await config_error_session(db, run_dirs, common, f"{task.path}: {exc}\n"), True
    return status, False


def declared_variables(row, writers: Sequence[str]) -> dict[str, tuple[str, ...]]:
    """The variables each of `writers` (task paths) declares in the item's
    chain as frozen now, `()` for one that declares none or is not there. The
    current declaration, not whatever an older snapshot's file still holds."""
    chain = store.materialized_chain_of(row)
    declared = {
        task.path: tuple(task.task.outputs.variables)
        for node in (chain.chain.nodes if chain is not None else ())
        for task in node.tasks()
        if getattr(task.task, "outputs", None) is not None
    }
    return {writer: declared.get(writer, ()) for writer in writers}


def _reads_mounts(run_dirs, row, node_id: str, task) -> tuple[tuple[str, ...], dict[str, str]]:
    """What a reader is handed: the snapshot folders of the writers its
    `reads` names that have one (mounted read-only, and no other writer's),
    and `KRAFT_READS_DIR` -- set whenever `reads` is not empty, so a reader of
    a writer that left nothing finds an empty place rather than an unset
    variable. A task with no `reads` gets neither."""
    reads = getattr(task, "reads", None)
    if not reads:
        return (), {}
    mounts = []
    for writer in resolve_reads(node_id, reads):
        folder = item_paths.snapshot_dir(run_dirs, row["id"], writer)
        with contextlib.suppress(OSError):
            if stat.S_ISDIR(folder.lstat().st_mode):
                mounts.append(str(folder))
    return tuple(mounts), {"KRAFT_READS_DIR": str(item_paths.outputs_dir(run_dirs, row["id"]))}


def _output_decl(t: AgentTask | SubprocessTask, task, launch) -> outputs.Decl:
    """What `t` declared as outputs, with the size cap the launch carries."""
    return outputs.Decl(
        writer=task.path,
        files=tuple(t.outputs.files),
        variables=tuple(t.outputs.variables),
        max_bytes=launch.outputs_max_bytes if launch else _policy.DEFAULT_OUTPUTS_MAX_BYTES,
    )


class ResumedSession(NamedTuple):
    session_id: str
    provider_id: str
    #: A person worked in the provider session (`kraft item takeover`).
    taken_over: bool = False


def _resumable_session(db, work_item_id: str, node, task, harness) -> ResumedSession | None:
    """The paused session `task` resumes -- its row id and the provider's own
    session id -- or None to restart it. Only a harness that can resume, only
    the task's latest session and only if an operator paused it, never from
    before a retry or a restart (7a's rule: a new pass never reuses a pre-retry
    session). The provider id is the one a takeover left on the row, which is
    the person's fork, else the one its log names."""
    if harness is None or not harness.supports("resume"):
        return None
    paused = db.read(lambda c: store.resumable_agent_session(c, work_item_id, node.id, task.path))
    if paused is None:
        return None
    if paused["cli_session_id"]:
        return ResumedSession(paused["id"], paused["cli_session_id"], True)
    # The harness's own schema (Kraft-wge0e): a codex thread id is not on a
    # claude `system`/`init` line.
    reader = _agent.log_reader(harness)
    if reader is None:
        return None
    provider = _usage.READERS[reader].session_id(Path(paused["log_path"]))
    return ResumedSession(paused["id"], provider) if provider else None


async def measure_node(
    db,
    run_dirs,
    work_item_id,
    node: ResolvedNode,
    row,
    worktree,
    *,
    steps: tuple[ResolvedStep, ...] | None = None,
    instruction_override: str | None = None,
    round: int = 0,
    steer: Steer | None = None,
    launch: LaunchContext | None = None,
    budget: _policy.Budget = _policy.NO_BUDGET,
    loop_severities: frozenset[str] = _policy.DEFAULT_LOOP_SEVERITIES,
    start_step: int = 0,
    spent: set[str] | None = None,
    preserve: frozenset[str] = frozenset(),
) -> tuple[str, list[ResolvedTask], list[BaseException]]:
    """Run `steps` (the node's own, by default) and report one verdict.

    `steps` is what makes one execution shape enough: a recovery plan and a fix
    loop are the same ordered-steps walk over a different group of steps from
    the same node, so `walk` hands its own group in rather than this function
    growing a second branch for each.

    `spent` arms task- and step-level recovery for the node's own steps
    (`nearest-recovery-handler-wins`): once a step has settled
    (`parallel-step-settles-before-recovery`), each failed task's nearest
    handler below the node runs -- task handlers one at a time
    (`recovery-tasks-run-after-a-concurrent-step-settles`) and each followed by
    a retry of that task alone (`task-recovery-retries-only-the-task`), then
    the step's handler for the failed tasks that declare none, followed by a
    retry of the whole step (`step-recovery-retries-the-entire-step`). Each
    handler's path goes into `spent`, so it runs at most once for as long as
    the caller keeps the set -- `walk.walk_node` keeps one per entry into the
    node. A node-level handler is `walk`'s, not this function's. `None`, as
    for a recovery plan or a fix loop, means no handler here runs at all.
    """
    groups = node.steps if steps is None else steps
    # Only the node's own steps are the node's progress. A recovery plan or a
    # fix loop is work *about* the node, so it neither re-enters it nor moves
    # the resume cursor a later measuring pass reads back.
    own = steps is None
    if own:
        await node_runs.entered(db, Path(worktree) if worktree else None, work_item_id, node.id)

    # Kraft-37myi: read per dispatch, not once per node. The old single read
    # above this loop carried the comment "the worktree's HEAD does not move
    # while this node's own tasks are still being measured", which stopped
    # being true the moment a fix cycle could commit mid-node.
    # `git_read` never raises; None just means "never reusable", same as
    # before. `worktree` is None only in a unit test that stubs `dispatch_node`
    # out entirely.
    def _head() -> str | None:
        tip = inplace.head_ref(row)
        return _config.git_read(Path(worktree), "rev-parse", tip) if worktree else None

    def _skipped(task: ResolvedTask) -> bool:
        """Under a task or step path an operator skipped in this run."""
        if not own:
            return False
        skipped = db.read(lambda c: store.skipped_paths(c, work_item_id))
        return any(task.path == p or task.path.startswith(p + ".") for p in skipped)

    async def _measure(task: ResolvedTask, *, retry: bool = False) -> str:
        if _skipped(task):
            return "done"
        verdict = await _measure_task(task, retry=retry)
        # Skipped while it ran: the skip stopped its session, which ends
        # `paused`, and a skip is not a pause of the walk.
        return "done" if verdict == "paused" and _skipped(task) else verdict

    async def _measure_task(task: ResolvedTask, *, retry: bool = False) -> str:
        if store.is_in_place(row) and not retry:
            kept = db.read(
                lambda c: kept_past_checkout_stop(c, work_item_id, node.id, task.path, round)
            )
            if kept is not None:
                return kept
        if task.path in preserve and not retry:
            # A task retry's completed sibling (`RunFork.preserved`): its latest
            # outcome stands, whatever HEAD the retried task later moves.
            kept = db.read(
                lambda c: store.latest_session_per_task(c, work_item_id, node.id, [task.path])
            )
            if kept and kept[0]["status"] in _ADVANCING:
                return kept[0]["status"]
        # Kraft-gl9d: a crash/resume re-entry into this same (node, round) must
        # not re-spend an agent session on a task whose session already reached
        # 'done' against the worktree as it stands right now.
        head_sha = _head()
        # A null head_sha is never reusable (`reusable_session` itself would
        # say so) -- skip the read entirely rather than asking a test double
        # that has no worktree, and thus no HEAD, to answer it. Nor is a
        # recovery's retry: it exists to run the task again, and a sibling's
        # `done` from the settled step is exactly what it must not stand in for.
        # Whether a session from before a `/retry` is stale is
        # `reusable_session`'s own call (Kraft-znsvg), for every caller alike.
        reused = (
            db.read(
                lambda c: store.reusable_session(
                    c, work_item_id, node.id, task.path, round, head_sha
                )
            )
            if head_sha is not None and not retry
            else None
        )
        if reused is not None:
            return reused["status"]
        if getattr(task.task, "outputs", None) is not None:
            # A new run supersedes the last one's outputs: a reader sees
            # nothing stale. Not for a reused or preserved session above, which
            # still stands.
            await asyncio.to_thread(outputs.clear, run_dirs, work_item_id, task.path)
        return await dispatch_node(
            db,
            run_dirs,
            task,
            node,
            row,
            worktree,
            instruction_override=instruction_override,
            loop_severities=loop_severities,
            round=round,
            steer=steer,
            launch=launch,
            budget=budget,
        )

    # One step at a time, concurrently within a step
    # (`exec-node-orders-concurrent-task-groups`).
    #
    # (task, result) pairs, never positional indices into a flat task list: a
    # step that stops the node leaves `results` shorter than the task list, and
    # `tasks[i]` would then name the wrong task in `failed` -- silently, into
    # the fix loop and the on_failure repair.
    async def _wrote(before, scope: str) -> bool:
        return await _read_only.violation(
            db, row, launch, worktree, before, node_id=node.id, scope=scope
        )

    async def _snapshot(flagged: bool, tasks):
        if not flagged:
            return None
        if store.is_in_place(row) and any(_takes_the_checkout(t.task) for t in tasks):
            # The take is Kraft's own move, not the scope's write; a refusal
            # is the task's to report, from its own take.
            with contextlib.suppress(inplace.CheckoutRefused):
                await inplace.take(
                    db, run_dirs, row, attachments=entry.attachments_of(row), walk=True
                )
        return _read_only.snapshot(db, row, launch, worktree)

    async def _settle(tasks, step: ResolvedStep, *, retry: bool = False) -> list:
        # A read_only step is checked around every run of its tasks, a
        # recovery's retry included; the handler itself runs outside it.
        before = await _snapshot(step.read_only, tasks)
        results = await asyncio.gather(
            *(_measure(t, retry=retry) for t in tasks), return_exceptions=True
        )
        # An `AssertionError` is Kraft's own broken invariant (and, under
        # pytest, the real-agent guard), never evidence about the code a task
        # measured -- so it is not a failed task for a fix loop to spend paid
        # cycles on. It propagates, once every co-task has settled: the daemon's
        # `deps` crash handler stops the item naming it, and a test fails
        # (Kraft-cpotk).
        for r in results:
            if isinstance(r, AssertionError):
                raise r
        if await _wrote(before, step.path):
            return [READ_ONLY_VIOLATED] * len(tasks)
        return list(results)

    async def _handle(handler, scope: str, failed: list[ResolvedTask]):
        if scope == "step":
            note = prompts.failure_note(node, [t.task.id for t in failed])
        else:
            session = _latest_session(db, work_item_id, node, failed[0])
            status = session["status"] if session is not None else "failed"
            note = prompts.task_failure_note(failed[0].task.id, status, session, run_dirs=run_dirs)
        return await run_recovery(
            db,
            run_dirs,
            work_item_id,
            node,
            row,
            worktree,
            handler=handler,
            scope=scope,
            failed=failed,
            note=note,
            steer=steer,
            launch=launch,
            budget=budget,
            measured_round=round,
            round=round,
            loop_severities=loop_severities,
        )

    async def _recover(step: ResolvedStep, results: list) -> tuple[list, tuple | None]:
        """`results` after this step's own handlers ran, or the handler's own
        stop when one could not finish (a pause, a config error, a rate limit
        ...): that is the verdict, not the task failure it was answering."""
        if spent is None or any(_is_stop(r) for r in results):
            return results, None
        status = {t.path: r for t, r in zip(step.tasks, results, strict=True)}
        failed = [t for t in step.tasks if _recoverable(status[t.path], node)]
        if not failed:
            return results, None
        for task in failed:
            if not task.on_failure or task.path in spent:
                continue
            spent.add(task.path)
            verdict, h_failed, h_excs = await _handle(task.on_failure, "task", [task])
            if verdict == "ok":
                (status[task.path],) = await _settle([task], step, retry=True)
            elif verdict != "failed":
                return results, (verdict, h_failed, h_excs)
        rest = [t for t in failed if not t.on_failure]
        if rest and step.on_failure and step.path not in spent:
            spent.add(step.path)
            verdict, h_failed, h_excs = await _handle(step.on_failure, "step", rest)
            if verdict == "ok":
                # Every task, a task-recovered one too (step-recovery-retries-the-entire-step).
                return await _settle(step.tasks, step, retry=True), None
            if verdict != "failed":
                return results, (verdict, h_failed, h_excs)
        return [status[t.path] for t in step.tasks], None

    # A read_only node is checked around its own steps, a step around its
    # tasks (`_settle`); recovery and fix loops run outside either check.
    node_before = await _snapshot(
        own and getattr(node.node, "read_only", False), [t for g in groups for t in g.tasks]
    )
    if own and _starts_early(node):
        # One measurement spans its parks and resumes: only the first entry at a
        # round opens it, a later one finds it open.
        open_at = open_measurement(db, work_item_id, node.id)
        if open_at is None or open_at["round"] != round:
            await db.write(lambda c: store.begin_measurement(c, work_item_id, node.id, round))
    outcomes: list[tuple[ResolvedTask, object]] = []
    early = own and _starts_early(node)
    ended_early = False

    # In a reply round a decline holds whether or not its measurement ended early.
    in_reply = (
        own
        and await _reply_round.current(
            db, work_item_id, node.id, lambda: _reply_round.item_head(row, worktree)
        )
        is not None
    )

    def _ends_early(step: ResolvedStep) -> bool:
        """Whether `step`, which just advanced, reports a finding the fix loop would
        take that it has not already declined on this commit."""
        found, _ = collect_findings(db, work_item_id, node, round, steps=(step,), run_dirs=run_dirs)
        head = _config.git_read(Path(worktree), "rev-parse", "HEAD") if worktree else None
        declined = declined_fingerprints(db, work_item_id, node.id, head, every=in_reply)
        return any(f.severity in loop_severities and f.fingerprint not in declined for f in found)

    for index, step in enumerate(groups):
        # A resumed node skips the steps before `start_step` -- they already
        # passed.
        if index < start_step:
            continue
        if own:
            # Recorded before the step runs, not after, so a crash mid-step
            # resumes at that step rather than past it.
            await db.write(lambda c, i=index: store.set_current_step(c, work_item_id, i))
        results = await _settle(step.tasks, step)
        if own:
            results, stopped = await _recover(step, results)
            if stopped is not None:
                return stopped
        outcomes.extend(zip(step.tasks, results, strict=True))
        # Anything but a clean pass stops the node: a later step exists
        # precisely because it must not run against an unsettled earlier one.
        # `_ADVANCING` (executor/context.py) is the existing definition of
        # "this task moved the node forward": ("done", "done_with_concerns").
        if any(isinstance(r, BaseException) or r not in _ADVANCING for r in results):
            break
        # Not at the last step: nothing would be skipped, so it is an ordinary
        # measurement.
        if early and index < len(groups) - 1 and _ends_early(step):
            ended_early = True
            break
    if all(r != READ_ONLY_VIOLATED for _, r in outcomes) and await _wrote(node_before, node.id):
        outcomes = [(t, READ_ONLY_VIOLATED) for t, _ in outcomes]
    results = [r for _, r in outcomes]
    # Outranks every other outcome, a pause too: whatever else happened, the
    # worktree a read_only scope promised to leave alone is not the one it found.
    if READ_ONLY_VIOLATED in results:
        return READ_ONLY_VIOLATED, [t for t, r in outcomes if r == READ_ONLY_VIOLATED], []
    # Next, and ahead of a pause for the same reason: the merge found a head
    # no final review saw, and whatever else happened, it must go back there.
    if UNREVIEWED_HEAD in results:
        return UNREVIEWED_HEAD, [t for t, r in outcomes if r == UNREVIEWED_HEAD], []
    # And the merge that has already happened, which only a person can answer.
    if LANDED_UNREVIEWED in results:
        return LANDED_UNREVIEWED, [t for t, r in outcomes if r == LANDED_UNREVIEWED], []
    # A pause stops the walk where it stands: the node is neither done nor failed,
    # and resume relaunches it. It outranks a co-task's failure, which was almost
    # certainly the same SIGTERM arriving on a different row.
    if any(r == "paused" for r in results):
        return "paused", [], []
    # A human's interruption still outranks this, but a task that never
    # launched outranks a rate limit, a budget breach and a co-task's failure:
    # none of those are evidence about anything while a task in this node
    # could not even start (Kraft-579).
    if any(r == CONFIG_ERROR for r in results):
        return CONFIG_ERROR, [t for t, r in outcomes if r == CONFIG_ERROR], []
    if any(r == CHECKOUT_REFUSED for r in results):
        return CHECKOUT_REFUSED, [t for t, r in outcomes if r == CHECKOUT_REFUSED], []
    # A scope's time ran out (Ruling 194): nothing about the code failed, and
    # no recovery or fix cycle may spend more of the time that is gone.
    if any(r == TIME_CAPPED for r in results):
        return TIME_CAPPED, [t for t, r in outcomes if r == TIME_CAPPED], []
    if any(r == RATE_LIMITED for r in results):
        return RATE_LIMITED, [], []
    if any(r == WAIT_TIMED_OUT for r in results):
        return WAIT_TIMED_OUT, [t for t, r in outcomes if r == WAIT_TIMED_OUT], []
    if any(r == WAITING for r in results):
        # The waiting tasks, so the stop can park the item until the earliest
        # of their next observations.
        return WAITING, [t for t, r in outcomes if r == WAITING], []
    if any(r == INFRA_STOP for r in results):
        return INFRA_STOP, [], []
    # Not a failure, so it must not reach `failed` and open a fix loop or an
    # on_failure repair. The node stopped on purpose.
    if any(r == BASE_MOVED for r in results):
        return BASE_MOVED, [], []
    # A rebase conflict, in a node that declares the handler for one
    # (`rebase-conflict-requires-explicit-handler`): that handler, not a
    # recovery or a fix cycle, answers it. Without one it is a task failure
    # like any other, below.
    if own and node.on_conflict:
        conflicted = [
            t for t, r in outcomes if r == CONFLICT or isinstance(r, _builtins.RebaseConflict)
        ]
        if conflicted:
            return CONFLICT, conflicted, [r for r in results if isinstance(r, BaseException)]
    # A merge train or queue dropped the merge request: never a recovery's or a
    # fix cycle's to answer, which could re-queue what a person took off or
    # merge their own commit unseen. The node's `on_merge_rejected` repairs
    # it, or, with none, `walk` stops the item for a person.
    rejected = [t for t, r in outcomes if r == MERGE_REJECTED]
    if rejected:
        return MERGE_REJECTED, rejected, [r for r in results if isinstance(r, BaseException)]
    # Logged before the BUDGET rung returns: a co-task can raise in the same node
    # as a budget-refused agent, and that traceback is the only record of it.
    excs = [r for r in results if isinstance(r, BaseException)]
    for exc in excs:
        logger.error("measuring task raised in node %s: %r", node.id, exc)
    # paused > rate_limited > budget > failed. A pause is a human's instruction
    # and outranks everything. A rate limit and a budget breach both outrank a
    # co-task's failure because the agent's "failure" is not evidence about the
    # code; a rate limit outranks a budget breach because it is Kraft's own
    # spend policy refusing to start, not an external constraint the agent hit.
    if any(r == BUDGET for r in results):
        return BUDGET, [], []
    # Fail closed: only an advancing status is a pass. `failed`, `needs_context`
    # and `conflict` are the statuses a task is expected to fail with, and
    # anything else -- `infra`, `unknown`, a status some adapter invents later --
    # is a result nobody here understands, which must never read as success
    # (Kraft-tfnjt). Every stop sentinel has already returned above.
    failed = [t for t, r in outcomes if isinstance(r, BaseException) or r not in _ADVANCING]
    if failed:
        return "failed", failed, excs
    return (ENDED_EARLY if ended_early else "ok"), [], []


#: A task in one of these states failed outright. `measure_node` fails these
#: and, closed, any status it does not recognize too.
_FAILING_STATUSES = tuple(s for s, tier in SCOPE.items() if tier == "task")

#: Every status that stops a node rather than failing it (`context.SCOPE`'s
#: `stop` and `chain` tiers). None of them is evidence about the code, so none
#: of them may spend a recovery.
_STOPS = frozenset(s for s, tier in SCOPE.items() if tier in ("stop", "chain"))


def _is_stop(result: object) -> bool:
    return not isinstance(result, BaseException) and result in _STOPS


def _recoverable(result: object, node: ResolvedNode) -> bool:
    """Whether a task's result is a failure a recovery handler answers.

    Not a stop (`_STOPS`), not a pass, and not `needs_context`: a question an
    agent asked is addressed to a human, and no repair task can answer it
    (Kraft-rv6i). A rebase `conflict` belongs to the node's explicit conflict
    handler when it declares one (`rebase-conflict-requires-explicit-
    handler`), so no recovery handler spends itself on it first. A merge
    train's or queue's `merge_rejected` is never one: the node's
    `on_merge_rejected` answers it, or a person."""
    if isinstance(result, BaseException) and not isinstance(result, _builtins.RebaseConflict):
        return True
    if result in _ADVANCING or result in _STOPS or result in ("needs_context", MERGE_REJECTED):
        return False
    conflict = result == CONFLICT or isinstance(result, _builtins.RebaseConflict)
    return not (conflict and node.on_conflict)


def _latest_session(db, work_item_id: str, node: ResolvedNode, task: ResolvedTask):
    return db.read(
        lambda c: c.execute(
            "SELECT * FROM worker_sessions WHERE work_item_id = ? AND node_id = ? "
            "AND hook_point = ? ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (work_item_id, node.id, task.path),
        ).fetchone()
    )


async def run_recovery(
    db,
    run_dirs,
    work_item_id: str,
    node: ResolvedNode,
    row,
    worktree,
    *,
    handler: tuple[ResolvedStep, ...],
    scope: str,
    failed: list[ResolvedTask],
    note: str,
    steer: Steer | None,
    launch: LaunchContext | None,
    budget: _policy.Budget,
    measured_round: int,
    round: int,
    loop_severities: frozenset[str] = _policy.DEFAULT_LOOP_SEVERITIES,
) -> tuple[str, list[ResolvedTask], list[BaseException]]:
    """Run one recovery handler -- a task's, a step's, the node's, or the
    node's conflict handler -- and report its own verdict. Retrying what it
    recovered is the caller's, because only the caller knows the scope.

    The handler is told what the orchestrator already knows (`note`, and the
    findings the failing measurement left) so it does not rediscover it
    (Kraft-s7c04.26). A person's own steer leads and keeps its own template;
    Kraft's context is appended to it, never substituted for it.
    """
    await db.write(
        lambda c: events.append(
            c,
            work_item_id,
            ChainEvent.NODE_RECOVERY_STARTED,
            {
                "node_id": node.id,
                "scope": scope,
                "failed_tasks": [t.path for t in failed],
                "tasks": [t.path for step in handler for t in step.tasks],
            },
        )
    )
    found, _reported = collect_findings(db, work_item_id, node, measured_round, run_dirs=run_dirs)
    seeded = prompts.seeded_findings_note(found) if found else None
    note = f"{note}\n{prompts.SUGGEST_ACTION}"
    context = f"{note}\n\n{seeded}" if seeded else note
    if steer is not None and steer and not steer.targeted and not steer.withholds(node.id):
        # A steer addressed to tasks by path is theirs, never a repair's.
        # `.take()` because the incoming note is folded into the one replacing
        # it -- leaving it undelivered here would deliver it twice
        # (Kraft-s7c04.58 covers the two-hook case this single Steer cannot
        # serve).
        repair_steer = Steer(f"{steer.take()}\n\n{context}", source=steer.source)
    else:
        repair_steer = Steer(context, source="seeded")
    verdict, h_failed, h_excs = await measure_node(
        db,
        run_dirs,
        work_item_id,
        node,
        row,
        worktree,
        steps=handler,
        round=round,
        steer=repair_steer,
        launch=launch,
        budget=budget,
        loop_severities=loop_severities,
    )
    if verdict == "ok" and scope != "conflict":
        doubted = [
            t for step in handler for t in step.tasks if repair_doubts(db, work_item_id, node, [t])
        ]
        if doubted:
            return REPAIR_DOUBTED, doubted, []
    return verdict, h_failed, h_excs


def repair_doubts(
    db, work_item_id: str, node: ResolvedNode, tasks: list[ResolvedTask]
) -> list[str]:
    """`task: concerns` for each of `tasks` whose latest session ended
    `done_with_concerns` -- what `REPAIR_DOUBTED` stops on."""
    doubts = []
    for task in tasks:
        session = _latest_session(db, work_item_id, node, task)
        if session is not None and session["status"] == "done_with_concerns":
            concerns = _subprocess.read_concerns(Path(session["result_path"]))
            doubts.append(f"{task.task.id}: {concerns or '(no concerns given)'}")
    return doubts


def measured_tasks(
    node: ResolvedNode, steps: tuple[ResolvedStep, ...] | None = None
) -> dict[str, ResolvedTask]:
    """The tasks one measuring pass ran, by canonical path.

    The same `steps` defaulting `measure_node` uses, so a readback of a pass
    over a recovery plan or a fix loop looks at that group's own tasks and not
    the node's.
    """
    return {t.path: t for step in (node.steps if steps is None else steps) for t in step.tasks}


def _starts_early(node: ResolvedNode) -> bool:
    """Whether the node's fix loop may start before the node has finished measuring."""
    loop = getattr(node.node, "fix_loop", None)
    return bool(loop and loop.early)


def open_measurement(db, work_item_id: str, node_id: str) -> dict | None:
    """The item's open measurement of `node_id`, with the step cursor as `"step"`.

    Open means stored for this node and begun at or after the node's current run
    (`ci_reruns.node_run_start`): a retry, a fork, a base-change or merge-rejection
    restart, a gate decision and the node's completion each start a new run, so
    a measurement stopped before its record never outlives them. A park, a crash
    and a resume write none of those, so it goes on through them. `walk` and
    `measure_node` both read it here, never from the store."""

    def read(c):
        stored = store.stored_measurement(c, work_item_id)
        if stored is None or stored["node_id"] != node_id:
            return None
        run_start = ci_reruns.node_run_start(c, work_item_id, node_id)
        return stored if stored["since"] >= run_start else None

    return db.read(read)


def _reached(db, work_item_id: str, node: ResolvedNode) -> int | None:
    """The step the node's measurement has reached (its cursor), for a node whose
    fix loop starts early; None for every other node, which reads as before."""
    if not _starts_early(node):
        return None
    return db.read(
        lambda c: c.execute(
            "SELECT current_step FROM work_items WHERE id = ?", (work_item_id,)
        ).fetchone()["current_step"]
    )


def _current_rows(
    rows: list[sqlite3.Row], steps: tuple[ResolvedStep, ...], reached: int | None = None
) -> dict[str, list[sqlite3.Row]]:
    """The rows that are this measurement's result, by task path.

    `rows` is one round's sessions in creation order. A round number repeats
    whenever a node is entered again without its counter moving, so a step this
    pass never reached still has its rows from the pass before. A later step
    only runs once every task of the earlier one advanced (`measure_node`), so
    an earlier task whose own result did not advance, and is newer than a later
    step's row, proves that row is from before: it is dropped (Kraft-0ko3s).
    An older row is otherwise often the intended result (a resume, a reused
    session, a preserved sibling), which is why nothing here compares a row
    against an event.

    Per task, what is left is read the way `collect_findings` documents: the
    last row, or for a builtin scope loop every row at its latest head. The
    barrier is judged by those same rows, so it fires only where the collector
    itself reads the earlier task as not passed.

    `reached`, given for a node whose fix loop starts early, replaces that rule:
    an early end leaves the later steps' rows from an earlier measurement in
    place, and the barrier cannot see them. A step past `reached` (the cursor)
    contributes nothing, and every step up to it reads its latest rows whatever
    their status, a reused or preserved session included.
    """
    # shortcut: a task an operator skipped after it failed still sets the barrier
    # (a skip writes no row), upgrade if a later step's reused row must survive it.
    current: dict[str, list[sqlite3.Row]] = {}
    barrier = -1
    for index, step in enumerate(steps):
        if reached is not None and index > reached:
            break
        # Moved only once the step is done: its tasks ran together, so none of
        # them is evidence about another.
        stopped_at = barrier
        for task in step.tasks:
            mine = [
                (i, row)
                for i, row in enumerate(rows)
                if (reached is not None or i > barrier) and row["hook_point"] == task.path
            ]
            if not mine:
                continue
            if isinstance(task.task, BuiltinTask):
                latest_head = mine[-1][1]["head_sha"]
                mine = [(i, row) for i, row in mine if row["head_sha"] == latest_head]
            else:
                mine = mine[-1:]
            current[task.path] = [row for _, row in mine]
            stopped_at = max(
                [stopped_at, *(i for i, row in mine if row["status"] not in _ADVANCING)]
            )
        barrier = stopped_at
    return current


def _skipped_triage(task: ResolvedTask, rows) -> bool:
    """A triage that started no agent: `skipped_session`'s `done` row with no head."""
    return (
        isinstance(task.task, AgentTask)
        and AgentInput.BOT_FEEDBACK in task.task.inputs
        and all(r["head_sha"] is None and r["status"] == "done" for r in rows)
    )


def collect_findings(
    db,
    work_item_id: str,
    node: ResolvedNode,
    round: int,
    *,
    steps: tuple[ResolvedStep, ...] | None = None,
    dropped: dict[str, int] | None = None,
    has_session: dict[str, bool] | None = None,
    run_dirs=None,
    reply_round: bool = False,
):
    """(findings, task paths that reported at least one) for one cycle.

    A parsed finding keeps only the review-bot thread ids that were in the
    collection its session was handed, of a bot with replies on, and on its own
    file (`findings.on_their_files`); without `run_dirs` no collection is known
    and every thread id is dropped.

    `dropped`, when given, is filled with `{task path: entries the parser threw
    away as malformed}`, so a caller can record that a reviewer wrote its
    findings wrong instead of letting that read as a clean review.

    `has_session`, when given, is filled with `{task path: whether it has a
    session at this round}` for every measuring task, so a caller can record
    which tasks this measurement read. A step that fails stops the steps after
    it, and without this a round the later task never ran in reads the same as
    one where it ran and found nothing. In a reply round (`reply_round`) a triage
    that started no agent because nothing new was said (`skipped_session`'s `done` row
    with no head) has no session either: it did not measure, and must not read as
    "triage found nothing".

    Only the node's own measuring tasks: the fix task is dispatched with
    `round=count` and the next measuring pass runs at that same round, so an
    unfiltered query folds the fix agent's result file into the cycle. Only the
    most recent row per hook point, because a re-entry can measure at a round a
    previous pass already used -- `round` seeds from the persisted fix-loop
    counter, which a gate rejection or a wait re-entry does not clear, and a
    `/retry` deletes the counter row so the next pass restarts at 1 instead.
    Either way stale rows sit at the same number.

    A later step's rows from before an earlier step stopped are not read at
    all (`_current_rows`), and that task then has no session here.

    A task that failed without writing a findings file at all -- the
    changed-test-scope builtin is the common case, a subprocess with no findings
    schema to write to -- gets a synthesized `Finding` via `_findings.from_blind_failure` instead
    of vanishing (traced live on a work item that spun for 7 cycles on an
    identical, invisible test failure). `reported` is not extended for it:
    that set means "wrote a real, parseable result file", which a synthesized
    finding does not change -- `walk.py`'s `blind_failures` still computes the
    same way and still forces the loop open, now redundantly with `eligible`,
    which is harmless.

    One task path can carry more than one row in a single round -- the
    changed-test-scope builtin mints one session per matching scope, all under
    this same path (the identity problem, batch-c1 spec's "The identity
    problem underneath all three"). A bare "last wins" read would let a later
    scope's pass silently overwrite an earlier scope's real failure once C2
    stops the loop from short-circuiting on it. Every row for the *latest*
    `head_sha` this hook_point dispatched at is read instead of just the last
    one -- every scope from one dispatch shares that head_sha (stamped once,
    before the loop, in `dispatch_node`'s subprocess branch), so this still
    collapses to the single most recent row for a hook that only ever mints
    one (a re-entry at a *different* head still keeps last-wins there).

    That multi-row read is scoped to builtin tasks -- the only ones a scope
    loop mints more than one session for -- and not to an agent reviewer. A
    reviewer that exits `needs_context` stops before
    `bump_counter`, so a resume re-enters the same round at the same head:
    without this filter, the stale `needs_context` row (no findings file)
    would still share the latest head_sha, hit the `_FAILING_STATUSES` branch
    below, and mint a bogus `from_blind_failure` critical finding alongside
    the real, later row. An agent hook keeps a plain last-wins read instead.

    Every finding this returns -- parsed or synthesized -- carries a
    `Finding.jobs` entry per session that produced it, so a fix agent can
    always pull a job's full session output directly (Kraft-s7c04.34/.35
    brainstorm). A hook's several failing rows in one round (the scope-loop
    case above) become ONE synthesized `Finding` with one `JobRef` per
    failing job, not several near-identical findings -- the fix agent gets
    one coherent notice about the hook, not a fragmented list.
    """
    tasks = measured_tasks(node, steps)
    rows = db.read(lambda c: store.sessions_for_round(c, work_item_id, node.id, round))
    by_hook = _current_rows(
        rows,
        node.steps if steps is None else steps,
        _reached(db, work_item_id, node) if steps is None else None,
    )
    if has_session is not None:
        has_session.update(
            {
                path: path in by_hook
                and not (reply_round and _skipped_triage(tasks[path], by_hook[path]))
                for path in tasks
            }
        )
    found: list[_findings.Finding] = []
    reported: set[str] = set()
    for hook, rows_to_read in by_hook.items():
        blind_jobs: list[_findings.BlindJob] = []
        for row in rows_to_read:
            parsed, n_dropped = _findings.parse_counted(row["result_path"])
            if n_dropped and dropped is not None:
                dropped[hook] = dropped.get(hook, 0) + n_dropped
            if parsed and any(f.threads for f in parsed):
                collected = (
                    prompts.collected_threads(run_dirs, work_item_id, row["id"]) if run_dirs else {}
                )
                # Only a thread of a bot with replies on: with replies off a finding
                # keeps no thread id, so no payload, prompt or copy changes.
                parsed = _findings.on_their_files(
                    parsed, {tid: t.get("file") for tid, t in collected.items() if t["replies"]}
                )
            if parsed:
                reported.add(hook)
                job = _findings.JobRef(
                    label=hook, log_ref=_findings.session_log_ref(work_item_id, row["id"])
                )
                found.extend(replace(f, jobs=(job,)) for f in parsed)
            elif row["status"] in _FAILING_STATUSES:
                task = tasks[hook].task
                # An agent's recorded command is its whole argv, prompt and all:
                # nothing to re-run, and a prompt that carries last round's
                # findings (`inputs: [carried_findings]`) would fold into this
                # finding and grow it every round.
                command = (
                    None
                    if isinstance(task, AgentTask)
                    else row["command"]
                    or (task.command if isinstance(task, SubprocessTask) else None)
                )
                blind_jobs.append(
                    _findings.BlindJob(
                        session_id=row["id"], log_path=row["log_path"], command=command
                    )
                )
        if blind_jobs:
            found.append(_findings.from_blind_failure(hook, work_item_id, blind_jobs))
    return found, reported


def needs_context_question(
    db, work_item_id: str, node: ResolvedNode, round: int, *, first_iteration: bool = False
) -> str | None:
    """The question from a `needs_context` row in this round, or None.

    Same latest-row-per-hook-point read as `collect_findings` (a resume or
    `/retry` re-enters with stale rows still sitting there, so a first-match
    scan could re-stop the item on a historical row forever) but deliberately
    NOT its "only the measured tasks" filter: the fix loop's own tasks are
    dispatched with this same round, and including them is exactly how a fix
    task's own `needs_context` is meant to surface, one iteration later.

    `first_iteration` is the exception to that, and only that: on the entry's
    very first pass there is by definition no fix from *this* entry yet, so
    any fix row at this round belongs to a bygone one. It matters because
    `walk_node` now seeds `round` from the persisted counter, and it is also
    re-entered on paths that are not resumes -- a gate rejection walking back
    to a fix_loop node, and the wait scheduler -- where the `retry_counters`
    row survives (only `retry_after_cap` deletes it). Without this, the last
    pass's fix question would stop the new pass before it ran a single cycle:
    the same stranding `ESCALATION_HOOK` below closes, through a third door.
    Defaults off so every other caller keeps today's behaviour.

    The fix loop's judge is the one exception. The judge is a brake bolted onto the
    cap and never a second way to get stuck (`_judge_result` fails open
    in-process), but its session row persists -- so without this filter a
    judge that exited `needs_context` would strand the item on the judge's
    own question at the next re-entry, which is exactly the design's
    forbidden case arriving one iteration late.

    `ESCALATION_HOOK` is excluded for the same reason, through a different
    door. An escalation is a conversation with a human, not a measurement:
    its `needs_context` *is* the question that opened the conversation, so
    re-reading it once the human has answered re-stops the node on a question
    that has already been settled -- forever, because nothing ever rewrites
    that row. On e983d85c that cost $4.86 and 38 minutes, the human's answer
    reviewed and discarded twice with no code changed, and the item was then
    skipped with a CRITICAL finding still open (Kraft-7itv follow-up).
    """
    skip = {ESCALATION_HOOK} | ({node.judge.path} if node.judge is not None else set())
    if first_iteration:
        skip |= {t.path for step in node.fix_loop for t in step.tasks}
    rows = db.read(lambda c: store.sessions_for_round(c, work_item_id, node.id, round))
    # A measuring task's rows from before an earlier step stopped are not this
    # pass's question. `_current_rows` drops a task's oldest rows first, so its
    # latest row survives exactly when the task is still in the result.
    measuring = measured_tasks(node)
    current = _current_rows(rows, node.steps, _reached(db, work_item_id, node))
    latest: dict[str, sqlite3.Row] = {}
    for row in rows:
        hook = row["hook_point"]
        if hook in skip or (hook in measuring and hook not in current):
            continue
        latest[hook] = row  # ordered by created_at, so last wins
    for row in latest.values():
        if row["status"] == "needs_context":
            return _subprocess.read_question(Path(row["result_path"])) or "(no question given)"
    return None


def fix_task_paths(node: ResolvedNode) -> list[str]:
    """Every canonical path this node's fix loop dispatches under.

    A fix loop is an ordered shape like any other, so it can hold several
    tasks; the readbacks below want "any of this node's fix work", which is the
    whole set rather than one name.
    """
    return [t.path for step in node.fix_loop for t in step.tasks]


def previous_fix_session(db, work_item_id: str, node: ResolvedNode) -> sqlite3.Row | None:
    """The most recently dispatched fix task for this node, or None if none
    has run yet.

    Deliberately NOT scoped to a `round` passed in by the caller: `round` is
    `walk_node`'s own local counter, and on a fresh entry into that function it
    seeds from the persisted `retry_counters` row -- so it lands back on a
    number a *previous* pass over this node already used (a gate rejection
    walking back here, or the wait scheduler, neither of which clears the
    counter), or on 0 after a `/retry` that deleted the row so the next
    `bump_counter` restarts at 1. Either way the `worker_sessions` rows from
    before that re-entry are still in the table. A lookup keyed on the caller's
    local round can therefore collide with an abandoned attempt that happens to
    land on the same round number (worse than nothing: it hands over a
    plausible-looking file from a cycle that was already exhausted), or, after
    a retry reset, miss every previous attempt outright. Ordering by
    `created_at` and taking the last row sidesteps both: whichever fix task
    actually ran most recently for this node is always the right one to hand
    forward, regardless of what round it or the caller's local counter think
    they're at.
    """
    paths = fix_task_paths(node)
    if not paths:
        return None
    rows = db.read(
        lambda c: c.execute(
            "SELECT * FROM worker_sessions WHERE work_item_id = ? AND node_id = ? "
            f"AND hook_point IN ({','.join('?' * len(paths))}) ORDER BY created_at, rowid",
            (work_item_id, node.id, *paths),
        ).fetchall()
    )
    return rows[-1] if rows else None


def _task_of(raw: dict, tasks: Collection[str]) -> str:
    """The measuring task that read a stored finding: the session it came from
    (the first of its `jobs` labels naming one of `tasks`), never its
    `source_plugin`, which a task may set to another's path. Only a blind
    failure, whose labels are its commands, falls back to `source_plugin`:
    Kraft's own value there, the session's hook point."""
    for job in raw.get("jobs") or []:
        if job.get("label") in tasks:
            return job["label"]
    return raw.get("source_plugin", "")


def unmeasured_findings(
    previous: dict | None,
    measured_tasks: Collection[str],
    unmeasured_tasks: Collection[str],
    found: Sequence[_findings.Finding],
) -> list[dict]:
    """The last findings of the tasks a measurement that ended early did not run.

    `previous` is the previous record's payload: its `findings`, then its own
    `unmeasured`, are looked through for what an unmeasured task last reported
    and `found` (this measurement) does not re-report. Copied verbatim, so
    severities and `jobs` are kept, and deduplicated by tag."""
    if previous is None:
        return []
    tasks = {*measured_tasks, *unmeasured_tasks}
    read_now = {f.fingerprint for f in found}
    out: dict[str, dict] = {}
    for raw in (*previous.get("findings", []), *previous.get("unmeasured", [])):
        tag = _findings.from_payload(raw).fingerprint
        if _task_of(raw, tasks) in unmeasured_tasks and tag not in read_now:
            out.setdefault(tag, raw)
    return list(out.values())


def declined_fingerprints(
    db, work_item_id: str, node_id: str, head_sha: str | None, *, every: bool = False
) -> frozenset[str]:
    """The tags of findings the node's fix loop declined to act on at `head_sha`.

    A `judge_verdict` of the node's current run whose verdict is `stop_downgrade`
    on a measurement that ended early (`ended_early`) holds for the commit it
    names: those findings are not collected, fixed or judged again on it, the
    re-measure after `on_failure` included. In a reply round (`every`) every
    `stop_downgrade` verdict on the head counts, ended early or not, on every node
    shape: the round does not pay the judge or a fix again for what it declined.
    Empty without a head."""
    if head_sha is None:
        return frozenset()

    def read(c):
        start = ci_reruns.node_run_start(c, work_item_id, node_id)
        return list(events.read_after(c, start, work_item_id))

    tags: set[str] = set()
    for e in db.read(read):
        p = e["payload"]
        if (
            e["type"] == ChainEvent.JUDGE_VERDICT
            and p.get("node_id") == node_id
            and p.get("verdict") == "stop_downgrade"
            and (every or p.get("ended_early"))
            and p.get("head_sha") == head_sha
        ):
            tags.update(_findings.from_payload(f).fingerprint for f in p.get("findings", []))
    return frozenset(tags)


def last_measurement(
    db, work_item_id: str, node_id: str
) -> tuple[list[_findings.Finding] | None, bool, str | None]:
    """This node's most recent `findings_measured` findings, whether a
    `fix_cycle_started` for the node followed it, and the head it was taken at.

    Three answers to three different questions, which is why they are not
    collapsed. The findings are what the next reviewer is handed
    (Kraft-s7c04.1); `fix_ran` is no-progress escalation's extra condition; the
    head is how `walk._carry_severity` tells a re-rating of an untouched tree
    from a genuine reduction (Kraft-s7c04.3). `None` for the head on any event
    written before that field existed, which floors nothing rather than
    guessing.

    The whole findings, not their fingerprints: the caller derives the tags it
    used to get, and the messages and severities are what `walk._carry_severity`
    floors a repeat's rating against (Kraft-s7c04.3) -- and what
    `prompts.carried_findings_note` hands the next reviewer that declares
    `inputs: [carried_findings]` (Kraft-s7c04.1).
    Returning both would make this the second reader of `findings_measured` in
    this module, which `unresolved_findings_steer`'s docstring forbids for good
    reason -- three readers of one event is three things to keep in step.

    Deliberately **not** bounded at a `work_item_retried`/`gate_*` boundary, the
    way `store.last_rejection` is. A `/retry` does not change the tree, and
    Kraft-m2q exists precisely because the first fix cycle after a steered retry
    lost the REPEAT tag on the very finding that caused the stop -- "the part
    that matters more than the findings themselves". Only the *most recent*
    measurement is ever returned, so nothing older than one round can leak into
    `resolve_identity`'s `known` however long the item's history is.

    Read from the event log rather than carried in a local: crash resume and
    `/resume` re-enter the node through `kraft.executor.walk.run_once` with the
    counter intact, and a loop holding its
    history in the stack frame forgets everything it has seen — on exactly the
    path that motivates escalation.

    REPEAT marking asks only "was this finding in the
    last measurement", so it uses the fingerprints unconditionally. No-progress
    escalation additionally requires the fix flag: spec §4's "no progress" means
    a fix cycle ran and changed nothing — not merely that the same code was
    measured twice in a row. A `POST /retry` on a no-progress stop (or a
    crash/resume between the escalating findings_measured and the fix it never
    got to dispatch) re-enters at round 0 and measures before it fixes; without
    the flag, a deterministic reviewer seeing unchanged code would report the
    same fingerprints and the loop would escalate straight back to needs_human
    without ever giving the steered retry a chance to run.
    """
    event, fix_seen = last_measured(db, work_item_id, node_id)
    if event is None:
        return None, False, None
    return (
        [_findings.from_payload(f) for f in event["payload"].get("findings", [])],
        fix_seen,
        event["payload"].get("head_sha"),
    )


def last_measured(
    db, work_item_id: str, node_id: str, *, before: int | None = None
) -> tuple[dict | None, bool]:
    """The node's newest `findings_measured` event with `seq < before` (any, by
    default), whole, and whether an unrefunded `fix_cycle_started` followed it
    below `before`. `last_measurement` is this, read as findings."""
    evts = db.read(lambda c: events.read_after(c, 0, work_item_id))
    fix_seen = False
    # A cycle that started and was refunded (`fix_cycle_refunded`, Kraft-jdkoq)
    # never repaired anything, so it is not a fix having run.
    refunded: set[int] = set()
    for e in reversed(evts):
        if (before is not None and e["seq"] >= before) or e["payload"].get("node_id") != node_id:
            continue
        if e["type"] == ChainEvent.FIX_CYCLE_REFUNDED:
            refunded.add(e["payload"].get("cycle"))
        elif (
            e["type"] == ChainEvent.FIX_CYCLE_STARTED and e["payload"].get("cycle") not in refunded
        ):
            fix_seen = True
        elif e["type"] == ChainEvent.FINDINGS_MEASURED:
            return e, fix_seen
    return None, False


#: The escalation hook's own `hook_point`. Not a node task and not dispatched
#: from a `tasks` list -- `escalate.dispatch` writes it directly -- so, like
#: the node's judge, its session rows sit in the same `(node, round)` scan that
#: `needs_context_question` reads and must be skipped there. Named rather than
#: spelled out at each site because `reattach` compares against it too.
ESCALATION_HOOK = "escalation"

#: Statuses that mean the judge session actually finished thinking -- the
#: same "was this a real judgement" allowlist gate review applies too.
_JUDGE_TRUSTED_STATUS = ADVANCING
_JUDGE_VERDICTS = frozenset({"continue", "stop_needs_human", "stop_downgrade"})


def _judge_result(status: str, verdict: str | None) -> str:
    """Fail open to "continue" for anything the judge cannot be trusted on --
    an untrusted status, a missing or unknown verdict. The judge is a brake
    bolted onto the existing fix-loop cap, never a second way to get stuck:
    whatever this returns, the cap and the stuck detector in
    `kraft.executor.walk.walk_node` run exactly as they do today.
    """
    if status in _JUDGE_TRUSTED_STATUS and verdict in _JUDGE_VERDICTS:
        return verdict
    return "continue"


def judge_history(
    db,
    work_item_id: str,
    node_id: str,
    loop_severities: frozenset[str],
    evts: list | None = None,
    fix_paths: Sequence[str] = (),
) -> list[dict]:
    """Every round measured so far for this node, oldest first: the judge's
    cross-round view (spec's "cheap pointers, not full transcripts" input) --
    each round's eligible findings, with the fingerprint stable across
    rounds already computed, and that round's fix session's own result-file
    path.

    Reconstructed from the event log and `worker_sessions` rather than
    carried in a local across calls, the same resume-safety reasoning
    `last_measurement` gives for reading its own history back from events
    instead of a stack frame.
    """
    # Kept in event order in a list, never keyed by the event's own `cycle`:
    # `walk_node` seeds `round` from the loop counter on every re-entry
    # (wait scheduler, crash resume, /retry), and that counter persists across
    # the re-entries that are not resumes -- so a new entry's first measurement
    # lands on a cycle number the previous entry already measured at, and a
    # /retry that cleared the counter lands back on 0 where the first entry
    # was. A dict keyed on that number silently dropped the older one and then
    # `sorted()` re-labelled the *newest* measurement as the oldest -- handing
    # the judge a truncated trend pointing the wrong way, on
    # mr_checks/on.ci.poll every time. Seeding narrowed the collision; it did
    # not remove it, so this stays a list.
    # An `on_failure` repair's re-measure (_REPAIR_ROUND, -1) is an ordinary
    # round with no fix of its own: on a fresh entry it is the loop's baseline,
    # the only record before cycle 1 (Kraft-d8gne). No fix session carries -1,
    # so it pairs with none and no streak or regression is read across it.
    #: `evts`, when given, is a timeline the caller already fetched -- the same
    #: shape `escalate._reason` accepts. Read fresh when nothing is handed in,
    #: which is every existing caller including the judge's own.
    measured: list[tuple[int, list[_findings.Finding], list[_findings.Finding], bool]] = []
    for e in evts if evts is not None else db.read(lambda c: events.read_after(c, 0, work_item_id)):
        if e["type"] == ChainEvent.FINDINGS_MEASURED and e["payload"].get("node_id") == node_id:
            measured.append(
                (
                    e["payload"]["cycle"],
                    [
                        _findings.from_payload(f)
                        for f in e["payload"].get("findings", [])
                        if f.get("severity") in loop_severities
                    ],
                    # What an early end did not re-read that round (`unmeasured_findings`).
                    [
                        _findings.from_payload(f)
                        for f in e["payload"].get("unmeasured", [])
                        if f.get("severity") in loop_severities
                    ],
                    # A reply round's record (`reply_round`): no fix ran before it.
                    bool(e["payload"].get("reply_round")),
                )
            )
    #: `fix_paths` is the node's own fix-loop task paths (`fix_task_paths`).
    #: A caller that only wants the per-round findings -- `/retry`'s seeded
    #: steer, which has a node id and no resolved node -- passes none and gets
    #: no fix pointers rather than a second chain read it has no use for.
    fix_rows = (
        db.read(
            lambda c: c.execute(
                "SELECT round, result_path FROM worker_sessions WHERE work_item_id = ? "
                f"AND node_id = ? AND hook_point IN ({','.join('?' * len(fix_paths))}) "
                "ORDER BY round, rowid",
                (work_item_id, node_id, *fix_paths),
            ).fetchall()
        )
        if fix_paths
        else []
    )
    # Fix rounds come from `bump_counter`, which does not reset across
    # re-entries, so unlike the measurements these are collision-free.
    fix_by_round = {r["round"]: r["result_path"] for r in fix_rows}
    return [
        {
            "round": i,
            "findings": found,
            "unmeasured": unread,
            # No fix ran before a reply round's record: it pairs with none, so no
            # stall or regression is read across it.
            "fix_result_path": None if reply else fix_by_round.get(cycle),
        }
        for i, (cycle, found, unread, reply) in enumerate(measured)
    ]


def stuck_fingerprint(history: list[dict], min_repeats: int) -> str | None:
    """The first fingerprint (of the latest round's) that has survived
    `min_repeats` consecutive fix attempts unchanged, or None.

    Generalizes `walk.walk_node`'s whole-set stuck check (`prints ==
    previous_prints`) to a single recurring fingerprint: a blind-failure
    fingerprint (Kraft-0i6z4) can persist for many rounds while a
    co-occurring review finding keeps changing shape, so the set as a whole
    never repeats -- but this one thing never moved. A round only extends a
    streak from the one before it if its OWN `fix_result_path` is set --
    that is the fix which ran and produced this measurement (see
    `judge_history`'s round/cycle alignment); two measurements taken back to
    back with no fix in between (crash/resume) never had a chance to change
    and must not count as "no progress".
    """
    streaks: dict[str, int] = {}
    prints: set[str] = set()
    for round_ in history:
        prints = {f.fingerprint for f in round_["findings"]}
        fix_ran = round_["fix_result_path"] is not None
        # A finding nobody re-read this round (an early end skipped its task) holds
        # its streak: it neither extends nor resets it.
        held = {f.fingerprint for f in round_.get("unmeasured", [])} - prints
        kept = {fp: streaks[fp] for fp in held if fp in streaks}
        streaks = {fp: streaks.get(fp, 0) + 1 if fix_ran and fp in streaks else 1 for fp in prints}
        streaks.update(kept)
    # Only what the latest round actually read: an unread finding is never stuck.
    return next((fp for fp, n in streaks.items() if n >= min_repeats and fp in prints), None)


def deferred_findings(db, work_item_id: str, loop_severities: frozenset[str]) -> list[dict]:
    """Every finding this item measured that never entered the fix loop, as raw
    payload dicts, deduped by fingerprint and oldest-first.

    Two readers, one computation: the human at the gate
    (`api.routes.board._deferred_findings`) and the review brief written for
    them (`prompts.deferred_findings_note`, Kraft-s7c04.4). A brief that listed
    a different set from the card above it would be worse than one that listed
    nothing.

    Payload dicts rather than `Finding`s, because the board serialises these
    straight to JSON and has since they existed.
    """
    seen: dict[str, dict] = {}
    for e in db.read(lambda c: events.read_after(c, 0, work_item_id)):
        if e["type"] != ChainEvent.FINDINGS_MEASURED:
            continue
        for raw in e["payload"].get("findings", []):
            if raw.get("severity") in loop_severities:
                continue
            seen.setdefault(_findings.from_payload(raw).fingerprint, raw)
    return list(seen.values())


def regressed_fingerprints(history: list[dict]) -> list[str]:
    """Tags in the latest round that an earlier round had and a round between
    them did not -- a fix in this loop undoing a fix from earlier in the same
    loop (Kraft-s7c04.7).

    Distinct from `stuck_fingerprint`, which finds what was never fixed. This
    finds what was fixed and then broken again, and the two need opposite
    instructions: stop repeating an approach, versus stop alternating between
    two and root-cause the conflict.

    Every round in the gap must carry a `fix_result_path` -- the same guard
    `stuck_fingerprint` applies, for the same reason. A finding that vanished
    because a round crashed or a resume re-measured never had a chance to be
    fixed, so its reappearance reverts nothing, and telling a fixer otherwise
    would steer it away from the correct fix on a loop that is converging.

    Only a fingerprint comparison, so none of this was visible before
    Kraft-s7c04.2 made a reworded repeat carry the same tag: seven reports of
    one oscillating defect read as seven unrelated findings.
    """
    if len(history) < 3:
        return []
    # A round holds a tag it read or carried unread: a gap where nobody re-read it
    # is not a fix.
    per_round = [
        {f.fingerprint for f in (*r["findings"], *r.get("unmeasured", []))} for r in history
    ]
    out = []
    for fp in sorted({f.fingerprint for f in history[-1]["findings"]}):
        seen = [i for i, prints in enumerate(per_round) if fp in prints]
        if len(seen) < 2 or seen[-1] - seen[0] == len(seen) - 1:
            continue  # never absent in between: persistent, not regressed
        gap = [i for i in range(seen[0] + 1, seen[-1]) if fp not in per_round[i]]
        if all(history[i]["fix_result_path"] is not None for i in gap):
            out.append(fp)
    return out


def unresolved_findings_steer(
    db, work_item_id: str, node_id: str, policy: _policy.Policy | None
) -> str | None:
    """A retry's steer when the caller gave none and there is no rejection to
    fall back on (Kraft-7sec, second half): the node's most recent
    measurement, formatted the same way a fix cycle already receives it.

    `judge_history`'s last entry already is the unresolved set -- reused
    rather than a third reader of `findings_measured` (spec section 2
    forbids one, and `last_measurement` is already the second): a measurement
    re-reports what is still there every round, so the most recent one needs
    no `findings_resolved` counterpart to subtract, and a finding fixed in an
    earlier cycle is already absent from it.

    None when there is nothing to seed -- no measurement recorded yet for
    this node, or the last one had no eligible finding at all (a blind task
    failure with nothing structured to report) -- so the caller's own
    `last_rejection` fallback still applies.
    """
    severities = policy.loop_severities if policy else _policy.DEFAULT_LOOP_SEVERITIES
    history = judge_history(db, work_item_id, node_id, severities)
    if not history:
        return None
    found = history[-1]["findings"]
    if not found:
        return None
    return prompts.seeded_findings_note(found)


def node_reruns(db, work_item_id: str, node: ResolvedNode) -> list[dict]:
    """The CI re-runs repairs asked for during `node`'s current run."""
    return db.read(
        lambda c: ci_reruns.reruns(
            c, work_item_id, node.id, after_seq=ci_reruns.node_run_start(c, work_item_id, node.id)
        )
    )


async def judge_verdict(
    db,
    run_dirs,
    work_item_id: str,
    node: ResolvedNode,
    row,
    worktree,
    *,
    round: int,
    key: str,
    cap: _policy.Cap,
    policy: _policy.Policy,
    launch: LaunchContext | None,
    budget: _policy.Budget,
    doubts: list[str] | None = None,
) -> tuple[str, str]:
    """Ask the fix loop's judge whether the cycle about to be dispatched is
    still worth it (2026-09-12-verify-fix-loop-judge-design). Returns
    `(verdict, reasoning)`; `verdict` is `"paused"` (propagate, no event) or
    one of `"continue"`/`"stop_needs_human"`/`"stop_downgrade"`, never
    anything else -- `_judge_result` is the only place that decides which.

    A fix loop with no judge at all (`fix-loop-judge-is-optional`) fails open
    the same as any other untrusted outcome, rather than dispatching a task
    that does not exist.

    `cap` is the caller's already-resolved cap, not re-resolved here: the judge
    is shown the same budget the loop will actually enforce, and one resolution
    per cycle cannot disagree with itself.

    `doubts` is what a node-level repair said when it finished
    `done_with_concerns` and handed the failure to this loop (Kraft-yi005).
    """
    judge = node.judge
    if judge is None:
        return "continue", ""
    counter = db.read(lambda c: store.read_counter(c, work_item_id, key))
    attempts_used = counter["count"] if counter else 0
    started_at = counter["started_at"] if counter else _now()
    elapsed = (datetime.fromisoformat(_now()) - datetime.fromisoformat(started_at)).total_seconds()
    history = judge_history(
        db, work_item_id, node.id, policy.loop_severities, fix_paths=fix_task_paths(node)
    )
    instruction = prompts.JUDGE_PROMPT.format(
        node_id=node.id,
        history=prompts.format_judge_history(history),
        attempts_used=attempts_used,
        cap_attempts=cap.attempts,
        elapsed_s=int(elapsed),
        cap_wall_clock_s=cap.wall_clock_s,
    ) + prompts.repair_doubts_judge_note(doubts or [])
    instruction += prompts.ci_rerun_judge_note(node_reruns(db, work_item_id, node))
    status = await dispatch_node(
        db,
        run_dirs,
        judge,
        node,
        row,
        worktree,
        instruction_override=instruction,
        round=round,
        launch=launch,
        budget=budget,
    )
    if status == "paused":
        return "paused", ""
    session = None
    for s in db.read(lambda c: store.sessions_for_round(c, work_item_id, node.id, round)):
        if s["hook_point"] == judge.path:
            session = s  # ordered by created_at -- last one wins
    if session is None:
        return "continue", ""
    result_path = Path(session["result_path"])
    verdict = _judge_result(status, _subprocess.read_verdict(result_path))
    reasoning = _subprocess.read_concerns(result_path) or ""
    return verdict, reasoning
