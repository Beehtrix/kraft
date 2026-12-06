import { reasonTail } from "../../../frontend/src/ng/board/rowText";
import type { WorkItem } from "./api";
import { isFault } from "./board";

export type Announcement =
  | { kind: "gate"; id: string; gate: string; text: string }
  | { kind: "needs"; id: string; text: string };

/** What a toast is about, or none: a gate by name, else a `needs_you` or
 *  `failed` row by its stop kind. Paused, escalated and queued items wait on
 *  nobody new, so they never toast. */
function keyOf(item: WorkItem): string | undefined {
  if (item.archived_at) return undefined;
  const d = item.display_status;
  if (d === "needs_you" && item.pending_gate) return `${item.id}:gate:${item.pending_gate}`;
  if (d === "needs_you" || d === "failed") return `${item.id}:${d}:${item.stop?.kind ?? "none"}`;
  return undefined;
}

export interface ToastAction { label: string; command: string }

/** The buttons a needs-you or failed toast offers, each with the command it runs
 *  (on `{ item }`). A question is answered, never retried (slice 10: Answer
 *  resumes), and only while the server admits `resume`; every other stop keeps
 *  Retry. Read-only windows leave out what the guard would refuse: only
 *  Open in Web UI stays. */
export function toastActions(item: Pick<WorkItem, "stop" | "actions">, readOnly: boolean): ToastAction[] {
  const web = { label: "Open in Web UI", command: "kraft.openInWebUi" };
  if (readOnly) return [web];
  if (item.stop?.kind !== "question") return [web, { label: "Retry", command: "kraft.retry" }];
  return item.actions?.includes("resume") ? [web, { label: "Answer", command: "kraft.answer" }] : [web];
}

/** A stop that is a fault (failed, capped, over budget) toasts as a warning; the rest ask. */
export const toastLevel = (item: Pick<WorkItem, "display_status" | "stop">): "warning" | "information" => (isFault(item) ? "warning" : "information");

/** What to show for what just became news: each announcement on its own, or,
 *  with two or more at once (a startup, reconnect or rescope finding a queue),
 *  one summary that offers Next Gate when a gate is among them, and always Show Board. */
export function toastPlan(found: [WorkItem, Announcement][]): { each: [WorkItem, Announcement][] } | { summary: string; level: "warning" | "information"; buttons: string[] } {
  if (found.length < 2) return { each: found };
  return {
    summary: `${found.length} items need you`,
    level: found.some(([i]) => toastLevel(i) === "warning") ? "warning" : "information",
    buttons: found.some(([, a]) => a.kind === "gate") ? ["Next Gate", "Show Board"] : ["Show Board"],
  };
}

export class Announcer {
  announced = new Set<string>();
  private current = new Map<string, string>();
  private showAll = false;

  constructor(private level: () => "all" | "gates" | "off") {}

  consider(item: WorkItem): Announcement | undefined {
    // An escalation or a takeover working on the stop leaves it as it was: if the item is still stuck after, that is no news.
    if ((item.display_status === "escalated" || item.display_status === "taken_over") && !item.archived_at) return undefined;
    const key = keyOf(item);
    const previous = this.current.get(item.id);
    if (key) this.current.set(item.id, key);
    else this.current.delete(item.id);
    if (!key || this.level() === "off") return undefined;
    if (key === `${item.id}:gate:${item.pending_gate}`) {
      if (this.announced.has(key)) return undefined;
      this.announced.add(key);
      // The board's own words for it ("approve spec"), not the gate's id.
      const text = reasonTail({ ...item, stop: { ...item.stop, kind: "gate" } as WorkItem["stop"] });
      return { kind: "gate", id: item.id, gate: item.pending_gate!, text };
    }
    if (this.level() === "gates" || previous === key) return undefined;
    return { kind: "needs", id: item.id, text: reasonTail(item) };
  }

  /** What to toast for `items`, already scoped to the window. `quiet` only
   *  records them: turning on Show all repos widens to stops that were
   *  waiting before, which are not news. */
  considerAll(items: WorkItem[], quiet = false): [WorkItem, Announcement][] {
    const out: [WorkItem, Announcement][] = [];
    for (const item of items) {
      const a = this.consider(item);
      if (a && !quiet) out.push([item, a]);
    }
    return out;
  }

  /** What to toast when the window's scope changes: what is waiting in it
   *  now, once, except on turning on Show all repos, which only records. */
  rescope(items: WorkItem[], showAll: boolean): [WorkItem, Announcement][] {
    const quiet = showAll && !this.showAll;
    this.showAll = showAll;
    return this.considerAll(items, quiet);
  }
}
