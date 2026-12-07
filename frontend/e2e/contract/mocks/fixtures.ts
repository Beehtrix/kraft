/**
 * Deterministic API fixtures for the UI contract. Shapes follow
 * frontend/src/types/*.ts. Every case in `STATES` is reachable here in
 * milliseconds, each carrying the server's display_status and stop — no
 * orchestrator, no fake agent.
 *
 * Variants:
 *   default — realistic data, one item per state, medium titles
 *   long    — long titles/descriptions/paths, 12 repos, 40-node timelines,
 *             600-line logs, 40-file diffs, unbreakable hash tokens
 *   many    — 60 board rows
 *   empty   — fresh install: no items, no repos
 */

export type Variant = "default" | "long" | "many" | "empty";

type DisplayState =
  | "running" | "rate_limited" | "waiting" | "not_started" | "paused" | "gate"
  | "capped" | "budget" | "question" | "escalating" | "escalated" | "done"
  | "abandoned" | "archived";

export const STATES: DisplayState[] = [
  "running", "rate_limited", "waiting", "not_started", "paused", "gate", "capped",
  "budget", "question", "escalating", "escalated", "done", "abandoned", "archived",
];

import { buildNgBoard } from "./ngBoard";
import type { EventType } from "../../../src/types/vocab.generated";
import type { GateRound } from "../../../src/types";
import { buildNgItem, NG_NOW, NG_SCENARIOS } from "./ngItems";
import { ago, agoPy } from "./clock";
import { agentRun, isAgentSession, runningS, runOutput, scopeRunsOf, type Run } from "./taskKinds";
import { changedFiles, contentDiff, docBody, gateTitle, isDocsPath, isLate, isTest, itemDocs, mrOf, statusOf, symbolOf, type Content } from "./ngContent";

/* ── ids & time ──────────────────────────────────────────────────────────── */

/** 32-hex ids like the real ones (c7446dca30d840a8a69977c6649a7b11). */
export function hex(seed: number): string {
  let s = "";
  let x = (seed * 2654435761) >>> 0;
  while (s.length < 32) {
    x = (x ^ (x << 13)) >>> 0; x = (x ^ (x >>> 17)) >>> 0; x = (x ^ (x << 5)) >>> 0;
    s += x.toString(16).padStart(8, "0");
  }
  return s.slice(0, 32);
}

export const T0 = Date.parse("2026-09-13T08:00:00Z");
export const t = (minutes: number) => new Date(T0 + minutes * 60_000).toISOString();
/** Relative to the instant the suite freezes the page clock at (NG_NOW), for "next check in 4m" style fields. Read at call time: ngItems and this module import each other. */
const fromNow = (minutes: number) => new Date(Date.parse(NG_NOW) + minutes * 60_000).toISOString();

/* ── repos ───────────────────────────────────────────────────────────────── */

const REPO_PATHS = [
  "/Users/dev/code/kraft",
  "/Users/dev/code/kraft-plugins",
  "/Users/dev/code/acme-billing-platform",
];
const LONG_REPO_PATHS = [
  ...REPO_PATHS,
  "/Volumes/Work/clients/acme-corporation/monorepo/services/payment-reconciliation-service",
  "/Users/dev/code/a-repository-with-an-unreasonably-long-name-that-should-ellipsize-somewhere",
  "/home/ci/workspace/infra-terraform-modules",
  "/home/ci/workspace/infra-kubernetes-manifests",
  "/Users/dev/code/mobile-ios",
  "/Users/dev/code/mobile-android",
  "/Users/dev/code/design-system-web",
  "/Users/dev/code/docs-site",
  "/Users/dev/code/data-pipelines-airflow",
];

export function repo(path: string, i: number, long = false) {
  const name = path.split("/").pop()!;
  return {
    path, name,
    default_chain: i % 3 === 2 ? "quick-task" : "default",
    test_command: i % 4 === 3 ? null : long ? "uv run pytest -q tests/ --maxfail=1 --disable-warnings -p no:cacheprovider" : "uv run pytest -q",
    test_scopes: long && i % 2 === 0 ? [{ paths: ["frontend/**"], command: "cd frontend && npm test -- --run" }] : null,
    forge: i % 2 === 0 ? "gitlab" : "github",
    forge_account: i === 0 ? "shared-gl" : null,
    project: long ? `acme-corporation/platform-engineering/${name}` : `acme/${name}`,
    enabled: i % 5 !== 4,
    models: i === 1 ? { claude: "claude-opus-4-1" } : {},
    deny_tools: i === 0 ? ["WebFetch", "Bash(rm -rf*)"] : [],
    steering: i === 0 ? ["house-style", "commit-messages"] : [],
    allow_cross_repo: i === 2,
    // The rest of a `repos.yaml` entry, at config.RepoEntry's defaults, with a setup command so none warns.
    setup_command: "uv sync", managed: true, ci_checks: true, automated_review: null, sandbox: null, policy: null, intent_dir: null,
    areas: {}, env: {}, env_passthrough: [], local_files: [], carry: [], library_auto_update: false, post_merge_publish_jobs: [], worktrees: true,
    submodules: long && i === 0
      ? [
          { path: "vendor/kraft-lite", enabled: true, test_command: "pytest -q", chain_override: null },
          { path: "vendor/some-deeply/nested/submodule/path/that-is-long", enabled: false, test_command: null, chain_override: "quick-task" },
        ]
      : [],
  };
}

/* ── chains ──────────────────────────────────────────────────────────────── */

const HOOK: Record<string, string> = {
  spec: "on.spec.requested", plan: "on.plan.requested", implement: "on.implementation.start",
  verify: "on.test.run", review: "on.review.requested", pre_mr_rebase: "on.mr.rebase",
  open_mr: "on.mr.open", ci_poll: "on.ci.poll",
};

const DEFAULT_NODES = [
  { id: "spec", tasks: ["on.spec.requested"], gate_after: "spec_approval", reject_to: null },
  { id: "plan", tasks: ["on.plan.requested"], gate_after: "plan_approval", reject_to: "spec" },
  { id: "implement", tasks: ["on.implementation.start"], gate_after: null, fix_loop: "verify_fix_loop" },
  { id: "verify", tasks: ["on.test.run", "on.lint.run"], gate_after: null, on_failure: ["on.test.fix"] },
  { id: "review", tasks: ["on.review.requested"], gate_after: "code_review", auto_escalate: true, reject_to: "implement" },
  { id: "pre_mr_rebase", tasks: ["on.mr.rebase"], gate_after: null },
  { id: "open_mr", tasks: ["on.mr.open"], gate_after: "human_review_approval" },
  { id: "ci_poll", tasks: ["on.ci.poll"], gate_after: null },
];
const QUICK_NODES = [
  { id: "implement", tasks: ["on.implementation.start"], gate_after: null, fix_loop: "verify_fix_loop" },
  { id: "verify", tasks: ["on.test.run"], gate_after: null },
  { id: "open_mr", tasks: ["on.mr.open"], gate_after: null },
];

/* ── titles ──────────────────────────────────────────────────────────────── */

const TITLES: Record<DisplayState, string> = {
  running: "Reuse what we measured in the fix loop",
  rate_limited: "Add retry budget to the CI poller",
  waiting: "Wait for the rebase pipeline before opening the MR",
  not_started: "Migrate the settings store to SQLite",
  paused: "Investigate the flaky import test",
  gate: "Design the caching layer for document search",
  capped: "Rewrite the YAML parser without pyyaml",
  budget: "Backfill analytics for archived items",
  question: "Rename beads → tickets across the CLI",
  escalating: "Fix the peek overlay squeezing board rows",
  escalated: "Deduplicate findings across fix cycles",
  done: "Fix add() so the tests pass",
  abandoned: "Spike: replace zustand with plain context",
  archived: "Ship the segmented progress bar",
};
const LONG_TITLES: Record<DisplayState, string> = {
  running: "Reuse what we measured: carry findings_measured from the verify node into the fix loop's system prompt instead of re-running every plugin on each cycle, and surface the delta on the gate card",
  rate_limited: "Add a retry budget to the CI poller so a pipeline that flaps between pending and running for 40 minutes does not page a human every time the rate limit resets",
  waiting: "Wait for the pre_mr_rebase pipeline to settle before open_mr runs — currently the MR opens against a SHA that is already superseded by the rebase commit",
  not_started: "Migrate the settings store from a hand-rolled JSON file to SQLite (WAL mode) so concurrent writers from the CLI and the daemon stop clobbering each other",
  paused: "Investigate the flaky import test in tests/test_index_ingest.py::test_ingest_dedupes_identical_chunks_across_repos — fails ~1 in 12 runs on CI only",
  gate: "Design the caching layer for document search: embedding cache keyed by (repo, path, blob_sha), invalidation on git_scan, and a size cap with LRU eviction",
  capped: "Rewrite the YAML parser without pyyaml: preserve key order, comments, and the anchors default.yaml relies on, while keeping templates.py's error messages byte-identical",
  budget: "Backfill analytics for archived items created before the usage rollup existed (c7446dca30d840a8a69977c6649a7b11 and ~340 siblings) without double counting",
  question: "Rename beads → tickets across the CLI, the MCP surface, and every docstring — but keep the `bd` shell-out and the on-disk .beads/ directory untouched",
  escalating: "Fix the peek overlay squeezing board rows at 1100px: the peek must overlay, rows must not move, and the scrim must not swallow the sidebar toggle",
  escalated: "Deduplicate findings across fix cycles so a finding the judge already downgraded in cycle 1 does not re-enter the loop as critical in cycle 3",
  done: "Fix add() so the tests pass",
  abandoned: "Spike: replace zustand with plain React context and measure the re-render cost on a 400-row board",
  archived: "Ship the segmented progress bar on the board row, the peek, the item hero, the stage-graph pill, search results, and the phone stage list",
};

export const LONG_DESCRIPTION = `## Context

The verify node already produces a \`findings_measured\` event with every finding at every severity. The fix loop then re-runs **every** plugin on each cycle, which costs ~$0.40 and 3 minutes per cycle on \`acme-billing-platform\`.

## What to change

1. Read the last \`findings_measured\` for the node before dispatching the fix agent.
2. Put the *unresolved* findings (by \`file:line:message\` identity) at the top of the system prompt.
3. Re-run only the plugins that reported a finding — \`on.lint.run\` and \`on.test.run\` stay unconditional.

## Out of scope

- Changing the judge's stop_downgrade rules (see Kraft-a4js).
- Anything in \`frontend/\` beyond the gate card's deferred-findings line.

Related: \`.engineering/specs/2026-09-12-reuse-what-we-measured.md\`, session \`b06bc30ddb55460eb61908b2e0447978\`.`;

/* ── builders ────────────────────────────────────────────────────────────── */

type Ev = { seq: number; work_item_id: string; type: EventType; payload: Record<string, unknown>; node_id?: string | null; created_at: string };

export interface ItemBundle {
  item: any;
  sessions: any[];
  events: Ev[];
  logs: Record<string, any[]>;
  /** GET /work-items/{id}/threads (ux2-W5's gate pane). */
  threads?: any[];
  /** Bead ids the item names: what GET /work-items/{id}/cancel-preview lists under `beads` (Mark complete's "beads" row). */
  beads?: string[];
  /** The reviews submitted on the item (`reviews` rows): what `gateRoundsOf` puts in each round's `review`. */
  reviews?: any[];
  /** What the item is about (ngContent.ts): its brief, files and merge request. Only the default sample's board items carry it. */
  content?: Content;
}

/** The tasks whose agent hands work to sub-agents (Claude Code's Agent tool, `subagents.py`): the implementer, which the
 *  plan skill says can hand a plan's tasks to sub-agents (`src/kraft/skills/plan/SKILL.md`), and, though no skill asks
 *  them to, verification's repair and its code review, as an agent plausibly does. An author of a spec, plan, chain
 *  revision, brief or summary, a gate's reviewer, the judge and an escalation turn read a document or two and work alone. */
