// @vitest-environment node
import { beforeEach, describe, expect, it, vi } from "vitest";
import { hydrateInFlight, resetHydrateState, useStore } from "./store";
import { item } from "./testFixtures";
import type { KraftEvent, WorkItem } from "./types";
import type { EventType } from "./types/vocab.generated";

const baseItem = (over: Partial<WorkItem> = {}): WorkItem =>
  item({
    title: "t", chain_template: "quick-task", current_node_id: "env_setup", bead_id: "B-1",
    chain_definition: {
      template_id: "quick-task",
      nodes: [
        { id: "env_setup", tasks: ["on.env.prepare"], gate_after: null },
        { id: "verify", tasks: ["on.test.run"], gate_after: null },
      ],
    },
    ...over,
  });

const ev = (over: Partial<KraftEvent>): KraftEvent => ({
  seq: 1,
  work_item_id: "w1",
  type: "node_started",
  payload: {},
  created_at: "t",
  ...over,
});

beforeEach(() => {
  resetHydrateState();
  useStore.setState({
    workItems: { w1: baseItem() },
    sessionsByItem: {},
    eventsByItem: {},
    lastSeq: 0,
    connection: "connecting",
  });
  // Kraft-5fx.17: vitest 5's restoreAllMocks() only reassigns the spied
  // object's property back to the original function; it no longer clears the
  // mock's resolved-value config too. Zustand's setState copies the *current*
  // hydrateItem reference forward via Object.assign, so a spy on
  // useStore.getState().hydrateItem outlives the property reassignment and
  // keeps returning its old resolved value in later tests. resetAllMocks()
  // clears the config directly, so the shared mock wrapper falls through to
  // its captured original regardless of which object holds the reference.
  vi.resetAllMocks();
});

