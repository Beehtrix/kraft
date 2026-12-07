from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from kraft.caps import TIME_CAPPED
from kraft.policy import DEFAULT_OUTPUTS_MAX_BYTES, NO_BUDGET, Budget
from kraft.vocab import ADVANCING

if TYPE_CHECKING:
    from kraft.config import RepoEntry
    from kraft.forges import ForgesFile
    from kraft.templates.models import MaterializedChain, RecoveryPlan

#: `_dispatch` returned without launching because a spend cap was already over.
#: It is not "failed" — the agent never ran, so nothing about it failed — and it
#: outranks a co-task's failure for exactly that reason.
BUDGET = "budget"

#: `"rate_limited"` (`_subprocess.run_task`, via Task 4's `_rate_limit_rejection`).
#: Ranked above `BUDGET`/`"failed"` in `_measure_node` -- a rate limit is not
#: evidence of bad code -- but below `"paused"`, which is always a human's own
#: SIGTERM.
RATE_LIMITED = "rate_limited"

#: A measuring task that never launched (Kraft-579). Terminal like a pause: no
#: fix cycle, no counter bump, no on_failure repair -- none of those can install
#: a missing binary.
CONFIG_ERROR = "config_error"

#: The node is waiting on something outside Kraft: a forge task's external
#: wait observed its condition still pending (`kraft.waits`), instead of
#: sleeping in-process (Kraft-ru98). Ranked with `RATE_LIMITED`: a condition
#: that has not settled is not evidence about the code either. Below
#: `"paused"`, which is always a human's own instruction.
WAITING = "waiting"

#: An external wait reached its timeout still pending
#: (`external-wait-timeout-needs-human`). The session status a loop cap
#: already uses for "this ran out" -- not `failed`, because nothing about the
#: code failed, so no recovery or fix cycle may spend on it.
WAIT_TIMED_OUT = "capped_out"

#: Statuses that let the chain advance. `done_with_concerns` is deliberately
#: here: the agent finished the work — its doubts are information for the human
#: at the next gate, not a control-flow change. Shared by `resuming.py` (whole-
#: node reconciliation) and `dispatch.measure_node` (per-group), so a status
#: that counts as "moved the node forward" cannot drift between the two.
_ADVANCING = ADVANCING

#: A task moved the branch onto a newer origin tip, in a node that declares
#: `on_base_changed` (the forge reports it only there). Deliberately not in
#: `_ADVANCING`, so `measure_node` stops the node before its later steps run:
#: they must not run against a base that just moved. Not a failure --
#: `walk_node` hands it to `run_once`, which restarts the declared span.
BASE_MOVED = "base_moved"

#: A step of a node whose fix loop starts early (`FixLoop.early`) finished with
#: every task advanced and a finding eligible for the loop. `walk` hands it to
#: the fix loop, never to `on_failure`; every outcome that outranks a failed task
#: outranks it too (`dispatch.measure_node`).
ENDED_EARLY = "ended_early"

#: A task could not rebase: the forge's `conflict` status, or a raised
#: `builtins.RebaseConflict`. A task failure like any other -- unless its node
#: declares `on_base_changed.on_conflict`, in which case `measure_node` answers
#: this for the node and `walk` hands it to that handler.
CONFLICT = "conflict"

#: The node's `on_conflict` handler resolved a rebase conflict and the base
#: moved (`walk._resolve_conflict`). A base change like `BASE_MOVED`, with one
#: difference `run_once` acts on: code changed that no gate in the restart span
#: saw, so the span's approved gates reopen (Ruling 162).
CONFLICT_RESOLVED = "conflict_resolved"

#: A settled pipeline whose every failed job is the forge's own fault
#: (Kraft-h81i, Kraft-s8ul). `ci_poll` retries it internally, through the
#: forge, up to a small cap; this is what it returns once retries are
#: exhausted and it is still red -- straight to `needs_human`, spending
#: no agent turn on infrastructure a fix loop cannot fix.
INFRA_STOP = "infra_stop"

#: The forge's merge queue or train dropped the merge request after it was
#: approved and queued (a rejection, not a red pipeline). A task failure like
#: `CONFLICT`: repairable at the task tier.
MERGE_REJECTED = "merge_rejected"

#: The chain rewinds to re-run the span the rejected merge came from
#: (`MERGE_REJECTION_RESTART`). A restart like `BASE_MOVED`, handled by the walk.
MERGE_REWIND = "merge_rewind"

#: A recovery handler repaired a rejected merge and the chain restarts the
#: span. Like `CONFLICT_RESOLVED`, handled by the walk itself.
MERGE_REPAIRED = "merge_repaired"

