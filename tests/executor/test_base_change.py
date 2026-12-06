"""`on_base_changed`: a node whose work moves the worktree base restarts the
chain at its declared `restart_from`, spending no recovery and no fix-loop
attempt; and a rebase conflict is resolved only by the node's explicit
`on_conflict` handler, whose successful rebase restarts the same span."""

import shlex
import subprocess

import pytest
from support.harness import IN_PLACE, commit_all, git, v1_node, write
from support.item_walk import NO_SETUP, approve, walk_once
from support.workspace import only_the_root_has_an_identity
from templates.test_workspace_publication import _PUBLISH, _publishable
from templates.test_workspace_publication import _walk as _publish_walk

from kraft import events, executor, inplace, store
from kraft import policy as _policy
from kraft.adapters import forge
from kraft.executor import dispatch, gates
from kraft.executor.context import BASE_MOVED


def _sub(task_id):
    return {"id": task_id, "kind": "subprocess", "command": shlex.join(["true"])}


def _sync():
    return {"id": "sync", "kind": "forge", "target": "mr.sync"}


def _chain(**rebase_fields):
    """verify (with a fix loop) -> rebase (sync, then open) -> publish."""
    steps = [{"id": "sync", "tasks": [_sync()]}, {"id": "open", "tasks": [_sub("open")]}]
    return [
        v1_node("verify", tasks=[_sub("check")], fix_loop={"tasks": [_sub("fix")]}),
        v1_node("rebase", steps=steps, **rebase_fields),
        v1_node("publish", tasks=[_sub("publish")]),
    ]


RESTART = {"on_base_changed": {"restart_from": "verify"}}


def _moves_base(it, times=1):
    """A `sync` effect that moves `base_ref` on its first `times` runs."""
    moved = [0]

    async def effect(_row):
        if moved[0] < times:
            moved[0] += 1
            base = f"{moved[0]:040d}"
            await it.database.write(lambda c: store.set_base_ref(c, it.id, base))

    return effect


def _starts(it):
    return [e["payload"]["node_id"] for e in it.events("node_started")]


async def test_a_moved_base_restarts_the_declared_span_and_spends_no_attempt(item_on, script):
    """`base-change-restarts-a-declared-chain-span` and
    `base-change-is-not-an-execution-failure`: the span reruns with a fresh
    fix-loop budget, and the base change itself opens no recovery and no fix
    cycle."""
    it = await item_on(_chain(**RESTART, fix_loop={"tasks": [_sub("rebase_fix")]}))
    script.effects = {"sync": _moves_base(it)}
    stale = _policy.Cap(attempts=3, wall_clock_s=3600)
    for key in ("verify.fix_loop", "rebase.fix_loop"):
        await it.database.write(lambda c, key=key: store.bump_counter(c, it.id, key, stale))

    assert await walk_once(it) == "completed"
    assert _starts(it) == ["verify", "rebase", "verify", "rebase", "publish"]
    assert script.calls == ["check", "sync", "open", "check", "sync", "open", "publish"]
    [restart] = it.events("base_change_restart")
    assert restart["payload"] == {
        "node_id": "rebase",
        "restart_from": "verify",
        "nodes": ["verify", "rebase"],
        "restart": 1,
    }
    # The whole span gets a fresh budget, not only its first node.
    for key in ("verify.fix_loop", "rebase.fix_loop"):
        assert it.database.read(lambda c, key=key: store.read_counter(c, it.id, key)) is None
    assert not it.events("fix_cycle_started")
    assert not it.events("node_recovery_started")
    # The restarted span is told what moved. Nothing here is an agent to take
    # it, so it is reported undelivered -- which is where its text is readable.
    assert script.steers["check"][1].source == "seeded"
    [undelivered] = it.events("steer_undelivered")
    # Named by its base branch, never the item's own (R11E-07).
    assert "rebased onto a newer main before opening its MR" in undelivered["payload"]["steer"]


