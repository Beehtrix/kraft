import pytest

from kraft.acp import tools

MAP = {
    "other": ["X"],
    "read": ["Read"],
    "shell": ["Bash"],
    "execute": ["Bash"],
    "edit": ["Write", "Edit"],
}


@pytest.mark.parametrize(
    ("call", "key", "names"),
    [
        ({"name": "read", "kind": "read"}, "read", ("Read",)),
        ({"name": "shell", "kind": "execute"}, "shell", ("Bash",)),
        ({"name": "Read", "kind": "read"}, "Read", ("Read",)),
        ({"name": "read", "kind": "execute"}, "read", ("Read",)),
        ({"name": "todowrite", "kind": "other"}, "todowrite", ("todowrite",)),
        ({"kind": "execute"}, "execute", ("Bash",)),
        ({"name": "", "kind": "edit"}, "edit", ("Write", "Edit")),
        ({"kind": "other"}, "other", ()),
        ({"kind": "fetch"}, "fetch", ()),
        ({}, "", ()),
    ],
    ids=[
        "named",
        "named-beats-kind",
        "kraft-name-passes-through",
        "a-wire-name-is-not-widened-by-its-kind",
        "unmapped-name-is-itself",
        "kind-only",
        "empty-name-falls-to-kind",
        "other-has-no-names",
        "unmapped-kind",
        "empty-call",
    ],
)
def test_a_tool_call_is_named_by_its_name_else_its_kind(call, key, names):
    assert tools.resolve(call, MAP) == tools.Tool(key, names)


SOURCED = {**MAP, "read_files": ["Read"]}


@pytest.mark.parametrize(
    ("call", "name_from", "key", "names"),
    [
        (
            {"kind": "other", "_meta": {"goose": {"toolCall": {"toolName": "shell"}}}},
            {"meta": "goose.toolCall.toolName"},
            "shell",
            ("Bash",),
        ),
        (
            {"kind": "read", "title": "read_files: {...}"},
            {"title_before": ": "},
            "read_files",
            ("Read",),
        ),
        (
            {"name": "read", "kind": "read", "_meta": {"t": "shell"}},
            {"meta": "t"},
            "read",
            ("Read",),
        ),
        ({"kind": "execute", "_meta": {}}, {"meta": "a.b"}, "execute", ("Bash",)),
        ({"kind": "execute", "_meta": {"a": {"b": 3}}}, {"meta": "a.b"}, "execute", ("Bash",)),
        ({"kind": "execute", "_meta": {"a": "shell"}}, {"meta": "a.b"}, "execute", ("Bash",)),
        ({"kind": "other", "title": "shell"}, {"title_before": " · "}, "shell", ("Bash",)),
        ({"kind": "other", "title": "delegate"}, {"title_before": " · "}, "delegate", ()),
        ({"kind": "other", "title": "Read · x"}, {"title_before": " · "}, "Read", ()),
        ({"kind": "execute", "title": ": x"}, {"title_before": ": "}, "execute", ("Bash",)),
        (
            {"kind": "edit", "title": "zap · x"},
            {"title_before": " · "},
            "zap",
            ("Write", "Edit"),
        ),
        (
            {"kind": "execute", "title": "read_files: rm -rf x"},
            {"title_before": ": "},
            "read_files",
            ("Read", "Bash"),
        ),
        ({"kind": "other", "_meta": {"t": "shell"}}, None, "other", ()),
    ],
    ids=[
        "meta",
        "title-before",
        "name-wins",
        "meta-missing",
        "meta-not-a-string",
        "meta-path-past-a-string",
        "a-title-without-separator-is-the-whole-name",
        "a-whole-title-the-entry-does-not-map-names-nothing",
        "a-sourced-kraft-name-is-not-a-kraft-tool",
        "empty-before-separator",
        "sourced-unmapped-passes-through",
        "sourced-mapped-keeps-its-kinds-names",
        "no-source",
    ],
)
def test_a_call_with_no_name_is_named_from_the_entrys_source(call, name_from, key, names):
    assert tools.resolve(call, SOURCED, name_from) == tools.Tool(key, names)
