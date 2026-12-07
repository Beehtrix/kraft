# Technical design: template schema V1

> **Status:** implemented in `src/kraft/templates/`. This is the original design
> and is kept for its reasoning. Where it differs from the code or from
> [`docs/intent/templates-v1.md`](intent/templates-v1.md), the code and the
> intent document win.

This document gives concrete shapes for the behaviours in
[`templates-v1.md`](intent/templates-v1.md). It is deliberately a design
draft, not an implementation plan.

## Configuration layout

```text
config/
  policy.yaml       # instance defaults and administrator maxima
  intake.yaml       # auto-intake and schedules
  harnesses.yaml    # installed agent-runtime profiles
  repos.yaml        # repositories, workspaces, and monorepo areas
  library.yaml      # reusable steering, tasks, steps, and nodes
  chains/
    default.yaml    # one selectable chain per file
    quick-task.yaml
```

`registry.yaml`, hook names, and `gate_after` do not exist in V1.

On a major schema-version upgrade, Kraft warns before replacing the installed
template configuration, requires explicit acceptance (or the CLI's affirmative
flag), and makes a recoverable backup first.  A migration helper may be
offered, but V1 does not depend on one.

## Policy

```yaml
# policy.yaml
defaults:
  timeout_minutes: 60
  max_attempts: 3
  allowed_harnesses: [codex, claude]

maxima:
  token_budget: 2_000_000
  allowed_tools: [git, shell, pytest]
  allowed_harnesses: [codex, claude]
```

Safety restrictions only become tighter as policy is resolved:

```text
administrator maxima
  → repository restrictions
  → work-item operational override
  → chain → node → step → task
```

The work-item layer may change normal operational ceilings within the
administrator maxima. It cannot relax repository or administrator safety
restrictions.

## Harness profiles

A provider is a code or plugin adapter for an agent runtime. A harness profile
is one configured instance of a provider. Profiles belong to the installation,
not to a chain.

```yaml
# harnesses.yaml
harnesses:
  codex:
    provider: codex
    enabled: true
    executable: codex
    defaults:
      model: gpt-5.6-terra
      effort: medium

  claude:
    provider: claude
    enabled: true
    executable: claude
    defaults:
      model: sonnet

profiles:
  deep:
    effort: high
    model: { claude: opus, codex: gpt-5.6-sol }
  strong:
    effort: high
    model: { claude: sonnet, codex: gpt-5.6-terra }
  fast:
    effort: low
    model: { claude: haiku }
```

The provider package declares its typed capability and runtime-option schema.
It owns invocation, context injection, session resumption, skill loading,
usage parsing, and validation of those capabilities. A profile selects only
from that provider-declared surface; it does not contain arbitrary command
fragments or result-parser definitions.

`profiles:` holds the **agent profiles**: named model tiers an agent task
selects with `profile:` instead of its own `model:`/`effort:` (Kraft-ps1ao).
`model` is keyed by provider id, so a tier means the same thing on every
harness of that provider; a profile may omit a provider, and only a task that
pairs it with a harness of that provider is refused -- at the Settings view,
in `doctor`, and at launch (`ProfileUnavailable`, a `HarnessUnavailable`),
never by substituting a model. A task takes exactly one route, and through
`extends` the nearer layer's route wins whole. The profile fills the rung the
task's own fields would: below the node and item overrides and escalation,
above the repository's `models:` and the harness `defaults:`. The task's
`profile:` name is chain content, frozen at intake; the profile's body is
installation configuration, read live at each launch.

A profile may carry a default `fallback:` list, which a task's own list
replaces (Kraft-0a3h8). None ships; the recommended start is:

```yaml
profiles:
  deep:
    effort: high
    model: { claude: opus, codex: gpt-5.6-sol }
    fallback:
      - { harness: codex }            # same tier, other harness
      - { profile: strong }           # other tier; strong's own list is not followed
```

## Repositories, workspaces, and areas

