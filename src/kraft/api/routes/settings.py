from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
from pathlib import Path
from typing import Literal

import yaml
from fastapi import HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from kraft import apply as apply_mod
from kraft import auth as auth_mod
from kraft import config as config_mod
from kraft import gate_review, storage, store
from kraft import intake as intake_mod
from kraft import policy as policy_mod
from kraft import skill as skill_mod
from kraft.adapters import agent, beads
from kraft.addons import load as addons_load
from kraft.api import api_router, config_check, deps, perimeter
from kraft.api.config_check import IntakeBody
from kraft.templates import catalogue, positions
from kraft.templates.library import (
    CHAINS_DIR,
    LIBRARY_FILE,
    LIBRARY_SAVE_YAML_NODES,
    TemplateIssue,
    TemplateLibrary,
    TemplateLibraryError,
)
from kraft.templates.models import AgentInput, AgentTask, GateNode, ResolvedChain
from kraft.worker import steering as steering_mod

# ══ settings (design 5a–5e) ═════════════════════════════════════════════════
#
# Every write lands in the same versioned YAML an operator edits by hand
# (`02` §4.7 revised), and every write re-reads and re-validates the whole set
# so a bad save is refused rather than discovered at the next restart.


def _chain_summary(library: TemplateLibrary, id: str) -> dict:
    """One saved chain as the chain picker and the intake preview show it:
    the resolved nodes in the SPA's `ChainNode` shape, which carry the
    `covered_by` an attachment strikes by. A chain that does not resolve is
    listed with its error rather than dropped, so the Chains screen can still
    open it to fix it. `uses` names, per node id, the library components that
    node is built from, which is what the screen links each node to.
    `description` is read as authored, so a broken chain still shows it (an
    extending chain that writes none shows the one it inherits), and
    so are `extends`, the chain this one builds on, and `extended_by`, every
    chain whose `extends` reaches this one."""
    uses = {node: sorted(refs) for node, refs in library.references(id).items() if refs}
    # A child add-on's parent level shows as its ancestor's own chain.
    data = library.public(library.chain_data(id))
    description, parent = data.get("description"), data.get("extends")
    listed = {
        "id": id,
        "description": description if isinstance(description, str) else None,
        "addon": catalogue.addon_view(library, id),
        "extends": parent if isinstance(parent, str) else None,
        "extended_by": list(library.extended_by(id)),
    }
    try:
        resolved = library.resolve_chain(id)
    except TemplateLibraryError as exc:
        return {**listed, "nodes": [], "gates": 0, "error": str(exc), "uses": uses}
    # An extending chain that writes none inherits its parent's.
    listed["description"] = listed["description"] or resolved.chain.description
    nodes = [store.node_view(n) for n in resolved.nodes]
    gates = sum(1 for n in nodes if n["kind"] == "gate")
    return {**listed, "nodes": nodes, "gates": gates, "error": None, "uses": uses}


# Kraft-pplyo.
@api_router.get("/templates/chains")
async def list_templates(request: Request):
    """Every saved V1 chain -- the chains intake materializes, so the intake
    preview and intake agree."""
    library = deps.library_or_503(request.app.state)
    return [_chain_summary(library, id) for id in sorted(library.chain_ids)]


# ── the library itself (Kraft-6xkkm). Chains live under `/templates/chains/`
# and the library under `/templates/library` (Ruling 204), so no chain id can
# shadow a library route or the other way round, whatever order they declare.


def _library_view(st, library: TemplateLibrary) -> dict:
    """`library.yaml` as the Library screen edits it -- the file's text -- and
    every component in it, linted by the same pass `admin templates lint` and
    `/health` use (`TemplateLibrary.lint`)."""
    path = st.templates_dir / LIBRARY_FILE
    issues = library.lint(getattr(st, "instance_policy", None))
    listed = catalogue.components(library, issues)
    for component in listed:
        component["issues"] = [positions.issue_view(i) for i in component["issues"]]
    try:
        text = path.read_text()
    except OSError as exc:
        raise HTTPException(500, f"{path}: cannot read: {exc}") from exc
    return {"file": str(path), "text": text, "components": listed}


@api_router.get("/templates/library")
async def get_library(request: Request):
    """The template library's components."""
    st = request.app.state
    return _library_view(st, deps.library_or_503(st))


@api_router.get("/templates/library/{ref}")
async def get_library_component(ref: str, request: Request):
    """One component, by its id (`tasks.implementer`) or a bare name no
    other section shares; 409 naming each id for a bare name that is shared."""
    st = request.app.state
    listed = _library_view(st, deps.library_or_503(st))["components"]
    try:
        found = catalogue.find(listed, ref)
    except catalogue.AmbiguousName as exc:
        raise HTTPException(409, str(exc)) from exc
    if found is None:
        raise HTTPException(404, f"no library component {ref!r}")
    return found


