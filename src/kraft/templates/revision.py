"""Plan-driven chain revision (Kraft-oydes, Ruling 208).

A `revise_chain` agent reads the approved spec and plan and writes a
`chain_revision` artifact: a *change set* against the nodes that have not run
yet, never a whole new tail. The pre-V1 splice replaced the tail wholesale and
lost what the reviewer did not re-emit (`on_failure`, gates: Kraft-eod0,
Kraft-gnn1); a change set cannot drop what it does not name.

* `ChangeSet` -- the one strict shape the artifact's body holds (`parse`).
* `revise` -- the change set applied to a materialized chain, validated by the
  same model intake uses; an invalid one raises and never reaches the chain.
* `diff` -- what the revision changed, node by node, for the gate and the
  `chain_revised` event.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Iterable
from dataclasses import replace
from difflib import SequenceMatcher
from pathlib import Path

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictFloat,
    StrictInt,
    StrictStr,
    ValidationError,
    model_validator,
)

from kraft.policy import FROZEN, PolicyError
from kraft.templates import slicing as slicing_mod
from kraft.templates.environment import Identifier, QualifiedIdentifier
from kraft.templates.library import TemplateLibrary, TemplateLibraryError
from kraft.templates.models import (
    PATH_SEPARATOR,
    Chain,
    ExecNode,
    ForgeAction,
    ForgeTask,
    GateNode,
    MaterializedChain,
    RecoveryPlan,
    ResolvedChain,
    ResolvedNode,
    first_error,
)
from kraft.templates.retry import RetryOverrideError, validate_retry_override
from kraft.templates.slicing import SliceChange, SlicingInput

logger = logging.getLogger(__name__)

#: The artifact kind a `revise_chain` task produces and a revision gate shows.
CHAIN_REVISION = "chain_revision"

_STRICT = ConfigDict(strict=True, extra="forbid")


class RevisionError(ValueError):
    """A chain revision that cannot be read, or cannot be applied: the reason is
    the message, written for the person at the gate."""


class _Change(BaseModel):
    model_config = _STRICT

    #: The line of the spec or plan that asks for this change. Required: a
    #: change with no stated evidence makes the gate decorative.
    evidence: StrictStr = Field(min_length=1)


class AddedTask(BaseModel):
    """A task of an added node: a library task by name, local or an add-on's
    (`<namespace>:<name>`), and nothing else, so a revision can only run work
    an administrator wrote or accepted."""

    model_config = _STRICT

    id: Identifier
    extends: QualifiedIdentifier


class AddedStep(BaseModel):
    model_config = _STRICT

    id: Identifier
    tasks: list[AddedTask] = Field(min_length=1)


class AddedNode(BaseModel):
    """An execution node built from library components only, local or an
    add-on's (`<namespace>:<name>`): a library node (`extends`), or
    `tasks`/`steps` of library tasks. Its own ids stay bare."""

    model_config = _STRICT

    id: Identifier
    extends: QualifiedIdentifier | None = None
    tasks: list[AddedTask] | None = None
    steps: list[AddedStep] | None = None

    @model_validator(mode="after")
    def _one_shape(self) -> AddedNode:
        shapes = [n for n in ("extends", "tasks", "steps") if getattr(self, n) is not None]
        if len(shapes) != 1:
            raise ValueError(
                f"an added node declares exactly one of extends, tasks or steps, not {shapes}"
            )
        return self

    def authored(self) -> dict:
        """The node as a chain file would write it. Always `kind: exec`: a
        library gate extended here is refused as a kind change, so a revision
        never adds a gate either."""
        return {**self.model_dump(exclude_none=True), "kind": "exec"}


class Skip(_Change):
    node: Identifier


class Add(_Change):
    #: The node the added one runs right after: the revision's own gate, or a
    #: node after it.
    after: Identifier
    node: AddedNode


class Override(_Change):
    """What a revision may set at one canonical path: an agent task's `model`
    and `effort`, and the operational policy values -- bounded, when applied,
    by the administrator maxima and every enclosing scope's cap, exactly as a
    retry's override is. No safety field (tools, sandbox) and no harness: a
    revision decides how much effort the work gets, not what it may touch."""

    model: StrictStr | None = None
    effort: StrictStr | None = None
    timeout_minutes: StrictInt | None = None
    max_attempts: StrictInt | None = None
    reply_cap_per_thread: StrictInt | None = None
    reply_rounds_per_head: StrictInt | None = None
    reply_timeout_minutes: StrictInt | None = None
    time_cap_minutes: StrictInt | None = None
    total_time_cap_minutes: StrictInt | None = None
    token_budget: StrictInt | None = None
    budget_usd: StrictFloat | StrictInt | None = None

    @model_validator(mode="after")
    def _sets_something(self) -> Override:
        if not self.task_config() and not self.policy():
            raise ValueError("an override that sets nothing")
        return self

    def task_config(self) -> dict:
        return {k: v for k in ("model", "effort") if (v := getattr(self, k)) is not None}

    def policy(self) -> dict:
        fields = self.model_dump(exclude_none=True)
        return {k: v for k, v in fields.items() if k not in ("model", "effort", "evidence")}


class ChangeSet(BaseModel):
    """What a `chain_revision` artifact proposes. Empty -- a rationale and no
    change -- is the common, correct answer, and advances without a human."""

    model_config = _STRICT

    rationale: StrictStr = Field(min_length=1)
    skip: list[Skip] = Field(default_factory=list)
    add: list[Add] = Field(default_factory=list)
    #: Keyed by canonical path (`node` or `node.step.task`).
    overrides: dict[str, Override] = Field(default_factory=dict)
    #: Slicing the implementation span into child items (`templates.slicing`).
    #: Kraft adds it (`with_slicing`) from a plan's `## Slices` section; an
    #: artifact that carries one is refused at `parse`.
    slice: SliceChange | None = None
    #: The id of a slice group the chain already holds, taken out before
    #: anything else applies: revision running again after a rewind to the
    #: plan rebuilds the group (`slice`) or leaves it out. Kraft's too.
    unslice: Identifier | None = None

    @property
    def empty(self) -> bool:
        return not (self.skip or self.add or self.overrides or self.slice or self.unslice)


#: The whole body after the front matter: one ```json fence, only whitespace
#: around it. Anything the human should read goes inside, in `rationale` and
#: each change's `evidence`.
_BODY = re.compile(r"\A\s*```json\n(.*)\n```\s*\Z", re.DOTALL)


def _refuse_duplicates(pairs: list[tuple[str, object]]) -> dict:
    keys = [k for k, _ in pairs]
    if len(set(keys)) != len(keys):
        twice = next(k for k in keys if keys.count(k) > 1)
        raise ValueError(f"key {twice!r} appears twice")
    return dict(pairs)


def parse(text: str) -> ChangeSet:
    """The change set in a `chain_revision` artifact, read strictly: the whole
    body is one fenced JSON object and nothing else, every key is known, and
    no key appears twice. Raises `RevisionError` naming what is wrong."""
    from kraft.index.ingest import split_front_matter

    _, body = split_front_matter(text)
    match = _BODY.match(body)
    if match is None:
        raise RevisionError("the body must be exactly one ```json fenced block and nothing else")
    try:
        data = json.loads(match[1], object_pairs_hook=_refuse_duplicates)
    except (ValueError, RecursionError) as exc:  # a worker can nest past the parser
        raise RevisionError(f"the change set is not JSON: {exc}") from exc
    try:
        changes = ChangeSet.model_validate(data)
    except ValidationError as exc:
        raise RevisionError(f"the change set is not valid: {first_error(exc)}") from exc
    for key in ("slice", "unslice"):
        if getattr(changes, key) is not None:
            raise RevisionError(
                f"the change set may not declare {key}: Kraft slices a plan that has a "
                "## Slices section, and the agent never shapes it"
            )
    return changes


def unchanged(
    worktree: Path,
    rel: str,
    *,
    chain: MaterializedChain | None = None,
    slicing: SlicingInput | None = None,
    at: str | None = None,
) -> str | None:
    """The rationale of the change set at `rel` in `worktree` when it proposes
    no change, or None: no file, one that does not read, or one proposing a
    change -- each of which a person at the gate has to see. Read the way the
    gate's own artifact is (`read_worktree_file`: contained, no symlink). With
    `slicing`, a plan that slices makes the set non-empty, so the gate asks."""
    from kraft.worker.worktree_read import read_worktree_file

    read, _ = read_worktree_file(worktree, rel, _MAX_BYTES)
    if read is None:
        return None
    try:
        changes = parse(read.text)
    except RevisionError:
        return None
    if slicing is not None and chain is not None:
        changes = slicing_mod.with_slicing(changes, chain, slicing, at=at)
    return changes.rationale if changes.empty else None


#: More than any change set a person could review at a gate; a larger file is
#: cut off, fails to parse, and so reaches a person.
_MAX_BYTES = 1_000_000


def revise(
    chain: MaterializedChain,
    changes: ChangeSet,
    *,
    at: str | None,
    library: TemplateLibrary | None,
    repo_id: str | None = None,
) -> MaterializedChain:
    """`chain` with `changes` applied, or `RevisionError` naming why not.

    Only the nodes after `at` -- the node the item stands on: a revision's own
    gate when it is approved, or wherever an item draft is applied -- may
    change: everything at or before it has run. `None`, an item that has not
    started, freezes nothing. A gate never changes, whatever its position.
    Every added node comes out of `library` by `extends`, and the result is
    re-validated whole, by the model intake uses: `Chain`'s own rules (unique
    ids, backward reject and restart targets, nothing published before the
    final gate), each override through the retry override's bounds
    (`validate_retry_override`: the ratchet, the maxima, a cap under its
    parent's), and every scope under the item's own policy (`check_scopes`).
    So an invalid change set never reaches the chain: nothing here writes
    anything.

    `repo_id` is the item's repository (a workspace's root): an added node may
    come from that repository's repo library and no other. None, no
    repository, puts every repo library out of reach; add-ons are never
    scoped.
    """
    if changes.empty:
        return chain
    ids = [n.id for n in chain.chain.nodes]
    if at is not None and at not in ids:
        raise RevisionError(f"this chain has no node {at!r}")
    frozen = set(ids[: ids.index(at) + 1]) if at is not None else set()
    if changes.unslice is not None:
        # First, so every other change reads the chain the way its author was
        # shown it (`context_note`): without the group.
        if changes.unslice in frozen:
            raise RevisionError(
                f"unslice: {changes.unslice!r} is at or before {at!r} and has already run"
            )
        try:
            chain = slicing_mod.unsliced(chain, changes.unslice)
        except ValueError as exc:
            reason = first_error(exc) if isinstance(exc, ValidationError) else str(exc)
            raise RevisionError(f"unslice: {reason}") from exc
        ids = [n.id for n in chain.chain.nodes]

    def open_node(nodes: tuple[ResolvedNode, ...], id: str, what: str) -> ResolvedNode:
        node = next((n for n in nodes if n.id == id), None)
        if node is None:
            raise RevisionError(f"{what}: this chain has no node {id!r}")
        if id in frozen:
            raise RevisionError(
                f"{what}: {id!r} is at or before {at!r} and has already run; "
                "a revision changes only the nodes after it"
            )
        if isinstance(node.node, GateNode):
            raise RevisionError(
                f"{what}: {id!r} is a gate, which a revision never skips or changes"
            )
        return node

    skipped = set()
    for skip in changes.skip:
        node = open_node(chain.chain.nodes, skip.node, f"skip {skip.node}")
        if not node.node.skippable:
            raise RevisionError(f"skip {skip.node}: {skip.node!r} is not skippable")
        if _lands(node):
            raise RevisionError(
                f"skip {skip.node}: {skip.node!r} is part of the merge request's life (opening, "
                "describing, syncing, readying, merging it or waiting on its checks), which a "
                "revision never removes"
            )
        skipped.add(skip.node)
    after: dict[str, list] = {}
    steering = chain.chain.steering
    addons = chain.chain.addons
    if changes.add:
        added, added_steering, added_addons = _added_nodes(
            changes.add, _pinned(library, chain, repo_id), repo_id, pinned=addons or {}
        )
        # An add-on the item had not touched yet is pinned now, at the lock's version.
        addons = {**(added_addons or {}), **(addons or {})} or None
        for add, node in zip(changes.add, added, strict=True):
            # Right after the revision's own gate is the earliest a node can run.
            if add.after not in ids:
                raise RevisionError(f"add {add.node.id}: this chain has no node {add.after!r}")
            if add.after in frozen and add.after != at:
                raise RevisionError(
                    f"add {add.node.id}: {add.after!r} is before {at!r} and has already run; "
                    "a revision adds nodes only after it"
                )
            if add.after in skipped:
                raise RevisionError(
                    f"add {add.node.id}: it follows {add.after!r}, which is skipped"
                )
            after.setdefault(add.after, []).append(node)
        if added_steering:
            steering = {**added_steering, **(steering or {})}
    nodes = []
    for node in chain.chain.chain.nodes:
        if node.id not in skipped:
            nodes.append(node)
        nodes += after.get(node.id, [])
    try:
        # Read back leniently (`FROZEN`): the nodes already in it were validated
        # when it was filed, and the added ones just were. Not as a stored
        # snapshot (`STORED_SNAPSHOT`): the chain rules hold for what it adds.
        authored = Chain.model_validate_json(
            chain.chain.chain.model_copy(update={"nodes": nodes}).model_dump_json(),
            context=FROZEN,
        )
    except ValidationError as exc:
        raise RevisionError(f"the revised chain does not validate: {first_error(exc)}") from exc
    revised = replace(
        chain,
        chain=ResolvedChain.from_chain(authored, steering=steering, addons=addons),
    )
    for path, override in changes.overrides.items():
        open_node(revised.chain.nodes, path.split(PATH_SEPARATOR)[0], f"override {path}")
        try:
            revised = validate_retry_override(
                revised, path, task_config=override.task_config(), policy=override.policy()
            ).chain
        except RetryOverrideError as exc:
            raise RevisionError(f"override {path}: {exc}") from exc
    if changes.slice is not None:
        revised = _sliced(revised, changes.slice, _pinned(library, chain, repo_id))
    try:
        for base in (revised.policy, *revised.repository_policies.values()):
            revised.chain.check_scopes(base, revised.item_policy)
    except PolicyError as exc:
        raise RevisionError(f"the revised chain's policy does not resolve: {exc}") from exc
    if chain.untrimmed is not None:
        # The chain before its attachment trim (Kraft-s7c04.29) gets the same
        # change set: a revision is not a trim, so the one invariant that copy
        # keeps -- it is this chain with the trimmed nodes back -- still holds.
        # Only nodes before the revision gate are ever trimmed, and a
        # revision touches none of those, so it applies there unchanged.
        whole = replace(
            chain,
            chain=ResolvedChain.from_chain(
                chain.untrimmed, steering=chain.chain.steering, addons=chain.chain.addons
            ),
            untrimmed=None,
        )
        revised = replace(
            revised,
            untrimmed=revise(whole, changes, at=at, library=library, repo_id=repo_id).chain.chain,
        )
    return revised


def _sliced(
    chain: MaterializedChain, change: SliceChange, library: TemplateLibrary | None
) -> MaterializedChain:
    """`chain` with the slicing `change` applied, validated whole as a revision
    is: by `Chain`'s rules under the frozen context. The group's join conflict
    handler comes out of `library`, pinning what it reads as an added node does."""
    authored = chain.chain.chain
    steering, addons = chain.chain.steering, chain.chain.addons
    try:
        handler, read = slicing_mod.join_conflict_handler(library, addons or {})
    except TemplateLibraryError as exc:
        raise RevisionError(f"slice: {slicing_mod.JOIN_HANDLER}: {exc}") from exc
    if read is not None:
        steering = {**(read.steering or {}), **(steering or {})} or None
        addons = {**(read.addons or {}), **(addons or {})} or None
    try:
        nodes = slicing_mod.apply(list(authored.nodes), change, handler)
        checked = Chain.model_validate_json(
            authored.model_copy(update={"nodes": nodes}).model_dump_json(), context=FROZEN
        )
    except ValueError as exc:  # a ValidationError is one
        reason = first_error(exc) if isinstance(exc, ValidationError) else str(exc)
        raise RevisionError(f"slice: {reason}") from exc
    return replace(
        chain,
        chain=ResolvedChain.from_chain(checked, steering=steering, addons=addons),
    )


#: The artifact a merge request's title, body and labels come from
#: (`forge.mr.read_mr_meta`).
_MR_META = "mr_meta"


def _lands(node: ResolvedNode) -> bool:
    """Whether `node` does part of the work of landing the change (Kraft-eh5as):
    any forge task -- open, sync, ready, merge, or a wait on CI, review or
    approval, but not a wait for a pipeline by id (`ci.pipeline`), which lands
    nothing -- or the description the merge request opens with. Keyed on what
    the node runs, never its id, so a custom chain's own names are held too.
    Every step container counts, recovery included (Kraft-8cu5r): unlike
    `ResolvedNode.produces`, which names what a node is for, this asks whether
    skipping it could drop landing work, and a node that syncs its merge
    request only when it fails still does that work.
    A skip would let an item "complete" with nothing landed."""
    return any(
        (isinstance(t.task, ForgeTask) and t.task.target is not ForgeAction.CI_PIPELINE)
        or getattr(t.task, "produces", None) == _MR_META
        for step in node.steps_in()
        for t in step.tasks
    )


def _pinned(
    library: TemplateLibrary | None, chain: MaterializedChain, repo_id: str | None
) -> TemplateLibrary | None:
    """`library` as this item reads it: the add-on versions its snapshot
    pinned in place of the lock's, so an added node resolves against what the
    item runs on, and every repo library but `repo_id`'s left out. An add-on
    it has not touched yet is taken from the lock."""
    if library is None:
        return None
    from kraft.addons import load

    pins = chain.chain.addons or {}
    if pins:
        config_dir = library.library_path.parent if library.library_path else None
        addons = load.for_item(pins, config_dir, repo_id=repo_id)
    else:
        addons = tuple(library.addons)
    seen = load.scoped(addons, repo_id, keep=pins)
    if not pins and seen == addons:
        return library
    return library.with_addons(seen)


#: The library task a retry hands a rebase conflict to when the node it
#: starts at declares no `on_base_changed.on_conflict` of its own.
REBASE_HANDLER = "resolve_rebase_conflict"


def rebase_conflict_handler(
    library: TemplateLibrary | None, chain: MaterializedChain, repo_id: str | None
) -> RecoveryPlan | None:
    """`REBASE_HANDLER` resolved out of `library` as this item reads it
    (`_pinned`), or None when there is no library, no such task, or it does not
    resolve. Raises nothing: a retry without it stops for a person as before."""
    try:
        plan, _read = slicing_mod.library_handler(
            _pinned(library, chain, repo_id), chain.chain.addons or {}, REBASE_HANDLER
        )
    except TemplateLibraryError as exc:
        logger.warning(
            "%s does not resolve, a retry's conflict waits for a person: %s", REBASE_HANDLER, exc
        )
        return None
    return plan


def fallback_resolver_node(chain: MaterializedChain, path: str) -> ResolvedNode | None:
    """The node a retry's library resolver ran as the `on_conflict` of, when
    `path` is one of that resolver's tasks, or None. It is in no snapshot
    (`walk._with_fallback_handler`), so a reader that looks a session's path
    up in the chain asks here before treating the path as unknown. Only the
    exact shape `<node>.on_base_changed.on_conflict.main.<task>`, on a node that
    declares no `on_conflict` of its own: a declared one's tasks are in the
    snapshot. Whether such a task exists is the caller's to confirm."""
    parts = path.split(PATH_SEPARATOR)
    if len(parts) != 5 or parts[1:4] != ["on_base_changed", "on_conflict", "main"]:
        return None
    node = next((n for n in chain.chain.nodes if n.id == parts[0]), None)
    if node is None or not isinstance(node.node, ExecNode) or node.on_conflict:
        return None
    return node