#: A merge node's stuck escalation finished having committed: never rerun in
#: place, which would merge its change unseen. The chain rewinds to
#: `on_merge_rejected.restart_from` as after `MERGE_REPAIRED`, handled by the
#: walk itself.
ESCALATION_COMMITTED = "escalation_committed"

#: A recovery handler finished `done_with_concerns` (Kraft-s7c04.56). For an
#: ordinary task doubts are information for the next gate (`_ADVANCING`); for
#: a repair they are a verdict on whether repair was possible at all, so the
#: node is not measured again and a human reads them instead. Two exceptions
#: at the node-level repair (Kraft-yi005): in a node with a `fix_loop` the
#: failure goes to the loop, whose judge rules on the concerns before the first
#: cycle; in a node without one it is a stuck stop an escalation may answer.
#: A conflict handler is not a repair here: its concerns ride `CONFLICT_RESOLVED`.
REPAIR_DOUBTED = "repair_doubted"

#: A `read_only` step or node changed the worktree (`executor.read_only`). A
#: stop, not a failure: nothing about the implementation's code failed, and a
#: fix loop or recovery writing more would not make the check true.
READ_ONLY_VIOLATED = "read_only_violated"

#: An in-place item's checkout could not be taken without forcing it
#: (`inplace.CheckoutRefused`): the task never launched, and the person's
#: checkout is theirs to sort out. Its session is the `config_error` row whose
#: log is the reason.
CHECKOUT_REFUSED = "checkout_refused"

#: The merge handler did not merge: the head it would push is not the one the
#: final review approved (`kraft.reviewed_head`). A stop, not a failure:
#: nothing a fix loop or a recovery could write makes the head a reviewed one,
#: and a commit from either would only be more code nobody saw. The walk holds
#: the item before the final review again (`walk._stop_unreviewed`).
UNREVIEWED_HEAD = "unreviewed_head"

#: The forge merged a head the final review did not approve, after Kraft asked
#: it to merge the approved one: the code is already on the base branch. A stop
#: for a person (`walk._stop_landed_unreviewed`), not a failure -- a fix loop or
#: an escalation cannot unmerge it -- and no rewind: reopening gates on code that
#: has landed would review nothing.
LANDED_UNREVIEWED = "landed_unreviewed"


#: The tier that handles each status, in one place so a new status cannot be
#: added without declaring where it is handled.
#:
#: * `advance` -- the node moves forward.
#: * `task`    -- the one task is repairable/retryable (binding `on_failure`,
#:   then node repair, then `fix_loop`).
#: * `node`    -- the node's own fix loop takes it, before any recovery.
#: * `chain`   -- handled by the chain walk itself, not a retry (a bounce).
#: * `stop`    -- no retry at any tier: a pause, a budget breach, a config
#:   error, a rate limit, a wait handed back to the scheduler, an infra-red
#:   pipeline that goes straight to `needs_human`.
SCOPE: dict[str, str] = {
    "done": "advance",
    "done_with_concerns": "advance",
    "failed": "task",
    "needs_context": "task",
    CONFLICT: "task",  # a failure, unless the node declares an explicit on_conflict handler
    "paused": "stop",  # a human's own SIGTERM
    BUDGET: "stop",  # nothing ran; a fix cycle would only spend more
    RATE_LIMITED: "stop",
    CONFIG_ERROR: "stop",
    WAITING: "stop",  # handed back to the scheduler; re-entry resumes, it does not retry
    WAIT_TIMED_OUT: "stop",  # the wait ran out; a person decides, not a fix loop
    INFRA_STOP: "stop",  # forge's own fault; a fix loop cannot fix it
    MERGE_REJECTED: "task",  # the queue dropped the merge; repairable like a conflict
    REPAIR_DOUBTED: "stop",  # a repair doubts itself; a person decides (a fix loop takes it first)
    READ_ONLY_VIOLATED: "stop",  # a read_only scope wrote; a person looks
    CHECKOUT_REFUSED: "stop",  # the person's checkout; never forced, never retried
    UNREVIEWED_HEAD: "stop",  # the merge would push code no final review saw
    LANDED_UNREVIEWED: "stop",  # the forge merged code no final review saw; a person looks
    TIME_CAPPED: "stop",  # a scope's time ran out; a person decides (Ruling 194)
    ENDED_EARLY: "node",  # eligible findings in an early step; the node's fix loop takes them
    BASE_MOVED: "chain",  # the bounce, taken by run_once
    CONFLICT_RESOLVED: "chain",  # the same restart, reopening the span's gates
    MERGE_REWIND: "chain",  # the walk rewinds to re-run the rejected span
    MERGE_REPAIRED: "chain",  # a repaired rejection restarts the span
    ESCALATION_COMMITTED: "chain",  # a merge node's escalation committed: the same rewind
}