describe("applyEvent", () => {
  it("node_started sets current_node_id and bumps lastSeq", () => {
    useStore.getState().applyEvent(ev({ seq: 5, type: "node_started", payload: { node_id: "verify" } }));
    const s = useStore.getState();
    expect(s.workItems.w1.current_node_id).toBe("verify");
    expect(s.lastSeq).toBe(5);
    expect(s.eventsByItem.w1).toHaveLength(1);
  });

  it("node_completed records the node as completed", () => {
    useStore.getState().applyEvent(ev({ type: "node_completed", payload: { node_id: "env_setup" } }));
    expect(useStore.getState().workItems.w1.completedNodes).toContain("env_setup");
  });

  it("worker_session_started then _exited upsert one session row", () => {
    const st = useStore.getState();
    st.applyEvent(ev({ seq: 2, type: "worker_session_started", payload: { session_id: "s1", node_id: "env_setup", hook_point: "on.env.prepare" } }));
    st.applyEvent(ev({ seq: 3, type: "worker_session_exited", payload: { session_id: "s1", status: "done" } }));
    const rows = useStore.getState().sessionsByItem.w1;
    expect(rows).toHaveLength(1);
    expect(rows[0].status).toBe("done");
  });

  it("worker_session_exited patches every kind of token in (Ruling 211)", () => {
    const st = useStore.getState();
    const kinds = { tokens_in: 7, tokens_cache_write: 40, tokens_cache_read: 900, tokens_out: 3 };
    st.applyEvent(ev({ seq: 2, type: "worker_session_started", payload: { session_id: "s1", node_id: "verify", hook_point: "on.test.run" } }));
    st.applyEvent(ev({ seq: 3, type: "worker_session_exited", payload: { session_id: "s1", status: "done", ...kinds } }));
    expect(useStore.getState().sessionsByItem.w1[0]).toMatchObject(kinds);
  });

  it("worker_session_created makes the row appear before anything runs", () => {
    // A builtin hook never emits worker_session_started, so without this the row
    // only existed after a REST hydrate — and CurrentNodePanel, seeing no session
    // for the current node, rendered no gate at all (Kraft-dce).
    const st = useStore.getState();
    st.applyEvent(ev({ seq: 2, type: "worker_session_created", payload: { session_id: "s7", node_id: "chain_review", hook_point: "on.chain.review_ready" } }));
    const rows = useStore.getState().sessionsByItem.w1;
    expect(rows).toHaveLength(1);
    expect(rows[0]).toMatchObject({ id: "s7", node_id: "chain_review", hook_point: "on.chain.review_ready", status: "pending" });
  });

  it("a created session survives the exit event that follows it", () => {
    const st = useStore.getState();
    st.applyEvent(ev({ seq: 2, type: "worker_session_created", payload: { session_id: "s7", node_id: "chain_review", hook_point: "on.chain.review_ready" } }));
    st.applyEvent(ev({ seq: 3, type: "worker_session_exited", payload: { session_id: "s7", status: "done" } }));
    const rows = useStore.getState().sessionsByItem.w1;
    expect(rows).toHaveLength(1);
    expect(rows[0].status).toBe("done");
  });

  it("worker_session_created carries the attempt", () => {
    // The row is numbered per (work item, node, hook point) in the DB; without the
    // field on the event the live board fell back to blankSession's hardcoded 1
    // and showed "attempt 1" for every re-run until the next hydrate (Kraft-kq8m).
    const st = useStore.getState();
    st.applyEvent(ev({ seq: 2, type: "worker_session_created", payload: { session_id: "s7", node_id: "mr_checks", hook_point: "on.ci.poll", attempt: 3 } }));
    st.applyEvent(ev({ seq: 3, type: "worker_session_created", payload: { session_id: "s8", node_id: "mr_checks", hook_point: "on.mr.open" } }));
    const rows = useStore.getState().sessionsByItem.w1;
    expect(rows.find((r) => r.id === "s7")!.attempt).toBe(3);
    expect(rows.find((r) => r.id === "s8")!.attempt).toBe(1);
  });

  it("worker_session_created and _started carry thread onto the row", () => {
    // Both events default to blankSession's thread: 1 unless the payload says
    // otherwise -- without `thread` on the wire, a new escalation thread's
    // session was grouped under thread 1 until the next hydrate, and
    // worker_session_started's upsert reset an already-hydrated thread 2 back
    // to 1 (Kraft-atdbw).
    const st = useStore.getState();
    st.applyEvent(ev({ seq: 2, type: "worker_session_created", payload: { session_id: "s7", node_id: "escalation", hook_point: "escalation", thread: 2 } }));
    expect(useStore.getState().sessionsByItem.w1[0].thread).toBe(2);
    st.applyEvent(ev({ seq: 3, type: "worker_session_started", payload: { session_id: "s7", node_id: "escalation", hook_point: "escalation", thread: 2 } }));
    expect(useStore.getState().sessionsByItem.w1[0].thread).toBe(2);
  });

  it("session_unknown sets the session row status to unknown", () => {
    const st = useStore.getState();
    st.applyEvent(ev({ seq: 2, type: "worker_session_started", payload: { session_id: "s1", node_id: "env_setup", hook_point: "on.env.prepare" } }));
    st.applyEvent(ev({ seq: 3, type: "session_unknown", payload: { session_id: "s1" } }));
    const rows = useStore.getState().sessionsByItem.w1;
    expect(rows).toHaveLength(1);
    expect(rows[0].status).toBe("unknown");
  });

  it("session_reattached leaves store state unchanged but records the event", () => {
    const before = useStore.getState().workItems.w1;
    useStore.getState().applyEvent(ev({ seq: 4, type: "session_reattached", payload: { session_id: "s1", pid: 123 } }));
    const after = useStore.getState();
    expect(after.workItems.w1).toBe(before);
    expect(after.sessionsByItem.w1 ?? []).toEqual([]);
    expect(after.eventsByItem.w1).toHaveLength(1);
  });

  it("gate_requested / gate_approved toggle pending_gate", () => {
    const st = useStore.getState();
    st.applyEvent(ev({ seq: 2, type: "gate_requested", payload: { gate: "spec_approval" } }));
    expect(useStore.getState().workItems.w1.pending_gate).toBe("spec_approval");
    // store.request_gate sets needs_human in the DB; the client must mirror it,
    // or the board badge reads "active" while the item waits on a human (Kraft-fnx).
    expect(useStore.getState().workItems.w1.status).toBe("needs_human");
    st.applyEvent(ev({ seq: 3, type: "gate_approved", payload: { gate: "spec_approval" } }));
    expect(useStore.getState().workItems.w1.pending_gate).toBeNull();
    expect(useStore.getState().workItems.w1.status).toBe("active");
  });

  // The server's `kraft.vocab.GATE_CLOSED`: each of these closes a pending gate.
  it.each<[EventType, Record<string, unknown>, string]>([
    ["node_skipped", { node_id: "spec_approval", gate: "spec_approval", note: null }, "active"],
    ["work_item_completed", {}, "completed"],
    ["work_item_abandoned", {}, "abandoned"],
  ])("%s clears a pending gate", (type, payload, status) => {
    const st = useStore.getState();
    st.applyEvent(ev({ seq: 2, type: "gate_requested", payload: { gate: "spec_approval" } }));
    st.applyEvent(ev({ seq: 3, type, payload }));
    expect(useStore.getState().workItems.w1).toMatchObject({ pending_gate: null, status });
  });

  it("gate_rejected keeps the note", () => {
    useStore.getState().applyEvent(ev({ type: "gate_rejected", payload: { gate: "spec_approval", note: "nope" } }));
    expect(useStore.getState().workItems.w1.rejectNote).toBe("nope");
    expect(useStore.getState().workItems.w1.pending_gate).toBeNull();
  });

  it("fix_cycle_started sets the badge", () => {
    useStore.getState().applyEvent(ev({ type: "fix_cycle_started", payload: { node_id: "verify", cycle: 2 } }));
    expect(useStore.getState().workItems.w1.fixCycle).toBe(2);
  });

  it("plan_progress sets the hero task bar's progress", () => {
    useStore
      .getState()
      .applyEvent(ev({ type: "plan_progress", payload: { node_id: "env_setup", task: 3, total: 6, title: "wire the thing" } }));
    expect(useStore.getState().workItems.w1.progress).toEqual({
      current: 3,
      total: 6,
      title: "wire the thing",
      tasks: [],
    });
  });

  it("plan_progress recomputes an existing plan list's states", () => {
    useStore.setState((s) => ({
      workItems: {
        ...s.workItems,
        w1: {
          ...s.workItems.w1,
          progress: {
            current: 1,
            total: 3,
            title: "a",
            tasks: [
              { n: 1, title: "a", state: "current" },
              { n: 2, title: "b", state: "pending" },
              { n: 3, title: "c", state: "pending" },
            ],
          },
        },
      },
    }));
    useStore.getState().applyEvent(ev({ type: "plan_progress", payload: { node_id: "env_setup", task: 2, total: 3, title: "b" } }));
    expect(useStore.getState().workItems.w1.progress?.tasks?.map((t) => t.state)).toEqual([
      "done",
      "current",
      "pending",
    ]);
  });

  // abandoned: a live board holding a row for an item abandoned elsewhere
  // would keep offering actions on a worktree that no longer exists.
  it.each<[EventType, Record<string, unknown>, Partial<WorkItem>]>([
    ["work_item_completed", {}, { status: "completed" }],
    ["work_item_needs_human", { node_id: "verify", reason: "x" }, { status: "needs_human" }],
    ["work_item_abandoned", {}, { status: "abandoned" }],
    ["work_item_rate_limited", { retry_at: "2026-01-01T00:00:00Z", node_id: "n" }, { status: "rate_limited", retry_at: "2026-01-01T00:00:00Z" }],
    ["work_item_waiting", { retry_at: "2026-01-01T00:00:00Z", node_id: "n" }, { status: "waiting", retry_at: "2026-01-01T00:00:00Z" }],
  ])("%s patches the item", (type, payload, patch) => {
    useStore.getState().applyEvent(ev({ type, payload }));
    expect(useStore.getState().workItems.w1).toMatchObject(patch);
  });

  it("work_item_needs_human carries the needs_context question off the live stream", () => {
    // Without this the question arrived only on the next hydrate: the status
    // flipped, no answer box rendered, and on a chain with no fix-loop node the
    // control row's Steer is hard-disabled — a stop with no way to answer it.
    useStore.getState().applyEvent(
      ev({
        type: "work_item_needs_human",
        payload: { node_id: "verify", reason: "needs_context: which database?" },
      }),
    );
    expect(useStore.getState().workItems.w1.needs_context_question).toBe("which database?");
  });

  it("a needs_human stop of any other kind carries no question", () => {
    useStore.getState().applyEvent(
      ev({ type: "work_item_needs_human", payload: { node_id: "verify", reason: "capped out" } }),
    );
    expect(useStore.getState().workItems.w1.needs_context_question).toBeNull();
  });

  it.each<[EventType, Record<string, unknown>, string]>([
    ["work_item_queued", { verb: "resume", from: "paused" }, "queued"],
    ["work_item_blocked", { verb: "resume", from: "paused", on: ["a1"] }, "blocked"],
    ["work_item_unblocked", {}, "queued"],
    ["work_item_dequeued", { why: "paused", detail: null, to: "needs_human" }, "needs_human"],
  ])("%s moves the row's status", (type, payload, status) => {
    useStore.getState().applyEvent(ev({ type, payload }));
    expect(useStore.getState().workItems.w1.status).toBe(status);
  });

  it.each<EventType>(["work_item_resumed", "work_item_retried", "node_started"])(
    "%s clears a stale question",
    (type) => {
      // The field is sticky otherwise: a later, unrelated stop re-renders the
      // old question, and its Answer button posts a /resume the API 409s.
      useStore.getState().applyEvent(
        ev({
          type: "work_item_needs_human",
          payload: { node_id: "verify", reason: "needs_context: which database?" },
        }),
      );
      useStore.getState().applyEvent(ev({ type, payload: { node_id: "verify" } }));
      expect(useStore.getState().workItems.w1.needs_context_question).toBeNull();
    },
  );

  it("work_item_archived sets archived_at/archived_by", () => {
    useStore.setState({ workItems: { w1: baseItem({ status: "completed" }) } });
    useStore.getState().applyEvent(ev({ type: "work_item_archived", payload: { by: "you" } }));
    expect(useStore.getState().workItems.w1.archived_by).toBe("you");
    expect(useStore.getState().workItems.w1.archived_at).toBeTruthy();
  });

  it("work_item_restored clears archived_at/archived_by", () => {
    useStore.setState({
      workItems: { w1: baseItem({ status: "completed", archived_at: "t", archived_by: "you" }) },
    });
    useStore.getState().applyEvent(ev({ type: "work_item_restored", payload: {} }));
    expect(useStore.getState().workItems.w1.archived_at).toBeNull();
    expect(useStore.getState().workItems.w1.archived_by).toBeNull();
  });

  it("unknown type is stored in the timeline, no throw", () => {
    // The cast stands in for an SPA older than its server: it can receive a type it does not know.
    expect(() =>
      useStore.getState().applyEvent(ev({ type: "some_future_event" as EventType, payload: {} })),
    ).not.toThrow();
    expect(useStore.getState().eventsByItem.w1).toHaveLength(1);
  });

  // gate_requested: so a stale deferred_findings roll-up isn't left showing.
  it.each<[string, string, EventType, Record<string, unknown>]>([
    ["work_item_created for an unknown id", "w2", "work_item_created", {}],
    ["chain_loaded for an unknown id", "w2", "chain_loaded", {}],
    ["gate_requested", "w1", "gate_requested", { gate: "human_review_approval" }],
    ["node_skipped", "w1", "node_skipped", { node_id: "spec_approval", gate: "spec_approval" }],
    ["work_item_abandoned", "w1", "work_item_abandoned", {}],
    ["gate_approved", "w1", "gate_approved", { gate: "spec_approval" }],
    ["gate_rejected", "w1", "gate_rejected", { gate: "spec_approval", note: "no" }],
    ["work_item_blocked_by_dependency", "w1", "work_item_blocked_by_dependency", { node_id: "verify", blocked_by: ["B-2"] }],
    ["paused_by_broken_base", "w1", "paused_by_broken_base", { broken_by: "abc", follow_up_bead: null }],
    ["work_item_archived", "w1", "work_item_archived", { by: "you" }],
    ["work_item_restored", "w1", "work_item_restored", {}],
    ["node_started", "w1", "node_started", { node_id: "verify" }],
    ["escalation_message", "w1", "escalation_message", { session_id: "s1" }],
    ["worker_session_paused", "w1", "worker_session_paused", { session_id: "s1" }],
    ["session_unknown", "w1", "session_unknown", { session_id: "s1" }],
    ["worker_session_exited", "w1", "worker_session_exited", { session_id: "s1", status: "done" }],
    ["work_item_blocked", "w1", "work_item_blocked", { verb: "start", from: "paused", on: ["a1"] }],
    ["work_item_unblocked", "w1", "work_item_unblocked", {}],
    ["work_item_dequeued for a blocked item", "w1", "work_item_dequeued", { why: "paused", detail: null, to: "blocked" }],
    ["work_item_needs_human", "w1", "work_item_needs_human", { reason: "r" }],
    ["work_item_resumed", "w1", "work_item_resumed", {}],
    ["work_item_retried", "w1", "work_item_retried", {}],
    ["pause_requested", "w1", "pause_requested", {}],
    ["work_item_waiting", "w1", "work_item_waiting", { retry_at: "2026-10-12T00:00:00Z" }],
    ["work_item_rate_limited", "w1", "work_item_rate_limited", { retry_at: "2026-10-12T00:00:00Z" }],
    ["work_item_completed", "w1", "work_item_completed", {}],
    ["work_item_cancelled", "w1", "work_item_cancelled", { reason: "r" }],
    ["work_item_queued", "w1", "work_item_queued", {}],
    // A takeover moves only display_status, takeover and actions: no reducer patch and no updated_at bump.
    ["takeover_started", "w1", "takeover_started", { session_id: "s1" }],
    ["takeover_ended", "w1", "takeover_ended", { session_id: "s1" }],
    // A must-fix thread resolved elsewhere moves the approve door in `actions`.
    ["thread_updated", "w1", "thread_updated", { thread_id: "t1", state: "resolved" }],
    ["review_submitted", "w1", "review_submitted", { review_id: "r1", gate: "spec_approval", outcome: "comment" }],
  ])("%s triggers hydrateItem", async (_, id, type, payload) => {
    const spy = vi.spyOn(useStore.getState(), "hydrateItem").mockResolvedValue(undefined);
    useStore.getState().applyEvent(ev({ work_item_id: id, type, payload }));
    await new Promise((r) => setTimeout(r));
    expect(spy).toHaveBeenCalledWith(id);
  });

  it("lastSeq never goes backward", () => {
    const st = useStore.getState();
    st.applyEvent(ev({ seq: 10 }));
    st.applyEvent(ev({ seq: 4 }));
    expect(useStore.getState().lastSeq).toBe(10);
  });
});