async def test_a_restart_cut_short_writes_none_of_itself(item_on, script, monkeypatch):
    """A crash partway through a restart leaves the item as the move found it: on the node,
    its wait still open, its counters and the restart's own counter untouched. Never with the
    wait closed and the cursor not yet moved, where the next entry would lose the move."""
    it = await item_on(_chain(**RESTART, fix_loop={"tasks": [_sub("rebase_fix")]}))
    script.effects = {"sync": _moves_base(it)}
    await it.session("parked", "rebase.sync.sync", "waiting")
    stale = _policy.Cap(attempts=3, wall_clock_s=3600)
    await it.database.write(lambda c: store.bump_counter(c, it.id, "verify.fix_loop", stale))

    class Crash(BaseException):
        pass

    def crashes(*_args):
        raise Crash

    monkeypatch.setattr(store, "stand_at", crashes)

    with pytest.raises(Crash):
        await walk_once(it)
    assert it.row()["current_node_id"] == "rebase"
    assert [s["status"] for s in it.sessions() if s["id"] == "parked"] == ["waiting"]
    counters = [
        it.database.read(lambda c, key=key: store.read_counter(c, it.id, key))
        for key in ("verify.fix_loop", "rebase.on_base_changed")
    ]
    assert [c is None for c in counters] == [False, True]
    assert not it.events("base_change_restart")


@pytest.mark.parametrize("fix_loop", [False, True], ids=["loopless", "fix-loop"])
async def test_a_base_moved_stop_skips_the_nodes_later_steps_until_the_restart(
    item_on, script, fix_loop
):
    loop = {"fix_loop": {"tasks": [_sub("rebase_fix")]}} if fix_loop else {}
    it = await item_on(_chain(**RESTART, **loop))
    script.plan = {"sync": [BASE_MOVED, "done"]}
    script.effects = {"sync": _moves_base(it)}

    assert await walk_once(it) == "completed"
    assert script.calls == ["check", "sync", "check", "sync", "open", "publish"]
    assert not it.events("fix_cycle_started")
    # Restarted, not completed: `rebase` only completes on the pass that ran
    # its later step.
    order = [
        (e["type"], e["payload"]["node_id"])
        for e in it.events()
        if e["type"] in ("node_started", "node_completed")
    ]
    assert order.index(("node_completed", "rebase")) > order.index(("node_started", "verify"), 1)


async def test_no_movement_and_no_declaration_mean_no_restart(item_on, script):
    """Nothing moved: nothing restarts. Moved on a node that declares no
    `on_base_changed`: the walk goes on exactly as before."""
    it = await item_on(_chain(**RESTART))
    assert await walk_once(it) == "completed"
    assert _starts(it) == ["verify", "rebase", "publish"]

    undeclared = await item_on(_chain(), wid="w2")
    script.effects = {"sync": _moves_base(undeclared)}
    assert await walk_once(undeclared) == "completed"
    assert _starts(undeclared) == ["verify", "rebase", "publish"]
    assert not undeclared.events("base_change_restart")


