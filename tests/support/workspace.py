"""A workspace work item's target, and a filed workspace item, for tests
that file one; and a publishable one, with the forge that lands it and the
task, chain and walk that publish it."""

import dataclasses
import os
from pathlib import Path
from types import SimpleNamespace

from kraft import store
from kraft.adapters import forge
from kraft.executor.context import LaunchContext
from support import worktree as wtree
from support.harness import (
    ALLOW_FILE,
    commit_all,
    entry_of,
    git,
    make_repo,
    make_repo_with_submodule,
    v1_chain,
    v1_resolved,
    v1_task,
)


def workspace_target(
    mounts: dict[str, str], *, root_pointer_policy: str = "ignore", base_branch: str | None = None
):
    """A workspace `WorkItemTarget` selecting every member of `mounts` (member
    id -> mount path in the root), each member its own repository id."""
    from kraft.templates.environment import WorkItemTarget, Workspace, WorkspaceMember

    workspace = Workspace(
        id="ws",
        root="ws",
        members={m: WorkspaceMember(repository=m, path=p) for m, p in mounts.items()},
    )
    return WorkItemTarget.from_selection(
        workspace,
        members=list(mounts),
        root_pointer_policy=root_pointer_policy,
        base_branch=base_branch,
    )


def repositories(tmp_path, *members: str) -> dict:
    """`launch.repositories` for `workspace_item`'s `members`: each one's
    connected repository, the operator's clone of the repository the root's
    `.gitmodules` names -- so that one is what a member's pushes reach."""
    return {m: entry_of({"id": m, "path": str(tmp_path / f"{m}-connected")}) for m in members}


def nested_repositories(root: Path, mounts: dict[str, str]) -> dict:
    """`launch.repositories` connecting each member at its submodule checkout
    in the root: the auto-connected case, whose common gitdir lies inside the
    root's (`.git/modules/<path>`)."""
    return {m: entry_of({"id": m, "path": str(root / p)}) for m, p in mounts.items()}


async def workspace_item(
    database,
    run_dirs,
    tmp_path,
    tasks,
    *,
    pointer="ignore",
    second=False,
    legacy=False,
    nodes=None,
    base_branch=None,
    nested=False,
    **materialize,
):
    """A root with one submodule `pkg` at `repos/pkg` (and `pkg2` at
    `repos/pkg2` when `second`), filed as a workspace item selecting them under
    root-pointer policy `pointer`, on one exec node of `tasks` (or the chain
    `nodes`); its checkout assembled. Each member's connected repository is a
    clone of its own (`repositories`), or when `nested` the root's own
    submodule checkout (`nested_repositories`). `materialize` (an
    `effective_policy`, `repository_policies`) goes to `materialize`, as intake
    passes them. Returns `(row, node, worktree)`."""
    root, pkg = make_repo_with_submodule(tmp_path)
    mounts = {"pkg": "repos/pkg"}
    connected = {"pkg": pkg}
    if second:
        pkg2 = make_repo(tmp_path, name="pkg2")
        git(root, *ALLOW_FILE, "submodule", "add", str(pkg2), "repos/pkg2")
        git(root, "commit", "-qm", "add a second submodule")
        mounts["pkg2"] = "repos/pkg2"
        connected["pkg2"] = pkg2
    target = (
        None
        if legacy
        else workspace_target(mounts, root_pointer_policy=pointer, base_branch=base_branch)
    )
    nodes = nodes or [{"id": "n", "kind": "exec", "tasks": tasks}]
    chain = (
        v1_resolved(nodes).materialize(target=target, **materialize)
        if materialize
        else v1_chain(nodes, repo=root, target=target)
    )
    # `legacy`: the shape every item filed before Task 10 has -- a
    # single-repository target, its submodules and pointer policy in columns.
    columns = {"submodules": list(mounts.values()), "root_merge_policy": pointer} if legacy else {}
    if base_branch:
        # The base the item names has to be on origin before its checkout is
        # cut from it (Kraft-wz6vz).
        git(root, "branch", base_branch)
        git(tmp_path, "clone", "-q", "--bare", str(root), str(tmp_path / "root-origin.git"))
        git(root, "remote", "add", "origin", str(tmp_path / "root-origin.git"))
    await wtree.make_item(database, root, materialized_chain=chain.to_json(), **columns)
    # Each member checked out of its connected repository, as the walk does
    # with `launch.repositories` (Kraft-ju36l); a legacy item has no ids.
    for m, origin in ({} if legacy or nested else connected).items():
        git(tmp_path, "clone", "-q", str(origin), str(tmp_path / f"{m}-connected"))
    connect = nested_repositories(root, mounts) if nested else repositories(tmp_path, *connected)
    worktree = await wtree.ensure(
        database, run_dirs, root, repositories=None if legacy else connect
    )
    row = database.read(lambda c: c.execute("SELECT * FROM work_items").fetchone())
    return row, chain.chain.nodes[0], worktree


