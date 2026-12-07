"""What an install or update of one add-on would change, said before anything
is written.

A review compares the candidate's files with the locked store's (or with
nothing, on install). It leads with **reach**: what can change how far a run
goes, which is also what `auto_update` holds for a person. The rest is
**content**. Each resolved chain is flattened to `path -> value` facts keyed
by component ids, so a diff is a diff of facts and a new field in the chain
schema shows up as content without a line of code here.
"""

from __future__ import annotations

import copy
import difflib
import json
import re
import tempfile
import unicodedata
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

import yaml

from kraft.addons import fetch, inherit, manifest
from kraft.addons.fetch import Extracted, write_scratch
from kraft.addons.load import InstalledAddon
from kraft.addons.update import LIMITS, as_installed
from kraft.config import bounded_yaml
from kraft.templates.library import TemplateLibrary, TemplateLibraryError
from kraft.templates.models import lift_tasks

_MERGES = ("mr.merge", "mr.mark_ready")
_GATE_FIELDS = ("chain_finalized", "skippable", "reject_to", "artifact_required")
_ROUTE = ("harness", "model", "effort", "profile", "fallback")
_INPUTS = ("inputs",)
_NODE = re.compile(r"\.nodes\[([^\]]+)\]")


@dataclass(frozen=True)
class Review:
    """One add-on's change. `old_version` is None on an install."""

    addon_id: str
    old_version: str | None
    new_version: str
    #: What can change how far a run reaches. Any line here holds `auto_update`.
    reach: tuple[str, ...] = ()
    content: tuple[str, ...] = ()

    @property
    def changed(self) -> bool:
        return bool(self.reach or self.content) or self.old_version != self.new_version


def precedence(version: str) -> tuple:
    """A sort key for a SemVer 2.0.0 version without build metadata: a
    pre-release sorts below its own release, numeric identifiers below
    alphanumeric ones, and a longer pre-release above its own prefix."""
    core, _, pre = version.partition("-")
    numbers = tuple(int(part) for part in core.split("."))
    if not pre:
        return (numbers, (1,))
    identifiers = tuple(
        (0, int(part), "") if part.isdigit() else (1, 0, part) for part in pre.split(".")
    )
    return (numbers, (0, identifiers))


def escape(text: str) -> str:
    """`text` with every character a reader cannot see written out. Newline
    and tab are kept."""
    return "".join(
        f"\\u{{{ord(ch):04X}}}"
        if ch not in "\n\t" and unicodedata.category(ch) in ("Cc", "Cf")
        else ch
        for ch in text
    )


def render(review: Review) -> str:
    """The review as the terminal, `--check` and `--json` all print it."""
    was = f"{review.old_version} -> " if review.old_version else "new, "
    lines = [f"{review.addon_id} {was}{review.new_version}"]
    for title, entries in (("Reach", review.reach), ("Content", review.content)):
        if entries:
            lines.append(f"{title}:")
            lines += [f"  - {entry}" for entry in entries]
    if not review.changed:
        lines.append("  up to date")
    return escape("\n".join(lines))


@dataclass(frozen=True)
class Group:
    """The reviews one answer covers: a tree's moves in tree order, a named
    add-on's and those of the relatives its update takes alike, each a member
    with its own review. `pulled_in` says what else came with them."""

    reviews: tuple[Review, ...]
    pulled_in: tuple[str, ...] = ()

    @property
    def title(self) -> str:
        return escape(", ".join(r.addon_id for r in self.reviews))


def render_group(group: Group) -> str:
    """The group as the terminal and the console's dialog print it: the
    `pulled_in` lines, then each member's review. A group of one with nothing
    pulled in reads exactly as `render`."""
    lines = [*group.pulled_in, *(render(r) for r in group.reviews)]
    return escape("\n".join(lines))