@pytest.mark.parametrize("step_mate", [True, False], ids=["step-mate-parks", "alone"])
async def test_a_members_move_restarts_the_span_once(
    database, run_dirs, tmp_path, monkeypatch, step_mate
):
    """A workspace member's conflict rebase, by a CI wait sharing its step with a wait still
    pending: the step parks, and the move, which never reaches `base_ref`, still restarts the
    node's declared span once the node completes. Alone, the wait reports the move and restarts
    the span at once, and the hold it also leaves restarts nothing more. The forge adapter runs
    for real."""
    approval = {"id": "approval", "kind": "forge", "target": "mr.external_approval"}
    feedback = {
        "id": "feedback",
        "kind": "exec",
        "tasks": [
            {"id": "ci", "kind": "forge", "target": "mr.ci"},
            *([approval] if step_mate else []),
        ],
        **RESTART,
    }
    nodes = [v1_node("verify", tasks=[_sub("check")]), _PUBLISH[0], feedback]
    row, worktree, _ = await _publishable(
        database, run_dirs, tmp_path, pointer="ignore", nodes=nodes
    )
    write(tmp_path / "pkg", "moved.txt", "landed meanwhile\n")
    commit_all(tmp_path / "pkg", "the member's main moves")
    moved = git(tmp_path / "pkg", "rev-parse", "main")
    member = worktree / "repos" / "pkg"
    only_the_root_has_an_identity(monkeypatch, tmp_path, row)
    conflicted = forge.FakeForge(
        ci_shas=[git(member, "rev-parse", "HEAD")],
        mergeable=False,
        merge_detail="conflict",
        approval_states=["pending"],
    )

    assert await _publish_walk(database, run_dirs, row, conflicted, monkeypatch) == "waiting"
    assert git(member, "merge-base", "--is-ancestor", moved, "HEAD") == ""
    assert await _publish_walk(database, run_dirs, row, forge.FakeForge(), monkeypatch) == (
        "completed"
    )
    seen = database.read(lambda c: events.read_after(c, 0, row["id"]))
    restarts = [e["payload"]["restart_from"] for e in seen if e["type"] == "base_change_restart"]
    assert restarts == ["verify"]
    assert [e["payload"]["node_id"] for e in seen if e["type"] == "node_started"].count(
        "verify"
    ) == 2


@pytest.mark.parametrize("fix_loop", [False, True], ids=["loopless", "fix-loop"])
async def test_a_base_moved_stop_on_an_undeclared_node_completes_it_and_spends_nothing(
    item_on, script, fix_loop
):
    """Only a node declaring `on_base_changed` restarts; any other completes
    where it stopped, as a clean pass -- never a failure for a fix cycle."""
    loop = {"fix_loop": {"tasks": [_sub("rebase_fix")]}} if fix_loop else {}
    it = await item_on(_chain(**loop))
    script.plan = {"sync": [BASE_MOVED]}

    assert await walk_once(it) == "completed"
    assert script.calls == ["check", "sync", "publish"]
    assert not it.events("fix_cycle_started")
    assert it.database.read(lambda c: store.read_counter(c, it.id, "rebase.fix_loop")) is None


@pytest.mark.parametrize(
    "policy",
    [
        _policy.Policy(
            loops={"rebase.on_base_changed": _policy.Cap(1, 3600)}, default=_policy.Cap(3, 3600)
        ),
        # Unlike `on_merge_rejected`'s own cap, an unset key still resolves
        # through the policy's default (`walk._restart_span`'s callers).
        _policy.Policy(loops={}, default=_policy.Cap(1, 3600)),
    ],
    ids=["its-own-key", "the-policy-default"],
)
async def test_restarts_are_bounded_by_the_nodes_own_counter(item_on, script, policy):
    it = await item_on(_chain(**RESTART))
    script.effects = {"sync": _moves_base(it, times=5)}

    assert await walk_once(it, policy) == "needs_human"
    assert len(it.events("base_change_restart")) == 1
    assert not it.events("merge_rejection_restart")
    reason = it.events("work_item_needs_human")[-1]["payload"]["reason"]
    assert reason == "rebase.on_base_changed exhausted after 1 restart(s) from 'verify'"
    assert it.row()["stop_kind"] == "cap"


async def test_a_conflict_without_an_explicit_handler_is_an_ordinary_failure(item_on, script):
    """`rebase-conflict-requires-explicit-handler`."""
    it = await item_on(_chain(**RESTART))
    script.plan = {"sync": ["conflict"]}

    assert await walk_once(it) == "needs_human"
    reason = it.events("work_item_needs_human")[-1]["payload"]["reason"]
    assert reason.startswith("task failed in node rebase: sync [forge]")
    assert not it.events("node_recovery_started")
    assert it.row()["stop_kind"] == "failed"


def _with_handler():
    return {
        "on_base_changed": {
            "restart_from": "verify",
            "on_conflict": {"tasks": [_sub("resolve")]},
        }
    }


