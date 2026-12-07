from __future__ import annotations

import dataclasses
import json
import logging
import os
import re
import shutil
import uuid
from collections.abc import Mapping
from pathlib import Path

from kraft import events, ids, inplace, item_paths, store
from kraft.adapters import beads
from kraft.config import RepoEntry, git_read
from kraft.policy import InstancePolicy, InstancePolicyInput
from kraft.render import plain_text
from kraft.templates.environment import WorkItemTarget
from kraft.templates.models import MaterializedChain, ResolvedChain
from kraft.vocab import HOLDS_SLOT, ChainEvent, WorkItemStatus

logger = logging.getLogger(__name__)

#: `intake`'s `chain_template` default (Kraft-cd47). Distinct from `None`,
#: which a caller passes to mean "no explicit template was chosen" and store
#: as such -- `_UNSET` means the caller (most of them, today: everything but
#: the `/work-items` endpoint) does not care and gets the old behaviour,
#: `template.id`, so a chain built straight from a `Template` still records
#: which one without every internal caller having to say so.
_UNSET = object()


def one_line_title(title: str, description: str | None) -> tuple[str, str | None]:
    """`title` folded to its first line, the rest put at the top of `description`.

    A title is one line: a line break broke `kraft view list`'s table. The
    doors a person types at refuse one (`api/routes/work_items._check_title`),
    but a `policy.yaml` cron trigger has no one to refuse, and a YAML block
    scalar (`title: >`, unless `>-`) ends in a line break. Duplicate copies a title 1.4
    stored as it was. Those are folded here instead, so the item still files
    with nothing of its text lost. Control characters are dropped and a tab
    becomes a space. A title with no text takes the description's first line
    that has some; with none there either, it comes back empty, for the
    caller to refuse.
    """
    lines = [plain_text(line) for line in title.splitlines()]
    first = next((i for i, line in enumerate(lines) if line.strip()), None)
    if first is None:
        fallback = next((ln for ln in (description or "").splitlines() if ln.strip()), "")
        return (one_line_title(fallback, None)[0] if fallback else ""), description
    if len(lines) == 1 and title.splitlines() == [title]:
        return lines[0], description
    head = lines[first].strip()
    rest = "\n".join(lines[first + 1 :]).strip()
    if not rest:
        return head, description
    return head, f"{rest}\n\n{description}" if description else rest


def single_repo_target(
    repo: str, *, base_branch: str | None = None, in_place: bool = False
) -> WorkItemTarget:
    """The immutable target of an item filed against one repository.

    The id is the constant `"target"`, not the repository's own configured id:
    a single-repository item has exactly one target, nothing reads the name,
    and a `repos.yaml` id is not available at every intake door. A *workspace*
    target carries real member ids and is Phase 6's.

    Shared with the `/work-items` route, which dry-runs the same
    materialization before it files a bead -- two copies of this would let the
    dry run and the real one disagree about what gets trimmed.
    """
    return WorkItemTarget.for_repository("target", base_branch=base_branch, in_place=in_place)


def in_place_by(repo_entry: RepoEntry | None, asked: bool | None) -> str | None:
    """The setting that runs an item in place (`in-place-is-frozen-at-intake`):
    its own `asked`, else its repository's `worktrees`; None for a worktree
    item. An unconnected repository (`repo_entry` None) runs worktree items."""
    if asked is None:
        if repo_entry is not None and not repo_entry.worktrees:
            return "'worktrees: false' on its repos.yaml entry"
        return None
    return "--in-place" if asked else None


