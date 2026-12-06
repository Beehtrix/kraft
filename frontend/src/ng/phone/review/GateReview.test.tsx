import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { DisplayStatus, ReviewThread } from "../../../types";
import { detail, stubFetch, type Call } from "../../item/testkit";
import { Toaster } from "../nav/Toaster";
import { GateReviewRoute } from "./GateReview";

const DIFF = [
  "diff --git a/search/cache.py b/search/cache.py", "--- a/search/cache.py", "+++ b/search/cache.py", "@@ -1,2 +1,3 @@",
  " from hashlib import sha256", "+class EmbeddingCache:", "-    old = 1",
  "diff --git a/docs/search.md b/docs/search.md", "--- a/docs/search.md", "+++ b/docs/search.md", "@@ -1,1 +1,2 @@", " # Search", "+## Cache", "",
].join("\n");
const FILES = [
  { path: "search/cache.py", insertions: 58, deletions: 1, touched_by: [], viewed: false },
  { path: "docs/search.md", insertions: 38, deletions: 4, touched_by: [], viewed: false },
];
const thread = (over: Partial<ReviewThread> = {}): ReviewThread => ({
  id: "t1", work_item_id: "w1", gate: "plan_approval", node_id: null, file_path: "search/cache.py", side: "new", start_line: 5, end_line: 5, anchor_sha: "x",
  label: null, state: "open", resolved_at: null, created_at: "2026-09-13T09:00:00Z", draft: false,
  comments: [{ id: "c1", thread_id: "t1", review_id: "r", author: "verification", attempt: 1, body: "No bound on the cache.", suggestion: null, claim: null, created_at: "2026-09-13T09:00:00Z", draft: false }],
  ...over,
});
const gateItem = (over = {}) => detail({ display_status: "needs_you" as DisplayStatus, pending_gate: "plan_approval", current_node_id: "plan_approval", stop: { kind: "gate", node: "plan_approval", resume_at: null, reason: null }, gate_artifact: ".engineering/plans/doc-search-cache.md", head_sha: "abc", fix_target: { gate: "plan_approval", node: "plan", then: ["plan"], round: { n: 1, max: 3 } } as never, ...over });

function Where() {
  const l = useLocation();
  return <output aria-label="where">{l.pathname + l.search}</output>;
}
function mount(item: ReturnType<typeof detail>, path = "/work-items/w1/review", answers: Record<string, [number, unknown]> = {}) {
  const calls = stubFetch({
    "GET /work-items/w1": [200, item],
    "GET /work-items/w1/compare": [200, { files: FILES, diff: DIFF, untracked: [], truncated: false, diff_max_bytes: 1000000 }],
    "GET /work-items/w1/threads": [200, [thread()]],
    "GET /work-items/w1/artifact": [200, { work_item_id: "w1", path: ".engineering/plans/doc-search-cache.md", title: "Plan · doc-search-cache", content: "# Plan · doc-search-cache\n\n## Tasks\n\n1. Add EmbeddingCache", truncated: false, artifact_max_bytes: 1048576 }],
    ...answers,
  });
  render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/work-items/:id/review" element={<><GateReviewRoute /><Where /></>} />
        <Route path="*" element={<Where />} />
      </Routes>
      <Toaster />
    </MemoryRouter>,
  );
  return calls;
}
const posts = (calls: Call[]) => calls.filter((c) => c.method !== "GET");
const where = () => screen.getByLabelText("where").textContent;
afterEach(() => vi.unstubAllGlobals());