async def _upstream_moves(it) -> str:
    """A commit lands on the repo the worktree was cut from; its sha."""
    (it.repo / "upstream.txt").write_text("landed upstream\n")
    return commit_all(it.repo, "landed upstream")


#: How the resolver is told to re-run the rebase: in a person's checkout,
#: with `--autostash` over their edits, and to leave them alone where git
#: invites it to touch them (Kraft-xn3zb.27).
_RERUN = {
    "worktree": ("the worktree is clean", "Re-run the rebase (`git rebase {sha}`)"),
    "in-place": (
        "This is a person's own checkout",
        "`git -c rebase.updateRefs=false rebase --autostash {sha}`",
        # After a finished rebase or an abort alike: never "the rebase is done".
        "When the rebase ends and git says applying the autostash resulted in conflicts, "
        "the conflict markers in those files are the person's to resolve: "
        "leave those files and the stash alone",
        "an untracked file of theirs would be overwritten, do not move or remove it",
    ),
}


@pytest.mark.parametrize("where", list(_RERUN))
async def test_a_conflict_handler_that_rebases_restarts_the_declared_span(item_on, script, where):
    """`resolved-conflict-restarts-from-base-change-target`. In place the
    walk takes the checkout before the handler, which rebases the item's
    branch there: only its note differs."""
    in_place = where == "in-place"
    it = await item_on(_chain(**_with_handler()), target=IN_PLACE if in_place else None)
    folder = it.repo if in_place else it.worktree
    script.plan = {"sync": ["conflict", "done"]}
    upstream = {}

    async def land_upstream(_row):
        if not upstream:
            upstream["sha"] = await _upstream_moves(it)

    async def rebase(_row):
        git(folder, "rebase", upstream["sha"])

    script.effects = {"check": land_upstream, "resolve": rebase}

    assert await walk_once(it) == "completed"
    assert _starts(it) == ["verify", "rebase", "verify", "rebase", "publish"]
    assert it.row()["base_ref"] == upstream["sha"]
    [conflict] = it.events("node_recovery_started")
    assert conflict["payload"]["scope"] == "conflict"
    assert conflict["payload"]["tasks"] == ["rebase.on_base_changed.on_conflict.main.resolve"]
    note = script.steers["resolve"][0].take()
    assert "A rebase conflict stopped this work item" in note
    words = [p.format(sha=upstream["sha"]) for p in _RERUN[where]]
    other = [p.format(sha=upstream["sha"]) for p in _RERUN["worktree" if in_place else "in-place"]]
    assert [p for p in words if p not in note] == []
    assert [p for p in other if p in note] == []