class LibraryText(BaseModel):
    text: str


@api_router.put("/templates/library")
async def put_library(body: LibraryText, request: Request):
    """Save `library.yaml`, only if every chain that resolves now still
    resolves against it -- the chain save's own checks, over every chain --
    and written by `config.write_template`: a flat forge key in its `config:`
    form, comments and layout kept. A chain that did not resolve before the edit is not
    the edit's to fix, so it does not refuse it."""
    st = request.app.state
    library = deps.library_or_503(st)
    path = st.templates_dir / LIBRARY_FILE
    data = deps.authored_mapping(body.text, "library", LIBRARY_SAVE_YAML_NODES)
    # A repos.yaml broken for another reason is not this save's to refuse.
    try:
        repos = config_mod.load_repos(deps.repos_path(st))
    except config_mod.ConfigError:
        repos = []
    issues = config_check.library_issues(
        library, data, path, getattr(st, "instance_policy", None), repos
    )
    if issues:
        # A library-wide issue names no chain, and its message says the rest.
        first = issues[0]
        raise HTTPException(422, str(first) if first.chain else first.message)
    _, warning = config_mod.write_template(path, body.text)
    deps._reload_templates(st)
    return {**_library_view(st, deps.library_or_503(st)), "warning": warning}


# ── Template Schema V1 inspection (docs/templates-v1-design.md "Validation
# surface"). Every one of these reads and none writes: not a file, and not the
# library the daemon is running (`st.library`).


def _resolved_view(
    chain: ResolvedChain,
    provenance: dict | None = None,
    *,
    addon: dict | None = None,
    inherited_nodes: dict[str, dict] | None = None,
) -> dict:
    """A resolved chain as the API shows it: the chain with `extends` expanded
    -- what the author wrote plus what it inherited, no defaults filled in --
    its canonical task paths, the steering text it selects, and the nodes in
    the SPA's `ChainNode` shape. Nothing per work item: no target, no policy,
    no attachment trim (`resolved-template-is-deterministic`).

    `documents` lists, per gate, the kinds the execution nodes before it
    produce, in chain order: what that gate's `artifact` can name.
    `provenance` is `TemplateLibrary.provenance`: for a chain that extends
    another, where each node came from; None for one that extends none.
    `addon` is `catalogue.addon_view`'s, and `inherited_nodes`
    `catalogue.node_inheritance`'s: for a child add-on's chain, each node the
    child overrides or adds a component of (`an-inherited-entry-is-marked`)."""
    documents: dict[str, list[str]] = {}
    produced: list[str] = []
    for node in chain.nodes:
        if isinstance(node.node, GateNode):
            documents[node.id] = list(produced)
        else:
            produced += sorted(node.produces() - {None} - set(produced))
    return {
        "id": chain.id,
        "chain": chain.chain.model_dump(mode="json", exclude_unset=True),
        "task_paths": list(chain.task_paths),
        "steering": chain.steering or {},
        "nodes": [store.node_view(n) for n in chain.nodes],
        "documents": documents,
        "provenance": provenance,
        "addon": addon,
        "inherited_nodes": inherited_nodes or {},
    }


def library_resolved_view(
    library: TemplateLibrary, id: str, chain: ResolvedChain | None = None
) -> dict:
    """`_resolved_view` of `library`'s chain `id` (resolved here unless given
    as `chain`), with its provenance, its add-on and its node marks. Raises
    `TemplateLibraryError` for a chain that does not resolve."""
    return _resolved_view(
        chain if chain is not None else library.resolve_chain(id),
        library.provenance(id),
        addon=catalogue.addon_view(library, id),
        inherited_nodes=catalogue.node_inheritance(library, id),
    )


@api_router.get("/templates/lint")
async def lint_templates(request: Request):
    """The installed library as it is on disk now, which is what an operator
    who just edited it is asking about -- read into a scratch library, never
    into `st.library` (`template-lint-reports-library-validity`)."""
    st = request.app.state
    return await asyncio.to_thread(
        config_check.lint_report,
        st.templates_dir,
        skills_dir=st.skills_dir,
        instance_policy=getattr(st, "instance_policy", None),
        addons=deps.installed_addons(st),
    )


@api_router.get("/templates/chains/{tid}/resolved")
async def get_resolved_template(tid: str, request: Request):
    """A saved chain of the library this daemon runs, resolved and not
    materialized (`resolved-template-api-shows-saved-chain`)."""
    library = deps.library_or_503(request.app.state)
    if tid not in library.chain_ids:
        raise HTTPException(404, f"unknown chain {tid!r}")
    try:
        return library_resolved_view(library, tid)
    except TemplateLibraryError as exc:
        raise HTTPException(422, str(exc)) from exc


