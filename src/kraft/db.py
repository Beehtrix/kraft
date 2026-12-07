from __future__ import annotations

import asyncio
import logging
import sqlite3
import time
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

from kraft.vocab import (
    STOPPED,
    DiffSide,
    ReplyClaim,
    ReviewOutcome,
    SessionStatus,
    ThreadLabel,
    ThreadState,
    WorkItemStatus,
)
from kraft.vocab.sql import in_list

logger = logging.getLogger(__name__)

T = TypeVar("T")

_STOP = object()

SCHEMA_VERSION = 64

_SCHEMA_TEMPLATE = """
CREATE TABLE work_items (
  id               TEXT PRIMARY KEY,
  bead_id          TEXT,
  title            TEXT NOT NULL,
  -- the brief this work item's agents are given, ahead of any attachment note
  description      TEXT,
  repo             TEXT NOT NULL,
  -- the template chosen at intake, or NULL when none was chosen explicitly
  -- (Kraft-cd47) -- resolved to the `default` template only at the point one
  -- is looked up, so NULL stays distinguishable from an item that named
  -- `chain_template: "default"` outright.
  chain_template   TEXT,
  chain_definition TEXT NOT NULL,
  current_node_id  TEXT,
  status           TEXT NOT NULL CHECK (status IN
                     (__WORK_ITEM_STATUSES__)),
  -- steer text a human left while paused, consumed by the next agent launch
  pending_steer_context TEXT,
  -- cross-repo (06): submodule paths chosen at intake, and what happens to the
  -- root repo's pointer once they merge
  submodules       TEXT,
  root_merge_policy TEXT,
  -- documents attached at intake (Kraft-dgh): [{"kind": "spec"|"plan", "path": ...}]
  attachments      TEXT,
  -- the commit a work item's diff is measured against (Kraft-8mu.2)
  base_ref         TEXT,
  -- the bd workspace this item's bead lives in, when it is not the instance-wide
  -- KRAFT_BD_CWD: an auto-intaken bead is adopted from its own repo's .beads
  -- and can only be closed there (Kraft-8mu.5.2). NULL means KRAFT_BD_CWD.
  -- Rows created since Kraft-ibwj always set it, to the resolved workspace --
  -- KRAFT_BD_CWD if set, else the item's repo. Only older rows are NULL.
  bead_cwd         TEXT,
  -- the git branch this item's worktree, merge request and merge all name.
  -- Computed once at intake (Kraft-nhps) so the three call sites cannot drift.
  -- NULL on items created before the column, which keep `kraft/<uuid>`.
  branch           TEXT,
  -- sub-bead ids this item's description names (Kraft-p8q1): JSON list, extracted
  -- from `description` at intake, e.g. ["Kraft-p8q1", "Kraft-ikze"]. Closed
  -- alongside `bead_id` on completion -- see `_close_beads`.
  implements_beads TEXT,
  -- set while status = 'rate_limited': when the agent's rate limit resets and
  -- `rate_limit_retry.poller` may relaunch the item. NULL otherwise.
  retry_at         TEXT,
  -- the `claude` CLI's own session id for this item's escalation thread
  -- (distinct from any worker_sessions.id) -- see `escalate.py`. NULL until
  -- the first escalation turn.
  escalation_session_id TEXT,
  -- whether this item's `auto_escalate` gates may be reviewed by an agent
  -- before a human sees them (Kraft-zr3s). Off unless a human asked for it.
  auto_gate        INTEGER NOT NULL DEFAULT 0,
  -- a work item's own model/effort override (Kraft-4k6l): JSON object with
  -- up to keys model, escalate_model, effort. NULL means "use the template's
  -- own binding". Read fresh at every dispatch, not snapshotted into
  -- chain_definition, so a paused item can be made cheaper or stronger
  -- before its next retry.
  agent_overrides TEXT,
  -- per-item spend cap (UI v2 · 04). `budget_set` distinguishes "never
  -- customized" (0, `budget_usd` ignored, policy default applies) from an
  -- explicit choice (1): `budget_usd` NULL then means "no cap", and a
  -- number means that cap. See `store.budget.effective_work_item_cap`,
  -- the only place that resolves these two columns.
  budget_set INTEGER NOT NULL DEFAULT 0,
  budget_usd REAL,
  -- per-node field overrides materialized on top of this item's own
  -- chain_definition (UI v2 · 04): JSON {node_id: {field: value}}. Applies
  -- only to fields this MR added support for (today: auto_escalate). NULL
  -- or {} means no overrides. `store.chain.effective_chain` folds this over
  -- chain_definition at read time -- nothing else reads chain_definition's
  -- node fields directly once this exists.
  node_overrides TEXT,
  -- the item's own policy override (`policy.WorkItemPolicy`, Kraft-ab1bh):
  -- JSON, item-wide fields plus `paths` keyed by canonical path. NULL means
  -- none. Layered onto the snapshot when the row is read
  -- (`store.materialized_chain_of`), never written into it.
  policy_override TEXT,
  -- who and when a completed/abandoned item was archived (UI v2 · 03).
  -- NULL means "not archived". Never set on any other status -- archiving
  -- does not change `status` -- "Ended as" keeps reading completed/
  -- abandoned. 'you' | 'auto', enforced in kraft.store, not by a CHECK:
  -- the two writers are archive_work_item's only two callers.
  archived_at      TEXT,
  archived_by      TEXT,
  -- GitLab pipeline pinned by the last CI read, stored as
  -- "<head_sha>:<pipeline_id>" (Kraft-ivh1). Empty until the first poll,
  -- cleared on retry_after_cap alongside the ci_infra counter.
  ci_pipeline_ref  TEXT,
  -- the step group `current_node_id` last began. 0 unless a wait or a retry
  -- resumed the node past its first group. Reset whenever the node changes.
  current_step     INTEGER NOT NULL DEFAULT 0,
  -- template schema V1's immutable work-item input (`MaterializedChain.to_json`).
  -- Beside `chain_definition`, not replacing it -- see _MIGRATIONS[32].
  materialized_chain TEXT,
  -- the materialization of the run fork this item is executing
  -- (`RunFork.materialized_chain`, copied here so every reader of the row
  -- gets it). NULL until the first retry: the intake snapshot is the run.
  run_chain        TEXT,
  -- the reason a `needs_human`/`waiting`/`rate_limited` row is stopped
  -- (`store.StopKind`, Kraft UI v2 · B1). NULL for a row stopped before this
  -- column existed. `work_items_stop_kind_clear` clears it the moment the
  -- row leaves that set, so it can never point at a stop that is over.
  stop_kind        TEXT,
  -- the start request a `queued` item holds for a free slot, JSON
  -- {verb, body, headers, from, stop_kind, at}. NULL unless queued
  -- (`store.queue_work_item`).
  queued_request   TEXT,
  -- the work items this one comes after, a JSON list of ids. Set at intake
  -- and only ever shortened (`store.drop_dependencies`). NULL means none.
  depends_on       TEXT,
  -- one_off_chain: a one-off chain's record (`store.one_off_of`), JSON, NULL otherwise
  one_off_chain    TEXT,
  -- one_off_approval: who approved its custom content, JSON, NULL until then
  one_off_approval TEXT,
  -- one_off_pending: 1 while custom content awaits approval, so `claim_for_run` skips it
  one_off_pending  INTEGER NOT NULL DEFAULT 0,
  -- {mount: {account, backend}} the item started with, NULL until pinned
  forge_pins       TEXT,
  -- slice groups (`kraft.store.slices`): a child work item names its parent, the
  -- fork generation and its slice key. docs_commit is the commit its replay starts
  -- after, pinned_head the commit its review saw when it completed
  parent_id        TEXT,
  slice_generation INTEGER,
  slice_key        INTEGER,
  docs_commit      TEXT,
  pinned_head      TEXT,
  -- a parent's group state (JSON, `store.slices.GroupState`), NULL otherwise
  group_state      TEXT,
  -- 1 while a child is paused by its parent's pause (resume wakes only these)
  paused_by_parent INTEGER NOT NULL DEFAULT 0,
  -- measurement: the open measurement of a node whose fix loop starts early, JSON
  -- {node_id, round, since} (`store.stored_measurement`), NULL when no measurement is open
  measurement      TEXT,
  -- takeover: a person has the item's agent session open (`kraft item takeover`),
  -- takeover: all NULL when none is. The CLI's pid and start time hold the lock,
  -- takeover: live while `proc_identity` still knows them. Then come the session
  -- takeover: id minted for it, the worker session it forked from (NULL: a fresh
  -- takeover: one), and the branch and tip it started on, for the exit warnings
  takeover_pid         INTEGER,
  takeover_pid_start   REAL,
  takeover_session_id  TEXT,
  takeover_resumed_from TEXT,
  takeover_branch      TEXT,
  takeover_tip         TEXT,
  takeover_started_at  TEXT,
  -- (v64) takeover: the session the person uses, when Kraft knows it: the minted id for a
  -- (v64) takeover: fork that names its session, the worker's own for one that continues in
  -- (v64) takeover: place, NULL while a fork has to be looked up at release. `takeover_session_id`
  -- (v64) takeover: stays the lock's token. in_place: 1 continues the worker's session, 0 forks,
  -- (v64) takeover: NULL a lock from before this column (released as v1 did). agent_starting: 1
  -- (v64) takeover: once the CLI is about to start the agent. agent_pid and its start time: the
  -- (v64) takeover: agent's own process, which keeps the lock while it runs.
  takeover_provider_id TEXT,
  takeover_in_place    INTEGER,
  takeover_agent_starting INTEGER,
  takeover_agent_pid   INTEGER,
  takeover_agent_pid_start REAL,
  created_at       TEXT NOT NULL,
  updated_at       TEXT NOT NULL
);

CREATE UNIQUE INDEX idx_work_items_slice
  ON work_items(parent_id, slice_generation, slice_key) WHERE parent_id IS NOT NULL;

CREATE TABLE events (
  seq          INTEGER PRIMARY KEY AUTOINCREMENT,
  work_item_id TEXT NOT NULL REFERENCES work_items(id),
  type         TEXT NOT NULL,
  payload      TEXT NOT NULL,
  -- the node this event is about, or NULL for an item-level event
  -- (`events.append`, Kraft UI v2 · B13). Defaulted from the payload's own
  -- `node_id`/`node` key, or passed explicitly by an emitter that knows its
  -- node but does not name it in the payload.
  node_id      TEXT, -- events.node_id (Kraft UI v2 · B13)
  created_at   TEXT NOT NULL
);

CREATE INDEX idx_events_work_item ON events(work_item_id, seq);
CREATE INDEX idx_events_type ON events(type);
CREATE INDEX idx_events_node ON events(work_item_id, node_id, seq);

CREATE TABLE worker_sessions (
  id             TEXT NOT NULL, -- unique only with work_item_id
  work_item_id   TEXT NOT NULL REFERENCES work_items(id),
  node_id        TEXT NOT NULL,
  hook_point     TEXT NOT NULL,
  pid            INTEGER,
  pid_start_time REAL,
  log_path       TEXT NOT NULL,
  result_path    TEXT NOT NULL,
  status         TEXT NOT NULL CHECK (status IN
                   (__SESSION_STATUSES__)),
  attempt        INTEGER NOT NULL DEFAULT 1,
  thread         INTEGER NOT NULL DEFAULT 1,
  session_summary_ref TEXT,
  created_at     TEXT NOT NULL,
  -- usage capture (handoff spec §8): stamped when the session starts and ends
  started_at     TEXT,
  round          INTEGER NOT NULL DEFAULT 0,
  model          TEXT,
  tokens_in      INTEGER,
  tokens_out     INTEGER,
  -- cache writes and reads, apart from tokens_in (Ruling 211), NULL: unknown split
  tokens_cache_write INTEGER,
  tokens_cache_read  INTEGER,
  cost_usd       REAL,
  wall_ms        INTEGER,
  exited_at      TEXT,
  -- the worktree HEAD at the moment this measuring task ran (Kraft-lu2) -- NULL
  -- for a builtin/agent task that stamps nothing, and for every historical row
  head_sha       TEXT,
  -- the exact command a subprocess session ran (Kraft-s7c04.35) -- NULL for
  -- every non-subprocess kind and for every row written before this column
  -- existed
  command        TEXT,
  -- the harnesses.yaml harness an agent session ran on (Kraft-9elw1), so a
  -- session re-adopted after a restart reads its log with its own reader.
  -- NULL for every non-agent session and every row older than this column:
  -- read as claude, the only harness those rows can have had
  harness        TEXT,
  -- 1 while `cost_usd` is `session_progress`'s guess (`usage.estimate_cost`)
  -- from live tokens, not the agent's own figure -- 0 once the exit envelope
  -- (or a paused session's) lands, whether or not it carries a cost. Default
  -- 0 so a historical row, which never carried an estimate, reads as exact.
  cost_estimated INTEGER NOT NULL DEFAULT 0,
  -- the sandbox backend a session ran in (`kraft.worker.backends`), so the
  -- session is cleaned up by the one it used whatever the config says now.
  -- NULL for an unsandboxed session and every row older than this column:
  -- read as "ask every backend", each a no-op for a session it never ran
  sandbox        TEXT,
  -- a sandboxed session's egress lists under `network:` as it launched with
  -- them, JSON {"phase", "allow", "deny"} (harness hosts included), so a
  -- reattach re-opens its channel with them, never with today's config.
  -- NULL: no `network`, and every row older than this column
  egress         TEXT,
  -- the repository a fanned-out run (`scope: each_repository`) was for: its id
  -- in the item's frozen target. NULL for a task that is not fanned out, a
  -- single-repository item's, and every row older than this column
  repository     TEXT,
  -- the machine a remote step ran on (`kraft.remote`), NULL for a local one and
  -- every row older than this column
  runner         TEXT,
  -- cli_session_id: the CLI's own id for the session a takeover left on this paused
  -- row, which the next resume continues (`takeover.release`). NULL: none
  cli_session_id TEXT,
  -- 1 for a session that ran on an ACP agent (`kind: acp`), as it was launched: the
  -- caps read it here, never off the harness file, which a reload may have changed
  acp            INTEGER NOT NULL DEFAULT 0,
  -- a session's id is unique only within its work item (`store.new_session_id`),
  -- and a row from before that keeps its 32-character id, unique on its own
  PRIMARY KEY (work_item_id, id)
);

CREATE INDEX idx_worker_sessions_status ON worker_sessions(status);
-- a flat `/worker-sessions/{sid}` route and an older row are looked up by id alone
CREATE INDEX idx_worker_sessions_id ON worker_sessions(id);

CREATE TABLE auth_sessions (
  id           TEXT PRIMARY KEY,
  label        TEXT,
  ip           TEXT,
  created_at   TEXT NOT NULL,
  last_seen_at TEXT NOT NULL,
  expires_at   TEXT NOT NULL
);

CREATE TABLE review_viewed (
  work_item_id TEXT NOT NULL REFERENCES work_items(id),
  file_path    TEXT NOT NULL,
  -- the commit compared to, or 'worktree' for the working tree
  to_sha       TEXT NOT NULL,
  -- the file's blob at `to_sha` (NULL: deleted there), a mark holds while it matches
  blob_id      TEXT,
  viewed_at    TEXT NOT NULL,
  PRIMARY KEY (work_item_id, file_path, to_sha)
);

CREATE TABLE retry_counters (
  work_item_id  TEXT NOT NULL REFERENCES work_items(id),
  key           TEXT NOT NULL,
  count         INTEGER NOT NULL DEFAULT 0,
  cap_attempts  INTEGER NOT NULL,
  cap_wall_s    INTEGER NOT NULL,
  started_at    TEXT NOT NULL,
  updated_at    TEXT NOT NULL,
  PRIMARY KEY (work_item_id, key)
);

CREATE TABLE work_item_repos (
  id             INTEGER PRIMARY KEY AUTOINCREMENT,
  work_item_id   TEXT NOT NULL REFERENCES work_items(id),
  -- absolute path: the worktree root for role='root', worktree/submodule_path
  -- for role='submodule'
  repo_path      TEXT NOT NULL,
  role           TEXT NOT NULL CHECK (role IN ('root', 'submodule')),
  -- repo-relative path under the worktree, NULL for role='root'
  submodule_path TEXT,
  -- deepest submodule = 1, root = max (design 3a: a submodule must merge
  -- before the parent whose pointer names it)
  merge_rank     INTEGER NOT NULL,
  bead_id        TEXT,
  -- JSON {"number": int, "url": str} once this repo's merge request exists
  mr_ref         TEXT,
  merge_state    TEXT NOT NULL DEFAULT 'pending' CHECK (merge_state IN
                   ('pending', 'open', 'merged', 'failed')),
  created_at     TEXT NOT NULL,
  updated_at     TEXT NOT NULL
);

CREATE INDEX idx_work_item_repos_item ON work_item_repos(work_item_id, merge_rank);

-- One row per retry (`retry-creates-an-immutable-run-fork`): the run a retry
-- forked from (`parent`, NULL for the intake run), what it retried, and its own
-- copy of the materialization with any retry override applied. Never updated
-- or deleted -- `_RUN_FORK_TRIGGERS` refuses both.
CREATE TABLE run_forks (
  id                 TEXT PRIMARY KEY,
  work_item_id       TEXT NOT NULL REFERENCES work_items(id),
  parent             TEXT REFERENCES run_forks(id),
  scope              TEXT NOT NULL CHECK (scope IN ('work_item', 'node', 'step', 'task')),
  -- the canonical path retried, NULL for a work-item restart
  path               TEXT,
  -- the events seq the fork starts after: everything at or before it is the
  -- prior runs' data, kept
  after_seq          INTEGER NOT NULL,
  materialized_chain TEXT NOT NULL,
  -- what the retry changed (path, task_config, policy), NULL when nothing
  override           TEXT,
  created_at         TEXT NOT NULL
);

CREATE INDEX idx_run_forks_item ON run_forks(work_item_id)
;

CREATE TABLE node_runs (
  work_item_id TEXT NOT NULL REFERENCES work_items(id),
  node_id      TEXT NOT NULL,
  attempt      INTEGER NOT NULL,
  start_sha    TEXT NOT NULL,
  end_sha      TEXT,
  base_sha     TEXT NOT NULL,
  dirty        INTEGER NOT NULL DEFAULT 0,
  created_at   TEXT NOT NULL,
  PRIMARY KEY (work_item_id, node_id, attempt)
);

CREATE TABLE reviews (
  id           TEXT PRIMARY KEY,
  work_item_id TEXT NOT NULL REFERENCES work_items(id),
  gate         TEXT,
  outcome      TEXT NOT NULL CHECK (outcome IN (__REVIEW_OUTCOMES__)),
  summary      TEXT,
  head_sha     TEXT NOT NULL,
  base_sha     TEXT NOT NULL,
  submitted_at TEXT NOT NULL
);

CREATE INDEX idx_reviews_item ON reviews(work_item_id, gate);

CREATE TABLE review_threads (
  id           TEXT PRIMARY KEY,
  work_item_id TEXT NOT NULL REFERENCES work_items(id),
  gate         TEXT,
  node_id      TEXT,
  file_path    TEXT,
  side         TEXT CHECK (side IN (__DIFF_SIDES__)),
  -- start_side: `start_line`'s, when not `side` (a range across sides). NULL: `side`
  start_side   TEXT CHECK (start_side IN (__DIFF_SIDES__)),
  start_line   INTEGER,
  end_line     INTEGER,
  -- quote: the range's lines as the diff showed them, each led by its diff mark
  quote        TEXT,
  anchor_sha   TEXT NOT NULL,
  label        TEXT CHECK (label IN (__THREAD_LABELS__)),
  state        TEXT NOT NULL DEFAULT 'open' CHECK (state IN (__THREAD_STATES__)),
  resolved_at  TEXT,
  created_at   TEXT NOT NULL
);

CREATE INDEX idx_review_threads_item ON review_threads(work_item_id, gate);

CREATE TABLE review_comments (
  id          TEXT PRIMARY KEY,
  thread_id   TEXT NOT NULL REFERENCES review_threads(id),
  review_id   TEXT REFERENCES reviews(id),
  author      TEXT NOT NULL,
  attempt     INTEGER,
  body        TEXT NOT NULL,
  suggestion  TEXT,
  claim       TEXT CHECK (claim IN (__REPLY_CLAIMS__)),
  created_at  TEXT NOT NULL
);

CREATE INDEX idx_review_comments_thread ON review_comments(thread_id, created_at)
;

CREATE TABLE config_drafts (
  area       TEXT NOT NULL,
  key        TEXT NOT NULL,
  -- {file: text | null}, null: the file is deleted on publish (`kraft.drafts`)
  files      TEXT NOT NULL,
  -- {file: sha256 | null} of the published text when the file joined the draft
  base       TEXT NOT NULL,
  serialized TEXT NOT NULL DEFAULT '[]',
  history    TEXT NOT NULL DEFAULT '[]',
  changes    INTEGER NOT NULL DEFAULT 0,
  problems   INTEGER NOT NULL DEFAULT 0,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (area, key)
)
;

CREATE TABLE item_drafts (
  work_item_id TEXT PRIMARY KEY REFERENCES work_items(id),
  -- [{op, ...}]: a person's unapplied edits to the item's chain (`kraft.drafts.item`)
  ops          TEXT NOT NULL,
  -- the item's latest event seq when the draft was created
  base_seq     INTEGER NOT NULL,
  updated_at   TEXT NOT NULL
)
;

CREATE TABLE intake_checks (
  id      INTEGER PRIMARY KEY AUTOINCREMENT,
  at      TEXT NOT NULL,
  -- beads `bd ready` listed across the polled repos
  ready   INTEGER NOT NULL,
  -- [work item id]
  started TEXT NOT NULL DEFAULT '[]',
  -- [{bead, reason}]
  skipped TEXT NOT NULL DEFAULT '[]'
)
"""