export const DELEGATES = new Set(["implementation.main.implement", "verification.fix_loop.main.repair", "verification.review.code_review"]);
/** The tasks that change the item's files; every other agent only reads them (a code review changes nothing,
 *  `src/kraft/skills/code-review/SKILL.md`). */
const EDITS = new Set(["implementation.main.implement", "verification.fix_loop.main.repair"]);
/** FNV-1a: a stable 32-bit number from a session id, which varies its log and sub-agents. */
const fnv = (s: string) => [...s].reduce((h, c) => Math.imul(h ^ c.charCodeAt(0), 0x01000193) >>> 0, 0x811c9dc5);

/** An agent session's log on an item with content (ngContent.ts): what `logLines` writes, about the item's own files,
 *  and, for a task that delegates, sub-agents (one to three for the implementer, up to two for a repair or a review),
 *  each about one of them. A sub-agent writes as Claude Code's do: a line of its own, a tool call, a `task_progress`
 *  and, once done, a `task_notification` with its answer and usage, which `subagentList` reads as `subagents.Fold`
 *  does. While its session runs, the first is still at work. They run inside the session's `wall_ms` (while it runs,
 *  its task's usual one): together at most four fifths of it. */
function contentLog(sid: string, hook: string, c: Content, status: string, wall_ms?: number): any[] {
  const h = fnv(sid);
  const edits = EDITS.has(hook);
  const all = c.files.filter((f) => !isLate(f));
  const stOf = new Map(all.map((f) => [f[0], statusOf(f)]));
  // Before the implementer runs, a file it adds is not there to read.
  const early = /^(spec|plan|chain_revision)/.test(hook) && all.some((f) => !statusOf(f));
  const files = (early ? all.filter((f) => !statusOf(f)) : all).map(([p]) => p);
  const at = (k: number) => files[(h + k) % files.length];
  const test = files.find(isTest);
  const lines: any[] = [];
  const line = (src: string, text: string, more: Record<string, unknown> = {}) => lines.push({ n: lines.length + 1, t: t((lines.length + 1) / 10), src, text, ...more });
  const subs = DELEGATES.has(hook) ? Math.min(files.length, (hook === "implementation.main.implement" ? 1 : 0) + (h % 3)) : 0;
  const wall = wall_ms ?? agentRun(hook).wall_s * 1000;
  const why = edits ? " before I change it" : "";
  for (let i = 1; i <= 12; i++) {
    const f = at(i);
    const fn = symbolOf(f);
    const src = (["sys", "stdout", "agent", "tool"] as const)[i % 4];
    if (src === "sys") line(src, `[kraft] dispatch ${sid.slice(0, 8)} attempt 1 cwd=/Users/dev/.kraft/worktrees/${sid.slice(0, 12)}`);
    else if (src === "stdout") line(src, test ? `${test}::${symbolOf(test)} PASSED [ ${String(i * 8).padStart(3)}%]` : `${f}: 0 problems`);
    else if (src === "agent") line(src, isDocsPath(f) ? `Reading ${f} to see what the page says now${why}.` : `Reading ${f} to see what ${fn} does${why}.`);
    else if (edits) line(src, JSON.stringify({ type: "tool_use", name: "Edit", input: { file_path: f, old_string: `${fn}(value`, new_string: `${fn}(value, limit` } }), { summary: `Edit ${f}` });
    else line(src, JSON.stringify({ type: "tool_use", name: "Read", input: { file_path: f } }), { summary: `Read ${f}` });
    const k = i / 4 - 1;
    if (i % 4 !== 0 || k >= subs) continue;
    // A sub-agent after each of the first `subs` edits: its own file (code, then pages, then tests, then the rest such as
    // a manifest), and a question and answer that fit what the change does to that file.
    const code = (p: string) => /\.(py|tsx?|js)$/.test(p) && !isTest(p);
    const subjects = [...files.filter(code), ...files.filter(isDocsPath), ...files.filter(isTest), ...files.filter((p) => !code(p) && !isDocsPath(p) && !isTest(p))];
    const f2 = subjects[(h + k) % subjects.length], fn2 = symbolOf(f2), docs = isDocsPath(f2), st = stOf.get(f2);
    // Another of the change's files, there before it, of the same sort and as near as can be: what a sub-agent compares with.
    const pool = files.filter((q) => q !== f2 && !stOf.get(q) && !isTest(q) && isDocsPath(q) === docs);
    const sib = pool.find((q) => q.startsWith(f2.replace(/[^/]+$/, ""))) ?? pool[0];
    // The code a test covers: the change's file its name names.
    const tested = isTest(f2) ? files.find((q) => code(q) && f2.split("/").pop()!.replace(/^test_/, "").replace(/\.test(?=\.)/, "") === q.split("/").pop()) : undefined;
    const n = 2 + ((h >>> k) % 3);
    const link = docs ? "links to" : "imports";
    const [label, answer] =
      st === "new" ? (sib ? [`Check how ${sib} is ${docs ? "laid out" : "used"} before adding ${f2}`, `Found it in ${sib}: ${f2} can follow it; nothing ${link} ${f2} yet.`]
        : [`Find where ${f2} would be ${docs ? "linked from" : "imported"}`, `Found it: nothing ${link} ${f2} yet; ${n} places will.`])
      : st === "deleted" ? [`Find what still ${docs ? "links to" : "uses"} ${f2} before it goes`, `Found it: nothing outside this change still ${docs ? "links to" : "uses"} ${f2}.`]
      : isTest(f2) ? [`Check what ${f2} needs to cover${tested ? ` in ${tested}` : ""}`, `Found it in ${f2}: it needs a case for each of the ${n} paths ${tested ? `${symbolOf(tested)} takes` : "this change adds"}.`]
      : docs ? [`Find the pages that link to ${f2}`, `Found them: ${n} pages link to ${f2}, none by an anchor this change moves.`]
      : !code(f2) ? (sib ? [`Check what in ${sib} reads ${f2}`, `Found it in ${sib}: it reads ${f2} in ${n} places, and none reads a line this change moves.`]
        : [`Find what reads ${f2}`, `Found it: ${n} files read ${f2}, and none reads a line this change moves.`])
      : [[`Find who calls ${fn2} in ${f2}`, `Found it in ${f2}: ${fn2} has ${n} callers, all inside this change.`], [`Check what ${f2} must keep`, `Found it in ${f2}: ${fn2} keeps its signature for its callers; only its body changes.`], [`Find the tests that cover ${f2}`, `Found it in ${test ?? f2}: it covers ${fn2} only on the happy path.`]][k];
    const type = k === 1 ? "general-purpose" : "Explore";
    const id = `a${((h ^ Math.imul(k + 1, 0x9e3779b1)) >>> 0).toString(16).padStart(8, "0")}`;
    const tag = { agent: id, agent_label: label, agent_type: type };
    const usage = { total_tokens: 9_000 + ((h >>> (k * 5)) % 37) * 1_100, tool_uses: 3 + ((h >>> (k * 3 + 1)) % 9), duration_ms: Math.round(wall * (0.8 / subs) * (0.75 + ((h >>> (k * 4 + 2)) % 5) * 0.05)) };
    const tool = k === 1 ? "Read" : "Grep";
    // A search looks for its subject elsewhere, in another of the item's files where it has one; a test's, for what the
    // code it covers defines.
    const where = tool === "Read" ? f2 : tested ?? sib ?? files.find((q) => q !== f2) ?? f2;
    const pattern = docs ? f2.split("/").pop() : tested ? (tested.endsWith(".py") ? "^def " : "^export ") : fn2;
    const look = `Looking for ${docs ? "links to it" : tested ? `what ${tested} defines` : fn2} in ${where}.`;
    line("agent", look, { ...tag, summary: `↳ ${label}: ${look}` });
    line("tool", JSON.stringify({ type: "tool_use", name: tool, input: tool === "Read" ? { file_path: f2 } : { pattern, path: where } }), { ...tag, summary: `↳ ${label}: ${tool} ${where}` });
    line("sys", JSON.stringify({ type: "system", subtype: "task_progress", task_id: id, subagent_type: type, description: label, last_tool_name: tool, usage }), { ...tag, summary: `↳ ${label}: ${tool} · ${Math.round(usage.total_tokens / 1000)}k tokens · ${usage.tool_uses} tool uses` });
    if (status === "running" && k === 0) continue;
    line("sys", JSON.stringify({ type: "system", subtype: "task_notification", task_id: id, status: "completed", summary: answer, usage }), { ...tag, agent_status: "completed", summary: `↳ ${label}: completed: ${answer} · ${Math.round(usage.duration_ms / 1000)}s` });
  }
  return lines;
}

/** An agent session's log. `own`: the item's content and the session's task and status, for a log about the item's own
 *  files (`contentLog`); with no content, the shared sample's. */
export function logLines(sessionId: string, n: number, long: boolean, own?: { content?: Content; hook: string; status: string; wall_ms?: number }): any[] {
  if (own?.content) return contentLog(sessionId, own.hook, own.content, own.status, own.wall_ms);
  const out: any[] = [];
  const srcs = ["sys", "stdout", "agent", "tool"] as const;
  for (let i = 1; i <= n; i++) {
    const src = srcs[i % 4];
    let text =
      src === "sys" ? `[kraft] dispatch ${sessionId.slice(0, 8)} attempt 1 cwd=/Users/dev/.kraft/worktrees/${sessionId.slice(0, 12)}`
      : src === "stdout" ? `tests/test_index_ingest.py::test_ingest_dedupes_identical_chunks_across_repos PASSED [ ${String(i).padStart(3)}%]`
      : src === "agent" ? `Reading frontend/src/views/work_item/Inspector/Changes.tsx to see how the tree groups files before I touch the diff pane.`
      : `{"type":"tool_use","name":"Edit","input":{"file_path":"frontend/src/views/work_item/Inspector/Changes.tsx","old_string":"const rows = files.map(","new_string":"const rows = groupTree(files).map("}}`;
    if (long && i % 37 === 0) text = "x".repeat(600) + " " + "https://gitlab.example.com/acme-corporation/platform-engineering/payment-reconciliation-service/-/merge_requests/1842/diffs?commit_id=" + hex(i) + " " + "y".repeat(1200);
    // Some agent and tool rows are a sub-agent's: tagged, and prefixed as the server's `logs.summary` writes them.
    const sub = (src === "agent" || src === "tool") && (i % 8 === 2 || i % 8 === 3) ? { agent: "fa0001", agent_label: "Explore codebase", agent_type: "Explore" }
      : src === "agent" && i % 8 === 6 ? { agent: "fa0002", agent_label: "Review diff", agent_type: "general-purpose", agent_status: "completed" } : null;
    const summary = src === "tool" ? "Edit frontend/src/views/work_item/Inspector/Changes.tsx" : undefined;
    out.push({
      n: i, t: t(i / 10), src, text,
      ...(sub ? { ...sub, summary: `↳ ${sub.agent_label}: ${summary ?? "Reading Changes.tsx"}` } : summary ? { summary } : {}),
    });
  }
  return out;
}

/** The log of a task that is no agent's: the command it ran, then what that printed so far, as stdout. Nothing in it is a
 *  tool call or a sub-agent's line, so no sub-agent is listed for it (`subagentList`). `run` is what ran (`taskRun`), or
 *  none, and then the log says `label` and its status. */
export function commandLog(run: Run | string | null, status: string, label?: string, mr = mrOf("/Users/dev/code/kraft-plugins", 142).url): any[] {
  return runOutput(run, status, mr, label).map((text, i) => ({ n: i + 1, t: t((i + 1) / 10), src: "stdout", text }));
}

/** A session's log by what ran it: an agent's lines, or a command's output. */
export const sessionLog = (agent: boolean, run: Run | string | null, sid: string, n: number, long: boolean, status = "done", label?: string, mr?: string) =>
  agent ? logLines(sid, n, long) : commandLog(run, status, label, mr);

