"""V1 template schema: the typed tasks, steps, nodes and chains a template
library is written in, and the canonical execution paths a resolved chain
assigns to them.

Concrete YAML shapes live in docs/templates-v1-design.md ("Library
components", "Chain example", "Resolution and execution"); the behaviour these
types enforce is docs/intent/templates-v1.md. Loading files and expanding
`extends` is `kraft.templates.library`'s job -- this module is the vocabulary it
validates into, and knows nothing about the filesystem.

Three stages, deliberately distinct (`authored-resolved-and-materialized-
chains-are-distinct`):

* `Chain` and friends -- one authored chain, after `extends` expansion, with
  every local identifier validated against its own siblings;
* `ResolvedChain` -- the same chain with `tasks` shorthand normalized into a
  `main` step and a canonical path on every step and task;
* `MaterializedChain` -- a resolved chain bound to one work item's immutable
  target and effective policy.

Nothing executes any of this yet: Phase 1 is the schema, and the executor
still reads the legacy `kraft.templates` shapes.
"""

from __future__ import annotations

import math
import re
from collections.abc import Container, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import timedelta
from enum import StrEnum
from typing import Annotated, ClassVar, Literal, Self

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PlainSerializer,
    StrictBool,
    StrictStr,
    StringConstraints,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic_core import InitErrorDetails, PydanticCustomError

from kraft.automated_review import Reviewer
from kraft.cap_levels import LEVEL_OF
from kraft.policy import (
    FROZEN,
    NO_CAP,
    RETIRED_WAIT_TIMEOUT,
    SCOPE_CAP_FIELDS,
    InstancePolicy,
    PolicyError,
    SandboxCredential,
    SandboxPolicy,
    TaskPolicyOverride,
    TemplatePolicyOverride,
    WorkItemPolicy,
    authored_loc,
    deprecated,
)
from kraft.templates.environment import (
    FallbackEntry,
    Identifier,
    QualifiedIdentifier,
    WorkItemTarget,
)

#: Step identifiers Kraft generates itself, so an author cannot occupy one and
#: make a resolved path ambiguous (docs/templates-v1-design.md "Resolution and
#: execution"; `task-group-shorthand-resolves-to-one-step`).
RESERVED_SEGMENTS = frozenset(
    {
        "main",
        "on_failure",
        "fix_loop",
        "judge",
        "escalation",
        "on_base_changed",
        "on_conflict",
        "on_merge_rejected",
    }
)

#: The separator between canonical path segments. An authored identifier cannot
#: contain it (see `Identifier`), which is what makes per-container sibling
#: checks sufficient for global uniqueness.
PATH_SEPARATOR = "."

#: The step a `tasks` shorthand resolves to, and the canonical segment of a fix
#: loop's dedicated judge. Both are members of `RESERVED_SEGMENTS`.
MAIN_STEP = "main"
JUDGE_SEGMENT = "judge"
#: The canonical segment of a gate's own reviewing task
#: (`GateNode.auto_review`). Not in `RESERVED_SEGMENTS`: a gate declares no
#: execution shape at all, so there is no authored step id that could collide
#: with it.
AUTO_REVIEW_SEGMENT = "auto_review"
#: `GateNode.auto_review_mode`'s value for a reviewer that may only reject or
#: hand the gate to the person, never approve it.
CHECKS_FIRST = "checks_first"

#: `resolved-chain-identifiers-are-unique` (no `.`, no whitespace, nothing else
#: that would make a resolved path ambiguous) is `Identifier`, imported from
#: `kraft.templates.environment` so that both sides of every reference share one
#: rule -- a task's `harness:` and the profile id it names. Not imported from
#: `kraft.templates`, whose equivalent is private to a module V1 replaces.