`repos` lists the real Git repositories, one entry each, found by `path`; an
entry that a workspace references also carries an `id`. Only a repository can
own a forge merge request. `workspaces` describe a virtual monorepo made from a
root repository and mounted child repositories, naming each by that `id`.
`areas` are path-scoped execution contexts inside one real repository; they are
never forge targets. A top-level `repositories:` key is refused rather than
read: the list is `repos:`.

```yaml
# repos.yaml
repos:
  - id: product_root
    path: /work/product
    enabled: true
    default_chain: default
    forge: github
    project: acme/product

  - id: api
    path: /work/product/services/api
    enabled: true
    forge: github
    project: acme/api
    setup_command: just setup
    local_files: [.env.test]
    env: { CI: "1" }
    env_passthrough: [NPM_TOKEN]
    test_scopes:
      - paths: [src/**, tests/**]
        command: just test
    steering: [project-standards]
    policy:
      allowed_harnesses: [codex, claude]

  - id: platform
    path: /work/platform
    enabled: true
    forge: github
    project: acme/platform
    areas:
      python_api:
        paths: [services/api/**]
        setup: uv sync
        verification:
          test_scopes:
            - paths: [services/api/**, tests/api/**]
              command: just test-api
      java_worker:
        paths: [services/worker/**]
        setup: ./gradlew classes
        verification:
          test_scopes:
            - paths: [services/worker/**, tests/worker/**]
              command: ./gradlew test

workspaces:
  product:
    root: product_root
    root_pointer_default: ignore
    members:
      api: { repository: api, path: services/api }
```

Repository and area test scopes are one table after resolution. A selected
area's setup is applied before its scope runs. A changed path that selects an
area omitted at intake still activates that area's setup and tests.

## Library components

Library names are reusable component names, not runtime identifiers. A task or
step written inside a reusable node has a local identifier; the resolved chain
assigns it a canonical complete execution path. `tasks` is authoring shorthand
for one resolved step named `main`, whether it appears on an exec node,
recovery plan, or fix loop.

`steering` is the one steering store. A task selects profiles with its own
`steering:`, and a repository with `steering:` in its `repos.yaml` entry; both
are resolved at intake and frozen into the work item's snapshot (the task's
with the chain, the repository's as `repository_steering`, keyed by
repository path). A launch injects the repository's, then the task's. A
launch against the item's own repository looks itself up by the item's own
repo as recorded at intake, so editing `repos.yaml`'s `path:` for it does not
drop an in-flight item's frozen steering; a repository that named nothing at
intake gets nothing, whatever `repos.yaml` says now. A fanned-out member
repository is still looked up by its own live `repos.yaml` path, so a
member's path edited mid-flight still silently loses its steering
(Kraft-ku1um). The pre-1.0 `templates/steering/*.md` files are folded into
this section on the first start and moved aside.