@pytest.mark.parametrize(
    ("on_the_branch", "paused"),
    [(False, False), (True, False), (False, True)],
    ids=["ignored-here", "ignored-only-on-the-items-branch", "paused-before-the-take"],
)
async def test_an_in_place_resolver_is_not_sent_to_overwrite_an_ignored_file(
    item_on, script, monkeypatch, on_the_branch, paused
):
    """The resolver's own rebase in the person's checkout would replace a file
    ignored there but tracked on the newer base, as Kraft's rebase never does:
    the item stops as `checkout` before the handler runs, the file untouched.
    Ignored by the item's branch's own rules, read after the take, though the
    person's branch does not ignore it. A pause that lands before the take
    ends the walk paused: no stop over a paused item."""
    it = await item_on(_chain(**_with_handler()), target=IN_PLACE)
    await inplace.prepare(it.database, it.run_dirs, it.row(), base="main")
    git(it.repo, "checkout", "-q", store.branch_for(it.row()))  # where the take leaves it
    if on_the_branch:
        write(it.repo, ".gitignore", "local.cfg\n")
        commit_all(it.repo, "the item ignores local.cfg")
    upstream = it.run_dirs.base / "upstream"
    git(it.repo, "worktree", "add", "-q", str(upstream), "main")
    write(upstream, "local.cfg", "upstream's\n")
    git(upstream, "add", "-f", "local.cfg")
    git(upstream, "commit", "-q", "-m", "main tracks local.cfg")
    git(it.repo, "worktree", "remove", str(upstream))
    if on_the_branch:  # the person on a branch of theirs, which does not ignore it
        git(it.repo, "checkout", "-q", "-b", "theirs", it.row()["base_ref"])
    else:
        (it.repo / ".git/info/exclude").write_text("local.cfg\n")
    write(it.repo, "local.cfg", "the person's\n")
    script.plan = {"sync": ["conflict"]}
    if paused:
        take = inplace.take

        async def paused_first(db, *args, **kwargs):
            await db.write(
                lambda c: store.pause_for_broken_base(
                    c, it.id, [], broken_by="x", follow_up_bead=None
                )
            )
            return await take(db, *args, **kwargs)

        monkeypatch.setattr(inplace, "take", paused_first)
        assert await walk_once(it) == "paused"
        assert (it.row()["status"], it.row()["stop_kind"]) == ("paused", None)
        assert not it.events("work_item_needs_human")
        assert (it.repo / "local.cfg").read_text() == "the person's\n"
        return

    assert await walk_once(it) == "needs_human"

    assert it.row()["stop_kind"] == "checkout"
    reason = it.events("work_item_needs_human")[-1]["payload"]["reason"]
    assert "would overwrite local.cfg, ignored here but tracked on main" in reason
    assert not it.events("node_recovery_started"), "the handler was dispatched"
    assert (it.repo / "local.cfg").read_text() == "the person's\n"


async def test_a_conflict_handler_s_concerns_do_not_stop_its_resolved_rebase(item_on, script):
    """A repair that doubts itself stops (Kraft-s7c04.56); a conflict handler
    is not a repair there: `done_with_concerns` is its "resolved, but upstream
    touches this item" (`prompts`), and the span's reopened gates carry it."""
    it = await item_on(_chain(**_with_handler()))
    script.plan = {"sync": ["conflict", "done"], "resolve": ["done_with_concerns"]}
    upstream = {}

    async def land_upstream(_row):
        if not upstream:
            upstream["sha"] = await _upstream_moves(it)

    async def rebase(_row):
        git(it.worktree, "rebase", upstream["sha"])
        await it.session(
            "s-resolve", "rebase.on_base_changed.on_conflict.main.resolve", "done_with_concerns"
        )

    script.effects = {"check": land_upstream, "resolve": rebase}

    assert await walk_once(it) == "completed"
    assert it.row()["base_ref"] == upstream["sha"]


@pytest.mark.parametrize(
    ("ending", "reason", "kind", "facts"),
    [
        (
            "done",
            "the conflict handler in node rebase finished without rebasing onto",
            "conflict",
            {"resolved": ["file_a.txt"], "unresolved": ["file_b.txt"]},
        ),
        (
            "failed",
            "the conflict handler in node rebase could not resolve it: ",
            "conflict",
            {"resolved": ["file_a.txt"], "unresolved": ["file_b.txt"]},
        ),
        ("needs_context", "needs_context: ", "question", None),
    ],
    ids=["did-not-rebase", "failed", "asked"],
)
async def test_a_conflict_handler_that_did_not_resolve_it_stops_for_a_human(
    item_on, script, ending, reason, kind, facts
):
    """A handler reporting success is believed only once the worktree sits on
    the upstream tip; one that failed stops naming the conflict, and one that
    asked stops with its question.

    B7: a real conflict in two files, where the handler clears one of them
    (`git add`) before answering -- the stop's `facts` tell the file it
    resolved from the one still conflicted. The `question` branch gets no
    `facts` (B7's rule): it is not naming conflicted files, it is asking."""
    it = await item_on(_chain(**_with_handler()))
    await _prepared(it)
    _unmerge(it.worktree, "file_a.txt", "ours a", "theirs a")
    _unmerge(it.worktree, "file_b.txt", "ours b", "theirs b")
    script.plan = {"sync": ["conflict"], "resolve": [ending]}
    landed = []

    async def land_upstream(_row):
        if not landed:
            landed.append(await _upstream_moves(it))

    async def record(_row):
        git(it.worktree, "add", "file_a.txt")
        await it.session("s-resolve", "rebase.on_base_changed.on_conflict.main.resolve", ending)

    script.effects = {"check": land_upstream, "resolve": record}

    assert await walk_once(it) == "needs_human"
    payload = it.events("work_item_needs_human")[-1]["payload"]
    assert payload["reason"].startswith(reason)
    assert not it.events("base_change_restart")
    assert it.row()["stop_kind"] == kind
    if facts is None:
        assert "facts" not in payload
    else:
        assert payload["facts"] == facts


