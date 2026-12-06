"""The web's wording, ported (spec §4.5): where a board row sits and what it
says, as `frontend/src/ng/board/model.ts`, `rowText.ts` and `format.ts` say
it. `tests/console/wording_cases.json` holds both to the same cases, so a
change on one side that the other lacks fails CI. Moving this wording to the
server is Kraft-w12dy."""

from __future__ import annotations

import math
import re
from datetime import datetime

from kraft import takeover

#: The board's groups, in order, with their headings (`STATUS_GROUPS`).
GROUPS = (
    ("needs", "Needs you"),
    ("running", "Running"),
    ("not_started", "Not started"),
    ("done", "Done"),
)

#: A display status's group; None is decided by the current node (`GROUP`).
_GROUP = {
    "needs_you": "needs",
    "failed": "needs",
    "paused": None,
    "blocked": None,
    "done": "done",
    "cancelled": "done",
    "archived": "done",
    "running": "running",
    "waiting": "running",
    "escalated": "running",
    "taken_over": "running",
    "queued": "running",
}


def _or(value, fallback):
    """TypeScript's `??`: `fallback` only for a missing value, not for `""`."""
    return fallback if value is None else value


def group_of(row: dict) -> str:
    """`groupOf`: a paused item with no current node was filed and never
    started; one paused mid-chain waits on a person. A blocked item with no
    current node has not started either; one blocked mid-chain stays with the
    running."""
    # None, or a display status from a newer server, reads as running.
    group = _GROUP.get(row.get("display_status"), "running")
    if group is not None:
        return group
    if not row.get("current_node_id"):
        return "not_started"
    return "running" if row["display_status"] == "blocked" else "needs"


def sort_rows(rows: list[dict]) -> list[dict]:
    """`sorter("attention")`: what needs you first, then the newest change."""
    newest = sorted(rows, key=lambda row: row.get("updated_at") or "", reverse=True)
    return sorted(newest, key=lambda row: group_of(row) != "needs")


def chain_of(row: dict) -> str:
    """`chainLabel(chainOf)`: the chain an item runs, `default` when it names none,
    `one-off` for a chain filed with that item alone."""
    named = row.get("chain_template") or (row.get("chain_definition") or {}).get("template_id")
    return "one-off" if named == "@one-off" else _or(named, "default")


def node_words(node: str) -> str:
    """`nodeWords`: `merge_request` or `merge-request` reads "merge request"."""
    return re.sub(r"[_-]+", " ", node)


def gate_words(gate: dict | str) -> str:
    """`gateWords`: what a gate decides, its id without a trailing "approval"
    ("spec_approval" reads "spec"), never its document."""
    n = {"id": gate} if isinstance(gate, str) else gate
    return node_words(re.sub(r"[_-]approval$", "", n["id"]))


def display_name(node: dict) -> str:
    """`displayName`: a gate by what it decides ("approve spec"), any other
    node in words."""
    return f"approve {gate_words(node)}" if node.get("kind") == "gate" else node_words(node["id"])


def _named(nodes: list[dict] | None, node_id: str) -> dict:
    return next((n for n in nodes or [] if n.get("id") == node_id), {"id": node_id})


def name_of(nodes: list[dict] | None, node_id: str) -> str:
    """`nameOf`: `display_name` for a node known by id, found in the chain
    for its kind and artifact, else its id in words."""
    return display_name(_named(nodes, node_id))


def gate_name(nodes: list[dict] | None, node_id: str) -> str:
    """`gateName`: `name_of` for an id known to be a gate, whether or not the
    chain lists it as one."""
    return display_name({**_named(nodes, node_id), "kind": "gate"})


def nodes_of(item: dict) -> list[dict] | None:
    """The nodes of the item's chain, for `name_of` and `gate_name`."""
    return (item.get("chain_definition") or {}).get("nodes")


