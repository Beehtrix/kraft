/** Wording that the desktop and phone trees both show: one source, imported by each. */
import { sinceTime } from "../../format";
import type { WorkItem } from "../../types";

export const LIMIT_REACHED = "A limit was reached";
export const APPLY_AND_START = "Apply and start";
export const BUDGET_IN_DOLLARS = "Budget in dollars";
export const CANCEL_THIS_ITEM = "Cancel this item?";
export const CHECK_REPO_SETTINGS = "Check the repo settings";
export const MR_SYNC_STOPPED = "Kraft stopped syncing the MR. The branch, the review and all findings are intact. Decide whether this work still goes ahead.";
export const MARK_COMPLETE = "Mark complete…";
export const NO_LOG_YET = "No log for this attempt yet.";
export const REBASE_NEEDS_YOU = "Rebase needs you";
export const REVIEW_THE_CONFLICTS = "Review the conflicts";
export const BUDGET_RAN_OUT = "The budget ran out";
export const LOG_UNREADABLE = "The log could not be read.";
export const WAITING_ON_THE_PROVIDER = "Waiting on the provider";
/** A parent waiting for its children (the `slices` stop). */
export const WAITING_FOR_SLICES = "Waiting for slices";
/** What a waiting parent tells the person: nothing to do here, unless a slice needs them (it is that slice's page they need). */
export const slicesWaitText = (needsYou: number | undefined) =>
  needsYou
    ? `The slices run as their own items, and ${needsYou === 1 ? "one needs" : `${needsYou} need`} you: open ${needsYou === 1 ? "it" : "them"} from the board row. This one carries on when they are all done.`
    : "The slices run as their own items. This one carries on when they are done, so nothing needs doing here.";
/** A `wait` stop's title. Only a step waiting for its machine or slot gives its wait a reason (`waiting for gpu-box (full)`); CI and review waits give none. */
export const waitTitle = (reason: string | null | undefined) => (reason ? "Waiting for a machine" : "Waiting on CI");
export const DRAFT_HOLDS_CHANGES = "This item's draft holds changes Start does not apply. Apply them now, or start without them and they stay in the draft.";
export const GOES_IN_THE_RUN_LOG = "Goes in the run log.";

/** An abandoned item: the card's title and text, and what its reason reads when none was kept (an abandon from before they were). */
export const ABANDONED = "Abandoned";
export const ABANDONED_TEXT = "The item was dropped. Its worktree and branch were deleted.";
export const NO_REASON_GIVEN = "no reason given";

/** A queued item has no session to stop: its Pause is the door that takes it out of the queue. */
export const REMOVE_FROM_QUEUE = "Remove from queue";
export const REMOVE_FROM_QUEUE_TITLE = "Remove this item from the queue?";
export const REMOVE_FROM_QUEUE_TEXT = "It is waiting for a free slot and has not started. It stays paused until you resume it.";

/** A taken-over item's banner, the desktop's and the phone card's: who holds it since when, and how it comes back.
 *  The server's 409 says the same (`api/deps.py`). */
export const takenOverText = (item: Pick<WorkItem, "id" | "takeover">, now?: Date) =>
  `A person has this item's session open${(t => (t ? ` since ${t}` : ""))(item.takeover && sinceTime(item.takeover.since, now))}. Exiting it hands the item back; if that terminal is gone, run \`kraft item takeover ${item.id} --release\`.`;