#: A Lucide icon name as the UI draws it (`circle-check`). Only the shape is
#: checked here: whether the installed Lucide has the name is a lint problem
#: (`config_check.icon_issues`), never a load failure, so an icon set dropping a
#: name cannot stop a chain over a cosmetic field (R32).
Icon = Annotated[StrictStr, Field(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$")]

#: Where a step runs: `local`, `any`, a machine or a group (`kraft.remote.placement`).
RUNNER = Annotated[StrictStr, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]{0,38}$")]

_DURATION = re.compile(r"^(\d+)(s|m|h|d)$")
_DURATION_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def _duration(value: object) -> object:
    """`90m`, `30s`, `7d` -- the forms docs/templates-v1-design.md writes."""
    if not isinstance(value, str):
        return value
    match = _DURATION.match(value)
    if match is None:
        raise ValueError(f"{value!r} must be a whole number of s/m/h/d, such as '90m'")
    amount = int(match[1])
    if amount == 0:
        raise ValueError(f"{value!r} must be a positive duration, not zero")
    return timedelta(seconds=amount * _DURATION_UNITS[match[2]])


def _duration_text(value: timedelta) -> str:
    """Back to the authored form, largest exact unit first.

    Symmetry with `_duration`, and the whole reason it is here: pydantic's own
    JSON form for a `timedelta` is ISO-8601 (`PT1H30M`), which `_duration` then
    refuses. A stored chain has to re-read, so the grammar has to round-trip.

    Not total symmetry: a zero duration serializes to `"0d"`, which `_duration`
    rejects. That asymmetry is the rule working, not a gap -- `Duration` refuses
    zero on purpose, because a zero polling interval is a hot loop and a zero
    timeout stops an item before any pipeline could settle. No validated model
    can hold one, so nothing round-trippable reaches this branch.
    """
    total = int(value.total_seconds())
    unit = next(u for u in ("d", "h", "m", "s") if total % _DURATION_UNITS[u] == 0)
    return f"{total // _DURATION_UNITS[unit]}{unit}"


#: A duration as templates write it, as the stdlib type the runtime wants.
#: `when_used="json"` so only the stored form changes: a reader holding the
#: model still sees a `timedelta`.
Duration = Annotated[
    timedelta,
    BeforeValidator(_duration),
    PlainSerializer(_duration_text, return_type=str, when_used="json"),
]


def first_error(exc: ValidationError) -> str:
    """A pydantic failure as one line naming the field that failed.

    Here rather than in `kraft.templates.library` because `PATH_SEPARATOR` is
    this module's, and both this module's `MaterializedChain.from_json` and that
    module's steering-profile load need the same shape.
    """
    error = exc.errors()[0]
    location = PATH_SEPARATOR.join(str(part) for part in error["loc"])
    return f"{location}: {error['msg']}" if location else error["msg"]


def _not_reserved(id: str) -> str:
    if id in RESERVED_SEGMENTS:
        raise ValueError(f"{id!r} is a reserved path segment: {sorted(RESERVED_SEGMENTS)}")
    return id


def _unique(kind: str, ids: list[str]) -> None:
    """Sibling uniqueness, per container. Global uniqueness follows from this
    plus `Identifier`, so nothing here consults a registry of every path in the
    chain (docs/templates-v1-design.md "Resolution and execution")."""
    seen: set[str] = set()
    for id in ids:
        if id in seen:
            raise ValueError(f"duplicate {kind} id {id!r} in one container")
        seen.add(id)


class TaskKind(StrEnum):
    BUILTIN = "builtin"
    AGENT = "agent"
    SUBPROCESS = "subprocess"
    FORGE = "forge"


class NodeKind(StrEnum):
    EXEC = "exec"
    GATE = "gate"
    #: Made only by chain revision (`templates.slicing`), never written in a chain file.
    GROUP = "group"


class BuiltinAction(StrEnum):
    """What a `kind: builtin` task's `ref` may name
    (`builtin-task-references-code-owned-actions`: Kraft owns this vocabulary,
    so an unsupported reference is rejected by the type). Grows one member per
    action a later phase actually wires up."""

    VERIFY_CHANGED_TEST_SCOPES = "kraft.verify_changed_test_scopes"
    #: `builtins.mr_rebase` -- rebasing the worktree onto the item's base
    #: branch, right before a draft merge request opens (Kraft-3llig). Pure
    #: local git, no forge CLI call, which is why this is a builtin and not a
    #: `ForgeAction`: the node's other task (`mr.open_draft`) is the one that
    #: talks to the forge.
    MR_REBASE = "kraft.mr_rebase"

    @property
    def summary(self) -> str:
        """One line on what the action does, for the editor that offers it."""
        return _BUILTIN_SUMMARIES[self]


_BUILTIN_SUMMARIES = {
    BuiltinAction.VERIFY_CHANGED_TEST_SCOPES: "Run the repo's test scopes the change touches",
    BuiltinAction.MR_REBASE: "Rebase the worktree onto the item's base branch",
}


class ForgeAction(StrEnum):
    """The points a `kind: forge` task may target: the merge-request lifecycle,
    and a wait for one CI pipeline by id (docs/templates-v1-design.md
    library.yaml; `external-wait-covers-merge-request-lifecycle`)."""

    MR_OPEN_DRAFT = "mr.open_draft"
    MR_SYNC = "mr.sync"
    MR_CI = "mr.ci"
    MR_AUTOMATED_REVIEW = "mr.automated_review"
    MR_MARK_READY = "mr.mark_ready"
    MR_EXTERNAL_APPROVAL = "mr.external_approval"
    MR_MERGE = "mr.merge"
    MR_POST_MERGE_CI = "mr.post_merge_ci"
    CI_PIPELINE = "ci.pipeline"

    @property
    def waits(self) -> bool:
        """Whether this target observes an external condition, and so runs as
        an external wait (`external-wait-covers-merge-request-lifecycle`).
        `mr.merge` is one: its pipeline, its approval and its landing are all
        conditions outside Kraft."""
        return self in _WAIT_TARGETS

    @property
    def summary(self) -> str:
        """One line on what the target does, for the editor that offers it."""
        return _FORGE_SUMMARIES[self]


_FORGE_SUMMARIES = {
    ForgeAction.MR_OPEN_DRAFT: "Open the item's merge request as a draft",
    ForgeAction.MR_SYNC: "Push the branch and rewrite the merge request's description",
    ForgeAction.MR_CI: "Wait for the merge request's CI to pass",
    ForgeAction.MR_AUTOMATED_REVIEW: "Wait for the repo's automated reviewer",
    ForgeAction.MR_MARK_READY: "Mark the draft merge request ready for review",
    ForgeAction.MR_EXTERNAL_APPROVAL: "Wait for a person to approve the merge request",
    ForgeAction.MR_MERGE: "Merge, then wait until the merge lands",
    ForgeAction.MR_POST_MERGE_CI: "Wait for CI on the base branch after the merge",
    ForgeAction.CI_PIPELINE: "Wait for one CI pipeline, by id",
}

_WAIT_TARGETS = frozenset(
    {
        ForgeAction.MR_CI,
        ForgeAction.MR_AUTOMATED_REVIEW,
        ForgeAction.MR_EXTERNAL_APPROVAL,
        ForgeAction.MR_MERGE,
        ForgeAction.MR_POST_MERGE_CI,
        ForgeAction.CI_PIPELINE,
    }
)


class AgentInput(StrEnum):
    """What Kraft hands an agent task beyond its prompt, when the task asks for
    it by name. Declared on the task rather than keyed on a task's name or
    role, which is the indirection V1 deletes (Ruling 47).

    * `review_package` -- the change under review written out to a file, its
      path in `$KRAFT_REVIEW_PACKAGE`: the whole branch since `base_ref`, then
      from a task's second session on only what changed since its previous
      one (`review-package-is-delivered-to-a-task-that-declares-it`).
    * `carried_findings` -- the findings the node's last measurement reported,
      each with its stable tag, so a reworded repeat can be reported as the
      same finding (`carried-findings-are-delivered-to-a-reviewing-task`).
    * `previous_review` -- the task's own previous completed session's result
      file and summary, by path
      (`continuity-note-is-delivered-to-a-resumed-reviewer`).
    * `bot_feedback` -- what the node's `mr.automated_review` wait collected
      from the review bots once they settled, written to a file whose path is in
      `$KRAFT_BOT_FEEDBACK`
      (`automated-review-collects-when-a-later-task-reads-it`).
    * `triage_verdict` -- where the node's triage of that feedback wrote its
      latest verdict, by path, for the review brief to report what the triage
      declined (`triage-verdict-is-delivered-to-the-review-brief`).
    * `pr_rules` -- where the repository keeps its own rules for driving a pull
      request, by path: its committed steward or babysit skill
      (`pr-rules-are-pointed-at-by-path`)."""

    REVIEW_PACKAGE = "review_package"
    CARRIED_FINDINGS = "carried_findings"
    PREVIOUS_REVIEW = "previous_review"
    BOT_FEEDBACK = "bot_feedback"
    TRIAGE_VERDICT = "triage_verdict"
    PR_RULES = "pr_rules"

    @property
    def summary(self) -> str:
        """One line on what the input hands the agent, for the editor that offers it."""
        return _INPUT_SUMMARIES[self]


_INPUT_SUMMARIES = {
    AgentInput.REVIEW_PACKAGE: "The change under review, written to a file",
    AgentInput.CARRIED_FINDINGS: "The findings the node's last measurement reported",
    AgentInput.PREVIOUS_REVIEW: "This task's previous result and summary",
    AgentInput.BOT_FEEDBACK: "What the review bots said on the merge request, once they settled",
    AgentInput.TRIAGE_VERDICT: "Where the triage of the review bots' feedback wrote its verdict",
    AgentInput.PR_RULES: "Where the repository keeps its rules for pull requests, if it does",
}


class TaskScope(StrEnum):
    """`task-may-explicitly-fan-out-by-repository`: fan-out is opt-in, so
    `ONCE` -- the work item's ordinary execution context -- is the default."""

    ONCE = "once"
    EACH_REPOSITORY = "each_repository"


class ExecutionMode(StrEnum):
    """`changed-test-scope-verification-is-sequential-by-default`."""

    SEQUENTIAL = "sequential"
    PARALLEL = "parallel"


#: Every V1 model: no unknown keys (a typo is an error, not a silently ignored
#: field) and no coercion, except where a field explicitly opts out to accept a
#: YAML string for a closed vocabulary.
_CONFIG = ConfigDict(strict=True, extra="forbid")
_LOOSE = Field(strict=False)


class SteeringProfile(BaseModel):
    """One `library.yaml` `steering:` entry: composable guidance a task
    selects by name (`agent-task-may-select-one-skill` keeps the *skill* single;
    steering is where additional guidance goes)."""

    model_config = _CONFIG

    instructions: StrictStr = Field(min_length=1)


class PollingPolicy(BaseModel):
    model_config = _CONFIG

    initial_interval: Duration | None = None
    max_interval: Duration | None = None

    @model_validator(mode="after")
    def _initial_within_max(self) -> Self:
        if (
            self.initial_interval is not None
            and self.max_interval is not None
            and self.initial_interval > self.max_interval
        ):
            raise ValueError(
                f"initial_interval {self.initial_interval} must not exceed "
                f"max_interval {self.max_interval}"
            )
        return self


class WaitPolicy(BaseModel):
    """`external-wait-has-configurable-timeout-and-polling`: a wait's polling.
    Its timeout is its task's own `policy: total_time_cap_minutes` (Ruling
    196); a `timeout:` written here before that is read as one
    (`ForgeTask._retired_wait_timeout`)."""

    model_config = _CONFIG

    polling: PollingPolicy = Field(default_factory=PollingPolicy)


#: The grace period of a review wait that authors none.
DEFAULT_GRACE = timedelta(seconds=60)


@dataclass(frozen=True)
class WaitBounds:
    """One external wait's resolved timeout and polling bounds
    (`external-wait-has-configurable-timeout-and-polling`).

    The next observation comes `initial_interval` after the first, then
    doubles, never past `max_interval` (`external-waits-use-a-shared-due-
    scheduler`)."""

    timeout: timedelta
    initial_interval: timedelta
    max_interval: timedelta

    @classmethod
    def from_seconds(cls, *, timeout: float, initial: float, maximum: float) -> WaitBounds:
        return cls(
            timedelta(seconds=timeout), timedelta(seconds=initial), timedelta(seconds=maximum)
        )

    def interval_after(self, observation: int) -> timedelta:
        """The gap after the `observation`-th (1-based) pending observation."""
        return min(self.initial_interval * 2 ** (observation - 1), self.max_interval)


#: What a wait that authors no `wait:` runs under. 90 minutes (Kraft-7xpv4):
#: the 30-minute default this replaces stopped real pipelines that would have
#: gone green -- this repository's own CI finishes near 30 minutes with a
#: queued or retried job eating the margin, and its author raised a live
#: install to 60. 90 is the design's own seeded CI timeout, three times the
#: observed run, and a stop that comes too late costs less than one that pages
#: a human over a pipeline about to pass.
DEFAULT_WAIT = WaitBounds(
    timeout=timedelta(minutes=90),
    initial_interval=timedelta(seconds=30),
    max_interval=timedelta(minutes=5),
)


def retired_keys(data: object, at: str = "") -> list[str]:
    """Where `data` -- an authored chain or library mapping -- still writes a
    key Ruling 196 retired: a wait's `timeout` and `wait_timeout_minutes`.
    They still read, with a warning; a write that sets one is refused
    (`PUT /templates/chains/{id}`), naming what replaced it."""
    found: list[str] = []
    if isinstance(data, dict):
        for key, value in data.items():
            where = f"{at}.{key}" if at else str(key)
            if key == RETIRED_WAIT_TIMEOUT or (
                key == "timeout" and at.rsplit(".", 1)[-1] == "wait"
            ):
                found.append(where)
            found += retired_keys(value, where)
    elif isinstance(data, list):
        for i, value in enumerate(data):
            found += retired_keys(value, f"{at}[{i}]")
    return found


class TaskBase(BaseModel):
    """What every task kind carries. `kind` itself is declared by each concrete
    model as a `Literal`, which is what makes the union discriminated
    (`task-kinds-are-discriminated`)."""

    model_config = _CONFIG

    id: Identifier
    scope: Annotated[TaskScope, _LOOSE] = TaskScope.ONCE
    steering: list[QualifiedIdentifier] = Field(default_factory=list)
    #: Task-level recovery: the nearest handler for this task's own failure
    #: (`nearest-recovery-handler-wins`). Only a task in one of an execution
    #: node's own steps may declare one; every other position refuses it
    #: (`_refuse_nested_handlers`), since a handler inside a handler, a fix
    #: loop or a dedicated slot has no failure of its own to recover.
    on_failure: RecoveryPlan | None = None
    #: The task scope's own policy, applied last
    #: (`policy-is-layered-by-execution-scope`). Its recovery plan inherits it.
    policy: TaskPolicyOverride | None = None
    #: `task-step-and-node-are-skippable-by-default`: an operator may skip this
    #: component unless it says `false` here.
    skippable: StrictBool = True
    icon: Icon | None = None
    #: The earlier tasks whose `outputs` this one reads, as `step.task` (a
    #: writer in this task's own node) or `node.step.task` (anywhere). An agent
    #: or subprocess task reads them; `Chain` checks each names a writer that
    #: runs before this task (`_reads_name_earlier_writers`).
    reads: list[StrictStr] = Field(default_factory=list)

    #: Whether this kind delivers `reads` to the task. Builtin tasks and forge
    #: tasks but `ci.pipeline` refuse a non-empty list, so the Config tab hides
    #: the key there (`takes_reads`).
    TAKES_READS: ClassVar[bool] = False

    def takes_reads(self) -> bool:
        """Whether this task delivers `reads`: its kind's `TAKES_READS`, which
        a forge task narrows by its target."""
        return self.TAKES_READS

    def takes_reply_timeout(self) -> bool:
        """Whether this task reads `policy.reply_timeout_minutes`: only the review
        wait does (a reply round's wait for the bots' answers)."""
        return False

    #: What only an agent launch reads, as `sources` names it (a policy cap as
    #: `policy.<cap>`). Steering is text for an agent's prompt, and the
    #: harness allowlist, the spend caps, the tool lists and the grants bound
    #: an agent launch: a subprocess, builtin or forge task runs none
    #: (`executor.dispatch`). Empty for an agent task.
    AGENT_ONLY: ClassVar[frozenset[str]] = frozenset(
        {
            "steering",
            "policy.allowed_harnesses",
            "policy.token_budget",
            "policy.budget_usd",
            "policy.allowed_tools",
            "policy.deny_tools",
            "policy.grants",
        }
    )

    def unread(self) -> frozenset[str]:
        """What this task accepts but nothing reads: its kind's `AGENT_ONLY`.
        An `on_failure` recovery runs under this task's policy scope
        (`_handler_steps`), so with one the caps bound its repair agent and
        only `steering` goes unread. A kind that takes no `reads` adds that
        key. The chain editor's Config tab leaves these out unless the file
        sets one."""
        agent_only = (
            self.AGENT_ONLY & {"steering"} if self.on_failure is not None else self.AGENT_ONLY
        )
        agent_only = agent_only if self.takes_reads() else agent_only | {"reads"}
        return (
            agent_only
            if self.takes_reply_timeout()
            else agent_only | {"policy.reply_timeout_minutes"}
        )

    def for_recovery(self) -> frozenset[str]:
        """The caps this task does not read but its `on_failure` recovery runs
        under: the Config tab says so on their rows."""
        return self.AGENT_ONLY - self.unread() - {"steering"}

    @model_validator(mode="before")
    @classmethod
    def _read_only_is_not_a_task_field(cls, data: object) -> object:
        # Named, not left to `extra="forbid"`: the fix is one level up.
        if isinstance(data, dict) and "read_only" in data:
            raise ValueError(
                "set read_only on the step: tasks in a step share one worktree, "
                "so a task-level check would fail on a sibling's writes"
            )
        return data

    @model_validator(mode="after")
    def _reads_are_qualified(self) -> Self:
        resolve_reads("_", self.reads)
        if self.reads and not self.takes_reads():
            raise ValueError(
                f"reads: only an agent, subprocess or {ForgeAction.CI_PIPELINE.value} task "
                "reads outputs"
            )
        return self


#: `outputs.files` names a plain relative path; `variables.env` is Kraft's own.
VARIABLES_FILE = "variables.env"
_VARIABLE_NAME = re.compile(r"[A-Z][A-Z0-9_]*")
_GLOB = re.compile(r"[*?\[\]{}]")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class OutputsDecl(BaseModel):
    """What a task leaves behind for a later task's `reads`: files named inside
    `$KRAFT_OUTPUT_DIR`, and keys of its `variables.env`. Kraft checks and
    snapshots them when the task ends (`kraft.outputs`)."""

    model_config = _CONFIG

    files: list[StrictStr] = Field(default_factory=list)
    variables: list[StrictStr] = Field(default_factory=list)

    @model_validator(mode="after")
    def _declares_something(self) -> Self:
        if not self.files and not self.variables:
            raise ValueError("outputs: declare at least one of files and variables")
        seen: set[str] = set()
        for name in self.files:
            _plain_relative(name)
            if name.casefold() == VARIABLES_FILE:
                raise ValueError(f"outputs.files: {VARIABLES_FILE} is Kraft's; declare variables")
            if name.casefold() in seen:
                raise ValueError(f"outputs.files: {name!r} repeats a name, or differs only by case")
            seen.add(name.casefold())
        for name in self.files:
            if any(other.casefold().startswith(f"{name.casefold()}/") for other in self.files):
                raise ValueError(f"outputs.files: {name!r} is a file and also a folder of another")
        for key in self.variables:
            if not _VARIABLE_NAME.fullmatch(key):
                raise ValueError(f"outputs.variables: {key!r} must match [A-Z][A-Z0-9_]*")
        if len(set(self.variables)) != len(self.variables):
            raise ValueError("outputs.variables: a name is declared twice")
        return self


def _plain_relative(name: str) -> None:
    """Refuse a file name that is not a plain path inside the output folder."""
    parts = name.split("/")
    if (
        not name
        or name.startswith("/")
        or any(part in ("", ".", "..") for part in parts)
        or _GLOB.search(name)
        or _CONTROL.search(name)
        or "\\" in name
    ):
        raise ValueError(
            f"outputs.files: {name!r} must be a plain relative path inside the output folder"
        )


def resolve_reads(node_id: str, reads: Sequence[str]) -> tuple[str, ...]:
    """The writer task paths `reads` names, read from the node `node_id`: a
    two-segment entry (`step.task`) is that node's own, a three-segment one
    (`node.step.task`) is kept as written. Anything else is refused. Read from
    a group's body node (`group.node`), a three-segment entry names a sibling
    body node, so it is kept under the group."""
    group = node_id.rpartition(PATH_SEPARATOR)[0]
    out = []
    for entry in reads:
        parts = entry.split(PATH_SEPARATOR)
        if not 2 <= len(parts) <= 3 or not all(parts):
            raise ValueError(
                f"reads: {entry!r} must be step.task or node.step.task, never a bare task id "
                "or more than three segments"
            )
        if len(parts) == 2:
            out.append(f"{node_id}{PATH_SEPARATOR}{entry}")
        else:
            out.append(f"{group}{PATH_SEPARATOR}{entry}" if group else entry)
    return tuple(out)


class TestSuite(StrEnum):
    """Which of a test scope's commands `kraft.verify_changed_test_scopes`
    runs: its `targeted_command` where it has one (`TARGETED`), or always its
    full `command` (`FULL`)."""

    __test__ = False  # pytest would collect a class named `Test*` imported into a test module

    TARGETED = "targeted"
    FULL = "full"


class BuiltinTask(TaskBase):
    kind: Literal[TaskKind.BUILTIN]
    ref: Annotated[BuiltinAction, _LOOSE]
    execution: Annotated[ExecutionMode, _LOOSE] = ExecutionMode.SEQUENTIAL
    suite: Annotated[TestSuite, _LOOSE] = TestSuite.TARGETED

    @model_validator(mode="after")
    def _suite_only_on_the_verify_task(self) -> Self:
        # The default is not refused: a stored chain dumps it onto every task.
        if self.ref is not BuiltinAction.VERIFY_CHANGED_TEST_SCOPES and (
            self.suite is not TestSuite.TARGETED
        ):
            raise ValueError(
                f"suite: only {BuiltinAction.VERIFY_CHANGED_TEST_SCOPES.value} takes a suite, "
                f"not {self.ref.value}"
            )
        return self


class AgentTask(TaskBase):
    AGENT_ONLY: ClassVar[frozenset[str]] = frozenset()
    TAKES_READS: ClassVar[bool] = True

    kind: Literal[TaskKind.AGENT]
    harness: Identifier
    prompt: StrictStr = Field(min_length=1)
    #: One skill, never a list (`agent-task-may-select-one-skill`). Not an
    #: `Identifier`: a skill name is namespace-qualified, `namespace:skill`.
    skill: StrictStr | None = None
    #: The Kraft-owned output contract, supplied before skill and steering
    #: (`agent-task-contract-precedes-skill-and-steering`).
    produces: Identifier | None = None
    #: The two routes to a model, one per task: `profile:` (an agent profile
    #: in `harnesses.yaml`, read live at launch -- Kraft-ps1ao), or its own
    #: `model:`/`effort:`. `extends` keeps them apart (`displaced_route`).
    profile: QualifiedIdentifier | None = None
    model: StrictStr | None = None
    effort: StrictStr | None = None
    #: Inputs Kraft delivers to this task (`AgentInput`), e.g.
    #: `inputs: [review_package]`.
    inputs: list[Annotated[AgentInput, _LOOSE]] = Field(default_factory=list)
    #: Tried in order when a launch is rate-limited or its harness unavailable
    #: (`fallback-is-opt-in`). `None` is unset; `[]` is "none".
    fallback: list[FallbackEntry] | None = None
    #: What this task leaves for a later task's `reads`. Not on a fan-out task
    #: (`_outputs_not_on_fan_out`) and not in a handler slot (`_refuse_outputs`).
    outputs: OutputsDecl | None = None

    @model_validator(mode="after")
    def _outputs_not_on_fan_out(self) -> Self:
        _refuse_outputs_on_fan_out(self)
        return self

    @model_validator(mode="after")
    def _one_route(self) -> Self:
        if self.profile is not None and (self.model is not None or self.effort is not None):
            raise ValueError(
                f"selects profile {self.profile!r} and sets model/effort itself; a task "
                "takes its model from one or the other"
            )
        return self


def _refuse_outputs_on_fan_out(task: AgentTask | SubprocessTask) -> None:
    if task.outputs is not None and task.scope is not TaskScope.ONCE:
        raise ValueError(
            f"outputs: task {task.id!r} runs once per repository; "
            "a fan-out task cannot declare outputs"
        )


#: An agent task's two routes to a model (`AgentTask.profile`).
_ROUTES = (("profile",), ("model", "effort"))


def displaced_route(nearer: Mapping[str, object]) -> tuple[str, ...]:
    """The keys an inherited task loses under `nearer`, a layer that picks a
    route: the nearer layer's route wins whole, so a `profile:` drops the
    inherited `model`/`effort` and either of those drops the inherited
    `profile` (Kraft-ps1ao). Empty when `nearer` picks neither."""
    for route, other in (_ROUTES, _ROUTES[::-1]):
        if any(k in nearer for k in route):
            return other
    return ()


class SubprocessTask(TaskBase):
    TAKES_READS: ClassVar[bool] = True

    kind: Literal[TaskKind.SUBPROCESS]
    command: StrictStr = Field(min_length=1)
    #: See `AgentTask.outputs`.
    outputs: OutputsDecl | None = None

    @model_validator(mode="after")
    def _outputs_not_on_fan_out(self) -> Self:
        _refuse_outputs_on_fan_out(self)
        return self


#: `ForgeTask.pipeline` taken from a step output: `$NAME` or `${NAME}`, and
#: nothing around it.
PIPELINE_VAR = re.compile(r"\$(?:\{([A-Z][A-Z0-9_]*)\}|([A-Z][A-Z0-9_]*))")


def pipeline_variable(value: str | None) -> str | None:
    """The variable name a `pipeline` value reads, or None for a literal id."""
    match = PIPELINE_VAR.fullmatch(value or "")
    return (match[1] or match[2]) if match else None


class ReviewWaitConfig(BaseModel):
    """`mr.automated_review`'s own keys (`forge-task-config-is-per-target`)."""

    model_config = _CONFIG

    #: The reviewers it waits for when neither the item's node override nor the
    #: repository's `automated_review:` names any. Which, never how each is read
    #: (`automated-review-implementation-is-not-template-configuration`). `[]`
    #: expects none.
    reviewers: list[Reviewer] | None = None
    #: Also push the branch and read the merge request's pipeline at every
    #: check, ending on a red pipeline or a conflict; the node's own `mr.ci`
    #: task, in a later step, stays the owner of CI
    #: (`watch-ci-is-only-on-a-review-wait-ahead-of-its-ci-wait`).
    watch_ci: StrictBool = False
    #: How long a review bot must stay quiet after its last activity on the head.
    grace_period: Duration | None = None


class PipelineWaitConfig(BaseModel):
    """`ci.pipeline`'s own key: the id of the one pipeline it waits for (a
    GitLab pipeline `id`, a GitHub Actions run id), as digits or a `$NAME`."""

    model_config = _CONFIG

    pipeline: StrictStr

    @field_validator("pipeline", mode="before")
    @classmethod
    def _unquoted_pipeline_id(cls, value: object) -> object:
        """`pipeline: 12345`, unquoted, is how an author writes an id: YAML
        reads an integer, which is the digits it means."""
        return str(value) if isinstance(value, int) and not isinstance(value, bool) else value


#: The one place a target names its config. A target missing here takes none.
CONFIG_OF: dict[ForgeAction, type[BaseModel]] = {
    ForgeAction.MR_AUTOMATED_REVIEW: ReviewWaitConfig,
    ForgeAction.CI_PIPELINE: PipelineWaitConfig,
}
#: Every key a forge task's `config` knows. Another target's one is a clear when
#: null or false; anything else is refused.
CONFIG_KEYS = frozenset(k for shape in CONFIG_OF.values() for k in shape.model_fields)
#: The keys `config` replaced, flat on the task (Kraft-nghnx); `grace_period`
#: was on `wait`.
_FLAT = ("reviewers", "watch_ci", "pipeline")


def _unset(value: object) -> bool:
    # By identity: `0` is not `false`.
    return value is None or value is False


def lift_config(task: Mapping, *, stored: bool) -> tuple[dict, tuple[str, ...]]:
    """`task` with its flat `reviewers`, `watch_ci`, `pipeline` and
    `wait.grace_period` moved under `config`, and the flat names it moved
    (`flat-forge-keys-read-as-config`). Only a mapping whose `kind` is `forge`
    or absent (inherited through `extends`) is touched. A `stored` snapshot
    dumped every flat key, unset ones too: those are dropped there, not
    lifted. A flat key beside the same key under `config` is refused, naming
    the key as written. `config` takes the place of the first moved key, or
    follows `wait` when only `wait.grace_period` moved."""
    task = dict(task)
    config = task.get("config")
    if task.get("kind", TaskKind.FORGE) != TaskKind.FORGE or not (
        config is None or isinstance(config, Mapping)
    ):
        return task, ()
    wait = task.get("wait")
    nested = isinstance(wait, Mapping) and "grace_period" in wait
    found = {k: v for k, v in task.items() if k in _FLAT}  # in the task's order
    if nested:
        found["grace_period"] = wait["grace_period"]
    if not found:
        return task, ()
    keep = {k: v for k, v in found.items() if not (stored and _unset(v))}
    named = {k: "wait.grace_period" if k == "grace_period" else k for k in keep}
    for key in keep:
        if config is not None and key in config:
            raise ValueError(f"{named[key]}: set it once, under config")
    lifted: dict = {}
    for key, value in task.items():
        if key in _FLAT:
            if keep and key in keep and "config" not in lifted and "config" not in task:
                lifted["config"] = None  # its place; filled below
            continue
        if key == "wait" and nested:
            rest = {k: v for k, v in wait.items() if k != "grace_period"}
            if rest:
                lifted["wait"] = rest
            if "grace_period" in keep and set(keep) == {"grace_period"} and "config" not in task:
                lifted["config"] = None
            continue
        lifted[key] = value
    if not keep:
        return lifted, ()
    lifted["config"] = {**(config or {}), **keep}
    return lifted, tuple(named.values())


def lift_tasks(data: dict) -> list[str]:
    """Lift every task mapping of a chain or library mapping `data` in place
    (`lift_config`, as written) and return the moved paths, `<where>.<flat
    name>`, `<where>` being the ids and slot names walked through. The walk
    goes by position, never by key name: a library task named `pipeline`
    stays a task. A task `lift_config` refuses is left as written, for the
    model to refuse at the task; anything that is not the container expected
    is skipped, so a malformed file still reaches the loader's own error. It
    mirrors `drafts.authored._walk`, which visits containers instead."""
    moved: list[str] = []

    def at(where: str, name: object) -> str:
        return f"{where}.{name}" if where else str(name)

    def entries(value: object) -> list[dict]:
        return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []

    def task(t: dict, where: str) -> None:
        try:
            lifted, names = lift_config(t, stored=False)
        except ValueError:
            lifted, names = t, ()
        if names:
            t.clear()
            t.update(lifted)
            moved.extend(at(where, n) for n in names)
        if isinstance(t.get("on_failure"), dict):
            shape(t["on_failure"], at(where, "on_failure"))

    def listed(t: dict, where: str) -> None:
        task(t, at(where, t["id"]) if isinstance(t.get("id"), str) else where)

    def step(s: dict, where: str) -> None:
        for t in entries(s.get("tasks")):
            listed(t, where)
        if isinstance(s.get("on_failure"), dict):
            shape(s["on_failure"], at(where, "on_failure"))

    def shape(c: dict, where: str) -> None:
        for t in entries(c.get("tasks")):
            listed(t, where)
        for s in entries(c.get("steps")):
            step(s, at(where, s["id"]) if isinstance(s.get("id"), str) else where)
        if isinstance(c.get(JUDGE_SEGMENT), dict):
            task(c[JUDGE_SEGMENT], at(where, JUDGE_SEGMENT))

    def node(n: dict, where: str) -> None:
        shape(n, where)
        for key in ("on_failure", "fix_loop"):
            if isinstance(n.get(key), dict):
                shape(n[key], at(where, key))
        for key in ("escalation", AUTO_REVIEW_SEGMENT):
            if isinstance(n.get(key), dict):
                task(n[key], at(where, key))
        for key, slot in (("on_base_changed", "on_conflict"), ("on_merge_rejected", "repair")):
            handler = n.get(key)
            if isinstance(handler, dict) and isinstance(handler.get(slot), dict):
                shape(handler[slot], at(where, f"{key}.{slot}"))

    def named(n: dict, where: str) -> str:
        return at(where, n["id"]) if isinstance(n.get("id"), str) else where

    nodes = data.get("nodes")
    if isinstance(nodes, dict):  # a library's section
        for name, n in nodes.items():
            if isinstance(n, dict):
                node(n, at("nodes", name))
    for n in entries(nodes):
        node(n, named(n, ""))
    for entry in entries(data.get("add")):
        if isinstance(entry.get("node"), dict):
            node(entry["node"], named(entry["node"], "add"))
    overrides = data.get("overrides")
    for path, value in overrides.items() if isinstance(overrides, dict) else ():
        if isinstance(value, dict):
            task(value, at("overrides", path))
            shape(value, at("overrides", path))
    # A library's sections; a chain has none.
    for section, walk in (("steps", step), ("tasks", task)):
        if isinstance(data.get(section), dict):
            for name, value in data[section].items():
                if isinstance(value, dict):
                    walk(value, at(section, name))
    return moved


class ForgeTask(TaskBase):
    kind: Literal[TaskKind.FORGE]
    target: Annotated[ForgeAction, _LOOSE]
    wait: WaitPolicy | None = None
    #: The target's own keys: a `ReviewWaitConfig` on `mr.automated_review`, a
    #: `PipelineWaitConfig` on `ci.pipeline`, none on any other target
    #: (`forge-task-config-is-per-target`).
    config: ReviewWaitConfig | PipelineWaitConfig | None = None

    @model_validator(mode="before")
    @classmethod
    def _flat_config(cls, data: object, info: ValidationInfo) -> object:
        """The flat form, read as `config` (`flat-forge-keys-read-as-config`).
        Silent: what reaches the model directly is Kraft's own record or input
        a seam already lifted, and warned about."""
        if not isinstance(data, dict):
            return data
        stored = bool((info.context or {}).get("stored_snapshot"))
        return lift_config(data, stored=stored)[0]

    @field_validator("config", mode="before")
    @classmethod
    def _config_of_its_target(cls, value: object, info: ValidationInfo) -> object:
        """The target's class validates its config; another target's known key
        is a clear when null or false and refused otherwise. Raised here, not
        on the model, so a nested error keeps its `config` segment."""
        target = info.data.get("target")
        if target is None or not isinstance(value, dict):
            return value  # the target's own error, or the union's
        shape = CONFIG_OF.get(target)
        own = shape.model_fields if shape is not None else {}
        for key, item in value.items():
            if key in CONFIG_KEYS and key not in own and not _unset(item):
                takes = ", ".join(own) or "none"
                raise ValidationError.from_exception_data(
                    cls.__name__,
                    [
                        InitErrorDetails(
                            type=PydanticCustomError(
                                "config_key",
                                "not an option of {target}, whose config takes {takes}",
                                {"target": target.value, "takes": takes},
                            ),
                            loc=(key,),  # pydantic prefixes `config`
                            input=item,
                        )
                    ],
                )
        kept = {k: v for k, v in value.items() if k in own or k not in CONFIG_KEYS}
        if shape is None:
            if kept:  # an unknown key, on a target with no config
                key = next(iter(kept))
                raise ValidationError.from_exception_data(
                    cls.__name__,
                    [InitErrorDetails(type="extra_forbidden", loc=(key,), input=kept[key])],
                )
            return None
        return shape.model_validate(kept, context=info.context)

    def takes_reads(self) -> bool:
        return self.target is ForgeAction.CI_PIPELINE

    def takes_reply_timeout(self) -> bool:
        return self.target is ForgeAction.MR_AUTOMATED_REVIEW

    @model_validator(mode="after")
    def _ci_pipeline_takes_its_id(self) -> Self:
        if self.target is not ForgeAction.CI_PIPELINE:
            return self
        if self.pipeline is None:
            raise ValueError(
                f"config.pipeline: a {ForgeAction.CI_PIPELINE.value} task needs its pipeline id"
            )
        if not (re.fullmatch(r"[0-9]+", self.pipeline) or pipeline_variable(self.pipeline)):
            raise ValueError("config.pipeline: must be a pipeline id (digits only) or a $NAME")
        if self.scope is not TaskScope.ONCE:
            raise ValueError(
                f"scope: a {ForgeAction.CI_PIPELINE.value} task waits for one pipeline "
                "and cannot run once per repository"
            )
        return self

    @property
    def reviewers(self) -> list[Reviewer] | None:
        """`config.reviewers` on a review wait; `None` otherwise."""
        return self.config.reviewers if isinstance(self.config, ReviewWaitConfig) else None

    @property
    def watch_ci(self) -> bool:
        """`config.watch_ci` on a review wait; `False` otherwise."""
        return isinstance(self.config, ReviewWaitConfig) and self.config.watch_ci

    @property
    def pipeline(self) -> str | None:
        """`config.pipeline` on a pipeline wait; `None` otherwise."""
        return self.config.pipeline if isinstance(self.config, PipelineWaitConfig) else None

    @property
    def grace(self) -> timedelta:
        """`config.grace_period`: how long a review bot must stay quiet to be
        finished with a push; `DEFAULT_GRACE` when unset."""
        config = self.config
        if isinstance(config, ReviewWaitConfig) and config.grace_period is not None:
            return config.grace_period
        return DEFAULT_GRACE

    @model_validator(mode="before")
    @classmethod
    def _retired_wait_timeout(cls, data: object) -> object:
        """A `wait: timeout:` written before Ruling 196 -- an installed
        `library.yaml` seeded before it, a snapshot frozen before it -- reads
        as the task's own `policy: total_time_cap_minutes`, rounded up to a
        whole minute, unless the task already sets one. `PUT /templates`
        refuses it in a chain being saved (`retired_keys`)."""
        if not isinstance(data, dict) or not isinstance(data.get("wait"), dict):
            return data
        wait = dict(data["wait"])
        if "timeout" not in wait:
            return data
        raw = wait.pop("timeout")
        data = {**data, "wait": wait}
        if raw is None:
            return data
        minutes = math.ceil(_duration(raw).total_seconds() / 60)
        deprecated(
            "%s: wait.timeout is deprecated (Ruling 196) and read as "
            "policy.total_time_cap_minutes %s; move it there",
            data.get("id", "a forge task"),
            minutes,
        )
        policy = data.get("policy")
        policy = dict(policy) if isinstance(policy, dict) else {}
        policy.setdefault("total_time_cap_minutes", minutes)
        return {**data, "policy": policy}

    def wait_bounds(self, policy: InstancePolicy) -> WaitBounds:
        """This wait's bounds under `policy`, the task's own resolved policy.
        Its timeout is the task's `total_time_cap_minutes` (Ruling 196), which
        the ratchet already held under every enclosing cap, and which
        `InstancePolicy.at_level` already filled from the tasks' default or
        maximum; a wait with none anywhere takes `DEFAULT_WAIT`'s."""
        wait = self.wait or WaitPolicy()
        timeout = (
            timedelta(minutes=policy.total_time_cap_minutes)
            if policy.total_time_cap_minutes is not None
            else DEFAULT_WAIT.timeout
        )
        initial = wait.polling.initial_interval or DEFAULT_WAIT.initial_interval
        maximum = wait.polling.max_interval or max(DEFAULT_WAIT.max_interval, initial)
        return WaitBounds(timeout=timeout, initial_interval=initial, max_interval=maximum)


AnyTask = Annotated[
    BuiltinTask | AgentTask | SubprocessTask | ForgeTask, Field(discriminator="kind")
]


class Step(BaseModel):
    """One ordered group whose tasks run concurrently
    (`exec-node-orders-concurrent-task-groups`)."""

    model_config = _CONFIG

    id: Identifier
    tasks: list[AnyTask] = Field(min_length=1)
    #: Step-level recovery: the handler for a failed task in this step that
    #: declares none of its own (`nearest-recovery-handler-wins`).
    on_failure: RecoveryPlan | None = None
    #: Applied between the node's policy and each task's; its recovery plan
    #: inherits it.
    policy: TaskPolicyOverride | None = None
    #: `task-step-and-node-are-skippable-by-default`: an operator may skip this
    #: component unless it says `false` here.
    skippable: StrictBool = True
    #: The step's tasks must leave the worktree as they found it, checked
    #: around all of them together (`executor.read_only`).
    read_only: StrictBool = False
    icon: Icon | None = None
    #: Where this runs: a machine name, "any" or "local" (the default). The most specific of
    #: chain, node and step wins; see kraft.remote.placement.
    runner: RUNNER | None = None

    @model_validator(mode="after")
    def _local_identifiers(self) -> Self:
        _not_reserved(self.id)
        _unique("task", [t.id for t in self.tasks])
        return self


class ExecutionShape(BaseModel):
    """A container that runs tasks: an execution node, a recovery plan, or a
    fix loop. Exactly one of `tasks` or `steps`, never both and never neither
    (`exec-node-requires-one-execution-shape`, `recovery-plan-supports-task-
    groups-or-steps`, `fix-loop-supports-one-ordered-repair-shape`). Both
    default to `None` rather than `[]`, so "present but empty" stays
    distinguishable from "not this shape"."""

    model_config = _CONFIG

    tasks: list[AnyTask] | None = None
    steps: list[Step] | None = None

    @model_validator(mode="after")
    def _one_execution_shape(self) -> Self:
        present = [name for name in ("tasks", "steps") if getattr(self, name) is not None]
        if len(present) != 1:
            raise ValueError(
                "define exactly one of 'tasks' or 'steps'"
                + (f", not {present}" if present else ", not neither")
            )
        if present == ["tasks"]:
            if not self.tasks:
                raise ValueError("'tasks' must not be empty")
            _unique("task", [t.id for t in self.tasks])
        else:
            if not self.steps:
                raise ValueError("'steps' must not be empty")
            _unique("step", [s.id for s in self.steps])
        return self

    def resolve_steps(
        self, prefix: str, scopes: Scopes = (), runner: str | None = None
    ) -> tuple[ResolvedStep, ...]:
        """This container's ordered steps and their tasks, each at its canonical
        path under `prefix`, with a `tasks` group normalized to one step named
        `main` (`task-group-shorthand-resolves-to-one-step`). `Step` itself
        refuses the reserved id, so that `main` step is built past validation --
        deliberately: the reservation exists exactly so that this construction
        is the only thing that can occupy it.

        `scopes` are the policy overrides enclosing this container, broadest
        first; each step and task appends its own, and a recovery plan inherits
        the scopes of the step or task that declares it. `runner` is the placement
        of whatever owns this container; a step's own wins over it."""
        steps = (
            self.steps
            if self.steps is not None
            else [
                Step.model_construct(
                    id=MAIN_STEP, tasks=list(self.tasks or ()), on_failure=None, policy=None
                )
            ]
        )
        # A read_only recovery plan checks each of its steps, the `main` one a
        # `tasks` shorthand became included.
        every = self._steps_read_only()
        resolved = []
        for step in steps:
            path = f"{prefix}{PATH_SEPARATOR}{step.id}"
            step_scopes = (*scopes, *_own(step.policy))
            step_runner = step.runner or runner
            tasks = []
            for task in step.tasks:
                task_path = f"{path}{PATH_SEPARATOR}{task.id}"
                task_scopes = (*step_scopes, *_own(task.policy))
                tasks.append(
                    ResolvedTask(
                        path=task_path,
                        task=task,
                        on_failure=_handler_steps(
                            task.on_failure, task_path, task_scopes, step_runner
                        ),
                        scopes=task_scopes,
                        runner=step_runner,
                    )
                )
            resolved.append(
                ResolvedStep(
                    path=path,
                    id=step.id,
                    tasks=tuple(tasks),
                    on_failure=_handler_steps(step.on_failure, path, step_scopes, step_runner),
                    scopes=step_scopes,
                    own=step.policy,
                    read_only=step.read_only or every,
                    runner=step_runner,
                )
            )
        return tuple(resolved)

    def own_tasks(self) -> Iterator[AnyTask]:
        """Every task this shape runs directly, whichever form it took."""
        yield from self.tasks or ()
        for step in self.steps or ():
            yield from step.tasks

    def _steps_read_only(self) -> bool:
        """Whether every step this shape resolves to is read_only by the
        shape's own say. Only a recovery plan can say so (`RecoveryPlan`): an
        execution node's `read_only` is checked around its steps together
        (`dispatch.measure_node`), not step by step."""
        return False


#: The policy overrides enclosing one scope, broadest first: a node's own, then
#: its step's, then its task's. The chain's own and every broader layer are
#: already folded into `MaterializedChain.policy`.
Scopes = tuple[TaskPolicyOverride, ...]


def _own(policy: TaskPolicyOverride | None) -> Scopes:
    return (policy,) if policy is not None else ()


def _handler_steps(
    plan: RecoveryPlan | None, owner: str, scopes: Scopes = (), runner: str | None = None
) -> tuple[ResolvedStep, ...]:
    """`plan`'s steps at `<owner>.on_failure`, or none. The plan sits in its
    owner's scope, so it inherits `scopes` and `runner`, the owner's."""
    return (
        plan.resolve_steps(f"{owner}{PATH_SEPARATOR}on_failure", scopes, runner)
        if plan is not None
        else ()
    )


def _refuse_inner_runner(where: str, shape: ExecutionShape | None) -> None:
    """A recovery plan, a fix loop and the like follow their owner's placement."""
    for step in (shape.steps or ()) if shape is not None else ():
        if step.runner is not None:
            raise ValueError(f"{where}: step {step.id!r} sets runner; set runner on the owner")


def _refuse_nested_handlers(where: str, shape: ExecutionShape | None) -> None:
    """A recovery plan, a fix loop and a conflict handler are themselves the
    response to a failure, so nothing inside one may declare `on_failure`
    (`recovery-plan-supports-task-groups-or-steps`: no nested recovery
    handlers). The one place a handler belongs is an execution node's own
    steps and their tasks."""
    if shape is None:
        return
    for step in shape.steps or ():
        if step.on_failure is not None:
            raise ValueError(f"{where}: step {step.id!r} cannot declare its own on_failure")
    for task in shape.own_tasks():
        if task.on_failure is not None:
            raise ValueError(f"{where}: task {task.id!r} cannot declare its own on_failure")
        _refuse_outputs(where, task)


def _refuse_read_only(where: str, shape: ExecutionShape | None) -> None:
    """A fix loop, a conflict handler and a merge-rejection repair write by
    design, so neither they nor a step of theirs may be read_only. An
    `on_failure` plan may: one that only waits, retries or comments."""
    if shape is None:
        return
    if isinstance(shape, RecoveryPlan) and shape.read_only:
        raise ValueError(f"{where} cannot be read_only: it writes by design")
    for step in shape.steps or ():
        if step.read_only:
            raise ValueError(f"{where}: step {step.id!r} cannot be read_only: it writes by design")


def _refuse_outputs(where: str, task: TaskBase) -> None:
    """Only a task in an execution node's own steps can leave outputs: a
    handler may run more than once, or before any reader could name it."""
    if getattr(task, "outputs", None) is not None:
        raise ValueError(f"{where}: task {task.id!r} cannot declare outputs")


def _refuse_handler_on(where: str, task: TaskBase | None) -> None:
    if task is not None and task.on_failure is not None:
        raise ValueError(f"{where} {task.id!r} cannot declare its own on_failure")
    if task is not None:
        _refuse_outputs(where, task)


class RecoveryPlan(ExecutionShape):
    """An `on_failure` handler. No gates and no fix loop by omission; no nested
    handler by `_refuse_nested_handlers` (`recovery-plan-supports-task-groups-
    or-steps`)."""

    #: Every step of the plan must leave the worktree as it found it, each
    #: checked around its own tasks (`executor.read_only`). The one way a
    #: `tasks` shorthand plan says so, its `main` step having no entry of its
    #: own; a `steps` plan may say it here or on each step.
    read_only: StrictBool = False

    @model_validator(mode="after")
    def _no_nested_handler(self) -> Self:
        _refuse_nested_handlers("a recovery plan", self)
        _refuse_inner_runner("a recovery plan", self)
        return self

    def _steps_read_only(self) -> bool:
        return self.read_only

    def every_step_read_only(self) -> bool:
        """Whether nothing this plan runs may change the worktree: the plan
        says read_only, or every one of its steps does."""
        return self.read_only or (bool(self.steps) and all(s.read_only for s in self.steps))


class BaseChangePolicy(BaseModel):
    """`on_base_changed`: what an execution node does when its own work moves
    the worktree base (`base-change-restarts-a-declared-chain-span`).

    `restart_from` names the execution node the chain restarts at -- this one
    or an earlier one, never a later one or a gate (`base-change-restart-
    target-is-backward`, checked by `Chain`, which alone can see the order).

    `on_conflict` is the only way Kraft attempts to resolve a rebase conflict
    (`rebase-conflict-requires-explicit-handler`): a recovery-shaped handler,
    run when a task of this node fails on a conflict. Absent, a conflict is an
    ordinary task failure."""

    model_config = _CONFIG

    restart_from: Identifier
    on_conflict: RecoveryPlan | None = None

    @model_validator(mode="after")
    def _conflict_handler_writes(self) -> Self:
        _refuse_read_only("on_conflict", self.on_conflict)
        _refuse_inner_runner("on_conflict", self.on_conflict)
        return self


class MergeRejectionPolicy(BaseModel):
    """`on_merge_rejected`: what an execution node does when the forge drops
    the merge request it asked to merge from a merge train or merge queue.

    `repair` is a recovery-shaped handler that fixes the branch against the
    target as it is now; then the chain restarts at `restart_from`, which
    must name an *earlier* execution node (checked by `Chain`, which alone can
    see the order): the repaired head goes back through the merge request's
    own checks before it is offered to the forge again. Only a node with an
    `mr.merge` task can have a merge rejected, which `Chain` checks too, on
    the expanded node."""

    model_config = _CONFIG

    restart_from: Identifier
    repair: RecoveryPlan

    @model_validator(mode="after")
    def _repair_writes(self) -> Self:
        _refuse_read_only("on_merge_rejected.repair", self.repair)
        _refuse_inner_runner("on_merge_rejected.repair", self.repair)
        return self


class FixLoop(ExecutionShape):
    model_config = _CONFIG

    #: Optional (`fix-loop-judge-is-optional`), and its runtime configuration
    #: is an ordinary task's (`judge-runtime-is-independent-from-fixer-
    #: runtime`). A named slot, not a step: its canonical segment is the slot's
    #: own name, `judge`, so the authored id never becomes a path segment and
    #: cannot collide with anything. No reserved check belongs here.
    judge: AnyTask | None = None
    max_attempts: Annotated[int, Field(gt=0)] | None = None
    #: Start the loop as soon as one of the node's own steps finishes with eligible
    #: findings, without running the later steps (`dispatch.measure_node`).
    early: bool = False

    @model_validator(mode="after")
    def _no_nested_handler(self) -> Self:
        _refuse_nested_handlers("a fix loop", self)
        _refuse_inner_runner("a fix loop", self)
        _refuse_read_only("a fix loop", self)
        _refuse_handler_on("a fix loop's judge", self.judge)
        if self.judge is not None and self.judge.icon is not None:
            raise ValueError("a fix loop's judge has a fixed icon")
        return self


class ExecNode(ExecutionShape):
    """An ordered node that runs work. Gate-only fields are absent here, so a
    `gate_after` or a `chain_finalized` on an execution node is a schema error
    rather than a silently ignored key (`gate-is-an-ordered-node`)."""

    model_config = _CONFIG

    id: Identifier
    kind: Literal[NodeKind.EXEC]
    on_failure: RecoveryPlan | None = None
    fix_loop: FixLoop | None = None
    #: A bounded escalation task (`stuck-escalation-is-an-exec-node-control`).
    #: `escalation` is the container segment and the task's own id follows it,
    #: so -- unlike a fix loop's judge -- this id *is* a path segment.
    escalation: AnyTask | None = None
    on_base_changed: BaseChangePolicy | None = None
    on_merge_rejected: MergeRejectionPolicy | None = None
    #: The node scope's policy. Everything the node runs inherits it -- its
    #: steps, its recovery plan, its fix loop and judge, its escalation task,
    #: its conflict handler, its merge-rejection repair -- and only here may
    #: `max_attempts`/`timeout_minutes` appear, because they bound this node's
    #: fix loop, and `reply_cap_per_thread`/`reply_rounds_per_head`, its reply rounds.
    policy: TemplatePolicyOverride | None = None
    #: `task-step-and-node-are-skippable-by-default`: an operator may skip this
    #: component unless it says `false` here.
    skippable: StrictBool = True
    #: The node's own steps must leave the worktree as they found it, checked
    #: from before its first step to after its last (`executor.read_only`).
    read_only: StrictBool = False
    icon: Icon | None = None
    #: Where this runs: a machine name, "any" or "local" (the default). The most specific of
    #: chain, node and step wins; see kraft.remote.placement.
    runner: RUNNER | None = None

    def merges(self) -> bool:
        """Whether one of the node's own tasks, after `extends` expansion,
        merges its merge request: the only node `on_merge_rejected` fits. A
        merge in one of its handlers is not the merge the forge rejects."""
        return any(
            isinstance(t, ForgeTask) and t.target == ForgeAction.MR_MERGE for t in self.own_tasks()
        )

    @model_validator(mode="after")
    def _read_only_has_no_fix_loop(self) -> Self:
        # A fix loop writes by design.
        if self.read_only and self.fix_loop is not None:
            raise ValueError(f"{self.id}: a node with a fix_loop cannot be read_only")
        return self

    @model_validator(mode="after")
    def _escalation_identifier(self) -> Self:
        # The one dedicated task whose authored id becomes a segment of its own
        # (`node.escalation.<id>`), so it obeys the reserved-segment rule.
        if self.escalation is not None:
            _not_reserved(self.escalation.id)
        _refuse_handler_on("the escalation task", self.escalation)
        return self


class GateNode(BaseModel):
    """A human decision point (`gate-is-an-ordered-node`). It owns every
    gate-specific field and declares no execution shape at all
    (`gate-owns-gate-behaviour`, `gate-control-does-not-generate-review-work`:
    the artifact it shows is produced by an earlier execution node)."""

    model_config = _CONFIG

    id: Identifier
    kind: Literal[NodeKind.GATE]
    message: StrictStr | None = None
    artifact: Identifier | None = None
    #: Approval refuses while `artifact`'s document is missing
    #: (`api.routes.gates.apply_approval`), as it always does for a
    #: `chain_finalized` gate.
    artifact_required: StrictBool = False
    reject_to: Identifier | None = None
    timeout: Duration | None = None
    #: The task that reviews this gate before a human sees it
    #: (`gate-auto-review-is-explicit-and-bounded`). One field, not a boolean
    #: plus a name: a bare `auto_escalate: true` could only mean "Kraft's own
    #: default reviewer", which is exactly the name indirection V1 deletes.
    #: None means human-only, and no per-item override can arm it -- the
    #: override permits or suppresses a declared task, it cannot name one
    #: (`work_items.node_overrides`, `store.effective_nodes`).
    #:
    #: Not a delay or an attempt count: both bounds are policy-owned
    #: (`policy.auto_escalate_delay_s`, `policy.auto_review_attempts`) and
    #: folded through `store.effective_auto_escalate_delay_s`. A copy here
    #: would be a second source of truth for one number.
    #:
    #: `AgentTask`, not `AnyTask`. The contract is "report a `verdict` in your
    #: result file" -- a subprocess or a forge wait has no way to report one, so
    #: a chain declaring either here declares something the runtime cannot
    #: honour. Same call as `AgentTask.produces`: closed in validation rather
    #: than discovered by running it. `gate_review.review` keeps a defensive
    #: kind check for a snapshot that reached the row without passing through
    #: here, and that check is now genuinely defence rather than the only door.
    auto_review: AgentTask | None = None
    #: What `auto_review`'s verdict may do: `decides` (approve, reject, fix) or
    #: `CHECKS_FIRST` (reject, or leave the gate to the person). None (unset)
    #: means `decides`; `MaterializedChain.to_json` writes every field, so a
    #: stored gate carries `null` for it. A mode on a gate with no reviewer is
    #: inert rather than an error, so no validator.
    auto_review_mode: Literal["decides", "checks_first"] | None = None
    #: `chain-finalized-remains-a-dedicated-marker`.
    chain_finalized: StrictBool = False
    #: The gate scope's policy, inherited by `auto_review`. A task's fields
    #: only: a gate has no fix loop for `max_attempts` to bound.
    policy: TaskPolicyOverride | None = None
    #: `task-step-and-node-are-skippable-by-default`: an operator may skip this
    #: component unless it says `false` here.
    skippable: StrictBool = True
    #: Where the gate's automated review runs: a machine name, "any" or "local" (the
    #: default). The gate's own, else the chain's; see kraft.remote.placement.
    runner: RUNNER | None = None

    @model_validator(mode="after")
    def _no_handler(self) -> Self:
        if self.artifact_required and self.artifact is None:
            raise ValueError("artifact_required needs an artifact")
        _refuse_handler_on("a gate's auto_review task", self.auto_review)
        if self.auto_review is not None and self.auto_review.fallback:
            # `gate_review` launches its reviewer once; a list it never walks
            # would read as a fallback that is not there.
            raise ValueError(
                f"a gate's auto_review task {self.auto_review.id!r} cannot declare a "
                "fallback list: a gate review never falls back"
            )
        return self


class GroupNode(BaseModel):
    """A slice group: an ordered list of execution nodes, the *body*, that a
    parent item hands to child work items, one per slice of its plan, and takes
    back at the join (`executor.slices`). Seen from the chain it is one node.

    Only chain revision makes one (`templates.slicing`): a chain file or an
    extending chain's `add` that declares one is refused, because a group means
    nothing until a plan has been split. It is read back from a stored snapshot
    or a revision, which validate under the frozen context.

    `unforked` is what the parent runs itself when it does not fork the group
    (no fork was decided, or a rejection comes back to the group after the
    join). `on_conflict` is the join's conflict handler, the library's
    `resolve_join_conflict` that chain revision attaches when the library has
    one; without it a join conflict stops for a person."""

    model_config = _CONFIG

    id: Identifier
    kind: Literal[NodeKind.GROUP]
    nodes: list[ExecNode] = Field(min_length=1)
    #: Ids of body nodes. Empty means every body node.
    unforked: list[Identifier] = Field(default_factory=list)
    #: A group is not skipped as a whole: its children are, one by one.
    skippable: StrictBool = False
    on_conflict: RecoveryPlan | None = None

    @model_validator(mode="after")
    def _conflict_handler_writes(self) -> Self:
        _refuse_read_only("on_conflict", self.on_conflict)
        return self

    @model_validator(mode="after")
    def _made_by_revision(self, info: ValidationInfo) -> Self:
        if not (info.context or {}).get("frozen"):
            raise ValueError(
                f"node {self.id!r}: a group is made only by chain revision, never written "
                "in a chain file"
            )
        return self

    @model_validator(mode="after")
    def _body_is_plain(self) -> Self:
        ids = [n.id for n in self.nodes]
        _unique(f"node in group {self.id!r}", ids)
        for node in self.nodes:
            where = f"group {self.id!r}, node {node.id!r}"
            if node.on_merge_rejected is not None:
                raise ValueError(f"{where}: a slice body cannot declare on_merge_rejected")
            if node.on_base_changed is not None:
                raise ValueError(f"{where}: a slice body cannot declare on_base_changed")
            if any(isinstance(t, ForgeTask) for t in node.own_tasks()):
                raise ValueError(f"{where}: a slice body cannot hold a forge task")
        unknown = [u for u in self.unforked if u not in ids]
        if unknown:
            raise ValueError(
                f"group {self.id!r}: unforked names {unknown}, which are not in its body"
            )
        return self

    def unforked_ids(self) -> list[str]:
        """The body nodes the parent runs itself, in body order."""
        wanted = set(self.unforked)
        return [n.id for n in self.nodes if not wanted or n.id in wanted]


AnyNode = Annotated[ExecNode | GateNode | GroupNode, Field(discriminator="kind")]


def merge_rejection_limit(position: int, final: int | None) -> int:
    """The index an `on_merge_rejected.restart_from` target must sit before,
    for the node at `position` of a chain whose first final gate is at
    `final`: the node itself, or that gate when it comes first, since a rewind
    that starts past it would merge the repair's commit unseen."""
    return final if final is not None and final < position else position


#: The forge targets that take a merge request past draft.
_PUBLISHING = frozenset({ForgeAction.MR_MARK_READY, ForgeAction.MR_MERGE})

#: Validation context for an item's stored snapshot read back
#: (`MaterializedChain.from_json`): `FROZEN`, and lenient as well about a chain
#: rule the item was filed before. Never for a chain Kraft builds now out of a
#: stored one (a revision): what that adds answers to today's rules.
STORED_SNAPSHOT = {**FROZEN, "stored_snapshot": True}


class Chain(BaseModel):
    """One authored chain file, after `extends` expansion. `id` is optional
    because `POST /templates/resolve` accepts an unsaved candidate; a chain
    loaded from disk always has one."""

    model_config = _CONFIG

    id: QualifiedIdentifier | None = None
    description: StrictStr | None = None
    nodes: list[AnyNode] = Field(min_length=1)
    policy: TemplatePolicyOverride | None = None
    #: Where this runs: a machine name, "any" or "local" (the default). The most specific of
    #: chain, node and step wins; see kraft.remote.placement.
    runner: RUNNER | None = None

    @model_validator(mode="after")
    def _nodes_are_addressable(self, info: ValidationInfo) -> Self:
        ids = [n.id for n in self.nodes]
        _unique("node", ids)
        index = {n.id: i for i, n in enumerate(self.nodes)}
        where = self.id or "this chain"

        def backward_exec(target: str, limit: int) -> bool:
            at = index.get(target)
            return (
                at is not None and isinstance(self.nodes[at], ExecNode | GroupNode) and at <= limit
            )

        # The first final gate: a merge-rejection rewind must pass it again.
        final = next(
            (i for i, n in enumerate(self.nodes) if isinstance(n, GateNode) and n.chain_finalized),
            None,
        )

        for position, node in enumerate(self.nodes):
            if isinstance(node, GateNode):
                if node.reject_to is not None and not backward_exec(node.reject_to, position - 1):
                    raise ValueError(
                        f"node {node.id!r}: reject_to {node.reject_to!r} must name an earlier "
                        f"execution node in {where}"
                    )
                continue
            if isinstance(node, GroupNode):
                continue
            if node.on_base_changed is not None:
                # This node itself is allowed: restarting the node whose work
                # moved the base is the narrowest span there is.
                target = node.on_base_changed.restart_from
                if not backward_exec(target, position):
                    raise ValueError(
                        f"node {node.id!r}: on_base_changed.restart_from {target!r} must name "
                        f"this or an earlier execution node in {where}"
                    )
                # A merging node past the final gate restarts before it: its
                # conflict handler's resolution, or a fix cycle in the span,
                # would otherwise reach the merge with no person seeing it.
                # Not for a snapshot an item stored before this rule, which
                # still loads (`STORED_SNAPSHOT`, not a revision's `FROZEN`):
                # its merge refuses a head the final review did not approve
                # (`kraft.reviewed_head`).
                past_final = final is not None and final < position
                stored = (info.context or {}).get("stored_snapshot")
                if node.merges() and past_final and index[target] > final and not stored:
                    raise ValueError(
                        f"node {node.id!r}: on_base_changed.restart_from {target!r} must name "
                        f"an execution node before the final gate {self.nodes[final].id!r}, "
                        f"since {node.id!r} merges, in {where}"
                    )
            if node.on_merge_rejected is not None:
                # Strictly earlier: the repaired head must pass the merge
                # request's own checks again before it is offered to the forge.
                target = node.on_merge_rejected.restart_from
                if not backward_exec(target, position - 1):
                    raise ValueError(
                        f"node {node.id!r}: on_merge_rejected.restart_from {target!r} must name "
                        f"an earlier execution node in {where}"
                    )
                # Before the final gate, when the merge comes after it: a rewind
                # that starts past it would merge the repair's commit unseen.
                if index[target] >= merge_rejection_limit(position, final):
                    raise ValueError(
                        f"node {node.id!r}: on_merge_rejected.restart_from {target!r} must name "
                        f"an execution node before the final gate {self.nodes[final].id!r} "
                        f"in {where}"
                    )
                # A drop is answered by the repair alone: a fix cycle commits
                # code the next measure merges unseen.
                if node.fix_loop is not None:
                    raise ValueError(
                        f"node {node.id!r}: on_merge_rejected cannot share a node with "
                        f"fix_loop in {where}"
                    )
                if not node.merges():
                    raise ValueError(
                        f"node {node.id!r}: on_merge_rejected needs an mr.merge task in the "
                        "same node"
                    )
                # A handler -- the node's, a step's or a task's -- re-runs the
                # merge in place once it finishes (`walk.recover_node`,
                # `dispatch._recover`), so it may only be one that cannot
                # commit: read_only, which `executor.read_only` checks step by
                # step as it runs. The repair block needs no check: a recovery
                # plan cannot declare a handler of its own
                # (`_refuse_nested_handlers`).
                owners = [
                    ("", node),
                    *((f" on step {step.id!r}", step) for step in node.steps or ()),
                    *((f" on task {task.id!r}", task) for task in node.own_tasks()),
                ]
                for owner, holder in owners:
                    plan = holder.on_failure
                    if plan is not None and not plan.every_step_read_only():
                        raise ValueError(
                            f"node {node.id!r}: on_failure{owner} must be read_only on a node "
                            "with on_merge_rejected: a commit there would merge without "
                            f"final_review; set read_only: true on that on_failure in {where}"
                        )
        return self

    @model_validator(mode="after")
    def _publishes_after_the_final_gate(self) -> Self:
        """A draft merge request may open before the final gate, but nothing
        may mark it ready or merge it ahead of that gate's approval
        (`draft-merge-request-enables-external-checks`, `final-gate-governs-
        merge-request-readiness`) -- from any task position the executor can
        run in a node before it. The positions come from `ResolvedNode.tasks`,
        the one walker of them (node and step tasks, every recovery plan down
        to a task's own, the fix loop and its judge, escalation, on_conflict,
        on_merge_rejected's repair, a gate's reviewer), never a second list
        here that could drift from it (Kraft-nwonj). A chain with no final
        gate declares no approval to wait for, and is not constrained here
        (Kraft-8tjh7)."""
        final = next(
            (i for i, n in enumerate(self.nodes) if isinstance(n, GateNode) and n.chain_finalized),
            None,
        )
        if final is None:
            return self
        for node in ResolvedChain.from_chain(self).nodes[:final]:
            for task in node.tasks():
                if isinstance(task.task, ForgeTask) and task.task.target in _PUBLISHING:
                    raise ValueError(
                        f"{task.path}: {task.task.target.value} runs before the final gate "
                        f"{self.nodes[final].id!r} approves it"
                    )
        return self

    @model_validator(mode="after")
    def _watch_ci_looks_ahead_to_its_ci_wait(self) -> Self:
        """A review wait that sets `watch_ci` only looks ahead: the node's own
        `mr.ci` task owns CI, so one must sit in a later step of the same node's
        own steps, never in a recovery plan, the fix loop or another node
        (`watch-ci-is-only-on-a-review-wait-ahead-of-its-ci-wait`)."""
        for node in ResolvedChain.from_chain(self).nodes:
            for task in node.tasks():
                if (
                    isinstance(task.task, ForgeTask)
                    and task.task.watch_ci
                    and node.ci_wait_after(task.path) is None
                ):
                    raise ValueError(
                        f"{task.path}: config.watch_ci needs an {ForgeAction.MR_CI.value} task "
                        f"in a later step of node {node.id!r}'s own steps"
                    )
        return self

    @model_validator(mode="after")
    def _reads_name_earlier_writers(self) -> Self:
        """Every `reads` entry names a task that declares `outputs` and sits
        before the reader. "Before" is an earlier node, or an earlier step of
        the reader's own node (never a sibling in its step, which runs
        concurrently). A handler slot of the writer's node reads by where it
        runs: a node's `on_failure`, fix loop, judge and escalation may read
        any of its steps, and a step's or task's `on_failure` the steps up to
        and including its own step. A conflict handler, a merge-rejection
        repair and a gate's reviewer read nothing. A handler may run before
        its writer did, and then gets nothing, as after a skip."""
        resolved = ResolvedChain.from_chain(self)

        def check_scope(nodes: tuple[ResolvedNode, ...]) -> None:
            # task path -> (node position, step position, the variables it declares,
            # or None when it declares no outputs)
            writers: dict[str, tuple[int, int, tuple[str, ...] | None]] = {}
            for i, node in enumerate(nodes):
                for j, step in enumerate(node.steps):
                    for task in step.tasks:
                        outputs = getattr(task.task, "outputs", None)
                        writers[task.path] = (
                            i,
                            j,
                            None if outputs is None else tuple(outputs.variables),
                        )

            def check(reader: ResolvedTask, node_at: int, last_step: int | None) -> None:
                """`last_step`: the latest step of the reader's own node it may read
                from; `None` where it may read no step outputs at all."""
                node = nodes[node_at]
                for entry, path in zip(
                    reader.task.reads, resolve_reads(node.id, reader.task.reads), strict=True
                ):
                    where = f"{reader.path}: reads {entry!r}"
                    if last_step is None:
                        raise ValueError(f"{where}, but a task here cannot read step outputs")
                    if path not in writers:
                        raise ValueError(f"{where}, which names no task in a node's own steps")
                    at_node, at_step, declared = writers[path]
                    if declared is None:
                        raise ValueError(f"{where}, which declares no outputs")
                    if at_node > node_at or (at_node == node_at and at_step > last_step):
                        raise ValueError(f"{where}, which does not run before it")
                name = pipeline_variable(getattr(reader.task, "pipeline", None))
                if name is not None and not any(
                    name in (writers.get(path, (0, 0, None))[2] or ())
                    for path in resolve_reads(node.id, reader.task.reads)
                ):
                    raise ValueError(
                        f"{reader.path}: pipeline reads ${name}, "
                        "which no task in its reads declares"
                    )

            for i, node in enumerate(nodes):
                last = len(node.steps) - 1
                for j, step in enumerate(node.steps):
                    for task in step.tasks:
                        # A sibling in the same step runs concurrently: step j-1 at most.
                        check(task, i, j - 1)
                        for plan in task.on_failure:
                            for handler in plan.tasks:
                                check(handler, i, j)
                    for plan in step.on_failure:
                        for handler in plan.tasks:
                            check(handler, i, j)
                for group in (node.on_failure, node.fix_loop):
                    for plan in group:
                        for handler in plan.tasks:
                            check(handler, i, last)
                for dedicated in (node.judge, node.escalation):
                    if dedicated is not None:
                        check(dedicated, i, last)
                for group in (node.on_conflict, node.on_merge_rejected):
                    for plan in group:
                        for handler in plan.tasks:
                            check(handler, i, None)
                if node.auto_review is not None:
                    check(node.auto_review, i, None)

        # A group's body is a scope of its own: a `reads` entry may not cross its
        # boundary either way, since each child (and an unforked run) sees only
        # the body.
        scopes = [resolved.nodes, *(n.body for n in resolved.nodes if n.body)]
        for scope in scopes:
            check_scope(scope)
        return self


def _dedicated(
    path: str, task: AnyTask | None, scopes: Scopes, runner: str | None = None
) -> ResolvedTask | None:
    """A named-slot task (judge, escalation, gate reviewer) at `path`, in its
    node's `scopes` plus its own override, placed where its node is."""
    if task is None:
        return None
    return ResolvedTask(path=path, task=task, scopes=(*scopes, *_own(task.policy)), runner=runner)


def _scoped(
    scope: ResolvedNode | ResolvedStep | ResolvedTask,
    policy: InstancePolicy,
    item: WorkItemPolicy | None = None,
) -> InstancePolicy:
    """The policy `scope` runs under: `policy` layered with every override
    enclosing it, then `item`'s layers at its path, its caps read at its level
    (`InstancePolicy.at_level`, Ruling 211). A refusal is prefixed by the
    scope's path."""
    try:
        policy = policy.layered(scope.scopes)
        if item is not None:
            policy = item.apply_to(policy, scope.path, scope.scopes)
        return policy.at_level(scope.level)
    except PolicyError as exc:
        raise PolicyError(f"{scope.path}: {exc}", field=exc.field, path=scope.path) from exc


@dataclass(frozen=True)
class ResolvedTask:
    """One task occurrence, at its complete canonical execution path
    (`component-identifiers-are-qualified-by-node-instance`)."""

    path: str
    task: BuiltinTask | AgentTask | SubprocessTask | ForgeTask
    #: The task's own recovery plan, at `<task path>.on_failure`.
    on_failure: tuple[ResolvedStep, ...] = ()
    #: Every policy override enclosing this task, its own last
    #: (`MaterializedChain.policy_for`).
    scopes: Scopes = ()
    #: The library's placement of this task: its step's, else its node's, else
    #: its chain's. `None` is unset (the item's own overrides and `local` decide).
    runner: str | None = None

    #: The level its caps' defaults and maxima come from (Ruling 211).
    level: ClassVar[str] = "tasks"

    @property
    def own(self) -> TaskPolicyOverride | None:
        """The override this task sets itself."""
        return self.task.policy


@dataclass(frozen=True)
class ResolvedStep:
    path: str
    id: str
    tasks: tuple[ResolvedTask, ...]
    #: The step's own recovery plan, at `<step path>.on_failure`.
    on_failure: tuple[ResolvedStep, ...] = ()
    scopes: Scopes = ()
    #: The override this step sets itself.
    own: TaskPolicyOverride | None = None
    read_only: bool = False
    runner: str | None = None

    level: ClassVar[str] = "steps"


@dataclass(frozen=True)
class ResolvedNode:
    """One node occurrence. Every execution shape here is steps, including the
    `main` step a `tasks` shorthand became, so the runtime sees one shape."""

    id: str
    node: ExecNode | GateNode | GroupNode
    steps: tuple[ResolvedStep, ...] = ()
    on_failure: tuple[ResolvedStep, ...] = ()
    fix_loop: tuple[ResolvedStep, ...] = ()
    judge: ResolvedTask | None = None
    escalation: ResolvedTask | None = None
    #: A gate's own reviewing task (`GateNode.auto_review`), at `<gate>.auto_
    #: review`. A named slot like a fix loop's judge, so the authored id never
    #: becomes a path segment; a gate has no steps, so nothing else can occupy
    #: that path.
    auto_review: ResolvedTask | None = None
    #: `on_base_changed.on_conflict`, at `<node>.on_base_changed.on_conflict`;
    #: a group's join conflict handler, at `<group>.on_conflict`.
    on_conflict: tuple[ResolvedStep, ...] = ()
    #: `on_merge_rejected.repair`, at `<node>.on_merge_rejected.repair`.
    on_merge_rejected: tuple[ResolvedStep, ...] = ()
    #: The node's own policy override, if it declares one. Its fix loop's
    #: bounds resolve here (`walk.walk_node`).
    scopes: Scopes = ()
    #: The node's own placement, else its chain's (`None`: unset).
    runner: str | None = None
    #: A group's resolved body: each node at `<group>.<node>`, so its tasks sit
    #: at `group.node.step.task`. Empty for any other node.
    body: tuple[ResolvedNode, ...] = ()

    #: A gate is a node, for its caps' level too (Ruling 211).
    level: ClassVar[str] = "nodes"

    @property
    def path(self) -> str:
        return self.id

    @property
    def own(self) -> TaskPolicyOverride | None:
        """The override this node sets itself."""
        return getattr(self.node, "policy", None)

    def steps_in(self) -> Iterator[ResolvedStep]:
        """Every step this node runs, handlers' steps included."""
        for inner in self.body:
            yield from inner.steps_in()
        for group in (
            self.steps,
            self.on_failure,
            self.fix_loop,
            self.on_conflict,
            self.on_merge_rejected,
        ):
            for step in group:
                yield step
                for handler in (step.on_failure, *(t.on_failure for t in step.tasks)):
                    yield from handler

    def checks_read_only(self, task: ResolvedTask) -> bool:
        """Whether Kraft verifies the worktree around `task` (`dispatch.measure_node`):
        its step is read_only, or the node is and the step is one of its own, which
        is all a node's `read_only` covers. A judge, an escalation or a gate
        reviewer is in no step, and so is not."""
        node_wide = getattr(self.node, "read_only", False)
        for step in self.steps_in():
            if any(t.path == task.path for t in step.tasks):
                return step.read_only or (node_wide and any(step is own for own in self.steps))
        return False

    def tasks(self) -> Iterator[ResolvedTask]:
        for step in self.steps_in():
            yield from step.tasks
        for dedicated in (self.judge, self.escalation, self.auto_review):
            if dedicated is not None:
                yield dedicated
        for inner in self.body:
            for dedicated in (inner.judge, inner.escalation):
                if dedicated is not None:
                    yield dedicated

    def _own_step_groups(self) -> Iterator[tuple[ResolvedStep, ...]]:
        """Each run of this node's own steps: its own, and a group body's nodes'."""
        yield self.steps
        for inner in self.body:
            yield from inner._own_step_groups()

    def ci_wait_after(self, path: str) -> ResolvedTask | None:
        """The first `mr.ci` task in the first of this node's own steps after
        the step holding the task at `path`; None when `path` is in none of the
        own steps (a recovery plan's, the fix loop's), or no later own step has
        one. The one lookup behind the `watch_ci` load check and its runtime."""
        for steps in self._own_step_groups():
            held = next(
                (i for i, step in enumerate(steps) if any(t.path == path for t in step.tasks)),
                None,
            )
            if held is None:
                continue
            for step in steps[held + 1 :]:
                for t in step.tasks:
                    if isinstance(t.task, ForgeTask) and t.task.target is ForgeAction.MR_CI:
                        return t
            return None
        return None

    @property
    def covered_by(self) -> str | None:
        """The attachment kind that makes this node redundant, if one does:
        the kind a gate's `artifact` decides, or the one kind every one of an
        execution node's own tasks produces. Both halves read side by side, so
        the intake preview (`store.chain.node_view`) and materialization
        (`trim_for_attachments`) cannot disagree about which nodes an
        attachment drops. A `chain_finalized` gate is never covered."""
        if isinstance(self.node, GateNode):
            return None if self.node.chain_finalized else self.node.artifact
        produces = self.produces()
        return next(iter(produces)) if len(produces) == 1 else None

    def produces(self) -> frozenset[str | None]:
        """What this node's *own* steps declare they produce -- `None` as a
        member for every task declaring nothing, and for a task kind that has
        no `produces` field at all.

        The node's own steps only: a recovery pass or a fix loop repairs the
        node's output, it does not decide what the node is *for*. A set rather
        than a value, because both readers need to tell "all of them produce
        this one kind" from "some of them do" -- `trim_for_attachments` drops
        the node only in the first case, and `TemplateLibrary.resolve_chain`
        refuses the second outright so the distinction cannot arise at runtime.
        """
        return frozenset(
            getattr(t.task, "produces", None) for step in self.steps for t in step.tasks
        )


def _resolve_exec(node: ExecNode, node_id: str, node_runner: str | None) -> ResolvedNode:
    """One execution node at `node_id`, the id its paths start from: the node's
    own, or `<group>.<node>` inside a group's body."""
    node_scopes = _own(node.policy)
    loop = node.fix_loop
    return ResolvedNode(
        id=node_id,
        node=node,
        steps=node.resolve_steps(node_id, node_scopes, node_runner),
        on_failure=_handler_steps(node.on_failure, node_id, node_scopes, node_runner),
        fix_loop=(
            loop.resolve_steps(f"{node_id}{PATH_SEPARATOR}fix_loop", node_scopes, node_runner)
            if loop is not None
            else ()
        ),
        judge=_dedicated(
            f"{node_id}{PATH_SEPARATOR}fix_loop{PATH_SEPARATOR}{JUDGE_SEGMENT}",
            loop.judge if loop is not None else None,
            node_scopes,
            node_runner,
        ),
        escalation=(
            _dedicated(
                f"{node_id}{PATH_SEPARATOR}escalation{PATH_SEPARATOR}{node.escalation.id}",
                node.escalation,
                node_scopes,
                node_runner,
            )
            if node.escalation is not None
            else None
        ),
        on_conflict=(
            node.on_base_changed.on_conflict.resolve_steps(
                f"{node_id}{PATH_SEPARATOR}on_base_changed{PATH_SEPARATOR}on_conflict",
                node_scopes,
                node_runner,
            )
            if node.on_base_changed is not None and node.on_base_changed.on_conflict is not None
            else ()
        ),
        on_merge_rejected=(
            node.on_merge_rejected.repair.resolve_steps(
                f"{node_id}{PATH_SEPARATOR}on_merge_rejected{PATH_SEPARATOR}repair",
                node_scopes,
                node_runner,
            )
            if node.on_merge_rejected is not None
            else ()
        ),
        scopes=node_scopes,
        runner=node_runner,
    )


def _redundant_given(node: ResolvedNode, kinds: frozenset[str]) -> bool:
    """Whether an attachment of one of `kinds` makes `node` redundant --
    the whole of `trim_for_attachments`' rule."""
    return node.covered_by is not None and node.covered_by in kinds


@dataclass(frozen=True)
class ResolvedChain:
    """A chain with `extends` expanded and a canonical path on every step and
    task -- reusable across work items, so it carries no work-item state."""

    chain: Chain
    nodes: tuple[ResolvedNode, ...]
    #: Each steering profile the chain's tasks select, name to instructions,
    #: resolved out of the library (`TemplateLibrary.resolve_chain`) and frozen
    #: into the work item's snapshot with the chain. Steering is chain content,
    #: so dispatch reads it from here and never from `library.yaml` live
    #: (`materialized-chain-is-immutable-work-item-input`). `None` means "never
    #: resolved": a chain built without a library, or a snapshot stored before
    #: steering was frozen -- a task selecting steering then stops for a human.
    steering: dict[str, str] | None = None
    #: Each Kraft add-on the chain resolved anything through, namespace to
    #: `InstalledAddon.pin`, frozen with the chain: a launch reads these
    #: versions' skills and agent profiles, whatever was installed since.
    #: `None` is "never resolved", as for `steering`: the launch reads the lock.
    addons: dict[str, dict[str, str | None]] | None = None

    @property
    def id(self) -> str | None:
        return self.chain.id

    @property
    def task_paths(self) -> tuple[str, ...]:
        return tuple(t.path for node in self.nodes for t in node.tasks())

    @classmethod
    def from_chain(
        cls,
        chain: Chain,
        steering: dict[str, str] | None = None,
        addons: dict[str, dict[str, str | None]] | None = None,
    ) -> ResolvedChain:
        nodes = []
        for node in chain.nodes:
            # Every handler and control task sits in its node's scope (or its
            # gate's): `node_scopes` is what each of them inherits before its
            # own step's or task's override.
            node_scopes = _own(getattr(node, "policy", None))
            node_runner = getattr(node, "runner", None) or chain.runner

            if isinstance(node, GateNode):
                nodes.append(
                    ResolvedNode(
                        id=node.id,
                        node=node,
                        auto_review=_dedicated(
                            f"{node.id}{PATH_SEPARATOR}{AUTO_REVIEW_SEGMENT}",
                            node.auto_review,
                            node_scopes,
                            node_runner,
                        ),
                        scopes=node_scopes,
                        runner=node_runner,
                    )
                )
                continue
            if isinstance(node, GroupNode):
                nodes.append(
                    ResolvedNode(
                        id=node.id,
                        node=node,
                        runner=node_runner,
                        on_conflict=(
                            node.on_conflict.resolve_steps(
                                f"{node.id}{PATH_SEPARATOR}on_conflict", (), node_runner
                            )
                            if node.on_conflict is not None
                            else ()
                        ),
                        body=tuple(
                            _resolve_exec(
                                inner,
                                f"{node.id}{PATH_SEPARATOR}{inner.id}",
                                inner.runner or node_runner,
                            )
                            for inner in node.nodes
                        ),
                    )
                )
                continue
            nodes.append(_resolve_exec(node, node.id, node_runner))
        return cls(chain=chain, nodes=tuple(nodes), steering=steering, addons=addons)

    def materialize(
        self,
        target: WorkItemTarget,
        effective_policy: InstancePolicy,
        attachment_kinds: frozenset[str] = frozenset(),
        skip_nodes: frozenset[str] = frozenset(),
        repository_policies: Mapping[str, InstancePolicy] | None = None,
        repository_steering: Mapping[str, Mapping[str, str]] | None = None,
    ) -> MaterializedChain:
        """Bind this chain to one work item: its immutable target and the
        policy its tasks run under, with the chain's own override layered on
        (`policy-is-layered-by-execution-scope`,
        `materialized-chain-is-immutable-work-item-input`).

        `skip_nodes` are node ids the person filing the item chose to leave out
        (UI v2 · 04 point 6). Applied *with* the attachment trim in one drop,
        not one after the other: two sequential trims can each leave a chain
        non-empty while their union empties it, and only the combined check
        catches that.

        `attachment_kinds` are the artifact kinds this item arrives with
        already written (an intake `--spec`/`--plan`), and they trim the chain
        here rather than at a route handler -- see `trim_for_attachments`.

        `repository_policies` are a workspace item's per-repository starting
        policies (instance plus that repository's layer, Kraft-jc39p), keyed
        by repository id; each gets this chain's layer too, and is what a task
        fanned out to that repository runs under. `effective_policy` is then
        the assembled checkout's: the tightest of them all.

        `repository_steering` is `MaterializedChain.repository_steering`,
        resolved by the caller (`api.deps.repository_steering`).
        """
        # An operator's skip, refused as `kraft item skip` and a revision's
        # skip are; the attachment trim below is the chain's own, not a skip.
        if refused := [n.id for n in self.nodes if n.id in skip_nodes and not n.node.skippable]:
            raise ValueError(f"skip_nodes: {', '.join(map(repr, refused))} does not allow skipping")
        policy = self.chain_policy(effective_policy)
        per_repository = {
            rid: self.chain_policy(p) for rid, p in (repository_policies or {}).items()
        }
        dropped = {n.id for n in self.nodes if _redundant_given(n, attachment_kinds)} | (
            skip_nodes & {n.id for n in self.nodes}
        )
        materialized = MaterializedChain(
            chain=self.without_nodes(dropped),
            target=target,
            policy=policy,
            repository_policies=per_repository,
            untrimmed=self.without_nodes(skip_nodes).chain if attachment_kinds else None,
            repository_steering=repository_steering,
        )
        return materialized

    def chain_policy(self, effective_policy: InstancePolicy) -> InstancePolicy:
        """`effective_policy` with this chain's own override on top, after
        checking every node, step and task scope under it resolves too
        (`policy-is-layered-by-execution-scope`,
        `template-policy-cannot-relax-safety-ceilings`). Raises `PolicyError`
        naming the scope that a broader one refuses, so a chain that could
        not run is refused when the item is filed, never mid-run -- by
        `materialize` and by `TemplateLibrary.lint` alike."""
        policy = effective_policy
        if self.chain.policy is not None:
            policy = policy.apply_template_override(self.chain.policy)
        self.check_scopes(policy)
        return policy

    def check_scopes(self, policy: InstancePolicy, item: WorkItemPolicy | None = None) -> None:
        """Raise `PolicyError`, naming the scope, unless every node, step and
        task scope resolves on top of `policy` -- the chain's own policy,
        already layered -- with a work `item`'s own layers last, and every
        agent task's harness and every fix loop's `max_attempts` is within
        it."""
        self._check_caps(policy, item)
        for node in self.nodes:
            _scoped(node, policy, item)
            loop = node.node.fix_loop if isinstance(node.node, ExecNode) else None
            ceiling = policy.maxima.max_attempts
            if loop is not None and loop.max_attempts is not None and ceiling is not None:
                if loop.max_attempts > ceiling:
                    raise PolicyError(
                        f"{node.id}: fix_loop.max_attempts {loop.max_attempts} cannot exceed "
                        f"the administrator maximum max_attempts {ceiling}",
                        field="max_attempts",
                        path=node.id,
                    )
            for step in node.steps_in():
                _scoped(step, policy, item)
            for task in node.tasks():
                task_policy = _scoped(task, policy, item)
                if isinstance(task.task, ForgeTask) and task.task.target.waits:
                    try:
                        task.task.wait_bounds(task_policy)
                    except PolicyError as exc:
                        raise PolicyError(
                            f"{task.path}: {exc}", field=exc.field, path=task.path
                        ) from exc
                allowed = task_policy.allowed_harnesses
                if isinstance(task.task, AgentTask) and allowed is not None:
                    # A fallback can never run where the task's policy refuses
                    # (`fallback-never-escapes-allowed-harnesses`).
                    fallback = [e.harness for e in task.task.fallback or () if e.harness]
                    for where, harness in [("harness", task.task.harness)] + [
                        ("fallback harness", h) for h in fallback
                    ]:
                        if harness not in allowed:
                            raise PolicyError(
                                f"{task.path}: {where} {harness!r} is not in its "
                                f"allowed_harnesses {sorted(allowed)!r}",
                                field="allowed_harnesses",
                                path=task.path,
                            )
        # A sandbox wraps the whole work item, not the scope that set it
        # (Ruling 189): once one task has run in it the worktree is untrusted
        # for every later launch, so two scopes cannot ask for two.
        sandboxes = list(self.scope_sandboxes(policy, item).items())
        if len(sandboxes) > 1:
            (first, where), (second, other) = sandboxes[:2]
            raise PolicyError(
                f"{where} runs in sandbox {first.model_dump()!r} and {other} in "
                f"{second.model_dump()!r}: a sandbox wraps the whole work item, "
                "so every scope that sets one must set the same one",
                field="sandbox",
            )

    def cap_scopes(self) -> list[tuple[str, str, ResolvedNode | ResolvedStep | ResolvedTask]]:
        """`(path, kind, scope)` for every scope a time cap can sit on, a
        parent always before its children: every node, step and task."""
        found: list[tuple[str, str, ResolvedNode | ResolvedStep | ResolvedTask]] = []
        for node in self.nodes:
            found.append((node.id, "gate" if isinstance(node.node, GateNode) else "node", node))
            found += [(s.path, "step", s) for s in node.steps_in()]
            found += [(t.path, "task", t) for t in node.tasks()]
        return sorted(found, key=lambda f: f[0].count(PATH_SEPARATOR))

    def _check_caps(self, policy: InstancePolicy, item: WorkItemPolicy | None) -> None:
        """Refuse a time cap above its parent's (Rulings 194, 195), naming both
        scopes: "task build.main.impl sets time_cap_minutes 20 > its step
        build.main's 10". The parents are the chain's own scopes -- chain,
        node, step, task. A level's default is not a parent (Rulings 198,
        211): any scope may set more, up to its level's maximum, which a
        scope's own value is refused past here, naming the maximum. A work
        item's item-wide cap is the work item's own and may exceed the
        chain's, up to the `work_item` maximum; its cap on a path only
        tightens that scope. A gate's own `timeout` sits under the total cap
        its chain sets around it."""
        scopes = self.cap_scopes()
        kinds = {path: kind for path, kind, _ in scopes}

        def parent_of(path: str) -> str:
            segments = path.split(PATH_SEPARATOR)[:-1]
            while segments and PATH_SEPARATOR.join(segments) not in kinds:
                segments.pop()
            return PATH_SEPARATOR.join(segments)

        def named(path: str) -> str:
            return f"{kinds[path]} {path}" if path else "the chain"

        def past_maximum(path: str, name: str, value: object) -> str | None:
            bound = policy.maxima.nearest(LEVEL_OF[kinds[path]], name)
            if bound is None or value <= bound[1]:
                return None
            return (
                f"{named(path)} sets {name} {value} > the administrator maximum {bound[1]} "
                f"(maxima.{bound[0]}.{name})"
            )

        chain_own = self.chain.policy
        for name in SCOPE_CAP_FIELDS:
            root = getattr(chain_own, name) if chain_own is not None else None
            authored: dict[str, int | None] = {"": root}
            for path, _, scope in scopes:
                layers = scope.scopes
                value = next(
                    (v for layer in reversed(layers) if (v := getattr(layer, name)) is not None),
                    root,
                )
                parent = parent_of(path)
                if value is not None and authored[parent] is not None and value > authored[parent]:
                    whose = f"its {named(parent)}'s" if parent else "the chain's"
                    raise PolicyError(
                        f"{path}: {named(path)} sets {name} {value} > {whose} {authored[parent]}: "
                        "a scope's cap cannot exceed its parent's",
                        field=name,
                        path=path,
                    )
                own = getattr(scope.own, name) if scope.own is not None else None
                if own is not None and (why := past_maximum(path, name, own)):
                    raise PolicyError(f"{path}: {why}", field=name, path=path)
                authored[path] = value
            if item is None:
                continue
            bound = policy.maxima.nearest("work_item", name)
            wide = getattr(item, name)
            if wide is not None and bound is not None and (wide == NO_CAP or wide > bound[1]):
                raise PolicyError(
                    f"'{name}' {wide} cannot exceed the administrator maximum {bound[1]}",
                    field=name,
                    path="",
                )
            # The cap an item-wide value gives a scope that set none (`NO_CAP`: no cap).
            given = root if wide is None else None if wide == NO_CAP else wide
            for path, _, scope in scopes:
                if path not in item.paths or getattr(item.paths[path], name) is None:
                    continue
                own = getattr(item.paths[path], name)
                # What the scope already has: its chain's value, else the
                # item's own item-wide one, and every enclosing path's.
                has = [
                    next(
                        (
                            v
                            for layer in reversed(scope.scopes)
                            if (v := getattr(layer, name)) is not None
                        ),
                        given,
                    ),
                    *(
                        getattr(layer, name)
                        for where, layer in item.layers_at(path)[1:]
                        if where != f"policy.paths.{path}"
                    ),
                ]
                below = min((v for v in has if v is not None), default=None)
                if below is not None and own > below:
                    raise PolicyError(
                        f"the work item's override sets {name} {own} on {named(path)}, above the "
                        f"{below} it already has: a work item's override only tightens a cap",
                        field=name,
                        path=path,
                    )
                if why := past_maximum(path, name, own):
                    raise PolicyError(f"the work item's override: {why}", field=name, path=path)
        for node in self.nodes:
            if not isinstance(node.node, GateNode) or node.node.timeout is None:
                continue
            cap = next(
                (
                    v
                    for layer in reversed(node.scopes)
                    if (v := layer.total_time_cap_minutes) is not None
                ),
                chain_own.total_time_cap_minutes if chain_own is not None else None,
            )
            if cap is not None and node.node.timeout > timedelta(minutes=cap):
                raise PolicyError(
                    f"gate {node.id}'s timeout {_duration_text(node.node.timeout)} > its "
                    f"total_time_cap_minutes {cap}: a gate's timeout sits under the total caps "
                    "around it",
                    field="timeout",
                    path=node.id,
                )

    def scope_sandboxes(
        self, policy: InstancePolicy, item: WorkItemPolicy | None = None
    ) -> dict[SandboxPolicy, str]:
        """Each distinct sandbox a scope of this chain runs under on top of
        `policy`, a work `item`'s own layers last, with the first scope that
        runs under it: `"the chain"` when `policy` itself carries it. At most
        one for a chain `check_scopes` accepts (Ruling 189)."""
        found: dict[SandboxPolicy, str] = {}
        if policy.sandbox is not None:
            found[policy.sandbox] = "the chain"
        for node in self.nodes:
            for scope in (node, *node.tasks()):
                sandbox = _scoped(scope, policy, item).sandbox
                if sandbox is not None:
                    found.setdefault(sandbox, scope.path)
        return found

    def trim_for_attachments(self, kinds: frozenset[str]) -> ResolvedChain:
        """This chain without the nodes an attachment of each kind in `kinds`
        makes redundant (`attachment-behaviour-is-explicit-gate-configuration`).

        Both ends are declared, so nothing is inferred from position and no
        kind-to-gate-name table exists anywhere:

        * the gate whose own `artifact` names the kind -- it has nothing left
          to decide, because the document arrived decided; and
        * any execution node **all** of whose own tasks declare
          `produces: <kind>` -- legacy got this for free, because the producing
          node and its gate were one node; in V1 they are two, so without this
          an attached spec is handed to a spec author to write again.

        Two edges the plain rule does not cover (Ruling 35):

        * A node mixing tasks with and without `produces` would survive the
          node-level test and re-author the attachment. Refused at load
          instead, by `TemplateLibrary.resolve_chain`, so trimming here is
          unambiguous: a node either wholly produces a kind or does not.
        * A gate marked `chain_finalized` is **never** dropped, whatever its
          `artifact` says. It is the chain's sole final-review marker
          (`chain-finalized-remains-a-dedicated-marker`), and the rule is a
          string match -- the day an attachment kind is called `review_brief`
          the chain would otherwise lose its only one.

        A surviving gate whose `reject_to` named a dropped node keeps the gate
        but loses the target: `gates.reject_target` then falls back the same way
        it does for a gate that declared none. Left dangling instead, the stored
        snapshot would no longer re-validate as a `Chain` when it is read back.
        """
        if not kinds:
            return self
        return self.without_nodes({n.id for n in self.nodes if _redundant_given(n, kinds)})

    def without_nodes(self, dropped: Container[str] | set[str]) -> ResolvedChain:
        """This chain minus `dropped`, re-resolved.

        One function for both reasons a node leaves a chain at intake -- an
        attachment made it redundant, or the person filing the item skipped it
        -- because the two have the same two consequences and had better not
        disagree about either: a chain emptied by the drop is refused, and no
        surviving node is left naming a dropped one (a dangling target stops
        the stored snapshot re-validating as a `Chain` on read-back). A gate's
        `reject_to` is nulled. An `on_base_changed` or `on_merge_rejected`
        `restart_from` moves to the nearest kept execution node at or before
        where its target stood, which keeps the span it restarts covering the
        same work; with none there the policy goes, and the node behaves as
        one that never declared it. Moving only earlier, an
        `on_merge_rejected` target stays before the first final gate, as
        `Chain` requires: an attachment never drops that gate, and a person
        who skips it leaves only later final gates, if any.
        """
        dropped = {n.id for n in self.nodes if n.id in dropped}
        if not dropped:
            return self
        if len(dropped) == len(self.nodes):
            raise ValueError(
                f"dropping {sorted(dropped)} would leave chain {self.id!r} with no nodes"
            )
        nodes = self.chain.nodes

        def kept_restart(target: str) -> str | None:
            """The nearest kept execution node before the dropped `target`."""
            at = next(i for i, n in enumerate(nodes) if n.id == target)
            earlier = (n for n in reversed(nodes[:at]) if n.id not in dropped)
            return next((n.id for n in earlier if isinstance(n, ExecNode | GroupNode)), None)

        def repointed(node: AnyNode) -> AnyNode:
            if isinstance(node, GateNode):
                return (
                    node.model_copy(update={"reject_to": None})
                    if node.reject_to in dropped
                    else node
                )
            if isinstance(node, GroupNode):
                return node
            update = {}
            for name in ("on_base_changed", "on_merge_rejected"):
                policy = getattr(node, name)
                if policy is None or policy.restart_from not in dropped:
                    continue
                target = kept_restart(policy.restart_from)
                update[name] = (
                    None if target is None else policy.model_copy(update={"restart_from": target})
                )
            return node.model_copy(update=update) if update else node

        kept = [repointed(node) for node in nodes if node.id not in dropped]
        return ResolvedChain.from_chain(
            self.chain.model_copy(update={"nodes": kept}),
            steering=self.steering,
            addons=self.addons,
        )


class HarnessReach(BaseModel):
    """What one harness adds to a sandboxed launch, as it stood when the item
    was filed (`MaterializedChain.harness_egress`): the hosts its CLI must
    reach (`Harness.network_requires`) and the credentials it declares
    (`Harness.credentials`), which fill a sandbox entry naming just `env`."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    network_requires: tuple[str, ...] = ()
    credentials: tuple[SandboxCredential, ...] = ()


class _StoredMaterialization(BaseModel):
    """`MaterializedChain`'s stored form, so the mapping between the snapshot
    and its column lives on the model rather than in whatever writes the row.

    Not `_CONFIG`: this validates Kraft's own output, where a `policy` tuple
    arrives from JSON as a list and has to coerce back. The strict, extra-
    forbidding models are for *authored* input.
    """

    model_config = ConfigDict(extra="forbid")

    chain: Chain
    target: WorkItemTarget
    policy: InstancePolicy

    @model_validator(mode="before")
    @classmethod
    def _retired_wait_timeout(cls, data: object) -> object:
        """A snapshot frozen before Ruling 196 resolved a `wait_timeout_minutes`
        into its policy. It meant "every wait", which a scope's total cap does
        not, so it is dropped: each wait keeps its own task's cap."""
        if not isinstance(data, dict):
            return data

        def drop(policy: object) -> object:
            if isinstance(policy, dict) and policy.get(RETIRED_WAIT_TIMEOUT) is not None:
                deprecated("a stored snapshot's %s is dropped (Ruling 196)", RETIRED_WAIT_TIMEOUT)
            return (
                {k: v for k, v in policy.items() if k != RETIRED_WAIT_TIMEOUT}
                if isinstance(policy, dict)
                else policy
            )

        if "policy" in data:
            data = {**data, "policy": drop(data["policy"])}
        if isinstance(data.get("repository_policies"), dict):
            data["repository_policies"] = {
                r: drop(p) for r, p in data["repository_policies"].items()
            }
        return data

    @model_validator(mode="before")
    @classmethod
    def _pre_rename_addons(cls, data: object) -> object:
        """A snapshot stored before the rename kept its add-on pins under `plugins`;
        read that key as `addons`."""
        if isinstance(data, dict) and "plugins" in data and "addons" not in data:
            return {("addons" if k == "plugins" else k): v for k, v in data.items()}
        return data

    #: `ResolvedChain.steering`. Absent from a snapshot stored before steering
    #: was frozen, which reads back as `None`.
    steering: dict[str, str] | None = None
    #: `MaterializedChain.repository_policies`; absent for a single repository.
    repository_policies: dict[str, InstancePolicy] = {}
    #: `MaterializedChain.untrimmed`; absent when nothing is attached.
    untrimmed: Chain | None = None
    #: `MaterializedChain.repository_steering`. Absent from a snapshot stored
    #: before repository steering was frozen, which reads back as `None`.
    repository_steering: dict[str, dict[str, str]] | None = None
    #: `MaterializedChain.harness_egress`; absent unless sandboxed at filing.
    harness_egress: dict[str, HarnessReach] | None = None
    #: `MaterializedChain.repository_env_names`; absent unless sandboxed at filing.
    repository_env_names: dict[str, tuple[str, ...]] | None = None
    #: `ResolvedChain.addons`. Absent when the chain uses no add-on, and from
    #: a snapshot stored before add-ons were pinned.
    addons: dict[str, dict[str, str | None]] | None = None


@dataclass(frozen=True)
class MaterializedChain:
    """One work item's snapshot: a resolved chain plus the decisions that do
    not change while it runs."""

    chain: ResolvedChain
    target: WorkItemTarget
    #: The policy of the item's ordinary execution context: for a workspace
    #: item, the assembled checkout's -- the tightest of every selected
    #: repository's layer (Kraft-jc39p).
    policy: InstancePolicy
    #: A workspace item's policy per selected repository id, what a task
    #: fanned out to that repository runs under. Empty for one repository.
    repository_policies: Mapping[str, InstancePolicy] = field(default_factory=dict)
    #: The work item's own override (Kraft-ab1bh), layered after every scope
    #: the chain authored (`policy_for`). Held on the item's row
    #: (`work_items.policy_override`) and attached when the row is read
    #: (`store.materialized_chain_of`), never written into the snapshot:
    #: the snapshot does not change while the item executes
    #: (`materialized-chain-is-immutable-work-item-input`), and a `PATCH` may
    #: change this.
    item_policy: WorkItemPolicy | None = None
    #: The chain before its attachment trim (skips applied), kept while the item
    #: has attachments so a not-yet-started item can drop one and get back the
    #: nodes it trimmed from its own snapshot, never the live template
    #: (Kraft-s7c04.29, Kraft-2fyjt). None when nothing is attached.
    untrimmed: Chain | None = None
    #: The steering each repository the item runs in selected in `repos.yaml`
    #: at intake, resolved against the library's profiles: repository path to
    #: an ordered name-to-instructions map, holding only repositories that
    #: named any. Frozen like task steering: editing a profile or a
    #: repository's `steering:` list reaches items filed afterwards. `None` is
    #: a snapshot stored before this was frozen, whose launches read the
    #: repository's names against the live library, the way they read the
    #: steering files they were filed with (`worker.steering.for_repository`).
    repository_steering: Mapping[str, Mapping[str, str]] | None = None
    #: A sandboxed item's harnesses as filed, by harness id: what each adds to
    #: a launch (`HarnessReach`), frozen with the sandbox so a later harness
    #: file never widens what a running item may reach. A harness with no
    #: entry adds nothing. `None`: no sandbox at filing, or a snapshot stored
    #: before this was frozen, whose launches read the live harness.
    harness_egress: Mapping[str, HarnessReach] | None = None
    #: A sandboxed item's env names as filed, by repository path: each
    #: entry's `env:` keys and `env_passthrough`. A launch passes only the
    #: live names among them (`dispatch.frozen_repo_entry`); values are never
    #: stored. `None`: as for `harness_egress`.
    repository_env_names: Mapping[str, tuple[str, ...]] | None = None

    # Fork lineage is deliberately NOT a field here. `RunFork.parent`
    # (`kraft.templates.forks`, the `run_forks` table) is the one place a fork's
    # parent is recorded: a field as well would be a second source of truth
    # that nothing keeps equal to the fork's own row.

    @property
    def task_paths(self) -> tuple[str, ...]:
        return self.chain.task_paths

    def item_sandbox(self) -> SandboxPolicy | None:
        """The one sandbox this item runs every launch in, whichever scope
        froze it (Ruling 189), or None. Raises `PolicyError` for a snapshot
        with two, which `check_scopes` refuses to build; only one filed before
        the ruling can carry them."""
        found = self.chain.scope_sandboxes(self.policy, self.item_policy)
        if len(found) > 1:
            raise PolicyError(
                "its scopes freeze different sandboxes "
                + ", ".join(f"{where}: {s.model_dump()!r}" for s, where in found.items())
                + "; a sandbox wraps the whole work item",
                field="sandbox",
            )
        return next(iter(found), None)

    def policy_for(
        self,
        scope: ResolvedNode | ResolvedStep | ResolvedTask,
        repository: str | None = None,
    ) -> InstancePolicy:
        """The effective policy `scope` runs under: this item's policy -- or,
        for a task fanned out to `repository`, that repository's -- with every
        enclosing node, step and task override applied, broadest first
        (`policy-is-layered-by-execution-scope`). Derived from the stored
        authored chain on every call, never stored beside it -- the two could
        only disagree. `materialize` already checked every scope resolves.
        `LookupError` for a repository this item did not select."""
        if repository is not None and repository not in self.target.repositories():
            raise LookupError(f"this work item selects no repository {repository!r}")
        # A repository with no policy of its own frozen falls back to the
        # item's, which is the meet of them all: never looser than its own.
        base = self.repository_policies.get(repository, self.policy) if repository else self.policy
        return _scoped(scope, base, self.item_policy)

    def work_item_policy(self) -> InstancePolicy:
        """The policy the work item as a whole runs under: this item's, with
        its own item-wide override on top and its caps read at the
        `work_item` level (Ruling 211) -- the caps its own clocks and spend
        are held to (`kraft.caps`)."""
        policy = self.policy
        if self.item_policy is not None:
            policy = self.item_policy.apply_to(policy, "")
        return policy.at_level("work_item")

    def with_item_policy(self, raw: WorkItemPolicy | dict | None) -> MaterializedChain:
        """This snapshot with a work item's own override `raw` layered on, once
        it is valid here (Kraft-ab1bh) -- the check every door that sets one
        makes: intake, a `PATCH`, a chain switch. Raises `PolicyError` whose
        `field` names the one field refused: `policy.<name>` for an item-wide
        field, `policy.paths.<path>[.<name>]` for one addressed by path.

        The same rules as every other layer, by the same engine: each path
        names a node, step or task of this chain (`ChainPath`); a fix loop's
        bounds sit on an execution node only; a safety value only tightens and
        an operational one stays within the administrator maxima, at every
        scope, for every repository a workspace item selects
        (`check_scopes`). Nothing else can be expressed: the override's model
        has no structural key, so it cannot change the chain's shape."""
        from kraft.templates.forks import ChainPath, ControlScope, PathError

        if raw is None or isinstance(raw, WorkItemPolicy):
            item = raw
        else:
            if retired := retired_keys(raw):
                where = f"policy.{retired[0]}"
                raise PolicyError(
                    f"{where}: retired: a wait's timeout is its task's own "
                    "total_time_cap_minutes, so set that on the wait task's path",
                    field=where,
                )
            try:
                item = WorkItemPolicy.model_validate(raw)
            except ValidationError as exc:
                error = exc.errors()[0]
                where = ".".join(["policy", *(str(p) for p in authored_loc(error["loc"]))])
                message = error["msg"]
                if where == "policy.budget_usd":
                    # The union (`PositiveUsd | "none"`) reports the validator
                    # arm instead of what an operator can write (#1692).
                    message = "must be a positive number, or `none`"
                raise PolicyError(
                    f"{where}: {message} (a work item's policy override sets policy "
                    "fields only; it cannot change the chain's structure)",
                    field=where,
                ) from exc
        if item is None:
            return replace(self, item_policy=None)
        for path, layer in item.paths.items():
            where = f"policy.paths.{path}"
            try:
                at = ChainPath.parse(self, path)
            except PathError as exc:
                raise PolicyError(f"{where}: {exc}", field=where) from exc
            on_exec_node = at.scope is ControlScope.NODE and isinstance(at.node.node, ExecNode)
            for name in (
                "max_attempts",
                "timeout_minutes",
                "reply_cap_per_thread",
                "reply_rounds_per_head",
            ):
                if getattr(layer, name) is not None and not on_exec_node:
                    raise PolicyError(
                        f"{where}.{name}: applies to an execution node, and {path!r} is not one",
                        field=f"{where}.{name}",
                    )
        layered = replace(self, item_policy=item)
        try:
            for base in (self.policy, *self.repository_policies.values()):
                self.chain.check_scopes(base, item)
        except PolicyError as exc:
            where = next(
                (
                    w
                    for w, layer in reversed(item.layers_at(exc.path or ""))
                    if getattr(layer, exc.field or "", None) is not None
                ),
                "policy",
            )
            where = f"{where}.{exc.field}"
            raise PolicyError(f"{where}: {exc}", field=where, path=exc.path) from exc
        return layered

    def policy_at(self, path: str) -> InstancePolicy:
        """`policy_for` the node, step or task at canonical `path`, or
        `LookupError`."""
        for node in self.chain.nodes:
            if node.id == path:
                return self.policy_for(node)
            for inner in node.body:
                if inner.id == path:
                    return self.policy_for(inner)
            for scope in (*node.steps_in(), *node.tasks()):
                if scope.path == path:
                    return self.policy_for(scope)
        raise LookupError(f"no node, step or task at {path!r} in this chain")

    def to_json(self) -> str:
        """The immutable work-item input, as one JSON document: the authored
        chain, the effective policy, and the typed target.

        The *authored* chain is what is stored, never the resolved paths -- they
        are derived from it deterministically, so storing both would let the two
        disagree.

        Steering profile bodies ARE frozen here (`ResolvedChain.steering`): a
        steering profile is a library component, chain content like a task, so
        editing its `instructions` in `library.yaml` reaches items filed
        afterwards and never one already running.

        What is NOT frozen: harness profile configuration. A task carries
        `harness: codex`, a `harnesses.yaml` profile id, and dispatch
        resolves it live (`adapters.agent.harness_profile`). That is intended:
        `harnesses.yaml` holds settings for this Kraft install -- which
        executable, which defaults -- not the chain's content. What a
        sandboxed item's harnesses add to its reach is frozen, though
        (`harness_egress`).
        """
        return _StoredMaterialization(
            chain=self.chain.chain,
            target=self.target,
            policy=self.policy,
            steering=self.chain.steering,
            addons=self.chain.addons or None,
            repository_policies=dict(self.repository_policies),
            untrimmed=self.untrimmed,
            repository_steering=(
                None
                if self.repository_steering is None
                else {p: dict(t) for p, t in self.repository_steering.items()}
            ),
            harness_egress=None if self.harness_egress is None else dict(self.harness_egress),
            repository_env_names=(
                None if self.repository_env_names is None else dict(self.repository_env_names)
            ),
        ).model_dump_json(
            # A single-repository item with no attachment keeps its exact shape,
            # and a worktree item's target its pre-in-place one: an older build,
            # which forbids unknown target keys, still reads it.
            exclude={
                **({"repository_policies": True} if not self.repository_policies else {}),
                **({"untrimmed": True} if self.untrimmed is None else {}),
                **({"repository_steering": True} if self.repository_steering is None else {}),
                **({"harness_egress": True} if self.harness_egress is None else {}),
                **({"repository_env_names": True} if self.repository_env_names is None else {}),
                **({"addons": True} if not self.chain.addons else {}),
                **({"target": {"in_place": True}} if not self.target.in_place else {}),
            }
        )

    @classmethod
    def from_json(cls, raw: str) -> MaterializedChain:
        from kraft.templates.library import TemplateLibraryError

        try:
            # Read leniently: a rule frozen before Kraft-9i6xy refused one still
            # reads, and its launch is refused instead (Kraft-9ct4q).
            stored = _StoredMaterialization.model_validate_json(raw, context=STORED_SNAPSHOT)
        except ValidationError as exc:
            raise TemplateLibraryError(f"not a materialized chain: {first_error(exc)}") from exc
        return cls(
            chain=ResolvedChain.from_chain(
                stored.chain, steering=stored.steering, addons=stored.addons
            ),
            target=stored.target,
            policy=stored.policy,
            repository_policies=stored.repository_policies,
            untrimmed=stored.untrimmed,
            repository_steering=stored.repository_steering,
            harness_egress=stored.harness_egress,
            repository_env_names=stored.repository_env_names,
        )