/** The sub-agents `lines` name, as the server's `/subagents` route lists them: the first runs while its session does. */
export function subagentList(lines: any[], status: string): any[] {
  const seen = new Map<string, any>();
  for (const l of lines) {
    if (!l.agent) continue;
    const running = status === "running" && (seen.size === 0 || seen.keys().next().value === l.agent);
    if (!seen.has(l.agent)) {
      const n = seen.size;
      seen.set(l.agent, {
        id: l.agent, tool_use_id: `toolu_${l.agent}`, description: l.agent_label, type: l.agent_type ?? null, depth: 1, status: running ? "running" : "completed",
        started_at: ago(71), ended_at: running ? null : ago(70.3), tokens: 31_000 + n * 7_000, tool_uses: 4 + n, duration_ms: 42_000,
        last_tool: "Grep", summary: running ? null : "Found the grouping code in Changes.tsx.",
      });
    }
    // A sub-agent's `task_progress` or `task_notification` line (`contentLog`'s; the sample's have none): its last tool,
    // its usage and, once it has finished, its answer.
    if (l.src !== "sys") continue;
    const e = seen.get(l.agent);
    const o = JSON.parse(l.text);
    Object.assign(e, { tokens: o.usage.total_tokens, tool_uses: o.usage.tool_uses, duration_ms: o.usage.duration_ms, last_tool: o.last_tool_name ?? e.last_tool });
    // One with no notification in an ended session's log was cut off (`Fold.entries`): a pause stopped it.
    if (!running) Object.assign(e, o.subtype === "task_notification"
      ? { status: "completed", summary: o.summary, ended_at: new Date(Date.parse(e.started_at) + e.duration_ms).toISOString() }
      : { status: "cut_off", summary: null, ended_at: null });
  }
  return [...seen.values()];
}

