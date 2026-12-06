"""Terminal formatting for the `kraft` CLI.

Pure presentation: nothing here knows what a work item is, and nothing here
makes a request. `cli.py` chooses a renderer per verb and never formats inline,
so the later CLI sub-projects (a log line, a diff stat block) add functions here
rather than growing the dispatch table.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import unicodedata
from datetime import UTC, datetime
from typing import TextIO

from kraft.vocab import DisplayStatus
from kraft.vocab.total import total

RESET = "\033[0m"
DIM = "\033[2m"

#: Every CSI escape: `paint`'s colours, and the erase-line and colour codes a CI
#: trace or an agent writes. Column widths are measured with these removed: a
#: painted cell is ~9 bytes wider than it draws, and measuring the painted
#: string shears every column to its right (spec F §2.1).
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")

#: `rowText.ts`'s `mrRefText`, as `console/words.py`'s `mr_ref_text`.
_PULL = re.compile(r"/pull/\d+(?:[/?#]|$)")


def mr_ref_text(ref: dict) -> str:
    """`mrRefText`: `#N` on GitHub (`/pull/N`), `!N` on GitLab
    (`/-/merge_requests/N`). A URL that says neither keeps the old `!` —
    the sign GitLab uses and the one every existing fixture already reads —
    rather than guessing a forge from the host."""
    return f"{'#' if _PULL.search(ref.get('url') or '') else '!'}{ref['number']}"


#: Display status -> ANSI colour, as the web's TONE (frontend/src/ng/item/status.ts):
#: blue is running, yellow needs a person, red failed, green done, the rest dim.
DISPLAY_COLORS = total(
    DisplayStatus,
    {
        DisplayStatus.RUNNING: "\033[34m",
        DisplayStatus.NEEDS_YOU: "\033[33m",
        DisplayStatus.ESCALATED: "\033[33m",
        DisplayStatus.TAKEN_OVER: "\033[33m",
        DisplayStatus.FAILED: "\033[31m",
        DisplayStatus.DONE: "\033[32m",
        DisplayStatus.PAUSED: DIM,
        DisplayStatus.WAITING: DIM,
        DisplayStatus.QUEUED: DIM,
        DisplayStatus.BLOCKED: DIM,
        DisplayStatus.CANCELLED: DIM,
        DisplayStatus.ARCHIVED: DIM,
    },
    name="DISPLAY_COLORS",
)


def use_color(stream: TextIO | None = None) -> bool:
    """Colour only into a terminal, and never when NO_COLOR is set.

    A piped `kraft view list` is consumed by something that wants text, not escapes.
    """
    stream = stream or sys.stdout
    if os.environ.get("NO_COLOR"):
        return False
    try:
        return bool(stream.isatty())
    except (AttributeError, ValueError):
        return False


def paint(text: str, code: str, stream: TextIO | None = None) -> str:
    return f"{code}{text}{RESET}" if code and use_color(stream) else text


def strip_ansi(text: str) -> str:
    return _ANSI.sub("", text)


def terminal_lines(text: str) -> list[str]:
    """`text`, a terminal's output such as a CI job log, as the lines it left
    showing. A `\r` rewrites its line (a progress bar, GitLab's section
    markers), so only what follows the last one stays, and that is cut before
    the colour codes go, or `\r\x1b[0K\n` would read as a plain line ending."""
    if not text:
        return []
    lines = text.replace("\r\n", "\n").removesuffix("\n").split("\n")
    return [strip_ansi(ln.rstrip("\r").rsplit("\r", 1)[-1]) for ln in lines]


def visible_width(text: str) -> int:
    """What the cell draws, not what it stores."""
    return len(strip_ansi(text))


def printable(text: str) -> str:
    """`text` with every character a terminal would act on written out as
    its escape: a command or a path read from a repository is shown as it
    is, never obeyed (an ANSI sequence in a CI line could otherwise show one
    command while another is saved)."""
    return "".join(c if c.isprintable() else c.encode("unicode_escape").decode() for c in text)


def human_size(n: int) -> str:
    """Bytes as `12.1G`: the largest unit the number reaches, one decimal at most."""
    for unit, size in (("T", 1024**4), ("G", 1024**3), ("M", 1024**2)):
        if n >= size:
            return f"{n / size:.1f}".removesuffix(".0") + unit
    return f"{n // 1024}K"


def relative_time(iso: str | None, now: datetime | None = None) -> str:
    """ "4m ago". A board is scanned, not read; an ISO timestamp is neither.

    Never raises: an unparseable or missing timestamp renders "-" rather than
    taking down the whole table over one bad row.
    """
    if not iso:
        return "-"
    try:
        when = datetime.fromisoformat(iso)
    except ValueError:
        return "-"
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    seconds = ((now or datetime.now(UTC)) - when).total_seconds()
    if seconds < 60:
        return "just now"
    for size, suffix in ((86400, "d"), (3600, "h"), (60, "m")):
        if seconds >= size:
            return f"{int(seconds // size)}{suffix} ago"
    return "just now"


def table(
    rows: list[dict],
    columns: list[tuple[str, str]],
    width: int | None = None,
    headers: bool = True,
) -> str:
    """Aligned columns, no borders. The last column truncates rather than wraps.

    A wrapped table stops being scannable, which is the only reason to render a
    table instead of `--json`.

    `headers=False` is for a stream: a followed verb renders one row per frame,
    and a header above each of them is noise (Kraft-owea). Widths are still
    measured against the header text, so a streamed row cannot be narrower than
    the table it follows.
    """
    if not rows:
        return "(nothing)"
    width = width or shutil.get_terminal_size((100, 24)).columns
    cells = [[_cell(row.get(key)) for _header, key in columns] for row in rows]
    header_cells = [header for header, _key in columns]
    widths = [
        max(len(header_cells[i]), *(visible_width(row[i]) for row in cells))
        for i in range(len(columns))
    ]
    # the last column gets whatever is left, and is cut to it
    last = max(8, width - sum(widths[:-1]) - 2 * (len(columns) - 1))
    widths[-1] = min(widths[-1], last)

    def line(values: list[str]) -> str:
        parts = [
            _fit(value, widths[i]) if i == len(values) - 1 else _pad(value, widths[i])
            for i, value in enumerate(values)
        ]
        return "  ".join(parts).rstrip()

    body = [line(row) for row in cells]
    return "\n".join([paint(line(header_cells), DIM), *body] if headers else body)


def kv(pairs: list[tuple[str, str]]) -> str:
    """A detail block: labels right-padded to a common width.

    A value spanning several lines keeps the block's shape — every line after
    the first is indented to the value column, so a multi-line description reads
    as one field rather than running back to the margin.
    """
    label_width = max((len(label) for label, _value in pairs), default=0)
    indent = " " * (label_width + 2)
    return "\n".join(
        f"{label.ljust(label_width)}  {value.replace(chr(10), chr(10) + indent)}"
        for label, value in pairs
    )


#: The bidi embeddings, overrides and isolates (U+202A-202E, U+2066-2069):
#: each reorders the text after it. The marks (LRM, RLM, ALM) only nudge
#: their neighbour, and stay.
BIDI_CONTROLS = frozenset("\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")


def is_control(ch: str) -> bool:
    """Whether `ch` is a character a title or a table cell never shows: a C0
    or C1 control or DEL (Unicode's `Cc`), or a bidi embedding, override or
    isolate. Line breaks are `Cc` too: split on them first."""
    return unicodedata.category(ch) == "Cc" or ch in BIDI_CONTROLS


def plain_text(line: str, keep: str = "") -> str:
    """`line` with a tab as a space and every other control dropped, but `keep`."""
    return "".join(c for c in line.replace("\t", " ") if c in keep or not is_control(c))


def _cell(value: object) -> str:
    """None and "" are the same absence to a reader, and both read as "-".

    A cell is one line: a line break in it, such as in a title 1.4 stored
    with one, wrapped its row under the first column. Its first line that
    has any text stands for it, without control characters but ESC, which
    is a painted cell's colour."""
    if value in (None, ""):
        return "-"
    text = str(value)
    lines = [plain_text(line, keep="\x1b") for line in text.splitlines()]
    if text.splitlines() == [text]:
        return lines[0] or "-"
    return next((line for line in lines if line.strip()), "-")


def _pad(value: str, width: int) -> str:
    """`ljust` that counts what the terminal shows."""
    return value + " " * max(0, width - visible_width(value))


def _fit(value: str, width: int) -> str:
    """Truncate to a visible width, dropping the colour of anything it cuts.

    Slicing a painted string can land inside an escape sequence, and a half-
    written escape corrupts the rest of the terminal line — every row after it,
    not just this cell. A correct plain cell beats a coloured broken one.
    """
    if visible_width(value) <= width:
        return value
    return strip_ansi(value)[: width - 1] + "…"


#: Log source -> ANSI colour. stderr is the one a reader is scanning for.
LOG_COLORS = {"stderr": "\033[31m", "system": DIM}


def log_line(entry: dict) -> str:
    """One JSONL log line: time, source, text. Never raises on a partial line."""
    stamp = (entry.get("t") or "")[11:19] or "--:--:--"
    src = str(entry.get("src") or "?")
    # `summary` is what logs.jsonl derives for a stream-json line; `text` is the
    # raw line, which is what a plain (non-JSON) line has and all it needs.
    text = str(entry.get("summary") or entry.get("text") or "")
    return f"{paint(stamp, DIM)} {paint(src.ljust(6), LOG_COLORS.get(src, ''))} {text}"


_EVENT_COLUMNS = [("SEQ", "seq"), ("WHEN", "when"), ("TYPE", "type"), ("DETAIL", "detail")]


def event_line(rows: list[dict], headers: bool = True) -> str:
    """The chain's history as a table. `payload` is JSON text on the wire; only
    its first line is shown, because this view is scanned, not read — `--json`
    is there for the whole thing."""
    shaped = [
        {
            "seq": row.get("seq"),
            "when": relative_time(row.get("created_at")),
            "type": row.get("type"),
            "detail": str(row.get("payload") or "").replace("\n", " ")[:200],
        }
        for row in rows
    ]
    return table(shaped, _EVENT_COLUMNS, headers=headers)


def redraw(text: str, previous_lines: int) -> int:
    """Overwrite the previous frame in place; return this frame's line count.

    Cursor-up rather than an alternate screen, so the last frame stays in the
    scrollback when you Ctrl-C — the reason to watch in a terminal at all.
    """
    if previous_lines:
        sys.stdout.write(f"\033[{previous_lines}A\033[J")
    sys.stdout.write(text + "\n")
    sys.stdout.flush()
    return len(text.splitlines())


_DIFF_LINE_COLORS = (
    ("+++", "\033[1m"),
    ("---", "\033[1m"),
    ("+", "\033[32m"),
    ("-", "\033[31m"),
    ("@@", "\033[36m"),
    ("diff --git", "\033[1m"),
)


#: How a diff trailer's line is drawn: plain, dim, or as a warning.
_TRAILER_PAINT = {"": "", "dim": DIM, "warn": "\033[33m"}


def diff_trailer(payload: dict) -> list[tuple[str, str]]:
    """What must follow every diff view, stat or full: files git cannot see, and
    the warning that the diff you just read was not all of it. Plain text, each
    line with how it is drawn (`""`, `dim`, `warn`): the CLI paints it, the
    console draws it.

    One helper for every renderer so a future view cannot forget either.
    """
    lines: list[tuple[str, str]] = []
    if payload.get("untracked"):
        lines += [("", ""), ("untracked (not in the diff above):", "dim")]
        lines += [(f"  {path}", "") for path in payload["untracked"]]
    if payload.get("truncated"):
        limit = payload.get("diff_max_bytes")
        where = payload.get("worktree_path")
        warning = (
            "WARNING: diff truncated by the server at "
            + (f"{limit} bytes" if limit else "its size limit")
            + " — this is not the whole change. Read the rest in "
            + (where or "the worktree")
            + "."
        )
        lines += [("", ""), (warning, "warn")]
    return lines


def _diff_trailer(payload: dict) -> list[str]:
    return [paint(line, _TRAILER_PAINT[how]) for line, how in diff_trailer(payload)]


def landed_head(payload: dict) -> str:
    """Kraft commits after every task, so by a review gate the change is on the
    branch already: this block, not the working tree, is what is under review."""
    n = len((payload.get("landed") or {}).get("commits") or [])
    return (
        f"the change under review — {n} commit{'' if n == 1 else 's'} on this branch since the base"
    )


UNCOMMITTED_HEAD = "uncommitted — changes in the worktree, not committed yet"
NOTHING_UNCOMMITTED = "(nothing uncommitted)"
NO_CHANGES = "(no changes)"
NO_BASELINE = "no baseline recorded for this work item"


def _colour_diff(diff: str) -> list[str]:
    out = []
    for line in diff.splitlines():
        code = next((c for prefix, c in _DIFF_LINE_COLORS if line.startswith(prefix)), "")
        out.append(paint(line, code))
    return out


def diff_stat(payload: dict) -> str:
    """ "How big is this" — the question asked before deciding to read it."""
    if payload.get("base_ref") is None:
        return NO_BASELINE

    def block(files: list[dict], empty: str = NO_CHANGES) -> str:
        rows = [
            {
                "path": f["path"],
                "ins": paint(f"+{f['insertions']}", "\033[32m"),
                "del": paint(f"-{f['deletions']}", "\033[31m"),
            }
            for f in files
        ]
        body = table(rows, [("PATH", "path"), ("", "ins"), ("", "del")]) if rows else empty
        ins = sum(f["insertions"] for f in files)
        dels = sum(f["deletions"] for f in files)
        return f"{body}\n{len(files)} files, +{ins} -{dels}"

    out: list[str] = []
    landed_files = (payload.get("landed") or {}).get("files") or []
    if landed_files:
        # The committed block leads: it holds the change a reviewer reads. The
        # working tree is whatever an agent has not committed yet, usually none.
        out += [
            paint(landed_head(payload), DIM),
            block(landed_files),
            "",
            paint(UNCOMMITTED_HEAD, DIM),
        ]
    out.append(block(payload.get("files", []), NOTHING_UNCOMMITTED if landed_files else NO_CHANGES))
    return "\n".join([*out, *_diff_trailer(payload)])


def diff_body(payload: dict) -> str:
    """The unified diff, coloured the way `git diff` colours it."""
    if payload.get("base_ref") is None:
        return NO_BASELINE
    out: list[str] = []
    landed = (payload.get("landed") or {}).get("diff") or ""
    if landed:
        out.append(paint(landed_head(payload), DIM))
        out += _colour_diff(landed)
        out += ["", paint(UNCOMMITTED_HEAD, DIM)]
    body = _colour_diff(payload.get("diff", ""))
    out += body or [NOTHING_UNCOMMITTED if landed else NO_CHANGES]
    return "\n".join([*out, *_diff_trailer(payload)])


#: A line as the diff marks it: `-4` on the old side, `+5` on the new.
_SIDE_MARK = {"old": "-", "new": "+"}


def thread_where(t: dict) -> str:
    """Where a review thread sits, as the review page names it: `path:+5`,
    `path:+5 to +7`, `path:-2 to -3`, or `path:-2 to +2` for a range across
    sides (old line 2 through new line 2). Every line carries its side, so a
    comment on removed line 8 never reads like one on added line 8 (R10a-08).
    A file alone, or the whole change, has no lines."""
    if not t.get("file_path"):
        return "(whole change)"
    if t.get("start_line") is None:
        return t["file_path"]
    side = t.get("side") or "new"
    start_side = t.get("start_side") or side
    start = f"{_SIDE_MARK[start_side]}{t['start_line']}"
    end = f"{_SIDE_MARK[side]}{t['end_line']}"
    return f"{t['file_path']}:{start}" + ("" if start == end else f" to {end}")


def threads(items: list) -> str:
    """One block per thread: id, where, label/state/draft, then each comment."""
    if not items:
        return "no review threads"
    out = []
    for t in items:
        where = thread_where(t)
        tags = " ".join(filter(None, [t["label"], t["state"], "draft" if t["draft"] else None]))
        out.append(f"{t['id']}  {where}  [{tags}]")
        for c in t["comments"]:
            mark = " (draft)" if c["draft"] else ""
            out.append(f"  {c['author']}{mark}: {c['body']}")
    return "\n".join(out)


def _forge_text(text: str) -> str:
    """What a forge read prints: every line without the controls a terminal
    would obey (a CI log or an MR title can carry an OSC clipboard write)."""
    return "\n".join(plain_text(line) for line in text.split("\n"))


def forge_mr(mr: dict) -> str:
    labels = ",".join(mr["labels"])
    parts = [f"{mr_ref_text(mr)} {mr['title']} [{mr['state']}]", labels, mr["url"]]
    return _forge_text(" ".join(filter(None, parts)))


def forge_rows(rows: list) -> str:
    """Pipelines and jobs: one line each, `id kind status ref url`, `-` for what a row lacks."""
    if not rows:
        return "none"
    cols = ("id", "kind", "name", "status", "ref", "url")
    return _forge_text("\n".join(" ".join(str(r[c]) or "-" for c in cols if c in r) for r in rows))


def forge_log(payload: dict) -> str:
    note = "[earlier lines cut]\n" if payload["truncated"] else ""
    return note + _forge_text(payload["log"])


def forge_merged(items: list) -> str:
    if not items:
        return "no merged merge requests"
    return _forge_text(
        "\n".join(
            " ".join(
                filter(None, [f"{mr_ref_text(m)} {m['title']}", ",".join(m["labels"]), m["url"]])
            )
            for m in items
        )
    )


def forge_labels(items: list) -> str:
    text = "\n".join(f"{x['name']}  {x['description']}".rstrip() for x in items)
    return _forge_text(text) or "no labels"


def _compare_head(payload: dict) -> str:
    head = f"{payload['from']['target']} -> {payload['to']['target']}"
    if payload.get("rebased"):
        head += "  (rebased: includes the target branch's changes)"
    return head


def compare_stat(payload: dict) -> str:
    """ "How big is this" for a compare, alongside `diff_stat`'s answer for a
    plain diff — `touched_by` is the one thing a compare's stat has that a
    diff's does not."""
    rows = [
        f"{f['path']} | +{f['insertions']} -{f['deletions']}  ({', '.join(f['touched_by']) or '-'})"
        for f in payload["files"]
    ]
    if not rows:
        return _compare_head(payload) + "\nno changes"
    return "\n".join([_compare_head(payload), *rows])


def compare_body(payload: dict) -> str:
    """The unified diff between two review targets, coloured like `diff_body`."""
    out = [_compare_head(payload), *_colour_diff(payload.get("diff", ""))]
    if not payload.get("diff"):
        out.append(NO_CHANGES)
    out += _diff_trailer(payload)
    return "\n".join(out)


def artifact_truncated(payload: dict) -> str | None:
    """The warning a cut document carries wherever it is read, plain: the CLI
    paints it, the console draws it. None for a whole one."""
    if not payload.get("truncated"):
        return None
    limit = payload.get("artifact_max_bytes")
    return (
        "WARNING: this document was truncated by the server at "
        + (f"{limit} bytes" if limit else "its size limit")
        + " — this is not the whole file. Read the rest at "
        + (payload.get("path") or "its path in the worktree")
        + "."
    )


def artifact_body(payload: dict) -> str:
    """A gate's spec/plan document, with the same truncation notice the diff
    renderer gives — `kraft view artifact` is the one surface where a reviewer
    could otherwise approve a document whose tail was silently cut, since
    `_cmd_artifact` used to page `content` straight through with no read of
    `truncated` at all."""
    out = payload.get("content", "")
    if warning := artifact_truncated(payload):
        out += "\n\n" + paint(warning, "\033[33m")
    if payload.get("digest"):
        # A chain revision's approval is bound to this render (Kraft-ec66w).
        out += (
            "\n\nTo approve this revision: kraft item approve --digest "
            f"{payload['digest']} {payload.get('work_item_id', '')}".rstrip()
        )
    if payload.get("head"):
        # The final review's approval is bound to the head shown (`kraft.reviewed_head`).
        out += (
            f"\n\nTo approve this review: kraft item approve --head {payload['head']} "
            f"{payload.get('work_item_id', '')}"
        ).rstrip()
    return out


def page(text: str, *, force_plain: bool = False) -> None:
    """Through `$PAGER` on a terminal; straight to stdout otherwise.

    `less -R` is the fallback because it passes the colour codes through; a
    pager that does not would show escape garbage.
    """
    if force_plain or not use_color():
        print(text)
        return
    pager = os.environ.get("PAGER") or ("less -R" if shutil.which("less") else "")
    if not pager:
        print(text)
        return
    try:
        subprocess.run(pager, input=text.encode(), shell=True, check=False)
    except OSError:
        print(text)


def token_problems(payload: dict) -> list[str]:
    """`/health`'s API-account tokens that degrade it, as `NAME: state` or `NAME: expires on D`."""
    from datetime import date

    from kraft.adapters.forge import probe

    rows = payload.get("forge_tokens") or {}
    bad = probe.health_rows(
        {
            n: probe.Probe(n, "", r["state"], "", expires_on=r["expires_on"])
            for n, r in rows.items()
        },
        date.today(),
    )[1]
    return [
        f"{n}: expires on {rows[n]['expires_on']}"
        if rows[n]["state"] == "ok"
        else f"{n}: {rows[n]['state']}"
        for n in bad
    ]


def health_block(payload: dict) -> str:
    """`/health`, readable. Every degraded reason is spelled out: a status that
    says "degraded" and nothing else sends you to the browser anyway."""
    status = payload.get("status", "?")
    colour = "\033[32m" if status == "ok" else "\033[33m"
    index = payload.get("index", {})
    embeddings = index.get("embeddings", {})
    pairs = [
        ("status", paint(status, colour)),
        ("version", str(payload.get("version") or "-")),
    ]
    installed = payload.get("installed")
    if installed and payload.get("version") and installed != payload["version"]:
        # Not degraded: the old server still serves. A restart finishes the update.
        pairs.append(
            ("installed", f"{installed}: restart pending, run kraft admin restart to finish it")
        )
    pairs += [
        ("bind", str(payload.get("bind", "-"))),
        ("documents", str(index.get("documents", 0))),
        ("repos scanned", str(index.get("repos_scanned", 0))),
        ("last scan", relative_time(index.get("last_scan_at"))),
        (
            "embeddings",
            f"failing ({embeddings['reason']})"
            if embeddings.get("available") and embeddings.get("reason")
            else "available"
            if embeddings.get("available")
            else f"unavailable ({embeddings.get('reason') or 'no reason given'})",
        ),
    ]
    for name, reason in (payload.get("invalid_templates") or {}).items():
        pairs.append(("invalid template", f"{name}: {reason}"))
    if payload.get("invalid_policy"):
        pairs.append(("invalid policy", str(payload["invalid_policy"])))
    if payload.get("invalid_intake"):
        pairs.append(("invalid intake", str(payload["invalid_intake"])))
    if payload.get("invalid_forges"):
        pairs.append(("invalid forges", str(payload["invalid_forges"])))
    pairs.extend(("forge token", line) for line in token_problems(payload))
    stored = payload.get("storage")
    if stored:
        pairs.append(
            (
                "storage",
                f"{human_size(stored['used_bytes'])} of "
                f"{human_size(stored['limit_bytes'])} ({stored['state'].replace('_', ' ')}); "
                "kraft view storage",
            )
        )
    for error in index.get("errors") or []:
        pairs.append(("index error", str(error)))
    reattach = payload.get("reattach_summary") or {}
    if reattach.get("scanned"):
        pairs.append(
            (
                "reattached",
                f"{len(reattach.get('adopted', []))} adopted, "
                f"{len(reattach.get('resumed_work_items', []))} resumed "
                f"of {reattach['scanned']} scanned",
            )
        )
    if reattach.get("unknown"):
        pairs.append(("orphaned sessions", ", ".join(reattach["unknown"])))
    return kv(pairs)


def doctor_block(rows: list[dict]) -> str:
    """One line per check: verdict, name, detail. Scannable by the column of
    verdicts alone — a doctor whose output has to be read word by word is the
    failure mode spec E §4 names."""
    width = max((len(row["name"]) for row in rows), default=0)
    out = []
    for row in rows:
        if row.get("skipped"):
            mark = paint("skip", DIM)
        elif row.get("warn"):
            mark = paint("warn", "\033[33m")
        else:
            mark = paint("ok  ", "\033[32m") if row["ok"] else paint("FAIL", "\033[31m")
        out.append(f"{mark}  {row['name'].ljust(width)}  {row['detail']}".rstrip())
    failed = sum(1 for row in rows if not row["ok"])
    warned = sum(1 for row in rows if row.get("warn"))
    out.append("")
    if failed:
        out.append(f"{failed} of {len(rows)} checks failed")
    elif warned:
        out.append(f"all {len(rows)} checks passed, {warned} warned")
    else:
        out.append(f"all {len(rows)} checks passed")
    return "\n".join(out)


def storage_block(payload: dict) -> str:
    """`GET /storage`, readable: the figure against quota and limit, the totals
    per category, then one line per worktree (largest first) and per orphan."""
    used, limit = human_size(payload["used_bytes"]), payload["limit_bytes"]
    pairs = [
        (
            "worktrees",
            f"{used} of {human_size(limit)} ({payload['state'].replace('_', ' ')})"
            if limit is not None
            else f"{used} (no limit set)",
        )
    ]
    if payload["quota_bytes"] is not None:
        pairs.append(("quota", human_size(payload["quota_bytes"])))
    pairs += [
        ("reclaimable", human_size(payload["reclaimable_bytes"])),
        ("measured", relative_time(payload["measured_at"])),
    ]
    categories = [
        {"name": name, "size": human_size(size)} for name, size in payload["categories"].items()
    ]
    rows = [
        {
            "id": item["id"],
            "status": "archived" if item["archived"] else item["status"],
            "size": human_size(item["bytes"]),
            # Kept by archiving, removed by abandoning: apart from `size`.
            "documents": human_size(docs) if (docs := item.get("documents_bytes")) else "",
            # What its tasks left for later tasks: archiving frees it, so apart from `documents`.
            "outputs": human_size(out) if (out := item.get("outputs_bytes")) else "",
            "age": relative_time(item["updated_at"]),
            "reclaimable": "yes" if item["reclaimable"] else "",
            "title": item["title"],
        }
        for item in payload["items"]
    ] + [
        {
            "id": orphan["name"],
            "status": "orphan",
            "size": human_size(orphan["bytes"]),
            "documents": "",
            "outputs": "",
            "age": "",
            "reclaimable": "",
            "title": "no work item",
        }
        for orphan in payload["orphans"]
    ]
    return "\n\n".join(
        [
            kv(pairs),
            table(categories, [("CATEGORY", "name"), ("SIZE", "size")]),
            table(
                rows,
                [
                    ("ID", "id"),
                    ("STATUS", "status"),
                    ("SIZE", "size"),
                    ("DOCUMENTS", "documents"),
                    ("OUTPUTS", "outputs"),
                    ("AGE", "age"),
                    ("RECLAIMABLE", "reclaimable"),
                    ("TITLE", "title"),
                ],
            ),
        ]
    )


def storage_preview(payload: dict) -> str:
    """`POST /storage/preview`, readable: per item what archiving loses and
    keeps, then the total freed and where usage would land."""
    rows = [
        {
            "id": item["id"],
            "size": human_size(item["bytes"]),
            "lost": item["uncommitted_files"],
            "branch": ("stays" if item["branch_kept"] else "goes") if item["archivable"] else None,
            "title": f"{item['title'] or '-'} (not archived: {item['refusal']})"
            if item["refusal"]
            else item["title"],
        }
        for item in payload["items"]
    ]
    state = payload["state_after"]
    return "\n".join(
        [
            table(
                rows,
                [
                    ("ID", "id"),
                    ("SIZE", "size"),
                    ("UNCOMMITTED", "lost"),
                    ("BRANCH", "branch"),
                    ("TITLE", "title"),
                ],
            ),
            f"archiving frees {human_size(payload['freed_bytes'])}; worktrees would use "
            f"{human_size(payload['used_after_bytes'])}"
            + (f" ({state.replace('_', ' ')})" if state else ""),
        ]
    )


def archive_results(payload: dict) -> str:
    """`POST /work-items/bulk`, one line per id."""
    return "\n".join(
        f"archived {r['id']}" if r["ok"] else f"not archived {r['id']}: {r['error']}"
        for r in payload["results"]
    )