```yaml
# library.yaml
steering:
  project-standards:
    instructions: |
      Keep changes focused. Run the relevant checks before finishing.

  never-signal-processes-you-didnt-start:
    instructions: >-
      Never signal a process you did not start. If something is already
      listening on a port you need, it is not a stale leftover to clear -- it
      might be the Kraft daemon serving other work right now. Check
      $KRAFT_DAEMON_PID and $KRAFT_DAEMON_PORT in your environment before
      touching anything you find on a port: if the pid or the port matches, it
      is the daemon, and `kill`, `pkill`, or piping `lsof` into `xargs kill`
      would take down orchestration for every other work item on this install,
      including this one. Ask any server you start yourself for an ephemeral
      port (bind port 0, or leave KRAFT_PORT unset) rather than reuse the
      daemon's. If a task genuinely needs the daemon's own port, that is a
      question for a human, not something to resolve by killing what is
      already there.

tasks:
  spec_author:
    kind: agent
    harness: claude
    prompt: Produce the work item's specification.
    produces: spec
    skill: kraft:spec
    steering: [project-standards]

  plan_author:
    kind: agent
    harness: claude
    prompt: Produce an executable implementation plan from the approved spec.
    produces: plan
    skill: kraft:plan

  revise_chain:
    kind: agent
    harness: claude
    prompt: >-
      Decide whether the rest of this chain still fits the approved spec and
      plan, and propose the smallest change set if it does not.
    produces: chain_revision
    skill: kraft:chain-review

  implementer:
    kind: agent
    harness: claude
    profile: strong
    prompt: Implement the approved plan.
    policy:
      # One run's running time. Every successful implementer run on record
      # finished inside 96 minutes (p99 73), so this binds only a run that has
      # already gone wrong, and stops it for a person.
      time_cap_minutes: 120

  verify_changed_scopes:
    kind: builtin
    ref: kraft.verify_changed_test_scopes
    scope: each_repository
    execution: sequential

  code_review:
    kind: agent
    harness: claude
    prompt: Review this work item's change for defects its passing tests do not catch.
    skill: kraft:code-review
    inputs: [review_package, carried_findings, previous_review]

  gate_reviewer:
    kind: agent
    harness: claude
    prompt: Check this gate before the person decides.
    skill: kraft:gate-review

  repair_verification:
    kind: agent
    harness: claude
    profile: strong
    prompt: Fix the failing tests and the review findings this node's verification reported.

  repair_mr_feedback:
    kind: agent
    harness: claude
    profile: strong
    prompt: Resolve the current CI failures and actionable merge-request feedback.
    inputs: [pr_rules]

  triage_review_feedback:
    kind: agent
    harness: claude
    profile: fast
    prompt: Decide which of the review bots' feedback on this merge request needs a change.
    skill: kraft:review-feedback
    inputs: [bot_feedback, previous_review, pr_rules]

  repair_mr_checks:
    kind: agent
    harness: claude
    profile: strong
    prompt: >-
      Repair what fails the merge request's checks from outside the code, such
      as a missing or wrong label. A code failure is the fix loop's, which runs
      after you.
    skill: kraft:mr-metadata-repair
    inputs: [pr_rules]

  # The `on_merge_rejected` repair of the default chain's `merge`: the merge
  # train or merge queue ran its own pipeline on the merge request merged
  # into the target branch as it is now, and that pipeline failed.
  repair_merge_queue_failure:
    kind: agent
    harness: claude
    profile: strong
    prompt: Fix what made the merge train or merge queue reject this merge request.
    skill: kraft:merge-queue-repair
    inputs: [pr_rules]

  # The conflict handler of a slice group's join (`executor.join`): a slice's
  # commits conflict with what the slices before it put on this branch. Chain
  # revision attaches it to the group; without it a person is asked. The note
  # it is sent with names the slice, its range, the files and the exact steps.
  resolve_join_conflict:
    kind: agent
    harness: claude
    profile: strong
    prompt: >-
      Replay the slice the note names onto this branch with the exact git
      steps it gives, resolving each conflict so both slices' work survives.
      Never drop the -x line, never skip a commit, never abort. If you cannot
      resolve it, stop and say why: a person takes it from there.

  # Opt-in `on_base_changed.on_conflict` handler: the base moved and Kraft's own
  # rebase conflicted while the item waited on CI. The note it is sent with
  # names the branch, both bases, what landed upstream and the rebase to re-run.
  # No chain of ours names it; a chain that wants it says so.
  resolve_rebase_conflict:
    kind: agent
    harness: claude
    profile: strong
    prompt: >-
      Re-run the rebase the note names and resolve each conflict so both this
      branch's work and what landed upstream survive. Finish the rebase and
      leave the branch on the new base. If you cannot resolve it, report
      status: failed and say why: a person takes it from there.

  strict_judge:
    kind: agent
    harness: claude
    profile: strong
    prompt: Decide whether another repair attempt is justified.
    skill: kraft:fix-loop-judge
    inputs: [review_package]

  # Rebase onto the item's base branch right before the draft MR
  # opens, so it targets where the base actually is rather than wherever it
  # was when the worktree was cut. `scope: once` -- not `each_repository` --
  # deliberately: `builtins.mr_rebase` walks a workspace's changed members
  # itself, each onto its own default branch, then the root,
  # the same way `open_draft_mr`'s forge handler walks every repository.
  mr_rebase:
    kind: builtin
    ref: kraft.mr_rebase

  open_draft_mr:
    kind: forge
    target: mr.open_draft
    scope: each_repository

  sync_draft_mr:
    kind: forge
    target: mr.sync
    scope: each_repository

  await_mr_ci:
    kind: forge
    target: mr.ci
    scope: each_repository
    policy:
      total_time_cap_minutes: 90
    wait:
      polling:
        initial_interval: 30s
        max_interval: 5m

  await_automated_review:
    kind: forge
    target: mr.automated_review
    scope: each_repository
    policy:
      total_time_cap_minutes: 30
    config:
      grace_period: 60s
    wait:
      polling:
        initial_interval: 30s
        max_interval: 5m

  describe_mr:
    kind: agent
    harness: claude
    prompt: >-
      Write the merge request's title, labels and description, following
      this repository's own rules for them. Leave reviewers empty unless
      those rules name one; CODEOWNERS does not count, the forge handles
      code owners itself.
    produces: mr_meta
    skill: kraft:mr-metadata
    inputs: [pr_rules]

  write_work_brief:
    kind: agent
    harness: claude
    prompt: Write the work brief a human reads before approving the draft merge request.
    produces: work_brief
    skill: kraft:work-brief

  write_summary:
    kind: agent
    harness: claude
    prompt: Write the work-item summary and review brief.
    produces: review_brief
    skill: kraft:review-brief
    inputs: [triage_verdict]

  mark_mr_ready:
    kind: forge
    target: mr.mark_ready
    scope: each_repository

  await_external_approval:
    kind: forge
    target: mr.external_approval
    scope: each_repository
    policy:
      total_time_cap_minutes: 10080
    wait:
      polling:
        initial_interval: 5m
        max_interval: 1h

  merge_mr:
    kind: forge
    target: mr.merge
    scope: each_repository

  await_post_merge_ci:
    kind: forge
    target: mr.post_merge_ci
    scope: each_repository
    policy:
      total_time_cap_minutes: 90
    wait:
      polling:
        initial_interval: 30s
        max_interval: 5m

nodes:
  implementation:
    kind: exec
    tasks:
      - id: implement
        extends: implementer

  verification:
    kind: exec
    steps:
      - id: tests
        tasks: [{id: test_changed_scopes, extends: verify_changed_scopes}]
      - id: review
        read_only: true
        tasks: [{id: code_review, extends: code_review}]
    fix_loop:
      tasks:
        - id: repair
          extends: repair_verification
      judge:
        id: judge
        extends: strict_judge
      max_attempts: 2

  post_draft_feedback:
    kind: exec
    steps:
      - id: automated_review
        tasks:
          - id: await_review
            extends: await_automated_review
            # This node's own: the library task keeps watch_ci off and 30 minutes.
            config:
              watch_ci: true
            policy:
              total_time_cap_minutes: 10
      - id: review_feedback
        read_only: true
        tasks: [{id: triage, extends: triage_review_feedback}]
      - id: ci
        tasks: [{id: await_ci, extends: await_mr_ci}]
    on_failure:
      steps:
        - id: repair
          tasks: [{id: repair_feedback, extends: repair_mr_checks}]
        - id: sync
          tasks: [{id: sync_mr, extends: sync_draft_mr}]
    fix_loop:
      early: true
      steps:
        - id: repair
          tasks: [{id: repair, extends: repair_mr_feedback}]
        - id: sync
          tasks: [{id: sync, extends: sync_draft_mr}]
      judge:
        id: judge
        extends: strict_judge
      max_attempts: 3
```

