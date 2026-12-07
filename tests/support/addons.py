"""Fixtures for Kraft add-ons: a local template directory and an installed
add-on's store directory, as the library and the profile table read them."""

from __future__ import annotations

import asyncio
import json
import shutil
from collections.abc import Collection
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import yaml

from kraft import cli, client
from kraft.addons import builtin, fetch, manifest, repo_library, update
from kraft.addons.config import AddonsLock
from kraft.addons.load import InstalledAddon, repo_library_id
from kraft.cli import addon as addon_cli
from kraft.config import read_yaml, write_yaml
from support.harness import commit_all, git, make_repo, write

#: The smallest agent task the V1 schema accepts.
AGENT = {"kind": "agent", "harness": "codex", "prompt": "local base"}


def others(found):
    """`found` (`load.installed`'s answer) without the built-in every home has."""
    return [a for a in found if not builtin.is_builtin(a)]


def chain(extends: str) -> dict:
    """A one-node chain whose single task extends `extends`."""
    return {"nodes": [{"id": "n", "kind": "exec", "tasks": [{"id": "t", "extends": extends}]}]}


def exec_node(id: str, task: str, extends: str) -> dict:
    """Execution node `id` with one task, `task`, extending `extends`."""
    return {"id": id, "kind": "exec", "tasks": [{"id": task, "extends": extends}]}


def task_node(extends: str) -> dict:
    """A chain revision's added node `x`: one task extending `extends`."""
    return {"id": "x", "tasks": [{"id": "t", "extends": extends}]}


def home(tmp_path: Path, *, library: dict | None = None, chains: dict | None = None) -> Path:
    """A local template directory at `tmp_path/config`: `library.yaml` and one
    file per entry of `chains` (name to body)."""
    root = tmp_path / "config"
    write(root, "library.yaml", yaml.safe_dump(library or {"tasks": {"base": AGENT}}))
    (root / "chains").mkdir(exist_ok=True)
    for name, body in (chains or {}).items():
        write(root, f"chains/{name}.yaml", yaml.safe_dump(body))
    return root


def installed(
    tmp_path: Path,
    name: str,
    *,
    alias: str | None = None,
    library: dict | None = None,
    chains: dict | None = None,
    skills: dict | None = None,
    profiles: dict | None = None,
    files: dict | None = None,
) -> InstalledAddon:
    """One add-on's store directory at `tmp_path/store/<digest>/`, in the fixed
    layout with its `.kraft-digest` (writable, unlike a real store), and the
    `InstalledAddon` that names it. `skills` is name to `SKILL.md` text;
    `profiles` is the `profiles:` section of `profiles.yaml`; `files` is
    relative path to raw text, for anything else (a malformed file inside the
    digest). Two calls with the same content share one root."""
    laid_out = _layout(library, chains, skills, profiles, files)
    root = fetch.write_scratch(tmp_path / "store", fetch.Extracted(laid_out))
    return InstalledAddon(
        id=f"{name}@acme", name=name, namespace=alias or name, version="1.0.0", root=root
    )


#: The design's example tree, root first, as `tree_collection` installs it.
TREE = ("company@acme", "platform-dept@acme", "team-payments@acme")

#: What each add-on of the example tree ships by default, as `installed` and
#: `make_collection` both take it.
_TREE_SPECS: dict[str, dict] = {
    "company": {
        "library": {"tasks": {"security_scan": {**AGENT, "skill": "deploy-review"}}},
        "skills": {"deploy-review": "company method"},
        "profiles": {
            "slow": {
                "model": {"codex": "company-model"},
                "fallback": [{"profile": "company:fast"}],
            },
            "fast": {"model": {"codex": "fast-model"}},
        },
    },
    "platform-dept": {},
    "team-payments": {},
}