def capitalise(text: str) -> str:
    """`capitalise`: the first letter upper case, the rest as they are."""
    return text[:1].upper() + text[1:]


def _node_of(row: dict) -> str:
    return _or(_or((row.get("stop") or {}).get("node"), row.get("current_node_id")), "")


def _all_done(progress: dict) -> bool:
    tasks = progress.get("tasks") or []
    return bool(tasks) and all(task.get("state") == "done" for task in tasks)


def _first_sentence(text: str) -> str:
    """Up to the first full stop that ends a sentence, not one inside "$0.04"."""
    return re.split(r"\.(?:\s|$)", text)[0]


def _fallback_name(to: object) -> str:
    """What a fallback switched to: its model when it names one, else its harness."""
    if isinstance(to, str):
        return to
    if not isinstance(to, dict):
        return ""
    model, harness = to.get("model"), to.get("harness")
    if isinstance(model, str) and model:
        return model
    return harness if isinstance(harness, str) else ""


def reason_tail(row: dict, now: float) -> str:
    """`reasonTail`: the row's one short line, per status and stop kind.
    `now` is seconds since the epoch."""
    node = name_of(nodes_of(row), _node_of(row))
    stop = row.get("stop") or {}
    tail = _tail(row, stop, node, now)
    on = _fallback_name((row.get("fallback") or {}).get("to"))
    return f"{tail} · on {on}" if on else tail


def waiting_for_checkout(queued: dict | None) -> str | None:
    """`waitingForCheckout`: why a queued item waits, when another in-place
    item is using its checkout rather than a slot being busy."""
    if not queued or queued.get("why") != "checkout":
        return None
    title = queued.get("held_by_title")
    holder = "another item" if title is None else f"“{title}”"
    return f"waiting for the checkout: {holder} is using it"


#: `rowText.ts`'s `QUEUED_VERB`: the start a queued request makes, in words.
_QUEUED_VERB = {
    "resume": "resume",
    "start": "start",
    "retry": "retry",
    "continue": "continue past its gate",
    "self_retry": "retry, as its escalation asked",
    "escalate": "escalate",
    "reply": "answer its review",
    "follow_up": "run its agents at the stop",
}


def queued_verb_words(verb: str) -> str:
    """`queuedVerbWords`."""
    return _QUEUED_VERB.get(verb) or node_words(verb)


#: `rowText.ts`'s `mrRefText`: a merge request's number with its forge's
#: sign, from the URL `mr_ref` carries.
_PULL = re.compile(r"/pull/\d+(?:[/?#]|$)")


def mr_ref_text(ref: dict | None) -> str:
    """`mrRefText`: `#N` on GitHub (`/pull/N`), `!N` on GitLab
    (`/-/merge_requests/N`). A URL that says neither keeps the old `!` —
    the sign GitLab uses and the one every existing fixture already reads —
    rather than guessing a forge from the host."""
    ref = ref or {}
    return f"{'#' if _PULL.search(ref.get('url') or '') else '!'}{ref['number']}"


def _mr_ref(payload: dict, key: str) -> str:
    """`mr_ref_text` for an event payload: the old lone `!` when the number is missing."""
    number = payload.get(key)
    return mr_ref_text({"number": number, "url": payload.get("url")}) if number is not None else "!"


