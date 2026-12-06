"""Token, cost and wall-time capture per worker session.

Nothing recorded any of this before: the detail control row, the log modal
header and the whole analytics view are all reading numbers that have to be
harvested when a session ends. Two shapes are accepted, because two kinds of
task produce them:

* the agent envelope an agent CLI writes as the last line of its log
  (Claude Code with ``--output-format json``: ``usage.input_tokens`` and
  friends, ``total_cost_usd``, ``model``);
* a ``usage`` block in the result file any adapter may write at
  ``$KRAFT_RESULT_PATH``.

**A finished session's settled cost is only ever the agent's own number.**
The agent knows what it was billed and Kraft does not, so a computed figure
must never pass for a finished session's true cost: that would be a guess
wearing the same font as a fact. A finished session with tokens and no
reported cost therefore keeps an estimate flagged ``cost_estimated`` when its
model can be priced (see `_settle_cost` below), and ``cost_usd = NULL`` when it
cannot, which the rollups report as unknown rather than counting as zero.

**A running session is a different question.** Its own true cost does not
exist yet -- the agent has not been billed -- so there is nothing for Kraft to
defer to. `estimate_cost` prices its live tokens (input, cache read, cache
write; not output, which is unknown live -- see `Usage.tokens_out`) against
`prices.json`, a packaged per-model rate table snapshotted from models.dev.
`worker_sessions.cost_estimated` marks a row carrying this guess. The exit or
pause envelope overwrites it with the agent's own figure and clears the flag
the moment the session settles -- *when that envelope reports a cost*. When it
does not (a crash, or an interruption before the agent's first response), the
row keeps an estimate rather than losing the only spend figure Kraft has:
`_settle_cost` (`store.sessions`) re-estimates from the session's final tokens
(output included now, since it's known) and leaves `cost_estimated` set. A
model missing from the table still gets no estimate at all (`None`), exactly
as a finished session with no reported cost and no priceable model gets no
total.
"""

from __future__ import annotations

import functools
import importlib.resources
import json
import math
import re
import subprocess
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal, localcontext
from pathlib import Path

from kraft.acp import log as _acp_log
from kraft.worker.worktree_read import read_no_follow


@dataclass(frozen=True)
class Usage:
    #: Uncached input only. Cache writes and reads were billed as input too,
    #: and are kept apart so a run's cache share is visible (Ruling 211);
    #: `total` is what every budget counts (Decision 18).
    tokens_in: int = 0
    #: None means "not knowable yet", not zero. A claude stream-json assistant
    #: line carries `output_tokens` as of the *start* of that message, not its
    #: final count (measured: a finished session's live fold gave 64, its
    #: result envelope 7701), so `from_stream` reports this as unknown rather
    #: than publish a number that is off by two orders of magnitude while the
    #: session is still running. `session_exited`'s envelope fills it in.
    tokens_out: int | None = 0
    #: None means "this agent did not report a cost", never "it was free".
    cost_usd: float | None = None
    model: str | None = None
    tokens_cache_write: int = 0
    tokens_cache_read: int = 0
    #: The largest context one request sent (its uncached input, cache reads
    #: and cache writes), which picks a long-context price tier
    #: (`estimate_cost`). Only a log with a line per request shows it
    #: (claude's and Amp's stream); 0 for one that reports running totals
    #: (codex, cursor, an exit envelope), which prices at the base tier.
    peak_context: int = 0

    @property
    def total(self) -> int:
        return (
            self.tokens_in
            + self.tokens_cache_write
            + self.tokens_cache_read
            + (self.tokens_out or 0)
        )


#: The token columns a `worker_sessions` row carries, in `Usage`'s names.
KINDS = ("tokens_in", "tokens_cache_write", "tokens_cache_read", "tokens_out")


def spent(row) -> int:
    """Every token a session row (or rollup) records: uncached input, cache
    writes, cache reads and output. What a `token_budget` counts, and what
    "tokens" means wherever one number is shown (Decision 18). A row written
    before the split has NULL cache kinds and its whole input in `tokens_in`,
    so this is the same total either way."""
    return sum(row[k] or 0 for k in KINDS)


@functools.lru_cache(maxsize=1)
def _prices() -> dict:
    """The packaged rate table (`prices.json`), read once per process.

    Never fetched at runtime: a live network call inside a hot progress-tick
    path is both slow and one more way for an estimate to fail, and this
    number only ever backs a live guess a real cost replaces at exit. Refresh
    the file itself with `just refresh-prices` (`dev/refresh_prices.py`)
    instead. A packaging error (the file went missing from the wheel) means
    no model prices, not a crash: every session then estimates as `None`,
    same as a model this snapshot never learned about.
    """
    try:
        text = importlib.resources.files("kraft").joinpath("prices.json").read_text()
        return json.loads(text).get("models", {})
    except (OSError, json.JSONDecodeError):
        return {}


def priced(model: str | None) -> bool:
    """Whether `prices.json` has a rate for `model`: `estimate_cost` gives it
    a figure rather than `None`."""
    return isinstance(_prices().get(model or ""), dict)


def estimate_cost(usage: Usage, model: str | None, *, include_output: bool = False) -> float | None:
    """A session's cost, estimated from its tokens against `prices.json`.

    Input, cache read and cache write are always priced. `include_output`
    defaults False -- the live case (`session_progress`): output tokens are
    unknown while a claude session runs (`Usage.tokens_out` is `None`), so
    pricing them would fold the same wrong number `from_stream` now refuses to
    publish straight into a dollar figure, and the estimate is a floor on the
    session's eventual cost, same shape as `cost_complete` elsewhere in this
    module. `None` when `model` is not in `prices.json` -- a session on a
    model this snapshot has never priced gets no guess, not a wrong one.

    `include_output=True` is the settled case (`session_exited`,
    `record_pause_usage`, via `_settle_cost`): by then `tokens_out` is the
    exit envelope's real, final count, not the live stream's unknown one, so
    there is no reason left to leave it unpriced -- doing so would still
    under-report a crashed or interrupted session's only spend figure by
    whatever it had generated.

    `prices.json`'s `cache_write` is the 1-hour cache-creation rate (2x
    input), not models.dev's own 5-minute figure (1.25x input) -- Claude Code
    writes 1-hour entries. `dev/refresh_prices.py` derives it rather than
    trusting models.dev's `cache_write`; see `CACHE_WRITE_MULTIPLE` there for
    the proof against a real session's `total_cost_usd`.
    """
    rates = _prices().get(model or "")
    if not isinstance(rates, dict):
        return None
    # A long-context tier bills the whole session once one request's context
    # passes it (OpenAI's pricing past 272k); the highest one passed wins.
    for tier in list(rates.get("tiers", ())):
        if usage.peak_context > tier["above"]:
            rates = tier
    per_million = (
        usage.tokens_in * rates.get("input", 0)
        + usage.tokens_cache_read * rates.get("cache_read", 0)
        + usage.tokens_cache_write * rates.get("cache_write", 0)
    )
    if include_output:
        per_million += (usage.tokens_out or 0) * rates.get("output", 0)
    return per_million / 1_000_000


def _int(v: object) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) else 0