def example_tree(
    tmp_path: Path,
    *,
    company: dict | None = None,
    dept: dict | None = None,
    team: dict | None = None,
    alias: str | None = None,
    team_alias: str | None = None,
) -> tuple[InstalledAddon, InstalledAddon, InstalledAddon]:
    """`(company, platform_dept, team_payments)`, root first: three stores that
    each hold a `.kraft/addon.json` naming their parent with range `"1"`, and
    the `InstalledAddon`s that say so. Each keyword is a dict of `installed`
    keyword arguments laid over the defaults; `alias` is platform-dept's
    namespace and `team_alias` team-payments'. Company ships a task
    `security_scan` that names the skill `deploy-review` ("company method")
    and the profiles `slow` and `fast`."""
    given = {"company": company, "platform-dept": dept, "team-payments": team}
    out: list[InstalledAddon] = []
    parent: InstalledAddon | None = None
    for name, spec in _TREE_SPECS.items():
        wanted = {**spec, **(given[name] or {})}
        requires = {"addons": {parent.id: "1"}} if parent else {}
        declared = addon_json(name, requires={**addon_json(name)["requires"], **requires})
        wanted["files"] = {
            **(wanted.get("files") or {}),
            manifest.ADDON_JSON: json.dumps(declared),
        }
        aliased = {"platform-dept": alias, "team-payments": team_alias}.get(name)
        made = installed(tmp_path, name, alias=aliased, **wanted)
        if parent:
            made = replace(made, parent=parent.id, parent_range="1")
        out.append(made)
        parent = made
    return out[0], out[1], out[2]


def _layout(library, chains, skills, profiles, files) -> dict[str, tuple[str, bytes]]:
    """An add-on's files as extraction hands them on: path to (mode, bytes)."""
    laid_out: dict[str, tuple[str, bytes]] = {}
    if library is not None:
        laid_out["library.yaml"] = ("100644", yaml.safe_dump(library).encode())
    for chain_name, body in (chains or {}).items():
        laid_out[f"chains/{chain_name}.yaml"] = ("100644", yaml.safe_dump(body).encode())
    for skill_name, text in (skills or {}).items():
        laid_out[f"skills/{skill_name}/SKILL.md"] = ("100644", text.encode())
    if profiles is not None:
        laid_out["profiles.yaml"] = ("100644", yaml.safe_dump({"profiles": profiles}).encode())
    for rel, text in (files or {}).items():
        laid_out[rel] = ("100644", text.encode())
    return laid_out


def addon_json(name: str, **over) -> dict:
    """A valid `.kraft/addon.json` for `name`, requiring the harness `AGENT` runs on."""
    requires = {"kraft": "2", "harnesses": ["codex"]}
    return {"name": name, "version": "1.0.0", "requires": requires, **over}


def _write_addon(repo: Path, addon: str, spec: dict) -> None:
    base = f"addons/{addon}"
    fields = {"version": spec["version"]} if "version" in spec else {}
    write(
        repo,
        f"{base}/.kraft/addon.json",
        json.dumps(addon_json(addon, **fields, **spec.get("manifest", {}))),
    )
    if "library" in spec:
        write(repo, f"{base}/library.yaml", yaml.safe_dump(spec["library"]))
    for chain_name, body in spec.get("chains", {}).items():
        write(repo, f"{base}/chains/{chain_name}.yaml", yaml.safe_dump(body))
    for skill_name, text in spec.get("skills", {}).items():
        write(repo, f"{base}/skills/{skill_name}/SKILL.md", text)
    if "profiles" in spec:
        write(repo, f"{base}/profiles.yaml", yaml.safe_dump({"profiles": spec["profiles"]}))
    for rel, text in spec.get("files", {}).items():
        write(repo, f"{base}/{rel}", text)