describe("hydrateItem", () => {
  it("derives completedNodes and fixCycle from the events GET", async () => {
    const api = await import("./api");
    vi.spyOn(api, "getWorkItem").mockResolvedValue({
      ...baseItem(),
      worker_sessions: [],
    } as never);
    vi.spyOn(api, "getEvents").mockResolvedValue([
      ev({ seq: 1, type: "node_completed", payload: { node_id: "env_setup" } }),
      ev({ seq: 2, type: "node_completed", payload: { node_id: "verify" } }),
      ev({ seq: 3, type: "fix_cycle_started", payload: { cycle: 2 } }),
    ]);
    await useStore.getState().hydrateItem("w1");
    const w = useStore.getState().workItems.w1;
    expect(w.completedNodes).toEqual(
      expect.arrayContaining(["env_setup", "verify"]),
    );
    expect(w.fixCycle).toBe(2);
  });
});

describe("hydrateItem races", () => {
  const deferred = <T,>() => {
    let resolve!: (v: T) => void;
    let reject!: (e: unknown) => void;
    const promise = new Promise<T>((res, rej) => ((resolve = res), (reject = rej)));
    return { promise, resolve, reject };
  };
  const flush = () => new Promise((r) => setTimeout(r));
  const full = (over: Partial<WorkItem> = {}) => ({ ...baseItem(over), worker_sessions: [] }) as never;

  it("does not apply a response older than the store's newest event", async () => {
    const api = await import("./api");
    const items = [deferred<never>(), deferred<never>()];
    const events = [deferred<KraftEvent[]>(), deferred<KraftEvent[]>()];
    let round = 0;
    const getItem = vi.spyOn(api, "getWorkItem").mockImplementation(() => items[round].promise);
    vi.spyOn(api, "getEvents").mockImplementation(() => events[round++].promise);
    const done = useStore.getState().hydrateItem("w1");
    useStore.getState().applyEvent(ev({ seq: 5, type: "fix_cycle_started", payload: { cycle: 2 } }));
    items[0].resolve(full({ current_node_id: "env_setup" }));
    events[0].resolve([ev({ seq: 4, type: "node_completed", payload: { node_id: "env_setup" } })]);
    await flush();
    expect(useStore.getState().eventsByItem.w1.map((e) => e.seq)).toEqual([5]);
    expect(useStore.getState().workItems.w1.fixCycle).toBe(2);
    expect(getItem).toHaveBeenCalledTimes(2);
    items[1].resolve(full());
    events[1].resolve([ev({ seq: 4, type: "node_completed", payload: { node_id: "env_setup" } }), ev({ seq: 5, type: "fix_cycle_started", payload: { cycle: 2 } })]);
    await done;
    expect(useStore.getState().eventsByItem.w1.map((e) => e.seq)).toEqual([4, 5]);
  });

  it("coalesces calls made while a round is in flight into one more round", async () => {
    const api = await import("./api");
    const gates: ReturnType<typeof deferred<never>>[] = [];
    const getItem = vi.spyOn(api, "getWorkItem").mockImplementation(() => {
      const d = deferred<never>();
      gates.push(d);
      return d.promise;
    });
    vi.spyOn(api, "getEvents").mockResolvedValue([]);
    const st = useStore.getState();
    const first = st.hydrateItem("w1");
    const rest = [st.hydrateItem("w1"), st.hydrateItem("w1"), st.hydrateItem("w1")];
    await flush();
    expect(getItem).toHaveBeenCalledTimes(1);
    const other = st.hydrateItem("w2");
    await flush();
    expect(getItem).toHaveBeenCalledTimes(2); // w2 is independent
    gates[0].resolve(full());
    await first;
    await flush();
    expect(getItem).toHaveBeenCalledTimes(3); // one trailing round for w1
    gates[2].resolve(full());
    gates[1].resolve(full({ id: "w2" }));
    await Promise.all([...rest, other]);
    expect(getItem).toHaveBeenCalledTimes(3);
    expect(hydrateInFlight()).toBe(0);
  });

  it("a rejected fetch with a waiter leaves nothing behind", async () => {
    const api = await import("./api");
    const first = deferred<never>();
    const getItem = vi
      .spyOn(api, "getWorkItem")
      .mockImplementationOnce(() => first.promise)
      .mockResolvedValue(full());
    vi.spyOn(api, "getEvents").mockResolvedValue([]);
    const st = useStore.getState();
    const a = st.hydrateItem("w1");
    const b = st.hydrateItem("w1");
    const aRejected = expect(a).rejects.toThrow("boom");
    first.reject(new Error("boom"));
    await aRejected;
    await b;
    expect(getItem).toHaveBeenCalledTimes(2);
    await st.hydrateItem("w1");
    expect(getItem).toHaveBeenCalledTimes(3);
    expect(hydrateInFlight()).toBe(0);
  });

  it("stops after three stale rounds and applies nothing", async () => {
    const api = await import("./api");
    const getItem = vi.spyOn(api, "getWorkItem").mockResolvedValue(full({ current_node_id: "env_setup" }));
    vi.spyOn(api, "getEvents").mockResolvedValue([ev({ seq: 1 })]);
    useStore.getState().applyEvent(ev({ seq: 5, type: "fix_cycle_started", payload: { cycle: 2 } }));
    await useStore.getState().hydrateItem("w1");
    expect(getItem).toHaveBeenCalledTimes(3);
    expect(useStore.getState().eventsByItem.w1.map((e) => e.seq)).toEqual([5]);
    expect(useStore.getState().workItems.w1.fixCycle).toBe(2);
  });
});