def _added_nodes(
    adds: list[Add],
    library: TemplateLibrary | None,
    repo_id: str | None,
    *,
    pinned: Iterable[str] = (),
) -> tuple[list[ExecNode], dict[str, str] | None, dict | None]:
    """Each added node expanded out of `library`, by the resolution a chain
    file gets (`TemplateLibrary.resolve_chain`: `extends`, steering, skills, a
    node agreeing on what it produces), with the steering text it selects.
    `pinned` is the namespaces the item already pinned, never refused here."""
    if library is None:
        raise RevisionError("adding a node needs the template library, and none is loaded")
    try:
        candidate, id = library.with_chain(
            Path(f"{CHAIN_REVISION}.yaml"),
            {"id": CHAIN_REVISION, "nodes": [add.node.authored() for add in adds]},
        )
        # Strict: an add-on the node reads that is left out by a fault (its
        # tree mixes versions with the item's pins, its store was edited) is
        # refused here, not left unpinned to stop the launch. One the item
        # already pinned stays pinned, whatever its store: the launch
        # restores it.
        resolved = candidate.resolve_chain(id, strict_pins=True, pinned=pinned)
    except TemplateLibraryError as exc:
        raise RevisionError(f"add: {exc}") from exc
    from kraft.addons import load

    if why := load.scope_problem(resolved.addons, repo_id):
        raise RevisionError(f"add: {why}")
    return [n.node for n in resolved.nodes], resolved.steering, resolved.addons