def with_frozen_reach(materialized: MaterializedChain, repo: str) -> MaterializedChain:
    """`materialized` with what a sandboxed item's launches reach beyond the
    sandbox frozen beside it (Kraft-8g7fp): every harness's hosts and declared
    credentials (`harness_egress`), and the env names each repository it runs
    in passes in (`repository_env_names`), names only. `ConfigError` for an
    unreadable `repos.yaml`, so the item is refused rather than filed with
    nothing frozen."""
    from kraft.config import connected_entry, load_repos
    from kraft.paths import config_dir

    repos = load_repos(config_dir() / "repos.yaml")
    entries = [connected_entry(repos, repo)]
    if materialized.target.kind == "workspace":
        by_id = {r.id: r for r in repos if r.id}
        entries += [by_id.get(rid) for rid in materialized.target.repositories()]
    return dataclasses.replace(
        materialized,
        # Every harness, not only the chain's: `harnesses.yaml` is read live,
        # so a profile can move a task onto another provider after filing.
        harness_egress=_reach(materialized, entries[0]),
        repository_env_names={
            e.path: tuple(dict.fromkeys([*e.env, *e.env_passthrough])) for e in entries if e
        },
    )


def _reach(materialized: MaterializedChain, repo_entry: RepoEntry | None) -> dict:
    """Every harness's reach as the item launches it: an add-on entry from
    the version the item pinned (`item_harnesses`), never the lock's, so an
    update after filing cannot move what a sandboxed launch reaches."""
    from kraft.adapters.profiles import item_harnesses
    from kraft.templates.models import HarnessReach

    harnesses = item_harnesses(materialized.chain.addons, repo_entry.id if repo_entry else None)
    return {
        hid: HarnessReach(network_requires=h.network_requires, credentials=h.credentials)
        for hid, h in harnesses.valid.items()
    }


def with_repinned_reach(materialized: MaterializedChain, repo: str) -> MaterializedChain:
    """`materialized` with the reach of the add-on entries its chain pins read
    again from those versions, after a chain switch moved the pins. The rest
    of `harness_egress` stays as frozen, so an entry of an add-on it does not
    pin, installed after filing or not, adds nothing; None stays None."""
    from kraft.config import connected_entry, load_repos
    from kraft.paths import config_dir

    frozen = materialized.harness_egress
    if frozen is None:
        return materialized
    pins = materialized.chain.addons or {}

    def pinned(provider: str) -> bool:
        return provider.partition(":")[0] in pins if ":" in provider else False

    entry = connected_entry(load_repos(config_dir() / "repos.yaml"), repo)
    repinned = {k: v for k, v in _reach(materialized, entry).items() if pinned(k)}
    kept = {k: v for k, v in frozen.items() if not pinned(k)}
    return dataclasses.replace(materialized, harness_egress={**kept, **repinned})


def in_place_sandbox_problem(
    materialized: MaterializedChain, effective_policy: InstancePolicy, in_place_by: str | None
) -> str | None:
    """Why an in-place item cannot be filed sandboxed (`in-place-refuses-a-
    sandbox`): its files would land in the person's own folder, which the
    sandbox promises never to do. Names both settings; None when nothing
    clashes. `effective_policy` is the door's instance and repository layers,
    and the instance one carries no sandbox, so one there is the repo's."""
    if not materialized.target.in_place:
        return None
    if effective_policy.sandbox is not None:
        where = "'sandbox' on its repos.yaml entry"
    elif materialized.chain.scope_sandboxes(materialized.policy):
        where = f"chain {materialized.chain.id}'s policy"
    elif materialized.item_sandbox():
        where = "the item's own policy"
    else:
        return None
    return (
        "this item would run in place and sandboxed; in-place items cannot be sandboxed: "
        f"{where} turns the sandbox on, and {in_place_by or 'its target'} runs it in place"
    )


def work_item_id_taken_on_disk(run_dirs, repo: str, candidate: str) -> bool:
    """Whether something already answers to `candidate` outside the database:
    a folder an item with this id would use (a crashed intake's leftovers,
    old layout or new), or a branch the repo knows that the item would be
    given, `kraft/<id>` or `kraft/<slug>-<id>` (`store.branch_name`), here or
    as last fetched from `origin`."""
    folders = (
        item_paths.item_dir(run_dirs, candidate),
        run_dirs.worktrees / candidate,
        item_paths.filed_dirs(run_dirs, candidate)[1],
        item_paths.sandbox_homes(run_dirs, candidate)[0],
    )
    if any(os.path.lexists(f) for f in folders):
        return True
    if not Path(repo).is_dir():
        return False
    refs = git_read(
        Path(repo),
        "for-each-ref",
        "--format=%(refname)",
        "refs/heads/kraft/",
        "refs/remotes/origin/kraft/",
        expected_failure=True,
    )
    for ref in (refs or "").splitlines():
        last = ref.rsplit("/", 1)[-1]
        if last == candidate or last.endswith(f"-{candidate}"):
            return True
    return False