function buildItem(state: DisplayState, seed: number, variant: Variant): ItemBundle {
  const long = variant === "long";
  const id = hex(seed);
  const quick = ["done", "paused", "abandoned", "capped"].includes(state);
  const nodes = quick ? QUICK_NODES : DEFAULT_NODES;
  const repoPath = (long ? LONG_REPO_PATHS : REPO_PATHS)[seed % (long ? LONG_REPO_PATHS.length : REPO_PATHS.length)];
  const title = (long ? LONG_TITLES : TITLES)[state];

  // Where in the chain the item sits.
  const idx: Record<DisplayState, number> = {
    running: quick ? 0 : 2, rate_limited: 2, waiting: 7, not_started: -1, paused: 0, gate: 4,
    capped: 1, budget: 2, question: 2, escalating: 4, escalated: 4, done: nodes.length,
    abandoned: 1, archived: nodes.length,
  };
  const cur = idx[state];
  const currentNode = cur >= 0 && cur < nodes.length ? nodes[cur].id : null;

  const events: Ev[] = [];
  const sessions: any[] = [];
  const logs: Record<string, any[]> = {};
  let seq = 0;
  let m = 0;
  const ev = (type: EventType, payload: Record<string, unknown> = {}, dm = 1) => {
    m += dm;
    // Mirrors the server's own default (`events.append`, Kraft UI v2 · B13):
    // whichever of the payload's `node_id`/`node` keys is a string.
    const fromPayload = payload.node_id ?? payload.node;
    const node_id = typeof fromPayload === "string" ? fromPayload : null;
    events.push({ seq: ++seq, work_item_id: id, type, payload, node_id, created_at: t(m) });
  };
  const sess = (node: string, status: string, over: Record<string, unknown> = {}, hook = HOOK[node] ?? "on.task") => {
    const sid = hex(seed * 100 + sessions.length + 1);
    // The older samples carry no frozen chain: a test, merge request or CI hook is a command's, the rest an agent's.
    const model = hook.includes("test") || hook.includes("mr") || hook.includes("ci") ? null : "claude-opus-4-1";
    const used = model !== null && status !== "pending";
    const s = {
      id: sid, work_item_id: id, node_id: node, hook_point: hook, status, attempt: 1, round: 0,
      created_at: t(m), started_at: t(m + 0.2), exited_at: status === "running" || status === "pending" ? null : t(m + 6),
      tokens_in: used ? 48_210 + sessions.length * 7_311 : null,
      tokens_out: used ? 6_120 + sessions.length * 911 : null,
      cost_usd: used ? 0.41 + sessions.length * 0.17 : null,
      wall_ms: status === "running" || status === "pending" ? null : 6 * 60_000 + sessions.length * 13_000,
      model,
      head_sha: hex(seed + 500 + sessions.length).slice(0, 40),
      session_summary_ref: model !== null && (status === "done" || status === "done_with_concerns") ? `items/${id}/sessions/${sid}/out/summary.md` : null,
      ...over,
    };
    sessions.push(s);
    logs[sid] = sessionLog(model !== null, null, sid, long ? 600 : 40, long, status, hook.split(".").at(-1)!);
    return s;
  };

  ev("work_item_created", { title, repo: repoPath });
  ev("chain_loaded", { template_id: quick ? "quick-task" : "default", nodes: nodes.map((n) => n.id) });

  // Completed nodes before the current one.
  const upto = cur < 0 ? 0 : Math.min(cur, nodes.length);
  for (let i = 0; i < upto; i++) {
    const n = nodes[i];
    ev("node_started", { node_id: n.id });
    const s = sess(n.id, n.id === "review" && long ? "done_with_concerns" : "done");
    ev("worker_session_created", { session_id: s.id, hook_point: s.hook_point, node_id: n.id }, 0.1);
    ev("worker_session_started", { session_id: s.id, node_id: n.id }, 0.2);
    if (n.id === "implement") {
      const total = long ? 40 : 6;
      const shown = long ? 40 : 6;
      for (let k = 1; k <= shown; k++) ev("plan_progress", { node_id: n.id, task: k, total, title: long ? `Task ${k}: ${LONG_TITLES.running.slice(0, 70)}` : ["Read the verify contract", "Thread findings into the prompt", "Skip clean plugins", "Update gate card", "Tests", "Docs"][k - 1] }, 1.5);
    }
    if (n.id === "verify") {
      ev("findings_measured", { node_id: n.id, findings: [
        { severity: "important", message: "Unused import `Optional` in kraft/executor/fix_loop.py", file: "kraft/executor/fix_loop.py", line: 4, source_plugin: "ruff" },
        { severity: "minor", message: "Line too long (131 > 120)", file: "kraft/executor/fix_loop.py", line: 88, source_plugin: "ruff" },
        { severity: "critical", message: "test_fix_loop_carries_findings fails: AssertionError", file: "tests/test_fix_loop.py", line: 212, source_plugin: "pytest" },
      ] }, 2);
      ev("fix_cycle_started", { node_id: n.id, cycle: 1, failed_tasks: ["on.test.run"] }, 0.5);
      const f = sess("implement", "done", { round: 1 });
      ev("worker_session_created", { session_id: f.id, hook_point: f.hook_point, node_id: "implement" }, 0.1);
      ev("worker_session_exited", { session_id: f.id, node_id: "implement", status: "done", wall_ms: 402_000 }, 6);
      ev("judge_verdict", { node_id: n.id, verdict: "continue", reasoning: "one critical remains; retrying" }, 0.3);
    }
    ev("worker_session_exited", { session_id: s.id, node_id: n.id, status: s.status, wall_ms: 6 * 60_000, ...(s.status === "done_with_concerns" ? { concerns: "the auto_escalate reviewer disagreed with the plan's scope" } : {}) }, 6);
    if (n.gate_after && i < upto) {
      ev("gate_requested", { node_id: n.id, gate: n.gate_after, artifact: `.engineering/${n.id}s/2026-09-12-${title.toLowerCase().replace(/[^a-z0-9]+/g, "-").slice(0, 48)}.md` }, 0.2);
      if (long && n.id === "plan") ev("gate_rejected", { node_id: n.id, gate: n.gate_after, note: "The plan skips the invalidation story. Add a section on what happens when git_scan sees a blob_sha change mid-query." }, 30);
      ev("gate_approved", { node_id: n.id, gate: n.gate_after }, long ? 45 : 12);
    }
    ev("node_completed", { node_id: n.id }, 0.2);
  }

  // The current node.
  let item: any = {
    id, title, repo: repoPath,
    description: long ? LONG_DESCRIPTION : seed % 2 === 0 ? "Carry the verify node's findings into the fix agent's prompt instead of re-running every plugin per cycle." : null,
    status: "active",
    chain_template: quick ? "quick-task" : "default",
    one_off: null,
    chain_definition: { template_id: quick ? "quick-task" : "default", nodes },
    current_node_id: currentNode,
    bead_id: `kraft-${hex(seed + 9).slice(0, 4)}`,
    created_at: t(0), updated_at: t(m),
    auto_gate: seed % 3 === 0,
    pending_gate: null, gate_artifact: null,
    steerable: true,
    node_overrides: long ? { review: { auto_escalate: false } } : {},
    node_overrides_count: long ? 1 : 0,
    budget_cap: {
      cap_usd: long ? 25 : 5,
      source: long ? "item" : "policy",
      spent_usd: 2.41,
      daily: { spent_usd: 8.3, cap_usd: 50 },
    },
    root_merge_policy: "bump",
    worktree_path: `/Users/dev/.kraft/worktrees/${id.slice(0, 12)}`,
    head_sha: hex(seed + 77).slice(0, 40),
    repos: long ? [
      { repo: repoPath, path: repoPath, role: "root", merge_rank: 0, state: "clean" },
      ...LONG_REPO_PATHS.slice(3, 3 + 11).map((p, i) => ({ repo: p, path: `${repoPath}/vendor/${p.split("/").pop()}`, role: "submodule", merge_rank: i + 1, state: i % 3 === 0 ? "dirty" : "clean" })),
    ] : [],
    attachments: long ? [{ kind: "spec", path: ".engineering/specs/2026-09-12-reuse-what-we-measured.md" }] : [],
    mr_ref: null, progress: null, rate_limit: null,
    // Kraft UI v2 · B1, hand-derived per case below (`board.display_status`'s
    // rules): the UI's board groups, badges and buttons read these two.
    display_status: "running", stop: null,
    // Set only while a person holds its session (`board._takeover`); ngBoard.ts's taken-over row does.
    takeover: null,
    // Kraft UI v2 · B13: the item page's chain pane reads these.
    summary: {
      nodes_done: Math.max(cur, 0),
      nodes_total: nodes.length,
      gates_passed: nodes.slice(0, Math.max(cur, 0)).filter((n) => n.gate_after === n.id).length,
      step: null,
    },
  };

  const startCurrent = (status: string) => {
    ev("node_started", { node_id: currentNode });
    const s = sess(currentNode!, status);
    ev("worker_session_created", { session_id: s.id, hook_point: s.hook_point, node_id: currentNode }, 0.1);
    if (status !== "pending") ev("worker_session_started", { session_id: s.id, node_id: currentNode }, 0.2);
    return s;
  };
  /** `stop` (B.3): the detail shape, hand-built to match whichever
   *  `work_item_needs_human`/`work_item_waiting`/`work_item_rate_limited`
   *  event the case below already emits. */
  const mkStop = (kind: string, extra: Record<string, unknown> = {}) => ({
    kind,
    node: currentNode,
    task: currentNode ? (HOOK[currentNode] ?? null) : null,
    attempt: 1,
    resume_at: null,
    reason: null,
    facts: {},
    ...extra,
  });
  const progress = (c: number, total: number) => ({
    current: c, total, title: long ? LONG_TITLES.running.slice(0, 90) : "Thread findings into the prompt",
    tasks: Array.from({ length: total }, (_, i) => ({ n: i + 1, title: long ? `Task ${i + 1}: ${LONG_TITLES.gate.slice(0, 60)}` : `Task ${i + 1}`, state: i + 1 < c ? "done" : i + 1 === c ? "current" : "pending" })),
  });

  switch (state) {
    case "running": {
      startCurrent("running");
      if (!quick) {
        const p = long ? [12, 40] : [3, 6];
        for (let k = 1; k <= p[0]; k++) ev("plan_progress", { node_id: currentNode, task: k, total: p[1], title: progress(k, p[1]).tasks[k - 1].title }, 2);
        item.progress = progress(p[0], p[1]);
      }
      break;
    }
    case "rate_limited": {
      startCurrent("rate_limited");
      ev("work_item_rate_limited", { node_id: currentNode, retry_at: fromNow(4) }, 3);
      item.status = "rate_limited"; item.retry_at = fromNow(4); item.rate_limit = { count: 2, cap: 5 };
      item.progress = progress(2, 6);
      item.display_status = "waiting";
      item.stop = mkStop("rate_limit", { resume_at: item.retry_at, facts: { retries: item.rate_limit } });
      break;
    }
    case "waiting": {
      startCurrent("waiting");
      ev("work_item_waiting", { node_id: currentNode, retry_at: fromNow(9) }, 1);
      item.status = "waiting"; item.retry_at = fromNow(9);
      item.mr_ref = { number: 1842, url: "https://gitlab.example.com/acme/kraft/-/merge_requests/1842" };
      item.display_status = "waiting";
      item.stop = mkStop("wait", { resume_at: item.retry_at });
      break;
    }
    case "not_started": {
      item.status = "paused"; item.current_node_id = null;
      item.display_status = "paused"; item.stop = null;
      break;
    }
    case "paused": {
      startCurrent("paused");
      ev("pause_requested", { node_id: currentNode }, 4);
      item.status = "paused"; item.pending_steer_context = long ? "Look at the CI-only environment first: the failure never reproduces locally." : null;
      item.display_status = "paused"; item.stop = null;
      break;
    }
    case "gate": case "escalating": case "escalated": {
      const s = startCurrent("done");
      ev("worker_session_exited", { session_id: s.id, node_id: currentNode, status: "done", wall_ms: 300_000 }, 5);
      const artifact = `.engineering/reviews/2026-09-13-${long ? "design-the-caching-layer-for-document-search-embedding-cache-keyed-by-repo-path-blob-sha" : "caching-layer"}.md`;
      ev("gate_requested", { node_id: currentNode, gate: "code_review", artifact }, 0.2);
      item.status = "needs_human"; item.pending_gate = "code_review"; item.gate_artifact = artifact;
      // A pending gate always wins the badge (B.1 rule 5), even in the
      // "escalating"/"escalated" fixtures below: those are an auto-review
      // agent working the gate itself, a different thing from a stuck item's
      // escalation thread, and the gate stays pending through both.
      item.display_status = "needs_you";
      item.stop = mkStop("gate");
      item.fix_target = fixTargetFor("code_review");
      item.deferred_findings = [
        { severity: "minor", message: "Docstring missing on `combine()`", file: "kraft/progress.py", line: 41, source_plugin: "ruff" },
        { severity: "minor", message: "Consider `functools.cache` here", file: "kraft/index/embed.py", line: 12, source_plugin: "reviewer" },
      ];
      item.concerns = long ? ["the reviewer could not run the GitLab CI locally, so the pipeline step is unverified"] : [];
      if (long) item.judge_stop_note = [{ node_id: "verify", reasoning: "two remaining findings are pre-existing on main and not introduced by this change", findings: [
        { severity: "important", message: "mutable default argument", file: "kraft/store.py", line: 99, source_plugin: "ruff" },
        { severity: "important", message: "broad except", file: "kraft/api.py", line: 512, source_plugin: "ruff" },
      ] }];
      if (state !== "gate") {
        const e1 = sess(currentNode!, state === "escalating" ? "running" : "done", { attempt: 1, thread: 1 }, "escalation");
        ev("escalation_message", { session_id: e1.id, node_id: currentNode, auto: state === "escalating", thread: 1, turn: 1, message: long ? "The reviewer flagged the invalidation path as risky. Is the blob_sha check sufficient when a repo is force-pushed, or do we also need to compare the tree hash? Please read the review and decide whether we ship as-is." : "Is the blob_sha check enough after a force-push?" }, 1);
        if (state === "escalated") {
          ev("worker_session_exited", { session_id: e1.id, node_id: currentNode, status: "done", wall_ms: 190_000 }, 3);
          if (long) {
            // Fixture: escalated `long` item gets 2 threads (3 + 1 turns) --
            // e1..e3 continue thread 1, e4 starts a fresh thread 2
            // (ESCALATION_THREADS_SPEC.md §6, Kraft-dkb6g).
            const e2 = sess(currentNode!, "done", { attempt: 2, thread: 1 }, "escalation");
            ev("escalation_message", { session_id: e2.id, node_id: currentNode, auto: false, thread: 1, turn: 2, message: "Follow-up: what about submodules?" }, 1);
            ev("worker_session_exited", { session_id: e2.id, node_id: currentNode, status: "done", wall_ms: 120_000 }, 2);
            const e3 = sess(currentNode!, "done", { attempt: 3, thread: 1 }, "escalation");
            ev("escalation_message", { session_id: e3.id, node_id: currentNode, auto: false, thread: 1, turn: 3, message: "And the root repo's own submodule pointer?" }, 1);
            ev("worker_session_exited", { session_id: e3.id, node_id: currentNode, status: "done", wall_ms: 90_000 }, 2);
            const e4 = sess(currentNode!, "done", { attempt: 4, thread: 2 }, "escalation");
            ev("escalation_message", { session_id: e4.id, node_id: currentNode, auto: false, thread: 2, turn: 1, message: "New thread: let's start over with just the cache-key question." }, 1);
            ev("worker_session_exited", { session_id: e4.id, node_id: currentNode, status: "done", wall_ms: 100_000 }, 2);
          }
        }
      }
      break;
    }
    case "capped": {
      startCurrent("capped_out");
      // W13 · E: each fix cycle is a round with its own fix session; the judge
      // lets the first two continue, the third hits the cap with no verdict.
      for (let c = 1; c <= 3; c++) {
        ev("fix_cycle_started", { node_id: currentNode, cycle: c, failed_tasks: ["on.test.run"] }, 3);
        const fix = sess(currentNode!, "done", { round: c, wall_ms: 70_000 }, "on.test.fix");
        ev("worker_session_created", { session_id: fix.id, hook_point: fix.hook_point, node_id: currentNode }, 0.1);
        ev("worker_session_exited", { session_id: fix.id, node_id: currentNode, status: "done", wall_ms: 70_000 }, 1.2);
        ev("findings_measured", { node_id: currentNode, findings: [{ severity: "critical", message: `test_parse_anchors fails (cycle ${c})`, file: "tests/test_templates.py", line: 77, source_plugin: "pytest" }] }, 1);
        if (c < 3) ev("judge_verdict", { node_id: currentNode, verdict: "continue", reasoning: `one critical remains after cycle ${c}; retrying` }, 0.3);
      }
      ev("work_item_needs_human", { node_id: currentNode, reason: "verify_fix_loop hit its cap", capped: { cycles: 3, attempts: 3 } }, 1);
      item.status = "needs_human"; item.stop_reason = "verify_fix_loop hit its cap";
      item.display_status = "needs_you";
      item.stop = mkStop("cap", { reason: item.stop_reason });
      break;
    }
    case "budget": {
      startCurrent("failed");
      ev("work_item_needs_human", { node_id: currentNode, reason: "spend cap reached", budget: { scope: "work_item", spent_usd: 5.12, cap_usd: 5 } }, 2);
      item.status = "needs_human"; item.stop_reason = "spend cap reached";
      item.budget_cap = {
        cap_usd: 5,
        source: "policy",
        spent_usd: 5.12,
        daily: { spent_usd: 31.4, cap_usd: 50 },
      };
      item.display_status = "needs_you";
      item.stop = mkStop("budget", { reason: item.stop_reason });
      break;
    }
    case "question": {
      startCurrent("needs_context");
      const q = long
        ? "The CLI has 41 call sites that print the word 'bead' to the user and 12 that use it as a JSON key consumed by the MCP server. Renaming the JSON keys breaks any external MCP client. Should I (a) rename both and bump the MCP schema version, (b) rename only user-facing strings, or (c) add aliases and deprecate over two releases?"
        : "Should the JSON keys be renamed too, or only the user-facing strings?";
      ev("work_item_needs_human", { node_id: currentNode, reason: "agent needs context", question: q }, 2);
      item.status = "needs_human"; item.needs_context_question = q; item.stop_reason = "agent needs context";
      item.display_status = "needs_you";
      item.stop = mkStop("question", { reason: item.stop_reason });
      break;
    }
    case "done": case "archived": {
      ev("work_item_completed", {}, 1);
      item.status = "completed";
      item.mr_ref = { number: 1837, url: "https://gitlab.example.com/acme/kraft/-/merge_requests/1837" };
      if (state === "archived") { item.archived_at = t(Math.min(m + 60, 128)); item.archived_by = seed % 2 ? "you" : "auto"; }
      item.display_status = state === "archived" ? "archived" : "done";
      break;
    }
    case "abandoned": {
      startCurrent("failed");
      ev("work_item_abandoned", { node_id: currentNode }, 2);
      item.status = "abandoned";
      item.display_status = "cancelled";
      break;
    }
  }
  item.updated_at = t(m);

  const total = sessions.reduce((a, s) => ({ tokens_in: a.tokens_in + (s.tokens_in ?? 0), tokens_out: a.tokens_out + (s.tokens_out ?? 0), cost_usd: a.cost_usd + (s.cost_usd ?? 0), wall_ms: a.wall_ms + (s.wall_ms ?? 0) }), { tokens_in: 0, tokens_out: 0, cost_usd: 0, wall_ms: 0 });
  const byNode = [...new Set(sessions.map((s) => s.node_id))].map((node) => {
    const ss = sessions.filter((s) => s.node_id === node);
    return { node, tokens_in: ss.reduce((a, s) => a + (s.tokens_in ?? 0), 0), tokens_out: ss.reduce((a, s) => a + (s.tokens_out ?? 0), 0), cost_usd: ss.reduce((a, s) => a + (s.cost_usd ?? 0), 0), cost_complete: true, wall_ms: ss.reduce((a, s) => a + (s.wall_ms ?? 0), 0), sessions: ss.length, rounds: Math.max(...ss.map((s) => s.round)) + 1, capped_out: ss.filter((s) => s.status === "capped_out").length };
  });
  item.usage = { total: { ...total, cost_complete: state !== "waiting", sessions: sessions.length, rounds: 1, capped_out: state === "capped" ? 1 : 0 }, by_node: byNode };
  item.effective_chain = { template_id: item.chain_template, nodes: nodes.map((n) => ({ ...n, ...(item.node_overrides[n.id] ?? {}) })) };

  return { item, sessions, events, logs };
}

/* ── per-item side data ──────────────────────────────────────────────────── */

const FILES_DEFAULT = [
  "kraft/executor/fix_loop.py", "kraft/executor/dispatch.py", "kraft/progress.py",
  "tests/test_fix_loop.py", "frontend/src/views/work_item/ActionBar/GateCard.tsx",
  "docs/superpowers/specs/2026-09-12-reuse-what-we-measured.md",
];
const FILES_LONG = [
  ...FILES_DEFAULT,
  ...Array.from({ length: 34 }, (_, i) => `frontend/src/views/work_item/${["Inspector", "RightPane", "ActionBar"][i % 3]}/${["Changes", "Config", "Documents", "Timeline", "Tasks", "Diff", "Doc", "Events", "Log", "Composer", "BudgetComposer"][i % 11]}${i > 10 ? i : ""}.tsx`),
  "a/very/deeply/nested/directory/structure/that/keeps/going/and/going/until/the/tree/has/to/do/something/about/it/component.tsx",
  `frontend/e2e-shots/${hex(3)}.png`,
];