def make_collection(tmp_path: Path, addons: dict[str, dict], *, name: str = "acme") -> Path:
    """A committed git repository that is a collection named `name`, with one
    add-on per entry of `addons` at `addons/<addon>/`. Each spec may give
    `version`, `library`, `chains`, `skills`, `profiles` (as `installed` takes
    them), `manifest` (keys laid over `addon_json`) and `files` (relative path
    to raw text, for anything else). A directory collection is the same path."""
    repo = make_repo(tmp_path, f"{name}-kraft")
    for addon, spec in addons.items():
        _write_addon(repo, addon, spec)
    entries = [{"name": addon, "source": f"./addons/{addon}"} for addon in addons]
    write(
        repo,
        ".kraft/collection.json",
        json.dumps(
            {"name": name, "owner": {"name": "ACME", "email": "p@acme.dev"}, "addons": entries}
        ),
    )
    commit_all(repo, "collection")
    return repo


def tree_collection(
    tmp_path: Path,
    *,
    company: dict | None = None,
    dept: dict | None = None,
    team: dict | None = None,
) -> Path:
    """`example_tree`'s three add-ons as a committed collection named `acme`
    (`make_collection`), `requires.addons` wired through `manifest`. Each
    keyword is a `make_collection` spec laid over the same defaults."""
    given = {"company": company, "platform-dept": dept, "team-payments": team}
    addons: dict[str, dict] = {}
    for (name, spec), parent in zip(_TREE_SPECS.items(), (None, *TREE[:-1]), strict=True):
        wanted = {**spec, **(given[name] or {})}
        requires = {"kraft": "2", "harnesses": ["codex"]}
        if parent:
            requires["addons"] = {parent: "1"}
        addons[name] = {**wanted, "manifest": {**wanted.get("manifest", {}), "requires": requires}}
    return make_collection(tmp_path, addons)


def publish(repo: Path, addon: str, **spec) -> str:
    """Commit a new state of `addon` to the collection at `repo`: the files
    `spec` names (as `make_collection` takes them) are rewritten, the rest
    kept. Returns the new commit."""
    _write_addon(repo, addon, spec)
    commit_all(repo, f"{addon} {spec.get('version', '')}")
    return git(repo, "rev-parse", "HEAD").strip()


def instance(
    tmp_path: Path, collections: dict[str, dict] | None = None, **local
) -> tuple[Path, Path]:
    """A Kraft home with no add-on installed: `(config directory, run/addons)`.
    `local` is what `home` takes; `collections` is `addons.yaml`'s section.
    Its `harnesses.yaml` defines the harness the fixture add-ons require."""
    config_dir = home(tmp_path, **local)
    write_yaml(config_dir / "harnesses.yaml", {"harnesses": {"codex": {"provider": "codex"}}})
    write_yaml(config_dir / "addons.yaml", {"collections": collections or {}, "addons": {}})
    return config_dir, tmp_path / "run" / "addons"


def install(
    config_dir: Path,
    addons_dir: Path,
    collection: Path,
    addon: str,
    *,
    alias: str | None = None,
    ref: str | None = None,
) -> Path:
    """What `kraft admin addon install` leaves behind, without its review:
    the add-on extracted from `collection` into `addons_dir/store/`, an entry
    in `config_dir/addons.yaml` and one in `addons.lock`. Returns the store
    directory."""
    url = collection.as_uri()
    mirror, commit = fetch.fetch(addons_dir, "fixture", url, ref)
    where = manifest.COLLECTION_JSON
    text = fetch.read_file(mirror, commit, where, fetch.MAX_JSON).decode()
    listed = manifest.collection(manifest.parse(text, where), where)
    source = next(e.source for e in listed.addons if e.name == addon)
    extracted = fetch.extract_git(mirror, commit, source)
    # Held as a real install holds it: the server's store collection runs in the
    # background and deletes a store the lock does not name yet.
    with update.write_lock(addons_dir):
        store = fetch.write_store(addons_dir, extracted)
        addon_id = f"{addon}@{listed.name}"
        config = read_yaml(config_dir / "addons.yaml", {"collections": {}, "addons": {}})
        config["collections"][listed.name] = {"git": url, **({"ref": ref} if ref else {})}
        config["addons"][addon_id] = {"as": alias} if alias else True
        lock = read_yaml(config_dir / "addons.lock", {"lock_version": 1, "addons": {}})
        lock["addons"][addon_id] = {
            "namespace": alias or addon,
            "ref": ref,
            "git": url,
            "commit": commit,
            "source": source,
            "tree": extracted.tree,
            "digest": fetch.digest(extracted.files),
            "version": json.loads(extracted.files[manifest.ADDON_JSON][1])["version"],
            "updated_at": "2026-10-08T12:00:00Z",
        }
        write_yaml(config_dir / "addons.yaml", config)
        write_yaml(config_dir / "addons.lock", lock)
    # The instance defines the harness the fixture add-ons require.
    harnesses = read_yaml(config_dir / "harnesses.yaml")
    if "codex" not in (harnesses.get("harnesses") or {}):
        harnesses["harnesses"] = {
            **(harnesses.get("harnesses") or {}),
            "codex": {"provider": "codex"},
        }
        write_yaml(config_dir / "harnesses.yaml", harnesses)
    return store