#: The DDL with the vocabulary filled in. A placeholder, not an f-string: the
#: comments in the template contain braces. `start`/`hang`/`width` reproduce the
#: hand-written line breaks, which old-schema test fixtures match.
SCHEMA_SQL = _SCHEMA_TEMPLATE.replace(
    "__WORK_ITEM_STATUSES__", in_list(WorkItemStatus, start=22, hang=22, width=96)
).replace("__SESSION_STATUSES__", in_list(SessionStatus, start=20, hang=20, width=96))
for _token, _set in (
    ("__REVIEW_OUTCOMES__", ReviewOutcome),
    ("__DIFF_SIDES__", DiffSide),
    ("__THREAD_LABELS__", ThreadLabel),
    ("__THREAD_STATES__", ThreadState),
    ("__REPLY_CLAIMS__", ReplyClaim),
):
    SCHEMA_SQL = SCHEMA_SQL.replace(_token, in_list(_set))

#: A trigger body holds `;`, which the naive split of `SCHEMA_SQL` would cut, so
#: the two statements that make a fork immutable live here and run after it.
_RUN_FORK_TRIGGERS = [
    "CREATE TRIGGER run_forks_immutable BEFORE UPDATE ON run_forks "
    "BEGIN SELECT RAISE(ABORT, 'a run fork is immutable'); END",
    "CREATE TRIGGER run_forks_undeletable BEFORE DELETE ON run_forks "
    "BEGIN SELECT RAISE(ABORT, 'a run fork is immutable'); END",
]