/** `b`: the item's bundle; one with content (ngContent.ts) answers its own files, in the default sample only. */
export function diffFor(id: string, variant: Variant, b?: ItemBundle) {
  if (b?.content && variant === "default") return contentDiff(b);
  const files = (variant === "long" ? FILES_LONG : FILES_DEFAULT).map((path, i) => ({ path, insertions: 3 + (i * 7) % 90, deletions: (i * 3) % 40 }));
  const hunk = (p: string) => `diff --git a/${p} b/${p}
index 3f2a1b0..9c8d7e6 100644
--- a/${p}
+++ b/${p}
@@ -1,12 +1,18 @@
 import json
-from typing import Optional
+from typing import Optional, Sequence

-def combine(plan, reports, commits):
-    return max(reports or [0])
+def combine(plan: Sequence[str], reports: Sequence[int], commits: Sequence[str]) -> int:
+    """Where the implementer is: the highest task any signal names."""
+    latest = max(reports or [0])
+    named = max((task_from_subject(c) for c in commits), default=0)
+    return max(latest, named)
${variant === "long" ? "+    # " + "a very long line that never wraps because it is one token: ".repeat(6) + hex(1) + "\n" : ""}
`;
  return {
    work_item_id: id, base_ref: "main",
    files: files.slice(0, Math.ceil(files.length / 2)),
    diff: files.slice(0, Math.ceil(files.length / 2)).map((f) => hunk(f.path)).join("\n"),
    untracked: variant === "long" ? ["scratch/notes.md", "frontend/e2e-shots/"] : [],
    truncated: variant === "long",
    landed: {
      commits: variant === "long" ? Array.from({ length: 14 }, (_, i) => `${hex(40 + i).slice(0, 7)} Task ${i + 1}: ${LONG_TITLES.running.slice(0, 60)}`) : ["a1b2c3d Task 1: read the verify contract", "d4e5f6a Task 2: thread findings into the prompt"],
      files: files.slice(Math.ceil(files.length / 2)),
      diff: files.slice(Math.ceil(files.length / 2)).map((f) => hunk(f.path)).join("\n"),
      truncated: false,
    },
  };
}

export function fixTargetFor(gate: string | null, node?: string) {
  const chain = ["implementation", "verify", "review"];
  const at = node ? chain.indexOf(node) : 0;
  return { gate, node: chain[Math.max(at, 0)], then: chain.slice(Math.max(at, 0) + 1), round: gate ? { n: 1, max: 3 } : null, reason: node ? "requested" : gate ? "gate" : "current node" };
}

// The shape of GET /work-items/:id/compare. One whitespace-only file rides along
// so ignore_whitespace has something to drop, as git -w does for the real route.
export function compareFor(id: string, variant: Variant, ignoreWhitespace = false, viewed: ReadonlySet<string> = new Set(), b?: ItemBundle) {
  const d = diffFor(id, variant, b);
  // An item with content compares base to latest over all it committed, each file touched by the node that changed it,
  // and has no whitespace-only file.
  const own = b?.content && variant === "default" ? changedFiles(b) : null;
  const files = own ? own.map((f) => ({ path: f[0], insertions: f[1], deletions: f[2], touched_by: [isLate(f) ? "verification" : "implementation"] }))
    : d.files.map((f, i) => ({ ...f, touched_by: i % 2 ? ["verify"] : ["implementation"] }));
  if (!own && !ignoreWhitespace) files.push({ path: "src/reindent.py", insertions: 4, deletions: 4, touched_by: ["implementation"] });
  for (const f of files) (f as any).viewed = viewed.has(`${id}|${f.path}`);
  return {
    from: { target: "base", sha: "a1b2c3d" }, to: { target: "latest", sha: null }, rebased: false,
    files, groups: [], diff: own ? d.landed.diff : d.diff, untracked: d.untracked, truncated: d.truncated,
    ignore_whitespace: ignoreWhitespace, diff_max_bytes: 1_000_000,
  };
}

export function documentsFor(item: any, variant: Variant) {
  const long = variant === "long";
  const slug = item.title.toLowerCase().replace(/[^a-z0-9]+/g, "-").slice(0, long ? 110 : 40);
  // Two documents attached at intake in every variant, at the real shape (W10.D):
  // a plan in a Claude worktree, 90+ chars, so the row shows both chips and a path that must cut.
  const wt = `.claude/worktrees/${item.id}/docs/superpowers/plans`;
  const docs: { kind: string; node: string; hook: string; path: string; title: string; attached?: string; headingless?: boolean }[] = [
    { kind: "specs", node: "spec", hook: "on.spec.requested", path: `${wt}/2026-09-12-${slug}-design.md`, title: item.title, attached: "spec" },
    { kind: "plans", node: "plan", hook: "on.plan.requested", path: `${wt}/2026-09-12-${slug}.md`, title: `Plan: ${item.title}`, attached: "plan" },
    { kind: "reviews", node: "review", hook: "on.review.requested", path: `.engineering/reviews/2026-09-13-${slug}.md`, title: `Review: ${item.title}` },
    { kind: "sessions", node: "implement", hook: "on.implementation.start", path: `items/${item.id}/sessions/${hex(901)}/out/summary.md`, title: `Session ${hex(901)}` },
    { kind: "sessions", node: "verify", hook: "on.test.run", path: `items/${item.id}/sessions/${hex(902)}/out/summary.md`, title: hex(902) },
  ];
  // W11 · H: summaries from hooks that write no `# ` title, so the indexer titles them with an id.
  // Ahead of the generated sessions, so they are among the results search returns.
  if (long) docs.push(
    { kind: "sessions", node: "review", hook: "on.review.local.run", path: `items/${item.id}/sessions/${hex(990)}/out/summary.md`, title: hex(990), headingless: true },
    { kind: "sessions", node: "open_mr", hook: "on.mr.describe", path: `items/${item.id}/sessions/${hex(991)}/out/summary.md`, title: hex(991), headingless: true },
  );
  if (long) for (let i = 0; i < 12; i++) docs.push({ kind: "sessions", node: "implement", hook: "on.implementation.start", path: `items/${item.id}/sessions/${hex(910 + i)}/out/summary.md`, title: `Session ${hex(910 + i)}` });
  // W13 A: run info joined from the session. Artifacts and attachments have none;
  // summaries are attempt 1, and the long variant's implement sessions span rounds 0–2.
  let implementRun = 0;
  return docs.map((d, i) => ({
    // The item's own id prefix: no two items' documents share an id.
    document_id: `${item.id.slice(0, 24)}${(700 + i).toString(16).padStart(8, "0")}`, work_item_id: item.id,
    repo: item.repo, title: d.title, kind: d.kind, source_kind: d.kind === "sessions" ? "session_summary" : "artifact",
    path: d.path, node_id: d.node, hook_point: d.hook,
    worker_session_id: d.kind === "sessions" ? hex(item.id.length + i) : null,
    attempt: d.kind === "sessions" ? 1 : null,
    round: d.kind !== "sessions" ? null : long && d.node === "implement" ? Math.min(2, Math.floor(implementRun++ / 5)) : 0,
    session_status: d.kind === "sessions" ? "done" : null,
    attachment_kind: d.attached ?? null, session_work_item_id: d.kind === "sessions" ? item.id : null,
    headingless: d.headingless ?? false,
    indexed_at: ago(10 + i * 7),
  }));
}

/** A heading-less summary's opening, as the hook that wrote it would (W11 · H). */
const headinglessLead = (hook: string) =>
  hook === "on.mr.describe"
    ? "Opened the merge request description from the plan and the three task commits."
    : "Reviewed the invalidation path against main; the blob_sha check holds across a rebase but not a force-push.";

/** A document's link rows (`_links_for`), ordered by item, none first: an item's row, and a summary's session row
 *  before it (`ingest_session_summary`). An approved gate document's are its item's only (`ingest_gate_artifact`). */
export const linksOf = (d: any) => {
  const item = { work_item_id: d.work_item_id, node_id: null, hook_point: null, worker_session_id: null, session_work_item_id: null };
  return d.source_kind === "session_summary"
    ? [{ work_item_id: null, node_id: d.node_id, hook_point: d.hook_point, worker_session_id: d.worker_session_id, session_work_item_id: d.session_work_item_id ?? d.work_item_id }, item]
    : [item];
};

/** `own`: the document's text where its item has one (ngContent.ts `docBody`); else the sample text below. `made`: the
 *  node and task a gate document's front matter names (ngContent.ts `producedBy`); the list's row names none. */
export function documentDetail(id: string, docs: any[], own?: string, made?: { node_id: string | null; hook_point: string | null }) {
  const d = docs.find((x) => x.document_id === id) ?? docs[0];
  // W12.2: no "Status · repo · path" lead line -- the pane header already says it.
  const body = own ?? `${d.headingless ? headinglessLead(d.hook_point) : `# ${d.title}`}

## Summary

${LONG_DESCRIPTION}

## Findings

| # | severity | file | message |
|---|----------|------|---------|
| 1 | critical | tests/test_fix_loop.py:212 | test_fix_loop_carries_findings fails |
| 2 | important | kraft/executor/fix_loop.py:4 | unused import |

\`\`\`python
def combine(plan, reports, commits):
    latest = max(reports or [0])
    named = max((task_from_subject(c) for c in commits), default=0)
    return max(latest, named)  # ${"a long comment that should scroll or wrap, not blow out the pane ".repeat(3)}
\`\`\`

${"Paragraph of prose. ".repeat(60)}
`;
  const summary = d.source_kind === "session_summary";
  // Kraft's own files (`items/<id>/…`: a session's summary, an approved gate's document) are ingested from events, not
  // scanned from git: no source times, and `path` is no file of the repo's checkout (`get_document`'s `origin`).
  const ingested = String(d.path).startsWith("items/");
  return {
    id: d.document_id, repo: d.repo, source_kind: d.source_kind, kind: d.kind, title: d.title, path: d.path,
    // The document's front matter less its title and kind, as the agent was told to write it (`adapters/agent.py`): a
    // summary's names its session too.
    content: body, metadata: { work_item_ids: [d.work_item_id], node_id: made?.node_id ?? d.node_id, hook_point: made?.hook_point ?? d.hook_point, ...(summary && { worker_session_id: d.worker_session_id }) },
    source_created_at: ingested ? null : t(10), source_updated_at: ingested ? null : t(90), indexed_at: d.indexed_at,
    origin: ingested || summary ? "event_ingest" : "git_scan",
    links: linksOf(d),
  };
}

/** `b`: the item's bundle; one with content answers its gate document's own text, by its kind (`items/<id>/docs/<kind>.md`). */
export function artifactFor(item: any, variant: Variant, b?: ItemBundle) {
  const kind = b?.content && /\/docs\/([^/]+)\.md$/.exec(item.gate_artifact ?? "")?.[1];
  if (kind) {
    return { work_item_id: item.id, path: item.gate_artifact, title: gateTitle(b!, kind), content: docBody(b!, { kind: `${kind}s` }), truncated: false, artifact_max_bytes: 65536, absolute_path: `/Users/dev/.kraft/run/${item.gate_artifact}` };
  }
  return {
    work_item_id: item.id, path: item.gate_artifact ?? ".engineering/reviews/2026-09-13-caching-layer.md",
    title: `Review: ${item.title}`,
    content: documentDetail("", [{ document_id: "", repo: item.repo, source_kind: "artifact", kind: "reviews", title: `Review: ${item.title}`, path: item.gate_artifact, indexed_at: t(1), node_id: "review", hook_point: "on.review.requested", worker_session_id: null }]).content,
    truncated: variant === "long", artifact_max_bytes: 65536,
    absolute_path: `${item.worktree_path ?? `/Users/dev/.kraft/run/worktrees/${item.id}`}/${item.gate_artifact ?? ".engineering/reviews/2026-09-13-caching-layer.md"}`,
  };
}