def child_manifest(parent_id: str, range_: str) -> dict:
    """`addon_json`'s `requires` building on `parent_id` at `range_`, as
    `make_collection` and `publish` take it under `manifest`."""
    requires = addon_json("child")["requires"]
    return {"requires": {**requires, "addons": {parent_id: range_}}}


def make_tree(
    tmp_path: Path,
    addons: dict[str, dict],
    *,
    installed: Collection[str] | None = None,
    missing: Collection[str] = (),
    **local,
) -> tuple[dict[str, Path], tuple[Path, Path]]:
    """Installed add-ons across collections: `addons` maps an id
    (`<name>@<collection>`) to a spec as `make_collection` takes it, plus
    `parent: (id, range)`. One git collection is made per collection name, and
    an instance (`local` is what `instance` takes) that has added each one not
    in `missing`. Each id in `installed` (default: all) is installed, parents
    first. Returns `(repos by collection name, home)`."""
    by_collection: dict[str, dict[str, dict]] = {}
    parents: dict[str, str | None] = {}
    for addon_id, spec in addons.items():
        name, collection = addon_id.split("@", 1)
        spec = dict(spec)
        parent = spec.pop("parent", None)
        parents[addon_id] = parent[0] if parent else None
        if parent:
            spec["manifest"] = {**spec.get("manifest", {}), **child_manifest(*parent)}
        by_collection.setdefault(collection, {})[name] = spec
    repos = {
        name: make_collection(tmp_path, specs, name=name) for name, specs in by_collection.items()
    }
    home = instance(
        tmp_path,
        {name: {"git": repo.as_uri()} for name, repo in repos.items() if name not in missing},
        **local,
    )

    def depth(addon_id: str) -> int:
        parent = parents.get(addon_id)
        return 0 if parent is None else 1 + depth(parent)

    for addon_id in sorted(addons if installed is None else installed, key=depth):
        name, collection = addon_id.split("@", 1)
        install(*home, repos[collection], name)
    return repos, home


def extracted(
    *,
    library: dict | None = None,
    chains: dict | None = None,
    skills: dict | None = None,
    profiles: dict | None = None,
    manifest_fields: dict | None = None,
    files: dict | None = None,
) -> fetch.Extracted:
    """An add-on named `release` as extraction hands it on, built in memory:
    what `update.check` and `review.review` take."""
    declared = addon_json("release", **(manifest_fields or {}))
    own = {manifest.ADDON_JSON: ("100644", json.dumps(declared).encode())}
    return fetch.Extracted({**own, **_layout(library, chains, skills, profiles, files)})


def drop_store(store: Path) -> None:
    """Delete an extracted add-on: a cleared run directory, or a store GC took."""
    for path in [store, *store.rglob("*")]:
        if path.is_dir():
            path.chmod(0o755)
    shutil.rmtree(store)


