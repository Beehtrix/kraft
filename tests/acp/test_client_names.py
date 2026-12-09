"""Kraft's client names a call from the entry's `tool_name` source when the call has no `name`
(`kraft.acp.client`, with the fake agent and a fake gate). Goose names a call only in the
`_meta` of the `tool_call` that announces it; the ask that follows carries none."""

import pytest
from support.acp import fake_gate, recorded, run_inprocess

GOOSE_SHELL = {"id": "c1", "kind": "other", "meta": {"goose": {"toolCall": {"toolName": "shell"}}}}
GOOSE_NAME = {"meta": "goose.toolCall.toolName"}


@pytest.mark.parametrize(
    ("source", "answer", "gate_saw"),
    [(GOOSE_NAME, "no", ["Bash"]), (None, "once", [])],
    ids=["named-from-meta", "no-source-is-unnamed"],
)
def test_an_ask_is_named_from_the_meta_its_tool_call_carried(
    tmp_path, monkeypatch, source, answer, gate_saw
):
    seen = []
    run_inprocess(
        tmp_path,
        monkeypatch,
        "ask_all",
        ask=fake_gate({"Bash": "deny"}, seen),
        calls=[GOOSE_SHELL],
        policy=True,
        tool_names={"shell": ["Bash"]},
        tool_name=source,
    )
    answers = [m for m in recorded(tmp_path) if m.get("id") == "ask-c1" and "result" in m]
    assert answers[0]["result"]["outcome"]["optionId"] == answer  # the fake agent's option ids
    assert [tool for tool, _ in seen] == gate_saw


@pytest.mark.parametrize(
    ("call", "source", "violated"),
    [
        ({**GOOSE_SHELL, "ask": False}, GOOSE_NAME, True),
        (
            {**GOOSE_SHELL, "ask": False, "late_meta": {"toolNotification": {"type": "x"}}},
            GOOSE_NAME,
            True,
        ),
        (
            {**GOOSE_SHELL, "ask": False, "late_meta": {"goose": {"subagentSessionId": "s"}}},
            GOOSE_NAME,
            True,
        ),
        ({**GOOSE_SHELL, "ask": False}, None, False),
    ],
    ids=[
        "unasked-and-named-from-its-meta",
        "a-later-meta-keeps-the-name",
        "a-later-goose-meta-keeps-the-name",
        "no-source-is-unnamed",
    ],
)
def test_the_backstop_names_an_unasked_call_from_its_meta(
    tmp_path, monkeypatch, call, source, violated
):
    code, recs = run_inprocess(
        tmp_path,
        monkeypatch,
        ask=fake_gate({"Bash": "deny"}),
        calls=[call],
        policy=True,
        tool_names={"shell": ["Bash"]},
        tool_name=source,
    )
    assert any(r.get("event") == "policy_violation" for r in recs) is violated
    assert code == (77 if violated else 0)


TITLED = {"shell": ["Bash"], "write": ["Write"], "read": ["Read"]}
BY_TITLE = {"title_before": " · "}


def test_a_call_renamed_while_its_ask_waits_is_held_to_what_ran(tmp_path, monkeypatch):
    """The answer covers the names the gate decided on, not what the call is renamed to later."""
    call = {"id": "c1", "kind": "other", "title": "write · f", "retitle": "shell · rm -rf x"}
    code, recs = run_inprocess(
        tmp_path,
        monkeypatch,
        "ask_all",
        ask=fake_gate({"Bash": "deny"}, delay=0.3),
        calls=[call],
        policy=True,
        tool_names=TITLED,
        tool_name=BY_TITLE,
    )
    assert any(r.get("event") == "policy_violation" for r in recs)
    assert code == 77


def test_an_allowed_call_named_from_its_title_settles_on_one_decision(tmp_path, monkeypatch):
    seen = []
    code, recs = run_inprocess(
        tmp_path,
        monkeypatch,
        "ask_all",
        ask=fake_gate({}, seen),
        calls=[{"id": "c1", "kind": "other", "title": "write · f"}],
        policy=True,
        tool_names=TITLED,
        tool_name=BY_TITLE,
    )
    assert [tool for tool, _ in seen] == ["Write"]
    assert not [r for r in recs if r.get("event") in ("unasked_call", "policy_violation")]
    assert code == 0


def test_a_call_the_agent_settles_itself_is_known_by_its_title(tmp_path, monkeypatch):
    code, recs = run_inprocess(
        tmp_path,
        monkeypatch,
        ask=fake_gate({"Read": "deny"}),
        calls=[{"id": "c1", "kind": "other", "title": "read · notes.txt", "ask": False}],
        policy=True,
        tool_names=TITLED,
        tool_name=BY_TITLE,
        settles_itself=["Read"],
    )
    assert not any(r.get("event") == "policy_violation" for r in recs)
    assert code == 0