def _flatten(value: object, at: str, out: dict[str, object], lists: dict[str, list[str]]) -> None:
    """Facts go to `out`; the order of each id-keyed list, which a fact keyed
    by id cannot show, goes to `lists`."""
    if isinstance(value, Mapping):
        for key, item in value.items():
            if key != "id":
                _flatten(item, f"{at}.{key}", out, lists)
    elif (
        isinstance(value, list)
        and value
        and all(isinstance(item, Mapping) and "id" in item for item in value)
    ):
        lists[at] = [str(item["id"]) for item in value]
        for item in value:
            _flatten(item, f"{at}[{item['id']}]", out, lists)
    elif (
        value is not None
        and value != {}
        and (value != [] or at.endswith((".fallback", ".reviewers")))
    ):
        # `fallback: []` says "none"; absent, the task takes its profile's.
        # `reviewers: []` likewise expects none, where absent defers to the repo.
        out[at] = value


def _yaml(extracted: Extracted, rel: str) -> dict:
    entry = extracted.files.get(rel)
    if entry is None:
        return {}
    try:
        data = bounded_yaml(entry[1].decode(), [20_000])
    except (ValueError, yaml.YAMLError):
        return {}
    return data if isinstance(data, dict) else {}


def _section(data: dict, name: str) -> dict:
    section = data.get(name)
    return section if isinstance(section, dict) else {}


@dataclass(frozen=True)
class _Facts:
    version: str
    requires: dict
    #: Every resolved chain, flattened; and each chain's gates in node order.
    chains: dict[str, object]
    lists: dict[str, list[str]]
    order: dict[str, list[tuple[str, str]]]
    components: dict[str, object]
    steering: dict[str, object]
    skills: dict[str, str]
    profiles: dict[str, object]
    #: Each ACP entry (`harnesses/<name>.yaml`) as written, by name.
    harnesses: dict[str, dict] = field(default_factory=dict)
    #: The add-on's own `remove:` entries that name nothing it inherits.
    stale: frozenset[str] = frozenset()


def _chain_facts(
    loaded: TemplateLibrary,
    chain_ids: Iterable[str],
    chains: dict[str, object],
    lists: dict[str, list[str]],
    order: dict[str, list[tuple[str, str]]],
) -> None:
    """Each of `chain_ids` that resolves in `loaded`, flattened into the three maps."""
    for chain_id in chain_ids:
        try:
            dumped = loaded.resolve_chain(chain_id).chain.model_dump(mode="json")
        except TemplateLibraryError:
            continue
        _flatten(dumped, chain_id, chains, lists)
        order[chain_id] = [(node["id"], node["kind"]) for node in dumped["nodes"]]


def _candidate(declared: object, name: str, root: Path) -> InstalledAddon:
    """The add-on whose `addon.json` says `declared`, as it would load from
    `root`: its parent named when the manifest reads."""
    try:
        found = manifest.addon(declared, manifest.ADDON_JSON)
    except manifest.ManifestError:
        return InstalledAddon(f"{name}@review", name, name, "", root)
    return as_installed(f"{name}@review", name, found, root)