@api_router.get("/templates/steering/preview")
async def steering_preview(chain: str, task: str, repo: str, request: Request):
    """What one agent task of a saved chain would read at launch in one
    repository (`repo`: its entry's `name` or `path`), section by section
    (`agent.context_sections`), resolved the way dispatch resolves it. The
    per-launch values are placeholders; nothing launches."""
    st = request.app.state
    library = deps.library_or_503(st)
    if chain not in library.chain_ids:
        raise HTTPException(404, f"unknown chain {chain!r}")
    try:
        resolved = library.resolve_chain(chain)
    except TemplateLibraryError as exc:
        raise HTTPException(422, str(exc)) from exc
    found = next(((n, t) for n in resolved.nodes for t in n.tasks() if t.path == task), None)
    if found is None:
        raise HTTPException(404, f"chain {chain!r} has no task {task!r}")
    node, rt = found
    if not isinstance(rt.task, AgentTask):
        raise HTTPException(422, f"{task} is a {rt.task.kind} task, not an agent task")
    try:
        repos = config_mod.load_repos(deps.repos_path(st))
    except config_mod.ConfigError as exc:
        raise HTTPException(503, str(exc)) from exc
    entry = next((r for r in repos if repo in (r.name, r.path)), None)
    if entry is None:
        raise HTTPException(404, f"no connected repository {repo!r}")
    if why := addons_load.scope_problem(resolved.addons, entry.id):
        raise HTTPException(422, f"{chain}: {why}")
    # The chain's own view: its pinned add-ons' entries, as its launch reads them.
    harnesses = agent.item_harnesses(resolved.addons, entry.id)
    try:
        inv = agent.resolve_agent_task(
            rt.task,
            entry,
            deps.library_steering(st),
            skills_dir=st.skills_dir,
            harnesses=harnesses,
            steering=resolved.steering,
            addons=resolved.addons,
            repo_id=entry.id,
        )
    except (agent.HarnessUnavailable, skill_mod.SkillError, steering_mod.SteeringError) as exc:
        raise HTTPException(422, f"{task}: {exc}") from exc
    # `inv.steering_texts` is the repository's then the task's, as launched.
    checks_first_reviewer = rt is node.auto_review and gate_review.checks_first(node)
    names = [f"repo:{n}" for n in entry.steering] + [f"task:{n}" for n in rt.task.steering]
    sections = agent.context_sections(
        usage_source=harnesses.valid[inv.harness].capabilities["usage"].source,
        title="<title>",
        task_instruction="<task instruction>",
        repo_path=entry.path,
        work_item_id="<work item id>",
        node_id=node.id,
        hook_point=rt.path,
        session_id="<session id>",
        artifact=rt.task.produces,
        review_package=(
            "<review package>" if AgentInput.REVIEW_PACKAGE in rt.task.inputs else None
        ),
        bot_feedback="<bot feedback>" if AgentInput.BOT_FEEDBACK in rt.task.inputs else None,
        method_text=inv.method_text,
        skill=rt.task.skill,
        intent_dir=entry.intent_dir,
        steering=list(zip(names, inv.steering_texts, strict=True)),
        in_place=not entry.worktrees,
        # As launched: `gate_review` runs a checks-first reviewer in a copy, told to change
        # nothing; `dispatch` tells a task in a read_only scope the same, in the checkout
        # it runs in.
        in_copy=checks_first_reviewer and not entry.worktrees,
        read_only=checks_first_reviewer or node.checks_read_only(rt),
    )
    return {"sections": [{"kind": k, "source": s, "text": t} for k, s, t in sections]}


class ResolveBody(BaseModel):
    """`POST /templates/resolve`: one unsaved chain against the installed
    library, or a complete unsaved library on its own -- never both."""

    model_config = ConfigDict(extra="forbid")

    chain: dict | None = None
    #: `library.yaml`'s content, and the chains beside it.
    library: dict | None = None
    chains: list[dict] = []

    @model_validator(mode="after")
    def _one_input(self):
        if (self.chain is None) == (self.library is None):
            raise ValueError("send either 'chain' or 'library', not both and not neither")
        if self.chains and self.library is None:
            raise ValueError("'chains' come with a 'library'")
        return self


#: The nominal root of a request's unsaved input, so an error names the part of
#: the request it is about the same way it would name a file. Nothing is there.
_UNSAVED = Path("<unsaved>")


def _unsaved_chain_path(body: dict, index: int) -> Path:
    name = body.get("id") if isinstance(body.get("id"), str) else f"chain-{index}"
    return _UNSAVED / CHAINS_DIR / f"{name}.yaml"