The `produces` contract is Kraft-owned. An agent task may select one skill as a
method, but the contract is supplied before the skill and steering and cannot
be removed by either.

An agent task may declare a `fallback:` list, tried in order when its launch
is rate-limited or its harness is unavailable. No shipped task declares one:

```yaml
  implementer:
    kind: agent
    harness: claude
    model: opus
    effort: high
    fallback:
      - { model: sonnet }                          # keeps harness and effort
      - { harness: codex, model: gpt-5.6-terra }
```

An entry takes an optional `harness:` plus one route, `profile:` or
`model:`/`effort:`. It keeps what it omits from the task's own launch, and
every entry's harness must be in the task's `allowed_harnesses`. The work item's and the
node's overrides pick the task's own launch only. Every skip or switch writes
one `launch_fallback` event.

The provider or recipe behind `automated_review` owns webhooks, forge API
calls, CLI probes, and other transport details. The task reports only ordinary
pending, clean, actionable, or error results.

## Chain example

```yaml
# chains/default.yaml
id: default

nodes:
  - id: spec
    kind: exec
    tasks:
      - id: author
        extends: spec_author

  - id: spec_approval
    kind: gate
    message: Review and approve the specification.
    artifact: spec
    reject_to: spec
    auto_review_mode: checks_first
    auto_review:
      id: auto_review
      extends: gate_reviewer

  - id: plan
    kind: exec
    tasks:
      - id: author
        extends: plan_author

  - id: plan_approval
    kind: gate
    message: Review and approve the implementation plan.
    artifact: plan
    reject_to: plan
    auto_review_mode: checks_first
    auto_review:
      id: auto_review
      extends: gate_reviewer

  # The chain was chosen at intake, before the spec and plan
  # existed. Now both are approved, one agent reads them against the nodes
  # still to run and proposes a change set -- or, usually, none, which passes
  # the gate below without asking anyone.
  - id: chain_revision
    kind: exec
    tasks:
      - id: revise
        extends: revise_chain

  - id: chain_revision_approval
    kind: gate
    message: Review the proposed change to the rest of this chain.
    artifact: chain_revision
    reject_to: chain_revision
    auto_review_mode: checks_first
    auto_review:
      id: auto_review
      extends: gate_reviewer

  - id: implementation
    extends: implementation

  - id: verification
    extends: verification

  - id: work_brief
    kind: exec
    tasks:
      - id: author
        extends: write_work_brief

  - id: local_review
    kind: gate
    message: Approve creating a draft merge request.
    artifact: work_brief
    reject_to: implementation
    auto_review_mode: checks_first
    auto_review:
      id: auto_review
      extends: gate_reviewer

  # Its own node, not a task before `open`: a node wholly produces one kind or
  # declares none, and `open` produces nothing.
  - id: describe_merge_request
    kind: exec
    tasks:
      - id: author
        extends: describe_mr

  # `steps`, not the `tasks` shorthand -- a `tasks` group is one
  # concurrent group (`exec-node-orders-concurrent-task-groups`), and the
  # rebase must finish before `open` runs, not race it.
  - id: draft_merge_request
    kind: exec
    steps:
      - id: rebase
        tasks: [{id: rebase, extends: mr_rebase}]
      - id: open
        tasks: [{id: open, extends: open_draft_mr}]

  - id: merge_request_feedback
    extends: post_draft_feedback
    on_base_changed:
      restart_from: verification

  # Its review brief goes outside the repository, so the branch final_review
  # sees is the one CI ran on: a summary that commits or rebases stops.
  - id: work_item_summary
    kind: exec
    read_only: true
    tasks:
      - id: author
        extends: write_summary

  - id: final_review
    kind: gate
    chain_finalized: true
    message: Review the complete work item and merge-request summary.
    artifact: review_brief
    reject_to: implementation
    auto_review_mode: checks_first
    auto_review:
      id: auto_review
      extends: gate_reviewer

  - id: mark_ready
    kind: exec
    tasks:
      - id: ready
        extends: mark_mr_ready

  - id: external_approval
    kind: exec
    tasks:
      - id: await
        extends: await_external_approval

  # A merge train or merge queue that drops the merge request (its own
  # pipeline failed, or the target branch moved under it) sends the item back
  # through the merge request's CI and a fresh `final_review`, after the repair
  # fixed the code. A conflict Kraft's forced rebase already cleared needs no
  # repair, only the rewind.
  - id: merge
    kind: exec
    tasks:
      - id: merge
        extends: merge_mr
    on_merge_rejected:
      restart_from: merge_request_feedback
      repair:
        tasks:
          - id: repair
            extends: repair_merge_queue_failure

  - id: post_merge_ci
    kind: exec
    tasks:
      - id: await
        extends: await_post_merge_ci
```