def _unmerge(repo, path, ours, theirs):
    """Stage `path` as a real git conflict (unmerged stages 2/3), the way an
    aborted merge or rebase leaves it -- no actual merge needed."""
    (repo / path).write_text(ours)

    def _blob(content):
        return subprocess.run(
            ["git", "hash-object", "-w", "--stdin"],
            cwd=repo,
            input=content,
            capture_output=True,
            text=True,
        ).stdout.strip()

    index_info = f"100644 {_blob(ours)} 2\t{path}\n100644 {_blob(theirs)} 3\t{path}\n"
    subprocess.run(
        ["git", "update-index", "--index-info"], cwd=repo, input=index_info, text=True, check=True
    )


async def test_a_conflict_with_its_base_branch_gone_is_a_stop_naming_it(
    item_on, script, monkeypatch
):
    """Kraft-wz6vz: no base to resolve onto is a person's call, named."""
    from kraft import builtins as _builtins

    it = await item_on(_chain(**_with_handler()))
    script.plan = {"sync": ["conflict"]}

    async def gone(_repo, branch):
        raise _builtins.BaseBranchMissing(f"base branch {branch!r} is gone")

    monkeypatch.setattr(_builtins, "upstream_head", gone)
    monkeypatch.setattr(_builtins, "ensure_worktree", _existing_worktree(it))

    assert await walk_once(it) == "needs_human"
    reason = it.events("work_item_needs_human")[-1]["payload"]["reason"]
    assert "cannot be resolved" in reason and "base branch" in reason
    assert not it.events("node_recovery_started"), "no handler ran against a missing base"
    assert it.row()["stop_kind"] == "config"


async def test_a_conflict_handler_is_judged_against_the_items_base_branch(
    item_on, script, monkeypatch
):
    """Kraft-v9gbi: a handler's rebase is believed only once the worktree sits
    on the tip of the item's own base branch, not the default's."""
    from kraft import builtins as _builtins
    from kraft.templates.environment import WorkItemTarget

    target = WorkItemTarget.for_repository("target", base_branch="release")
    it = await item_on(_chain(**_with_handler()), target=target)
    script.plan = {"sync": ["conflict"], "resolve": ["done"]}
    asked = []

    async def upstream_head(_repo, branch):
        asked.append(branch)

    async def record(_row):
        await it.session("s-resolve", "rebase.on_base_changed.on_conflict.main.resolve", "done")

    monkeypatch.setattr(_builtins, "upstream_head", upstream_head)
    script.effects = {"resolve": record}

    assert await walk_once(it) == "needs_human"
    assert asked == ["release", "release"], "the fork point, then the handler's check"


def _existing_worktree(it):
    """`ensure_worktree` that hands back the item's worktree, so a test can
    fake `upstream_head` for the conflict path alone."""

    async def ensure(*_a, **_kw):
        it.worktree.mkdir(parents=True, exist_ok=True)
        return it.worktree

    return ensure


def _gated(*gates, **rebase_fields):
    """`_chain` with approvable gates (`review`, unless named) between `verify`
    and `rebase`, inside the span a restart from `verify` reruns."""
    verify, rebase, publish = _chain(**rebase_fields)
    return [verify, *(v1_node(g, "gate") for g in gates or ("review",)), rebase, publish]