@api_router.post("/templates/resolve")
async def resolve_templates(body: ResolveBody, request: Request):
    """Resolve input that is not saved, and leave it unsaved
    (`resolve-api-supports-candidate-and-library-input`). Every chain that
    resolves is in `chains`; every one that does not is an issue."""
    st = request.app.state
    issues: list[TemplateIssue] = []
    try:
        if body.chain is not None:
            path = _unsaved_chain_path(body.chain, 0)
            library, id = deps.library_or_503(st).with_chain(path, body.chain)
            ids = [id]
        else:
            library = TemplateLibrary.from_mappings(
                body.library,
                [(_unsaved_chain_path(c, i), c) for i, c in enumerate(body.chains)],
                library_path=_UNSAVED / LIBRARY_FILE,
                skills_dir=st.skills_dir,
                addons=getattr(st.library, "addons", ()),
            )
            ids = list(library.chain_ids)
    except TemplateLibraryError as exc:
        return {
            "chains": [],
            "issues": [positions.issue_view(TemplateIssue.from_error(_UNSAVED, None, exc))],
        }
    chains = []
    for id in ids:
        try:
            chains.append(library_resolved_view(library, id))
        except TemplateLibraryError as exc:
            issues.append(TemplateIssue.from_error(_UNSAVED, id, exc))
    return {"chains": chains, "issues": [positions.issue_view(i) for i in issues]}


#: An authored chain id, the same rule as every other V1 identifier: it names
#: the file `PUT /templates/chains/{id}` writes, so it can never walk out of `chains/`.
_CHAIN_ID = re.compile(r"[a-z][a-z0-9_-]*")


@api_router.get("/templates/chains/{tid}")
async def get_template(tid: str, request: Request):
    """One saved chain as its author wrote it: the file's text, which is what
    the Chains screen edits, and the mapping it parses to."""
    library = deps.library_or_503(request.app.state)
    if tid not in library.chain_ids:
        raise HTTPException(404, f"unknown chain {tid!r}")
    path = library.chain_file(tid)
    try:
        text = path.read_text()
    except OSError as exc:
        raise HTTPException(500, f"{path}: cannot read: {exc}") from exc
    return {
        "id": tid,
        "file": str(path),
        "text": text,
        "chain": yaml.safe_load(text) or {},
        "addon": catalogue.addon_view(library, tid),
    }


class ChainText(BaseModel):
    text: str


@api_router.put("/templates/chains/{tid}")
async def put_template(tid: str, body: ChainText, request: Request):
    """Save one chain file, only if the library still resolves it: the text is
    checked as a candidate against the installed library -- the same check
    `POST /templates/resolve` runs -- and written by `config.write_template`,
    so the author's comments and layout survive and a flat forge key takes its
    `config:` form; the answer's `text` is what was written. A new id becomes
    `chains/<id>.yaml`."""
    st = request.app.state
    library = deps.library_or_503(st)
    # Before the id-shape check, which would answer 400 for a qualified id.
    if why := catalogue.read_only_message(library, tid, "chains"):
        raise HTTPException(409, why)
    if not _CHAIN_ID.fullmatch(tid):
        raise HTTPException(400, f"invalid chain id {tid!r}")
    path = (
        library.chain_file(tid)
        if tid in library.chain_ids
        else st.templates_dir / CHAINS_DIR / f"{tid}.yaml"
    )
    chain = deps.authored_mapping(body.text, "chain", LIBRARY_SAVE_YAML_NODES)
    issues = config_check.chain_issues(
        library, path, tid, chain, getattr(st, "instance_policy", None)
    )
    if issues:
        raise HTTPException(422, issues[0].message)
    path.parent.mkdir(parents=True, exist_ok=True)
    written, warning = config_mod.write_template(path, body.text)
    deps._reload_templates(st)
    return {"id": tid, "file": str(path), "text": written, "warning": warning}


class ParseBody(BaseModel):
    text: str


@api_router.post("/templates/parse")
async def parse_template_yaml(body: ParseBody):
    """Operator-typed YAML into the mapping `POST /templates/resolve` checks.
    No YAML library ships in the frontend; this is the server doing the one
    direction that is genuinely hard to hand-roll. Parsing only."""
    try:
        data = yaml.safe_load(body.text)
    except yaml.YAMLError as exc:
        # str(exc) is safe here: pyyaml's message is a parse-position
        # description of the operator's own submitted text, not a traceback.
        return {"chain": None, "error": str(exc)}
    if not isinstance(data, dict):
        return {"chain": None, "error": "a chain file is a mapping"}
    return {"chain": data, "error": None}


