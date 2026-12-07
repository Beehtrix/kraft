"""Which harness profile and agent profile a task launches on, read live from
`harnesses.yaml` at every launch (`unavailable-selected-harness-needs-human`,
Kraft-ps1ao). Re-exported by `kraft.adapters.agent`, whose names these are."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING

from kraft import harness as _harness
from kraft.addons import load as addons_load
from kraft.paths import config_dir
from kraft.templates.environment import (
    HarnessProfile,
    HarnessProfileTable,
    TemplateEnvironmentError,
)

if TYPE_CHECKING:
    from kraft.policy import WorkItemPolicy


class HarnessUnavailable(Exception):
    """A task's `harness:` names no enabled profile this instance can launch
    (`unavailable-selected-harness-needs-human`). The message says why."""


class ProfileUnavailable(HarnessUnavailable):
    """A task's `profile:` names no agent profile, or one that cannot run on
    its harness (Kraft-ps1ao). Stops for a human; nothing is substituted."""


#: The profile defaults `resolve_agent_task` applies. Each is a scalar option
#: `run_agent_task` takes; a default outside this set would be dropped without
#: a word, so it is refused instead.
_PROFILE_DEFAULTS = ("model", "effort", "permission_mode")


def harness_table(
    harnesses: _harness.HarnessSet,
    pins: Mapping[str, Mapping[str, str | None]] | None = None,
    repo_id: str | None = None,
) -> tuple[HarnessProfileTable, Path]:
    """The live `harnesses.yaml` and its path, or `HarnessUnavailable`. Read
    from the app's templates directory (`KRAFT_CONFIG_DIR`, else
    `$KRAFT_HOME/config`) on every call, so an edit reaches the next launch.
    An add-on's agent profiles are the exception: `pins` are the versions a
    work item started with (`ResolvedChain.addons`), and theirs are read.
    `repo_id` is the item's repository: only its repo library's profiles
    are in the table (None: no repo library's)."""
    path = config_dir() / "harnesses.yaml"
    try:
        table = HarnessProfileTable.from_yaml(
            path,
            harnesses=harnesses.valid,
            addons=addons_load.for_item(pins, path.parent, repo_id=repo_id),
        )
        return table, path
    except TemplateEnvironmentError as exc:
        raise HarnessUnavailable(str(exc)) from exc


def item_harnesses(
    pins: Mapping[str, Mapping[str, str | None]] | None, repo_id: str | None
) -> _harness.HarnessSet:
    """Every harness a work item's launch runs on: `harness.load`'s, with the
    ACP entries of the add-on versions the item pinned in place of the lock's,
    so an update that lands mid-item never changes its `tool_names`."""
    from kraft.addons import harnesses as addon_harnesses

    # Without the lock's entries: a pinned store that cannot be read must leave its
    # provider unknown, never fall back to the live version.
    live = _harness.load(None, addons=False)
    found, broken = addon_harnesses.entries(
        addons_load.for_item(pins, config_dir(), repo_id=repo_id)
    )
    return _harness.HarnessSet(valid={**live.valid, **found}, invalid={**live.invalid, **broken})


def unpinned_escalation(
    policy: WorkItemPolicy | None, pins: Mapping[str, Mapping[str, str | None]] | None
) -> str | None:
    """Why an item's own policy is refused: an `escalation_harness` in it, item-wide
    or under a path, runs an add-on's ACP entry the item's chain does not pin. It
    is set when the item is filed or after, past the moment its pins are chosen,
    so the add-on could not be pinned, and a launch on it would read the
    installed version's entry. None when it is fine, or when `harnesses.yaml`
    does not read (the launch says why)."""
    from kraft.addons.harnesses import is_addon_provider
    from kraft.config import ConfigError, read_yaml

    if policy is None:
        return None
    named = [("", policy.escalation_harness)] + [
        (f"paths.{p}.", o.escalation_harness) for p, o in sorted(policy.paths.items())
    ]
    named = [(where, name) for where, name in named if name]
    if not named:
        return None
    try:
        profiles = read_yaml(config_dir() / "harnesses.yaml").get("harnesses")
    except ConfigError:
        return None
    for where, name in named:
        body = profiles.get(name) if isinstance(profiles, Mapping) else None
        provider = body.get("provider") if isinstance(body, Mapping) else None
        if not isinstance(provider, str) or not is_addon_provider(provider):
            continue
        namespace = provider.partition(":")[0]
        if namespace not in (pins or {}):
            return (
                f"{where}escalation_harness {name!r} runs add-on {namespace!r}'s ACP entry "
                f"{provider!r}, which this item's chain does not pin; set it on the chain, its "
                "repository in repos.yaml or policy.yaml, which pin it, or name another profile"
            )
    return None


def harness_profile(profile_id: str, harnesses: _harness.HarnessSet) -> HarnessProfile:
    """The enabled `harnesses.yaml` profile `profile_id` names, read live
    (`harness_table`), or `HarnessUnavailable`. Never a fallback onto a
    provider of the same name -- a task selects a profile, and a missing one
    stops for a human."""
    table, path = harness_table(harnesses)
    return select_profile(table.profiles, profile_id, path)


def resolve_profile(
    name: str, harness: HarnessProfile, table: HarnessProfileTable
) -> tuple[str, str | None]:
    """The (model, effort) agent profile `name` gives a task on `harness`, or
    `ProfileUnavailable` in `pairing_problem`'s words."""
    if why := table.pairing_problem(name, harness):
        raise ProfileUnavailable(why)
    entry = table.agent_profiles[name].providers[harness.provider]
    return entry.model, entry.effort


def select_profile(profiles: dict[str, HarnessProfile], pid: str, path: Path) -> HarnessProfile:
    """`harness_profile` over a loaded table, which a save checks (Kraft-archr)."""
    profile = profiles.get(pid)
    if profile is None:
        raise HarnessUnavailable(f"{path} defines no such profile; known are {sorted(profiles)}")
    if profile.waiting:
        raise HarnessUnavailable(f"profile {pid!r}: {profile.waiting}")
    if not profile.is_available():
        raise HarnessUnavailable(f"profile {pid!r} is disabled in {path}")
    unapplied = sorted(set(profile.defaults) - set(_PROFILE_DEFAULTS))
    if unapplied:
        raise HarnessUnavailable(
            f"profile {pid!r} sets defaults {unapplied}, which Kraft does not "
            f"apply; only {list(_PROFILE_DEFAULTS)} are"
        )
    return profile