/** A round's window `(after, upto]` (`store/gates.py` `_windows`): `after` is the previous round's `ended_at`, `upto` its
 *  own (null while pending). */
export type RoundWindow = [after: string | null, upto: string | null];
export const roundWindows = (list: GateRound[]): RoundWindow[] => list.map((r, i): RoundWindow => [i ? list[i - 1].ended_at : null, r.ended_at]);
/** Whether `at` is in the window: lower bound exclusive, upper inclusive (`store/gates.py` `_in_window`). ISO strings compare as text. */
export const within = ([after, upto]: RoundWindow, at: string): boolean => (after === null || at > after) && (upto === null || at <= upto);

/** `store.gate_rounds`, ported for the event types the mock writes: a round opens at a `gate_requested` (a repeat while
 *  one is open is the same round), and ends at the gate's approval, rejection or skip (`payload.gate`; a skip with no
 *  gate is none, unless its node is a gate with rounds), or at the item's end. An ending with no open round is a round of its own.
 *  Each round's `review` and `threads` ports the window rule of `store/gates.py` `_windows`, from `reviews` and `threads`:
 *  the one thread list the threads endpoint serves, drafts left out. After a transition (`settle`) the counts come from the
 *  bundle's own threads, without the seeded review set `ngThreads` adds, as the demo has no other thread write that moves a window. */
export function gateRoundsOf(events: Ev[], threads: any[] = [], reviews: any[] = []): Record<string, GateRound[]> {
  const rounds: Record<string, GateRound[]> = {};
  const open: Record<string, GateRound> = {};
  const round = (gate: string, at: string | null): GateRound => {
    const list = (rounds[gate] ??= []);
    const r: GateRound = { n: list.length + 1, requested_at: at, ended_at: null, outcome: "pending", by: null, note: null, sent_to: null, verdict: null, reopened: false, reviewer: null, review: null, threads: { total: 0, open: 0, by_label: { must_fix: 0, question: 0, nit: 0 } }, first_threads: [] };
    list.push(r);
    return r;
  };
  const end = (gate: string, at: string, outcome: GateRound["outcome"], rest: Partial<GateRound> = {}): GateRound => {
    const r = open[gate] ?? round(gate, null);
    delete open[gate];
    return Object.assign(r, { ended_at: at, outcome }, rest);
  };
  for (const e of events) {
    const p = e.payload as Record<string, any>;
    // A skip after the reject cap names no gate, only the node: it is the gate's when that already has rounds.
    const gate: string | undefined = p.gate ?? (e.type === "node_skipped" && rounds[p.node_id] ? p.node_id : undefined);
    if (e.type === "gate_requested" && gate) {
      if (!open[gate]) open[gate] = round(gate, e.created_at);
    } else if ((e.type === "gate_approved" || e.type === "gate_rejected") && gate) {
      const rejected = e.type === "gate_rejected";
      const r = end(gate, e.created_at, rejected ? (p.verdict === "fixed" ? "fixed" : "rejected") : "approved", {
        by: p.by ?? null, note: rejected ? p.note ?? null : null, sent_to: rejected ? p.node ?? null : null, verdict: rejected ? p.verdict ?? null : null,
      });
      if (p.by === "agent") r.reviewer = { kind: rejected ? "reject" : "approve", note: String(p.note ?? p.reason ?? p.summary ?? "").trim() };
    } else if (e.type === "node_skipped" && gate) {
      end(gate, e.created_at, "skipped", { note: p.note ?? null });
    } else if (e.type === "work_item_completed" || e.type === "work_item_abandoned") {
      for (const g of Object.keys(open)) end(g, e.created_at, "closed");
    } else if (e.type === "gate_reopened" && gate && !open[gate] && rounds[gate]) {
      rounds[gate][rounds[gate].length - 1].reopened = true;
    } else if (e.type === "gate_auto_review_skipped" && gate && open[gate] && (p.reason === "passed" || p.reason === "undecided")) {
      open[gate].reviewer = { kind: p.reason === "passed" ? "ready" : "undecided", note: String(p.note ?? "").trim() };
    } else if (e.type === "work_item_needs_human" && p.kind === "cap" && typeof p.node_id === "string") {
      const newest = rounds[p.node_id]?.[rounds[p.node_id].length - 1];
      if (newest?.outcome === "rejected") newest.sent_to = null;
    }
  }
  for (const [gate, list] of Object.entries(rounds)) {
    roundWindows(list).forEach((w, i) => {
      const made = reviews.filter((r) => r.gate === gate && within(w, r.submitted_at));
      const newest = made.sort((a, b) => (a.submitted_at < b.submitted_at ? -1 : 1)).at(-1);
      if (newest) list[i].review = { id: newest.id, outcome: newest.outcome, summary: newest.summary ?? "", head_sha: newest.head_sha ?? null };
      const mine = threads.filter((t) => t.gate === gate && !t.draft && within(w, t.created_at));
      const by_label = { must_fix: 0, question: 0, nit: 0 };
      for (const t of mine) if (t.label in by_label) by_label[t.label as keyof typeof by_label]++;
      list[i].threads = { total: mine.length, open: mine.filter((t) => t.state !== "resolved").length, by_label };
      list[i].first_threads = [...mine].sort((a, b) => Number(a.label !== "must_fix") - Number(b.label !== "must_fix")).slice(0, 3).map((t) => ({
        id: t.id, file_path: t.file_path ?? null, start_line: t.start_line ?? null, end_line: t.end_line ?? null, label: t.label ?? null, state: t.state, body: String(t.comments[0]?.body ?? "").split("\n")[0],
      }));
    });
  }
  return rounds;
}

/** Fills in, on an item and its sessions, the keys the server's detail always sends (`board.get_work_item`) that a
 *  sample leaves out, at what the server sends an item without that fact, so the mock answers every key
 *  `tests/api/api_shapes.json` lists (`frontend/demo/apiShapes.test.ts`). A key a sample sets is kept. */
export function serverKeys(b: ItemBundle): ItemBundle {
  const it = b.item;
  const fill = (o: any, d: Record<string, unknown>) => { for (const [k, v] of Object.entries(d)) if (!(k in o)) o[k] = v; };
  fill(it, {
    archived_at: null, archived_by: null, fallback: null, base_ref: null, bead_cwd: null, branch: `kraft/${it.id}`, budget_set: 0, budget_usd: null,
    ci_pipeline_ref: null, current_step: 0, dependencies: [], depends_on: null, ended_at: null, ended_reason: null, escalation_session_id: null, implements_beads: null,
    judge_stop_note: [], measurement: null, needs_context_question: null, node_passes: {}, pending_rewind: null, pending_steer_context: null, policy_override: null,
    queued: null, queued_request: null, reject_default: null, retry_at: null, root_merge_policy: null, run_chain: null,
    running_time: { running_s: runningS(it.materialized_chain, b.sessions), cap_minutes: null }, scope_runs: scopeRunsOf(it.materialized_chain, b.sessions), skipped_paths: [], started_at: b.sessions.map((s) => s.started_at).filter(Boolean).sort()[0] ?? null, step: null, stop_kind: null, stop_reason: null,
    submodules: null, suggested_action: null, test_result: null, worktree_exists: true, in_place: false,
    children: null, slices: null, parent_id: null, slice_key: null, slice_generation: null, docs_commit: null, pinned_head: null,
    group: null, group_state: null, paused_by_parent: 0,
    takeover_pid: null, takeover_pid_start: null, takeover_session_id: null, takeover_resumed_from: null, takeover_branch: null, takeover_tip: null, takeover_started_at: null,
    takeover_provider_id: null, takeover_in_place: null, takeover_agent_starting: null, takeover_agent_pid: null, takeover_agent_pid_start: null,
  });
  // Not through `fill`: a transition's new event has to show, and `settle` sets it again after each transition.
  it.gate_rounds = gateRoundsOf(b.events, b.threads ?? [], b.reviews ?? []);
  if (it.budget_cap && !("key" in it.budget_cap)) it.budget_cap.key = "budget_usd";
  const run = `/Users/dev/.kraft/run/items/${it.id}/sessions`;
  for (const s of b.sessions) fill(s, {
    harness: isAgentSession(it.materialized_chain, s.hook_point, !!s.model) ? "claude" : null, command: null, cost_estimated: false, egress: null, sandbox: null, repository: null, cli_session_id: null, runner: null, runner_unreachable_since: null, skipped: false, pass: 1, pid: null, pid_start_time: null,
    tokens_cache_read: 0, tokens_cache_write: 0, log_path: `${run}/${s.id}/session.log`, result_path: `${run}/${s.id}/out/result.json`,
  });
  return b;
}

/* ── settings & instance ─────────────────────────────────────────────────── */