async def intake(
    db,
    run_dirs,
    *,
    title: str,
    repo: str,
    #: The resolved V1 chain this item runs. Materialized here, into the
    #: `materialized_chain` column, which is the executor's only input
    #: (`materialized-chain-is-immutable-work-item-input`).
    chain: ResolvedChain,
    #: The V1 instance policy this item's tasks start from; the chain's own
    #: `policy:` override is layered onto it by `materialize`. Defaults to the
    #: empty policy -- an unset maximum is no bound at all -- so an internal
    #: caller with no policy object still files a valid item.
    effective_policy: InstancePolicy | None = None,
    description: str | None = None,
    bd_cwd: str | None = None,
    #: The item's immutable target (`deps.workspace_target` for a workspace
    #: item); None is a single-repository target on `repo`.
    target: WorkItemTarget | None = None,
    #: A workspace item's policy per selected repository id
    #: (`deps.repository_policies`); `effective_policy` is then the assembled
    #: checkout's.
    repository_policies: dict[str, InstancePolicy] | None = None,
    attachments: list[dict] | None = None,
    status: WorkItemStatus = WorkItemStatus.ACTIVE,
    #: When given, `status="active"` is downgraded to `"paused"` if
    #: `active_count()` is already at `limit` -- read on the same connection
    #: the INSERT below runs on, inside the same `db.write` transaction, so
    #: the check and the flip are one statement's worth of atomicity rather
    #: than a read a concurrent create/resume/retry can race (Kraft-m43g,
    #: Kraft-nxht). `None` (the default, and every caller but the `/work-items`
    #: autostart path) means "no cap enforced here" -- unchanged behaviour.
    limit: int | None = None,
    bead_id: str | None = None,
    #: Bead ids this item implements and should close on completion. Explicit
    #: on purpose: this was scraped out of `description` with a regex, so a
    #: bead mentioned as context -- or in a sentence saying it was NOT in scope
    #: -- was closed anyway, four times. There is no fallback to parsing prose;
    #: a fallback is the trap.
    implements_beads: list[str] | None = None,
    bead_cwd: str | None = None,
    #: The value to store in the row's `chain_template` column. `_UNSET`
    #: (default) stores `chain.id`; `None` stores `None` -- the caller
    #: that wants that distinction (Kraft-cd47) has to say so explicitly.
    chain_template: str | None | object = _UNSET,
    #: Arms agent gate review for this item's `auto_escalate` gates
    #: (Kraft-zr3s). Off at this layer even though the create doors default it
    #: on: `intake` is also the auto-start path, and an item nobody asked for
    #: must pass no gate automatically. The caller that has a human behind it
    #: passes the value.
    auto_gate: bool = False,
    #: Node ids to remove from the materialized chain at intake (UI v2 · 04
    #: point 6, `ResolvedChain.materialize`'s `skip_nodes`). Already validated
    #: against the chain by the caller.
    skip_nodes: frozenset[str] = frozenset(),
    #: Intake-time spend cap and per-node overrides, forwarded verbatim to
    #: `store.create_work_item` (point 6). `budget_set=False` (default)
    #: means "no explicit cap at intake, policy default applies".
    budget_set: bool = False,
    budget_usd: float | None = None,
    node_overrides: dict[str, dict] | None = None,
    #: The item's own policy override (Kraft-ab1bh), already checked against
    #: this chain by the caller (`MaterializedChain.with_item_policy`).
    policy_override: dict | None = None,
    source: str | None = None,
    bead_priority: int | None = None,
    #: `MaterializedChain.repository_steering`, resolved by the door
    #: (`api.deps.repository_steering`). `None` freezes none, and the item's
    #: launches read its repository's names against the live library.
    repository_steering: Mapping[str, Mapping[str, str]] | None = None,
    #: `in_place_by`'s answer for this item: with no `target`, whether the
    #: single-repository one runs in place, and the words a refusal names.
    in_place_by: str | None = None,
    #: A one-off chain's record and any approval given with it, stored as
    #: `store.create_work_item` takes them. `chain_template` is then `@one-off`.
    one_off_chain: dict | None = None,
    one_off_approval: dict | None = None,
) -> str:
    title, description = one_line_title(title, description)
    # Drawn before the row is written, since attachments are stored under it
    # first: a draw racing another to the same 40 bits is refused by the
    # primary key, loudly, and never overwrites anything.
    work_item_id = ids.mint(
        ids.WORK_ITEM_LENGTH,
        lambda c: (
            work_item_id_taken_on_disk(run_dirs, repo, c)
            or db.read(lambda conn: store.work_item_id_taken(conn, c))
        ),
    )
    # A daemon's cwd is an accident of how it was launched — launchd, a login
    # item, `kraft admin start` typed in $HOME — and nothing records it, so the work
    # item's own repo is the default bd workspace (Kraft-ibwj). KRAFT_BD_CWD
    # still wins: it is documented as the instance-wide tracker, `just dev` and
    # the e2e harness set it, and an operator who set it as the workaround for
    # this very bug must not silently start filing per-repo on upgrade.
    cwd = bd_cwd or repo
    # An attachment's trim is the V1 chain's own decision -- the gate's
    # `artifact:` and the producing node's `produces:`, never a kind-to-gate-
    # name table this layer looks up -- and it happens in the same drop as
    # `skip_nodes`, so a chain the two together would empty is refused once.
    if effective_policy is None:
        effective_policy = InstancePolicy.from_input(InstancePolicyInput())
    materialized = chain.materialize(
        target=target or single_repo_target(repo, in_place=in_place_by is not None),
        effective_policy=effective_policy,
        # Derived from the attachments themselves, never passed in beside
        # them: the kinds that trim the chain and the documents that justify
        # the trim have to be the same list, and a caller holding both is a
        # caller that can make them disagree.
        attachment_kinds=frozenset(a["kind"] for a in attachments or []),
        skip_nodes=skip_nodes,
        repository_policies=repository_policies,
        repository_steering=repository_steering,
    )
    if materialized.target.in_place and (
        problem := in_place_sandbox_problem(
            materialized.with_item_policy(policy_override), effective_policy, in_place_by
        )
    ):
        raise ValueError(problem)
    if materialized.with_item_policy(policy_override).item_sandbox() is not None:
        materialized = with_frozen_reach(materialized, repo)
    # Everything above is pure; everything below has a side effect. A chain
    # the instance policy refuses (`PolicyError`, a `ValueError`) is refused
    # here, before a bead is filed or an attachment copied -- a trigger used to
    # file an orphaned bead on every due minute (Kraft-ib2af).
    # Raising rather than degrading, and before the bead: `materialize` above
    # has removed this attachment's gate from the chain permanently, and
    # a trim whose document is not Kraft's own is a promise something outside
    # Kraft can later make false (Kraft-eqgn). Intake is the last moment the
    # caller can fix the path, so it is where this fails.
    attachments = _store_attachments(run_dirs, work_item_id, attachments, repo=repo)
    # An auto-intaken bead already exists; filing a second one for the same work
    # is the duplicate this parameter prevents.
    bead_warning: str | None = None
    if bead_id is None:
        try:
            bead_id = await beads.intake(title, description=description, cwd=cwd)
        except OSError as exc:
            # bd is not on PATH, or `cwd` no longer exists.
            bead_warning = f"bd is not installed: {exc}"
        except Exception as exc:  # noqa: BLE001 -- any bd failure degrades
            # Deliberately "any bd failure", not "the two we can name":
            # separating "no workspace" from "dolt is wedged" means
            # string-matching bd's stderr, and the bead is a tracking
            # side-effect while Kraft's own DB runs the chain (Kraft-7gy).
            # `beads.intake` already puts bd's own words in this message.
            bead_warning = str(exc)
        if bead_warning:
            logger.warning("bead not filed for %r in %s: %s", title, cwd, bead_warning)
    implements_beads = [b for b in (implements_beads or []) if b != bead_id] or None

    def _create(c):
        effective_status = status
        if (
            limit is not None
            and WorkItemStatus(status) in HOLDS_SLOT
            and store.active_count(c) >= limit
        ):
            effective_status = WorkItemStatus.PAUSED
        if (
            WorkItemStatus(status) in HOLDS_SLOT
            and materialized.target.in_place
            and store.folder_holder(c, repo, work_item_id)
        ):
            # Another in-place item is working in this checkout: filed paused,
            # for the caller to queue behind it, in the same write as the look.
            effective_status = WorkItemStatus.PAUSED
        store.create_work_item(
            c,
            id=work_item_id,
            bead_id=bead_id,
            title=title,
            description=description,
            repo=repo,
            chain_template=chain.id if chain_template is _UNSET else chain_template,
            # `"{}"`, not the legacy envelope: the column is NOT NULL and Task
            # 11 removes it. Nothing in a V1 walk reads it -- `walk.chain_of`
            # reads `materialized_chain` and has no fallback.
            chain_definition="{}",
            materialized_chain=materialized.to_json(),
            # Recorded on every new row, so a bead is closed where it was filed
            # whatever KRAFT_BD_CWD says months later.
            bead_cwd=bead_cwd or cwd,
            # Display copies of the frozen target, for the item's Config
            # panel: the mount paths and the root-pointer policy. Nothing at
            # run time reads them -- the snapshot's target is the truth.
            submodules=[m.path for m in materialized.target.mounts.values()],
            root_merge_policy=materialized.target.root_pointer_policy.value,
            attachments=attachments,
            status=effective_status,
            implements_beads=implements_beads,
            auto_gate=auto_gate,
            budget_set=budget_set,
            budget_usd=budget_usd,
            node_overrides=node_overrides,
            policy_override=policy_override,
            source=source,
            bead_priority=bead_priority,
            one_off_chain=one_off_chain,
            one_off_approval=one_off_approval,
        )
        if bead_warning:
            # Same transaction as the row: an item with no bead and no record of
            # why is the silent swallow this degrade is not.
            events.append(
                c, work_item_id, ChainEvent.BEAD_NOT_FILED, {"reason": bead_warning, "cwd": cwd}
            )

    await db.write(_create)
    return work_item_id