def _from_usage_block(block: object, model: object, *, live: bool = False) -> Usage | None:
    """One ``usage`` mapping, in either the agent's or Kraft's own field names.

    `live=True` is `from_stream`'s case: this block is a claude stream-json
    `assistant` line's `usage`, whose `output_tokens` is only the count as of
    the start of that message, not the message's final count. Reporting it
    would publish a wrong number as if it were real (module docstring on
    `from_stream`), so `tokens_out` is forced unknown (`None`) instead. A
    finished envelope's `usage` block (the default, `live=False`) is the
    turn's actual final count and is read as reported.
    """
    if not isinstance(block, dict):
        return None
    u = Usage(
        tokens_in=_int(block.get("input_tokens", block.get("tokens_in"))),
        tokens_out=None if live else _int(block.get("output_tokens", block.get("tokens_out"))),
        model=model if isinstance(model, str) else None,
        # Cache writes and reads are input tokens that were billed; leaving
        # them out would under-report a long agent run by most of its input.
        tokens_cache_write=_int(
            block.get("cache_creation_input_tokens", block.get("tokens_cache_write"))
        ),
        tokens_cache_read=_int(
            block.get("cache_read_input_tokens", block.get("tokens_cache_read"))
        ),
        peak_context=_int(block.get("peak_context")),
    )
    return u if u.total else None


#: The per-model token counts `modelUsage` carries, in the agent CLI's own
#: spelling. Summed to decide which model actually did a session's work.
_MODEL_TOKEN_KEYS = (
    "inputTokens",
    "outputTokens",
    "cacheReadInputTokens",
    "cacheCreationInputTokens",
)


def _dominant(by_model: dict) -> str | None:
    """The `modelUsage` entry with the most tokens against it, or None.

    Strictly greater, so a tie keeps the first key and this stays deterministic
    -- and so a mapping whose values are not the shape expected (every entry
    scoring 0) degrades to the first key rather than to nothing.
    """
    best, best_tokens = None, -1
    for name, stats in by_model.items():
        if not isinstance(name, str) or not name:
            continue
        tokens = (
            sum(_int(stats.get(k)) for k in _MODEL_TOKEN_KEYS) if isinstance(stats, dict) else 0
        )
        if tokens > best_tokens:
            best, best_tokens = name, tokens
    return best


def _from_model_usage(by_model: object, model: str | None) -> Usage | None:
    """Tokens from `modelUsage`: the whole CLI session's, every model summed.

    Sums across models rather than picking one: this is "what did this session
    spend", not "which model did the work" -- that second question is
    `_model_of`/`_dominant`'s and is deliberately left alone (Kraft-s7c04.15).
    None when it reports nothing, so a task that spent nothing is not a
    zero-token run.
    """
    if not isinstance(by_model, dict):
        return None
    stats = [s for s in by_model.values() if isinstance(s, dict)]
    u = Usage(
        tokens_in=sum(_int(s.get("inputTokens")) for s in stats),
        tokens_out=sum(_int(s.get("outputTokens")) for s in stats),
        model=model,
        tokens_cache_write=sum(_int(s.get("cacheCreationInputTokens")) for s in stats),
        tokens_cache_read=sum(_int(s.get("cacheReadInputTokens")) for s in stats),
    )
    return u if u.total else None


def _model_of(envelope: dict) -> str | None:
    """The model an agent reported, in either shape it reports it.

    `--output-format stream-json`'s result envelope has no top-level `model`:
    it carries `modelUsage`, a mapping keyed by model name. Reading only
    `model` is why `worker_sessions.model` was NULL on every row ever written
    (Kraft-2r8s). A stated `model` still wins -- a result file written by a
    non-agent adapter names its model directly.

    *Which* key is the second half of that bug. `modelUsage` is keyed in order
    of first use, and the first use is Claude Code's own haiku warm-up -- so
    taking the first key named haiku on every agent row ever written, and made
    any cost-by-model reading of `worker_sessions` invalid (Kraft-s7c04.15).
    The model that did the work is the one the tokens are against.
    """
    model = envelope.get("model")
    if isinstance(model, str) and model:
        return model
    by_model = envelope.get("modelUsage")
    return _dominant(by_model) if isinstance(by_model, dict) else None


def from_envelope(envelope: object) -> Usage | None:
    """Usage from a decoded agent result envelope, or None if it carries none."""
    if not isinstance(envelope, dict):
        return None
    # `modelUsage` first (Kraft-s7c04.65): it is cumulative over the session,
    # Task-tool sub-agents and any turn killed before its result included, and
    # it is what `total_cost_usd` paid for. The `usage` block is the main
    # agent's last turn only (193475c9 read 1.80M input tokens of the 2.11M
    # billed). An interrupted envelope zeroes `usage` and reports only here
    # (Kraft-s7c04.18). `usage` stays the read for a result file, or any
    # envelope with no `modelUsage` to read.
    u = _from_model_usage(envelope.get("modelUsage"), _model_of(envelope))
    if u is None:
        u = _from_usage_block(envelope.get("usage"), _model_of(envelope))
    cost = envelope.get("total_cost_usd", envelope.get("cost_usd"))
    cost_known = isinstance(cost, int | float) and not isinstance(cost, bool)
    if u is None:
        if envelope.get(ACP_ENVELOPE) is True and envelope.get(ACP_CUT_OFF) is True:
            return Usage()  # reached a prompt, spent an unknown amount: never "no invocation"
        # An ACP cancelled turn can leave a cost and no prompt usage: the cost is still
        # known. Not for a CLI result line that reports nothing (its `usage` is zeroed and
        # its `modelUsage` empty, cost 0): that is no invocation (see `_combine`).
        if not (cost_known and envelope.get(ACP_ENVELOPE) is True):
            return None
        return Usage(cost_usd=float(cost), model=_model_of(envelope))
    if cost_known:
        u = replace(u, cost_usd=float(cost))
    return u


#: Reserved key in the caller's `seen` map for the model the `system/init` line
#: reported. A `request_id` can never look like this, and an entry with no
#: tokens adds nothing to the sums, so one map carries both facts across calls
#: -- which it has to, because the init line arrives in a different call from
#: the `assistant` lines that follow it.
_INIT_KEY = "\x00init"


def from_stream(lines: Iterable[str], seen: dict[str, Usage], *, live: bool = True) -> Usage | None:
    """Fold new stream-json lines into `seen` and return the running total.

    `seen` maps `request_id` -> that request's usage and is owned by the
    caller, which is what makes repeated calls over a growing log correct: the
    CLI emits several `assistant` lines per API request, with identical usage
    on each (measured: two lines, one request), so summing lines rather than
    requests double-counts. `tokens_in`, `tokens_cache_read` and
    `tokens_cache_write` converge on the number `session_exited` writes this
    way.

    `tokens_out` deliberately does not, while `live=True` (the default -- this
    is a session still running): each claude `assistant` line's
    `output_tokens` is that message's count as of when the line was written,
    not its final count (measured on a finished session: this fold gave out=64
    over the run, the result envelope said 7701 -- cache read/write matched
    exactly). An earlier version of this docstring claimed output tokens
    converged too; they do not, and publishing the partial count as if it were
    real is the bug this fixes: `_from_usage_block(..., live=True)` forces
    `tokens_out` to `None` per line, and `None` taints the fold (`_sum`). The
    result's `tokens_out` is therefore `None` while a session runs; only
    `session_exited`'s envelope ever sets it.

    `live=False` is `_envelope_amp`'s case: Amp's stream is this same
    claude-shaped `assistant` line, but Amp's `result` line carries no `usage`
    at all, so these lines are Amp's *only* record of a finished session's
    tokens, not just its live progress -- forcing `tokens_out` unknown there
    would make it permanently unrecoverable rather than merely delayed. Amp's
    own accuracy mid-message is unmeasured; nothing here claims it is exact,
    only that Amp has no better number to fall back on the way claude does.

    Returns None only when nothing has been seen at all, so a caller can tell
    "no usage yet" from "zero tokens so far, model known".

    No cost from tokens: no per-request cost is reported, and cost is only
    ever the agent's own number (module docstring). `session_progress` prices
    an *estimate* from these live tokens itself (`estimate_cost`); this
    function's own `cost_usd` stays `None`.
    """
    for raw in lines:
        line = raw.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except (json.JSONDecodeError, RecursionError):
            continue
        if not isinstance(obj, dict):
            continue
        model = obj.get("model")
        if obj.get("type") == "system" and isinstance(model, str) and model:
            seen.setdefault(_INIT_KEY, Usage(model=model))
            continue
        message = obj.get("message")
        if not isinstance(message, dict):
            continue
        u = _from_usage_block(message.get("usage"), message.get("model"), live=live)
        if u is None:
            continue
        request_id = obj.get("request_id")
        # A line with no request_id cannot be deduplicated against anything;
        # key it on its own position so it is counted exactly once.
        key = (
            request_id if isinstance(request_id, str) and request_id else f"{_INIT_KEY}{len(seen)}"
        )
        seen[key] = u
    if not seen:
        return None
    return replace(
        _sum(seen.values()),
        # The FIRST model seen, deliberately -- not `_model_of`'s dominant-by-
        # tokens read (Kraft-s7c04.15). `_INIT_KEY` is seeded from the
        # `system`/`init` line above and inserted before any `assistant` line,
        # and that line names the session's real model. This is already right
        # and must not be "fixed" to match the envelope path.
        model=next((u.model for u in seen.values() if u.model), None),
        peak_context=max(
            u.tokens_in + u.tokens_cache_read + u.tokens_cache_write for u in seen.values()
        ),
    )