#: What one gate approval must also do, and the chain it leaves behind:
#: `kraft.api.routes.gates.apply_approval`, partially applied over the app state. `None` means
#: no door is wired up, and an agent may not approve at all -- see
#: `kraft.executor.gates.review_gates`.
#:
#: `Callable[..., ...]`, not a fixed two-positional signature: `review_gates`
#: also calls it with the keyword-only `seen=` `apply_approval` already takes
#: (Kraft-rndd1) -- the digest of what its own reviewer read, bound the same
#: way a person's `seen` is.
OnApprove = Callable[..., Awaitable[tuple[dict | None, str | None]]]


@dataclass(frozen=True)
class LaunchContext:
    """The repo config an agent dispatch resolves against.

    `None` on any field means "nothing configured", not "look elsewhere" —
    `agent.resolve_invocation` already treats a missing repo entry as empty.
    Threaded keyword-only, `launch: LaunchContext | None = None`, from
    `kraft.api` down through every walk/resume path so a work item's repo
    config reaches its agent launches, including reattach and the fix cycle.

    `skills_dir` is where an operator may override a bundled method file;
    `None` means the packaged copies only.
    """

    repo_entry: RepoEntry | None
    skills_dir: Path | None = None
    #: Every connected repository entry with an `id`, by that id: what a task
    #: fanned out to a workspace member reads instead of `repo_entry` (its
    #: setup, test scopes, sandbox). Empty when nothing has an id.
    repositories: Mapping[str, RepoEntry] = field(default_factory=dict)
    #: Reads `forges.yaml`'s accounts as running now (`st.forges`, None when it
    #: never loaded) and, only while None, why. Read at each forge node, not
    #: copied: a walk outlives a reload, a forge removal and the boot order.
    forges: Callable[[], tuple[ForgesFile | None, str | None]] | None = None
    #: The live library's steering profiles, name to instructions: read only
    #: by an item whose snapshot predates frozen repository steering
    #: (`steering.for_repository`). Everything else runs on its snapshot's.
    library_steering: Mapping[str, str] = field(default_factory=dict)
    #: `revision.artifact_digest` bound to the live template library
    #: (Kraft-rndd1): what a chain-revision gate's artifact currently
    #: resolves to, the same rendering a person's `GET .../artifact` computes
    #: (`kraft.api.routes.artifacts.get_work_item_artifact`). `None` when no
    #: library is available to resolve it -- a launch built with no `st.library`
    #: at hand, or one that predates this field. `gate_review.review` uses it
    #: to capture a digest of what it is about to dispatch its reviewer onto,
    #: right before it does, so the reviewer's own approval can be bound to
    #: exactly that, not to whatever a person separately rendered.
    chain_revision_digest: Callable[..., str | None] | None = None
    #: `revision.rebase_conflict_handler` bound to the live template library:
    #: the library's `resolve_rebase_conflict`, resolved for an item's chain
    #: and repository, that a retry hands a rebase conflict to when the node
    #: it starts at declares no `on_conflict` (`walk._door_conflict`). None,
    #: or answering None: no fallback, and the conflict stops for a person.
    rebase_conflict_handler: (
        Callable[[MaterializedChain, str | None], RecoveryPlan | None] | None
    ) = None
    #: `max_slices` at launch: how many slices a plan may declare and still be
    #: sliced (`slices.slicing_input`).
    max_slices: int = 6
    #: `storage.room_for` bound to the live state: why this many new worktrees
    #: do not fit, or None. A fork asks before it files any child.
    slice_room: Callable[[int], str | None] | None = None
    #: The id of the item's own repository (a workspace's root): the one repo
    #: library its launches may read (`addons.load.for_item`). Kept for a
    #: fanned-out member's run too. None: no id, so no repo library.
    item_repo_id: str | None = None
    #: `storage.outputs.max_size` at launch: what a writer's step outputs may
    #: total (`kraft.outputs`). Recorded with the session, so a capture after a
    #: restart uses the number the session launched under.
    outputs_max_bytes: int = DEFAULT_OUTPUTS_MAX_BYTES
    #: The instance's dollar caps (`policy.budget`), for the launches that are not the walk's:
    #: an escalation turn, a gate review, a review reply. An ACP launch is refused under a cap
    #: its entry cannot be counted against (`agent._run_agent_task`).
    budget: Budget = NO_BUDGET