def _fields(node: ResolvedNode) -> dict[str, dict]:
    """Each scope of `node` a revision can set -- the node's own policy, and
    every task -- flattened to `path.field` keys."""

    def flat(value: object, prefix: str) -> dict:
        if not isinstance(value, dict):
            return {prefix: value}
        return {k: v for key, sub in value.items() for k, v in flat(sub, f"{prefix}.{key}").items()}

    own = node.own
    policy = own.model_dump(mode="json", exclude_none=True) if own else {}
    found = flat({"policy": policy}, node.id) if policy else {}
    for task in node.tasks():
        found |= flat(task.task.model_dump(mode="json", exclude_none=True), task.path)
    return found


def diff(before: ResolvedChain, after: ResolvedChain) -> list[str]:
    """The revision as lines: every node in order, `- ` for one skipped and
    `+ ` for one added, and under a kept node a `~ path.field: old -> new` line
    for each value an override changed."""
    old, new = [n.id for n in before.nodes], [n.id for n in after.nodes]
    by_old, by_new = {n.id: n for n in before.nodes}, {n.id: n for n in after.nodes}
    lines = []
    for tag, i1, i2, j1, j2 in SequenceMatcher(a=old, b=new, autojunk=False).get_opcodes():
        if tag != "equal":
            lines += [f"- {id}" for id in old[i1:i2]] + [f"+ {id}" for id in new[j1:j2]]
            continue
        for id in old[i1:i2]:
            lines.append(f"  {id}")
            was, now = _fields(by_old[id]), _fields(by_new[id])
            lines += [
                f"~ {key}: {was.get(key)!r} -> {now.get(key)!r}"
                for key in sorted(was.keys() | now.keys())
                if was.get(key) != now.get(key)
            ]
    return lines