`implementation` runs the implementing agent once and has no fix loop.
`verification` runs the changed test scopes and then, in a later step, the
in-loop code review -- so the review runs only on green tests, because a step
group stops at its first failure. Its fix loop repairs either and re-measures
the node from its first step, so a failure re-runs the tests and the review,
never the implementer. `work_brief` writes the document `local_review` shows:
what was asked, what changed, what was verified and reviewed, what is
unresolved, and that approving opens the draft merge request and starts CI.
`merge_request_feedback` declares `on_base_changed.restart_from:
verification`, so a rebase there re-tests and re-reviews the rebased head.
`merge` declares `on_merge_rejected`: when a GitLab merge train or GitHub merge
queue drops the merge request, the `repair_merge_queue_failure` task fixes the
branch against the target as it now is, the approved gates between
`merge_request_feedback` and `merge` (notably `final_review`) reopen, and the
chain restarts at `merge_request_feedback`. The policy is a sibling of
`on_base_changed` with the same `restart_from` rule, except that it must name
an *earlier* execution node -- before the chain's first `chain_finalized`
gate when that gate comes before the merge node, so a rewind always passes it
-- and only a node holding an `mr.merge` task may declare it. A node that
declares it may not also declare a `fix_loop`: only the repair answers a drop,
and a fix cycle's commit would be merged by the next measure unseen. An
`on_failure` -- on the node, on any of its steps, or on any of its tasks --
must be `read_only` (`on_failure: {read_only: true, tasks: [...]}`, or every
step of a `steps` plan): it answers a merge that failed for another reason,
and the merge re-runs in place, so it may wait, retry or comment but never
commit. A read_only violation there holds the item at `restart_from` with the
gates reopened. A commit an escalation makes while the item stands on the
merge node -- its declared `escalation` task, or a generic escalation agent --
is never merged in place either: the declared task's success rewinds to
`restart_from` under the same cap, any other ending holds the item there, and
an agent's turn holds it there and points its own retry there. Any merging
node after the final gate restarts an
`on_base_changed` before that gate too. Its rewinds count under `<node>.on_merge_rejected`, 3
attempts over a week unless `loops:` overrides them, checked before the repair
runs. Coming back to the merge node with the drop unanswered -- a resume, a
rate-limit relaunch, a person's retry of that node -- runs the repair again;
it never asks the forge to merge the head it rejected.