class Steer:
    """A steer note, good for exactly one agent launch.

    Both entry points mean the same thing by it — "say this to the next agent you
    start" — so it is carried down the walk and consumed by whichever dispatch
    gets there first, rather than each caller guessing which task that will be.

    `source` says who wrote it, and two different readers ask two different
    questions of it. It replaced a `human` boolean that was answering both at
    once, which is why a gate reviewer's verdict could not be fixed without
    breaking something else (Kraft-s7c04.6).

    * `"human"` -- a typed `/retry --steer` or `/resume --steer`.
    * `"seeded"` -- Kraft's own recap of the last review's unresolved findings
      (Kraft-7sec second half), and the rebase-drift note it writes for itself
      mid-bounce. Nobody typed these, and a prompt that says a person did is
      the misattribution this field exists to keep out.
    * `"gate_review"` -- an automated gate review's own verdict, carried into
      the re-run it triggered. Not a human's, and not Kraft's own recap either:
      an agent's judgement about this artifact, which may have committed in the
      worktree itself.
    """

    #: Sources whose note reaches a dispatch without the fix-loop judge getting
    #: a say. See `exempts_judge`.
    _JUDGE_EXEMPT = ("human", "gate_review")

    def __init__(
        self,
        text: str | None = None,
        *,
        source: str = "human",
        to: dict[str, str] | None = None,
        node: str | None = None,
    ) -> None:
        self._text = text or None
        self.source = source
        #: The node a rejection's note is for, the one the rejection re-enters
        #: (`gate-decision-is-recorded-with-its-note`): unspent once that node
        #: completes, it is reported undelivered rather than handed to whichever
        #: agent runs next, which may then act on a request meant for another
        #: node (Kraft-aio76). `None`: the next agent launch anywhere takes it.
        self.node = node
        #: A steer addressed to tasks by path (`resuming.resume_steer`): each
        #: named task's launch takes its own text, once, and no other launch
        #: takes any (`steer-defaults-to-all-paused-agent-tasks`,
        #: `steer-can-address-paused-agent-tasks-individually`). `None` is the
        #: unaddressed note the first agent launch takes.
        self._to = dict(to) if to else None
        #: Nodes whose launches never take this note: the ones a retry at a
        #: gate reruns ahead of that gate for its rebase conflict (Kraft-np3sh).
        #: The note is for the gate and the work after it, where the retry
        #: route checked it could land, so it is still there to report
        #: undelivered when the gate asks again.
        self.withheld: frozenset[str] = frozenset()

    @property
    def targeted(self) -> bool:
        return self._to is not None

    @property
    def human(self) -> bool:
        """Whether a prompt may say a person wrote this. `prompts.steer_prefix`
        picks its template from `source` directly; this stays for readers that
        only need the yes/no."""
        return self.source == "human"

    @property
    def exempts_judge(self) -> bool:
        """Whether this steer reaches a dispatch without the fix-loop judge
        getting a say (`walk.walk_node`'s `judge_due`).

        The note lives only in this object -- `take()` empties it and nothing
        re-delivers it -- so a `stop_needs_human` before it is delivered
        discards it and re-strands the item on the very trend the steer was the
        answer to. That is why a human's steer is exempt, and it is just as true
        of a gate reviewer's verdict, whose `concerns` is the entire content of
        a `fixed`/`reject` decision.

        `seeded` is the exception, and keeps today's behaviour: it is Kraft's
        own recap of findings the next measurement will re-report anyway, so
        nothing is lost by letting the judge stop first.
        """
        return self.source in self._JUDGE_EXEMPT

    def take(self, path: str | None = None) -> str | None:
        """The note for the launch of `path`. An addressed steer answers only a
        task it names; asked with no path, it gives up everything still
        undelivered (what `walk._report_if_undelivered` reports): one text
        every task was given as itself, different ones by task. A task of a
        node it is `withheld` from gets nothing."""
        if path is not None and self.withholds(path.split(".", 1)[0]):
            return None
        if self._to is not None:
            if path is not None:
                return self._to.pop(path, None)
            left, self._to = self._to, {}
            if len(set(left.values())) == 1:
                return next(iter(left.values()))
            return "\n".join(f"{p}: {t}" for p, t in left.items()) or None
        text, self._text = self._text, None
        return text

    def withholds(self, node_id: str) -> bool:
        """Whether a launch in `node_id` must not take this note (`withheld`)."""
        return node_id in self.withheld

    def __bool__(self) -> bool:
        return bool(self._to) if self._to is not None else self._text is not None