class ReloadBody(BaseModel):
    #: The add-on files alone (`apply.ADDON_FILES`): what an add-on verb asks for.
    only: list[Literal["addons.yaml", "addons.lock", "repo-libraries.lock"]] | None = None


# Refusing a policy that does not validate: Kraft-m86uq.
@api_router.post("/templates/reload")
async def reload_templates_endpoint(request: Request, body: ReloadBody | None = None):
    """Reread the V1 library from disk into the running server. A library that
    does not load is reported, not raised: the daemon keeps running degraded,
    exactly as it would have started. `policy.yaml` is reread first, since a
    chain past a `maxima:` ceiling is a lint issue; a policy that does not
    validate is refused and the running one kept."""
    st = request.app.state
    refused_policy = await apply_mod.reload(request.app, only=body.only if body else None)
    ids = st.library.chain_ids if st.library is not None else ()
    valid = sorted(id for id in ids if id not in st.invalid_chains)
    return {
        "valid": valid,
        "invalid_templates": deps.invalid_templates(st),
        "refused_policy": refused_policy,
        # An `intake.yaml` that does not load: the running settings and
        # schedules are kept, as the policy is.
        "refused_intake": getattr(st, "invalid_intake", None),
        # A `workers.yaml` that does not load: the running machines are kept.
        "refused_workers": getattr(st, "invalid_workers", None),
        # A `forges.yaml` the reload refused (or that never loaded): the running
        # accounts are kept. An applied file's old repo/account mismatches are
        # `invalid_forges` on /health, not a refusal.
        "refused_forges": getattr(st, "invalid_forges", None)
        if getattr(st, "forges", None) is None or apply_mod.pending_file(st, "forges.yaml")
        else None,
    }


class PolicyBody(BaseModel):
    """What the Policy screen edits. `extra="allow"`: a key this model doesn't
    name (V1 `defaults:`/`maxima:`, `forge_cli_timeout_s`, ...) still reaches
    the merge and the loader's own validation instead of being dropped here."""

    model_config = ConfigDict(extra="allow")

    loops: dict
    default: dict
    findings: dict | None = None
    budget: dict | None = None
    max_concurrent: int = Field(default=3, ge=1)
    #: Read-only, answered by `GET /policy`; a page that sends its GET body back is not refused.
    active_count: int | None = Field(default=None, exclude=True)
    rate_limit_retries: int | None = None
    triggers: list[dict] | None = None
    archive: dict | None = None
    auto_escalate_stuck: bool | None = None
    auto_escalate_stuck_cap: int | None = None
    auto_escalate_delay_s: int | None = None


@api_router.get("/policy")
async def get_policy(request: Request):
    """The policy file: budgets and rules that apply to every item."""
    st = request.app.state
    data = config_mod.read_yaml(st.templates_dir / "policy.yaml", {"loops": {}, "default": {}})
    # The loaded value, not the file's: it is the one the slots are counted against.
    loaded = st.policy.max_concurrent if st.policy else data.get("max_concurrent", 3)
    data["max_concurrent"] = loaded
    data["active_count"] = st.db.read(store.active_count)
    return data


def _refuse_new_scope_problems(st, rel: str, data: dict) -> None:
    """422 when saving `data` as `rel` would add a reference to a repo
    library from outside its repository (`update.scope_problems`). One a hand
    edit already left in the file is not this save's to refuse: `kraft admin
    doctor` reports it."""
    from kraft.addons import update as addon_update

    def named(replacing=None):
        problems = addon_update.scope_problems(st.templates_dir, replacing=replacing)
        return [why for file, why in problems if file == rel]

    before = set(named())
    added = [why for why in named({rel: data}) if why not in before]
    if added:
        raise HTTPException(422, added[0])


# The snapshot: `02` §2.C. The merge: Kraft-xh2x8.
@api_router.put("/policy")
async def put_policy(body: PolicyBody, request: Request):
    """Caps apply to loops that start after the save — a counter already running
    keeps the cap it snapshotted at first fire.

    The body is merged over the file on disk, top-level key by key:
    a key the request doesn't send is kept, and a key it sends as `null` is
    removed. A save never drops what it didn't edit. The V1 instance policy
    (`defaults:`/`maxima:`) is refreshed with the legacy `Policy`, so the
    daemon holds the ceiling the file now says from the next intake on."""
    st = request.app.state
    try:
        data = config_mod.read_yaml(st.templates_dir / "policy.yaml", {})
    except config_mod.ConfigError:
        # An unparseable file has nothing to keep; the save replaces it, as
        # it always has, so the screen stays a way out of a broken file.
        data = {}
    for key, value in body.model_dump(exclude_unset=True).items():
        if value is None:
            data.pop(key, None)
        else:
            data[key] = value
    data.setdefault("max_concurrent", body.max_concurrent)
    # A file written before Ruling 196 is saved under the name that replaced
    # its retired key, so a save never writes it back.
    maxima = data.get("maxima")
    if isinstance(maxima, dict) and policy_mod.RETIRED_WAIT_TIMEOUT in maxima:
        value = maxima.pop(policy_mod.RETIRED_WAIT_TIMEOUT)
        if value is not None:
            tasks = maxima.setdefault("tasks", {})
            if isinstance(tasks, dict):
                tasks.setdefault("total_time_cap_minutes", value)
    try:
        parsed, policy_obj = config_check.validate_policy(data)
    except policy_mod.PolicyError as exc:
        raise HTTPException(422, str(exc)) from exc
    _refuse_new_scope_problems(st, "policy.yaml", data)
    config_mod.write_yaml(st.templates_dir / "policy.yaml", data)
    deps.apply_policy(st, policy_obj, parsed.instance_policy())
    storage.kick(request.app)
    deps.lint_loaded(st)
    return data