def _store_attachments(
    run_dirs, work_item_id: str, attachments: list[dict] | None, *, repo: str, tag: str = ""
) -> list[dict]:
    """Copy each attachment into Kraft's own storage; return the rewritten records.

    `path` is left alone — it is the destination inside the worktree, and
    `ensure_worktree` still needs it. Only `source` changes, from "where the
    caller had it" to "where Kraft keeps it", which is why `ensure_worktree`
    needs no change at all: it already prefers `source`.

    Raises rather than skipping. Every other reader of an attachment is
    best-effort, and that is right for them; this one backs an irreversible
    decision.

    `tag` names a re-snapshot apart from the copy it supersedes
    (`replace_attachments`), so the old one stays intact until the row stops
    naming it.

    The copy goes to the item's `filed/` (`item_paths.filed_dir`), which no
    sandbox mounts and no harness is granted, so a worker cannot rewrite
    what a person filed.
    """
    if not attachments:
        return attachments or []
    dest_dir = item_paths.filed_dir(run_dirs, work_item_id)
    dest_dir.mkdir(parents=True, exist_ok=True)
    stored = []
    for a in attachments:
        src = Path(a["source"]) if a.get("source") else Path(repo) / a["path"]
        dest = dest_dir / f"{a['kind']}{tag}{Path(a['path']).suffix or '.md'}"
        # Not shutil.copyfile's own error message: it names two absolute paths
        # under $KRAFT_HOME and says nothing about which attachment this was.
        try:
            shutil.copyfile(src, dest)
        except OSError as exc:
            raise ValueError(f"cannot read the {a['kind']} attachment at {src}: {exc}") from exc
        stored.append({**a, "source": str(dest)})
    return stored