def edit_store(store: Path, rel: str, text: str) -> None:
    """Hand-edit `rel` in a read-only store: its folders and the file are made
    writable, and `text` is written. The `.kraft-digest` is left as it was."""
    path = store / rel
    for folder in Path(rel).parents:
        if (store / folder).is_dir():
            (store / folder).chmod(0o755)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.chmod(0o644)
    path.write_text(text)


def forge_digest(store: Path) -> None:
    """Rewrite a store's `.kraft-digest` to match its files as they stand, so
    the manifest agrees with an edit but no longer hashes to the store's name."""
    manifest_path = store / fetch.DIGEST_FILE
    store.chmod(0o755)
    manifest_path.chmod(0o644)
    manifest_path.write_bytes(fetch.digest_manifest(fetch.extract_dir(store).files))


def remove_from_store(store: Path, rel: str, _text: str | None = None) -> None:
    """Delete `rel` from a read-only store, leaving its `.kraft-digest` as it
    was. `_text` is ignored, so it fits beside `edit_store` in a table."""
    edit_store(store, rel, "")
    (store / rel).unlink()


def edit_and_forge(store: Path, rel: str, text: str) -> None:
    """`edit_store`, then `forge_digest`: an edit whose manifest was rewritten
    to match it."""
    edit_store(store, rel, text)
    forge_digest(store)


def edit_addons_yaml(config_dir: Path, change) -> None:
    """A hand edit: `change(parsed addons.yaml)`, written back."""
    written = read_yaml(config_dir / "addons.yaml")
    change(written)
    write_yaml(config_dir / "addons.yaml", written)


def load_release(client, tmp_path: Path, **spec) -> Path:
    """`release@acme` installed into a running test server and loaded: a task
    `base` that names its own skill, and a chain `ship`. Returns its store."""
    from kraft.api import deps

    st = client.app.state
    addon = {
        "library": {"tasks": {"base": {**AGENT, "skill": "notes"}}},
        "chains": {"ship": chain("base")},
        "skills": {"notes": "the method"},
        **spec,
    }
    collection = make_collection(tmp_path, {"release": addon})
    store = install(st.templates_dir, st.run_dirs.addons, collection, "release")
    deps._reload_templates(st)
    return store


#: The specs of the design's example tree, richer than `example_tree`'s defaults:
#: `team-payments` builds on `platform-dept`, which builds on `company`.
COMPANY = {
    "library": {
        "steering": {"house": {"instructions": "company rules"}},
        "tasks": {
            "verify": {
                **AGENT,
                "prompt": "company verify",
                "skill": "deploy-review",
                "steering": ["house"],
            },
            "security_scan": {**AGENT, "prompt": "company scan"},
            "hotfix": {**AGENT, "prompt": "company hotfix"},
        },
    },
    "chains": {
        "default": {
            "nodes": [
                {"id": "verification", "kind": "exec", "tasks": [{"id": "v", "extends": "verify"}]},
                {"id": "scan", "kind": "exec", "tasks": [{"id": "s", "extends": "security_scan"}]},
            ]
        },
        "hotfix": chain("hotfix"),
    },
    "skills": {"deploy-review": "company method"},
    "profiles": {"slow": {"model": {"codex": "slow-model"}}},
}
DEPT = {"library": {"tasks": {"security_scan": {**AGENT, "prompt": "dept scan"}}}}
TEAM = {
    "library": {
        "tasks": {
            "security_scan": {"extends": "platform-dept:security_scan", "model": "pci-model"},
            "pci_review": {**AGENT, "prompt": "team pci"},
            # Each file reference by the parent's name: the ancestor that ships it.
            "supered": {
                **AGENT,
                "skill": "platform-dept:deploy-review",
                "steering": ["platform-dept:house"],
                "profile": "platform-dept:slow",
            },
        }
    },
    "chains": {
        "supers": chain("supered"),
        "default": {
            "extends": "platform-dept:default",
            "add": [
                {
                    "after": "verification",
                    "node": {
                        "id": "pci_review",
                        "kind": "exec",
                        "tasks": [{"id": "p", "extends": "pci_review"}],
                    },
                }
            ],
        },
    },
}