#: `stop_kind` is only meaningful while a row is stopped -- this clears it the
#: instant the row's status leaves the stop set, so a resumed/cancelled/done
#: item can never be read as still pointing at its last stop's kind. Built from
#: `vocab.STOPPED` for a fresh install; migration 44 carries its own frozen copy.
_WORK_ITEMS_STOP_KIND_CLEAR_TRIGGER = (
    "CREATE TRIGGER work_items_stop_kind_clear AFTER UPDATE OF status ON work_items "
    f"WHEN NEW.status NOT IN ({in_list(STOPPED)}) "
    "BEGIN UPDATE work_items SET stop_kind = NULL WHERE id = NEW.id; END"
)

#: Migration 44's trigger as it was written then. Frozen: history is not
#: rebuilt from today's vocabulary.
_MIGRATION_44_STOP_KIND_CLEAR_TRIGGER = (
    "CREATE TRIGGER work_items_stop_kind_clear AFTER UPDATE OF status ON work_items "
    "WHEN NEW.status NOT IN ('needs_human', 'waiting', 'rate_limited') "
    "BEGIN UPDATE work_items SET stop_kind = NULL WHERE id = NEW.id; END"
)

#: A not-yet-started one-off item with custom content reopens its review
#: whenever the chain that will run changes, whoever changed it: a draft
#: applied, an attachment re-trim, a replacement.
_WORK_ITEMS_ONE_OFF_REOPEN_TRIGGER = (
    "CREATE TRIGGER work_items_one_off_reopen "
    "AFTER UPDATE OF materialized_chain, run_chain ON work_items "
    "WHEN NEW.one_off_chain IS NOT NULL AND NEW.current_node_id IS NULL "
    "AND json_array_length(json_extract(NEW.one_off_chain, '$.custom')) > 0 "
    "BEGIN UPDATE work_items SET one_off_pending = 1, one_off_approval = NULL "
    "WHERE id = NEW.id; END"
)

#: Migration 57's trigger as it was written then. Frozen, like migration 44's:
#: a later edit to the trigger above gets its own migration, not a new history.
_MIGRATION_57_ONE_OFF_REOPEN_TRIGGER = (
    "CREATE TRIGGER work_items_one_off_reopen "
    "AFTER UPDATE OF materialized_chain, run_chain ON work_items "
    "WHEN NEW.one_off_chain IS NOT NULL AND NEW.current_node_id IS NULL "
    "AND json_array_length(json_extract(NEW.one_off_chain, '$.custom')) > 0 "
    "BEGIN UPDATE work_items SET one_off_pending = 1, one_off_approval = NULL "
    "WHERE id = NEW.id; END"
)

