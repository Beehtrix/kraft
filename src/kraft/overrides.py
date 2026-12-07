"""The shapes an operator's per-item override is held to: a work item's own
model/effort override (`agent_overrides`) and a per-node override
(`node_overrides`). Each route that accepts one validates it here, so two doors
cannot drift into two ideas of a valid field."""

from __future__ import annotations

import re
from typing import Annotated, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, ValidationError

from kraft.automated_review import Reviewer

#: The levels an override's `effort` may take. Checked at the API rather than at
#: dispatch: a typo reaching the CLI fails the node *after* the work item has
#: already paid for a worktree and a session (Kraft-tff).
Effort = Literal["low", "medium", "high", "xhigh", "max"]
_EFFORT_LEVELS = set(get_args(Effort))


#: What a model id looks like (`claude-sonnet-4-5`, `gpt-5.6-sol`,
#: `us.anthropic.claude-opus:0`, `openrouter/x`, `opus[1m]`, OpenRouter's
#: `~vendor/model-latest` aliases): a harness's own
#: list may be empty, which accepts any value, so this is the floor every
#: override is held to. It keeps text that is no model -- a space, a `;` --
#: from reaching an agent's command line.
_MODEL_ID = re.compile(r"~?[A-Za-z0-9][A-Za-z0-9._:/@+\[\]-]{0,127}")
MODEL_ID_RULE = (
    "letters, digits and . _ : / @ + [ ] -, starting with a letter or digit (or a ~ "
    "before one, as in ~vendor/model-latest), at most 128 characters"
)


def model_id_problem(value: object) -> str | None:
    """Why `value` is not a model id, or None. A `None` is no value at all."""
    if value is None:
        return None
    if not isinstance(value, str) or not _MODEL_ID.fullmatch(value):
        return f"{value!r} is not a model id: use {MODEL_ID_RULE}"
    return None


def stored_model_refusal(
    work_item_id: str, item: dict | None, node: dict | None = None, node_id: str | None = None
) -> str | None:
    """Why a stored override's model may not reach an agent's command line,
    or None. The write doors refuse a model that is no model id, but an
    override stored before they did (1.4 took any text) never met that check,
    so a launch holds it to the same rule. A node's field wins over the
    item's, as at launch, so the one that would be used is the one named.

    The reason becomes the item's stop reason, which the board cuts at a few
    hundred characters, so the command that clears it comes before the
    stored text, and the rule itself is left to the write door's refusal."""
    for key in ("model", "escalate_model"):
        own = node is not None and node.get(key) is not None
        value = (node if own else item or {}).get(key)
        if model_id_problem(value) is not None:
            clear = (
                f"kraft item set-node-override {work_item_id} --node {node_id} --clear"
                if own
                else f"kraft item set-overrides {work_item_id} --clear"
            )
            where = f"node {node_id}'s" if own else "the item's"
            shown = repr(value) if len(repr(value)) <= 60 else repr(value)[:59] + "…"
            return (
                f"{where} stored {key} override is not a model id: clear it with "
                f"`{clear}`, or set a valid one, then retry. It reads {shown}"
            )
    return None


_RUNNER = re.compile(r"[a-z0-9][a-z0-9_-]{0,38}")
RUNNER_RULE = "'runner' must be local, any, a machine or a group from workers.yaml"


def runner_problem(value: object) -> str | None:
    """Why `value` is not a placement, or None. A `None` is no value at all."""
    if value is None or (isinstance(value, str) and _RUNNER.fullmatch(value)):
        return None
    return RUNNER_RULE


class _ModelEffortOverride(BaseModel):
    """`None` means an explicit reset for the model fields: callers dump with
    `exclude_unset=True`, so an override that was not supplied is absent."""

    model_config = ConfigDict(extra="forbid")

    model: StrictStr | None = None
    escalate_model: StrictStr | None = None
    effort: Effort = Field(default=None)
    #: Where the steps run: local, any, a machine or a group (`kraft.remote.placement`).
    runner: StrictStr | None = None