#: What a person does with a proposal that cannot be applied.
_REJECT = "Approving it is refused; reject it back to the node that wrote it, with this reason."


def _source(node: AddedNode) -> str:
    """`, from ...` naming the library components an added node is built
    from, as authored: its `extends`, or each of its tasks', in order and
    without repeats. Empty for a node that names none."""
    if node.extends is not None:
        names = [node.extends]
    else:
        tasks = node.tasks or [t for step in node.steps or [] for t in step.tasks]
        names = list(dict.fromkeys(t.extends for t in tasks))
    return f", from {', '.join(f'`{name}`' for name in names)}" if names else ""


def render(
    text: str,
    chain: MaterializedChain,
    gate: str,
    library: TemplateLibrary | None,
    repo_id: str | None = None,
    slicing: SlicingInput | None = None,
) -> tuple[str, MaterializedChain | None]:
    """The gate's document for a person, and the revised chain it shows (None
    when it shows none): the rationale, each change with its evidence, every
    added node as it will run (resolved out of `library` now), then the diff --
    or, when the proposal cannot be read or applied, why not, which is also
    what the approval would refuse with."""
    try:
        changes = parse(text)
    except RevisionError as exc:
        return f"# Chain revision\n\n## Cannot be read\n\n**{exc}**\n\n{_REJECT}\n", None
    if slicing is not None:
        changes = slicing_mod.with_slicing(changes, chain, slicing, at=gate)
    lines = ["# Chain revision", "", changes.rationale, "", "## Changes", ""]
    lines += [f"- skip `{s.node}` -- {s.evidence}" for s in changes.skip]
    lines += [
        f"- add `{a.node.id}` after `{a.after}`{_source(a.node)} -- {a.evidence}"
        for a in changes.add
    ]
    lines += [
        f"- set {', '.join(f'{k}={v}' for k, v in {**o.task_config(), **o.policy()}.items())} "
        f"on `{path}` -- {o.evidence}"
        for path, o in changes.overrides.items()
    ]
    if changes.unslice is not None:
        lines.append(
            f"- take out the slice group `{changes.unslice}` the chain holds now, its nodes back "
            "in their place; the plan as it stands decides the slices again"
        )
    if changes.slice is not None:
        s = changes.slice
        lines.append(
            f"- slice `{', '.join(s.body)}` into {s.slices} child items, one per slice of the "
            f"plan's ## Slices section; the group is `{s.group}`, and "
            f"`{', '.join(n for n in s.body if n not in s.unforked)}` runs again on the "
            "combined code after it"
        )
    if changes.empty:
        lines.append("None: the chain stays as it is.")
    try:
        revised = revise(chain, changes, at=gate, library=library, repo_id=repo_id)
    except RevisionError as exc:
        return "\n".join(
            [*lines, "", "## Cannot be applied", "", f"**{exc}**", "", _REJECT, ""]
        ), None
    added = {a.node.id for a in changes.add}
    for node in revised.chain.nodes:
        if node.id in added:
            authored = node.node.model_dump(mode="json", exclude_none=True, exclude_defaults=True)
            lines += ["", f"### `{node.id}`, as it will run", "", "```json"]
            lines += [json.dumps(authored, indent=1), "```"]
    lines += ["", "## Diff", "", "```diff", *diff(chain.chain, revised.chain), "```", ""]
    return "\n".join(lines), revised