_MIGRATIONS: dict[int, list[str]] = {
    1: [
        """CREATE TABLE retry_counters (
  work_item_id  TEXT NOT NULL REFERENCES work_items(id),
  key           TEXT NOT NULL,
  count         INTEGER NOT NULL DEFAULT 0,
  cap_attempts  INTEGER NOT NULL,
  cap_wall_s    INTEGER NOT NULL,
  started_at    TEXT NOT NULL,
  updated_at    TEXT NOT NULL,
  PRIMARY KEY (work_item_id, key)
)"""
    ],
    2: ["ALTER TABLE worker_sessions ADD COLUMN session_summary_ref TEXT"],
    3: [
        "ALTER TABLE worker_sessions ADD COLUMN started_at TEXT",
        "ALTER TABLE worker_sessions ADD COLUMN round INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE worker_sessions ADD COLUMN model TEXT",
        "ALTER TABLE worker_sessions ADD COLUMN tokens_in INTEGER",
        "ALTER TABLE worker_sessions ADD COLUMN tokens_out INTEGER",
        "ALTER TABLE worker_sessions ADD COLUMN cost_usd REAL",
        "ALTER TABLE worker_sessions ADD COLUMN wall_ms INTEGER",
    ],
    # 'paused' has to join the status CHECK, and SQLite cannot alter a
    # constraint — so work_items is rebuilt the documented 12-step way.
    4: [
        """CREATE TABLE work_items_new (
  id               TEXT PRIMARY KEY,
  bead_id          TEXT,
  title            TEXT NOT NULL,
  repo             TEXT NOT NULL,
  chain_template   TEXT NOT NULL,
  chain_definition TEXT NOT NULL,
  current_node_id  TEXT,
  status           TEXT NOT NULL CHECK (status IN
                     ('active', 'needs_human', 'completed', 'paused')),
  pending_steer_context TEXT,
  created_at       TEXT NOT NULL,
  updated_at       TEXT NOT NULL
)""",
        """INSERT INTO work_items_new (id, bead_id, title, repo, chain_template,
  chain_definition, current_node_id, status, created_at, updated_at)
SELECT id, bead_id, title, repo, chain_template, chain_definition, current_node_id,
       status, created_at, updated_at FROM work_items""",
        "DROP TABLE work_items",
        "ALTER TABLE work_items_new RENAME TO work_items",
    ],
    6: [
        "ALTER TABLE work_items ADD COLUMN submodules TEXT",
        "ALTER TABLE work_items ADD COLUMN root_merge_policy TEXT",
    ],
    5: [
        """CREATE TABLE auth_sessions (
  id           TEXT PRIMARY KEY,
  label        TEXT,
  ip           TEXT,
  created_at   TEXT NOT NULL,
  last_seen_at TEXT NOT NULL,
  expires_at   TEXT NOT NULL
)""",
    ],
    7: ["ALTER TABLE work_items ADD COLUMN attachments TEXT"],
    8: ["ALTER TABLE work_items ADD COLUMN base_ref TEXT"],
    10: ["ALTER TABLE work_items ADD COLUMN bead_cwd TEXT"],
    # 'done_with_concerns' and 'needs_context' join the status CHECK, and SQLite
    # cannot alter a constraint — so worker_sessions is rebuilt the same 12-step way.
    9: [
        """CREATE TABLE worker_sessions_new (
  id             TEXT PRIMARY KEY,
  work_item_id   TEXT NOT NULL REFERENCES work_items(id),
  node_id        TEXT NOT NULL,
  hook_point     TEXT NOT NULL,
  pid            INTEGER,
  pid_start_time REAL,
  log_path       TEXT NOT NULL,
  result_path    TEXT NOT NULL,
  status         TEXT NOT NULL CHECK (status IN
                   ('pending', 'running', 'done', 'failed', 'capped_out', 'paused', 'unknown',
                    'done_with_concerns', 'needs_context')),
  attempt        INTEGER NOT NULL DEFAULT 1,
  session_summary_ref TEXT,
  created_at     TEXT NOT NULL,
  started_at     TEXT,
  round          INTEGER NOT NULL DEFAULT 0,
  model          TEXT,
  tokens_in      INTEGER,
  tokens_out     INTEGER,
  cost_usd       REAL,
  wall_ms        INTEGER,
  exited_at      TEXT
)""",
        """INSERT INTO worker_sessions_new (id, work_item_id, node_id, hook_point, pid,
  pid_start_time, log_path, result_path, status, attempt, session_summary_ref,
  created_at, started_at, round, model, tokens_in, tokens_out, cost_usd, wall_ms,
  exited_at)
SELECT id, work_item_id, node_id, hook_point, pid, pid_start_time, log_path,
       result_path, status, attempt, session_summary_ref, created_at, started_at,
       round, model, tokens_in, tokens_out, cost_usd, wall_ms, exited_at
FROM worker_sessions""",
        "DROP TABLE worker_sessions",
        "ALTER TABLE worker_sessions_new RENAME TO worker_sessions",
        "CREATE INDEX idx_worker_sessions_status ON worker_sessions(status)",
    ],
    # 'abandoned' joins the status CHECK, and SQLite cannot alter a constraint —
    # so work_items is rebuilt the same 12-step way migration 4 used (Kraft-x85).
    11: [
        """CREATE TABLE work_items_new (
  id               TEXT PRIMARY KEY,
  bead_id          TEXT,
  title            TEXT NOT NULL,
  repo             TEXT NOT NULL,
  chain_template   TEXT NOT NULL,
  chain_definition TEXT NOT NULL,
  current_node_id  TEXT,
  status           TEXT NOT NULL CHECK (status IN
                     ('active', 'needs_human', 'completed', 'paused', 'abandoned')),
  pending_steer_context TEXT,
  submodules       TEXT,
  root_merge_policy TEXT,
  attachments      TEXT,
  base_ref         TEXT,
  bead_cwd         TEXT,
  created_at       TEXT NOT NULL,
  updated_at       TEXT NOT NULL
)""",
        """INSERT INTO work_items_new (id, bead_id, title, repo, chain_template,
  chain_definition, current_node_id, status, pending_steer_context, submodules,
  root_merge_policy, attachments, base_ref, bead_cwd, created_at, updated_at)
SELECT id, bead_id, title, repo, chain_template, chain_definition, current_node_id,
       status, pending_steer_context, submodules, root_merge_policy, attachments,
       base_ref, bead_cwd, created_at, updated_at FROM work_items""",
        "DROP TABLE work_items",
        "ALTER TABLE work_items_new RENAME TO work_items",
    ],
    12: ["ALTER TABLE work_items ADD COLUMN description TEXT"],
    13: ["ALTER TABLE work_items ADD COLUMN branch TEXT"],
    # Data only, no schema change: every worker_sessions row was written with the
    # literal attempt = 1 (Kraft-kq8m). Number each (work item, node, hook point)
    # 1..N in (created_at, id) order — the row-value comparison breaks a shared
    # timestamp, so the numbering has no duplicates and no gaps.
    14: [
        """UPDATE worker_sessions SET attempt = (
  SELECT COUNT(*) FROM worker_sessions p
   WHERE p.work_item_id = worker_sessions.work_item_id
     AND p.node_id      = worker_sessions.node_id
     AND p.hook_point   = worker_sessions.hook_point
     AND (p.created_at, p.id) <= (worker_sessions.created_at, worker_sessions.id))"""
    ],
    15: ["ALTER TABLE work_items ADD COLUMN implements_beads TEXT"],
    # 'rate_limited' joins both CHECKs, and work_items gains `retry_at`; SQLite
    # cannot alter a constraint, so both tables are rebuilt the same 12-step way
    # migrations 4 and 9 used.
    16: [
        """CREATE TABLE work_items_new (
  id               TEXT PRIMARY KEY,
  bead_id          TEXT,
  title            TEXT NOT NULL,
  description      TEXT,
  repo             TEXT NOT NULL,
  chain_template   TEXT NOT NULL,
  chain_definition TEXT NOT NULL,
  current_node_id  TEXT,
  status           TEXT NOT NULL CHECK (status IN
                     ('active', 'needs_human', 'completed', 'paused', 'abandoned',
                      'rate_limited')),
  pending_steer_context TEXT,
  submodules       TEXT,
  root_merge_policy TEXT,
  attachments      TEXT,
  base_ref         TEXT,
  bead_cwd         TEXT,
  branch           TEXT,
  implements_beads TEXT,
  retry_at         TEXT,
  created_at       TEXT NOT NULL,
  updated_at       TEXT NOT NULL
)""",
        """INSERT INTO work_items_new (id, bead_id, title, description, repo, chain_template,
  chain_definition, current_node_id, status, pending_steer_context, submodules,
  root_merge_policy, attachments, base_ref, bead_cwd, branch, implements_beads,
  created_at, updated_at)
SELECT id, bead_id, title, description, repo, chain_template, chain_definition,
       current_node_id, status, pending_steer_context, submodules, root_merge_policy,
       attachments, base_ref, bead_cwd, branch, implements_beads, created_at, updated_at
FROM work_items""",
        "DROP TABLE work_items",
        "ALTER TABLE work_items_new RENAME TO work_items",
        """CREATE TABLE worker_sessions_new (
  id             TEXT PRIMARY KEY,
  work_item_id   TEXT NOT NULL REFERENCES work_items(id),
  node_id        TEXT NOT NULL,
  hook_point     TEXT NOT NULL,
  pid            INTEGER,
  pid_start_time REAL,
  log_path       TEXT NOT NULL,
  result_path    TEXT NOT NULL,
  status         TEXT NOT NULL CHECK (status IN
                   ('pending', 'running', 'done', 'failed', 'capped_out', 'paused', 'unknown',
                    'done_with_concerns', 'needs_context', 'rate_limited')),
  attempt        INTEGER NOT NULL DEFAULT 1,
  session_summary_ref TEXT,
  created_at     TEXT NOT NULL,
  started_at     TEXT,
  round          INTEGER NOT NULL DEFAULT 0,
  model          TEXT,
  tokens_in      INTEGER,
  tokens_out     INTEGER,
  cost_usd       REAL,
  wall_ms        INTEGER,
  exited_at      TEXT
)""",
        """INSERT INTO worker_sessions_new (id, work_item_id, node_id, hook_point, pid,
  pid_start_time, log_path, result_path, status, attempt, session_summary_ref,
  created_at, started_at, round, model, tokens_in, tokens_out, cost_usd, wall_ms,
  exited_at)
SELECT id, work_item_id, node_id, hook_point, pid, pid_start_time, log_path,
       result_path, status, attempt, session_summary_ref, created_at, started_at,
       round, model, tokens_in, tokens_out, cost_usd, wall_ms, exited_at
FROM worker_sessions""",
        "DROP TABLE worker_sessions",
        "ALTER TABLE worker_sessions_new RENAME TO worker_sessions",
        "CREATE INDEX idx_worker_sessions_status ON worker_sessions(status)",
    ],
    # chain_template drops NOT NULL (Kraft-cd47): SQLite cannot alter a column
    # constraint, so work_items is rebuilt the same way migration 11 was. Every
    # existing row keeps its current value -- only new rows can write NULL.
    # Carries implements_beads (15) and retry_at (16) forward too, since this
    # rebuild runs after both and would otherwise drop them silently.
    17: [
        """CREATE TABLE work_items_new (
  id               TEXT PRIMARY KEY,
  bead_id          TEXT,
  title            TEXT NOT NULL,
  description      TEXT,
  repo             TEXT NOT NULL,
  chain_template   TEXT,
  chain_definition TEXT NOT NULL,
  current_node_id  TEXT,
  status           TEXT NOT NULL CHECK (status IN
                     ('active', 'needs_human', 'completed', 'paused', 'abandoned',
                      'rate_limited')),
  pending_steer_context TEXT,
  submodules       TEXT,
  root_merge_policy TEXT,
  attachments      TEXT,
  base_ref         TEXT,
  bead_cwd         TEXT,
  branch           TEXT,
  implements_beads TEXT,
  retry_at         TEXT,
  created_at       TEXT NOT NULL,
  updated_at       TEXT NOT NULL
)""",
        """INSERT INTO work_items_new (id, bead_id, title, description, repo, chain_template,
  chain_definition, current_node_id, status, pending_steer_context, submodules,
  root_merge_policy, attachments, base_ref, bead_cwd, branch, implements_beads,
  retry_at, created_at, updated_at)
SELECT id, bead_id, title, description, repo, chain_template, chain_definition,
       current_node_id, status, pending_steer_context, submodules, root_merge_policy,
       attachments, base_ref, bead_cwd, branch, implements_beads, retry_at, created_at,
       updated_at
  FROM work_items""",
        "DROP TABLE work_items",
        "ALTER TABLE work_items_new RENAME TO work_items",
    ],
    18: [
        """CREATE TABLE work_item_repos (
  id             INTEGER PRIMARY KEY AUTOINCREMENT,
  work_item_id   TEXT NOT NULL REFERENCES work_items(id),
  repo_path      TEXT NOT NULL,
  role           TEXT NOT NULL CHECK (role IN ('root', 'submodule')),
  submodule_path TEXT,
  merge_rank     INTEGER NOT NULL,
  bead_id        TEXT,
  mr_ref         TEXT,
  merge_state    TEXT NOT NULL DEFAULT 'pending' CHECK (merge_state IN
                   ('pending', 'open', 'merged', 'failed')),
  created_at     TEXT NOT NULL,
  updated_at     TEXT NOT NULL
)""",
        "CREATE INDEX idx_work_item_repos_item ON work_item_repos(work_item_id, merge_rank)",
    ],
    19: ["ALTER TABLE work_items ADD COLUMN escalation_session_id TEXT"],
    20: ["ALTER TABLE work_items ADD COLUMN auto_gate INTEGER NOT NULL DEFAULT 0"],
    21: ["ALTER TABLE work_items ADD COLUMN agent_overrides TEXT"],
    # 'config_error' has to join the status CHECK (a launch failure that could
    # not even start is not a test failure -- Kraft-579), and SQLite cannot
    # alter a constraint, so worker_sessions is rebuilt the documented way.
    # head_sha (Kraft-lu2) rides along in the same rebuild rather than paying
    # for a second one -- one more column, zero extra risk.
    22: [
        """CREATE TABLE worker_sessions_new (
  id             TEXT PRIMARY KEY,
  work_item_id   TEXT NOT NULL REFERENCES work_items(id),
  node_id        TEXT NOT NULL,
  hook_point     TEXT NOT NULL,
  pid            INTEGER,
  pid_start_time REAL,
  log_path       TEXT NOT NULL,
  result_path    TEXT NOT NULL,
  status         TEXT NOT NULL CHECK (status IN
                   ('pending', 'running', 'done', 'failed', 'capped_out', 'paused', 'unknown',
                    'done_with_concerns', 'needs_context', 'rate_limited', 'config_error')),
  attempt        INTEGER NOT NULL DEFAULT 1,
  session_summary_ref TEXT,
  created_at     TEXT NOT NULL,
  started_at     TEXT,
  round          INTEGER NOT NULL DEFAULT 0,
  model          TEXT,
  tokens_in      INTEGER,
  tokens_out     INTEGER,
  cost_usd       REAL,
  wall_ms        INTEGER,
  exited_at      TEXT,
  head_sha       TEXT
)""",
        """INSERT INTO worker_sessions_new (id, work_item_id, node_id, hook_point, pid,
  pid_start_time, log_path, result_path, status, attempt, session_summary_ref,
  created_at, started_at, round, model, tokens_in, tokens_out, cost_usd, wall_ms,
  exited_at)
SELECT id, work_item_id, node_id, hook_point, pid, pid_start_time, log_path,
       result_path, status, attempt, session_summary_ref, created_at, started_at,
       round, model, tokens_in, tokens_out, cost_usd, wall_ms, exited_at
FROM worker_sessions""",
        "DROP TABLE worker_sessions",
        "ALTER TABLE worker_sessions_new RENAME TO worker_sessions",
        "CREATE INDEX idx_worker_sessions_status ON worker_sessions(status)",
    ],
    # 'waiting' joins both CHECKs (Kraft-ru98): a ci_poll wait becomes a row the
    # scheduler owns rather than a coroutine blocking on `_wait_for_ci`. SQLite
    # cannot alter a constraint, so both tables are rebuilt the same 12-step way
    # migration 16 used, carrying every column added since forward (22's head_sha
    # and 'config_error' included).
    23: [
        """CREATE TABLE work_items_new (
  id               TEXT PRIMARY KEY,
  bead_id          TEXT,
  title            TEXT NOT NULL,
  description      TEXT,
  repo             TEXT NOT NULL,
  chain_template   TEXT,
  chain_definition TEXT NOT NULL,
  current_node_id  TEXT,
  status           TEXT NOT NULL CHECK (status IN
                     ('active', 'needs_human', 'completed', 'paused', 'abandoned',
                      'rate_limited', 'waiting')),
  pending_steer_context TEXT,
  submodules       TEXT,
  root_merge_policy TEXT,
  attachments      TEXT,
  base_ref         TEXT,
  bead_cwd         TEXT,
  branch           TEXT,
  implements_beads TEXT,
  retry_at         TEXT,
  escalation_session_id TEXT,
  auto_gate        INTEGER NOT NULL DEFAULT 0,
  agent_overrides  TEXT,
  created_at       TEXT NOT NULL,
  updated_at       TEXT NOT NULL
)""",
        """INSERT INTO work_items_new (id, bead_id, title, description, repo, chain_template,
  chain_definition, current_node_id, status, pending_steer_context, submodules,
  root_merge_policy, attachments, base_ref, bead_cwd, branch, implements_beads,
  retry_at, escalation_session_id, auto_gate, agent_overrides, created_at, updated_at)
SELECT id, bead_id, title, description, repo, chain_template, chain_definition,
       current_node_id, status, pending_steer_context, submodules, root_merge_policy,
       attachments, base_ref, bead_cwd, branch, implements_beads, retry_at,
       escalation_session_id, auto_gate, agent_overrides, created_at, updated_at
  FROM work_items""",
        "DROP TABLE work_items",
        "ALTER TABLE work_items_new RENAME TO work_items",
        """CREATE TABLE worker_sessions_new (
  id             TEXT PRIMARY KEY,
  work_item_id   TEXT NOT NULL REFERENCES work_items(id),
  node_id        TEXT NOT NULL,
  hook_point     TEXT NOT NULL,
  pid            INTEGER,
  pid_start_time REAL,
  log_path       TEXT NOT NULL,
  result_path    TEXT NOT NULL,
  status         TEXT NOT NULL CHECK (status IN
                   ('pending', 'running', 'done', 'failed', 'capped_out', 'paused', 'unknown',
                    'done_with_concerns', 'needs_context', 'rate_limited', 'config_error',
                    'waiting')),
  attempt        INTEGER NOT NULL DEFAULT 1,
  session_summary_ref TEXT,
  created_at     TEXT NOT NULL,
  started_at     TEXT,
  round          INTEGER NOT NULL DEFAULT 0,
  model          TEXT,
  tokens_in      INTEGER,
  tokens_out     INTEGER,
  cost_usd       REAL,
  wall_ms        INTEGER,
  exited_at      TEXT,
  head_sha       TEXT
)""",
        """INSERT INTO worker_sessions_new (id, work_item_id, node_id, hook_point, pid,
  pid_start_time, log_path, result_path, status, attempt, session_summary_ref,
  created_at, started_at, round, model, tokens_in, tokens_out, cost_usd, wall_ms,
  exited_at, head_sha)
SELECT id, work_item_id, node_id, hook_point, pid, pid_start_time, log_path,
       result_path, status, attempt, session_summary_ref, created_at, started_at,
       round, model, tokens_in, tokens_out, cost_usd, wall_ms, exited_at, head_sha
FROM worker_sessions""",
        "DROP TABLE worker_sessions",
        "ALTER TABLE worker_sessions_new RENAME TO worker_sessions",
        "CREATE INDEX idx_worker_sessions_status ON worker_sessions(status)",
    ],
    # UI v2 · 04: per-item budget cap and per-node overrides. Both plain
    # additive columns -- no CHECK involved, so no rebuild.
    24: [
        "ALTER TABLE work_items ADD COLUMN budget_set INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE work_items ADD COLUMN budget_usd REAL",
        "ALTER TABLE work_items ADD COLUMN node_overrides TEXT",
    ],
    25: [
        "ALTER TABLE work_items ADD COLUMN archived_at TEXT",
        "ALTER TABLE work_items ADD COLUMN archived_by TEXT",
    ],
    # `ci_poll`'s honest verdicts (Kraft-cbr): a settled-green-but-confirmed-
    # unmergeable pipeline is 'conflict', not 'failed' (Task 2); a settled red
    # pipeline whose every failed job is the forge's own fault is 'infra'
    # while it is still retrying (Task 4), and 'infra_stop' once that retry
    # budget is spent. SQLite cannot alter a constraint, so worker_sessions is
    # rebuilt the same way migration 22/23 did.
    26: [
        """CREATE TABLE worker_sessions_new (
  id             TEXT PRIMARY KEY,
  work_item_id   TEXT NOT NULL REFERENCES work_items(id),
  node_id        TEXT NOT NULL,
  hook_point     TEXT NOT NULL,
  pid            INTEGER,
  pid_start_time REAL,
  log_path       TEXT NOT NULL,
  result_path    TEXT NOT NULL,
  status         TEXT NOT NULL CHECK (status IN
                   ('pending', 'running', 'done', 'failed', 'capped_out', 'paused', 'unknown',
                    'done_with_concerns', 'needs_context', 'rate_limited', 'config_error',
                    'waiting', 'conflict', 'infra', 'infra_stop')),
  attempt        INTEGER NOT NULL DEFAULT 1,
  session_summary_ref TEXT,
  created_at     TEXT NOT NULL,
  started_at     TEXT,
  round          INTEGER NOT NULL DEFAULT 0,
  model          TEXT,
  tokens_in      INTEGER,
  tokens_out     INTEGER,
  cost_usd       REAL,
  wall_ms        INTEGER,
  exited_at      TEXT,
  head_sha       TEXT
)""",
        """INSERT INTO worker_sessions_new (id, work_item_id, node_id, hook_point, pid,
  pid_start_time, log_path, result_path, status, attempt, session_summary_ref,
  created_at, started_at, round, model, tokens_in, tokens_out, cost_usd, wall_ms,
  exited_at, head_sha)
SELECT id, work_item_id, node_id, hook_point, pid, pid_start_time, log_path,
       result_path, status, attempt, session_summary_ref, created_at, started_at,
       round, model, tokens_in, tokens_out, cost_usd, wall_ms, exited_at, head_sha
FROM worker_sessions""",
        "DROP TABLE worker_sessions",
        "ALTER TABLE worker_sessions_new RENAME TO worker_sessions",
        "CREATE INDEX idx_worker_sessions_status ON worker_sessions(status)",
    ],
    # Pin `on.ci.poll` to the pipeline it already saw pending, instead of
    # re-resolving "latest on branch" every re-entry (Kraft-ivh1).
    27: ["ALTER TABLE work_items ADD COLUMN ci_pipeline_ref TEXT"],
    # Escalation worker sessions get a thread number (design:
    # ESCALATION_THREADS_SPEC.md, reproduced in the Kraft-dkb6g spec) --
    # every other hook_point's sessions stay implicitly thread 1.
    28: ["ALTER TABLE worker_sessions ADD COLUMN thread INTEGER NOT NULL DEFAULT 1"],
    # Every `model` in this table was written by `usage._model_of` reading the
    # FIRST `modelUsage` key, which is Claude Code's own haiku warm-up rather
    # than the model that did the work (Kraft-s7c04.15). NULL already means "no
    # model reported" to every reader, so the column is emptied rather than left
    # asserting something false: a wrong value that looks like a right one is
    # what made every cost-by-model reading of this table invalid without
    # anyone noticing. Rows written from here on are correct; a before/after
    # comparison across this line must exclude NULL, not average it in.
    29: ["UPDATE worker_sessions SET model = NULL"],
    30: ["ALTER TABLE worker_sessions ADD COLUMN command TEXT"],
    # The step group a node last began, so a CI wait and a fix-loop retry resume
    # at the group that stopped instead of at group zero.
    31: ["ALTER TABLE work_items ADD COLUMN current_step INTEGER NOT NULL DEFAULT 0"],
    # Template schema V1: the immutable materialized work-item input, and the
    # run-fork lineage Phase 5 fills.
    #
    # Additive, beside `chain_definition`, rather than a conversion of it. A V1
    # MaterializedChain has no `gate_after` and its gates are ordered nodes, so
    # there is no faithful mechanical translation of a legacy row: a half-run
    # item would resume against a chain whose node order differs from the one it
    # started on. V1 is declared incompatible
    # (`REQ template-v1-is-not-backward-compatible`) and the update path warns,
    # requires acceptance and backs up. So existing rows keep their legacy column
    # and stay readable by the legacy path until they finish or are cancelled.
    32: [
        "ALTER TABLE work_items ADD COLUMN materialized_chain TEXT",
        "ALTER TABLE work_items ADD COLUMN run_fork_parent TEXT",
    ],
    # The agent's progress event was renamed `task_progress` -> `plan_progress`
    # (it reports a plan task, and V1 made "task" a chain-task word). Every
    # reader -- the Timeline's grouping, the board's "Task N of M" -- matches
    # the new name only, so stored rows are renamed once here rather than each
    # reader learning both (Kraft-7hy7x).
    33: ["UPDATE events SET type = 'plan_progress' WHERE type = 'task_progress'"],
    # Run forks (`retry-creates-an-immutable-run-fork`). The fork's lineage lives
    # on its own row, so the column reserved for it on the work item goes, and
    # the item gains the current fork's materialization in its place.
    34: [
        "ALTER TABLE work_items DROP COLUMN run_fork_parent",
        "ALTER TABLE work_items ADD COLUMN run_chain TEXT",
        *(s.strip() for s in SCHEMA_SQL.split(";") if "CREATE TABLE run_forks" in s),
        "CREATE INDEX idx_run_forks_item ON run_forks(work_item_id)",
        *_RUN_FORK_TRIGGERS,
    ],
    # A work item's own policy override (Kraft-ab1bh).
    35: ["ALTER TABLE work_items ADD COLUMN policy_override TEXT"],
    # Cache tokens apart from tokens_in (Ruling 211). An older row keeps its
    # summed tokens_in and NULLs here: its split is unknown, not zero.
    36: [
        "ALTER TABLE worker_sessions ADD COLUMN tokens_cache_write INTEGER",
        "ALTER TABLE worker_sessions ADD COLUMN tokens_cache_read INTEGER",
    ],
    # Every agent launch with a fallback list asks for the newest
    # `rate_limit_hit` of a harness+model across all items
    # (`executor.fallback.known_limited`), which must not scan the whole table.
    37: ["CREATE INDEX IF NOT EXISTS idx_events_type ON events(type)"],
    # The harness an agent session ran on (Kraft-9elw1). NULL on older rows.
    38: ["ALTER TABLE worker_sessions ADD COLUMN harness TEXT"],
    # Review flow (docs/superpowers/specs/2026-09-27-review-flow-backend-design.md).
    39: [
        """CREATE TABLE node_runs (
  work_item_id TEXT NOT NULL REFERENCES work_items(id),
  node_id      TEXT NOT NULL,
  attempt      INTEGER NOT NULL,
  start_sha    TEXT NOT NULL,
  end_sha      TEXT,
  base_sha     TEXT NOT NULL,
  dirty        INTEGER NOT NULL DEFAULT 0,
  created_at   TEXT NOT NULL,
  PRIMARY KEY (work_item_id, node_id, attempt)
)""",
        """CREATE TABLE reviews (
  id           TEXT PRIMARY KEY,
  work_item_id TEXT NOT NULL REFERENCES work_items(id),
  gate         TEXT NOT NULL,
  outcome      TEXT NOT NULL CHECK (outcome IN ('approve', 'request_changes', 'comment')),
  summary      TEXT,
  head_sha     TEXT NOT NULL,
  base_sha     TEXT NOT NULL,
  submitted_at TEXT NOT NULL
)""",
        "CREATE INDEX idx_reviews_item ON reviews(work_item_id, gate)",
        """CREATE TABLE review_threads (
  id           TEXT PRIMARY KEY,
  work_item_id TEXT NOT NULL REFERENCES work_items(id),
  gate         TEXT NOT NULL,
  node_id      TEXT,
  file_path    TEXT,
  side         TEXT CHECK (side IN ('old', 'new')),
  start_line   INTEGER,
  end_line     INTEGER,
  anchor_sha   TEXT NOT NULL,
  label        TEXT CHECK (label IN ('must_fix', 'question', 'nit')),
  state        TEXT NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'claimed', 'resolved')),
  resolved_at  TEXT,
  created_at   TEXT NOT NULL
)""",
        "CREATE INDEX idx_review_threads_item ON review_threads(work_item_id, gate)",
        """CREATE TABLE review_comments (
  id          TEXT PRIMARY KEY,
  thread_id   TEXT NOT NULL REFERENCES review_threads(id),
  review_id   TEXT REFERENCES reviews(id),
  author      TEXT NOT NULL,
  attempt     INTEGER,
  body        TEXT NOT NULL,
  suggestion  TEXT,
  claim       TEXT CHECK (claim IN ('fixed', 'answered', 'should_fix')),
  created_at  TEXT NOT NULL
)""",
        "CREATE INDEX idx_review_comments_thread ON review_comments(thread_id, created_at)",
    ],
    # A running session's estimated spend (Kraft-wz83s): `usage.estimate_cost`
    # writes a guess into `cost_usd` while a session runs, so the flag says
    # whether that number is the guess or the agent's own figure. Default 0:
    # every existing row's `cost_usd`, if any, is already the real one.
    40: ["ALTER TABLE worker_sessions ADD COLUMN cost_estimated INTEGER NOT NULL DEFAULT 0"],
    # Review threads anywhere: a thread or review filed mid-run has no gate
    # (docs/superpowers/specs/2026-09-27-review-threads-anywhere-design.md).
    41: [
        """CREATE TABLE reviews_new (
  id           TEXT PRIMARY KEY,
  work_item_id TEXT NOT NULL REFERENCES work_items(id),
  gate         TEXT,
  outcome      TEXT NOT NULL CHECK (outcome IN ('approve', 'request_changes', 'comment')),
  summary      TEXT,
  head_sha     TEXT NOT NULL,
  base_sha     TEXT NOT NULL,
  submitted_at TEXT NOT NULL
)""",
        "INSERT INTO reviews_new SELECT id, work_item_id, gate, outcome, summary, head_sha, "
        "base_sha, submitted_at FROM reviews",
        "DROP TABLE reviews",
        "ALTER TABLE reviews_new RENAME TO reviews",
        "CREATE INDEX idx_reviews_item ON reviews(work_item_id, gate)",
        """CREATE TABLE review_threads_new (
  id           TEXT PRIMARY KEY,
  work_item_id TEXT NOT NULL REFERENCES work_items(id),
  gate         TEXT,
  node_id      TEXT,
  file_path    TEXT,
  side         TEXT CHECK (side IN ('old', 'new')),
  start_line   INTEGER,
  end_line     INTEGER,
  anchor_sha   TEXT NOT NULL,
  label        TEXT CHECK (label IN ('must_fix', 'question', 'nit')),
  state        TEXT NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'claimed', 'resolved')),
  resolved_at  TEXT,
  created_at   TEXT NOT NULL
)""",
        "INSERT INTO review_threads_new SELECT id, work_item_id, gate, node_id, file_path, "
        "side, start_line, end_line, anchor_sha, label, state, resolved_at, created_at "
        "FROM review_threads",
        "DROP TABLE review_threads",
        "ALTER TABLE review_threads_new RENAME TO review_threads",
        "CREATE INDEX idx_review_threads_item ON review_threads(work_item_id, gate)",
    ],
    42: ["ALTER TABLE worker_sessions ADD COLUMN sandbox TEXT"],
    43: ["ALTER TABLE worker_sessions ADD COLUMN egress TEXT"],
    # Stop kinds (Kraft UI v2 · B1): NULL for every existing row, since none of
    # them recorded why they stopped.
    44: [
        "ALTER TABLE work_items ADD COLUMN stop_kind TEXT",
        _MIGRATION_44_STOP_KIND_CLEAR_TRIGGER,
    ],
    # Events carry their node (Kraft UI v2 · B13): backfilled from whichever of
    # the payload's `node_id`/`node` keys is a string -- `json_type(...) =
    # 'text'` guards against a `node` key some emitter used for something that
    # is not a node id (a dict, say), which `json_extract` would otherwise
    # hand back as serialized JSON text indistinguishable from a real id.
    45: [
        "ALTER TABLE events ADD COLUMN node_id TEXT",
        """UPDATE events SET node_id = COALESCE(
  CASE WHEN json_type(payload, '$.node_id') = 'text'
       THEN json_extract(payload, '$.node_id') END,
  CASE WHEN json_type(payload, '$.node') = 'text'
       THEN json_extract(payload, '$.node') END
) WHERE node_id IS NULL""",
        "CREATE INDEX idx_events_node ON events(work_item_id, node_id, seq)",
    ],
    46: [
        """CREATE TABLE review_viewed (
  work_item_id TEXT NOT NULL REFERENCES work_items(id),
  file_path    TEXT NOT NULL,
  -- the commit compared to, or 'worktree' for the working tree
  to_sha       TEXT NOT NULL,
  -- the file's blob at `to_sha` (NULL: deleted there), a mark holds while it matches
  blob_id      TEXT,
  viewed_at    TEXT NOT NULL,
  PRIMARY KEY (work_item_id, file_path, to_sha)
)""",
    ],
    # The Templates editor's drafts (UX V2 W9).
    47: [
        """CREATE TABLE config_drafts (
  area       TEXT NOT NULL,
  key        TEXT NOT NULL,
  -- {file: text | null}, null: the file is deleted on publish (`kraft.drafts`)
  files      TEXT NOT NULL,
  -- {file: sha256 | null} of the published text when the file joined the draft
  base       TEXT NOT NULL,
  serialized TEXT NOT NULL DEFAULT '[]',
  history    TEXT NOT NULL DEFAULT '[]',
  changes    INTEGER NOT NULL DEFAULT 0,
  problems   INTEGER NOT NULL DEFAULT 0,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (area, key)
)"""
    ],
    # The item chain draft (UX V2 W9 G).
    48: [
        """CREATE TABLE item_drafts (
  work_item_id TEXT PRIMARY KEY REFERENCES work_items(id),
  -- [{op, ...}]: a person's unapplied edits to the item's chain (`kraft.drafts.item`)
  ops          TEXT NOT NULL,
  -- the item's latest event seq when the draft was created
  base_seq     INTEGER NOT NULL,
  updated_at   TEXT NOT NULL
)"""
    ],
    # One row per auto-intake poll, newest 500 kept (UX V2 W13 G).
    49: [
        """CREATE TABLE intake_checks (
  id      INTEGER PRIMARY KEY AUTOINCREMENT,
  at      TEXT NOT NULL,
  -- beads `bd ready` listed across the polled repos
  ready   INTEGER NOT NULL,
  -- [work item id]
  started TEXT NOT NULL DEFAULT '[]',
  -- [{bead, reason}]
  skipped TEXT NOT NULL DEFAULT '[]'
)"""
    ],
    # Review comments across sides, and the lines they quote. Additive: an older
    # thread reads as one on a single side, with nothing quoted.
    50: [
        "ALTER TABLE review_threads ADD COLUMN start_side TEXT "
        "CHECK (start_side IN ('old', 'new'))",
        "ALTER TABLE review_threads ADD COLUMN quote TEXT",
    ],
    # Which repository a fanned-out session ran for, so a node's view can say
    # where each run happened. Additive: an older row reads as no repository.
    51: ["ALTER TABLE worker_sessions ADD COLUMN repository TEXT"],
    # `queued` joins the status CHECK. SQLite cannot alter a CHECK, so
    # work_items is rebuilt the way migrations 17 and 23 were, from literal
    # text: history is not rebuilt from today's vocabulary. Dropping the table
    # drops its trigger, which is recreated as migration 44 wrote it.
    52: [
        """CREATE TABLE work_items_new (
  id               TEXT PRIMARY KEY,
  bead_id          TEXT,
  title            TEXT NOT NULL,
  description      TEXT,
  repo             TEXT NOT NULL,
  chain_template   TEXT,
  chain_definition TEXT NOT NULL,
  current_node_id  TEXT,
  status           TEXT NOT NULL CHECK (status IN
                     ('active', 'needs_human', 'completed', 'paused', 'abandoned',
                      'rate_limited', 'waiting', 'queued')),
  pending_steer_context TEXT,
  submodules       TEXT,
  root_merge_policy TEXT,
  attachments      TEXT,
  base_ref         TEXT,
  bead_cwd         TEXT,
  branch           TEXT,
  implements_beads TEXT,
  retry_at         TEXT,
  escalation_session_id TEXT,
  auto_gate        INTEGER NOT NULL DEFAULT 0,
  agent_overrides  TEXT,
  budget_set       INTEGER NOT NULL DEFAULT 0,
  budget_usd       REAL,
  node_overrides   TEXT,
  policy_override  TEXT,
  archived_at      TEXT,
  archived_by      TEXT,
  ci_pipeline_ref  TEXT,
  current_step     INTEGER NOT NULL DEFAULT 0,
  materialized_chain TEXT,
  run_chain        TEXT,
  stop_kind        TEXT,
  queued_request   TEXT,
  created_at       TEXT NOT NULL,
  updated_at       TEXT NOT NULL
)""",
        """INSERT INTO work_items_new (id, bead_id, title, description, repo, chain_template,
  chain_definition, current_node_id, status, pending_steer_context, submodules,
  root_merge_policy, attachments, base_ref, bead_cwd, branch, implements_beads,
  retry_at, escalation_session_id, auto_gate, agent_overrides, budget_set, budget_usd,
  node_overrides, policy_override, archived_at, archived_by, ci_pipeline_ref,
  current_step, materialized_chain, run_chain, stop_kind, created_at, updated_at)
SELECT id, bead_id, title, description, repo, chain_template, chain_definition,
       current_node_id, status, pending_steer_context, submodules, root_merge_policy,
       attachments, base_ref, bead_cwd, branch, implements_beads, retry_at,
       escalation_session_id, auto_gate, agent_overrides, budget_set, budget_usd,
       node_overrides, policy_override, archived_at, archived_by, ci_pipeline_ref,
       current_step, materialized_chain, run_chain, stop_kind, created_at, updated_at
  FROM work_items""",
        "DROP TABLE work_items",
        "ALTER TABLE work_items_new RENAME TO work_items",
        _MIGRATION_44_STOP_KIND_CLEAR_TRIGGER,
    ],
    # `blocked` joins the status CHECK: the same rebuild as migration 52, from
    # literal text, with the trigger the drop takes away recreated.
    53: [
        """CREATE TABLE work_items_new (
  id               TEXT PRIMARY KEY,
  bead_id          TEXT,
  title            TEXT NOT NULL,
  description      TEXT,
  repo             TEXT NOT NULL,
  chain_template   TEXT,
  chain_definition TEXT NOT NULL,
  current_node_id  TEXT,
  status           TEXT NOT NULL CHECK (status IN
                     ('active', 'needs_human', 'completed', 'paused', 'abandoned',
                      'rate_limited', 'waiting', 'queued', 'blocked')),
  pending_steer_context TEXT,
  submodules       TEXT,
  root_merge_policy TEXT,
  attachments      TEXT,
  base_ref         TEXT,
  bead_cwd         TEXT,
  branch           TEXT,
  implements_beads TEXT,
  retry_at         TEXT,
  escalation_session_id TEXT,
  auto_gate        INTEGER NOT NULL DEFAULT 0,
  agent_overrides  TEXT,
  budget_set       INTEGER NOT NULL DEFAULT 0,
  budget_usd       REAL,
  node_overrides   TEXT,
  policy_override  TEXT,
  archived_at      TEXT,
  archived_by      TEXT,
  ci_pipeline_ref  TEXT,
  current_step     INTEGER NOT NULL DEFAULT 0,
  materialized_chain TEXT,
  run_chain        TEXT,
  stop_kind        TEXT,
  queued_request   TEXT,
  depends_on       TEXT,
  created_at       TEXT NOT NULL,
  updated_at       TEXT NOT NULL
)""",
        """INSERT INTO work_items_new (id, bead_id, title, description, repo, chain_template,
  chain_definition, current_node_id, status, pending_steer_context, submodules,
  root_merge_policy, attachments, base_ref, bead_cwd, branch, implements_beads,
  retry_at, escalation_session_id, auto_gate, agent_overrides, budget_set, budget_usd,
  node_overrides, policy_override, archived_at, archived_by, ci_pipeline_ref,
  current_step, materialized_chain, run_chain, stop_kind, queued_request, created_at,
  updated_at)
SELECT id, bead_id, title, description, repo, chain_template, chain_definition,
       current_node_id, status, pending_steer_context, submodules, root_merge_policy,
       attachments, base_ref, bead_cwd, branch, implements_beads, retry_at,
       escalation_session_id, auto_gate, agent_overrides, budget_set, budget_usd,
       node_overrides, policy_override, archived_at, archived_by, ci_pipeline_ref,
       current_step, materialized_chain, run_chain, stop_kind, queued_request, created_at,
       updated_at
  FROM work_items""",
        "DROP TABLE work_items",
        "ALTER TABLE work_items_new RENAME TO work_items",
        _MIGRATION_44_STOP_KIND_CLEAR_TRIGGER,
    ],
    # A session's id is unique only within its work item (`store.new_session_id`):
    # the key becomes (work_item_id, id). SQLite cannot alter a key, so the table
    # is rebuilt from literal text, as migration 26 did. Every row keeps its id,
    # its 32-character one included, and its `rowid`, which readers order by
    # (`escalate`, `worker.reattach`). Nothing references this table by a foreign
    # key and it has no trigger; its one index is recreated, beside the new one on
    # `id` alone.
    54: [
        """CREATE TABLE worker_sessions_new (
  id             TEXT NOT NULL,
  work_item_id   TEXT NOT NULL REFERENCES work_items(id),
  node_id        TEXT NOT NULL,
  hook_point     TEXT NOT NULL,
  pid            INTEGER,
  pid_start_time REAL,
  log_path       TEXT NOT NULL,
  result_path    TEXT NOT NULL,
  status         TEXT NOT NULL CHECK (status IN
                   ('pending', 'running', 'done', 'failed', 'capped_out', 'paused', 'unknown',
                    'done_with_concerns', 'needs_context', 'rate_limited', 'config_error',
                    'waiting', 'conflict', 'infra', 'infra_stop')),
  attempt        INTEGER NOT NULL DEFAULT 1,
  thread         INTEGER NOT NULL DEFAULT 1,
  session_summary_ref TEXT,
  created_at     TEXT NOT NULL,
  started_at     TEXT,
  round          INTEGER NOT NULL DEFAULT 0,
  model          TEXT,
  tokens_in      INTEGER,
  tokens_out     INTEGER,
  tokens_cache_write INTEGER,
  tokens_cache_read  INTEGER,
  cost_usd       REAL,
  wall_ms        INTEGER,
  exited_at      TEXT,
  head_sha       TEXT,
  command        TEXT,
  harness        TEXT,
  cost_estimated INTEGER NOT NULL DEFAULT 0,
  sandbox        TEXT,
  egress         TEXT,
  repository     TEXT,
  PRIMARY KEY (work_item_id, id)
)""",
        """INSERT INTO worker_sessions_new (rowid, id, work_item_id, node_id, hook_point, pid,
  pid_start_time, log_path, result_path, status, attempt, thread, session_summary_ref,
  created_at, started_at, round, model, tokens_in, tokens_out, tokens_cache_write,
  tokens_cache_read, cost_usd, wall_ms, exited_at, head_sha, command, harness,
  cost_estimated, sandbox, egress, repository)
SELECT rowid, id, work_item_id, node_id, hook_point, pid, pid_start_time, log_path,
       result_path, status, attempt, thread, session_summary_ref, created_at, started_at,
       round, model, tokens_in, tokens_out, tokens_cache_write, tokens_cache_read, cost_usd,
       wall_ms, exited_at, head_sha, command, harness, cost_estimated, sandbox, egress,
       repository
  FROM worker_sessions ORDER BY rowid""",
        "DROP TABLE worker_sessions",
        "ALTER TABLE worker_sessions_new RENAME TO worker_sessions",
        "CREATE INDEX idx_worker_sessions_status ON worker_sessions(status)",
        "CREATE INDEX idx_worker_sessions_id ON worker_sessions(id)",
    ],
    # `merge_rejected` joins the worker_sessions status CHECK: the forge's merge
    # queue or train dropped an approved merge request. The same literal rebuild as
    # 54; every row keeps its `rowid` and both indexes are recreated.
    55: [
        """CREATE TABLE worker_sessions_new (
  id             TEXT NOT NULL,
  work_item_id   TEXT NOT NULL REFERENCES work_items(id),
  node_id        TEXT NOT NULL,
  hook_point     TEXT NOT NULL,
  pid            INTEGER,
  pid_start_time REAL,
  log_path       TEXT NOT NULL,
  result_path    TEXT NOT NULL,
  status         TEXT NOT NULL CHECK (status IN
                   ('pending', 'running', 'done', 'failed', 'capped_out', 'paused', 'unknown',
                    'done_with_concerns', 'needs_context', 'rate_limited', 'config_error',
                    'waiting', 'conflict', 'infra', 'infra_stop', 'merge_rejected')),
  attempt        INTEGER NOT NULL DEFAULT 1,
  thread         INTEGER NOT NULL DEFAULT 1,
  session_summary_ref TEXT,
  created_at     TEXT NOT NULL,
  started_at     TEXT,
  round          INTEGER NOT NULL DEFAULT 0,
  model          TEXT,
  tokens_in      INTEGER,
  tokens_out     INTEGER,
  tokens_cache_write INTEGER,
  tokens_cache_read  INTEGER,
  cost_usd       REAL,
  wall_ms        INTEGER,
  exited_at      TEXT,
  head_sha       TEXT,
  command        TEXT,
  harness        TEXT,
  cost_estimated INTEGER NOT NULL DEFAULT 0,
  sandbox        TEXT,
  egress         TEXT,
  repository     TEXT,
  PRIMARY KEY (work_item_id, id)
)""",
        """INSERT INTO worker_sessions_new (rowid, id, work_item_id, node_id, hook_point, pid,
  pid_start_time, log_path, result_path, status, attempt, thread, session_summary_ref,
  created_at, started_at, round, model, tokens_in, tokens_out, tokens_cache_write,
  tokens_cache_read, cost_usd, wall_ms, exited_at, head_sha, command, harness,
  cost_estimated, sandbox, egress, repository)
SELECT rowid, id, work_item_id, node_id, hook_point, pid, pid_start_time, log_path,
       result_path, status, attempt, thread, session_summary_ref, created_at, started_at,
       round, model, tokens_in, tokens_out, tokens_cache_write, tokens_cache_read, cost_usd,
       wall_ms, exited_at, head_sha, command, harness, cost_estimated, sandbox, egress,
       repository
  FROM worker_sessions ORDER BY rowid""",
        "DROP TABLE worker_sessions",
        "ALTER TABLE worker_sessions_new RENAME TO worker_sessions",
        "CREATE INDEX idx_worker_sessions_status ON worker_sessions(status)",
        "CREATE INDEX idx_worker_sessions_id ON worker_sessions(id)",
    ],
    # The machine a remote step ran on (remote workers): NULL is the server itself.
    56: ["ALTER TABLE worker_sessions ADD COLUMN runner TEXT"],
    # One-off chains: an item filed with its own chain, approved before it runs.
    57: [
        "ALTER TABLE work_items ADD COLUMN one_off_chain TEXT",
        "ALTER TABLE work_items ADD COLUMN one_off_approval TEXT",
        "ALTER TABLE work_items ADD COLUMN one_off_pending INTEGER NOT NULL DEFAULT 0",
        _MIGRATION_57_ONE_OFF_REOPEN_TRIGGER,
    ],
    # The forge account and backend an item started with, by mount: JSON, NULL = none pinned.
    58: ["ALTER TABLE work_items ADD COLUMN forge_pins TEXT"],
    # Slice groups: children of a forked plan, and the parent's group state.
    59: [
        "ALTER TABLE work_items ADD COLUMN parent_id TEXT",
        "ALTER TABLE work_items ADD COLUMN slice_generation INTEGER",
        "ALTER TABLE work_items ADD COLUMN slice_key INTEGER",
        "ALTER TABLE work_items ADD COLUMN docs_commit TEXT",
        "ALTER TABLE work_items ADD COLUMN pinned_head TEXT",
        "ALTER TABLE work_items ADD COLUMN group_state TEXT",
        "ALTER TABLE work_items ADD COLUMN paused_by_parent INTEGER NOT NULL DEFAULT 0",
        "CREATE UNIQUE INDEX idx_work_items_slice "
        "ON work_items(parent_id, slice_generation, slice_key) WHERE parent_id IS NOT NULL",
    ],
    # The open measurement of a node whose fix loop starts early: JSON, NULL = none open.
    60: ["ALTER TABLE work_items ADD COLUMN measurement TEXT"],
    # A person's takeover of an item's agent session: the lock on the item, and the
    # CLI session a takeover left on the paused worker row.
    61: [
        "ALTER TABLE work_items ADD COLUMN takeover_pid INTEGER",
        "ALTER TABLE work_items ADD COLUMN takeover_pid_start REAL",
        "ALTER TABLE work_items ADD COLUMN takeover_session_id TEXT",
        "ALTER TABLE work_items ADD COLUMN takeover_resumed_from TEXT",
        "ALTER TABLE work_items ADD COLUMN takeover_branch TEXT",
        "ALTER TABLE work_items ADD COLUMN takeover_tip TEXT",
        "ALTER TABLE work_items ADD COLUMN takeover_started_at TEXT",
        "ALTER TABLE worker_sessions ADD COLUMN cli_session_id TEXT",
    ],
    # Whether a session ran on an ACP agent: unknown ACP spend is counted off this, so removing
    # or renaming the harness later cannot turn it into $0.
    62: ["ALTER TABLE worker_sessions ADD COLUMN acp INTEGER NOT NULL DEFAULT 0"],
    # What a takeover on an agent that can't fork needs, and the agent's own process, so a
    # worker can't resume a session an orphaned agent is still writing.
    63: [
        "ALTER TABLE work_items ADD COLUMN takeover_provider_id TEXT",
        "ALTER TABLE work_items ADD COLUMN takeover_in_place INTEGER",
        "ALTER TABLE work_items ADD COLUMN takeover_agent_starting INTEGER",
        "ALTER TABLE work_items ADD COLUMN takeover_agent_pid INTEGER",
        "ALTER TABLE work_items ADD COLUMN takeover_agent_pid_start REAL",
    ],
}