class _NodeOverride(_ModelEffortOverride):
    auto_escalate: StrictBool = Field(default=None)
    auto_escalate_stuck: StrictBool = Field(default=None)
    auto_escalate_delay_s: Annotated[StrictInt, Field(ge=0)] = Field(default=None)
    attempts: Annotated[StrictInt, Field(ge=1)] = Field(default=None)
    wall_clock_s: Annotated[StrictInt, Field(ge=1)] = Field(default=None)
    #: Appended to every agent task this node dispatches (Kraft-a7ers), never
    #: in place of the task's own prompt: `extra_prompt_note`.
    extra_prompt: StrictStr | None = None
    #: The reviewers this node's `mr.automated_review` tasks wait for, over the
    #: repository's and the task's own (`dispatch._reviewers`). `[]` expects none.
    reviewers: list[Reviewer] | None = None


def _errors(
    schema: type[BaseModel], values: object, *, unknown: str, object_name: str | None = None
) -> list[str]:
    """Typed-schema errors as the terse API errors each caller returns. A
    known key set to `None` asks a PATCH to drop it, so it is not checked;
    an unknown one is still named."""
    if isinstance(values, dict):
        if why := runner_problem(values.get("runner")):
            return [why]
        for field in ("model", "escalate_model"):
            value = values.get(field)
            if isinstance(value, str) and (why := model_id_problem(value)) is not None:
                return [f"{field!r}: {why}"]
        values = {k: v for k, v in values.items() if not (v is None and k in schema.model_fields)}
    try:
        schema.model_validate(values)
    except ValidationError as exc:
        errors = exc.errors()
        # A top-level key only: an unknown key inside a reviewer is that
        # field's shape, not an unknown field.
        extras = sorted(
            str(error["loc"][0])
            for error in errors
            if error["type"] == "extra_forbidden" and len(error["loc"]) == 1
        )
        if extras:
            return [unknown.format(extras=extras)]
        if not isinstance(values, dict):
            return [f"{object_name} must be an object" if object_name else "must be an object"]
        error = errors[0]
        field = str(error["loc"][0])
        if field == "runner":
            return [RUNNER_RULE]
        if field in {"model", "escalate_model", "extra_prompt"}:
            return [f"{field!r} must be a string or null"]
        if field == "effort":
            return [f"'effort' must be one of {sorted(_EFFORT_LEVELS)}; got {values[field]!r}"]
        if field in {"auto_escalate", "auto_escalate_stuck"}:
            return [f"{field} must be a boolean"]
        if field == "auto_escalate_delay_s":
            return ["auto_escalate_delay_s must be a non-negative int"]
        if field == "reviewers":
            needs = next((e["msg"] for e in errors if "needs `replies: true`" in e["msg"]), None)
            if needs is not None:
                return [f"reviewers: {needs.removeprefix('Value error, ')}"]
            return [
                "reviewers must be a list of {bot: LOGIN, replies, resolve_fixed} or {check: NAME}"
            ]
        return [f"{field} must be a positive int"]
    return []


def validate_node_override_fields(fields: dict) -> list[str]:
    """One node's `node_overrides` patch: keys inside
    `kraft.store.OVERRIDABLE_NODE_FIELDS` only, each with the right shape. Both
    doors that accept one -- intake (POST) and the PATCH route -- call this, so a
    field neither meant to allow cannot reach `store.set_node_overrides` through
    whichever forgets to check (Kraft-df4tc). Errors carry no node-id prefix;
    each caller's own message already names the node."""
    return _errors(_NodeOverride, fields, unknown="cannot override {extras}")


def validate_agent_overrides(overrides: dict) -> list[str]:
    """A work item's own model/effort/runner override (Kraft-4k6l): keys a subset of
    `{"model", "escalate_model", "effort", "runner"}`, `model`/`escalate_model` strings or
    `None`, `effort` one of `Effort`, `runner` local, any, a machine or a group. Returns error
    strings, empty if valid."""
    errors = _errors(
        _ModelEffortOverride,
        overrides,
        unknown=(
            "agent_overrides has unknown key(s) {extras}; only model, "
            "escalate_model, effort, runner are allowed"
        ),
        object_name="agent_overrides",
    )
    return [
        f"agent_overrides {error}" if not error.startswith("agent_overrides") else error
        for error in errors
    ]