The optional `local_review` gate is omitted by chains that should create a
draft immediately after local verification. This example also includes an
automated-review task; a repository without an expected automated reviewer
selects a chain variant that omits that task.

## Resolution and execution

Resolution expands `extends`, recursively merges objects, replaces arrays, and
validates references and component kinds. `extends` resolves only to a parent
of the same component kind: an inline chain node may therefore extend a
library node, but never a task, step, or chain. Resolved identifiers preserve
the authored local names but use complete canonical execution paths for
addressing:

- `verification.tests.test_changed_scopes`
- `verification.review.code_review`
- `spec.main.author`
- `merge_request_feedback.on_failure.repair.repair_feedback`
- `merge_request_feedback.fix_loop.repair.repair`
- `verification.fix_loop.main.repair`
- `merge_request_feedback.fix_loop.judge`
- `merge.on_merge_rejected.repair.main.repair`

This makes every ordinary, recovery, and fix-loop step or task unambiguous in
events, sessions, diagnostics, steering, and operator controls. `main`,
`on_failure`, `fix_loop`, `judge`, `escalation`, `on_base_changed`,
`on_conflict`, and `on_merge_rejected` are reserved step identifiers. A node's
merge-rejection repair resolves under `<node>.on_merge_rejected.repair`, as
`merge.on_merge_rejected.repair.main.repair`.

Because a canonical path is its container's path plus one local identifier,
global uniqueness is not a global property to enforce -- it follows from
checking that siblings within each immediate container have distinct local
identifiers. Resolution validates per container; it does not need a registry
of every path in the chain. Two further local rules make that sufficient:

