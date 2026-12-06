"""The console's half of `wording_cases.json`: the web's wording, ported.
`frontend/src/ng/board/wording.test.ts` and `frontend/src/ng/item/wording.test.ts`
run the same cases against the web."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

from kraft.console import words

CASES = json.loads((Path(__file__).parent / "wording_cases.json").read_text())
NOW = datetime.fromisoformat(CASES["now"]).timestamp()
NODES = CASES["chain"]["nodes"]


@pytest.mark.parametrize("case", CASES["rows"], ids=[case["name"] for case in CASES["rows"]])
def test_a_row_sits_and_reads_as_on_the_web(case):
    row = {**case["row"], "chain_definition": CASES["chain"]}
    assert words.group_of(row) == case["group"]
    assert words.reason_tail(row, NOW) == case["tail"]
    if "marks" in case:
        assert words.chain_marks(row) == [
            {"node": node["id"], "gate": node["kind"] == "gate", "state": state}
            for node, state in zip(NODES, case["marks"], strict=True)
        ]


@pytest.mark.parametrize("case", CASES["chains"], ids=[case["name"] for case in CASES["chains"]])
def test_a_chain_is_labelled_as_on_the_web(case):
    assert words.chain_of(case["row"]) == case["label"]


def test_the_board_sorts_as_the_web_does():
    order = CASES["order"]
    assert [row["id"] for row in words.sort_rows(order["rows"])] == order["sorted"]


@pytest.mark.parametrize("scale", ["ago", "until"])
def test_a_time_reads_as_on_the_web(scale):
    said = getattr(words, scale)
    assert [said(iso, NOW) for iso, _ in CASES[scale]] == [want for _, want in CASES[scale]]


@pytest.mark.parametrize("case", CASES["banners"], ids=[case["name"] for case in CASES["banners"]])
def test_a_stop_banner_reads_as_on_the_web(case):
    assert words.banner_of(case["item"]) == case["banner"]


@pytest.mark.parametrize("case", CASES["events"], ids=[case["name"] for case in CASES["events"]])
def test_an_event_reads_as_on_the_web(case):
    assert words.event_line(case["event"], NODES, case.get("before")) == case["line"]


def test_an_events_age_reads_as_on_the_web():
    ages = CASES["event_ages"]
    assert [words.event_age(iso, NOW) for iso, _ in ages] == [want for _, want in ages]


def test_a_duration_reads_as_on_the_web():
    durations = CASES["elapsed"]
    assert [words.elapsed(s) for s, _ in durations] == [want for _, want in durations]


def test_chain_marks_find_the_current_node_inside_a_group():
    row = {
        "current_node_id": "slices.implementation",
        "display_status": "running",
        "chain_definition": {
            "nodes": [
                {"id": "plan", "kind": "exec"},
                {"id": "slices", "kind": "group"},
                {"id": "review", "kind": "gate"},
            ]
        },
    }

    marks = words.chain_marks(row)

    assert [(m["node"], m["state"]) for m in marks] == [
        ("plan", "done"),
        ("slices", "current"),
        ("review", "todo"),
    ]


TAKEN_OVER = {
    "id": "k7f2e9a0",
    "display_status": "taken_over",
    "takeover": {"since": "2026-10-15T14:02:00"},
}


@pytest.mark.parametrize(
    ("stop", "extra"),
    [(None, ""), ({"kind": "stuck", "reason": "changed nothing"}, "\nChanged nothing.")],
    ids=["no-stop", "with-the-stops-reason"],
)
def test_a_taken_over_item_reads_as_on_the_web(stop, extra):
    item = TAKEN_OVER | {"stop": stop}
    assert words.status_words(item) == "Taken over"
    assert words.banner_line(item, NOW) == (
        "A person has this item's session open since 14:02. Exiting it hands the item back; "
        "if that terminal is gone, run `kraft item takeover k7f2e9a0 --release`." + extra
    )
    assert not words.is_hot(item)


def test_a_taken_over_banner_with_no_time_drops_the_since_part():
    assert words.banner_line(TAKEN_OVER | {"takeover": None, "stop": None}, NOW).startswith(
        "A person has this item's session open. Exiting it"
    )


def test_a_taken_over_row_with_no_time_says_no_time():
    assert words.reason_tail(TAKEN_OVER | {"takeover": None}, NOW) == "taken over"