#: What `only_the_root_has_an_identity` sets the root's email to.
ROOT_EMAIL = "root@example.com"


def only_the_root_has_an_identity(monkeypatch, tmp_path, row) -> None:
    """No commit identity anywhere git would look -- environment, global or
    system config, a member's connected repository -- but in the item's root
    repository, whose email becomes `ROOT_EMAIL` (Kraft-ju36l, J3)."""
    git(Path(row["repo"]), "config", "user.email", ROOT_EMAIL)
    for name in [k for k in os.environ if k.startswith(("GIT_AUTHOR_", "GIT_COMMITTER_"))]:
        monkeypatch.delenv(name)
    (tmp_path / "no-identity.gitconfig").write_text("[user]\n\tuseConfigOnly = true\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "no-identity.gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


def member_checkout(tmp_path, branch: str, *, nested: bool = False) -> SimpleNamespace:
    """A root worktree `wt` on `branch`, and its member `repos/pkg` laid out
    as `ensure_worktree` lays one out: a linked worktree, on `branch`, of the
    member's connected repository `m` -- a repository of its own, or when
    `nested` the root's own submodule checkout, whose common gitdir lies
    inside the root's. `checkout` is what `stops.sandbox_checkout` hands a
    sandboxed launch of it (Kraft-ju36l)."""
    from kraft.worker.sandbox import Checkout, member_gitdirs

    root, sub = make_repo_with_submodule(tmp_path)
    wt = tmp_path / "wt"
    git(root, "worktree", "add", "-q", "-b", branch, str(wt))
    m = root / "repos" / "pkg" if nested else sub
    git(m, "worktree", "add", "-q", "-b", branch, str(wt / "repos" / "pkg"))
    members = {"repos/pkg": member_gitdirs(m, wt, "repos/pkg")}
    return SimpleNamespace(root=root, m=m, wt=wt, checkout=Checkout(wt, members))


class LandingForge(forge.FakeForge):
    """A `FakeForge` for `publishable_item`'s items, whose merge really lands
    the branch on its repository's origin `main` -- past `root_denies_push`'s
    branch protection, as a forge's own merge does -- and which records, in
    order, every merge, every approval read and every readiness -- the root's
    with the pointer at `repos/pkg` its head carried then. A repository not
    named `pkg*` is the root. The one named `refuse` reports its merge blocked
    on an approval, or with `raise_on_merge` has its merge raise instead.
    `awaiting` holds a repository's approval pending for that many reads."""

    def __init__(
        self,
        refuse: str | None = None,
        raise_on_merge: bool = False,
        awaiting: dict[str, int] | None = None,
        merge_delay: int = 0,
    ):
        super().__init__(ci_states=["success"], merge_delay=merge_delay)
        self.order: list[tuple] = []
        self.refuse = refuse
        self.raise_on_merge = raise_on_merge
        self.awaiting = dict(awaiting or {})

    async def approval_state(self, *, repo, branch):
        name = Path(repo).name
        self.order.append(("approval", name))
        if self.awaiting.get(name, 0) > 0:
            self.awaiting[name] -= 1
            return "pending"
        return "approved"

    async def ci_status(self, *, repo, mr, branch="", pipeline_id=""):
        status = await super().ci_status(repo=repo, mr=mr, branch=branch, pipeline_id=pipeline_id)
        if Path(repo).name != self.refuse or self.raise_on_merge:
            return status
        return dataclasses.replace(status, block_reason="not_approved", merge_detail="1 approval")

    async def merge(self, *, repo, branch="", mr, head=""):
        if self.raise_on_merge and Path(repo).name == self.refuse:
            raise forge.ForgeError("merge refused: the branch is protected")
        await super().merge(repo=repo, branch=branch, mr=mr, head=head)
        git(repo, "push", "-q", "origin", "HEAD:main", env={**os.environ, "FORGE_LANDS": "1"})
        self.order.append(("merge", Path(repo).name))

    async def mark_ready(self, *, repo, branch, mr):
        await super().mark_ready(repo=repo, branch=branch, mr=mr)
        root = not Path(repo).name.startswith("pkg")
        pointer = git(repo, "rev-parse", "HEAD:repos/pkg") if root else None
        self.order.append(("ready", Path(repo).name, pointer))


async def publishable_item(
    database,
    run_dirs,
    tmp_path,
    *,
    pointer,
    root_denies_push=False,
    root_source=False,
    untouched=(),
    **item,
):
    """A workspace item whose root and member each have an origin that takes a
    push (the member's is its source repository), the member carrying a
    commit, and the root one too when `root_source`. `root_denies_push`
    protects the root's `main` from every push but the forge's own merge.
    A member named in `untouched` is selected but gets no commit. `item`
    goes to `workspace_item`. Returns `(row, worktree, root_origin)`."""
    row, _, worktree = await workspace_item(
        database, run_dirs, tmp_path, [v1_task("t")], pointer=pointer, **item
    )
    root = Path(row["repo"])
    members = ["pkg", "pkg2"] if item.get("second") else ["pkg"]
    origin = tmp_path / "root-origin.git"
    if not origin.exists():
        git(tmp_path, "clone", "-q", "--bare", str(root), str(origin))
        git(root, "remote", "add", "origin", str(origin))
    if root_denies_push:
        hook = origin / "hooks" / "pre-receive"
        hook.write_text(
            "#!/bin/sh\n[ -n \"$FORGE_LANDS\" ] && exit 0\necho 'protected branch' >&2\nexit 1\n"
        )
        hook.chmod(0o755)
    git(worktree, "fetch", "-q", "origin")
    for member in members:
        git(tmp_path / member, "config", "receive.denyCurrentBranch", "updateInstead")
        if member in untouched:
            continue
        (worktree / "repos" / member / "lib.py").write_text("x = 1\n")
        commit_all(worktree / "repos" / member, "member change")
    if root_source:
        (worktree / "root.txt").write_text("root source\n")
        git(worktree, "add", "root.txt")
        git(worktree, "commit", "-qm", "root source change")
    return row, worktree, origin


async def run_forge_task(database, run_dirs, row, worktree, fake, monkeypatch, handler, **kw):
    """Forge task `handler` on the item's `worktree`, every forge call answered by `fake`."""
    monkeypatch.setattr(forge.run, "resolve", lambda name: fake)
    return await forge.run_task(
        database,
        run_dirs,
        session_id=f"s-{handler}",
        work_item_id=row["id"],
        node_id=handler,
        hook_point=f"{handler}.main.t",
        handler=handler,
        backend="fake",
        repo=worktree,
        branch=store.branch_for(row),
        title="t",
        **kw,
    )


def repo_states(database, row) -> dict[str, str]:
    """Each of the item's repositories' publication state, by role."""
    return {r["role"]: r["state"] for r in database.read(lambda c: store.repos_for(c, row["id"]))}


#: Publication as a chain walks it: draft, approval, ready, merge.
PUBLISH = [
    {"id": id, "kind": "exec", "tasks": [{"id": id, "kind": "forge", "target": f"mr.{target}"}]}
    for id, target in [
        ("draft", "open_draft"),
        ("approval", "external_approval"),
        ("ready", "mark_ready"),
        ("merge", "merge"),
    ]
]


async def walk_with_forge(database, run_dirs, row, fake, monkeypatch) -> str:
    """`executor.run` on the item from its own cursor, re-entered as the wait
    scheduler would, with every forge task answered by `fake`."""
    from kraft import executor

    monkeypatch.setattr(forge.run, "resolve", lambda name: fake)
    # The item must be active or waiting; a waiting one is re-entered.
    await database.write(lambda c: store.mark_reentered(c, row["id"]))
    return await executor.run(
        database,
        run_dirs,
        work_item_id=row["id"],
        policy=None,
        launch=LaunchContext(
            repo_entry=entry_of({"setup_command": "", "forge": "github"}),
        ),
    )