def _tail(row: dict, stop: dict, node: str, now: float) -> str:
    # An item with no node to name reads without "at ...", and without a leading separator.
    where = f" at {node}" if node else ""
    match row.get("display_status"):
        case "needs_you":
            reason = stop.get("reason")
            match stop.get("kind"):
                case "gate":
                    return gate_name(nodes_of(row), _or(row.get("pending_gate"), _node_of(row)))
                case "question":
                    asked = re.sub(r"^needs_context:\s*", "", _or(reason, ""))
                    return f"agent asks: {asked}".strip()
                # A cap or budget stop's reason goes on to what was not
                # interrupted, a checkout stop's to what to do: the row keeps
                # its first sentence.
                case "cap" | "budget" | "checkout":
                    return _first_sentence(reason) if reason else f"waiting for you{where}"
                case _:
                    # A reason in paragraphs (the fix-loop judge's) is still one row.
                    return " ".join(reason.split()) if reason else f"waiting for you{where}"
        case "failed":
            return f"failed{where}"
        case "paused":
            return f"paused{where}" if row.get("current_node_id") else "created paused"
        case "running":
            step, progress = row.get("step"), row.get("progress")
            if step:
                if step.get("name") and step.get("task"):
                    return f"{step['index']} of {step['count']} · {step['name']} › {step['task']}"
                return f"{node} · step {step['index']} of {step['count']}"
            # A finished plan has no task left to count.
            if progress and not _all_done(progress):
                return f"{node} · task {progress['current']} of {progress['total']}"
            return node
        case "waiting":
            # A step waiting for its machine says why, as `waiting for gpu-box (full)`.
            if stop.get("kind") == "wait" and stop.get("reason"):
                return f"{node + ' · ' if node else ''}{stop['reason']}"
            at = _or(stop.get("resume_at"), row.get("retry_at"))
            if not at:
                return f"waiting{where}"
            # A CI wait checks again; only a rate limit retries.
            again = "next check" if stop.get("kind") == "wait" else "retry"
            return f"{node + ' · ' if node else ''}{again} {until(at, now)}"
        case "queued":
            return waiting_for_checkout(row.get("queued")) or "waiting to start"
        case "blocked":
            return "waiting on another item"
        case "escalated":
            return "escalation running"
        case "taken_over":
            since = (row.get("takeover") or {}).get("since")
            if not since:
                return "taken over"
            return f"taken over since {takeover.since_text(since, datetime.fromtimestamp(now))}"
        case "done":
            mr = row.get("mr_ref")
            return f"merged {mr_ref_text(mr)}" if mr else "completed"
        case "cancelled":
            return "cancelled"
        case _:
            return ""


def is_hot(row: dict) -> bool:
    """Whether the node the item stands on needs you: amber. A paused item
    waits on nobody; an escalated one is a stop that needed a person."""
    status = row.get("display_status")
    return (group_of(row) == "needs" and status != "paused") or status == "escalated"


def chain_marks(row: dict) -> list[dict]:
    """`chainMarks`: each node of the item's chain, done, the one it stands
    on (`hot` when it needs you), or still to run; gates marked."""
    nodes = (row.get("chain_definition") or {}).get("nodes") or []
    ended = row.get("display_status") in ("done", "cancelled", "archived")
    current = row.get("current_node_id") or ""
    # Inside a group's body the item stands at the group (`group.node`).
    at = next(
        (
            k
            for k, n in enumerate(nodes)
            if n.get("id") == current
            or (n.get("kind") == "group" and current.startswith(f"{n['id']}."))
        ),
        -1,
    )
    hot = is_hot(row)

    def state(k: int) -> str:
        if ended or 0 <= at and k < at:
            return "done"
        if k == at:
            return "hot" if hot else "current"
        return "todo"

    return [
        {"node": n.get("id"), "gate": n.get("kind") == "gate", "state": state(k)}
        for k, n in enumerate(nodes)
    ]


def _seconds(iso: str | None) -> float | None:
    if not iso:
        return None
    try:
        return datetime.fromisoformat(iso).timestamp()
    except ValueError:
        return None


def ago(iso: str | None, now: float) -> str:
    """`ago`: "just now", "12m ago", "3h ago", "4d ago"; "" for no time."""
    then = _seconds(iso)
    if then is None:
        return ""
    minutes = math.floor((now - then) / 60)
    if minutes < 1:
        return "just now"
    if minutes < 60:
        return f"{minutes}m ago"
    hours = minutes // 60
    return f"{hours}h ago" if hours < 24 else f"{hours // 24}d ago"