def _sum(usages: Iterable[Usage]) -> Usage:
    """Each kind of token summed; no cost and no model, which do not add.

    `tokens_out` sums to `None`, not 0, the moment any contributor's is `None`
    -- one live (unknown) reading taints the whole total, the same way an
    unknown `cost_usd` does elsewhere in this module. Every other kind is
    always an int (never `None`), so summing them plainly is unchanged.
    """
    usages = list(usages)
    values = {k: [getattr(u, k) for u in usages] for k in KINDS}
    return Usage(
        **{k: (None if any(v is None for v in vs) else sum(vs)) for k, vs in values.items()}
    )


def _combine(envelopes: list[dict]) -> dict:
    """One envelope standing for every agent invocation a log holds.

    A log can carry several result envelopes -- one per invocation, when the
    agent is re-launched into the same log (Kraft-s7c04.60). Measured against
    every such log on the owner's machine: within one CLI `session_id`,
    `total_cost_usd` and `modelUsage` are *cumulative* across invocations
    (5.54 -> 6.03 -> 6.08 -> 6.12 over four) while `usage` is that invocation
    alone. So taking the last envelope kept the cost but dropped every earlier
    invocation's tokens, and summing costs would double-count them.

    Per CLI session, then, the last envelope speaks for the whole: its cost and
    its `modelUsage` tokens. Not "the first envelope plus `modelUsage`
    growth": 6c235b8c's first turn ran 2,380 lines and was killed before it
    wrote a result, so its first result's `usage` held 1.2M input tokens of
    the 123M its $34.72 paid for. Only a group with no `modelUsage` to read
    falls back to summing each invocation's own `usage`. Distinct CLI sessions
    in one log are summed. A group whose last envelope reports no cost makes
    the whole cost unknown, never zero.
    """
    groups: dict[object, list[dict]] = {}
    for envelope in envelopes:
        groups.setdefault(envelope.get("session_id"), []).append(envelope)
    parts: list[Usage] = []
    cost: float | None = 0.0
    for group in groups.values():
        last = group[-1]
        total = _from_model_usage(last.get("modelUsage"), None)
        parts += [total] if total is not None else [from_envelope(e) for e in group]
        last_cost = (from_envelope(last) or Usage()).cost_usd
        cost = None if cost is None or last_cost is None else cost + last_cost
    u = _sum(parts)
    combined: dict = {
        # In Kraft's own names, which `_from_usage_block` reads as well.
        "usage": {k: getattr(u, k) for k in KINDS},
        "model": _model_of(envelopes[-1]),
    }
    if cost is not None:
        combined["total_cost_usd"] = cost
    return combined


def read_envelope(log_path: Path) -> dict | None:
    """The agent's result envelope: every invocation's, combined (`_combine`)
    when there is more than one.

    An invocation is a `type: result` line (or an untyped one, the shape a
    result file has) that `from_envelope` can read. A `usage` block alone is
    not enough: a Task-tool sub-agent's `system/task_progress` line carries
    one of its own, `{total_tokens, tool_uses, duration_ms}`, and read as an
    invocation it over-counted 6c235b8c by 156,662 input tokens
    (Kraft-lp01z).

    Claude Code's `stream-json` output appends a trailing `system/task_summary`
    line *after* the `result` line that carries `usage` and `total_cost_usd`.
    Taking the literal last line picked up that summary instead and silently
    dropped a reported cost (Kraft-xob8). Looking for `usage` finds the
    `result` line regardless of what follows it; a log that never has one
    still gets its last parseable JSON object, unchanged from before.
    """
    try:
        lines = [ln for ln in log_path.read_text().splitlines() if ln.strip()]
    except OSError:
        return None
    fallback = None
    envelopes = []
    for line in lines:
        try:
            envelope = json.loads(line)
        except (json.JSONDecodeError, RecursionError):
            continue
        if not isinstance(envelope, dict):
            continue
        fallback = envelope
        if envelope.get("type", "result") == "result" and from_envelope(envelope):
            envelopes.append(envelope)
    if len(envelopes) > 1:
        return _combine(envelopes)
    return envelopes[0] if envelopes else fallback


@dataclass(frozen=True)
class RateLimitInfo:
    """A rejected launch's rate-limit details, in Kraft's own field names.

    Same three fields `_rate_limit_claude` always returned as a dict --
    named here so a caller reading `.resets_at_iso` gets a typo caught
    instead of a silent `None` from a misspelled dict key.
    """

    #: Whatever the CLI put at `rateLimitType`, verbatim -- untyped external
    #: JSON, same as `_rate_limit_claude` always passed through unchecked.
    #: Typing this narrower than `object` would mean coercing a value this
    #: function has never validated, which changes behaviour.
    rate_limit_type: object
    #: None when the CLI names no machine-readable reset time (codex's
    #: message is human text); `stops` then retries now and `fallback` does
    #: not treat the pair as known-limited.
    resets_at: int | float | None
    resets_at_iso: str | None
    #: The CLI's own words, for a harness whose limit carries no reset time.
    message: str | None = None


def _rate_limit_claude(log_path: Path) -> RateLimitInfo | None:
    """The rejected `rate_limit_info` from a claude stream-json log, or None.

    The CLI emits a `rate_limit_event` line on most turns, nearly all of them
    `status: "allowed"` -- an `overageStatus` of "rejected" on an otherwise
    allowed turn means only that overage spend was refused, not that the turn
    itself was blocked. Only a top-level `status: "rejected"` means the launch
    was refused. Scanned across every line, not just the last: unlike the
    result envelope, this event is not guaranteed to be the final line.
    Best-effort like `agent._envelope_is_error`: a log Kraft cannot read yet is
    "no rejection seen", not a crash.
    """
    try:
        lines = [ln for ln in log_path.read_text().splitlines() if ln.strip()]
    except OSError:
        return None
    for line in lines:
        try:
            obj = json.loads(line)
        except (json.JSONDecodeError, RecursionError):
            continue
        if not isinstance(obj, dict) or obj.get("type") != "rate_limit_event":
            continue
        info = obj.get("rate_limit_info")
        if not isinstance(info, dict) or info.get("status") != "rejected":
            continue
        resets_at = info.get("resetsAt")
        if not isinstance(resets_at, int | float):
            continue
        return RateLimitInfo(
            rate_limit_type=info.get("rateLimitType"),
            resets_at=resets_at,
            resets_at_iso=datetime.fromtimestamp(resets_at, UTC).isoformat(),
        )
    return None