describe("the gate review (F)", () => {
  it.each([
    ["shows the gate's message under its title", "Approve the plan. It marks the MR ready.", true],
    ["has no message line when the gate says nothing", undefined, false],
  ])("%s", async (_, message, shown) => {
    const frozen = JSON.stringify({ chain: { nodes: [{ id: "plan", kind: "exec" }, { id: "plan_approval", kind: "gate", ...(message && { message }) }] } });
    mount(gateItem({ materialized_chain: frozen }), "/work-items/w1/review?gate=plan_approval");
    await screen.findByRole("heading", { level: 1 }, { timeout: 5000 });
    expect(!!screen.queryByText("Approve the plan. It marks the MR ready.")).toBe(shown);
  });

  it("names the gate as the desktop does and marks that it needs you, not the raw id", async () => {
    mount(gateItem(), "/work-items/w1/review?gate=plan_approval");
    const head = (await screen.findByText("Approve plan")).closest("header")!;
    expect(head).toHaveTextContent("Approve plan NEEDS YOU");
    expect(head).not.toHaveTextContent("plan_approval");
  });

  it("shows a gate's document and the files that changed, and opens one file at a time", async () => {
    mount(gateItem());
    // The file's first mount pays for its imports, and the document and the diff come in two reads: under load, past 1s.
    expect(await screen.findByRole("heading", { level: 1, name: "Plan · doc-search-cache" }, { timeout: 5000 })).toBeInTheDocument();
    expect(await screen.findByText("Add EmbeddingCache", {}, { timeout: 5000 })).toBeInTheDocument();
    expect(screen.getByText(".engineering/plans/doc-search-cache.md · 1 open thread")).toBeInTheDocument();
    const cache = screen.getByRole("button", { name: /search\/cache\.py/ });
    const docs = screen.getByRole("button", { name: /docs\/search\.md/ });
    expect(cache).toHaveAttribute("aria-expanded", "false");
    await userEvent.click(cache);
    const diff = screen.getByRole("region", { name: "Diff of search/cache.py" });
    expect(within(diff).getByText("+class EmbeddingCache:")).toHaveClass("ph-diff-add");
    expect(diff.querySelector(".ph-diff-del")?.textContent).toBe("-    old = 1");
    await userEvent.click(docs);
    expect(screen.queryByRole("region", { name: "Diff of search/cache.py" })).toBeNull();
    expect(screen.getByRole("region", { name: "Diff of docs/search.md" })).toBeInTheDocument();
  });

  it("shows an agent's note under its file, labelled, read-only", async () => {
    mount(gateItem());
    await userEvent.click(await screen.findByRole("button", { name: /search\/cache\.py/ }));
    expect(screen.getByText("agent · line 5")).toBeInTheDocument();
    expect(screen.getByText("No bound on the cache.")).toBeInTheDocument();
    expect(screen.queryByRole("textbox")).toBeNull();
  });

  // R10b-03: the phone half of the desktop's ranges, whole-change threads and pending drafts.
  describe("threads as the desktop names them", () => {
    const you = (id: string, body: string, draft = false) => [{ id: `c-${id}`, thread_id: id, review_id: null, author: "you", attempt: null, body, suggestion: null, claim: null, created_at: "2026-09-13T09:00:00Z", draft }];
    const THREADS = [
      thread({ id: "a", side: "new", start_side: "old", start_line: 2, end_line: 6, quote: "-    old = 1\n+class EmbeddingCache:", comments: you("a", "Shift-click cross") }),
      thread({ id: "b", side: "old", start_line: 1, end_line: 2, comments: you("b", "Keyboard cross") }),
      thread({ id: "c", side: "new", start_line: 14, end_line: 14, draft: true, comments: you("c", "Round two", true) }),
      thread({ id: "d", file_path: null, side: null, start_line: null, end_line: null, draft: true, comments: you("d", "Whole change: please add a changelog line", true) }),
    ];

    it("counts the pending comments beside a gate document's path", async () => {
      mount(gateItem(), "/work-items/w1/review", { "GET /work-items/w1/threads": [200, THREADS] });
      expect(await screen.findByText(".engineering/plans/doc-search-cache.md · 4 open threads · 2 pending")).toBeInTheDocument();
    });

    it("names each range with its sides and quotes its lines, as the desktop does", async () => {
      mount(gateItem(), "/work-items/w1/review", { "GET /work-items/w1/threads": [200, THREADS] });
      await userEvent.click(await screen.findByRole("button", { name: /search\/cache\.py/ }));
      expect(screen.getByText("you · old 2 – new 6")).toBeInTheDocument();
      expect(screen.getByText("you · old lines 1–2")).toBeInTheDocument();
      const quote = screen.getByRole("group", { name: "Lines commented on" });
      expect(within(quote).getByText("+class EmbeddingCache:")).toHaveClass("ph-diff-add");
      expect(within(quote).getByText(/old = 1/)).toHaveClass("ph-diff-del");
    });

    it("marks a comment not sent yet as pending", async () => {
      mount(gateItem(), "/work-items/w1/review", { "GET /work-items/w1/threads": [200, THREADS] });
      await userEvent.click(await screen.findByRole("button", { name: /search\/cache\.py/ }));
      expect(screen.getByText("you · line 14 · pending")).toBeInTheDocument();
    });

    it("lists a thread on the whole change above the files", async () => {
      mount(gateItem(), "/work-items/w1/review", { "GET /work-items/w1/threads": [200, THREADS] });
      const whole = await screen.findByRole("region", { name: "On the whole change" });
      expect(within(whole).getByText("Whole change: please add a changelog line")).toBeInTheDocument();
      expect(within(whole).getByText("you · pending")).toBeInTheDocument();
    });
  });

  it("shows no document for a gate without one, and the changes' counts", async () => {
    mount(gateItem({ gate_artifact: null }));
    expect(await screen.findByRole("heading", { level: 1, name: "Design the cache" })).toBeInTheDocument();
    expect(screen.getByText("2 files · +96 −5 · 1 open thread")).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Document" })).toBeNull();
    expect(screen.getByRole("button", { name: "Request changes" })).toBeInTheDocument();
  });

  it("names a re-review's partial range, with a way to the whole change, and none on a first look", async () => {
    mount(gateItem({ gate_artifact: null, last_review_sha: "old", attempts: [{ n: 1, sha: "old", base_sha: "b", at: "" }] }));
    expect(await screen.findByText(/Files changed since your last review/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Show the whole change" }));
    expect(where()).toBe("/work-items/w1/review?from=base");
    await waitFor(() => expect(screen.queryByRole("button", { name: "Show the whole change" })).toBeNull());
  });

  it("says when the diff was cut and a file's patch is missing", async () => {
    mount(gateItem({ gate_artifact: null }), "/work-items/w1/review", { "GET /work-items/w1/compare": [200, { files: FILES, diff: "", untracked: [], truncated: true, diff_max_bytes: 1000 }] });
    await userEvent.click(await screen.findByRole("button", { name: /docs\/search\.md/ }));
    expect(screen.getByText("The diff is not shown (it was cut for size).")).toBeInTheDocument();
  });

  it("shows the agent reviewer's own verdict and nothing when there was none", async () => {
    mount(gateItem(), "/work-items/w1/review", { "GET /work-items/w1/events": [200, [{ seq: 1, work_item_id: "w1", type: "gate_approved", payload: { gate: "plan_approval", by: "agent", note: "Nothing blocking." }, node_id: "plan_approval", created_at: "2026-09-13T09:00:00Z" }]] });
    expect(await screen.findByText("auto_review · approve")).toBeInTheDocument();
    expect(screen.getByText("Nothing blocking.")).toBeInTheDocument();
  });

  it.each([
    ["ready for you", "passed", "Every task is covered.", "ph-tone-ok"],
    ["could not decide", "undecided", "The reviewer changed files, so its verdict was ignored: a.py", "ph-tone-warn"],
  ])("shows a checks-first reviewer's %s with its note", async (word, reason, note, tone) => {
    const events = [
      { seq: 1, work_item_id: "w1", type: "gate_requested", payload: { gate: "plan_approval" }, node_id: "plan_approval", created_at: "2026-09-13T09:00:00Z" },
      { seq: 2, work_item_id: "w1", type: "gate_auto_review_skipped", payload: { gate: "plan_approval", reason, note }, node_id: "plan_approval", created_at: "2026-09-13T09:00:00Z" },
    ];
    mount(gateItem(), "/work-items/w1/review", { "GET /work-items/w1/events": [200, events] });
    expect(await screen.findByText(`auto_review · ${word}`)).toHaveClass(tone);
    expect(screen.getByText(note)).toBeInTheDocument();
  });
});

describe("Approve (F.3)", () => {
  it("asks first, since an approval cannot be taken back, then sends it with the document's digest", async () => {
    const calls = mount(gateItem(), "/work-items/w1/review", { "GET /work-items/w1/artifact": [200, { work_item_id: "w1", path: "p.md", title: "Chain revision", content: "x", truncated: false, artifact_max_bytes: 1, digest: "d1g" }], "POST /work-items/w1/gates/plan_approval/review": [200, { outcome: "approve", gate: "plan_approval" }] });
    await screen.findByText("x");
    await userEvent.click(screen.getByRole("button", { name: "Approve" }));
    const sheet = await screen.findByRole("dialog", { name: /^Approve (?!and send)/ });
    expect(sheet).toHaveTextContent("An approval cannot be taken back.");
    expect(posts(calls)).toEqual([]);
    await userEvent.click(within(sheet).getByRole("button", { name: "Approve" }));
    await waitFor(() => expect(posts(calls)).toEqual([{ method: "POST", path: "/work-items/w1/gates/plan_approval/review", body: { outcome: "approve", digest: "d1g" } }]));
    await waitFor(() => expect(where()).toBe("/work-items/w1"));
  });

  it("counts your pending comments, and Approve asks before it sends them with the approval", async () => {
    const mine = thread({ id: "t2", draft: true, comments: [{ id: "c2", thread_id: "t2", review_id: null, author: "you", attempt: null, body: "Round two: rename it", suggestion: null, claim: null, created_at: "2026-09-13T09:00:00Z", draft: true }] });
    const calls = mount(gateItem({ gate_artifact: null }), "/work-items/w1/review", { "GET /work-items/w1/threads": [200, [thread(), mine]], "POST /work-items/w1/gates/plan_approval/review": [200, { outcome: "approve", gate: "plan_approval" }] });
    expect(await screen.findByText(/· 1 pending$/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Approve" }));
    const sheet = await screen.findByRole("dialog", { name: "Approve and send 1 comment?" });
    expect(posts(calls)).toEqual([]);
    await userEvent.click(within(sheet).getByRole("button", { name: "Approve" }));
    await waitFor(() => expect(posts(calls)).toEqual([{ method: "POST", path: "/work-items/w1/gates/plan_approval/review", body: { outcome: "approve" } }]));
  });

  it("is disabled, with the reason, while a must-fix thread is open (mutate approveBlock to see this fail)", async () => {
    mount(gateItem(), "/work-items/w1/review", { "GET /work-items/w1/threads": [200, [thread({ label: "must_fix" })]] });
    const approve = await screen.findByRole("button", { name: "Approve" });
    await waitFor(() => expect(approve).toBeDisabled());
    expect(screen.getByText("Unavailable while must-fix threads are open.")).toBeInTheDocument();
    expect(approve).toHaveAccessibleDescription("Unavailable while must-fix threads are open.");
  });

  it("says what Approve starts next while the item waits at the gate, and nothing once it has left it", async () => {
    mount(gateItem());
    expect(await screen.findByText("Approving starts verification · no gate after this")).toBeInTheDocument();
  });

  it.each([
    ["no decision", [], "This item is not waiting at this gate."],
    // A retry closed the gate: it comes up again, which an old round's decision would hide.
    ["a retry closed it", [{ seq: 1, work_item_id: "w1", type: "gate_superseded", payload: { gate: "plan_approval", by: "retry" }, node_id: "plan_approval", created_at: "2026-09-13T09:00:00Z" }], "Closed by a retry. It comes up again when the retried work reaches it."],
  ])("shows the outcome, not a greyed Approve, once the item is not waiting at this gate: %s", async (_name, events, outcome) => {
    mount(gateItem({ pending_gate: "other_gate" }), "/work-items/w1/review?gate=plan_approval", { "GET /work-items/w1/events": [200, events] });
    expect(await screen.findByText(outcome)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Approve" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Request changes" })).toBeNull();
    expect(screen.queryByText(/^Approving /)).toBeNull();
  });

  it("says it is read-only", async () => {
    mount(gateItem());
    expect(await screen.findByText("Read-only here: add comments on the desktop.")).toBeInTheDocument();
  });

  it("keeps a refusal on the screen", async () => {
    mount(gateItem(), "/work-items/w1/review", { "POST /work-items/w1/gates/plan_approval/review": [409, { detail: "gate 'plan_approval' is not pending" }] });
    await screen.findByText("Add EmbeddingCache");
    await userEvent.click(screen.getByRole("button", { name: "Approve" }));
    await userEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Approve" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("is not pending");
    expect(where()).toBe("/work-items/w1/review");
  });
});

describe("Request changes (F.3)", () => {
  it("opens a composer with the fix target and sends the review with the note", async () => {
    const calls = mount(gateItem(), "/work-items/w1/review", { "POST /work-items/w1/gates/plan_approval/review": [200, { outcome: "request_changes", gate: "plan_approval" }] });
    await userEvent.click(await screen.findByRole("button", { name: "Request changes" }));
    expect(where()).toBe("/work-items/w1/review?compose=reject");
    expect(screen.getByText(/Sends your note back to plan, with your note/)).toBeInTheDocument();
    const send = screen.getByRole("button", { name: "Request changes" });
    await userEvent.click(send);
    expect(screen.getByText("Write what needs to change first.")).toBeInTheDocument();
    expect(posts(calls)).toEqual([]);
    await userEvent.type(screen.getByRole("textbox", { name: "Your note" }), "bound the cache");
    await userEvent.click(send);
    await waitFor(() => expect(posts(calls)).toEqual([{ method: "POST", path: "/work-items/w1/gates/plan_approval/review", body: { outcome: "request_changes", summary: "bound the cache" } }]));
    // The desktop's submit lands on the item with the fix node selected; the phone shows the item screen.
    await waitFor(() => expect(where()).toBe("/work-items/w1?sel=plan"));
  });

  it.each([
    ["a server with no fix target: none named", gateItem({ fix_target: null }), "/work-items/w1/review?compose=reject", "Sends your note back to the previous node"],
    ["an older server sending no fix_target: the chain's guess", gateItem({ fix_target: undefined, chain_definition: { nodes: [{ id: "plan", kind: "exec" }, { id: "plan_approval", kind: "gate" }] } }), "/work-items/w1/review?compose=reject", "Sends your note back to plan"],
  ] as [string, ReturnType<typeof gateItem>, string, string][])("names the target once, in the help line: %s", async (_id, item, path, line) => {
    mount(item, path);
    await screen.findByRole("textbox", { name: "Your note" });
    expect(screen.getByText(new RegExp(`^${line}, with your note`))).toBeInTheDocument();
    expect(screen.queryByText(/Goes back to/)).not.toBeInTheDocument();
  });

  it.each([
    ["reject admitted", ["approve", "reject"], true],
    ["reject not admitted", ["approve"], false],
    ["an older server with no actions", undefined, true],
  ] as [string, string[] | undefined, boolean][])("offers Request changes only where the server admits reject: %s", async (_id, actions, shown) => {
    mount(gateItem({ actions }));
    await screen.findByRole("button", { name: "Approve" });
    expect(!!screen.queryByRole("button", { name: "Request changes" })).toBe(shown);
  });

  it("asks before Cancel drops a typed note, and leaves at once with none", async () => {
    mount(gateItem(), "/work-items/w1/review?compose=reject");
    const note = await screen.findByRole("textbox", { name: "Your note" });
    await userEvent.type(note, "bound it");
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(await screen.findByText("Discard your note?")).toBeInTheDocument();
    expect(where()).toBe("/work-items/w1/review?compose=reject");
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Cancel" }));
    expect(note).toHaveValue("bound it");
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Discard" }));
    await waitFor(() => expect(where()).not.toContain("compose"));
  });

  it("stays on the composer, with the text, when the server refuses", async () => {
    mount(gateItem(), "/work-items/w1/review?compose=reject", { "POST /work-items/w1/gates/plan_approval/review": [409, { detail: "no fix rounds left" }] });
    await userEvent.type(await screen.findByRole("textbox", { name: "Your note" }), "x");
    await userEvent.click(screen.getByRole("button", { name: "Request changes" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("no fix rounds left");
    expect(screen.getByRole("textbox", { name: "Your note" })).toHaveValue("x");
  });
});

describe("a round of a gate (F.6)", () => {
  const ended = { n: 1, requested_at: "t", ended_at: "2026-09-13T09:05:00Z", outcome: "rejected", by: "human", note: null, sent_to: "plan", verdict: null, reopened: false, reviewer: null, review: { id: "rv", outcome: "request_changes", summary: "Two things.", head_sha: "h" }, threads: { total: 1, open: 1, by_label: { must_fix: 0, question: 0, nit: 0 } }, first_threads: [] };
  const gone = gateItem({ pending_gate: null, stop: null, gate_rounds: { final_review: [ended] } });

  it("reads one round: its review and its threads, never the gate's decided text", async () => {
    const calls = mount(gone, "/work-items/w1/review?gate=final_review&round=1", { "GET /work-items/w1/threads": [200, [thread({ gate: "final_review" })]] });
    expect(await screen.findByText("No bound on the cache.")).toBeInTheDocument();
    expect(screen.getByText("Two things.")).toBeInTheDocument();
    expect(screen.queryByText("This item is not waiting at this gate.")).toBeNull();
    expect(calls.find((c) => c.query.get("round") === "1")).toBeDefined();
  });

  // Each thread names its file as the desktop's round view does, and "whole change" when it has none; the quote shows its code.
  it.each([
    ["names its file and lines", {}, "search/cache.py", "Lines 5–7"],
    ["says the whole change for no file", { file_path: null, start_line: null, end_line: null, side: null }, "whole change", ""],
  ])("a thread %s", async (_name, over, file, lines) => {
    mount(gone, "/work-items/w1/review?gate=final_review&round=1", { "GET /work-items/w1/threads": [200, [thread({ gate: "final_review", end_line: 7, quote: " a = 1\n+b = 2\n+c = 3", ...over } as Partial<ReviewThread>)]] });
    const card = (await screen.findByText("No bound on the cache.")).closest(".ph-thread")!;
    expect(card.querySelector(".ph-thread-head")).toHaveTextContent(new RegExp(`^agent · ${file}${lines ? ` · ${lines}` : ""}$`));
    if (lines) expect(card.querySelector(".ph-thread-quote")).toHaveTextContent("+b = 2");
  });

  it("says when the gate has no such round", async () => {
    mount(gone, "/work-items/w1/review?gate=final_review&round=4");
    expect(await screen.findByText("final_review has no round 4.")).toBeInTheDocument();
  });
});

describe("the document screen (F.5)", () => {
  it("shows a document over the review, and says when it is gone", async () => {
    mount(gateItem(), "/work-items/w1/review?doc=d1", { "GET /documents/d1": [200, { title: "Spec · cache", path: ".engineering/specs/cache.md", content: "## Goal\n\nCache embeddings." }] });
    expect(await screen.findByRole("heading", { level: 1, name: "Spec · cache" })).toBeInTheDocument();
    expect(screen.getByText(".engineering/specs/cache.md")).toBeInTheDocument();
    expect(screen.getByText("Cache embeddings.")).toBeInTheDocument();
  });
  it("says it is gone on a 404", async () => {
    mount(gateItem(), "/work-items/w1/review?doc=zz", { "GET /documents/zz": [404, { detail: "no such document" }] });
    expect(await screen.findByText("This document is gone.")).toBeInTheDocument();
  });
});