@api_router.get("/theme")
async def get_theme(request: Request):
    """The board's colour theme settings."""
    st = request.app.state
    return config_mod.Theme.load(st.templates_dir / "theme.yaml").effective()


@api_router.put("/theme")
async def put_theme(body: dict, request: Request):
    """Merged over the file top-level key by key, as `PUT /policy` is, so
    neither UI wipes the keys only the other one edits; a key sent as `null`
    is removed. A body still marked `derived` is the echo of a `GET` whose V2
    values came from `palette`, and they are dropped so they keep deriving:
    the shipped Appearance page sent back the whole object it loaded, and a
    tab of it left open across the upgrade still does."""
    st = request.app.state
    path = st.templates_dir / "theme.yaml"
    try:
        data = config_mod.read_yaml(path, {})
    except config_mod.ConfigError:
        data = {}
    if body.pop("derived", False):
        for key in config_mod.THEME_V2_KEYS:
            body.pop(key, None)
    for key, value in body.items():
        if value is None:
            data.pop(key, None)
        else:
            data[key] = value
    try:
        theme = config_mod.Theme.model_validate(data)
    except ValidationError as exc:
        raise HTTPException(422, config_mod.first_error(exc, config_mod.Theme.FILE)) from exc
    theme.save(path)
    return theme.effective()


class UpdateBody(BaseModel):
    """`PUT /update/settings`: only what the body names changes, as `PUT /theme`
    merges, so the About page's switches and its hours save independently."""

    model_config = ConfigDict(extra="forbid")

    auto_update: bool | None = None
    restart_when_free: bool | None = None
    #: `""` clears it back to the installed version's own channel.
    channel: str | None = None
    allowed_hours: list[str] | None = None


@api_router.get("/update/settings")
async def get_update_settings(request: Request):
    """How and when this server checks for and installs updates."""
    st = request.app.state
    return config_mod.Update.load(st.templates_dir / "update.yaml").model_dump()


@api_router.put("/update/settings")
async def put_update_settings(body: UpdateBody, request: Request):
    """Save the update settings."""
    st = request.app.state
    path = st.templates_dir / "update.yaml"
    # A file that does not load answers 422 (`_bad_config_file`): a save never
    # overwrites what it could not read.
    data = config_mod.Update.load(path).model_dump()
    for key, value in body.model_dump(exclude_none=True).items():
        data[key] = (value or None) if key == "channel" else value
    try:
        update = config_mod.Update.model_validate(data)
    except ValidationError as exc:
        raise HTTPException(422, config_mod.first_error(exc, config_mod.Update.FILE)) from exc
    update.save(path)
    return update.model_dump()


@api_router.get("/intake")
async def get_intake(request: Request):
    """From disk, like `GET /policy`. `intake.yaml` was hand-edited until this
    screen existed, so returning the cached state would hide an edit made since
    boot and let the next save overwrite it silently."""
    st = request.app.state
    try:
        data = config_mod.Intake.load(st.templates_dir / "intake.yaml").model_dump()
    except config_mod.ConfigError:
        # Unreadable: show what the instance is actually running on, which
        # lifespan already degraded to the defaults. Saving replaces the file.
        data = dict(st.intake)
    try:
        repos = config_mod.load_repos(deps.repos_path(st))
    except config_mod.ConfigError:
        repos = []
    last_picked_up = st.db.read(store.last_auto_pickup_at)
    repo_pickups: dict[str, dict] = {}
    for r in repos:
        try:
            ready = await beads.ready(cwd=r.path)
            count = len(ready)
        except Exception:  # noqa: BLE001 -- a settings-page read must not 500 on a bad repo
            count = None
        repo_pickups[r.path] = {"items": count, "last_picked_up": last_picked_up.get(r.path)}
    data["repo_pickups"] = repo_pickups
    data["recent_pickups"] = st.db.read(store.recent_auto_pickups)
    return data