def inherited_tree(
    tmp_path: Path,
    *,
    company: dict | None = None,
    dept: dict | None = None,
    team: dict | None = None,
    dept_alias: str | None = None,
    team_alias: str | None = None,
) -> tuple[InstalledAddon, InstalledAddon, InstalledAddon]:
    """`example_tree` with `COMPANY`, `DEPT` and `TEAM` as the default specs,
    for the checks that need their chains, steering and overrides; a keyword
    replaces one; `dept_alias` is the dept's namespace and `team_alias` the team's."""
    return example_tree(
        tmp_path,
        company=company or COMPANY,
        dept=dept or DEPT,
        team=team or TEAM,
        alias=dept_alias,
        team_alias=team_alias,
    )


def repo_library_child(
    tmp_path: Path, repo_id: str, parent: InstalledAddon, **spec
) -> InstalledAddon:
    """A repo library that names `parent` as its parent, which a real one never
    does: it is served under `repo_id`, read by that repository's items only,
    so the inheritance mark has to refuse it."""
    return replace(
        installed(tmp_path, "library", **spec),
        id=repo_library_id(repo_id),
        namespace=repo_id,
        parent=parent.id,
    )


def load_tree(client, tmp_path: Path, *, aliases: dict[str, str] | None = None, **specs) -> Path:
    """`tree_collection` of `COMPANY`, `DEPT` and `TEAM` (`specs` replaces one
    by `company`, `dept` or `team`) installed into a running test server,
    parents first, and loaded. `aliases` maps an add-on's name to the
    namespace it is installed under. Returns the collection, for `publish`."""
    from kraft.api import deps

    st = client.app.state
    collection = tree_collection(
        tmp_path, **{"company": COMPANY, "dept": DEPT, "team": TEAM, **specs}
    )
    for addon_id in TREE:
        name = addon_id.split("@")[0]
        alias = (aliases or {}).get(name)
        install(st.templates_dir, st.run_dirs.addons, collection, name, alias=alias)
    deps._reload_templates(st)
    return collection


def install_release(
    tmp_path: Path, version: str = "1.0.0", *, fallback: bool = True, provider: str = "fake"
) -> tuple[dict, Path]:
    """`release@acme` at `version` installed into this process's own Kraft
    home (`paths.config_dir()`, `load.addons_dir()`): a skill `notes` that
    says `the <version> method`, and agent profiles `deep` (with a `fallback:`
    to `cheap` unless `fallback` is False) and `cheap` on `provider`. A second
    call publishes the next version to the same collection and moves the lock
    onto it. Returns what a work item's snapshot pins for it (`ResolvedChain.
    add-ons`) and the version's store."""
    from kraft import paths
    from kraft.addons import load

    deep = {
        "model": {provider: "opus"},
        **({"fallback": [{"profile": "release:cheap"}]} if fallback else {}),
    }
    spec = {
        "version": version,
        "skills": {"notes": f"the {version} method"},
        "profiles": {"deep": deep, "cheap": {"model": {provider: "haiku"}}},
    }
    collection = tmp_path / "acme-kraft"
    if collection.exists():
        publish(collection, "release", **spec)
    else:
        make_collection(tmp_path, {"release": spec})
    config_dir, addons_dir = paths.config_dir(), load.addons_dir()
    store = install(config_dir, addons_dir, collection, "release")
    (found,) = [p for p in load.installed(config_dir, addons_dir) if p.id == "release@acme"]
    return {"release": found.pin}, store


def pinned_chain(nodes, pins: dict, *, repo):
    """`nodes` (authored V1 node mappings) materialized as a snapshot that
    pins `pins`, the way an item filed while those add-on versions were the
    lock's records it."""
    from support.harness import v1_chain, v1_resolved

    return v1_chain(replace(v1_resolved(nodes), addons=pins), repo=repo)