def _facts(extracted: Extracted | None, ancestors: Sequence[InstalledAddon] = ()) -> _Facts:
    """What `extracted` declares and its chains resolve to. A child's chains
    resolve only with its `ancestors` (parent first) in place; only its own
    chains are read, not theirs."""
    if extracted is None:
        return _Facts("", {}, {}, {}, {}, {}, {}, {}, {}, {})
    declared = json.loads(extracted.files[manifest.ADDON_JSON][1])
    name = declared.get("name", "addon")
    # Compared in the `config:` form, so moving a forge key there is no change.
    library = copy.deepcopy(_yaml(extracted, "library.yaml"))
    lift_tasks(library)
    chains: dict[str, object] = {}
    lists: dict[str, list[str]] = {}
    order: dict[str, list[tuple[str, str]]] = {}
    stale: frozenset[str] = frozenset()
    with tempfile.TemporaryDirectory() as tmp:
        root = write_scratch(Path(tmp), extracted)
        addon = _candidate(declared, name, root)
        try:
            loaded = TemplateLibrary.from_mappings(
                {}, (), library_path=root / "local.yaml", addons=[*ancestors, addon]
            )
        except TemplateLibraryError:
            loaded = None  # lint refuses it; there is nothing to compare
        if loaded is not None:
            own = [c for c in loaded.chain_ids if c.startswith(f"{name}:")]
            _chain_facts(loaded, own, chains, lists, order)
            stale = frozenset(e for e in loaded.stale_removals if e.startswith(f"{name}: "))
    return _Facts(
        version=str(declared.get("version", "")),
        requires=declared.get("requires") if isinstance(declared.get("requires"), dict) else {},
        chains=chains,
        lists=lists,
        order=order,
        components={
            f"{section}.{key}": body
            for section in ("tasks", "steps", "nodes")
            for key, body in _section(library, section).items()
        },
        steering=_section(library, "steering"),
        skills={
            rel.split("/")[1]: data.decode()
            for rel, (_mode, data) in extracted.files.items()
            if rel.startswith("skills/")
        },
        profiles=_section(_yaml(extracted, "profiles.yaml"), "profiles"),
        harnesses={
            PurePosixPath(rel).stem: _yaml(extracted, rel)
            for rel in extracted.files
            if rel.startswith("harnesses/")
        },
        stale=stale,
    )


#: What a `remove:` section names, as a review says it.
_KINDS = {
    "chains": "chain",
    "tasks": "task",
    "steps": "step",
    "nodes": "node",
    "steering": "steering profile",
    "skills": "skill",
    "profiles": "agent profile",
}
if tuple(_KINDS) != inherit.REMOVABLE:
    raise RuntimeError("review._KINDS must name every section `remove:` may name, in order")


def _declared(extracted: Extracted) -> dict[str, frozenset[str]]:
    """The names `extracted`'s own files declare, for each removable section."""
    library = _yaml(extracted, "library.yaml")
    files = extracted.files
    return {
        "chains": frozenset(
            rel.removeprefix("chains/").removesuffix(".yaml")
            for rel in files
            if rel.startswith("chains/") and rel.endswith(".yaml")
        ),
        **{
            section: frozenset(_section(library, section))
            for section in ("tasks", "steps", "nodes", "steering")
        },
        "skills": frozenset(
            rel.split("/")[1] for rel in files if rel.startswith("skills/") and rel.count("/") > 1
        ),
        "profiles": frozenset(_section(_yaml(extracted, "profiles.yaml"), "profiles")),
    }


def _inherited(ancestors: Sequence[InstalledAddon]) -> dict[str, dict[str, str]]:
    """For each section, the names the parent's merged library has, each with
    the id of the ancestor that defines it: from the root down, a level drops
    what it removes and then adds what it declares."""
    if not ancestors:
        return {}
    declared: list[dict[str, frozenset[str]]] = []
    removed: list[dict[str, tuple[str, ...]]] = []
    for ancestor in ancestors:
        try:
            files = fetch.verify_store(ancestor.root)
            level = (
                _declared(files),
                inherit.removals(ancestor.root / "library.yaml", _yaml(files, "library.yaml")),
            )
        except (fetch.AddonRefused, fetch.FetchError, TemplateLibraryError):
            level = ({}, {})  # the store does not read; loading says why
        declared.append(level[0])
        removed.append(level[1])
    seen = inherit.Visible.build(ancestors, declared, removed).levels[0]
    ids = {a.namespace: a.id for a in ancestors}
    return {
        section: {name: ids[owner.partition(":")[0]] for name, owner in names.items()}
        for section, names in seen.items()
    }