def replace_attachments(
    run_dirs, work_item_id: str, current: list[dict], changes: dict, added: list[dict], *, repo: str
) -> list[dict]:
    """A not-yet-started item's attachments after a PATCH (Kraft-s7c04.28):
    each kind named in `changes` is dropped, `added` (validated, one per kind)
    is snapshotted under a fresh name, and every other kind keeps the copy it
    has. Raises like intake does; `discard_attachments` clears whichever set
    the write did not keep."""
    kept = [a for a in current if a["kind"] not in changes]
    tag = f"-{uuid.uuid4().hex[:8]}"
    fresh = _store_attachments(run_dirs, work_item_id, added, repo=repo, tag=tag)
    return sorted(kept + fresh, key=lambda a: a["kind"] != "spec")


def discard_attachments(run_dirs, work_item_id: str, drop: list[dict], keep: list[dict]) -> None:
    """Delete the stored copies `drop` names and `keep` does not: only this
    item's own, and only the ones the caller made or superseded: in its
    `filed/`, or in `attachments/<id>/` for an item filed before it had one."""
    kept = {a.get("source") for a in keep}
    for a in drop:
        source = a.get("source")
        if (
            source
            and source not in kept
            and item_paths.is_filed_copy(run_dirs, work_item_id, source)
        ):
            Path(source).unlink(missing_ok=True)