def with_origin(repo: Path) -> Path:
    """Give `repo` an `origin`: a bare clone beside it, holding what `repo`
    has committed. Push again (`git(repo, "push", "-q", "origin", "HEAD")`)
    to move the remote."""
    bare = repo.parent / f"{repo.name}-origin.git"
    git(repo.parent, "clone", "-q", "--bare", str(repo), str(bare))
    git(repo, "remote", "add", "origin", bare.as_uri())
    return bare


def repo_library_files(repo: Path, *, library=None, chains=None, skills=None, extra=None) -> str:
    """Commit a repo library to `repo` and push it to `origin`: `library.yaml`
    (one task `base` by default), one chain file per entry of `chains` (`ship`
    by default), `skills` as name to `SKILL.md` text, and `extra` as path to
    raw text for anything else. Returns the commit."""
    write(repo, ".kraft/library.yaml", yaml.safe_dump(library or {"tasks": {"base": AGENT}}))
    for name, body in (chains or {"ship": chain("base")}).items():
        write(repo, f".kraft/chains/{name}.yaml", yaml.safe_dump(body))
    for name, text in (skills or {}).items():
        write(repo, f".kraft/skills/{name}/SKILL.md", text)
    for rel, text in (extra or {}).items():
        write(repo, rel, text)
    head = commit_all(repo, "repo library")
    git(repo, "push", "-q", "origin", "HEAD")
    return head


def repo_with_library(tmp_path: Path, name: str = "app", **spec) -> Path:
    """A committed repository with an `origin` and a repo library pushed to it
    (`spec` is what `repo_library_files` takes)."""
    repo = make_repo(tmp_path, name)
    with_origin(repo)
    repo_library_files(repo, **spec)
    return repo


def accept_repo_library(config_dir: Path, addons_dir: Path, repo: Path, repo_id: str) -> Path:
    """What accepting `repo`'s library leaves behind, without its review: the
    store, a `repo-libraries.lock` entry, and `repo` in `repos.yaml` under
    `repo_id`. Returns the store directory."""
    found = repo_library.remote(repo)
    extracted = repo_library.extract(repo, found.commit)
    # Held as `install` holds it: the server's store collection runs in the
    # background and deletes a store the lock does not name yet.
    with update.write_lock(addons_dir):
        store = fetch.write_store(addons_dir, extracted)
        repos = read_yaml(config_dir / "repos.yaml", {"repos": []})
        entry = next((r for r in repos["repos"] if r.get("path") == str(repo)), None)
        if entry is None:
            repos["repos"].append({"path": str(repo), "id": repo_id})
        else:
            entry["id"] = repo_id
        write_yaml(config_dir / "repos.yaml", repos)
        lock = read_yaml(config_dir / "repo-libraries.lock", {"lock_version": 1, "repos": {}})
        lock["repos"][repo_id] = {
            "git": found.url,
            "branch": found.branch,
            "commit": found.commit,
            "tree": extracted.tree,
            "digest": fetch.digest(extracted.files),
            "updated_at": datetime.now(UTC).isoformat(),
        }
        write_yaml(config_dir / "repo-libraries.lock", lock)
    return store


def library_outcome(repo: Path) -> str:
    """What the running server says of `repo`'s repo library: `waiting`,
    `current`, `none`, ..."""
    return asyncio.run(client.repo_library(str(repo)))["outcome"]


def a_terminal(monkeypatch, typed: str | list[str]) -> None:
    """stdin and stdout are a terminal. Every prompt is answered `typed`, or,
    given a list, each prompt takes the next answer and a prompt past the end
    fails the test."""
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    if isinstance(typed, str):
        monkeypatch.setattr("builtins.input", lambda _prompt="": typed)
        return
    answers = iter(typed)

    def answer(prompt=""):
        try:
            return next(answers)
        except StopIteration:
            raise AssertionError(f"an unexpected prompt: {prompt}") from None

    monkeypatch.setattr("builtins.input", answer)