def _parent_lines(was: Mapping[str, str], now: Mapping[str, str]) -> list[str]:
    """What a change of the `requires.addons` entry (parent id to range) says."""
    if was == now:
        return []
    (old_id, old_range), (new_id, new_range) = (
        next(iter(side.items()), (None, None)) for side in (was, now)
    )
    if old_id is None:
        return [f"now builds on {new_id} {new_range}"]
    if new_id is None:
        return [f"no longer builds on {old_id}"]
    if old_id == new_id:
        return [f"parent range: {old_id} {old_range} -> {new_range}"]
    return [f"parent changed: {old_id} {old_range} -> {new_id} {new_range}"]


def _how(old: object, new: object) -> str:
    if old is None:
        return f"set to {new!r}"
    if new is None:
        return f"removed (was {old!r})"
    return f"{old!r} -> {new!r}"


def _chain_change(
    path: str, old: object, new: object, was: _Facts, now: _Facts, names: Collection[str]
) -> tuple[str, str]:
    """`(section, line)` for one changed fact of a resolved chain. `names`:
    the namespaces under review, whose skills are their own."""
    where, _, last = path.rpartition(".")
    if ".auto_review" in path:
        return "reach", f"{where}: a gate's own agent review changed: {last} {_how(old, new)}"
    if last in _GATE_FIELDS:
        return "reach", f"{where}: {last} {_how(old, new)}"
    if last == "kind":
        if old == "gate":  # the fact changed, so `new` is not a gate
            return "reach", f"{where}: gate removed{'' if new is None else f', now {new}'}"
        return "content", f"{where}: {'removed' if new is None else f'added ({new})'}"
    if last == "target":
        chain_id = path.split(".nodes[", 1)[0]
        used = {
            v
            for p, v in was.chains.items()
            if p.startswith(f"{chain_id}.") and p.endswith(".target")
        }
        if new in _MERGES:
            node = _NODE.search(path)
            before = []
            for node_id, kind in now.order.get(chain_id, ()):
                if node is not None and node_id == node.group(1):
                    break
                before.append(kind)
            gated = "a gate comes before it" if "gate" in before else "NO gate comes before it"
            return "reach", f"{where}: {new} step {_how(old, new)}; {gated}"
        if new is not None and new not in used:
            return "reach", f"{where}: forge target {new!r}, which this chain did not use before"
        if new is None:
            # A wait for CI or for a person's approval is a forge step too.
            return "reach", f"{where}: forge step {old!r} removed"
        return "content", f"{where}: forge target {_how(old, new)}"
    if last == "read_only" and old and not new:
        return "reach", f"{where}: no longer read-only"
    if last == "scope" and old is not None:
        # `each_repository` runs the task once more per repository.
        return "reach", f"{where}: scope {_how(old, new)}"
    if (".policy." in path or ".fix_loop." in path) and last in LIMITS:
        if last == "deny_tools":
            dropped = sorted(set(old or ()) - set(new or ()))
            if dropped:
                return "reach", f"{where}: deny_tools no longer denies {dropped}"
            return "content", f"{where}: deny_tools {_how(old, new)}"
        lowered = isinstance(old, int | float) and isinstance(new, int | float) and new < old
        if lowered:
            return "content", f"{where}: {last} lowered, {_how(old, new)}"
        word = "removed" if new is None else "raised" if old is not None else "set"
        return "reach", f"{where}: limit {last} {word}, {_how(old, new)}"
    if last in _ROUTE:
        return "reach", f"{where}: {last} {_how(old, new)}"
    if last == "prompt":
        return "content", f"{where}: prompt {'new' if old is None else 'changed'}:\n{new or ''}"
    if last == "skill":
        qualifier = new.split(":", 1)[0] if isinstance(new, str) and ":" in new else None
        if qualifier not in (None, "kraft", *names):
            return "content", f"{where}: new plugin skill reference {new!r}, handed to the agent"
        return "content", f"{where}: skill {_how(old, new)}"
    if last == "reviewers":
        # Who the review wait reads decides whose feedback reaches the fix loop.
        # Said of the task, as before `reviewers` moved under `config`.
        return "reach", f"{where.removesuffix('.config')}: reviewers {_how(old, new)}"
    if last in _INPUTS or last == "steering":
        return "content", f"{where}: {last} {_how(old, new)}"
    return "content", f"{path}: {_how(old, new)}"