@pytest.mark.parametrize(
    ("refused_rewind", "final"),
    [(False, False), (True, False), (False, True)],
    ids=["approved", "a-refused-rewind", "but-the-final-gate"],
)
async def test_a_clean_restart_passes_every_approved_gate_in_its_span(
    item_on, script, refused_rewind, final
):
    """Ruling 162 with two approved gates in the span: a clean moved base
    reopens neither, and the restarted walk passes over both -- the older
    `review` too, though `signoff`'s approval is the newer gate event. A
    person's changes asked before them, whose action was refused (cancelled),
    sent nothing back and takes neither approval. A `chain_finalized`
    `signoff` reopens all the same: `verify`'s fix loop can commit in the
    span, and its approval would let that reach the merge unseen. The shipped
    chain's one gate:
    test_default_chain.py::test_a_rebase_in_post_draft_feedback_retests_and_rereviews_the_rebased_head."""
    verify, review, signoff, rebase, publish = _gated("review", "signoff", **RESTART)
    signoff = {**signoff, "chain_finalized": final}
    it = await item_on([verify, review, signoff, rebase, publish], "rebase")
    for gate in ("review", "signoff"):
        await approve(it, gate)
    if refused_rewind:
        await it.database.write(
            lambda c: store.request_rewind(c, it.id, review_id="r1", target="verify", note="x")
        )
        await it.database.write(lambda c: store.cancel_rewind(c, it.id, "r1"))
    script.effects = {"sync": _moves_base(it)}

    assert await _walk_from(it, "rebase") == ("awaiting_gate" if final else "completed")
    assert len(it.events("base_change_restart")) == 1
    if final:
        assert script.calls == ["sync", "open", "check"]
        assert [e["payload"] for e in it.events("gate_reopened")] == [
            {"gate": "signoff", "reason": "base_changed"}
        ]
        assert gates.pending_gate(it.database, it.id) == "signoff"
        return
    assert script.calls == ["sync", "open", "check", "sync", "open", "publish"]
    assert [e["payload"]["gate"] for e in it.events("gate_requested")] == ["review", "signoff"]
    assert it.events("gate_reopened") == []


async def test_a_resolved_conflict_reopens_the_approved_gates_in_its_span(item_on, script):
    """Ruling 162: the `on_conflict` handler changed code no gate saw, so the
    restart reopens the approved `review` and the walk stops there again. A
    clean moved base keeps the approval
    (test_default_chain.py::test_a_rebase_in_post_draft_feedback_retests_and_rereviews_the_rebased_head)."""
    it = await item_on(_gated(**_with_handler()), "rebase")
    await approve(it, "review")
    script.plan = {"sync": ["conflict", "done"]}
    upstream = {}

    async def land_upstream(_row):
        if not upstream:
            upstream["sha"] = await _upstream_moves(it)

    async def rebase(_row):
        git(it.worktree, "rebase", upstream["sha"])

    script.effects = {"sync": land_upstream, "resolve": rebase}

    assert await _walk_from(it, "rebase") == "awaiting_gate"
    assert [e["payload"] for e in it.events("gate_reopened")] == [
        {"gate": "review", "reason": "conflict_resolved"}
    ]
    assert it.row()["current_node_id"] == "review"


@pytest.mark.parametrize("door", ["retry", "resume"])
async def test_a_conflict_at_the_door_goes_to_the_nodes_handler(item_on, script, door):
    """Kraft-e7anb: a `/retry` or `/resume` refresh that conflicts is handed to
    the node's `on_conflict` handler the way a task's conflict is inside the
    walk -- and, resolved, reopens the span's approved gates the same way."""
    it = await item_on(_gated(**_with_handler()), "rebase")
    await approve(it, "review")
    await _prepared(it)
    sha = await _upstream_moves(it)

    async def rebase(_row):
        git(it.worktree, "rebase", sha)

    script.effects = {"resolve": rebase}

    assert await _enter_with_conflict(it, door) == "awaiting_gate"
    assert script.calls[:2] == ["resolve", "check"]
    assert [e["payload"] for e in it.events("gate_reopened")] == [
        {"gate": "review", "reason": "conflict_resolved"}
    ]