def update_addons(
    config_dir: Path,
    addons_dir: Path,
    ids: list[str],
    install: bool = False,
    *,
    re_install: bool = False,
) -> None:
    """`kraft admin addon update` (or `install`, with `install`) of `ids`,
    every review accepted; each must apply. `re_install` takes new files
    under an unchanged version (`--re-install`)."""
    from kraft.addons import update

    results = update.update(
        ids,
        accept=lambda review: True,
        re_install=re_install,
        entries={i: True for i in ids} if install else None,
        config_dir=config_dir,
        addons_root=addons_dir,
    )
    assert [r.outcome for r in results] == ["applied"] * len(ids), results


def resolve_chain(config_dir: Path, addons_dir: Path, chain_id: str):
    """`chain_id` resolved against the local library and every installed add-on."""
    from kraft.addons import load
    from kraft.templates.library import TemplateLibrary

    library = TemplateLibrary.from_yaml_dir(
        config_dir, addons=load.installed(config_dir, addons_dir)
    )
    return library.resolve_chain(chain_id)


def stored_snapshot(resolved) -> str:
    """The snapshot as intake writes it into the work item's row."""
    from kraft.policy import InstancePolicy, InstancePolicyInput
    from kraft.templates.environment import WorkItemTarget

    return resolved.materialize(
        WorkItemTarget.for_repository("r"), InstancePolicy.from_input(InstancePolicyInput())
    ).to_json()


def store_of(config_dir: Path, addons_dir: Path, namespace: str) -> Path:
    """The store the lock loads `namespace` from."""
    from kraft.addons import load

    return next(a.root for a in load.installed(config_dir, addons_dir) if a.namespace == namespace)


def launch_task(pins, **fields):
    """A launch of one agent task (`AGENT` with `fields`) for a work item that
    pinned `pins` (None: filed now), with no repository."""
    from kraft.adapters import agent
    from kraft.templates.models import AgentTask

    task = AgentTask.model_validate({"id": "t", **AGENT, **fields})
    return agent.resolve_agent_task(
        task, None, steering={}, addons=pins, harnesses=agent.item_harnesses(pins, None)
    )


def run_addon_cli(capsys, *argv):
    """`kraft admin addon *argv`: `(exit code, stdout + stderr)`."""
    try:
        cli.main(["admin", "addon", *argv])
        code = 0
    except SystemExit as exc:
        code = exc.code
    out = capsys.readouterr()
    if isinstance(code, str):  # `SystemExit("error: ...")`: printed, and exit 1
        return 1, out.out + out.err + code
    return code, out.out + out.err


def addon_cli_home(tmp_path, monkeypatch, published: dict[str, dict] | None = None):
    """This process's Kraft home with no add-on installed, for `run_addon_cli`.
    `published` (as `make_collection` takes them) is published as the collection
    `acme` as `.repo`, not yet added. `.reloads` counts the reloads asked of a
    running server."""
    config_dir, addons_dir = instance(tmp_path)
    monkeypatch.setenv("KRAFT_CONFIG_DIR", str(config_dir))
    monkeypatch.setenv("KRAFT_RUN_DIR", str(addons_dir.parent))
    monkeypatch.delenv("KRAFT_WORK_ITEM_ID", raising=False)
    reloads = []

    async def reload_addons():
        reloads.append(1)
        return {}

    monkeypatch.setattr(addon_cli.client, "reload_addons", reload_addons)

    class Home:
        config = config_dir
        addons = addons_dir
        repo = make_collection(tmp_path, published) if published else None

        def yaml(self):
            return read_yaml(config_dir / "addons.yaml")

        def locked(self, addon_id="release@acme"):
            return AddonsLock.load(config_dir / "addons.lock").addons.get(addon_id)

        def written(self):
            lock = config_dir / "addons.lock"
            store = addons_dir / "store"
            return (
                (config_dir / "addons.yaml").read_text(),
                lock.read_text() if lock.exists() else "",
                sorted(p.name for p in store.glob("*") if p.name != builtin.store_name()),
            )

    Home.reloads = reloads
    return Home()