def digest(revised: MaterializedChain) -> str:
    """What a person approving a revision was shown, as one value: the whole
    revised chain, added nodes resolved (Kraft-ze1yj). The diff alone would not
    do -- it names an added node without what it runs."""
    return hashlib.sha256(revised.to_json().encode()).hexdigest()


def artifact_digest(
    chain: MaterializedChain,
    gate: str,
    text: str,
    *,
    library: TemplateLibrary | None = None,
    repo_id: str | None = None,
    slicing: SlicingInput | None = None,
) -> str | None:
    """What `gate`'s chain-revision artifact currently resolves to, or None
    when it cannot be parsed or applied, or resolves to no change -- an
    unresolvable or empty proposal binds nothing, the same as `_revise`'s own
    approval check (`kraft.api.routes.gates`).

    The same three functions that check, applies whole (`parse`, `revise`,
    `digest`), exposed so a reader of the artifact *before* approval -- an
    agent's own gate review (Kraft-rndd1) -- can bind its verdict to exactly
    what it read, the way a person's approval already binds to what `GET
    .../artifact` rendered for them.
    """
    try:
        changes = parse(text)
        if slicing is not None:
            changes = slicing_mod.with_slicing(changes, chain, slicing, at=gate)
        revised = revise(chain, changes, at=gate, library=library, repo_id=repo_id)
    except RevisionError:
        return None
    if revised is chain:
        return None
    return digest(revised)