def extra_prompt_note(text: str | None) -> str:
    """A node override's `extra_prompt` as it follows a task's instruction:
    after the task's own prompt and brief, so it adds to the task rather than
    replacing it. Empty when there is none."""
    if not text:
        return ""
    return f"\n\nThe operator added this note for this node, on top of the task above:\n\n{text}"


#: The override fields judged against a harness.
AGENT_FIELDS = ("model", "escalate_model", "effort")


def harness_refusal(node, fields: dict, *, pins, repo_id: str | None) -> str | None:
    """Why the harness one of `node`'s agent tasks launches on would refuse
    this override's model/effort, or None (Kraft-a7ers): said at the override,
    not after the item has paid for a worktree. Every task `dispatch_node` runs
    for the node, so not its gate's `auto_review`, which takes item-wide
    overrides only (`gate_review`). A profile that cannot be resolved is left
    to the launch, which already stops on it in its own words. Judged in the
    item's own view: `pins` are the add-on versions its chain was resolved
    with, so an add-on's entry is the one its launch would run."""
    from kraft.adapters import agent as _agent
    from kraft.templates.models import AgentTask

    asked = {k: fields[k] for k in AGENT_FIELDS if fields.get(k)}
    if not asked:
        return None
    try:
        table, path = _agent.harness_table(_agent.item_harnesses(pins, repo_id), pins, repo_id)
    except _agent.HarnessUnavailable:
        return None  # the launch says why, in its own words
    for resolved in node.tasks():
        if resolved is node.auto_review or not isinstance(resolved.task, AgentTask):
            continue
        try:
            profile = _agent.select_profile(table.profiles, resolved.task.harness, path)
        except _agent.HarnessUnavailable:
            continue
        h = table.providers[profile.provider]
        for key, value in asked.items():
            capability = "model" if key == "escalate_model" else key
            if not (h.supports(capability) and h.value_ok(capability, value)):
                return f"{key!r} {value!r} is refused by harness {h.id!r} ({resolved.path})"
    return None


def reviewers_refusal(node, fields: dict) -> str | None:
    """Why `reviewers` would change nothing on `node`, or None: it names
    reviewers and no task of the node waits for one, so the override would
    be stored and never read."""
    from kraft.templates.models import ForgeAction, ForgeTask

    if fields.get("reviewers") is None:
        return None
    if any(
        isinstance(t.task, ForgeTask) and t.task.target is ForgeAction.MR_AUTOMATED_REVIEW
        for t in node.tasks()
    ):
        return None
    return f"reviewers: no task of this node is an {ForgeAction.MR_AUTOMATED_REVIEW.value} wait"


def item_harness_refusal(nodes: dict, fields: dict, *, pins, repo_id: str | None) -> str | None:
    """Why some agent task across the item's whole materialized chain would
    refuse this item-wide `agent_overrides`' model/effort (Kraft-1qlgc): the
    same per-node check (`harness_refusal`) `node_overrides` already gets,
    run over every node instead of one, since an item-wide override reaches
    every agent task the chain dispatches. Reuses `harness_refusal` rather
    than duplicating its harness-resolution and value-checking; a node whose
    harness cannot be resolved yet (the launch-time fallback list) is skipped
    by that function already, left to the launch, same as the per-node door.
    `nodes` maps node id to `ResolvedNode`, as `_check_node_overrides` builds
    it. Errors carry the node id, since the field alone does not say which
    task refused it."""
    for node_id, node in nodes.items():
        if (why := harness_refusal(node, fields, pins=pins, repo_id=repo_id)) is not None:
            return f"node {node_id!r}: {why}"
    return None
