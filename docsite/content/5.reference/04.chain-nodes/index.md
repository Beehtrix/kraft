---
title: Chain file keys
navigation:
  title: Overview
description: Every key a chain file accepts, from the chain down to each kind of task, plus extends, icons and canonical paths, with links to the pages on the features the keys switch on.
---

The keys a chain file under `config/chains/` accepts: the chain's own, then each
kind of node, step and task. For what a chain, node, task and gate are, see
[Vocabulary](/concepts/vocabulary). For the reusable components a chain extends,
see [Library and chains](/reference/configuration/library-and-chains).

## Example

A chain of three nodes: an agent implements, a command runs under a [fix loop](/concepts/vocabulary#fix-loop)
with a [judge](/concepts/vocabulary#judge), and a gate waits for approval. `implementation` and `strict_judge`
are components of the shipped library, which `extends` pulls in.

```yaml [config/chains/example.yaml]
id: example
description: Implement, check with a fix loop, then ask for approval.
nodes:
  - id: implementation
    extends: implementation          # a library node, tasks and all

  - id: checks
    kind: exec
    skippable: false
    policy:
      time_cap_minutes: 30
    steps:
      - id: lint
        tasks:
          - id: lint
            kind: subprocess
            command: sh -c 'npm run lint && npx tsc --noEmit'
    fix_loop:
      tasks:
        - id: repair
          kind: agent
          harness: claude
          profile: strong
          prompt: Fix what the checks reported.
      judge:
        id: judge
        extends: kraft-default:strict_judge
      max_attempts: 3

  - id: review
    kind: gate
    message: Review the change.
    reject_to: implementation
```

Kraft refuses a key that these tables don't list when it loads the chain, and
`kraft admin templates lint` reports it. **Required** says whether the chain
must set the key, itself or through `extends`. **Default** is the value Kraft
uses when the key is absent, or `unset` when an absent key does nothing.

## Chain keys

| Key | Type | Required | Default | Meaning |
|---|---|---|---|---|
| `id` | string | no | The file name | The chain's name. |
| `description` | string | no | unset | One line saying what the chain is for, shown in the chain list. Listed even for a chain that doesn't resolve. |
| `nodes` | list of nodes | yes, unless `extends` is given | — | The ordered list of nodes. At least one. A chain with `extends` holds none. |
| `policy` | [mapping](/reference/configuration/policy#policy-fields) | no | unset | The chain's layer of the [policy](/reference/configuration/policy). In a chain with `extends`, it may only tighten the parent's. |
| `extends` | string | no | unset | The chain this one builds on: one of yours, or an add-on's `ns:id`. See [Extending a chain](/reference/configuration/library-and-chains#extending-a-chain). _Added in 2.2_ |
| `remove` | list of node IDs | no | unset | With `extends`: the parent's nodes to drop, by ID. The final gate can't be one. _Added in 2.2_ |
| `add` | list of `{after, node}` | no | unset | With `extends`: each entry an `after`, a parent node's ID, and a `node`, a complete node to put directly after it. _Added in 2.2_ |
| `overrides` | mapping of canonical path to keys | no | unset | With `extends`: canonical path to the keys to merge onto that component, such as `implementation.main.implement: { profile: deep }`. _Added in 2.2_ |
| `runner` | string | no | unset | Where it runs: a machine or a [group](/concepts/how-workers-and-machines-behave#groups) from [`workers.yaml`](/reference/configuration/workers), `any`, or `local`. See [Placing a step on a machine](/reference/configuration/library-and-chains#placing-a-step-on-a-machine). _Added in 2.4_ |

## Node keys

Every node takes these keys, then the keys of its kind.

| Key | Type | Required | Default | Meaning |
|---|---|---|---|---|
| `id` | string | yes | — | The node's name (`[a-z][a-z0-9_-]*`), unique in the chain. |
| `kind` | `exec` or `gate` | yes, unless `extends` supplies it | — | `exec` runs work: one or more steps, each a group of tasks. `gate` waits for you. |
| `extends` | string | no | unset | The [library](#the-library-and-extends) node this one builds on. |
| `policy` | [mapping](/reference/configuration/policy#policy-fields) | no | unset | This node's layer of the [policy](/reference/configuration/policy). Safety settings only tighten. Operational values stay within the `maxima` in `policy.yaml`. |
| `skippable` | boolean | no | `true` | `false` refuses `kraft item skip`, a chain revision's skip, and `kraft item create --skip-nodes` naming the node. |

### Exec node keys

An exec node declares `tasks` or `steps`, never both.

| Key | Type | Required | Default | Meaning |
|---|---|---|---|---|
| `tasks` | list of tasks | one of `tasks` and `steps`, unless `extends` supplies it | — | Shorthand for one step named `main`. Its tasks are dispatched together, and the node is measured once all have settled. |
| `steps` | list of steps | one of `tasks` and `steps`, unless `extends` supplies it | — | Steps that run in order. A later step isn't dispatched if an earlier one fails, and it sees what the earlier one left behind. |
| `on_failure` | mapping: `tasks` or `steps`, and `read_only` | no | unset | A recovery pass that runs once after the node failed, before it is measured again. The nearest `on_failure` to the failure wins, on the node, a step or a task. `read_only: true` makes the whole plan read-only; see [read_only](/reference/chain-nodes/read-only). |
| `fix_loop` | [mapping](/reference/chain-nodes/fix-loop): `tasks` or `steps`, `judge`, `max_attempts` | no | unset | Repair tasks or steps, an optional `judge` task, and an optional `max_attempts`. It re-runs until the node passes. See [Fix loop and judge](/reference/chain-nodes/fix-loop). |
| `escalation` | agent task | no | unset | An agent task dispatched when the node is [stuck](/concepts/vocabulary#stuck) after recovery and the fix loop, before you are asked. On a node with `on_merge_rejected`, see [on_merge_rejected](#on_merge_rejected). |
| `on_base_changed` | [mapping](#on_base_changed) | no | unset | What to re-run when a rebase moves the base. See [on_base_changed](#on_base_changed). |
| `on_merge_rejected` | [mapping](#on_merge_rejected) | no | unset | What to repair and re-run when a merge train or merge queue drops the merge request. Only on a node with an `mr.merge` task. See [on_merge_rejected](#on_merge_rejected). _Added in 2.3_ |
| `read_only` | boolean | no | `false` | `true` makes Kraft verify that the node's steps leave the [worktree](/concepts/vocabulary#worktree) as they found it. Refused on a node with a `fix_loop`. See [read_only](/reference/chain-nodes/read-only). |
| `icon` | string | no | unset | The [icon](#icons) the board draws for the node. |
| `runner` | string | no | unset | Where it runs, as in the chain's `runner`. _Added in 2.4_ |

The steps of a fix loop or a recovery plan may not set `runner`: they, and a fix loop's judge, run where the node runs.

A recovery that concludes no repair can help reports `failed` with a
`suggested_action`. See [suggested_action](/reference/chain-nodes/result-file#suggested_action).

### Gate node keys

| Key | Type | Required | Default | Meaning |
|---|---|---|---|---|
| `message` | string | no | unset | The text shown to a person deciding the gate. |
| `artifact` | string | no | unset | The document the gate is decided on: a kind an earlier node `produces`. |
| `artifact_required` | boolean | no | `false` | `true` refuses approval while the `artifact` document is missing, with a `422` that says to retry the node that owes it. Needs an `artifact`. |
| `reject_to` | string | no | unset | The exec node a rejection re-enters, with the reviewer's note. It must be before the gate. Without it, a rejection re-enters the nearest exec node before the gate, or re-opens the gate when there is none. |
| `timeout` | duration | no | unset | How long the gate waits for a decision, such as `90m`. It may not exceed the `total_time_cap_minutes` around it. |
| `auto_review` | agent task | no | unset | An agent task that may report a verdict first. It takes no `fallback`, and may `extends` a library task. See [Add a security review or a gate reviewer](/guides/customize/add-review-agents). |
| `auto_review_mode` | `decides` or `checks_first` | no | `decides` | What the `auto_review` verdict may do: `decides` (approve, reject or fix) or `checks_first` (reject, or hand the gate to you; never approve). Does nothing on a gate with no `auto_review`. See [What the reviewer can decide](/guides/customize/add-review-agents#what-the-reviewer-can-decide). _Added in 2.5_ |
| `runner` | string | no | unset | Where the gate's automated review runs, as in the chain's `runner`. _Added in 2.4_ |
| `chain_finalized` | boolean | no | `false` | `true` marks the final review. A `chain_finalized` gate always requires its document, whether or not it sets `artifact_required`. Its approval decides what a later `mr.merge` may merge: see [What the final review approves](/reference/chain-nodes/final-review-approval). |

A gate takes no `icon`.

## on_base_changed

`on_base_changed` goes on an exec node whose work can move the worktree's base
branch. The shipped `default` chain sets it on `merge_request_feedback`:

```yaml [config/chains/default.yaml]
- id: merge_request_feedback
  extends: post_draft_feedback
  on_base_changed:
    restart_from: verification
```

When a rebase moves the base, Kraft re-runs the exec nodes from `restart_from`
through this node: the [span](/concepts/vocabulary#span). A gate in that range
keeps its approval after a clean rebase. It reopens, and needs approving again,
after a rebase that needed a conflict resolved. A `chain_finalized` gate in the
range reopens after a clean rebase too, since a fix loop in the span can commit
before the walk passes it again.

| Key | Type | Required | Default | Meaning |
|---|---|---|---|---|
| `restart_from` | string | yes | — | Names this node or an earlier exec node, never a gate. On a node with an `mr.merge` task after a `chain_finalized` gate, it must name a node before that gate. |
| `on_conflict` | mapping: `tasks` or `steps`, and `read_only` | no | unset | Names the task or steps that resolve a conflicting rebase. The library's `resolve_rebase_conflict` is one: [see below](#resolve-a-rebase-conflict-with-an-agent). With none, a retry can still start it: [When a retry hits a conflict](#when-a-retry-hits-a-conflict). |

If a retry or resume starts at a node that has its own `mr_rebase` task and an
`on_base_changed`, that task does the rebase, and a changed base still re-runs
the span.

### Resolve a rebase conflict with an agent

_Added in 2.6_

The shipped library has the task `resolve_rebase_conflict`, and no shipped chain names it. Name it, as `kraft-default:resolve_rebase_conflict`, under `on_conflict` and a base that moves and conflicts while the item waits on CI goes to an agent first. It re-runs the rebase on the item's branch and resolves the conflict. Kraft then restarts the span, so verification runs again on the new base, and a gate in the span that was approved reopens.

```yaml [config/chains/my-chain.yaml]
id: my-chain
extends: default
overrides:
  merge_request_feedback:
    on_base_changed:
      on_conflict:
        tasks:
          - id: resolve
            extends: kraft-default:resolve_rebase_conflict
```

If the agent reports `failed`, or aborts the rebase, the item stops with a `conflict` stop and git's rebase output in its reason. It stops the same way when the agent reports success with the rebase still under way, with the worktree off the item's branch, or without a commit the item's branch had before the agent ran, and the reason names the commits it lost.

A lost commit includes one the agent squashed, or dropped because the base already made it redundant: retry the item if that's what you want. A `needs_context` answer stops it with the agent's question.

### When a retry hits a conflict

_Added in next_

A retry first rebases the item onto its base branch. Once the draft merge request is open, it does so only when a rebase conflict stopped the item and the conflict could go to `resolve_rebase_conflict` as below, and the next push rewrites the merge request's branch. If that rebase is clean, the node's `on_base_changed` span still runs again.

On a workspace item, the retry of a conflict stop that rebases the pushed
branch does each changed member repository first, onto the member's own base
branch, and points the root at it, as before the draft opens. A member's
conflict goes to the agent as a member's: see
[Builtin task keys](#builtin-task-keys).

Once the agent resolves the member, the retry's rebase goes on to the members
after it and the root, and a conflict there goes to the same agent. A member
that conflicts a second time stops the item for you, and so does any other
failure of that rebase, as `infra`. Any other retry, and a resume, leaves every
member as it is.

When that rebase conflicts and the node the retry starts at has no `on_conflict` of its own, Kraft hands the conflict to `resolve_rebase_conflict`: your library's, else `kraft-default`'s. A retry is you choosing to go on, so the conflict doesn't stop for you first.

The same goes for a conflict that node's own tasks hit as the retry runs it: `draft_merge_request` rebasing a pushed branch after a gate rejection, or a CI wait rebasing it.

If the agent resolves it, that node runs again on the new base, and the gates after it ask again as the walk reaches them. If the agent can't resolve it, the item stops with a `conflict` stop. A steer you gave the retry goes to the node, not to the agent that resolves the conflict, and it waits for your next retry if the item stops.

A gate runs no task, so a retry at a gate hands the conflict to the node before
it instead. That node runs again on the new base. A gate between the two that
you approved asks again, and so does the gate you retried. Your steer is for
that gate and the work after it, so the node before it doesn't get it; Kraft
reports it undelivered when the gate asks again.

A gate before that node keeps its approval over what the agent changed, which is why the final review's document opens with a section from Kraft that names the node and the files both the base and your branch changed: look at those first. If Kraft can't write that section, for example because the review has no document or its document is in the worktree, the item's concerns name the node instead.

The same goes for a retry through `retry_work_item` or `kraft item retry`. A node's own `on_conflict` still wins. These still stop for you:

- a resume, and a conflict nobody retried;
- a conflict in a node after the one the retry started at;
- a retry an escalation agent asks for, which runs with no one watching when auto-escalation started it; the agent can resolve the rebase itself;
- a retry at a node after a `chain_finalized` gate, whose approval would let the agent's resolution reach the merge unseen;
- a retry at a node after any gate when no `chain_finalized` gate comes after it: the approval before it would stand over the agent's resolution, and no final review would show it to you;
- a retry at a group of slices, or at a gate whose closest earlier node is a group of slices: resolving there would run every slice again;
- a retry at a gate with no execution node before it;
- a retry at a gate with a `chain_finalized` gate between it and the node before it;
- a library with no `resolve_rebase_conflict`.

The shipped chains don't change, and none of them names `on_conflict`.

## on_merge_rejected

_Added in 2.3_

`on_merge_rejected` goes on the exec node with an `mr.merge` task in its own steps. When the forge's merge train or merge queue drops the merge request, Kraft repairs the branch and re-runs the exec nodes from `restart_from` through this node. What a drop is, the causes, the restart, the cap and the escalation are on [Merge queue and train drops](/reference/chain-nodes/merge-queue-drops); the shipped `default` chain's setting is there too.

| Key | Type | Required | Default | Meaning |
|---|---|---|---|---|
| `restart_from` | string | yes | — | Names an exec node strictly before this one, never a gate or this node itself. When a `chain_finalized` gate comes before this node, it must name a node before that gate, so every rewind passes it. |
| `repair` | mapping: `tasks` or `steps`, and `read_only` | yes | — | The tasks or steps that fix the branch, written like an `on_failure` plan. The shipped `repair_merge_queue_failure` runs the `kraft:merge-queue-repair` skill on the `strong` [agent profile](/reference/harnesses/agent-profiles). |

Kraft refuses at load:

- A `fix_loop` on the same node.
- An `on_failure` on the node, or on one of its steps or tasks, that isn't [read_only](/reference/chain-nodes/read-only), including one a library component brings in. A `tasks` plan marks the plan itself; a `steps` plan marks the plan or every step.
- An `on_base_changed` on this node, or on any node with an `mr.merge` task after the `chain_finalized` gate, that doesn't restart before that gate.

## Step keys

| Key | Type | Required | Default | Meaning |
|---|---|---|---|---|
| `id` | string | yes | — | The step's name, unique in the node. |
| `extends` | string | no | unset | The library step this one builds on. Its tasks come from the library step unless this step sets `tasks`, which replace them. |
| `tasks` | list of tasks | yes, unless `extends` supplies it | — | The step's tasks, dispatched together. At least one. |
| `on_failure` | mapping: `tasks` or `steps`, and `read_only` | no | unset | A recovery pass for this step alone. |
| `policy` | [mapping](/reference/configuration/policy#policy-fields) | no | unset | This step's policy layer. |
| `skippable` | boolean | no | `true` | `false` refuses a skip of this step. |
| `read_only` | boolean | no | `false` | `true` verifies the step's tasks leave the worktree as they found it. See [read_only](/reference/chain-nodes/read-only). |
| `icon` | string | no | unset | The [icon](#icons) the board draws for the step. |
| `runner` | string | no | unset | Where it runs, as in the chain's `runner`. _Added in 2.4_ |

### One-task steps

_Added in next_

A step that holds one task with only `id` and `extends` fits on one line, in YAML's inline list. The shipped chains write it this way, and so does a Templates save. Keys beside `tasks` are the step's; keys in the braces are the task's:

```yaml
- id: review_feedback
  read_only: true
  tasks: [{id: triage, extends: triage_review_feedback}]
```

Both IDs stay, so the task's path is still `<node>.review_feedback.triage`. A task with any other key is written in block form.

## Task keys

Every task takes these keys, then the keys of its kind. A task takes no
`read_only`: set it on the step or node instead.

| Key | Type | Required | Default | Meaning |
|---|---|---|---|---|
| `id` | string | yes | — | The task's name (`[a-z][a-z0-9_-]*`), unique in the step. A library entry is named by its key instead. |
| `kind` | `agent`, `subprocess`, `builtin` or `forge` | yes, unless `extends` supplies it | — | `agent` runs a coding agent, `subprocess` a command, `builtin` is work Kraft does itself, and `forge` acts on GitHub or GitLab. |
| `extends` | string | no | unset | The library task this one builds on. |
| `scope` | `once` or `each_repository` | no | `once` | `each_repository` runs the task once per selected repository of a workspace item. `once` runs it once. |
| `steering` | list of steering profile names | no | `[]` | Names of [steering profiles](/concepts/vocabulary#steering-profile) from the library's `steering` section. Only an agent task reads it. |
| `on_failure` | mapping: `tasks` or `steps`, and `read_only` | no | unset | A recovery pass for this task alone. Allowed only on a task in one of an exec node's own steps. |
| `policy` | [mapping](/reference/configuration/policy#policy-fields) | no | unset | This task's own policy layer. See [What a task's policy does](#what-a-tasks-policy-does). |
| `skippable` | boolean | no | `true` | `false` refuses a skip of this task. |
| `icon` | string | no | unset | The [icon](#icons) the board draws for the task. Refused on a fix loop's `judge`, whose icon is fixed. |
| `outputs` | mapping: `files`, `variables` | no | unset | Only an agent or subprocess task in an exec node's own steps. `files` and `variables` name what the task leaves for later tasks. See [Step outputs](/reference/chain-nodes/step-outputs). _Added in 2.6_ |
| `reads` | list of `step.task` or `node.step.task` | no | `[]` | Only an agent, subprocess or `ci.pipeline` task. The earlier tasks whose outputs this one is given, each `step.task` or `node.step.task`. See [Step outputs](/reference/chain-nodes/step-outputs). _Added in 2.6_ |

### What a task's policy does

- On a subprocess, builtin or [forge](/concepts/vocabulary#forge) task, the layer's own effect is
  `time_cap_minutes`, `total_time_cap_minutes` and `sandbox`.
- Its other caps ([harness](/concepts/vocabulary#harness), budget, tools and grants) apply to the agent that runs
  this task's `on_failure` recovery.

### Agent task keys

`kind: agent` runs a headless coding agent in the item's worktree.

| Key | Type | Required | Default | Meaning |
|---|---|---|---|---|
| `harness` | string | yes | — | The [harness profile](/concepts/vocabulary#harness-profile) to run on, an ID from `harnesses.yaml`. A missing or disabled harness profile stops the task and waits for you unless the task declares `fallback`. |
| `prompt` | string | yes | — | What the task is asked to do. Kraft's output contract comes before the skill and steering. |
| `skill` | string | no | unset | One skill to launch the agent with (`kraft:code-review`, an [add-on](/reference/configuration/addons#names)'s `release:release-notes`, or another tool's `plugin:skill`). The shipped `spec_author` sets `kraft:spec`, for example. A skill that can't load stops the task and waits for you. |
| `produces` | string | no | unset | The document kind the task writes (the shipped library uses `spec`, `plan`, `chain_revision`, `mr_meta`, `work_brief` and `review_brief`), to `run/items/<id>/docs/<kind>.md`. A re-run first keeps the current one as `history/<kind>.<n>.md`. |
| `profile` | string | no | unset | An [agent profile](/reference/harnesses/agent-profiles) from `harnesses.yaml` (`strong`) that sets the model tier. Not allowed with `model` or `effort`. |
| `model`, `effort` | string | no | unset | This task's runtime options, checked against what the [provider](/concepts/vocabulary#provider) of the task's harness profile accepts. Not allowed with `profile`. |
| `fallback` | [list of fallback entries](/reference/harnesses/fallback-and-escalation) | no | unset | Where the launch goes when it is rate-limited or its harness is unavailable. `[]` means none. See [Fallback](/reference/harnesses/fallback-and-escalation). |
| `inputs` | list of input names | no | `[]` | What Kraft hands the task: `review_package`, `carried_findings`, `previous_review`, `bot_feedback` (what the review bots said once they settled; with nothing said the task is skipped), `triage_verdict` (where that triage wrote its verdict), or `pr_rules` ([the repo's pull-request rules](/reference/configuration/repos#pull-request-rules)). _Added in 2.4_ |

### Subprocess task keys

`kind: subprocess` runs one command in the item's worktree.

| Key | Type | Required | Default | Meaning |
|---|---|---|---|---|
| `command` | string | yes | — | The command to run in the worktree. It is split into arguments like a shell would, but runs with no shell, so `&&` and pipes need `sh -c '...'`. Exit 0 is `done`. See [Subprocess tasks](/reference/chain-nodes/subprocess-tasks). |

### Builtin task keys

`kind: builtin` is work Kraft does itself.

| Key | Type | Required | Default | Meaning |
|---|---|---|---|---|
| `ref` | `kraft.verify_changed_test_scopes` or `kraft.mr_rebase` | yes | — | `kraft.verify_changed_test_scopes` runs the repo's own test scopes. `kraft.mr_rebase` rebases the worktree onto the item's [base branch](/concepts/vocabulary#base-branch). |
| `execution` | `sequential` or `parallel` | no | `sequential` | For `kraft.verify_changed_test_scopes`: `sequential` runs the changed test scopes one after another, `parallel` starts all of them at once. |
| `suite` | `targeted` or `full` | no | `targeted` | Only on `kraft.verify_changed_test_scopes`: `targeted` runs each scope's [`targeted_command`](/reference/configuration/repos#targeted_command) where it has one, and `full` always runs its `command`. _Added in 2.4_ |

`kraft.mr_rebase` leaves a branch that is already pushed as it is, unless any
gate rejection was recorded since its node last completed, whichever node the
rejection sent the work back to. A final review rejected to `implementation` or
`draft_merge_request` is one. Then it rebases the pushed branch onto the base
branch too, so the gate and CI see the work on top of what landed meanwhile.

A workspace item's changed member repositories are rebased the same way, each
onto its own base branch, and the root is pointed at them.

When a member's rebase conflicts, here, when an `mr.ci` or `mr.merge` task
rebases the member's branch onto its base, or when a retry rebases a pushed
member after a conflict stop, the node's `on_conflict`, or the resolver a retry
lends, takes it as it would the root's, at a gate the node before it.

The agent is told the member's folder, the branch there and the member's own
base, and Kraft believes it only when the member then holds a finished rebase
onto that base, on the item's branch, with every commit the item had there.

Kraft then commits the root pointing at the member's rebased head and restarts
the node or its span, which pushes the member's rebased branch again. Otherwise
the item stops naming the member, its files and its base. In a node with a fix
loop and no `on_conflict`, a member's conflict at `mr.ci` or `mr.merge` stops
naming the member's files from the item's folder, as `repos/pkg/calc.py`, and
the member's base.

A commit a person pushed to the branch is never overwritten: the push refuses,
and the item stops for you to pull it in.

### Forge task keys

`kind: forge` is an action on GitHub or GitLab, resolved from the `forge` in the
repo's `repos.yaml` entry: a merge-request step, or `ci.pipeline`, a wait for one
CI pipeline by ID.

| Key | Type | Required | Default | Meaning |
|---|---|---|---|---|
| `target` | string | yes | — | `mr.open_draft`, `mr.sync`, `mr.ci`, `mr.automated_review`, `mr.mark_ready`, `mr.external_approval`, `mr.merge` or `mr.post_merge_ci`. `ci.pipeline` waits for one pipeline by ID. _Added in 2.6_ |
| `wait` | mapping: `polling` | no | unset | For a target that waits: `polling`, with an `initial_interval` and a `max_interval`. Set the timeout with the task's `policy`. |
| `config` | mapping | no | unset | This target's own keys, below. A target not listed takes none. _Added in next_ |
| `reviewers` | list | no | unset | Retired: use `config.reviewers`. Read with a log warning until the next major release; Kraft writes the `config:` form when it saves the file. |
| `pipeline` | string | no | unset | Retired: use `config.pipeline`. Read with a log warning until the next major release; Kraft writes the `config:` form when it saves the file. |
| `wait.grace_period` | duration | no | unset | Retired: use `config.grace_period`. Read with a log warning until the next major release; Kraft writes the `config:` form when it saves the file. |

#### `config`

_Added in next_

A forge task's `config` holds the keys of its `target`. `mr.automated_review` and `ci.pipeline` take the keys below; any other target takes none. A key the target doesn't take is refused, unless it is `null` or `false`, which is dropped.

`mr.automated_review`:

| Key | Type | Required | Default | Meaning |
|---|---|---|---|---|
| `reviewers` | list of `{bot: LOGIN, replies, resolve_fixed}` or `{check: NAME}` | no | unset | The reviewers it waits for. The item's `reviewers` override and the repo's `automated_review` come first. `[]` names none. A bot's `replies` and `resolve_fixed` switches are _Added in next_ |
| `watch_ci` | boolean | no | `false` | The wait also watches the merge request's CI. See [`watch_ci`](#watch_ci). _Added in next_ |
| `grace_period` | duration | no | `60s` | How long a review bot must stay quiet after its last activity on the head to count as finished. |

`ci.pipeline`:

| Key | Type | Required | Default | Meaning |
|---|---|---|---|---|
| `pipeline` | string | yes | — | The pipeline's ID as digits, or `$NAME` (or `${NAME}`) for a variable a task in `reads` left. See [Waiting for a pipeline by ID](/reference/chain-nodes/wait-for-a-pipeline). |

`extends` merges `config` key by key, as it does `policy`; `reviewers` is a list and replaces the inherited one whole. To clear an inherited value, set `<key>: null` under `config` in the child, or `config: null` for all of them. A child that changes `target` must clear the parent's keys this way, since the new target refuses them.

The flat keys of earlier releases (`reviewers`, `pipeline` and `wait.grace_period` beside `target`) still load, read as `config.<key>`, with a log warning naming the file and the key. The VS Code schema marks them deprecated.

The first time Kraft saves a file that still has one, from the Templates screens, it writes the `config:` form and keeps the file as it was on disk as `<file>.pre-config`, which it never overwrites. A file that uses YAML anchors is saved as written, with a warning. Add-on and repository libraries are never rewritten.

An add-on or repository library that writes `config:` needs this release or later: an earlier Kraft refuses the key. An add-on says so in its `addon.json`, with this release as its [`requires.kraft`](/reference/configuration/addons#which-kraft-an-add-on-runs-on). A repository library has no such check, so every Kraft that reads it needs this release.

#### `watch_ci`

_Added in next_

`config.watch_ci` works only with an `mr.ci` task in a later step of the same node. At every check the wait also pushes the branch and reads the merge request's pipeline, and ends on a red pipeline or a merge conflict. See [How review and CI waits settle](/concepts/how-review-and-ci-waits-settle).

`mr.post_merge_ci` watches the CI of the commit the item merged, however many merges land on the base branch after it. A run cancelled for a newer push moves the watch onto the base's tip, which holds that merge, and records `post_merge_ci_moved`.

```yaml
wait: {polling: {initial_interval: 30s, max_interval: 5m}}
policy: {total_time_cap_minutes: 90}
```

A review wait that names its bots and waits for them to settle:

```yaml
- id: await_review
  kind: forge
  target: mr.automated_review
  config:
    reviewers: [{bot: coderabbitai, replies: true}, {check: security-scan}]
    grace_period: 90s
```

The shipped chain follows it with a triage step. See [How review and CI waits settle](/concepts/how-review-and-ci-waits-settle).

## Icons

An `icon` is the kebab-case name of a [Lucide](https://lucide.dev/icons) icon,
such as `file-text` or `circle-check`. It is optional on an exec node, a step
and a task, library components included. A name that isn't kebab-case is a
schema error.

A kebab-case name that Kraft's Lucide version doesn't have still loads, and
the chain runs. `kraft admin templates lint` and a draft's problems report it
as `unknown icon`, at the component that sets it, and a save in Templates › Chains
or Library refuses it like any other issue. The board draws the kind's default
icon in its place.

## The library and extends

`config/library.yaml` holds reusable `tasks`, `steps`, `nodes`, and named
`steering` profiles (the named guidance a task or a repository selects). A chain component takes one with `extends: <name>`.

- A component extends one parent of its own kind. A node extends a node, never a
  task.
- Maps merge recursively. Lists replace.
- A reference that resolves to nothing is an error naming the file it came from.
  `kraft admin templates lint` reports every one.
- `kraft admin templates show ID --resolved` prints a chain with every library
  component expanded.

[Library and chains](/reference/configuration/library-and-chains) lists the
library's sections and has examples of each.

## Group node

_Added in 2.6_

A `group` node holds the execution nodes that a plan's slices share, its body. Only chain
revision makes one. A chain file that declares a group is refused, and so is an extending
chain's `add`. You see one in an item's revised chain and in the chain editor, which never
creates one.

| Key | Type | Meaning |
|---|---|---|
| `nodes` | list of exec nodes | The body, run by each child item in its own worktree. It holds no gate, no forge task, no `on_merge_rejected` and no `on_base_changed`. |
| `unforked` | list of node IDs | The body nodes the item runs itself when it doesn't split, and when a rejection comes back to the group. Every body node when empty. |
| `on_conflict` | recovery plan | What the join hands a conflict to before it asks you, at `<group>.on_conflict`. Chain revision sets it to the library task `resolve_join_conflict`, your own or else `kraft-default`'s; without one, a conflict stops for you. |

A rejection or restart may name a group as its target. It may not name a node inside one. A
`reads` entry may not cross a group's boundary in either direction.

## Canonical paths

Every task, step and node has a canonical path, for example
`spec.main.author`, `verification.review.code_review`, or
`merge_request_feedback.fix_loop.judge`. Events, sessions,
`kraft item retry --path`, and `kraft item skip --path` address work by it. A node in a
[group](#group-node) has the group's ID first: `slices.verification.review.code_review`.

## In this section

- [The shipped chains](/reference/chain-nodes/shipped-chains): the nodes of the default and quick-task chains in order, with the gates marked.
- [Subprocess tasks](/reference/chain-nodes/subprocess-tasks): what Kraft passes a command, and how its exit code becomes a status.
- [Fix loop and judge](/reference/chain-nodes/fix-loop): when a fix loop opens, what each cycle does, and what the judge's verdicts mean.
- [Result file](/reference/chain-nodes/result-file): the JSON a task writes at `$KRAFT_RESULT_PATH`, field by field.
- [Merge queue and train drops](/reference/chain-nodes/merge-queue-drops): how Kraft detects a drop, what each cause does, and when the item stops.
- [What the final review approves](/reference/chain-nodes/final-review-approval): the head an approval pins and what `mr.merge` may merge.
- [Waiting for a pipeline by ID](/reference/chain-nodes/wait-for-a-pipeline): how a `ci.pipeline` task waits for one pipeline, and what each state does.
- [read_only](/reference/chain-nodes/read-only): how Kraft verifies that a step or node leaves the checkout unchanged.
- [Step outputs](/reference/chain-nodes/step-outputs): how a task leaves files and variables for a later task.