function settingsFor(variant: Variant, theme: { mode?: string; density?: string; group_by?: string }) {
  const long = variant === "long";
  const empty = variant === "empty";
  const paths = empty ? [] : long ? LONG_REPO_PATHS : REPO_PATHS;
  const repos = paths.map((p, i) => repo(p, i, long));
  const hooks: Record<string, any> = empty ? {} : {
    "on.env.prepare": { kind: "builtin", handler: "env_setup" },
    "on.spec.requested": { kind: "agent", command: "claude", steering: ["house-style"] },
    "on.plan.requested": { kind: "agent", command: "claude" },
    "on.implementation.start": { kind: "agent", command: "claude", interactive: false, timeout: 3600, steering: ["house-style", "commit-messages"] },
    "on.test.run": { kind: "subprocess", command: ["uv", "run", "pytest", "-q"], repos: Object.fromEntries(repos.map((r) => [r.path, { enabled: r.enabled, command: r.test_command }])) },
    "on.lint.run": { kind: "subprocess", command: long ? ["uv", "run", "ruff", "check", "--output-format=json", "--select=E,F,W,I,N,UP,B,A,C4,SIM", "kraft", "tests", "plugins"] : ["ruff", "check"] },
    "on.review.requested": { kind: "agent", command: "claude" },
    "on.mr.rebase": { kind: "forge", handler: "rebase" },
    "on.mr.open": { kind: "forge", handler: "open_mr" },
    "on.ci.poll": { kind: "forge", handler: "ci_poll" },
    ...(long ? { "on.security.scan": { kind: "subprocess", command: ["semgrep", "--config", "auto"] }, "on.test.fix": { kind: "agent", command: "claude" } } : {}),
  };
  const templates = empty ? [] : [
    { id: "default", description: "Spec, plan, implement and review, with a person at each gate.", nodes: DEFAULT_NODES, gates: 4 },
    { id: "quick-task", description: null, nodes: QUICK_NODES, gates: 0 },
    ...(long ? [{ id: "a-very-long-template-name-for-hotfixes-in-production", description: "A hotfix chain whose description runs on well past the width of any column that tries to show it in full.", nodes: QUICK_NODES, gates: 0 }, { id: "docs-only", description: null, nodes: [QUICK_NODES[0]], gates: 0 }] : []),
  ];
  return {
    repos, hooks, templates,
    policy: {
      loops: { verify_fix_loop: { attempts: 3, wall_clock_s: 3600 }, review_fix_loop: { attempts: 2, wall_clock_s: 1800 }, ...(long ? { "an_extremely_long_loop_name_that_nobody_should_have_typed": { attempts: 9, wall_clock_s: 86400 } } : {}) },
      default: { attempts: 3, wall_clock_s: 3600 },
      findings: { loop_severities: ["critical", "important"] },
      budget: { work_item_usd: 5, daily_usd: long ? 250 : null },
      max_concurrent: 3, rate_limit_retries: 5,
      // As config/policy.yaml ships them.
      forge_cli_timeout_s: 120, agent_idle_minutes: 30, max_slices: 6, archive: { after_days: 30 },
    },
    // The UX V2 keys as GET /theme answers them (B30): Kraft's default look, as a home with no
    // theme.yaml answers it, so the demo and the docs screenshots show what a new install shows.
    theme: { palette: "nocturne", mode: theme.mode ?? "dark", density: theme.density ?? "compact", board: { group_by: theme.group_by ?? "status", show_done: 5, open_in: "peek" }, surface: "ink", accent: "violet", colour_amount: "full", derived: true,
      // The rest at config.Theme's defaults, which are the UI's own.
      code_scheme: { light: "auto", dark: "auto" }, diff: { layout: "unified", colours: "theme", show_whitespace: true, word_highlight: true, wrap_lines: false, one_file_at_a_time: true }, editor: null } as Record<string, unknown>,
    steering: { files: empty ? [] : [
      { name: "house-style", bytes: 1412 }, { name: "commit-messages", bytes: 388 },
      ...(long ? [{ name: "a-steering-file-with-a-very-long-name-that-will-not-fit-in-the-list-column", bytes: 8190 }, { name: "empty", bytes: 0 }, { name: "unknown-size", bytes: null }] : []),
    ], max_bytes: 8192 },
    steeringBody: (name: string) => ({ name, body: `# ${name}\n\n` + "- prefer stdlib over a dependency\n- never mock what you can run\n".repeat(long ? 40 : 4) }),
    intake: {
      enabled: variant !== "empty", interval_s: 300, priority_ceiling: 2, schedules: [],
      repos: repos.slice(0, 2).map((r) => r.path),
      repo_pickups: Object.fromEntries(repos.map((r, i) => [r.path, { items: i === 0 ? 14 : i === 1 ? 0 : null, last_picked_up: i === 0 ? ago(30) : null }])),
      recent_pickups: variant === "empty" ? [] : Array.from({ length: long ? 25 : 5 }, (_, i) => ({
        work_item_id: hex(2000 + i), bead_id: `kraft-${hex(3000 + i).slice(0, 4)}`,
        title: i % 2 ? LONG_TITLES.capped : TITLES.capped, repo: repos[i % repos.length]?.path ?? null,
        priority: i % 3, status: ["created", "created", "skipped: no test_command", "created", "failed: bd unreachable"][i % 5], at: ago(30 + i * 30),
      })),
    },
    access: { bind: variant === "empty" ? "127.0.0.1" : "0.0.0.0", port: 8765, session_expiry_days: 7, password_set: variant !== "empty", auth_required: variant !== "empty", allowed_hosts: long ? ["kraft.local", "10.0.0.12", "a-very-long-hostname.internal.acme-corporation.example.com"] : ["kraft.local"], lan_hosts: [] as string[] },
    notify: { enabled: variant !== "empty", url_set: variant !== "empty", base_url: long ? "https://kraft.internal.acme-corporation.example.com:8765" : "http://kraft.local:8765", events: ["gate_requested", "work_item_needs_human", "work_item_completed"], last_test: variant === "empty" ? null : { at: ago(20), status: long ? null : 200, ms: long ? null : 412, error: long ? "connect ETIMEDOUT 10.0.0.12:443 after 30000ms — the webhook host did not answer" : null } },
    sessions: { sessions: empty ? [] : [
      { id: hex(5000), label: "Chrome on macOS", ip: "127.0.0.1", created_at: t(0), last_seen_at: ago(10), expires_at: t(7 * 1440), current: true },
      { id: hex(5001), label: long ? "Mozilla/5.0 (iPhone; CPU iPhone OS 19_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/19.0 Mobile/15E148 Safari/604.1" : "Safari on iPhone", ip: "10.0.0.44", created_at: t(-3000), last_seen_at: t(100), expires_at: t(4000), current: false },
      ...(long ? Array.from({ length: 8 }, (_, i) => ({ id: hex(5010 + i), label: null, ip: `10.0.${i}.${i * 17}`, created_at: t(-i * 400), last_seen_at: ago(5 + i * 20), expires_at: t(5000), current: false })) : []),
    ] },
    health: { status: long ? "degraded" : "ok", invalid_templates: long ? { "docs-only": "node 'implement' references unknown task on.docs.write" } : {}, invalid_policy: long ? ["loops.an_extremely_long_loop_name_that_nobody_should_have_typed.wall_clock_s exceeds 24h"] : [], bind: "127.0.0.1", port: 8765, session_expiry_days: 7, version: "0.9.3", installed: "0.9.3", kraft_default: { signature: null, count: 0 }, run_dir: "/Users/you/.kraft", pid: 41822, uptime_s: 3 * 86_400 + 4 * 3600 + 240,
      index: { documents: 214, last_scan_at: null as string | null, errors: [] as string[], repos_scanned: repos.length, embeddings: { available: true, model: "BAAI/bge-small-en-v1.5", chunks: 1830, reason: null, state: "ready" } },
      // Nothing held, refused or left over from a restart: `storage` is null without a worktree limit in health's terms.
      invalid_intake: null, invalid_forges: null, forge_tokens: {}, intake_off: false, mcp_command_on_path: true, addon_updates: {}, storage: null, reattach_summary: { scanned: 0, adopted: [], resolved_from_file: [], resumed_work_items: [], unknown: [] } },
  };
}

/** `GET /workers`: this machine's own worker first, then a busy ssh machine, a dial-in one that dropped, and a disabled one. */
export const WORKERS_FIXTURE = [
  { name: "local", mode: "local", online: true, reason: null, slots_used: 1, capacity: null, configured_capacity: null, enabled: true, ssh: null, groups: [], repos: null, last_seen: null, kraft_version: "2.5.0", give_up_after: "never", holders: [], remove_blocked: "the local worker is part of this Kraft and cannot be removed; disable it instead" },
  { name: "gpu-box", mode: "ssh", online: true, reason: "", slots_used: 1, capacity: 2, capacity_source: "server", machine_capacity: null, configured_capacity: 2, enabled: true, ssh: "gpu-box.lan", groups: ["gpu", "linux"], repos: ["kraft"], last_seen: agoPy(12), kraft_version: "2.4.0", give_up_after: "2h", holders: [{ id: "a1b2c3d4", title: "Add the export button", steps: 1 }], remove_blocked: "gpu-box is running 1 step of Add the export button. Disable it so nothing new starts (Takes new steps off in Settings › Workers, or kraft admin worker disable gpu-box), then remove it once they end. A step held by a machine that is offline is freed by pausing or cancelling its item." },
  { name: "home-server", mode: "dial-in", online: false, reason: "disconnected: end of stream", slots_used: 0, capacity: 1, capacity_source: "default", machine_capacity: null, configured_capacity: null, enabled: true, ssh: null, groups: [], repos: null, last_seen: agoPy(118), kraft_version: "2.4.0", give_up_after: "never", holders: [], remove_blocked: null },
  { name: "build-box", mode: "ssh", online: true, reason: "", slots_used: 0, capacity: 1, capacity_source: "default", machine_capacity: null, configured_capacity: null, enabled: false, ssh: "build-box.lan", groups: ["linux"], repos: null, last_seen: agoPy(30), kraft_version: "2.4.0", give_up_after: "2h", holders: [], remove_blocked: null },
];

function analyticsFor(variant: Variant) {
  const long = variant === "long"; const empty = variant === "empty";
  const z = (n: number) => (empty ? 0 : n);
  return {
    totals: { work_items: z(long ? 1284 : 42), work_items_run: z(long ? 1201 : 39), by_status: { completed: z(30), abandoned: z(4), needs_human: z(3), active: z(5) }, mrs_merged: z(long ? 812 : 27), wall_ms: z(long ? 9.1e9 : 3.2e8), human_wait_ms: z(long ? 4.4e9 : 8.1e7), tokens_in: z(long ? 4.1e9 : 3.9e7), tokens_out: z(long ? 3.8e8 : 4.2e6), cost_usd: z(long ? 18432.19 : 212.4), cost_complete: !long, rounds: z(140), capped_out: z(6), completed: z(30), completed_prev: empty ? null : 22, median_lead_ms: z(long ? 2.9e8 : 5.6e6), human_wait_pct: z(long ? 48 : 25), fix_cycles: z(88), fix_cycles_capped: z(6), rejected_gates: z(9),
      // The backend always sends these (kraft/analytics.py, zero defaults); the fixture omitted them and Analytics threw on `.toFixed`.
      unplanned_touches_per_item: empty ? 0 : long ? 3.42 : 1.25, open_mr_to_green_ci_ms: z(long ? 5.4e6 : 1.2e6),
      // analytics.py's zero defaults: no estimated cost, the token split known, nothing timed out or cut.
      cost_estimated: false, split_complete: true, tokens_cache_read: 0, tokens_cache_write: 0, wait_timed_out: 0, time_capped: 0 },
    // Monday-keyed, newest last, like the server (analytics.py): the old keys were T0 minus
    // whole weeks (a Sunday), and `long ? 52 : 12 - i` put every long week at 52.
    weekly_merged: empty ? [] : (() => { const n = long ? 52 : 12; const d = new Date(T0); const mon = Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate() - ((d.getUTCDay() + 6) % 7)); return Array.from({ length: n }, (_, i) => ({ week_start: new Date(mon - (n - 1 - i) * 7 * 86400e3).toISOString().slice(0, 10), n: (i * 7) % 11 })); })(),
    by_node: empty ? [] : DEFAULT_NODES.map((n, i) => ({ node: n.id, runs: 30 + i * 4, wall_ms: 4e7 + i * 1e7, avg_ms: 1.2e6, tokens: 4e6 + i * 5e5, cost_usd: 21.5 + i * 3.1, cost_complete: i !== 4, cost_estimated: false, rounds: 12, capped_out: i === 3 ? 6 : 0, wait_timed_out: 0, time_capped: 0 })),
    by_repo: (empty ? [] : long ? LONG_REPO_PATHS : REPO_PATHS).map((p, i) => ({ repo: p, items: 14 - i, mrs: Math.max(0, 9 - i), tokens: 1.2e7, cost_usd: 70.2 - i * 5, cost_complete: true, cost_estimated: false, done: Math.max(0, 9 - i), cycles: 1.5 })),
    rejected_gates_by_gate: empty ? [] : [{ gate: "spec_approval", n: 4 }, { gate: "plan_approval", n: 3 }, { gate: "code_review", n: 2 }],
    gate_waits: empty ? [] : [{ gate: "spec_approval", n: 12, median_ms: 2.4e6, total_ms: 3.1e7 }, { gate: "code_review", n: 9, median_ms: 9e5, total_ms: 9.2e6 }, { gate: "plan_approval", n: 8, median_ms: 3e5, total_ms: 3.4e6 }],
    stop_reasons: empty ? [] : [{ label: "verify_fix_loop hit its cap", n: 6 }, { label: "spend cap reached", n: 2 }, { label: long ? "worktree refresh failed: fatal: Not possible to fast-forward, aborting (origin/main diverged after a force-push on the protected branch)" : "agent needs context", n: 1 }],
  };
}

/** FTS5's tokens (`unicode61`): each run of letters and digits, case folded. */
const TOKEN = /[\p{L}\p{N}]+/gu;
const tokens = (s: string): string[] => String(s).toLowerCase().match(TOKEN) ?? [];

/** The filters GET /search takes beside `q` (`api/routes/search.py`). */
export type SearchFilters = { source_kind?: string | null; kind?: string | null; repo?: string | null; limit?: number };

/** `snippet(documents_fts, 1, '[', ']', '…', 64)`: up to 64 tokens of the text, from a little before its first match,
 *  each matched token in brackets, an ellipsis where it was cut. */
function snippet(text: string, terms: string[]): string {
  const at = [...text.matchAll(TOKEN)];
  const first = Math.max(0, at.findIndex((m) => terms.includes(m[0].toLowerCase())));
  const from = Math.max(0, Math.min(first - 8, at.length - 64));
  const to = Math.min(at.length, from + 64);
  if (!at.length) return "";
  let out = from > 0 ? "…" : "";
  let pos = at[from].index!;
  for (let k = from; k < to; k++) {
    const m = at[k];
    out += text.slice(pos, m.index) + (terms.includes(m[0].toLowerCase()) ? `[${m[0]}]` : m[0]);
    pos = m.index! + m[0].length;
  }
  return out + (to < at.length ? "…" : "");
}