describe("bootstrap", () => {
  it("fills workItems and sets lastSeq to the cursor", async () => {
    vi.spyOn(await import("./api"), "listWorkItems").mockResolvedValue({
      items: [baseItem({ id: "wa" })],
      cursor: 42,
    });
    await useStore.getState().bootstrap();
    const s = useStore.getState();
    expect(s.workItems.wa).toBeDefined();
    expect(s.lastSeq).toBe(42);
  });

  it("hydrates the needs_human items it lists, so a running escalation is known off the board (W11 · J)", async () => {
    vi.spyOn(await import("./api"), "listWorkItems").mockResolvedValue({
      items: [baseItem({ id: "wa", status: "needs_human" }), baseItem({ id: "wb" })],
      cursor: 1,
    });
    const hydrate = vi.spyOn(useStore.getState(), "hydrateItem").mockResolvedValue();
    await useStore.getState().bootstrap();
    expect(hydrate).toHaveBeenCalledWith("wa");
    expect(hydrate).not.toHaveBeenCalledWith("wb");
  });
});

describe("display_status freshness (ux2 W5 · A.3)", () => {
  it("re-reads an item after an event that moves its status, and not after one that doesn't", async () => {
    const hydrate = vi.spyOn(useStore.getState(), "hydrateItem").mockResolvedValue();
    useStore.setState({ hydrateItem: hydrate });
    useStore.getState().applyEvent(ev({ type: "work_item_cancelled", payload: { reason: "r" } }));
    useStore.getState().applyEvent(ev({ type: "node_completed", payload: { node_id: "env_setup" } }));
    await Promise.resolve();
    expect(hydrate).toHaveBeenCalledTimes(1);
    expect(hydrate).toHaveBeenCalledWith("w1");
  });
});