async def test_a_conflict_at_the_door_with_no_handler_stops_for_a_human(item_on, script):
    """`rebase-conflict-requires-explicit-handler`, at the door: nothing runs,
    the stop names the conflict, and the steer the resume carried waits on the
    row for the next attempt.

    B7: no handler clears anything, so a real two-file conflict names both
    files `unresolved` and none `resolved`."""
    it = await item_on(_gated(), "rebase")
    await _prepared(it)
    _unmerge(it.worktree, "file_a.txt", "ours a", "theirs a")
    _unmerge(it.worktree, "file_b.txt", "ours b", "theirs b")
    # An ordinary, unstaged edit alongside the conflict: `--diff-filter=U` is
    # what keeps it out of `facts` (plain `git diff` would list it too).
    (it.worktree / "calc.py").write_text("# an unrelated unstaged edit\n")

    assert await _enter_with_conflict(it, "resume", steer="mind the auth") == "needs_human"
    assert script.calls == []
    payload = it.events("work_item_needs_human")[-1]["payload"]
    assert payload["reason"] == "rebase failed for x"
    assert it.row()["pending_steer_context"] == "mind the auth"
    assert it.row()["stop_kind"] == "conflict"
    assert payload["facts"] == {"resolved": [], "unresolved": ["file_a.txt", "file_b.txt"]}


async def _prepared(it):
    """The worktree cut and its base recorded, as the walk that stopped at the
    door left them."""
    from kraft import builtins

    await builtins.ensure_worktree(
        it.database, it.run_dirs, repo=str(it.repo), work_item_id=it.id, repo_entry=None
    )


def _walk_from(it, node):
    return executor.run_once(
        it.database,
        it.run_dirs,
        work_item_id=it.id,
        start_index=[n.id for n in it.chain.chain.nodes].index(node),
        policy=_policy.Policy(loops={}, default=_policy.Cap(3, 3600)),
        launch=executor.LaunchContext(repo_entry=NO_SETUP),
    )


async def _enter_with_conflict(it, door, steer=None):
    """What `/retry` and `/resume` hand the walk once their refresh conflicted."""
    kwargs = dict(
        policy=_policy.Policy(loops={}, default=_policy.Cap(3, 3600)),
        launch=executor.LaunchContext(repo_entry=NO_SETUP),
        conflict="rebase failed for x",
    )
    if door == "retry":
        from kraft.templates.forks import ChainPath

        target = ChainPath.parse(store.materialized_chain_of(it.row()), "rebase")
        return await executor.retry(
            it.database,
            it.run_dirs,
            work_item_id=it.id,
            target=target,
            by_person=True,
            steer=steer,
            **kwargs,
        )
    return await executor.run_once(
        it.database, it.run_dirs, work_item_id=it.id, steer=steer, **kwargs
    )


async def test_a_pause_between_two_steps_of_one_node_stops_the_second(item_on, monkeypatch):
    """Kraft-e7pm's wound inside a node. A broken base's pause comes from
    another item's forge node and cannot cancel this walk, so it can land
    between two steps with nothing running to signal: the walk's own launch
    door reads the status, and the second step never launches."""
    steps = [{"id": s, "tasks": [_sub(t)]} for s, t in (("first", "a"), ("then", "b"))]
    it = await item_on([{"id": "build", "kind": "exec", "steps": steps}])
    original = dispatch.dispatch_node

    async def pause_after(*args, **kw):
        result = await original(*args, **kw)
        await it.database.write(
            lambda c: store.pause_for_broken_base(c, it.id, [], broken_by="x", follow_up_bead=None)
        )
        return result

    monkeypatch.setattr(dispatch, "dispatch_node", pause_after)
    assert await walk_once(it) == "paused"
    assert [s["hook_point"] for s in it.sessions()] == ["build.first.a"]
    assert it.status() == "paused"