def until(iso: str | None, now: float) -> str:
    """`until`: the same scale pointed forwards; "expired" once it has passed."""
    then = _seconds(iso)
    if then is None:
        return ""
    if then - now <= 0:
        return "expired"
    minutes = math.floor((then - now) / 60)
    if minutes < 60:
        return f"in {max(minutes, 1)}m"
    hours = minutes // 60
    return f"in {hours}h" if hours < 24 else f"in {hours // 24}d"


def elapsed(seconds: float) -> str:
    """`format.ts`'s `elapsed`, from seconds: "59s", "12m", "3h 12m", "1d 4h"."""
    # floor(x + 0.5): JavaScript's Math.round, which Python's round() is not at .5.
    s = max(0, math.floor(seconds + 0.5)) if math.isfinite(seconds) else 0
    if s < 60:
        return f"{s}s"
    m = s // 60
    if m < 60:
        return f"{m}m"
    h = m // 60
    if h < 24:
        return f"{h}h {m % 60}m" if m % 60 else f"{h}h"
    d = h // 24
    return f"{d}d {h % 24}h" if h % 24 else f"{d}d"


def status_words(item: dict) -> str:
    """The header's status, as the web's badge says it (`headerState`), in
    sentence case: an item filed paused and never started is "Not started"."""
    if item.get("display_status") == "paused" and not item.get("current_node_id"):
        return "Not started"
    return (item.get("display_status") or "running").replace("_", " ", 1).capitalize()


def usd(amount: float) -> str:
    """`format.ts`'s `usd`: cents from a dollar up, a tenth of a cent below."""
    return f"${amount:.2f}" if amount >= 1 else f"${amount:.3f}"


#: `status.ts`: a budget stop the item could raise, but not now.
RAISE_REFUSED = "Kraft takes no raise for it right now."
#: `status.ts`: a budget stop the item cannot raise.
NOT_RAISABLE = (
    "The item can't raise this cap: the policy or the chain sets it. Retry once it is "
    "raised there, or after local midnight for the daily cap."
)
#: `cause.tsx`: a refused forge credential, fixed where the server runs.
FORGE_LOGIN_HINT = (
    "Sign the forge CLI in on the server's machine: `gh auth login`, or `glab auth login` "
    "for GitLab. If git itself can't authenticate, check its credentials there too "
    "(`gh auth setup-git`, your SSH key or credential helper). Then Retry."
)
#: `cause.tsx`: a forge token that needs single sign-on, fixed on the forge's website.
FORGE_SSO_HINT = (
    "Open this address to authorize the forge CLI's token for single sign-on, then Retry: {sso_url}"
)
#: `cause.tsx`: the same for an API account's token; {account} is its name.
FORGE_ACCOUNT_SSO_HINT = (
    "Open this address to authorize forge account {account}'s token for single sign-on, "
    "then Retry: {sso_url}"
)
#: `cause.tsx`: the same when the account's name cannot be printed (it holds a backtick).
FORGE_ACCOUNT_SSO_UNNAMED_HINT = (
    "Open this address to authorize the forge account's token for single sign-on, "
    "then Retry: {sso_url}"
)
#: `cause.tsx`: a forge token (an API account's) that could not sign in, by the kind of source
#: (`TokenSource.label()`'s first word); {value} is the variable or path, {account} its name.
FORGE_TOKEN_HINTS = {
    "env": "Set `{value}` to a new token where Kraft starts, then restart Kraft. Then Retry.",
    "file": (
        "Put a new token in the file, then check it with `kraft admin forge test {account}`. "
        "Then Retry: `{value}`"
    ),
    "command": (
        "Fix the token command for {account} in forges.yaml, then check it with "
        "`kraft admin forge test {account}`. Then Retry."
    ),
    "git-credential": (
        "Save a new token in git's credential helper for this host, then check it with "
        "`kraft admin forge test {account}`. Then Retry."
    ),
}
#: `bannerWords.ts`: a failure the repo's settings can answer.
REPO_FIX = "Check the repo settings."