class StaleRevision(RevisionError):
    """The revision would apply something other than what its gate showed: the
    library changed between the two (Kraft-ze1yj)."""


def context_note(chain: MaterializedChain | None, node_id: str) -> str:
    """What a task producing a `chain_revision` is shown beyond its prompt: the
    nodes it may change, as authored, and where the frozen part ends -- at the
    first revision gate after `node_id`, the node it runs in."""
    if chain is None:
        return ""
    if (group := slicing_mod.group_after(chain, node_id)) is not None:
        # Running again after a rewind to the plan: the change set applies to
        # the chain with the group taken out (`ChangeSet.unslice`), so that is
        # the chain shown. A group that cannot come out raises, as `revise` does.
        chain = slicing_mod.unsliced(chain, group)
    nodes = chain.chain.nodes
    here = next((i for i, n in enumerate(nodes) if n.id == node_id), 0)
    gate = next(
        (
            i
            for i, n in enumerate(nodes[here:], here)
            if isinstance(n.node, GateNode) and n.node.artifact == CHAIN_REVISION
        ),
        here,
    )
    tail = [
        {
            "node": n.node.model_dump(mode="json", exclude_none=True, exclude_defaults=True),
            "task_paths": [t.path for t in n.tasks()],
        }
        for n in nodes[gate + 1 :]
    ]
    return (
        f"\n\nThe nodes up to and including `{nodes[gate].id}` have run or are running, and a "
        "revision may not change them. The nodes after it, which it may change, as authored:\n"
        f"```json\n{json.dumps(tail, indent=1)}\n```\n"
    )