def attachments_of(work_item_row) -> list[dict]:
    """The row's intake attachments, tolerating a row that predates the column."""
    if "attachments" not in work_item_row.keys():
        return []
    raw = work_item_row["attachments"]
    return json.loads(raw) if raw else []


#: `Fixes Kraft-abc12` / `Closes: Kraft-abc12` in a commit message. Unlike a
#: bare id anywhere in prose, this is a promise the author made deliberately,
#: and it is the convention every forge already reads. It is also the signal
#: that tracks implementation: a bead fixed by a merged commit stayed open for
#: a day because nothing here read it. A line of its own, not the word
#: anywhere: a body retelling the brief ("the old path closes Kraft-x early")
#: promises nothing (Kraft-iaou3).
_TRAILER_RE = re.compile(
    r"^[ \t]*(?:Fixes|Closes):?[ \t]+(Kraft-[a-z0-9]+(?:\.[0-9]+)*)", re.I | re.M
)


def _trailer_beads(messages: list[str]) -> list[str]:
    """Bead ids promised by `Fixes`/`Closes` trailers, deduped, order preserved."""
    seen: list[str] = []
    for message in messages:
        for match in _TRAILER_RE.findall(message):
            if match not in seen:
                seen.append(match)
    return seen


def _implements_beads(work_item_row) -> list[str]:
    """The row's sub-bead ids, tolerating a row that predates the column."""
    if "implements_beads" not in work_item_row.keys():
        return []
    raw = work_item_row["implements_beads"]
    return json.loads(raw) if raw else []


def named_beads(row, run_dirs, bead_id: str | None = None) -> list[str]:
    """The beads `close_beads` closes for `row`, none twice: its own (`bead_id`,
    which a late intake may have just filed, else the row's), those it
    implements, then those a `Fixes`/`Closes` trailer on its own commits names.
    The cancel preview reads it too, so Mark complete names every bead its box
    would close."""
    worktree = inplace.item_folder(run_dirs, row)
    base = row["base_ref"]
    head = inplace.head_ref(row)
    log = git_read(worktree, "log", "--format=%B%x00", f"{base}..{head}") if base else None
    own = bead_id or row["bead_id"]
    ids = [b for b in (own, *_implements_beads(row)) if b]
    return list(dict.fromkeys([*ids, *_trailer_beads(log.split("\0") if log else [])]))


