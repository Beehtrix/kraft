import { render as rtlRender, screen, waitFor } from "@testing-library/react";
import type { ReactElement } from "react";
import type { ItemAction } from "../../types/vocab.generated";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { MemoryRouter, useLocation } from "react-router-dom";
import { Banner, QuestionCard } from "./Banner";
import { acceptWrites, detail, stubFetch } from "./testkit";
import { sinceTime } from "../../format";

/** The writes these pages send; any other write is refused. */
const WRITES = acceptWrites("PATCH /work-items/w1", "POST /work-items/w1/resume", "POST /work-items/w1/retry", "POST /work-items/w1/ci-rerun");

afterEach(() => vi.unstubAllGlobals());
// The banner's Review navigates: every render is inside a router.
const render = (ui: ReactElement) => rtlRender(ui, { wrapper: MemoryRouter });
const Where = () => <span data-testid="where">{useLocation().pathname + useLocation().search}</span>;
const stop = (kind: string, over = {}) => ({ kind, node: "verification", task: null, resume_at: null, reason: null, ...over }) as never;

describe("Banner", () => {
  it("shows a gate stop with Review, which opens that gate's review with its brief (GR-5)", async () => {
    render(<><Banner item={detail({ display_status: "needs_you", stop: stop("gate", { node: "final_review" }), pending_gate: "final_review" })} onRaise={() => {}} reload={() => {}} /><Where /></>);
    expect(screen.getByRole("status")).toHaveTextContent("Waiting for you to approve final review.");
    await userEvent.click(screen.getByRole("button", { name: "Review" }));
    expect(screen.getByTestId("where")).toHaveTextContent("/work-items/w1/review?gate=final_review&doc=1");
  });

  it("shows a budget stop with Raise cap, which opens the budget editor in Config", async () => {
    const onRaise = vi.fn();
    render(<Banner item={detail({ display_status: "needs_you", stop: stop("budget", { reason: "Running time hit its 8h cap", scope: "work_item" }) })} onRaise={onRaise} reload={() => {}} />);
    expect(screen.getByRole("status")).toHaveTextContent("Stopped at verification. Running time hit its 8h cap.");
    await userEvent.click(screen.getByRole("button", { name: "Raise cap" }));
    expect(onRaise).toHaveBeenCalled();
  });

  it("says where it stopped before a two-sentence reason, not tacked on after it", () => {
    render(<Banner item={detail({ display_status: "needs_you", stop: stop("budget", { node: "plan", reason: "budget cap reached: $0.035 spent on this work item, cap $0.030. Nothing new was started; a running agent was not interrupted.", scope: "work_item" }) })} onRaise={() => {}} reload={() => {}} />);
    expect(screen.getByRole("status")).toHaveTextContent(/^✦Stopped at plan\. Budget cap reached: \$0\.035 spent on this work item, cap \$0\.030\. Nothing new was started; a running agent was not interrupted\.Raise cap$/);
  });

  it("offers no raise for a budget stop the item cannot raise, and says where it is raised", () => {
    // The daily cap, though the item is at its own $5 too: /budget/raise would answer 409.
    render(<Banner item={detail({ display_status: "needs_you", stop: stop("budget", { reason: "budget cap reached: $50.00 spent on today, across every work item, cap $50.00.", scope: "daily" }), budget_cap: { cap_usd: 5, source: "item", spent_usd: 5 } })} onRaise={() => {}} reload={() => {}} />);
    expect(screen.queryByRole("button")).toBeNull();
    expect(screen.getByRole("status")).toHaveTextContent("The item can't raise this cap: the policy or the chain sets it.");
  });

  // The server's `actions` (F4): a raise it would refuse is no button; the header's Retry is the way on.
  it.each([
    ["a budget stop on the item's own cap, raise_budget not listed", stop("budget", { scope: "work_item" }), ["retry", "cancel"]],
    ["a cap stop naming its limit, retry not listed", stop("cap", { limit: { path: "", key: "time_cap_minutes", value: 60, maximum: null } }), ["cancel"]],
    // A policy limit's editor PATCHes, then retries: /budget/raise is not its door.
    ["a policy budget_usd stop, retry not listed", stop("budget", { scope: "usd", limit: { path: "", key: "budget_usd", value: 0.01, maximum: null } }), ["raise_budget", "cancel"]],
  ] as const)("offers no raise for %s", (_name, s, actions) => {
    render(<Banner item={detail({ display_status: "needs_you", stop: s, actions: [...actions] })} onRaise={() => {}} reload={() => {}} />);
    expect(screen.queryByRole("button", { name: "Raise cap" })).toBeNull();
    // A budget the item could raise says why there is no Raise, not that the policy or the chain sets it.
    if ((s as { kind: string }).kind === "budget") expect(screen.getByRole("status")).toHaveTextContent(/Kraft takes no raise for it right now\.$/);
  });

  it("opens Config, labelled so, for a cap stop that names no limit to raise", async () => {
    const onRaise = vi.fn();
    render(<Banner item={detail({ display_status: "needs_you", stop: stop("cap", { reason: "gate review waited past its timeout" }) })} onRaise={onRaise} reload={() => {}} />);
    expect(screen.queryByRole("button", { name: "Raise cap" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Open config" }));
    expect(onRaise).toHaveBeenCalled();
  });

  // A fix loop at its cap on merge-request CI: Re-run CI beside the raise, only where the server lists rerun_ci.
  describe("re-running CI from a cap stop", () => {
    const LIMIT = { path: "merge_request_feedback", key: "max_attempts", value: 3, maximum: null };
    const capped = (over = {}, actions?: ItemAction[]) => detail({ display_status: "needs_you", stop: stop("cap", { node: "merge_request_feedback", reason: "fix loop exhausted", ...over }), ...(actions ? { actions } : {}) });
    const RERUN: ItemAction[] = ["retry", "rerun_ci", "escalate", "cancel"];

    it.each([
      ["naming its limit, beside Raise cap", { limit: LIMIT }, "Raise cap"],
      ["naming no limit, beside Open config", {}, "Open config"],
    ])("offers Re-run CI on a cap stop %s", (_name, over, other) => {
      render(<Banner item={capped(over, RERUN)} onRaise={() => {}} reload={() => {}} />);
      expect(screen.getByRole("button", { name: "Re-run CI" })).toBeInTheDocument();
      expect(screen.getByRole("button", { name: other })).toBeInTheDocument();
    });

    it.each([
      ["the server not listing rerun_ci", capped({ limit: LIMIT }, ["retry", "escalate", "cancel"])],
      ["an older server sending no actions", capped({ limit: LIMIT })],
      ["a budget stop, rerun_ci listed", detail({ display_status: "needs_you", stop: stop("budget", { scope: "work_item" }), actions: [...RERUN, "raise_budget"] })],
    ])("offers no Re-run CI for %s", (_name, item) => {
      render(<Banner item={item} onRaise={() => {}} reload={() => {}} />);
      expect(screen.queryByRole("button", { name: "Re-run CI" })).toBeNull();
    });

    it("posts the re-run, then reloads", async () => {
      const calls = stubFetch(WRITES);
      const reload = vi.fn();
      render(<Banner item={capped({ limit: LIMIT }, RERUN)} onRaise={() => {}} reload={reload} />);
      await userEvent.click(screen.getByRole("button", { name: "Re-run CI" }));
      await waitFor(() => expect(reload).toHaveBeenCalled());
      expect(calls.filter((c) => c.method !== "GET")).toEqual([{ method: "POST", path: "/work-items/w1/ci-rerun", body: { reason: "re-run by a person: CI failed outside the code" } }]);
    });

    it("takes one click while the re-run is on its way", async () => {
      vi.stubGlobal("fetch", vi.fn(() => new Promise(() => {})));
      render(<Banner item={capped({ limit: LIMIT }, RERUN)} onRaise={() => {}} reload={() => {}} />);
      await userEvent.click(screen.getByRole("button", { name: "Re-run CI" }));
      expect(screen.getByRole("button", { name: "Re-run CI" })).toBeDisabled();
    });

    it("shows why the server refused it, and does not reload", async () => {
      stubFetch({ "POST /work-items/w1/ci-rerun": [409, { detail: "CI is success: nothing failed to re-run" }] });
      const reload = vi.fn();
      render(<Banner item={capped({ limit: LIMIT }, RERUN)} onRaise={() => {}} reload={reload} />);
      await userEvent.click(screen.getByRole("button", { name: "Re-run CI" }));
      expect(await screen.findByRole("alert")).toHaveTextContent("CI is success: nothing failed to re-run");
      expect(reload).not.toHaveBeenCalled();
    });
  });

  describe("raising the limit a cap stop names", () => {
    const capped = (limit: object) => detail({ display_status: "needs_you", stop: stop("cap", { reason: "verify.fix_loop exhausted after 3 fix cycle(s)", limit }) });
    const mount = (limit: object, answers = {}) => {
      const calls = stubFetch({ ...WRITES, ...answers });
      const reload = vi.fn();
      const onRaise = vi.fn();
      render(<Banner item={capped(limit)} onRaise={onRaise} reload={reload} />);
      return { calls, reload, onRaise };
    };
    const writes = (calls: { method: string }[]) => calls.filter((c) => c.method !== "GET");

    it.each([
      [{ path: "verification", key: "max_attempts", value: 3, maximum: 5 }, "4", { policy: { paths: { verification: { max_attempts: 4 } } } }],
      [{ path: "verification", key: "timeout_minutes", value: 30, maximum: null }, "45", { policy: { paths: { verification: { timeout_minutes: 45 } } } }],
      [{ path: "", key: "time_cap_minutes", value: 60, maximum: 120 }, "90", { policy: { time_cap_minutes: 90 } }],
      [{ path: "", key: "total_time_cap_minutes", value: 60, maximum: null }, "480", { policy: { total_time_cap_minutes: 480 } }],
    ])("%j: Save & retry patches the item's policy, then retries, then reloads", async (limit, typed, body) => {
      const { calls, reload, onRaise } = mount(limit);
      await userEvent.click(screen.getByRole("button", { name: "Raise cap" }));
      expect(onRaise).not.toHaveBeenCalled();
      const input = screen.getByRole("spinbutton");
      await userEvent.clear(input);
      await userEvent.type(input, typed);
      await userEvent.click(screen.getByRole("button", { name: "Save & retry" }));
      await waitFor(() => expect(reload).toHaveBeenCalled());
      expect(writes(calls)).toEqual([{ method: "PATCH", path: "/work-items/w1", body }, { method: "POST", path: "/work-items/w1/retry", body: {} }]);
      expect(screen.queryByRole("dialog")).toBeNull();
    });

    it("keeps the item's other policy overrides: a PATCH policy replaces the whole override", async () => {
      const calls = stubFetch(WRITES);
      const policy_override = { budget_usd: 5, max_attempts: 4, paths: { verification: { timeout_minutes: 30 }, review: { max_attempts: 2 } } };
      render(<Banner item={{ ...capped({ path: "verification", key: "max_attempts", value: 3, maximum: 5 }), policy_override }} onRaise={() => {}} reload={() => {}} />);
      await userEvent.click(screen.getByRole("button", { name: "Raise cap" }));
      await userEvent.clear(screen.getByRole("spinbutton"));
      await userEvent.type(screen.getByRole("spinbutton"), "5");
      await userEvent.click(screen.getByRole("button", { name: "Save & retry" }));
      await waitFor(() => expect(writes(calls)).toHaveLength(2));
      expect(writes(calls)[0]).toMatchObject({ body: { policy: { budget_usd: 5, max_attempts: 4, paths: { verification: { timeout_minutes: 30, max_attempts: 5 }, review: { max_attempts: 2 } } } } });
    });

    it("shows the current value and the maximum, and saves only a value above the current one", async () => {
      mount({ path: "verification", key: "max_attempts", value: 3, maximum: 5 });
      await userEvent.click(screen.getByRole("button", { name: "Raise cap" }));
      expect(screen.getByRole("dialog", { name: "Raise fix attempts on verification" })).toHaveTextContent("Now 3. Maximum 5.");
      expect(screen.getByRole("button", { name: "Save & retry" })).toBeDisabled();
      await userEvent.type(screen.getByRole("spinbutton"), "{backspace}2");
      expect(screen.getByRole("button", { name: "Save & retry" })).toBeDisabled();
      await userEvent.type(screen.getByRole("spinbutton"), "{backspace}4");
      expect(screen.getByRole("button", { name: "Save & retry" })).toBeEnabled();
    });

    it("shows a refusal inline and does not retry", async () => {
      const { calls, reload } = mount({ path: "verification", key: "max_attempts", value: 3, maximum: 5 }, { "PATCH /work-items/w1": [422, { detail: "policy.paths.verification.max_attempts: 6 exceeds the maximum 5" }] });
      await userEvent.click(screen.getByRole("button", { name: "Raise cap" }));
      await userEvent.type(screen.getByRole("spinbutton"), "{backspace}6");
      await userEvent.click(screen.getByRole("button", { name: "Save & retry" }));
      const alert = await screen.findByRole("alert");
      expect(alert).toHaveTextContent("6 exceeds the maximum 5");
      // The server's refusal describes the field, but what was typed is not invalid.
      expect(screen.getByRole("spinbutton")).not.toHaveAttribute("aria-invalid", "true");
      expect(screen.getByRole("spinbutton")).toHaveAttribute("aria-describedby", alert.id);
      expect(writes(calls).map((c) => c.method)).toEqual(["PATCH"]);
      expect(reload).not.toHaveBeenCalled();
      expect(screen.getByRole("dialog")).toBeInTheDocument();
    });

    it("says the limit was raised when only the retry is refused", async () => {
      const { reload } = mount({ path: "", key: "time_cap_minutes", value: 60, maximum: null }, { "POST /work-items/w1/retry": [409, { detail: "all 2 slots are busy" }] });
      await userEvent.click(screen.getByRole("button", { name: "Raise cap" }));
      await userEvent.type(screen.getByRole("spinbutton"), "{backspace}{backspace}90");
      await userEvent.click(screen.getByRole("button", { name: "Save & retry" }));
      expect(await screen.findByRole("alert")).toHaveTextContent("Raised to 90, but the retry failed: all 2 slots are busy");
      expect(reload).not.toHaveBeenCalled();
    });
  });

  describe("a policy budget_usd stop (Kraft-9d8b2.59)", () => {
    const budgeted = (limit: object) => detail({ display_status: "needs_you", stop: stop("budget", { reason: "budget_usd reached: $5.00 spent in the work item, cap $5.00", limit }) });
    const mount = (limit: object, answers = {}) => {
      const calls = stubFetch({ ...WRITES, ...answers });
      const reload = vi.fn();
      const onRaise = vi.fn();
      render(<Banner item={budgeted(limit)} onRaise={onRaise} reload={reload} />);
      return { calls, reload, onRaise };
    };

    it("Raise cap opens a dollar editor that patches the policy and retries, never /budget/raise", async () => {
      const { calls, reload, onRaise } = mount({ path: "", key: "budget_usd", value: 5, maximum: 25 });
      await userEvent.click(screen.getByRole("button", { name: "Raise cap" }));
      expect(onRaise).not.toHaveBeenCalled();
      expect(screen.getByRole("dialog", { name: "Raise budget cap" })).toHaveTextContent("Now $5. Maximum $25.");
      const input = screen.getByRole("textbox");
      expect(screen.getByRole("button", { name: "Save & retry" })).toBeDisabled();
      await userEvent.clear(input);
      await userEvent.type(input, "7.5");
      await userEvent.click(screen.getByRole("button", { name: "Save & retry" }));
      await waitFor(() => expect(reload).toHaveBeenCalled());
      expect(calls.filter((c) => c.method !== "GET")).toEqual([{ method: "PATCH", path: "/work-items/w1", body: { policy: { budget_usd: 7.5 } } }, { method: "POST", path: "/work-items/w1/retry", body: {} }]);
    });

    it("takes cents, and a value that is not above the current cap stays unsaveable", async () => {
      mount({ path: "", key: "budget_usd", value: 0.001, maximum: null });
      await userEvent.click(screen.getByRole("button", { name: "Raise cap" }));
      const input = screen.getByRole("textbox");
      await userEvent.clear(input);
      await userEvent.type(input, "0.001");
      expect(screen.getByRole("button", { name: "Save & retry" })).toBeDisabled();
      await userEvent.clear(input);
      await userEvent.type(input, "0.05");
      expect(screen.getByRole("button", { name: "Save & retry" })).toBeEnabled();
    });

    // Number() took "0x10" as $16 and "1e3" as $1000, and a number field turned "0,5" into 05 and saved $5 (R13b-01).
    it.each([
      ["a comma-decimal 0,5", "0,5", 0.5],
      ["a grouped 1,000.50", "1,000.50", 1000.5],
      ["a leading dollar sign", "$7.5", 7.5],
    ])("reads %s as dollars the way the budget editor does", async (_, typed, saved) => {
      const { calls, reload } = mount({ path: "", key: "budget_usd", value: 0.05, maximum: null });
      await userEvent.click(screen.getByRole("button", { name: "Raise cap" }));
      const input = screen.getByRole("textbox");
      await userEvent.clear(input);
      await userEvent.type(input, typed);
      await userEvent.click(screen.getByRole("button", { name: "Save & retry" }));
      await waitFor(() => expect(reload).toHaveBeenCalled());
      expect(calls.find((c) => c.method === "PATCH")!.body).toEqual({ policy: { budget_usd: saved } });
    });

    it("keeps Save off above the policy maximum and says the maximum, not the dollars hint", async () => {
      const { calls } = mount({ path: "", key: "budget_usd", value: 5, maximum: 25 });
      await userEvent.click(screen.getByRole("button", { name: "Raise cap" }));
      const input = screen.getByRole("textbox");
      await userEvent.clear(input);
      await userEvent.type(input, "30");
      expect(screen.getByRole("button", { name: "Save & retry" })).toBeDisabled();
      expect(screen.getByRole("dialog")).toHaveTextContent("Now $5. Maximum $25.");
      expect(screen.getByRole("dialog")).not.toHaveTextContent("Type the amount plainly");
      await userEvent.type(input, "{Enter}");
      expect(calls.filter((c) => c.method !== "GET")).toEqual([]);
      await userEvent.clear(input);
      await userEvent.type(input, "25");
      expect(screen.getByRole("button", { name: "Save & retry" })).toBeEnabled();
    });

    it.each([["hex", "0x10"], ["an exponent", "1e3"], ["an ambiguous 1,000", "1,000"], ["Infinity", "Infinity"]])("refuses %s with the hint, and sends nothing", async (_, typed) => {
      const { calls } = mount({ path: "", key: "budget_usd", value: 0.05, maximum: null });
      await userEvent.click(screen.getByRole("button", { name: "Raise cap" }));
      const input = screen.getByRole("textbox");
      await userEvent.clear(input);
      await userEvent.type(input, typed);
      expect(screen.getByRole("button", { name: "Save & retry" })).toBeDisabled();
      expect(screen.getByRole("dialog")).toHaveTextContent("Type the amount plainly, like 1000 or 1.5.");
      expect(calls.filter((c) => c.method !== "GET")).toEqual([]);
    });
  });

  it("says a person holds a taken-over item's session, and how it comes back, with no button", () => {
    const since = new Date(2026, 10, 27, 14, 2).toISOString();
    render(<Banner item={detail({ display_status: "taken_over", status: "needs_human", stop: stop("stuck", { reason: "changed nothing" }), takeover: { since }, actions: [] })} onRaise={() => {}} reload={() => {}} />);
    expect(screen.getByRole("status")).toHaveTextContent(`A person has this item's session open since ${sinceTime(since)}. Exiting it hands the item back; if that terminal is gone, run \`kraft item takeover w1 --release\`.`);
    expect(screen.queryByRole("button")).toBeNull();
  });

  it.each([["no time", undefined], ["an invalid time", { since: "not-a-time" }]])("drops the since part of a taken-over banner with %s", (_, takeover) => {
    render(<Banner item={detail({ display_status: "taken_over", status: "paused", takeover, actions: [] })} onRaise={() => {}} reload={() => {}} />);
    expect(screen.getByRole("status")).toHaveTextContent("A person has this item's session open. Exiting it hands the item back; if that terminal is gone, run `kraft item takeover w1 --release`.");
  });

  it.each([
    ["with a stop reason, shows it under the banner", stop("stuck", { reason: "changed nothing" }), "Changed nothing."],
    ["without one (a paused item), shows none", null, null],
  ])("a taken-over item %s", (_, s, reason) => {
    const { container } = render(<Banner item={detail({ display_status: "taken_over", stop: s, takeover: { since: "2026-11-27T14:02:00+00:00" }, actions: [] })} onRaise={() => {}} reload={() => {}} />);
    expect(container.querySelector(".item-banner-note")?.textContent ?? null).toBe(reason);
  });

  it.each([
    ["escalated", null],
    // An escalation ran on a cap stop and nobody is needed: only the badge (Decisions §4).
    ["escalated", "cap"],
    ["needs_you", "question"],
    ["needs_you", "conflict"],
    ["failed", "failed"],
    ["waiting", "rate_limit"],
  ])("shows nothing for %s (%s)", (display_status, kind) => {
    const { container } = render(<Banner item={detail({ display_status: display_status as never, stop: kind ? stop(kind) : null })} onRaise={() => {}} reload={() => {}} />);
    expect(container).toBeEmptyDOMElement();
  });
});

describe("QuestionCard", () => {
  const asked = detail({ display_status: "needs_you", stop: stop("question", { task: "verification.escalation.escalation" }), needs_context_question: "Allow the API change?" });

  it("answers with Send & resume, the answer as the steer", async () => {
    const calls = stubFetch(WRITES);
    const reload = vi.fn();
    render(<QuestionCard item={asked} compact={false} reload={reload} onOpenThread={() => {}} />);
    expect(screen.getByText("“Allow the API change?”")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Your answer"), "Accept the finding.");
    await userEvent.click(screen.getByRole("button", { name: "Send & resume" }));
    await waitFor(() => expect(reload).toHaveBeenCalled());
    expect(calls.filter((c) => c.method === "POST")).toEqual([{ method: "POST", path: "/work-items/w1/resume", body: { steer: "Accept the finding." } }]);
  });

  it("offers no answer box and no Send & resume when the server's actions refuse resume (F4), and keeps Open thread", () => {
    render(<QuestionCard item={{ ...asked, actions: ["steer", "cancel"] }} compact={false} reload={() => {}} onOpenThread={() => {}} />);
    expect(screen.queryByRole("button", { name: "Send & resume" })).toBeNull();
    expect(screen.queryByLabelText("Your answer")).toBeNull();
    expect(screen.getByRole("button", { name: "Open thread" })).toBeInTheDocument();
  });

  it("sends the answer on ⌘↵", async () => {
    const calls = stubFetch(WRITES);
    const reload = vi.fn();
    render(<QuestionCard item={asked} compact={false} reload={reload} onOpenThread={() => {}} />);
    await userEvent.type(screen.getByLabelText("Your answer"), "Accept the finding.");
    await userEvent.keyboard("{Meta>}{Enter}{/Meta}");
    await waitFor(() => expect(reload).toHaveBeenCalled());
    expect(calls.filter((c) => c.method === "POST")).toEqual([{ method: "POST", path: "/work-items/w1/resume", body: { steer: "Accept the finding." } }]);
  });

  it("is one line with Open thread in a node view", async () => {
    const onOpenThread = vi.fn();
    render(<QuestionCard item={asked} compact reload={() => {}} onOpenThread={onOpenThread} />);
    expect(screen.queryByLabelText("Your answer")).toBeNull();
    expect(screen.getByRole("status")).toHaveTextContent("escalation is asking you on verification: “Allow the API change?”");
    await userEvent.click(screen.getByRole("button", { name: "Open thread" }));
    expect(onOpenThread).toHaveBeenCalled();
  });
});