def _cumulative(log_path: Path, cli: str) -> Usage | None:
    """What CLI session `cli` had spent by the end of this log: its last
    result envelope's `modelUsage` tokens and `total_cost_usd`, both running
    totals over every invocation of that session (`_combine`'s measurement).
    None when the log has no result envelope for it."""
    last = None
    try:
        with log_path.open() as fh:
            for line in fh:
                try:
                    obj = json.loads(line)
                except (json.JSONDecodeError, RecursionError):
                    continue
                if isinstance(obj, dict) and obj.get("type") == "result":
                    last = obj if obj.get("session_id") in (cli, None) else last
    except OSError:
        return None
    return from_envelope(last)


def net_of_earlier(
    own: Usage, log_path: Path, earlier_log: Path, cli: str, reader: str = "claude-stream-json"
) -> tuple[Usage, bool]:
    """`(own less what CLI session cli had already spent by the end of
    earlier_log, netting_failed)` -- `earlier_log` is a session this one
    resumed (Kraft-s7c04.62). Both logs' envelopes report the session's
    running totals, so the difference is this session's own spend. Unknown
    earlier spend makes this session's cost unknown too, never the whole
    running total and never zero.

    `netting_failed` is `True` exactly when `earlier_log` has no known
    running totals to net against: the returned `Usage` then still carries
    `own`'s tokens as read -- the CLI session's *cumulative* totals, not this
    turn's own share, since there is nothing to subtract them from -- and its
    caller (`store.sessions._settle_cost`, Kraft-wz83s) must not price an
    unestimated cost off them, or a paused-then-resumed turn's spend is
    counted twice: once in the paused row's own estimate, again in the
    resumed row's estimate off the same cumulative tokens. `False` means
    either a clean net (tokens and cost both this turn's own share) or that
    there was nothing to net in the first place (`mine is None` -- this
    session's own log carries no cumulative reading of its own, so `own` is
    returned exactly as its caller already read it, which callers handle
    exactly like a fresh, unresumed session).

    `reader` names the logs' schema (Kraft-wge0e). Claude's log can hold
    result envelopes of more than one CLI session, so it is read for `cli`'s;
    any other harness's envelope is its own running total -- codex's
    `turn.completed` usage is the thread's. A reader whose log counts only
    its own requests (`Reader.running_totals` False) has nothing to net:
    `own` is already this session's share, returned as read (Kraft-tugdf.23)."""
    if not READERS[reader].running_totals:
        return own, False

    def cumulative(path: Path) -> Usage | None:
        if reader == "claude-stream-json":
            return _cumulative(path, cli)
        return from_envelope(READERS[reader].envelope(path))

    mine, before = cumulative(log_path), cumulative(earlier_log)
    if mine is None:
        return own, False
    if before is None:
        return replace(own, cost_usd=None), True
    cost = (
        None
        if mine.cost_usd is None or before.cost_usd is None
        else max(mine.cost_usd - before.cost_usd, 0.0)
    )
    return (
        Usage(
            **{k: max(getattr(mine, k) - getattr(before, k), 0) for k in KINDS},
            cost_usd=cost,
            model=own.model,
            peak_context=own.peak_context,
        ),
        False,
    )


def _session_id_claude(log_path: Path) -> str | None:
    """The `claude` CLI's own session id, off the `system`/`init` line every
    `--output-format stream-json` run starts with -- the identity `--resume`
    takes, distinct from Kraft's own `worker_sessions.id`.

    Scanned across every line rather than assumed to be the first, the same
    defensive shape `_rate_limit_claude` uses reading this same log: a line
    Kraft cannot parse yet must not crash a session that otherwise ran fine.
    Read line by line and stopped at the first init: `store.sessions` asks
    this of a work item's earlier logs at every session end (Kraft-s7c04.62).
    """
    try:
        with log_path.open() as fh:
            for line in fh:
                try:
                    obj = json.loads(line)
                except (json.JSONDecodeError, RecursionError):
                    continue
                if (
                    isinstance(obj, dict)
                    and obj.get("type") == "system"
                    and obj.get("subtype") == "init"
                ):
                    sid = obj.get("session_id")
                    if isinstance(sid, str) and sid:
                        return sid
    except OSError:
        return None
    return None


#: A job's own terminal states, as `task_updated` reports them.
_JOB_ENDED = ("completed", "failed", "killed", "stopped")


def _unfinished_jobs_claude(log_path: Path) -> list[str]:
    """What each background job still running when the agent's last turn
    ended was running, oldest first; `[]` when none was, or no turn ended.

    A job is backgrounded two ways, and the log shows both: the agent asks
    (`run_in_background` on a Bash call), or Claude Code moves a foreground
    command that outlived its timeout (`task_updated` with `is_backgrounded`)
    -- the second is how a full-suite run left the turn in Kraft-nxqft. A
    job ends with its `task_notification`. Read as of the last `result` line,
    the turn's end: the CLI kills what is left on its way out, which the log
    reports after that line, and that kill is not the agent waiting on it.
    A sub-agent (a `local_agent` task, or an `Agent` or `Task` call) is not a
    job: `subagents.Fold` reads it.
    """
    try:
        lines = log_path.read_text().splitlines()
    except OSError:
        return []
    running: dict[object, str] = {}  # tool_use_id -> the command it runs
    started: dict[object, tuple[object, str]] = {}  # task_id -> (tool_use_id, command)
    at_turn_end: list[str] = []
    for line in lines:
        try:
            obj = json.loads(line)
        except (json.JSONDecodeError, RecursionError):
            continue
        if not isinstance(obj, dict):
            continue
        kind, sub = obj.get("type"), obj.get("subtype")
        if kind == "result":
            at_turn_end = list(running.values())
        elif kind == "assistant" and isinstance(obj.get("message"), dict):
            for block in obj["message"].get("content") or ():
                args = block.get("input") if isinstance(block, dict) else None
                if isinstance(block, dict) and block.get("name") in ("Agent", "Task"):
                    continue  # a sub-agent is no background job, however it was started
                if isinstance(args, dict) and args.get("run_in_background") is True:
                    running[block.get("id")] = str(args.get("command") or block.get("name"))
        elif kind != "system":
            continue
        elif sub == "task_started":
            if obj.get("task_type") == "local_agent":
                continue
            job = (obj.get("tool_use_id"), str(obj.get("description")))
            started[obj.get("task_id")] = job
            if obj.get("is_backgrounded") is True:
                running.setdefault(*job)
        elif sub == "task_updated" and isinstance(obj.get("patch"), dict):
            job = started.get(obj.get("task_id"))
            if job is not None and obj["patch"].get("is_backgrounded") is True:
                running.setdefault(*job)
            elif job is not None and obj["patch"].get("status") in _JOB_ENDED:
                running.pop(job[0], None)
        elif sub == "task_notification":
            running.pop(obj.get("tool_use_id"), None)
    return at_turn_end


def _json_lines(lines: Iterable[str]) -> Iterable[dict]:
    """Each line that decodes to a JSON object; anything else is skipped."""
    for line in lines:
        try:
            obj = json.loads(line)
        except (json.JSONDecodeError, RecursionError):
            continue
        if isinstance(obj, dict):
            yield obj