def _admits(item: dict, verb: str, rule: bool) -> bool:
    """`admits`: the server's `actions` when it sends them (an empty list
    too), else `rule`, for a server older than them."""
    actions = item.get("actions")
    return verb in actions if actions is not None else rule


def _budget_raise(stop: dict) -> str | None:
    """`budgetRaise`, from the stop: `limit`, `item`, or None."""
    if stop.get("kind") != "budget":
        return None
    if stop.get("limit"):
        return "limit"
    return "item" if stop.get("scope") == "work_item" else None


def _offers_raise(item: dict) -> bool:
    """`offersRaise`: the item can raise the cap and the server admits the door."""
    how = _budget_raise(item.get("stop") or {})
    if how == "item":
        return _admits(item, "raise_budget", True)
    return _admits(item, "retry", True) if how == "limit" else False


def _sso_url(facts: dict) -> str:
    """`ssoUrl`: `facts.sso_url` when it is `https://` printable ASCII, no backtick."""
    url = facts.get("sso_url")
    return url if isinstance(url, str) and re.fullmatch(r"https://[!-_a-~]+", url) else ""


def _sso_hint(facts: dict) -> str:
    """`forgeHint` for `forge_sso`: names the API account when `account` is plain text."""
    account, url = facts.get("account"), _sso_url(facts)
    if isinstance(account, str) and account:
        hint = FORGE_ACCOUNT_SSO_HINT if "`" not in account else FORGE_ACCOUNT_SSO_UNNAMED_HINT
        return hint.format(account=account, sso_url=url)
    return FORGE_SSO_HINT.format(sso_url=url)


def _token_hint(facts: dict) -> str:
    """`forgeHint`: the token hint for the source's kind, or "" unless `account` and `source`
    are plain text and the source is one the hints know (a variable or path has a value)."""
    account, source = facts.get("account"), facts.get("source")
    if not all(isinstance(v, str) and v and "`" not in v for v in (account, source)):
        return ""
    kind, _, value = source.partition(" ")
    hint = FORGE_TOKEN_HINTS.get(kind)
    if hint is None or (kind in ("env", "file")) != bool(value):
        return ""
    return hint.format(account=account, value=value)


def _failed_fix(stop: dict) -> str:
    """`failedFix`: `forge_sso`, `forge_token`, `forge_login`, `retry` or `repo`."""
    facts = stop.get("facts") or {}
    cause = facts.get("cause")
    if cause == "forge_auth":
        if _sso_url(facts):
            return "forge_sso"
        return "forge_token" if _token_hint(facts) else "forge_login"
    if stop.get("kind") != "infra" or cause == "stranded":
        return "retry"
    return "repo"


def sentence(text: str) -> str:
    """`sentence`: a capital first letter and one full stop."""
    return text[:1].upper() + re.sub(r"\.*\Z", "", text[1:], count=1) + "."


def banner_of(item: dict) -> dict | None:
    """`bannerOf`: a failed or needs-you item's banner as `{kind, node, name,
    text, way}` (`""` for none), or None for any other item. `name` is the
    node as a reader calls it (`gate_name`, `name_of`)."""
    words = _banner_words(item)
    if words is None:
        return None
    node, nodes = words["node"], nodes_of(item)
    named = gate_name if words["kind"] == "gate" else name_of
    return {**words, "name": named(nodes, node) if node else ""}


