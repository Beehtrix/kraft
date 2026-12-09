"""Which of Kraft's tools an ACP tool call is (spec §6.2). Pure: no I/O, no Kraft imports."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

#: ACP's closed `ToolKind` enum: a `tool_names` key in this set is a kind, any other is a
#: tool `name`.
KINDS = (
    "read",
    "edit",
    "delete",
    "move",
    "search",
    "execute",
    "think",
    "fetch",
    "switch_mode",
    "other",
)


@dataclass(frozen=True)
class Tool:
    key: str  # what the call was keyed on: its name, else its kind ("" if neither)
    names: tuple[str, ...]  # Kraft's bare tool names it is; () when Kraft cannot tell


def merge(known: dict, call: Mapping, keys: Sequence[str]) -> None:
    """Fold what one message says of a tool call into `known`. `_meta` merges key by key, at
    every depth: goose names a call in `_meta.goose.toolCall` on its `tool_call`, then sends
    `_meta.toolNotification` or `_meta.goose.subagentSessionId` on an update, which must not
    lose the name."""
    for key in keys:
        if call.get(key):
            new = call[key]
            known[key] = _deep(known.get(key), new) if key == "_meta" else new


def _deep(old: object, new: object) -> object:
    if isinstance(old, Mapping) and isinstance(new, Mapping):
        return {**old, **{k: _deep(old.get(k), v) for k, v in new.items()}}
    return new


def source_name(call: Mapping, name_from: Mapping[str, str] | None) -> str | None:
    """The name an entry's `tool_name` source finds in a call with no `name`, else None.

    `{"meta": "a.b"}` walks `call["_meta"]` by the dotted path; `{"title_before": sep}` takes
    the title before the first `sep`, or the whole title when it has none. Only a non-empty
    string counts.
    """
    if not name_from:
        return None
    found: object = None
    if (path := name_from.get("meta")) is not None:
        found = call.get("_meta")
        for part in path.split("."):
            found = found.get(part) if isinstance(found, Mapping) else None
    elif (sep := name_from.get("title_before")) is not None:
        title = call.get("title")
        if isinstance(title, str):  # with no `sep`, the whole title (goose's bare `tree`)
            found = title.partition(sep)[0]
    return (found.strip() or None) if isinstance(found, str) else None


def resolve(
    call: Mapping,
    tool_names: Mapping[str, Sequence[str]],
    name_from: Mapping[str, str] | None = None,
) -> Tool:
    name, kind = call.get("name"), call.get("kind")
    sourced = not (isinstance(name, str) and name)
    if sourced:
        name = source_name(call, name_from)
    if isinstance(name, str) and name:
        by_kind = tool_names.get(kind) if isinstance(kind, str) and kind != "other" else None
        if name in tool_names:
            # A name read from the title or `_meta` is the agent's text, not the protocol's: it
            # may add names to the kind's, never take them away, so a limit on the kind holds.
            extra = by_kind or () if sourced else ()
            return Tool(name, tuple(dict.fromkeys((*tool_names[name], *extra))))
        # A name the entry does not map (a tool renamed in a newer agent, an MCP tool) is still
        # its kind: its kind's names come along, so a limit on them holds. A sourced one is not
        # itself a Kraft tool name: the agent's text counts only through `tool_names`.
        own = () if sourced else (name,)
        return Tool(name, tuple(dict.fromkeys((*own, *(by_kind or ())))))
    if isinstance(kind, str) and kind != "other" and kind in tool_names:
        return Tool(kind, tuple(tool_names[kind]))
    return Tool(kind if isinstance(kind, str) else "", ())