def _log_objects(log_path: Path) -> list[dict]:
    try:
        return list(_json_lines(log_path.read_text().splitlines()))
    except OSError:
        return []


def _usage_codex(obj: dict) -> Usage | None:
    """Tokens off a `codex exec --json` `turn.completed` line.

    Measured against codex-cli 0.155.0 (Kraft-w3kot): this `usage` is the
    thread's running total, not the turn's own -- a resumed thread's second
    turn reported output 28 after a first turn of 23 plus its own 5, matching
    the rollout's `total_token_usage` and not its `last_token_usage`. So the
    latest line wins; summing turns would count every earlier one again.
    `cached_input_tokens` is a share of `input_tokens` (the rollout's
    `total_tokens` is input + output), so it comes off the uncached count.
    No cost: the stream carries none, and cost is only the agent's own number.
    """
    if obj.get("type") != "turn.completed" or not isinstance(obj.get("usage"), dict):
        return None
    block = obj["usage"]
    cache_read = _int(block.get("cached_input_tokens"))
    cache_write = _int(block.get("cache_write_input_tokens"))
    return Usage(
        tokens_in=max(_int(block.get("input_tokens")) - cache_read - cache_write, 0),
        tokens_out=_int(block.get("output_tokens")),
        tokens_cache_read=cache_read,
        tokens_cache_write=cache_write,
    )


def _stream_codex(lines: Iterable[str], seen: dict[str, Usage]) -> Usage | None:
    """Live progress: the newest running total. `seen` is the caller's, kept
    across calls over a growing log like `from_stream`'s.
    ponytail: one key for the whole log, so a log holding two codex threads
    shows only the newer one live; `_envelope_codex` sums them at the end."""
    for obj in _json_lines(lines):
        u = _usage_codex(obj)
        if u is not None:
            seen["codex"] = u
    return seen.get("codex")


def _envelope_codex(log_path: Path) -> dict | None:
    """Every codex thread in the log, each at its last `turn.completed`, summed,
    in Kraft's own names (which `_from_usage_block` reads)."""
    by_thread: dict[object, Usage] = {}
    thread = None
    for obj in _log_objects(log_path):
        if obj.get("type") == "thread.started":
            thread = obj.get("thread_id")
        u = _usage_codex(obj)
        if u is not None:
            by_thread[thread] = u
    if not by_thread:
        return None
    u = _sum(by_thread.values())
    return {"usage": {k: getattr(u, k) for k in KINDS}}


def _session_id_codex(log_path: Path) -> str | None:
    """The thread id `codex exec resume` takes, off the `thread.started` line."""
    for obj in _log_objects(log_path):
        sid = obj.get("thread_id") if obj.get("type") == "thread.started" else None
        if isinstance(sid, str) and sid:
            return sid
    return None


#: What codex-cli 0.155.0 says when it is limited, found in its binary: the
#: ChatGPT-plan message ("You've hit your usage limit. ... try again at ..."),
#: its error codes, and its give-up line after retrying a 429 ("exceeded retry
#: limit, last status: 429 Too Many Requests").
_CODEX_LIMITED = re.compile(
    r"hit your usage limit|usage_limit_(?:reached|exceeded)|rate_limit_exceeded"
    r"|429 Too Many Requests|\"status\":\s*429\b",
    re.IGNORECASE,
)


def _rate_limit_codex(log_path: Path) -> RateLimitInfo | None:
    """A `turn.failed` whose message says the launch was limited, or None.

    Only `turn.failed`, not the bare `error` event: that one also reports
    problems the turn goes on to survive, and in every failure captured
    `turn.failed` repeated the `error` message. The message is human text with
    no machine-readable reset time, so `resets_at` is unknown (None) and the
    rate-limit poller's own retry cap bounds the retries instead.
    """
    for obj in _log_objects(log_path):
        err = obj.get("error") if obj.get("type") == "turn.failed" else None
        message = err.get("message") if isinstance(err, dict) else None
        if isinstance(message, str) and _CODEX_LIMITED.search(message):
            return RateLimitInfo(
                rate_limit_type=None, resets_at=None, resets_at_iso=None, message=message[:500]
            )
    return None


def _envelope_cursor(log_path: Path) -> dict | None:
    """Every `result` line's `usage` in an `agent -p --output-format
    stream-json` log, summed, in Kraft's own names (Kraft-bosip).

    Measured on cursor-agent 2026.09.18-9a7762b. One `result` line per
    invocation, carrying that invocation's own tokens: a resumed chat's second
    run reported 745 input after the first's 18393, so a log re-launched into
    sums its lines. `inputTokens` is uncached input only: in the same line
    `cacheReadTokens` was larger than it (50432 against 18393, and 44928
    against 21576 in an earlier run), which a share of it could never be. No
    cost, and no model: the stream carries no price, and `init.model` is a
    display name ("Auto"), not what `--model` takes.
    """
    blocks = [
        o["usage"]
        for o in _log_objects(log_path)
        if o.get("type") == "result" and isinstance(o.get("usage"), dict)
    ]
    if not blocks:
        return None
    u = _sum(
        Usage(
            tokens_in=_int(b.get("inputTokens")),
            tokens_out=_int(b.get("outputTokens")),
            tokens_cache_read=_int(b.get("cacheReadTokens")),
            tokens_cache_write=_int(b.get("cacheWriteTokens")),
        )
        for b in blocks
    )
    return {"usage": {k: getattr(u, k) for k in KINDS}}


def _envelope_amp(log_path: Path) -> dict | None:
    """Every `assistant` line's `message.usage` in an `amp -x --stream-json`
    log, summed, in Kraft's own names.

    Why not `read_envelope`: Amp's `result` line is Claude Code's shape but
    carries neither `modelUsage` nor `total_cost_usd`, and its `usage` is
    optional -- absent from every example in ampcode.com/docs/cli/streaming-json
    -- so that reader finds no envelope and records no tokens at all. The
    `assistant` lines do carry Anthropic-shaped usage, one line per request in
    the published examples (Kraft-gvrke). Summing them rather than trusting
    the result's `usage` also means a log holding several invocations counts
    each one's own requests once, with no running totals to net out. No cost:
    Amp's stream reports none.

    `live=False`: these lines are Amp's only record of a finished session's
    tokens (Kraft-wz83s), unlike claude's, whose exit envelope always backs
    live progress up. Claude's start-of-message undercount is unmeasured here;
    treated as the session's real count for lack of a better one.
    """
    try:
        lines = log_path.read_text().splitlines()
    except OSError:
        return None
    u = from_stream(lines, {}, live=False)
    if u is None:
        return None
    return {
        "usage": {**{k: getattr(u, k) for k in KINDS}, "peak_context": u.peak_context},
        "model": u.model,
    }


def _step_opencode(obj: dict) -> tuple[str, Usage] | None:
    """One `opencode run --format json` `step_finish` event: its part id and
    that step's own usage.

    Not a running total, whatever an earlier note said: at v1.18.32 each
    step-finish part is written once, with a fresh id, from the AI SDK's
    per-request `finish-step` usage, not its `totalUsage`
    (packages/opencode/src/session/processor.ts, `case "step-finish"`;
    session/llm/ai-sdk.ts). Measured too: a resumed session's step reported
    input 240 after a first turn's 6113. So steps are summed, keyed on the
    part id in case one is ever repeated. `input` is already uncached and
    `output` already less `reasoning` (session/session.ts `getUsage`), so
    reasoning is added back into output. `cost` is OpenCode's own figure:
    tokens times its models.dev price, 0 for a free model.
    """
    part = obj.get("part") if obj.get("type") == "step_finish" else None
    tokens = part.get("tokens") if isinstance(part, dict) else None
    if not isinstance(tokens, dict):
        return None
    cache = tokens.get("cache") if isinstance(tokens.get("cache"), dict) else {}
    cost = part.get("cost")
    cost = float(cost) if isinstance(cost, int | float) and not isinstance(cost, bool) else None
    return str(part.get("id")), Usage(
        tokens_in=_int(tokens.get("input")),
        tokens_out=_int(tokens.get("output")) + _int(tokens.get("reasoning")),
        tokens_cache_read=_int(cache.get("read")),
        tokens_cache_write=_int(cache.get("write")),
        cost_usd=cost,
    )