async def close_beads(db, row, bd_cwd: str | None, run_dirs, *, by_hand: bool = False) -> None:
    """Close `row['bead_id']`, every id in `row['implements_beads']`, and every id
    a `Fixes`/`Closes` trailer on the item's own commits names -- but only when
    the item's change carries them (Kraft-iaou3).

    A chain running to its end is not evidence on its own: two P1s once read
    "closed" with no code behind them, and the next work was planned on top.
    The evidence is the item's own branch changing something besides its own
    attachments (`base_ref..HEAD`, read from the row as it is *now* -- a
    rebase mid-walk moves `base_ref`, and the stale one would count the base's
    commits as the item's), or a member's merge request having merged. Without
    it the beads stay open and a `beads_left_open` event says why: a bead left
    open is found, a bead wrongly closed is not. `by_hand` is a person
    completing the item and asking for the close (Ruling 167) -- they have said
    where the work landed, so nothing here second-guesses it.

    An item filed while bd was down has no `bead_id` (Kraft-7gy); this backfills
    one via a late `beads.intake` first, rather than leaving it untracked
    forever (Kraft-dr3n) -- and persists it to the row, same as if intake had
    filed it originally. Each id's failure is logged, not raised -- one bad bead
    must not stop the others from closing, same as the single-bead path before.
    """
    row = db.read(
        lambda c: c.execute("SELECT * FROM work_items WHERE id = ?", (row["id"],)).fetchone()
    )
    cwd = row["bead_cwd"] or bd_cwd
    bead_id = row["bead_id"]
    if bead_id is None:
        try:
            bead_id = await beads.intake(row["title"], description=row["description"], cwd=cwd)
        except Exception as exc:  # noqa: BLE001 -- any bd failure degrades, same as intake
            logger.warning("late bead intake failed for %r: %r", row["title"], exc)
        else:
            await db.write(lambda c: store.set_bead_id(c, row["id"], bead_id))
    # `git_read` never raises, so a worktree already cleaned up, or a row with no
    # `base_ref`, reads as no change at all.
    base = row["base_ref"]
    worktree = inplace.item_folder(run_dirs, row)
    changed = (
        git_read(worktree, "diff", "--name-only", base, inplace.head_ref(row)) if base else None
    )
    ids = named_beads(row, run_dirs, bead_id)
    if not by_hand and not _carries_a_change(db, row, changed):
        if ids:
            reason = (
                "the item completed without changing anything but its own attachments, "
                "and no member merge request merged; close them by hand once the work lands"
            )
            logger.warning("beads left open for %s: %s", row["id"], reason)
            await db.write(
                lambda c: events.append(
                    c, row["id"], ChainEvent.BEADS_LEFT_OPEN, {"beads": ids, "reason": reason}
                )
            )
        return
    for one in ids:
        try:
            await beads.complete(one, cwd=cwd)
        except Exception as exc:  # noqa: BLE001
            logger.warning("bead close failed for %s: %r", one, exc)


async def settle_beads_on_abandon(
    row, bd_cwd: str | None, reason: str | None, *, ended: str = "abandoned"
) -> None:
    """Abandoning or cancelling (`ended` says which) is not finishing: the bead
    intake filed for the item is closed with the reason, and the beads it
    implements stay open with a note saying why the item was dropped. A failure is
    logged, never raised -- one bad bead must not fail the abandon, nor stop the
    others."""
    cwd = row["bead_cwd"] or bd_cwd
    why = f"{ended}: {reason}" if reason else ended
    if row["bead_id"]:
        try:
            await beads.complete(row["bead_id"], cwd=cwd, reason=why)
        except Exception as exc:  # noqa: BLE001
            logger.warning("bead close failed for %s: %r", row["bead_id"], exc)
    for one in _implements_beads(row):
        try:
            await beads.annotate(one, f"Kraft work item {row['id']} was {why}", cwd=cwd)
        except Exception as exc:  # noqa: BLE001
            logger.warning("bead note failed for %s: %r", one, exc)


def _carries_a_change(db, row, changed: str | None) -> bool:
    """Whether the item's branch changed a path that is not one of its own
    attachments, or one of its member repos' merge requests merged."""
    attached = {a["path"] for a in attachments_of(row)}
    if set((changed or "").splitlines()) - attached:
        return True
    return any(r["state"] == "merged" for r in db.read(lambda c: store.repos_for(c, row["id"])))