@api_router.get("/intake/checks")
async def get_intake_checks(request: Request, limit: int = Query(20, ge=1, le=100)):
    """What each recent poll found, started and left alone, newest first."""
    return request.app.state.db.read(lambda c: store.intake_checks(c, limit))


@api_router.put("/intake")
async def put_intake(body: IntakeBody, request: Request):
    """Applies without a restart: the poller task is replaced, not just the
    config it reads. `interval_s` is read once at task start, so a live poller
    would otherwise keep the old interval until the next reboot."""
    app_ = request.app
    st = app_.state
    path = st.templates_dir / "intake.yaml"
    data = body.model_dump(exclude_none=True)
    if body.schedules is None:
        # The schedules live in this file since 2.0; a body that says nothing
        # about them (every 1.x client) must not write them away. The file's
        # own, as `GET /intake` shows them, not the copy loaded at boot: a
        # hand edit since then is kept too.
        try:
            own = config_mod.read_yaml(path).get("schedules")
        except config_mod.ConfigError as exc:
            raise HTTPException(422, str(exc)) from exc
        data["schedules"] = own if isinstance(own, list) else []
    try:
        intake = config_mod.Intake.model_validate(data)
    except ValidationError as exc:
        raise HTTPException(422, config_mod.first_error(exc, config_mod.Intake.FILE)) from exc
    # The checks the Settings draft runs, so a schedule the tick would skip
    # every minute is refused here instead of saved. Imported here: the
    # drafts import this module.
    from kraft.drafts import intake as intake_draft

    if problems := intake_draft.schedule_problems(st, data):
        raise HTTPException(
            422,
            "; ".join(f"schedules[{p['schedule']}].{p['field']}: {p['message']}" for p in problems),
        )
    _refuse_new_scope_problems(st, "intake.yaml", data)
    saved = intake.model_dump()
    # A schedule keeps only the keys it set: a file's `description` left out
    # reads back as the default, and is not spelled out by this save.
    saved["schedules"] = [s.model_dump(exclude_unset=True) for s in intake.schedules]
    config_mod.write_preserving(path, saved)
    st.intake = data = intake.model_dump()
    st.invalid_intake = None
    st.intake_off = False
    apply_mod.record(st, "intake.yaml")
    await intake_mod.restart(app_)
    apply_mod.notify(app_)
    return data


class AccessBody(BaseModel):
    bind: str | None = None
    port: int | None = None
    password: str | None = None
    session_expiry_days: int | None = None
    allowed_hosts: list[str] | None = None


def _checked_hosts(entries: list[str], stored: list[str]) -> list[str]:
    """`entries` as the perimeter compares them (`config.normalize_host`), or
    a 422 naming the first that is not a host. Wildcards are not supported,
    so `*.example.com` is refused rather than saved as a name no browser
    sends. An entry already in `stored` passes as it is: the screens send
    the whole list back on every add and remove, and a bad entry a hand edit
    left there (`Access` keeps one on load) must not block every later save.
    `config_check` reports that one instead."""
    out = []
    for entry in entries:
        if entry not in stored and (why := config_mod.host_entry_problem(entry)):
            raise HTTPException(422, why)
        out.append(config_mod.normalize_host(entry) or entry)
    return out