# Two branches picking the same migration key merges as a silent last-write-wins
# dict literal, not a git conflict -- nothing forces the numbers apart (Kraft-cd47
# collided with the `implements_beads` migration this way; git happened to flag it
# because both edits touched the same line, but a different line split wouldn't
# have). Catch a gap or a duplicate at import time instead of at some future
# upgrader's runtime KeyError.
assert sorted(_MIGRATIONS) == list(range(min(_MIGRATIONS), SCHEMA_VERSION)), (
    "_MIGRATIONS keys must be contiguous, one per version, up to SCHEMA_VERSION - 1"
)


def _connect(path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    # PRAGMAs run as individual statements (not DML) so they don't open a txn.
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def _backup_before_migrating(conn: sqlite3.Connection, version: int) -> None:
    """Copy the database to `<name>.pre-v<SCHEMA_VERSION>-<time>` before a
    migration raises its schema, so going back to the release that wrote it
    needs no backup of the operator's own: a migration is one way, and the
    older code refuses the result ("newer than code").

    Every migration writes a fresh copy, never reusing an earlier one: after
    an upgrade, a rollback that restored a copy, more work and a second
    upgrade, only the second copy holds that work. The timestamp matches the
    templates' `pre-v1-<time>` backup.

    `VACUUM INTO` writes a consistent snapshot through this connection,
    whatever the WAL holds, and the copy is a single file with nothing to
    checkpoint. It goes to a temporary name first, so a crash part way never
    leaves a half-written file under the real one. A failed copy stops the
    migration, which leaves the database as it was."""
    path = conn.execute("PRAGMA database_list").fetchone()["file"]
    if not path:
        return  # an in-memory database has nothing to copy
    path = Path(path)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = path.with_name(f"{path.name}.pre-v{SCHEMA_VERSION}-{stamp}")
    n = 1
    while backup.exists():  # two migrations in one second: never overwrite
        n += 1
        backup = path.with_name(f"{path.name}.pre-v{SCHEMA_VERSION}-{stamp}-{n}")
    partial = backup.with_name(backup.name + ".partial")
    try:
        partial.unlink(missing_ok=True)
        # 0600 like the database itself; VACUUM INTO accepts an empty file.
        partial.touch(mode=0o600)
        conn.execute("VACUUM INTO ?", (str(partial),))
        partial.replace(backup)
    except (OSError, sqlite3.Error) as exc:
        partial.unlink(missing_ok=True)
        size = sum(
            f.stat().st_size for f in (path, path.with_name(path.name + "-wal")) if f.exists()
        )
        raise RuntimeError(
            f"could not back up the database to {backup} before migrating it from schema "
            f"v{version} to v{SCHEMA_VERSION}: {exc}. The database is unchanged. The copy "
            f"needs about {max(1, -(-size // 1_000_000))} MB free beside it; free that and "
            "start again"
        ) from exc
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    logger.warning(
        "database schema v%d -> v%d: backed up the old database to %s",
        version,
        SCHEMA_VERSION,
        backup,
    )


def migrate(conn: sqlite3.Connection) -> None:
    (version,) = conn.execute("PRAGMA user_version").fetchone()
    if version == SCHEMA_VERSION:
        return
    if version > SCHEMA_VERSION:
        raise RuntimeError(f"database schema v{version} is newer than code v{SCHEMA_VERSION}")
    if version != 0:
        _backup_before_migrating(conn, version)
        # Forward-only migration: apply each version step's statements, bump
        # user_version after each, all-or-nothing.
        #
        # Foreign keys go off for the duration: a step that rebuilds a table
        # (v4's work_items) drops and renames it, and `events.work_item_id`
        # references it. This is the documented 12-step rebuild, and the pragma
        # is a no-op inside a transaction, so it has to be set out here.
        conn.execute("PRAGMA foreign_keys = OFF")
        try:
            conn.execute("BEGIN")
            for v in range(version, SCHEMA_VERSION):
                for stmt in _MIGRATIONS[v]:
                    conn.execute(stmt)
                conn.execute(f"PRAGMA user_version = {v + 1}")
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.execute("PRAGMA foreign_keys = ON")
        return
    # Explicit transaction: sqlite3 with isolation_level='' does NOT auto-open txns for DDL.
    # Must BEGIN explicitly to ensure all DDL + user_version bump commit atomically or not at all.
    try:
        conn.execute("BEGIN")
        # ponytail: naive ';' split — safe, the schema has no embedded semicolons
        for stmt in (s.strip() for s in SCHEMA_SQL.split(";")):
            if stmt:
                conn.execute(stmt)
        for stmt in _RUN_FORK_TRIGGERS:
            conn.execute(stmt)
        conn.execute(_WORK_ITEMS_STOP_KIND_CLEAR_TRIGGER)
        conn.execute(_WORK_ITEMS_ONE_OFF_REOPEN_TRIGGER)
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


class Database:
    def __init__(
        self,
        writer: sqlite3.Connection,
        reader: sqlite3.Connection,
        *,
        on_commit: Callable[[], None] | None = None,
    ) -> None:
        self._writer = writer
        self._reader = reader
        self._on_commit = on_commit
        self._queue: asyncio.Queue = asyncio.Queue()
        self._task: asyncio.Task | None = None

    def set_on_commit(self, cb: Callable[[], None] | None) -> None:
        self._on_commit = cb

    @classmethod
    async def open(
        cls, path: str | Path, *, on_commit: Callable[[], None] | None = None
    ) -> Database:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        # 0600 on creation; SQLite gives the -wal and -shm files the same mode.
        path.touch(mode=0o600, exist_ok=True)
        writer = _connect(path)
        migrate(writer)
        reader = _connect(path)
        self = cls(writer, reader, on_commit=on_commit)
        self._task = asyncio.create_task(self._run())
        return self

    async def _run(self) -> None:
        while True:
            item = await self._queue.get()
            try:
                if item is _STOP:
                    return
                fn, fut = item
                try:
                    result = fn(self._writer)
                    self._writer.commit()
                except BaseException as exc:  # noqa: BLE001 - re-raised to caller
                    # Inform the caller FIRST: if rollback() itself raises, the
                    # exception escaping _run kills the writer task and wedges
                    # every pending/future write(). A failed rollback still
                    # propagates (dirty txn must not be silently committed by
                    # the next write), but only after the caller has its result.
                    if not fut.done():
                        fut.set_exception(exc)
                    self._writer.rollback()
                else:
                    if not fut.done():
                        fut.set_result(result)
                    if self._on_commit is not None:
                        try:
                            self._on_commit()
                        except Exception:
                            logger.exception("on_commit listener raised")
            finally:
                self._queue.task_done()

    async def write(self, fn: Callable[[sqlite3.Connection], T]) -> T:
        if self._task is None or self._task.done():
            raise RuntimeError("db writer is not running")
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        await self._queue.put((fn, fut))
        return await fut

    def read(self, fn: Callable[[sqlite3.Connection], T]) -> T:
        # SELECT-only work leaves no Python-level txn to roll back; the read
        # snapshot is actually released when CPython finalizes the temp cursor.
        # Keep this call anyway: harmless, and correct if a read fn does DML.
        self._reader.rollback()
        return fn(self._reader)

    async def close(self) -> None:
        await self._queue.put(_STOP)
        try:
            if self._task is not None:
                await self._task
        finally:
            # the writer task can die on a raising rollback; still release both
            self._writer.close()
            self._reader.close()
