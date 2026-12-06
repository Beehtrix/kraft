import { useState, type ReactNode } from "react";
import { useNavigate } from "react-router-dom";
import { gateReviewUrl } from "../review/url";
import { CircleHelp } from "../icons";
import { Button } from "../ui/Button";
import { act } from "./actions";
import { taskName } from "./paths";
import { RaiseLimit, useLimitAsked } from "./RaiseLimit";
import { nameOf } from "../board/rowText";
import { bannerOf, sentence } from "./bannerWords";
import { takenOverText } from "./sharedWords";
import { admits, offersRaise } from "./status";
import type { ItemDetail } from "./useItem";
import { sendOnModEnter } from "../keys";

/** The reason banner (Decisions §4): only when the item needs you at a gate
 *  or a cap, or a person holds its session; the action is the filled button. A gate's is Review, its review (GR-5). */
export function Banner({ item, onRaise, reload, note }: { item: ItemDetail; onRaise: () => void; reload: () => void; note?: ReactNode }) {
  const navigate = useNavigate();
  const [raising, setRaising] = useState(false);
  const [rerunning, setRerunning] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useLimitAsked(item.id, () => setRaising(true));
  const stop = item.stop;
  const words = bannerOf(item);
  // A person holds its session: no button, since the lock refuses every door until they hand it back.
  if (item.display_status === "taken_over")
    return (
      <div className="item-banner" role="status">
        <span aria-hidden className="item-banner-glyph">✦</span>
        {/* Why it stopped stays in view: the stop a needs_human item was taken over at (a paused one has none). */}
        <span className="item-banner-text">{takenOverText(item)}{stop?.reason && <span className="item-banner-note">{sentence(stop.reason)}</span>}</span>
      </div>
    );
  if (item.display_status !== "needs_you" || !stop || !words) return null;
  if (words.kind === "gate") {
    const gate = words.node;
    return (
      <div className="item-banner" role="status">
        <span aria-hidden className="item-banner-glyph">✦</span>
        <span className="item-banner-text">Waiting for you to {words.name}.{note && <span className="item-banner-note">{note}</span>}</span>
        <Button variant="primary" onClick={() => navigate(gateReviewUrl(item.id, gate))}>Review</Button>
      </div>
    );
  }
  if (words.kind === "limit") {
    // A fix loop at its cap on merge-request CI, which can have failed outside the code: re-running it retries.
    const rerun = stop.kind === "cap" && admits(item, "rerun_ci", false);
    const rerunCi = async () => {
      setRerunning(true);
      const r = await act.rerunCi(item.id);
      setRerunning(false);
      if (!r.ok) return setError(r.error);
      setError(null);
      reload();
    };
    return (
      <div className="item-banner" role="status">
        <span aria-hidden className="item-banner-glyph">✦</span>
        <span className="item-banner-text">
          {/* Where first: the reason can be two sentences, and a node tacked on after them read as part of the last. */}
          {words.name && <>Stopped at {words.name}. </>}
          {words.text}
          {words.way && <> {words.way}</>}
          {error && <span className="item-error" role="alert"> {error}</span>}
        </span>
        {rerun && <Button disabled={rerunning} onClick={rerunCi}>Re-run CI</Button>}
        {/* A cap that names its limit opens that limit's editor; any other cap stop opens the Config it can only point at,
            and a budget stop on the item's own cap that Config's budget editor. A budget the item cannot raise says so, and the header's Retry is the way on. */}
        {/* Each Raise only where the server admits its door: a budget's `raise_budget` (`offersRaise`), a cap's limit editor `retry`. */}
        {stop.limit
          ? (stop.kind === "budget" ? offersRaise(item) : admits(item, "retry", true)) && <Button variant="primary" onClick={() => setRaising(true)}>Raise cap</Button>
          : stop.kind === "cap" ? <Button variant="primary" onClick={onRaise}>Open config</Button>
          : offersRaise(item) && <Button variant="primary" onClick={onRaise}>Raise cap</Button>}
        {raising && stop.limit && <RaiseLimit itemId={item.id} limit={stop.limit} override={item.policy_override} onClose={() => setRaising(false)} onDone={() => { setRaising(false); reload(); }} />}
      </div>
    );
  }
  return null;
}

/** An agent's question (Decisions §4, prototype lines 93–100): the card under
 *  the brief, or one line in a node view, whose Open thread goes to the thread. */
export function QuestionCard({ item, compact, reload, onOpenThread }: { item: ItemDetail; compact: boolean; reload: () => void; onOpenThread: () => void }) {
  const [answer, setAnswer] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const q = item.needs_context_question;
  const send = async () => {
    setBusy(true);
    const r = await act.resume(item.id, answer.trim());
    setBusy(false);
    if (!r.ok) return setError(r.error);
    setAnswer("");
    reload();
  };
  if (item.display_status !== "needs_you" || item.stop?.kind !== "question" || !q) return null;
  // An answer resumes the item: only where the server admits `resume`.
  const resumes = admits(item, "resume", true);
  const where = item.stop.node;
  if (compact)
    return (
      <div className="item-banner is-question" role="status">
        {/* Decisions §4: in a node view the question is one line; the whole of it is in the title (README allowlist #10). */}
        <span className="item-banner-text item-one-line" data-allow-ellipsis="" title={q}>
          {item.stop.task ? `${taskName(item.stop.task)} is` : "The agent is"} asking you{where && <> on {nameOf(item.chain_definition.nodes, where)}</>}: “{q}”
        </span>
        <Button variant="primary" onClick={onOpenThread}>Open thread</Button>
      </div>
    );
  return (
    <section className="item-card is-warn" aria-label="Needs you">
      <h2 className="item-card-head">
        <CircleHelp size={14} aria-hidden /> <span className="item-card-title">Needs you</span>
        <span className="item-card-where">asked by {item.stop.task ? taskName(item.stop.task) : "the agent"}{where && ` · on ${nameOf(item.chain_definition.nodes, where)}`}</span>
      </h2>
      <blockquote className="item-quote">“{q}”</blockquote>
      {/* An answer resumes the item: with no resume the server takes, nothing could send it, so there is no box. */}
      {resumes && <textarea aria-label="Your answer" className="item-input" rows={2} placeholder="Or write an answer…" value={answer} onChange={(e) => setAnswer(e.target.value)} onKeyDown={sendOnModEnter(send, !busy && !!answer.trim())} />}
      {error && <p className="item-error" role="alert">{error}</p>}
      <div className="item-actions">
        {resumes && <Button variant="primary" disabled={busy || !answer.trim()} onClick={send}>Send &amp; resume</Button>}
        <Button onClick={onOpenThread}>Open thread</Button>
      </div>
    </section>
  );
}