def banner_line(item: dict, now: float | None = None) -> str | None:
    """The stop banner (spec §7.2): the server's reason and the way on, in
    `banner_of`'s words and each kind's frame, as the web draws it."""
    if item.get("display_status") == "taken_over":
        since = (item.get("takeover") or {}).get("since")
        at = None if now is None else datetime.fromtimestamp(now)
        held = f" since {takeover.since_text(since, at)}" if since else ""
        reason = (item.get("stop") or {}).get("reason")
        return (
            f"A person has this item's session open{held}. Exiting it hands the item "
            f"back; if that terminal is gone, run `kraft item takeover {item['id']} --release`."
            + (f"\n{sentence(reason)}" if reason else "")
        )
    banner = banner_of(item)
    if banner is None:
        return None
    node, text, way = banner["name"], banner["text"], banner["way"]
    at = f"Stopped at {node}. " if node else ""
    said = {
        "gate": f"Waiting for you to {node}.",
        "question": f"The agent asks: {text}",
        "failed": f"Failed at {node}. {text}" if node else f"Failed. {text}",
        "limit": at + text,
        "stop": (at + text) if text else (f"Stopped at {node}." if node else "Stopped."),
    }[banner["kind"]]
    return f"{said} {way}".strip()


def _banner_words(item: dict) -> dict | None:
    stop = item.get("stop")
    if not stop or item.get("display_status") not in ("needs_you", "failed"):
        return None
    node = _or(stop.get("node"), "")
    if item["display_status"] == "failed":
        fix = _failed_fix(stop)
        sso = _sso_hint(stop.get("facts") or {})
        token = _token_hint(stop.get("facts") or {})
        ways = {"forge_login": FORGE_LOGIN_HINT, "forge_sso": sso, "forge_token": token}
        way = {**ways, "repo": REPO_FIX}.get(fix, "")
        text = sentence(reason) if (reason := _or(stop.get("reason"), "")) else ""
        return {"kind": "failed", "node": node, "text": text, "way": way}
    kind = stop.get("kind")
    if kind == "gate":
        return {"kind": "gate", "node": _or(item.get("pending_gate"), node), "text": "", "way": ""}
    if kind == "question":
        asked = _or(
            item.get("needs_context_question"),
            re.sub(r"^needs_context:\s*", "", _or(stop.get("reason"), "")),
        )
        return {"kind": "question", "node": node, "text": asked, "way": ""}
    if kind in ("cap", "budget"):
        default = "The budget ran out" if kind == "budget" else "A limit was reached"
        text = sentence(_or(stop.get("reason"), default))
        way = ""
        if kind == "budget" and not _offers_raise(item):
            way = RAISE_REFUSED if _budget_raise(stop) else NOT_RAISABLE
        return {"kind": "limit", "node": node, "text": text, "way": way}
    text = sentence(reason) if (reason := _or(stop.get("reason"), "")) else ""
    return {"kind": "stop", "node": node, "text": text, "way": ""}


#: `events.ts`'s `QUIET`: bookkeeping that would drown the run's story.
QUIET = frozenset(
    {
        "worker_session_created",
        "worker_session_exited",
        "chain_loaded",
        "plan_progress",
        "worktree_prepared",
        "steer_context_set",
        "permission_decision",
        "external_wait_observed",
        "findings_measured",
        "reply_round_started",
        "reply_send_started",
        "base_move_held",
        "run_forked",
        "cap_counters_reset",
        "session_reattached",
    }
)


def cancels_own(event: dict, before: dict | None) -> bool:
    """`cancelsOwn`: a cancel's own status write. `store.end_work_item`
    follows `work_item_cancelled` with `work_item_abandoned`; the cancel tells
    it, and "abandoned" alone is the other door, the abandon that deletes the
    worktree and branch."""
    return event.get("type") == "work_item_abandoned" and (before or {}).get("type") == (
        "work_item_cancelled"
    )