def _stream_opencode(lines: Iterable[str], seen: dict[str, Usage]) -> Usage | None:
    """Every step so far, summed, cost included. `seen` maps part id -> usage
    and is the caller's, kept across calls over a growing log. A step with no
    cost makes the total's cost unknown, never zero.
    ponytail: a `task` sub-agent runs in a child session whose events `run`
    does not print (run.ts skips parts of any other sessionID), so its tokens
    are missing here; reading them needs the session export, not the log."""
    for obj in _json_lines(lines):
        step = _step_opencode(obj)
        if step is not None:
            seen[step[0]] = step[1]
    if not seen:
        return None
    costs = [u.cost_usd for u in seen.values()]
    return replace(_sum(seen.values()), cost_usd=None if None in costs else sum(costs))


def _export_opencode(session_id: str) -> Usage | None:
    """The session's own total, from `opencode session export <id>`.

    opencode 2.x's `run --format json` never prints the last step's
    `step_finish` (Kraft-ihoen, measured on 2.0.15: 11 `step_start`, 10
    `step_finish`), so the log alone undercounts by that step, and a one-step
    run shows no usage at all. The export's `info.tokens`/`info.cost` are the
    session's totals in the same shape a step carries. It is keyed by session
    id alone, so it works after the worktree is gone. None whenever it can't
    answer -- no binary, a non-zero exit, output that isn't JSON -- and the
    log's sum stands in.
    ponytail: runs `opencode` off PATH, not a harness profile's `executable:`;
    thread the profile's executable through `Reader` if one ever differs."""
    try:
        done = subprocess.run(
            ["opencode", "session", "export", session_id],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    try:
        info = json.loads(done.stdout).get("info") if done.returncode == 0 else None
    except (json.JSONDecodeError, AttributeError):
        return None
    if not isinstance(info, dict):
        return None
    step = _step_opencode(
        {
            "type": "step_finish",
            "part": {"id": "", "tokens": info.get("tokens"), "cost": info.get("cost")},
        }
    )
    return step[1] if step else None


def _envelope_opencode(log_path: Path) -> dict | None:
    """The session's totals: the export's when it answers, else the sum of
    the steps the log does carry."""
    try:
        logged = _stream_opencode(log_path.read_text().splitlines(), {})
    except OSError:
        return None
    sid = _session_id_opencode(log_path)
    u = (_export_opencode(sid) if sid else None) or logged
    if u is None:
        return None
    envelope: dict = {"usage": {k: getattr(u, k) for k in KINDS}}
    if u.cost_usd is not None:
        envelope["total_cost_usd"] = u.cost_usd
    return envelope


def _session_id_opencode(log_path: Path) -> str | None:
    """The `sessionID` `opencode run --session` takes, which every event of
    `--format json` carries (run.ts `emit`)."""
    for obj in _log_objects(log_path):
        sid = obj.get("sessionID")
        if isinstance(sid, str) and sid:
            return sid
    return None


#: A limited request, as OpenCode v1.18.32 reports one once it stops retrying
#: (it retries a 429 itself, up to 5 times, honouring `retry-after`;
#: session/retry.ts): an `APIError` with `statusCode` 429, its own free-tier
#: and Go-plan limit bodies, or the rate-limit wording retry.ts matches on.
_OPENCODE_LIMITED = re.compile(
    r'"statusCode":\s*429\b|FreeUsageLimitError|GoUsageLimitError'
    r"|rate.?limit|too many requests|usage limit",
    re.IGNORECASE,
)


def _rate_limit_opencode(log_path: Path) -> RateLimitInfo | None:
    """An `error` event whose error says the request was limited, or None.

    The error is OpenCode's `{name, data}` (core/src/util/error.ts); for an
    `APIError`, `data` carries `statusCode`, `responseHeaders` and
    `responseBody` (core/src/v1/session.ts). The reset is the event's own
    `timestamp` plus a numeric `retry-after`, when the response sent one.
    ponytail: an HTTP-date `retry-after` is read as no reset time.
    """
    for obj in _log_objects(log_path):
        err = obj.get("error") if obj.get("type") == "error" else None
        if not isinstance(err, dict) or not _OPENCODE_LIMITED.search(json.dumps(err)):
            continue
        try:
            retry_after = float(err["data"]["responseHeaders"]["retry-after"])
            resets_at = obj["timestamp"] / 1000 + retry_after
        except (KeyError, TypeError, ValueError):
            resets_at = None
        return RateLimitInfo(
            rate_limit_type=err.get("name"),
            resets_at=resets_at,
            resets_at_iso=datetime.fromtimestamp(resets_at, UTC).isoformat() if resets_at else None,
        )
    return None


#: `seen`'s key for the model `agy`'s `init` event names; no step key
#: (`conversation:index`) can look like it.
_AGY_MODEL = "\x00model"


def _stream_antigravity(lines: Iterable[str], seen: dict[str, Usage]) -> Usage | None:
    """Every finished step's tokens in an `agy -p --output-format stream-json`
    log, summed (Kraft-fjcpr).

    Measured on agy 1.2.14. A `step_update` in state DONE carries that step's
    own `usage`; the closing `result` carries the conversation's running
    total (a resumed second turn reported 24603 input, its first 12198 plus
    its own 12405), so it is never read: the steps already count each
    invocation in a log once. `thinking_tokens` is a share of
    `output_tokens` (12225 + 407 = 12632 = `total_tokens` with 322 of
    thinking). Uncached input is `total - output - cache_read`, right whether
    `cache_read_tokens` is a share of `input_tokens` or beside it; every run
    measured had none. No cost: the stream carries none. The model is
    `init.model`, present only when `--model` was passed.
    """
    for obj in _json_lines(lines):
        if obj.get("event") == "init":
            model = (obj.get("init") or {}).get("model")
            if isinstance(model, str) and model:
                seen[_AGY_MODEL] = Usage(model=model)
            continue
        step = obj.get("step_update") if obj.get("event") == "step_update" else None
        if not isinstance(step, dict) or step.get("state") != "DONE":
            continue
        block = step.get("usage")
        if not isinstance(block, dict):
            continue
        out, cache = _int(block.get("output_tokens")), _int(block.get("cache_read_tokens"))
        total = _int(block.get("total_tokens")) or _int(block.get("input_tokens")) + out
        seen[f"{step.get('conversation_id')}:{step.get('step_index')}"] = Usage(
            tokens_in=max(total - out - cache, 0), tokens_out=out, tokens_cache_read=cache
        )
    steps = [u for k, u in seen.items() if k != _AGY_MODEL]
    if not steps:
        return None
    model = seen.get(_AGY_MODEL)
    return replace(_sum(steps), model=model.model if model else None)


def _envelope_antigravity(log_path: Path) -> dict | None:
    try:
        u = _stream_antigravity(log_path.read_text().splitlines(), {})
    except OSError:
        return None
    if u is None:
        return None
    return {"usage": {k: getattr(u, k) for k in KINDS}, "model": u.model}


def _session_id_antigravity(log_path: Path) -> str | None:
    """The `conversation_id` `agy --conversation` takes: only the `init`
    event carries one at the top level."""
    for obj in _log_objects(log_path):
        sid = obj.get("conversation_id")
        if isinstance(sid, str) and sid:
            return sid
    return None


#: A limited request, as agy 1.2.14 reports one: an `AGY_ERROR: {...}` line on
#: stderr (which the worker log holds) with a canonical status and an HTTP or
#: gRPC code, or the closing `result`'s `error`. Wording from its changelog
#: and binary, not a captured limit: no run here was limited.
_AGY_LIMITED = re.compile(
    r"RESOURCE_EXHAUSTED|\b429\b|rate.?limit|quota (?:is )?exhausted|exhausted (?:daily )?quota"
    r"|out of credits",
    re.IGNORECASE,
)


def _rate_limit_antigravity(log_path: Path) -> RateLimitInfo | None:
    """An `AGY_ERROR` line or a failed `result` saying the launch was limited,
    or None. No machine-readable reset time is known, so `resets_at` is None
    and the rate-limit poller's own retry cap bounds the retries, as codex's."""
    try:
        lines = log_path.read_text().splitlines()
    except OSError:
        return None
    for line in lines:
        if line.startswith("AGY_ERROR:"):
            text = line
        else:
            obj = next(_json_lines([line]), None)
            result = obj.get("result") if obj and obj.get("event") == "result" else None
            text = result.get("error") if isinstance(result, dict) else None
        if isinstance(text, str) and _AGY_LIMITED.search(text):
            return RateLimitInfo(
                rate_limit_type=None, resets_at=None, resets_at_iso=None, message=text[:500]
            )
    return None


_ACP_MODEL = "\x00model"
#: `seen` keys `cost:<session id>`: the last `usage_update` cost of each agent session in the log.
_ACP_COST = "cost:"
#: Marks the envelope `_envelope_acp` builds, so `from_envelope` can tell it from a CLI's.
ACP_ENVELOPE = "kraft_acp_envelope"
#: Set on an ACP envelope whose last turn was cut off before the agent answered.
ACP_CUT_OFF = "kraft_acp_cut_off"
#: A `session/prompt` Kraft sent and the agent never answered, keyed by launch and id: its turn
#: was cut off (a stop, a time cap, the idle timeout), so its spend is unknown unless its own
#: session's running cost rose after it was sent.
_ACP_UNANSWERED = "prompt:"
_ACP_LAUNCH = "\x00launch"  # tokens_in counts the `starting` records seen: the launch ordinal


def _acp_turn(block: dict) -> Usage:
    """One `PromptResponse.usage`: uncached input, output plus thought tokens (measured:
    they are an addend of `totalTokens`), cache read and write."""

    def pick(camel: str, snake: str) -> int:
        return _int(block.get(camel, block.get(snake)))

    return Usage(
        tokens_in=pick("inputTokens", "input_tokens"),
        tokens_out=pick("outputTokens", "output_tokens") + pick("thoughtTokens", "thought_tokens"),
        tokens_cache_read=pick("cachedReadTokens", "cached_read_tokens"),
        tokens_cache_write=pick("cachedWriteTokens", "cached_write_tokens"),
    )


def _stream_acp(lines: Iterable[str], seen: dict[str, Usage]) -> Usage | None:
    """An ACP session log (`kraft.acp.log`): each prompt response's usage block, summed over
    every launch the log holds, and the last `usage_update` cost of each agent session
    (cumulative for that session, so a resume of the same session id is not counted twice, and a
    launch that opened a fresh session adds its own). History replayed by `session/load` is never
    counted, nor is `update.used`
    (context size, not spend)."""
    for rec in _acp_log.records(lines):
        if rec.get("replay"):
            continue
        if rec.get("dir") == "client" and rec.get("event") == "starting":
            seen[_ACP_LAUNCH] = Usage(tokens_in=seen.get(_ACP_LAUNCH, Usage()).tokens_in + 1)
            continue
        if rec.get("dir") == "client" and rec.get("event") == "session":
            model = rec.get("model")
            if isinstance(model, str) and model:
                seen[_ACP_MODEL] = Usage(model=model)
            continue
        sent = rec.get("msg") if rec.get("dir") == "to_agent" else None
        if isinstance(sent, dict) and sent.get("method") == "session/prompt":
            launch = seen.get(_ACP_LAUNCH, Usage()).tokens_in
            sid = str((sent.get("params") or {}).get("sessionId"))
            before = seen.get(f"{_ACP_COST}{sid}")
            # `model` holds the prompt's session, `cost_usd` that session's running cost then
            seen[f"{_ACP_UNANSWERED}{launch}:{sent.get('id')}"] = Usage(
                model=sid, cost_usd=before.cost_usd if before else None
            )
            continue
        msg = rec.get("msg") if rec.get("dir") == "from_agent" else None
        if not isinstance(msg, dict):
            continue
        if "id" in msg and ("result" in msg or "error" in msg):
            launch = seen.get(_ACP_LAUNCH, Usage()).tokens_in
            seen.pop(f"{_ACP_UNANSWERED}{launch}:{msg.get('id')}", None)
        result = msg.get("result")
        if (
            isinstance(result, dict)
            and "stopReason" in result
            and isinstance(result.get("usage"), dict)
        ):
            launch = seen.get(_ACP_LAUNCH, Usage()).tokens_in
            seen[f"turn:{launch}:{msg.get('id')}"] = _acp_turn(result["usage"])
        elif msg.get("method") == "session/update":
            update = (msg.get("params") or {}).get("update")
            cost = update.get("cost") if isinstance(update, dict) else None
            if (
                isinstance(update, dict)
                and update.get("sessionUpdate") == "usage_update"
                and isinstance(cost, dict)
                and cost.get("currency") == "USD"
                and isinstance(cost.get("amount"), int | float)
                and not isinstance(cost.get("amount"), bool)
            ):
                seen[f"{_ACP_COST}{(msg.get('params') or {}).get('sessionId')}"] = Usage(
                    cost_usd=float(cost["amount"])
                )
    turns = [u for k, u in seen.items() if k.startswith("turn:")]
    costs = [u.cost_usd for k, u in seen.items() if k.startswith(_ACP_COST)]
    model = seen.get(_ACP_MODEL)
    if not turns and not costs:
        return None
    return replace(
        _sum(turns),
        cost_usd=sum(c for c in costs if c is not None) if costs else None,
        model=model.model if model else None,
    )


def _envelope_acp(log_path: Path) -> dict | None:
    seen: dict[str, Usage] = {}
    try:
        u = _stream_acp(log_path.read_text().splitlines(), seen)
    except OSError:
        return None

    def covered(sent: Usage) -> bool:  # its session's running cost rose after it was sent
        now = seen.get(f"{_ACP_COST}{sent.model}")
        cost = now.cost_usd if now else None
        return cost is not None and (sent.cost_usd is None or cost > sent.cost_usd)

    cut_off = any(k.startswith(_ACP_UNANSWERED) and not covered(v) for k, v in seen.items())
    if cut_off:
        # A turn cut off before its answer reached a prompt and spent an unknown amount: its
        # tokens are written (zero if none came) and no model, so nothing prices what was seen
        # as the whole, and the session is unknown spend under every dollar cap.
        u = replace(u or Usage(), cost_usd=None, model=None)
    if u is None:
        return None
    envelope: dict = {
        ACP_ENVELOPE: True,
        **({ACP_CUT_OFF: True} if cut_off else {}),
        "usage": {k: getattr(u, k) for k in KINDS},
        "model": u.model,
    }
    if u.cost_usd is not None:
        envelope["total_cost_usd"] = u.cost_usd
    return envelope


def acp_cut_off(log_path: Path) -> bool:
    """Was a turn in this ACP log cut off before its answer, with no cost reported? Its tokens
    are not the whole, so nothing may price them: not even the launch model."""
    return (_envelope_acp(log_path) or {}).get(ACP_CUT_OFF) is True


def _session_id_acp(log_path: Path) -> str | None:
    try:
        lines = log_path.read_text().splitlines()
    except OSError:
        return None
    for rec in _acp_log.records(lines):
        if rec.get("dir") == "client" and rec.get("event") == "session" and rec.get("session_id"):
            return str(rec["session_id"])
    return None


@dataclass(frozen=True)
class Reader:
    """A log schema Kraft knows how to parse.

    In code, never in YAML: an operator must not be able to break a parser by
    editing config. A harness file names one; adding one is a release.
    """

    name: str
    stream: Callable[[Iterable[str], dict], Usage | None]
    #: Deliberately still `dict | None`, not a narrower type: `read_envelope`
    #: hands back either the raw agent envelope (arbitrary external JSON, one
    #: shape per harness) or `_combine`'s own dict, and its only reader is
    #: `from_envelope`, which is already written to treat either as an
    #: untrusted mapping via `.get()`. Typing it narrower would need `Any` for
    #: the raw-envelope branch or reshaping `_combine` (out of scope here) for
    #: no caller that reads a key it shouldn't -- Kraft-5d510.14 stopped here.
    envelope: Callable[[Path], dict | None]
    rate_limit: Callable[[Path], RateLimitInfo | None]
    #: The CLI's own resumable-session id, off this schema's log -- distinct
    #: from Kraft's own `worker_sessions.id` (Kraft-cvnx1). None for a schema
    #: with no such id to extract.
    session_id: Callable[[Path], str | None] = lambda _log_path: None
    #: What each background job still running when the last turn ended was
    #: running (Kraft-xvugd). `[]` for a schema that cannot tell.
    unfinished_jobs: Callable[[Path], list[str]] = lambda _log_path: []
    #: False for a schema that carries tokens but never a cost (codex, cursor,
    #: amp): its sessions are priced from `prices.json` or not at all, which
    #: `kraft admin doctor` checks per harness (Kraft-9efnk.10).
    reports_cost: bool = True
    #: True when a resumed session's envelope repeats the CLI session's
    #: earlier spend (claude's `modelUsage` and cost, codex's thread usage,
    #: opencode's session export), so `net_of_earlier` subtracts the earlier
    #: log's. False when the log counts only its own requests (cursor's
    #: per-invocation `result`, amp's per-request `assistant` lines,
    #: antigravity's steps): netting those would zero a resume (Kraft-tugdf.23).
    running_totals: bool = True


READERS: dict[str, Reader] = {
    "claude-stream-json": Reader(
        name="claude-stream-json",
        stream=from_stream,
        envelope=read_envelope,
        rate_limit=_rate_limit_claude,
        session_id=_session_id_claude,
        unfinished_jobs=_unfinished_jobs_claude,
    ),
    "codex-json": Reader(
        name="codex-json",
        stream=_stream_codex,
        envelope=_envelope_codex,
        rate_limit=_rate_limit_codex,
        session_id=_session_id_codex,
        reports_cost=False,
    ),
    # Cursor's `agent -p --output-format stream-json` (Kraft-bosip). Its
    # `system`/`init` line is claude's shape, so the chat id reads the same.
    # Tokens are only on the closing `result` line, so there is nothing to show
    # live: `from_stream` would write a row of zero tokens under the display
    # name `init.model` carries. The envelope reads the `result` lines.
    "cursor-stream-json": Reader(
        name="cursor-stream-json",
        stream=lambda _lines, _seen: None,
        envelope=_envelope_cursor,
        rate_limit=lambda _log_path: None,
        session_id=_session_id_claude,
        reports_cost=False,
        running_totals=False,
    ),
    # Amp's `--stream-json` is Claude Code's shape (ampcode.com/docs/cli/
    # streaming-json, Kraft-gvrke): live progress off `assistant` lines and the
    # thread id off `system`/`init` read unchanged. Only the envelope differs.
    # No rate-limit event is documented, so there is nothing to read one off.
    "amp-stream-json": Reader(
        name="amp-stream-json",
        # `live=False`, unlike claude's own entry below: Amp has no exit
        # envelope to correct a live undercount with (`_envelope_amp`'s own
        # docstring), so its live tick reports the same number its envelope
        # would -- accurate or not, that question is out of scope here.
        stream=functools.partial(from_stream, live=False),
        envelope=_envelope_amp,
        rate_limit=lambda _log_path: None,
        session_id=_session_id_claude,
        reports_cost=False,
        running_totals=False,
    ),
    "opencode-json": Reader(
        name="opencode-json",
        stream=_stream_opencode,
        envelope=_envelope_opencode,
        rate_limit=_rate_limit_opencode,
        session_id=_session_id_opencode,
    ),
    "antigravity-stream-json": Reader(
        name="antigravity-stream-json",
        stream=_stream_antigravity,
        envelope=_envelope_antigravity,
        rate_limit=_rate_limit_antigravity,
        session_id=_session_id_antigravity,
        reports_cost=False,
        running_totals=False,
    ),
    "acp": Reader(
        name="acp",
        stream=_stream_acp,
        envelope=_envelope_acp,
        rate_limit=lambda _log_path: None,
        session_id=_session_id_acp,
        running_totals=False,
    ),
}


def read(log_path: Path, result_path: Path, reader: str | None = None) -> Usage | None:
    """Usage for a finished session: the result file wins, the log envelope
    backs it up -- but only when `reader` names a schema Kraft can parse.
    `reader=None` means the harness declared no log-based usage reading
    (`source: result_file`), so only the result file is consulted; an unknown
    name is a config error, not a silent skip.
    """
    try:
        # A worker wrote it: no symlink is followed, no FIFO waited on.
        result = json.loads(read_no_follow(Path(result_path)))
    except (OSError, ValueError, RecursionError):  # nested deeper than the parser recurses
        result = None
    if isinstance(result, dict):
        u = from_envelope(result)
        if u is not None:
            return u
    if reader is None:
        return None
    return from_envelope(READERS[reader].envelope(log_path))


def usd(n: float) -> str:
    """Dollars as the web UI's budget meter prints them (`format.ts` `usd`):
    cents from $1 up, a tenth of a cent under it, so a stop under a dollar
    names the same number as the meter beside it. Rounded half up on the
    float's exact value, as JavaScript's `toFixed` does: Python's own format
    rounds an exact binary tie to even, so $0.0625 would read $0.062 here and
    $0.063 on the meter."""
    if not math.isfinite(n):
        return f"${n}"
    step = Decimal("0.01") if n >= 1 else Decimal("0.001")
    # Enough digits for any finite float: the default 28 refuses a cap of 1e26 and up.
    with localcontext(prec=400):
        return f"${Decimal(n).quantize(step, rounding=ROUND_HALF_UP)}"


def cap_usd(n: float) -> str:
    """A dollar cap as it was set: `usd`'s digits, and more where the cap has
    more, so a cap of $0.0001 never reads "$0.000" (as if it were zero) and
    one just raised to $0.0705 never reads as the $0.070 it replaced."""
    if not math.isfinite(n):
        return f"${n}"
    exact = Decimal(repr(n))
    if exact.as_tuple().exponent < (-2 if n >= 1 else -3):
        return f"${exact:f}"
    return usd(n)