def _outbound_address() -> str | None:
    """The address this machine's default route leaves from, or None. A UDP
    `connect` picks the route and sends nothing; 192.0.2.1 is TEST-NET-1."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))
            return s.getsockname()[0]
    except OSError:
        return None


def lan_hosts() -> list[str]:
    """Names another device might reach this machine by: its LAN address, then
    its mDNS name. A bare host name is offered as `<name>.local`, the form a
    phone on the same network can resolve; a dotted one is kept. Settings >
    Access offers them for `allowed_hosts` when it switches to a network bind,
    so the first phone visit is not a 403. A suggestion only: nothing is
    saved, and a loopback name is never offered."""
    out: list[str] = []
    address = _outbound_address()
    try:
        if address and not ipaddress.ip_address(address).is_loopback:
            out.append(address)
    except ValueError:
        pass
    name = (socket.gethostname() or "").lower().rstrip(".")
    if name and name not in config_mod.LOOPBACK and "." not in name:
        name = f"{name}.local"
    if name and name not in config_mod.LOOPBACK and name not in out:
        out.append(name)
    return out


@api_router.get("/access")
async def get_access(request: Request):
    """Who may reach this server: the bind address, tokens and trusted networks."""
    access = request.app.state.access
    return {
        "bind": access["bind"],
        "port": access["port"],
        "session_expiry_days": access["session_expiry_days"],
        "password_set": bool(access["password_hash"]),
        "allowed_hosts": access["allowed_hosts"],
        "auth_required": perimeter._requires_auth(request.app, request),
        "lan_hosts": lan_hosts(),
    }


@api_router.put("/access")
async def put_access(body: AccessBody, request: Request):
    """Save the access settings; some apply only after a restart."""
    st = request.app.state
    access = dict(st.access)
    if body.bind is not None:
        access["bind"] = body.bind
    if body.port is not None:
        access["port"] = body.port
    if body.session_expiry_days is not None:
        access["session_expiry_days"] = body.session_expiry_days
    if body.allowed_hosts is not None:
        access["allowed_hosts"] = _checked_hosts(body.allowed_hosts, access["allowed_hosts"])
    if body.password:
        access["password_hash"] = auth_mod.hash_password(body.password)
    if why := config_check.access_problem(access):
        raise HTTPException(422, why)
    saved = config_mod.Access.model_validate(access)
    saved.save(st.templates_dir / "access.yaml")
    st.access = saved.model_dump()
    apply_mod.notify(request.app)
    # Only once the new hash is durable: revoking first and then failing to write
    # would sign everyone out while leaving the *old* password live.
    if body.password:
        await st.db.write(auth_mod.revoke_all)
    return await get_access(request)


class NotifyBody(BaseModel):
    enabled: bool | None = None
    #: Omitted leaves the stored secret alone — editing the event list must not
    #: require re-entering a token the UI is never allowed to show back. `""`
    #: is the explicit clear.
    url: str | None = None
    base_url: str | None = None
    events: list[str] | None = None


def _notify_view(notify_cfg: dict, last_test: dict | None = None) -> dict:
    """What `/notify` is allowed to say. The URL is not in it: a settings screen
    that renders the value back into the DOM puts the token in the browser, in
    screenshots, and in any future session recording."""
    return {
        "enabled": bool(notify_cfg["enabled"]),
        "url_set": bool(notify_cfg["url"]),
        "base_url": notify_cfg["base_url"],
        "events": notify_cfg["events"],
        "last_test": last_test,
    }


def _checked_url(value: str, field: str) -> str:
    if why := config_check.url_problem(value, field):
        raise HTTPException(422, why)
    return value


@api_router.get("/notify")
async def get_notify(request: Request):
    # Reads straight off disk. `st.notifier` holds its own copy of this file in
    # memory and only refreshes it on `reload()` (called by `put_notify` below,
    # and at startup) -- so a hand edit to notify.yaml shows up here right away
    # but does not change what the running notifier actually does until the
    # next PUT or a restart. That is a knowing divergence from this module's
    # docstring claim that a hand edit and a UI edit are the same operation;
    # closing it means a file watcher, which this task does not build.
    """Where Kraft sends notifications, and which events send one."""
    st = request.app.state
    return _notify_view(
        config_mod.Notify.load(st.templates_dir / "notify.yaml").model_dump(), st.notifier.last_test
    )


@api_router.put("/notify")
async def put_notify(body: NotifyBody, request: Request):
    """Save the notification settings."""
    st = request.app.state
    path = st.templates_dir / "notify.yaml"
    cfg = config_mod.Notify.load(path).model_dump()
    if body.enabled is not None:
        cfg["enabled"] = body.enabled
    if body.url is not None:
        cfg["url"] = _checked_url(body.url, "url") if body.url else None
        # Clearing the URL is how an operator revokes a leaked token. It must
        # not just fail the invariant below -- it must disable, same as
        # "Clear URL"'s own hint claims. This is the only path back to a valid
        # state once the URL is gone, so force it rather than reject it.
        if not cfg["url"]:
            cfg["enabled"] = False
    if body.base_url is not None:
        cfg["base_url"] = _checked_url(body.base_url, "base_url") if body.base_url else None
    if body.events is not None:
        cfg["events"] = body.events
    # Kept as a belt-and-braces check: the branch above already makes it
    # unreachable for the "clear the URL" path, but not for "enable with no
    # URL ever set" (body.url is None and cfg["url"] was already empty).
    if why := config_check.notify_problem(cfg):
        raise HTTPException(422, why)
    try:
        notify = config_mod.Notify.model_validate(cfg)
    except ValidationError as exc:
        raise HTTPException(422, config_mod.Notify.refusal(exc)) from None
    notify.save(path)
    st.notifier.reload()
    return _notify_view(cfg, st.notifier.last_test)


@api_router.post("/notify/test")
async def notify_test(request: Request):
    """Send a test notification to the configured destination."""
    st = request.app.state
    try:
        return await st.notifier.send_test()
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