def _s(value: object) -> str:
    """`events.ts`'s `s`: JavaScript's `String(v)`, null and undefined as ""."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _cut(text: str, n: int = 70) -> str:
    # shortcut: counts code points where JavaScript counts UTF-16 units; they
    # differ only past the Basic Multilingual Plane, at the cut.
    return f"{text[: n - 1]}…" if len(text) > n else text


def _round(value: object) -> str:
    """`Number(cycle ?? 0) + 1`: a number as JavaScript reads it ("" is 0,
    "Infinity" is infinite, "inf" is no number), else "NaN"."""
    try:
        text = value.strip() if isinstance(value, str) else None
        if text is None:
            n = float(0 if value is None else value)
        elif text.lstrip("+-") == "Infinity":
            n = float(text.replace("Infinity", "inf"))
        elif text and (text.lstrip("+-").lower() in ("inf", "infinity", "nan") or "_" in text):
            return "NaN"  # Python reads these as numbers, JavaScript does not
        else:
            n = float(text or 0)
    except (TypeError, ValueError):
        return "NaN"
    if n != n:
        return "NaN"
    return ("-" if n < 0 else "") + "Infinity" if math.isinf(n) else _s(n + 1)


def task_name(path: str) -> str:
    """`taskName`: a task path's last part, `verification.review.code_review` → `code_review`."""
    return path.split(".")[-1]