def _reordered(path: str, before: list[str], after: list[str]) -> tuple[str, str]:
    """`(section, line)` for an id-keyed list whose common entries changed
    order. A moved node runs its work on the other side of a gate or a merge,
    and a moved step on the other side of a wait or a check in its node; the
    tasks of one step run together."""
    section = "reach" if path.endswith((".nodes", ".steps")) else "content"
    return section, f"{path}: order changed, {before} -> {after}"


def _chain_diff(
    was: _Facts, now: _Facts, names: Collection[str], reach: list[str], content: list[str]
) -> None:
    """Every changed fact and every reordered list of the resolved chains."""
    for path in sorted(was.chains.keys() | now.chains.keys()):
        before, after = was.chains.get(path), now.chains.get(path)
        if before != after:
            section, line = _chain_change(path, before, after, was, now, names)
            (reach if section == "reach" else content).append(line)
    for path in sorted(was.lists.keys() & now.lists.keys()):
        common = set(was.lists[path]) & set(now.lists[path])
        before = [i for i in was.lists[path] if i in common]
        after = [i for i in now.lists[path] if i in common]
        if before != after:
            section, line = _reordered(path, before, after)
            (reach if section == "reach" else content).append(line)


def local_changes(
    before: TemplateLibrary | None,
    after: TemplateLibrary,
    namespace: str | Collection[str],
    *,
    extra: Collection[str] = (),
) -> tuple[list[str], list[str]]:
    """`(reach, content)` for the instance's own chains: what each one that
    resolves through the add-on under `namespace` (or the add-ons of a tree,
    under each of a collection) would run differently once `after` replaces
    `before`. A chain the add-on does not reach has no line. `extra`: other
    chains to diff the same way, a repo library's
    (`the-review-covers-repo-library-chains`)."""
    names = (namespace,) if isinstance(namespace, str) else tuple(namespace)
    sides = []
    for loaded in (before, after):
        facts = _Facts("", {}, {}, {}, {}, {}, {}, {}, {})
        if loaded is not None:
            local = [
                chain_id
                for chain_id in loaded.chain_ids
                if ":" not in chain_id or chain_id in extra
            ]
            _chain_facts(loaded, local, facts.chains, facts.lists, facts.order)
        sides.append(facts)
    reach: list[str] = []
    content: list[str] = []
    _chain_diff(sides[0], sides[1], names, reach, content)
    return reach, content


def _entry_lines(was: Mapping[str, dict], now: Mapping[str, dict]) -> list[str]:
    """A Reach line for every field of an ACP entry that is new, gone or
    changed: `tool_names` decides what the gate checks a call as,
    `asks_everything` whether the agent asks at all, `network.requires` where
    it may reach. An entry names no command, variable or credential
    (`addons.harnesses`)."""
    out = []
    for name in sorted(was.keys() | now.keys()):
        before, after = was.get(name), now.get(name)
        if after is None:
            out.append(f"ACP entry {name} removed")
            continue
        if before is None:
            out.append(f"ACP entry {name} added")
        # `id` is the file name and `kind` is always `acp`: neither says anything.
        for key in sorted(((before or {}).keys() | after.keys()) - {"id", "kind"}):
            old, new = (before or {}).get(key), after.get(key)
            if old != new:
                out.append(f"ACP entry {name} {key}: {_show(old)} -> {_show(new)}")
    return out


def _show(value: object) -> str:
    return "(none)" if value is None else json.dumps(value, sort_keys=True)


