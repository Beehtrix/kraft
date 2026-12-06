"""Helpers from `tests/executor/test_reply_round_walks.py`, shared with the
test files that import them."""

from datetime import timedelta

from kraft import waits
from kraft.adapters import forge
from support.bot_threads import note
from support.live_bot import bot_says
from support.review_rig import events_of, report_of


def _round_records(rig):
    """The `findings_measured` records a reply round wrote."""
    return [e for e in events_of(rig, "findings_measured") if e["payload"].get("reply_round")]


def _early(node):
    node["fix_loop"]["early"] = True


_RED = (forge.FailedJob("test", "failed", "script_failure"),)


async def _walk_answering(rig, fake, answers, *, walks=14, step=63):
    """Walk to completion; once a reply round has started, the bot answers thread T1 with the next
    of `answers` (a body) -- once per round. Returns each walk's status."""
    seen, answered = [], 0
    for n in range(walks):
        rig.clock(10 + n * step)
        seen.append(await rig.walk())
        if seen[-1] == "completed":
            return seen
        if len(events_of(rig, "reply_round_started")) > answered and answered < len(answers):
            # The bot answers just after the clock's now: after every read so far, before the next.
            at = (waits.now() + timedelta(seconds=1)).isoformat()
            bot_says(fake, "T1", note(f"A{answered}", "a", answers[answered], at=at))
            answered += 1
    raise AssertionError(f"not completed after {walks} walks: {seen}")


def _report_entries(rig, **match):
    return [e for e in report_of(rig)["entries"] if all(e.get(k) == v for k, v in match.items())]


def _ci_in_the_round(fake, rig, *, red_at=None):
    """Green until a reply round starts (the first measurement's CI), then pending; red from
    `red_at` seconds on while `on_failure`'s repair has not run, green after it."""
    read = fake.ci_status

    async def ci_status(**kw):
        in_round = bool(events_of(rig, "reply_round_started"))
        repaired = any(t.endswith("repair_checks") for t in rig.triaged)
        red = in_round and not repaired and red_at is not None and waits.now() >= rig.moment(red_at)
        fake.ci_states = [
            "failed" if red else "pending" if in_round and not repaired else "success"
        ]
        fake.ci_failed_jobs = [_RED if red else ()]
        return await read(**kw)

    fake.ci_status = ci_status