def event_line(
    event: dict, nodes: list[dict] | None = None, before: dict | None = None
) -> str | None:
    """`eventLine`: one event as one line, or None for bookkeeping, each node
    named as `name_of` names it from the item's chain `nodes`. A type not
    listed reads as its own name. `before` is the event just before it in the
    item's history, for the one line that depends on it (`cancels_own`)."""
    kind = event.get("type") or ""
    if kind in QUIET or cancels_own(event, before):
        return None
    p = event.get("payload") or {}
    node_id = _s(_or(event.get("node_id"), p.get("node_id")))
    node = name_of(nodes, node_id) if node_id else ""
    on = f" on {node}" if node else ""
    # A gate the event names, else the node it is on, each as a reader names it.
    gate = gate_name(nodes, _s(p["gate"])) if p.get("gate") else node
    match kind:
        case "work_item_created":
            return "filed"
        case "node_started":
            return f"{node} started"
        case "node_completed":
            return f"{node} finished"
        case "node_skipped":
            return f"{node} skipped"
        case "worker_session_started":
            hook = p.get("hook_point")
            task = task_name(_s(hook)) if hook else "a session"
            return f"{task} started on {node}"
        case "worker_session_paused":
            return "a session stopped"
        case "session_unknown":
            return "a session was lost in a restart"
        case "agent_session_resumed":
            return f"{task_name(_s(p.get('task')))} resumed its session on {node}"
        case "scope_skipped":
            # A task or a step of a node (`node.step`, `node.step.task`).
            path = _s(p.get("path"))
            head = path.split(".")[0]
            if "." in path:
                return f"{task_name(path)} skipped on {name_of(nodes, head)}"
            return f"{name_of(nodes, head)} skipped"
        case "gate_requested":
            return f"{gate} is waiting for you"
        case "gate_approved":
            by = "passed on its own" if p.get("by") in ("agent", "kraft") else "approved by you"
            return f"{gate} · {by}"
        case "gate_rejected":
            note = f": {_cut(_s(p.get('note')), 50)}" if p.get("note") else ""
            return f"{gate} · rejected{note}"
        case "gate_superseded":
            return f"{gate} · closed by a retry"
        case "gate_reopened":
            reason = p.get("reason")
            why = {
                "retry": " by the retry",
                "conflict_resolved": " after a conflict was resolved",
                "base_changed": " after a base change",
                "merge_rejected": " after the merge train or queue rejected it",
                "escalation_committed": " after an escalation committed a change",
                "read_only_violated": " after a read-only step changed files",
                "unreviewed_change": " because the code changed after it was approved",
            }
            return f"{gate} · reopened{why.get(reason, '') if isinstance(reason, str) else ''}"
        case "fix_cycle_started":
            return f"{node} · fix loop round {_round(p.get('cycle'))}"
        case "fix_cycle_finished":
            # `=== true` and `=== false`: None means git could not say.
            committed = p.get("committed")
            did = ""
            if committed is True:
                did = " · the fix committed a change"
            elif committed is False:
                did = " · the fix changed nothing"
            return f"{node} · fix loop round {_round(p.get('cycle'))}{did}"
        case "work_item_needs_human":
            reason = re.sub(r"^needs_context:\s*", "", _s(p.get("reason")))
            return f"stopped{' at ' + node if node else ''}: {_cut(reason, 240)}"
        case "escalation_message":
            return f"escalation{on}: {_cut(_s(p.get('message')), 240)}"
        case "pause_requested":
            return "paused"
        case "work_item_resumed":
            return "resumed"
        case "work_item_retried":
            return f"retried{' ' + node if node else ''}"
        case "steer_undelivered":
            steer = f": {_cut(_s(p.get('steer')), 240)}" if p.get("steer") else ""
            return f"steer not delivered{steer}"
        case "work_item_rate_limited":
            return f"{node} hit a rate limit"
        case "work_item_waiting":
            return f"{node} is waiting"
        case "work_item_queued":
            wait = waiting_for_checkout(p)
            return f"queued to {queued_verb_words(_s(p.get('verb')))}" + (
                f" · {wait}" if wait else ""
            )
        case "work_item_cancelled":
            return "cancelled"
        case "work_item_completed":
            return "finished"
        case "work_item_manually_completed":
            reason = f": {_cut(_s(p.get('reason')), 240)}" if p.get("reason") else ""
            return f"marked complete{reason}"
        case "work_item_abandoned":
            return "abandoned"
        case "work_item_archived":
            if not p.get("kept_branch"):
                return "archived"
            commits = p.get("unpushed_commits")
            plural = "" if commits == 1 else "s"
            kept = f"kept {_s(p['kept_branch'])}: {_s(commits)} unpushed commit{plural}"
            return f"archived · {kept}"
        case "work_item_restored":
            return "restored"
        case "mr_opened":
            return f"MR {_mr_ref(p, 'number')} opened"
        case "mr_closed":
            by = p.get("by")
            closer = f" by {_s(by)}" if by and by != "cancel" else ""
            return f"MR {_mr_ref(p, 'ref')} closed{closer}"
        case "mr_reopened":
            return f"MR {_mr_ref(p, 'ref')} reopened"
        case "merge_refused_unreviewed":
            if p.get("source") == "forge":
                where = (
                    "it is on the item's branch to review"
                    if p.get("fast_forwarded")
                    else "pull it into the branch by hand"
                )
                late = "a commit reached the merge request after the review"
                return f"{node} · not merged: {late}; {where}"
            return f"{node} · not merged: the code is not what the final review approved"
        case "merge_landed_unreviewed":
            return f"{node} · the forge merged a head the final review did not approve"
        case "reviewed_head_repinned":
            # Kraft's own rewrite of the approved head (`kraft.reviewed_head.repin`).
            how = {
                "rebase": " with Kraft's own rebase",
                "pointer_bump": " with Kraft's own pointer bump",
            }
            cause = p.get("cause")
            return f"reviewed head moved{how.get(cause, '') if isinstance(cause, str) else ''}"
        case "budget_raised" | "budget_changed":
            return f"budget set to ${_s(p.get('budget_usd'))}"
        case "work_item_title_edited":
            return "title edited"
        case "work_item_description_edited":
            return "brief edited"
        case "one_off_chain_approved":
            return "one-off chain approved"
        case _:
            return kind.replace("_", " ")


def event_age(iso: str | None, now: float) -> str:
    """`events.ts`'s `age`: "now", "6m", "1h 10m", "2h"."""
    then = _seconds(iso)
    if then is None or now - then < 60:
        return "now"
    minutes = math.floor((now - then) / 60)
    if minutes < 60:
        return f"{minutes}m"
    hours, rest = divmod(minutes, 60)
    return f"{hours}h {rest:02d}m" if rest else f"{hours}h"