def review(
    addon_id: str,
    old: Extracted | None,
    new: Extracted,
    *,
    old_ancestors: Sequence[InstalledAddon] = (),
    new_ancestors: Sequence[InstalledAddon] = (),
) -> Review:
    """What replacing `old` (None on install) with `new` would change. A child
    add-on's chains resolve only through its parent: each side is read with
    that side's ancestors (parent first) in place, the installed tree for
    `old` and the one it would load in for `new`."""
    was, now = _facts(old, old_ancestors), _facts(new, new_ancestors)
    name = addon_id.split("@", 1)[0]
    reach: list[str] = []
    content: list[str] = []
    if old is not None:
        if precedence(now.version) < precedence(was.version):
            reach.append(f"downgrade: {was.version} -> {now.version}")
        if "-" in now.version and "-" not in was.version:
            reach.append(f"moves onto a pre-release: {now.version}")
        own = [{k: v for k, v in f.requires.items() if k != "addons"} for f in (was, now)]
        if own[0] != own[1]:
            reach.append(f"requires changed: {own[0]} -> {own[1]}")
        reach += _parent_lines(*(f.requires.get("addons") or {} for f in (was, now)))
        before, after = _inherited(old_ancestors), _inherited(new_ancestors)
        for section, names in _declared(new).items():
            offered, offered_before = after.get(section, {}), before.get(section, {})
            kind = _KINDS[section]
            reach += [
                f"its {kind} {declared} now overrides {offered[declared]}'s new {kind} {declared}"
                for declared in sorted(names)
                if declared in offered and declared not in offered_before
            ]
    _chain_diff(was, now, (name,), reach, content)
    for label, before_map, after_map in (
        ("component", was.components, now.components),
        ("steering", was.steering, now.steering),
        ("agent profile", was.profiles, now.profiles),
    ):
        for key in sorted(before_map.keys() | after_map.keys()):
            if before_map.get(key) != after_map.get(key):
                state = (
                    "added"
                    if key not in before_map
                    else "removed"
                    if key not in after_map
                    else "changed"
                )
                detail = f": {_how(before_map.get(key), after_map.get(key))}"
                # A task keeps `profile: fast` while what `fast` runs on changes.
                rerouted = label == "agent profile" and state == "changed"
                (reach if rerouted else content).append(
                    f"{label} {key} {state}{detail if label != 'component' else ''}"
                )
    reach += _entry_lines(was.harnesses, now.harnesses)
    content += [f"warning: {entry}; it does nothing" for entry in sorted(now.stale - was.stale)]
    for key in sorted(was.skills.keys() | now.skills.keys()):
        before_text, after_text = was.skills.get(key, ""), now.skills.get(key, "")
        if before_text != after_text:
            diff = "\n".join(
                difflib.unified_diff(
                    before_text.splitlines(),
                    after_text.splitlines(),
                    f"skills/{key}/SKILL.md (locked)",
                    f"skills/{key}/SKILL.md",
                    lineterm="",
                )
            )
            content.append(f"skill {key} changed:\n{diff}")
    return Review(
        addon_id=addon_id,
        old_version=was.version if old is not None else None,
        new_version=now.version,
        reach=tuple(reach),
        content=tuple(content),
    )


_ONE_NAME = re.compile(r"^warning: [^\s:]+: ")


def descendant_lines(
    addon_id: str,
    files: Extracted,
    before: Sequence[InstalledAddon],
    after: Sequence[InstalledAddon],
) -> tuple[list[str], list[str]]:
    """`(reach, content)` for an installed descendant `addon_id` whose own
    files `files` do not move while its ancestors do, from `before` to `after`
    (parent first): what its effective chains, the names it now shadows and
    its stale `remove:` entries would say in its own review, each line naming
    the descendant. They go in the review of the ancestor that moves."""
    said = review(addon_id, files, files, old_ancestors=before, new_ancestors=after)
    return (
        [f"{addon_id}: {line}" for line in said.reach],
        # A stale-remove warning already names the add-on after `warning: `.
        [f"{addon_id}: {_ONE_NAME.sub('warning: ', line)}" for line in said.content],
    )