- an authored identifier matches `[a-z][a-z0-9_-]*`, so it cannot contain the
  `.` separator and forge a path it does not occupy;
- an authored step identifier, or the identifier of a dedicated task in step
  position, is not one of the reserved segments above.

A resolver still builds a path-to-source map, but for diagnostics rather than
enforcement: it is what lets an error name the file a component's definition
came from when it was inherited. A duplicate is reported as its container's
path plus the colliding local identifier -- that is where the check happens and
it is sufficient to locate the collision, so no global path registry is built
to name "both paths".

**"Task" stays overloaded on purpose -- that is not a defect.** A *chain task*
is the V1 execution unit addressed by the canonical path above: a `BuiltinTask`,
`AgentTask`, `SubprocessTask`, or `ForgeTask` at a step's position in a node,
or in one of a node's dedicated positions (`judge`, `escalation`,
`auto_review`). A *plan task* is a `## Task N` heading in an implementation plan, addressed by
ordinal (`kraft.progress.parse_tasks`) rather than by path. Kraft does not own
the `## Task N` heading format or the `Task 7:` commit-subject convention that
names it; it only reads them. The two vocabularies meet at one boundary: the
`plan_progress` event (`POST /api/work-items/{id}/progress`) reports a *plan*
task's ordinal, never a chain task's path, and is named for that -- it used to
be called `task_progress`, which read as a chain-task event once V1 made chain
tasks operator-addressable and per-task events real.

Materialization binds a resolved chain to a work item, applying effective
policy, intake attachments, and an immutable target:

```yaml
target:
  kind: workspace
  workspace: product
  members: [api]
  include_root: false
  root_pointer_policy: bump
```

For a workspace item, tasks use an assembled checkout containing selected child
repositories. `scope: each_repository` fans a task out once for every selected
real repository; the default scope runs once in the ordinary assembled
context.

External waits persist their condition and next observation time, then release
the worker. A shared due scheduler performs later observations with bounded
backoff. A wait timeout requires human action rather than becoming a code
failure. A wait's timeout is its task's own `total_time_cap_minutes`
(see `src/kraft/caps.py`); its `wait:` block holds only the polling bounds.

Time caps sit on any scope: the work item (instance, repository, chain or the
item's own override), a node, a step or a task. Each one caps that scope's own
time, and a child's cap cannot exceed its parent's.
`time_cap_minutes` counts running time only; `total_time_cap_minutes` counts
the wall clock, waits, gates and rate limits included, less a manual pause. A
gate's `timeout` sits under the total caps around it. Hitting any of them stops
for a human, naming the scope, and is never a code failure.

## Publication order

Draft merge requests permit CI and automated review before the final gate.
After final-gate approval, Kraft marks draft merge requests ready, waits for
external approval, and merges.

For workspace members, changed child merge requests land before a root pointer
update. A pointer-only root update is ignored by default; a requested bump is
pushed directly when permitted and otherwise becomes a root merge request.

When both root source and child repositories change, Kraft may create a draft
root merge request for CI. It must not mark that root merge request ready until
the child merge requests have landed and its pointers name their final
revisions.

## Operator controls and run forks

Pause is work-item-wide. Resume preserves completed work and resumes an agent
session when its provider supports it. A single steer applies to all paused
agent tasks unless the operator targets tasks individually.

Retrying creates a new immutable run fork. A task retry reruns that task and
later work; a step retry reruns the step and later work; a node retry reruns
the node and later work. Invalidated downstream gates reopen. A retry may carry
policy-bounded runtime changes but cannot change chain structure.

Skip is precise to a task, step, or node unless that component disallows it.
Manual completion and cancellation stop active work, require a reason, and
record an audit event. Manual escalation resumes its prior escalation session
by default; a new session is required to change that escalation's harness or
runtime options.

## Validation surface

`GET /templates/lint` validates the installed library and chains. `GET
/templates/chains/{id}/resolved` returns a chain after component resolution, before
work-item materialization. `POST /templates/resolve` accepts either an unsaved
candidate against the installed library or a complete unsaved library in
isolation. The CLI exposes the corresponding lint and resolved-template views.