/** GET /search over `docs`, each read by `body`, as the index's text search answers it (`index/service.py` `_fts`): the
 *  filters narrow the documents; one matches when its title and text together hold every word of the query, whole
 *  words, case aside (FTS5's implicit AND; its path is not indexed). It ranks by the whole query in its title, then by
 *  the words its title holds, then a document before a session's summary; `limit` of them, 20 by default. */
export function searchFor(q: string, docs: any[], variant: Variant, body: (d: any) => string = () => "", f: SearchFilters = {}) {
  const terms = [...new Set(tokens(q))];
  const query = terms.join(" ");
  // `search.py` clamps what it is asked to 1..100: a limit of 0 answers one.
  const limit = Math.max(1, Math.min(f.limit ?? 20, 100));
  const ranked = docs.filter((d) => (!f.source_kind || d.source_kind === f.source_kind) && (!f.kind || d.kind === f.kind) && (!f.repo || d.repo === f.repo)).map((d) => {
    const title = tokens(d.title);
    const all = new Set([...title, ...tokens(body(d))]);
    return { d, all, score: [Number(` ${title.join(" ")} `.includes(` ${query} `)), terms.filter((w) => title.includes(w)).length, Number(d.source_kind === "artifact")] };
  }).filter((r) => terms.length > 0 && terms.every((w) => r.all.has(w))).sort((a, b) => b.score[0] - a.score[0] || b.score[1] - a.score[1] || b.score[2] - a.score[2]);
  return {
    query: q, mode: "hybrid",
    results: variant === "empty" ? [] : ranked.map((r) => r.d).slice(0, limit).map((d, i) => ({
      id: d.document_id, repo: d.repo, source_kind: d.source_kind, kind: d.kind, title: d.title, path: d.path,
      snippet: snippet(body(d), terms),
      score: 0.91 - i * 0.05,
      // The item the document belongs to, so opening a result lands on a real page (Kraft-hrlqs).
      links: linksOf(d),
    })),
  };
}

/* ── the scenario ────────────────────────────────────────────────────────── */

export interface Scenario {
  variant: Variant;
  items: any[];                      // board (non-archived)
  archived: any[];
  byState: Record<DisplayState, ItemBundle>;
  /** ux2-W5: the item page's items, by scenario; in bundles, never in the board list. */
  ng: Record<string, string>;
  /** ux2-W6: the board's ids and the archived list's, in order, served only with `MockOptions.ngBoard`: each row is read from its bundle (transitions.ts `listRow`). */
  ngBoard: string[];
  ngArchived: string[];
  bundles: Record<string, ItemBundle>;
  docs: Record<string, any[]>;
  /** A document's own body, by its id, where something wrote one (transitions.ts `indexSummary`); every other reads
   *  `documentDetail`'s. */
  docText?: Record<string, string>;
  settings: ReturnType<typeof settingsFor>;
  analytics: ReturnType<typeof analyticsFor>;
}

export function buildScenario(variant: Variant, theme: { mode?: string; density?: string; group_by?: string } = {}): Scenario {
  const bundles: Record<string, ItemBundle> = {};
  const byState = {} as Record<DisplayState, ItemBundle>;
  const items: any[] = []; const archived: any[] = [];
  const docs: Record<string, any[]> = {};
  if (variant !== "empty") {
    STATES.forEach((st, i) => {
      const b = buildItem(st, 11 + i, variant);
      byState[st] = b; bundles[b.item.id] = b; docs[b.item.id] = documentsFor(b.item, variant);
      (st === "archived" ? archived : items).push(b.item);
    });
    if (variant === "many") {
      for (let i = 0; i < 46; i++) {
        const st = STATES[i % (STATES.length - 1)];
        const b = buildItem(st, 100 + i, i % 5 === 0 ? "long" : "default");
        bundles[b.item.id] = b; docs[b.item.id] = documentsFor(b.item, "default");
        (st === "archived" ? archived : items).push(b.item);
      }
    }
  }
  const ng: Record<string, string> = {};
  if (variant === "default" || variant === "long") NG_SCENARIOS.forEach((sc, i) => {
    const b = buildNgItem(sc, 950 + i, variant);
    ng[sc] = b.item.id; bundles[b.item.id] = b; docs[b.item.id] = [];
  });
  const board = buildNgBoard(variant, bundles);
  for (const id of [...board.list, ...board.archived]) docs[id] = itemDocs(bundles[id]);
  for (const b of Object.values(bundles)) serverKeys(b);
  return { variant, items, archived, byState, ng, ngBoard: board.list, ngArchived: board.archived, bundles, docs, settings: settingsFor(variant, theme), analytics: analyticsFor(variant) };
}

/* ── Seeds ──────────────────────────────────────────────────────────────────
 * What the base scenario lacks, added by mutating a built Scenario before the mocks read it
 * (`buildScenario(...)` then a seed; the contract suite passes them as `tweak`). Each names the
 * ng scenario it edits. */

const ngBundle = (sc: string, S: Scenario) => S.bundles[S.ng[sc]];

/** GET /theme answers light (the app reads its mode from the server, not prefers-color-scheme). */
export const lightMode = (S: Scenario) => { Object.assign(S.settings.theme, { mode: "light" }); };

/** The running item's fix round ended: `committed` says whether the fix changed anything (undefined: git could not say). */
export const withFixRoundOutcome = (committed: boolean | undefined) => (S: Scenario) => {
  const b = ngBundle("running", S);
  const end = b.events.find((e: any) => e.type === "fix_cycle_finished")!;
  const { committed: _was, ...rest } = end.payload;
  end.payload = { ...rest, ...(committed === undefined ? {} : { committed }) };
};

/** The running item's verification node ran twice: a first pass that a retry left behind (one scope, which failed), and
 *  the pass it is on (two rounds, the second picking one more scope), its repo tests run as `just test-unit`. What a
 *  node's pass picker, a round's scopes and the phone's scope screen need to have something to show. */
export const withScopes = (S: Scenario) => {
  // The item page's running item, and the board's running card (the one the phone taps in from).
  for (const b of new Set([ngBundle("running", S), ...Object.values(S.bundles).filter((x) => x.item.bead_id === "kraft-91bc")])) scoped(b);
};
function scoped(b: ItemBundle) {
  const path = "verification.tests.test_changed_scopes";
  const mine = b.sessions.filter((s: any) => s.node_id === "verification");
  for (const s of mine) s.pass = 2;
  const tests = mine.filter((s: any) => s.hook_point === path);
  for (const s of tests) Object.assign(s, { command: s.command === "uv run pytest -q" ? "just test-unit" : s.command, repository: null });
  const unit = tests.filter((s: any) => s.command === "just test-unit");
  /** A session the seed adds, and the `worker_session_created` that made it, in time order. */
  const copy = (of: any, n: number, over: Record<string, unknown>) => {
    const s = { ...of, id: `${String(n).padStart(4, "0")}${of.id.slice(4)}`, ...over };
    b.sessions.push(s);
    b.logs[s.id] = b.logs[of.id];
    const at = b.events.findIndex((e) => Date.parse(e.created_at) > Date.parse(s.created_at));
    b.events.splice(at < 0 ? b.events.length : at, 0, { seq: 0, work_item_id: b.item.id, type: "worker_session_created", node_id: "verification", created_at: s.created_at,
      payload: { session_id: s.id, node_id: "verification", hook_point: path, round: s.round, attempt: s.attempt, thread: 1 } });
    b.events.forEach((e, k) => { e.seq = k + 1; });
    return s;
  };
  const later = (of: any, ms: number) => new Date(Date.parse(of.created_at) + ms).toISOString();
  // Attempts count up per hook point over every pass and round, as the server numbers them.
  const old = copy(unit[0], 2, { pass: 1, status: "failed", attempt: 1, round: 0, created_at: later(unit[0], -120_000) });
  tests.forEach((s: any, i: number) => { s.attempt = i + 2; });
  const api = copy(unit.at(-1), 1, { command: "just test-api", attempt: tests.length + 2, created_at: later(unit.at(-1), 1000) });
  const runs = [old, ...tests, api];
  b.item.scope_runs = runs.map((s: any) => ({
    session_id: s.id, node_id: "verification", hook_point: path, repository: null, round: s.round, pass: s.pass, command: s.command,
    passed: s.status === "done", exit_code: s.status === "done" ? 0 : 1, selected: true,
    scope: s.command === "just test-api" ? "api/**" : s.command === "just test-unit" ? "tests/**" : "docs/**",
    order: runs.filter((x: any) => x.pass === s.pass && x.round === s.round).indexOf(s),
  }));
  b.item.node_passes = { verification: [{ pass: 1 }, { pass: 2, reason: "retry" }] };
}

const testScopes = (n: number, red: number) => Array.from({ length: n }, (_, i) => ({ command: `pytest tests/s${i}`, scope: `tests/s${i}`, passed: i >= red, exit_code: i >= red ? 0 : 1, session_id: `${(i + 1).toString(16).padStart(32, "0")}` }));

/** The paused item never ran, and its one-off chain has custom content nobody approved. */
export const withOneOffPending = (S: Scenario) => {
  Object.assign(ngBundle("paused", S).item, { current_node_id: null, one_off: { extends: "default", custom: 1, needs_review: true, approval: null } });
};

/** The gate's item ran `n` test scopes, the first `red` of them failing. */
export const withTestResult = (n: number, red: number) => (S: Scenario) => { Object.assign(ngBundle("needs-gate", S).item, { test_result: { scopes: testScopes(n, red), passed: red === 0 } }); };

/** The failed item stopped with `kind` and `facts` (an infra stop's `cause`, say) and kept a branch. */
export const withStop = (kind: string, facts: Record<string, unknown>, extra: Record<string, unknown> = {}) => (S: Scenario) => {
  const b = ngBundle("failed", S);
  b.item.stop = { ...b.item.stop, kind, facts, ...extra };
  b.item.branch = "kraft/cache-a1b2c3";
};

/** The failed item also ran `n` test scopes, the first `red` failing. */
export const withFailedTests = (n: number, red: number) => (S: Scenario) => { withStop("failed", {})(S); Object.assign(ngBundle("failed", S).item, { test_result: { scopes: testScopes(n, red), passed: red === 0 } }); };

/** The capped item stopped instead by a running-time cap of its own (an item override), reached as its implement task
 *  had run two hours: the sessions before that task and those two hours. An item-wide cap is the one an item override
 *  raises, so its stop names that `limit` (`caps.item_limit`); a task's cap, the sample's, names none. */
export const withCapLimit = (S: Scenario) => {
  const b = ngBundle("capped", S);
  const running_s = runningS(b.item.materialized_chain, b.sessions);
  const minutes = Math.round(running_s / 60);
  const reason = `the work item hit its time cap of ${minutes} minutes`;
  const limit = { path: "", key: "time_cap_minutes", value: minutes };
  const hit = b.events.find((e) => e.type === "time_cap_reached")!;
  hit.payload = { ...hit.payload, scope: "", minutes, reason };
  const stop = [...b.events].reverse().find((e) => e.type === "work_item_needs_human")!;
  stop.payload = { ...stop.payload, reason, limit };
  b.item.stop = { ...b.item.stop, reason, limit: { ...limit, maximum: null } };
  b.item.running_time = { running_s, cap_minutes: minutes };
  return minutes;
};

/** The running item names beads, so Mark complete says they stay open. */
export const withBeads = (...ids: string[]) => (S: Scenario) => { ngBundle("running", S).beads = ids; };

/** The escalated item has an escalation thread with `turns` turns. */
export const withEscalationThread = (turns: number) => (S: Scenario) => {
  const b = ngBundle("failed", S);
  b.item.escalation_threads = [{ thread: 1, session_id: "a".repeat(32), turns, started_at: t(0), ended_at: null, status: "done" }];
};
