"""Kraft-1qlgc: item-wide `agent_overrides` held to the same harness check a
per-node override already gets (`overrides.harness_refusal`; see
tests/test_item_overrides.py's `_node_override_the_node_harness_refuses_...`
test). A bad value here used to surface only when a task launched, possibly
hours into the item."""

from __future__ import annotations

import pytest
from support.harness import write_harness_profiles


def _paused_item(client, repo) -> str:
    return client.post(
        "/api/work-items",
        json={"title": "t", "repo": str(repo), "chain_template": "default", "autostart": False},
    ).json()["id"]


@pytest.mark.parametrize(
    ("fields", "refused"),
    [
        ({"effort": "max"}, "'effort'"),
        ({"model": "opus"}, "'model'"),
        ({"escalate_model": "opus"}, "'escalate_model'"),
        ({"model": "gpt-5", "escalate_model": "gpt-5-pro", "effort": "high"}, None),
    ],
    ids=["effort", "model", "escalate_model", "accepted"],
)
def test_an_item_wide_agent_override_the_chain_harness_refuses_is_refused(
    client, repo, templates_dir, fields, refused
):
    """The same `claude`-on-`codex` mismatch
    `test_a_node_override_the_node_harness_refuses_is_refused_at_both_doors`
    uses, applied item-wide instead of to one node: `codex`'s `values:`
    refuse `max` and a non-OpenAI model. `set_agent_overrides` (CLI
    `set-overrides`, MCP `set_agent_overrides`) both funnel through this PATCH
    route, so pinning it here pins both callers."""
    wid = _paused_item(client, repo)
    write_harness_profiles(templates_dir, {"claude": {"provider": "codex"}})

    r = client.patch(f"/api/work-items/{wid}", json={"agent_overrides": fields})
    if refused is None:
        assert r.status_code == 200, r.text
    else:
        assert r.status_code == 422, r.text
        assert refused in r.json()["detail"] and "codex" in r.json()["detail"]


def test_the_detail_reports_the_item_wide_override_as_an_object_and_a_patch_replaces_it(
    client, repo
):
    """The column is JSON text; the detail decodes it, as it does
    `policy_override`. A PATCH replaces the whole override, as in 1.4: a
    field it leaves out is gone, and one sent as `null` is not stored."""
    wid = _paused_item(client, repo)
    assert client.get(f"/api/work-items/{wid}").json()["agent_overrides"] is None

    client.patch(f"/api/work-items/{wid}", json={"agent_overrides": {"model": "opus"}})
    client.patch(f"/api/work-items/{wid}", json={"agent_overrides": {"effort": "low"}})
    assert client.get(f"/api/work-items/{wid}").json()["agent_overrides"] == {"effort": "low"}

    r = client.patch(
        f"/api/work-items/{wid}", json={"agent_overrides": {"model": "opus", "effort": None}}
    )
    assert r.status_code == 200, r.text
    assert client.get(f"/api/work-items/{wid}").json()["agent_overrides"] == {"model": "opus"}


def test_a_model_that_is_no_model_id_is_refused(client, repo):
    wid = _paused_item(client, repo)
    r = client.patch(
        f"/api/work-items/{wid}", json={"agent_overrides": {"model": "not a model; rm -rf"}}
    )
    assert r.status_code == 422 and "is not a model id" in r.json()["detail"]
    r = client.patch(f"/api/work-items/{wid}", json={"node_overrides": {"plan": {"model": "a b"}}})
    assert r.status_code == 422 and "is not a model id" in r.json()["detail"]


def test_a_null_node_field_drops_only_that_field(client, repo):
    wid = _paused_item(client, repo)
    client.patch(
        f"/api/work-items/{wid}",
        json={"node_overrides": {"plan": {"model": "opus", "effort": "high"}}},
    )
    r = client.patch(f"/api/work-items/{wid}", json={"node_overrides": {"plan": {"model": None}}})
    assert r.status_code == 200, r.text
    assert client.get(f"/api/work-items/{wid}").json()["node_overrides"] == {
        "plan": {"effort": "high"}
    }


def test_the_patch_echoes_the_overrides_as_stored_after_the_merge(client, repo):
    """A node field the request left out is still stored, so the echo says
    so; the item-wide override is replaced, so its echo is what was sent."""
    wid = _paused_item(client, repo)
    client.patch(
        f"/api/work-items/{wid}",
        json={"agent_overrides": {"model": "opus"}, "node_overrides": {"plan": {"model": "opus"}}},
    )
    r = client.patch(
        f"/api/work-items/{wid}",
        json={"agent_overrides": {"effort": "low"}, "node_overrides": {"plan": {"effort": "high"}}},
    )
    assert r.json()["agent_overrides"] == {"effort": "low"}
    assert r.json()["node_overrides"] == {"plan": {"model": "opus", "effort": "high"}}
    # Cleared, the override echoes `{}`, as 1.4's did: never `null`.
    cleared = client.patch(f"/api/work-items/{wid}", json={"agent_overrides": {}})
    assert cleared.json()["agent_overrides"] == {}


def test_a_node_override_echoes_only_the_nodes_it_named(client, repo):
    """`kraft item set-node-override --node implementation --clear --json`
    echoed 1.4's `{"implementation": {}}`; it must not become `{}`, or carry
    another node's entry."""
    wid = _paused_item(client, repo)
    client.patch(f"/api/work-items/{wid}", json={"node_overrides": {"plan": {"model": "opus"}}})
    r = client.patch(
        f"/api/work-items/{wid}", json={"node_overrides": {"implementation": {"effort": "low"}}}
    )
    assert r.json()["node_overrides"] == {"implementation": {"effort": "low"}}
    cleared = client.patch(
        f"/api/work-items/{wid}", json={"node_overrides": {"implementation": {}}}
    )
    assert cleared.json()["node_overrides"] == {"implementation": {}}


_ESC = {"escalation_harness": "oc"}


@pytest.mark.parametrize(
    ("chain", "filed_policy", "patch", "refused"),
    [
        ("on-oc", None, {"policy": _ESC}, False),
        ("plain", None, {"policy": _ESC}, True),
        ("plain", _ESC, None, True),
        ("plain", None, {"policy": {"paths": {"n": _ESC}}}, True),
        ("plain", {"paths": {"n": _ESC}}, None, True),
        ("on-oc", _ESC, {"chain_template": "plain"}, True),
        ("plain", {"budget_usd": 5}, {"chain_template": "on-oc"}, False),
        ("plain", {"budget_usd": 5}, {"attachments": {"spec": "SPEC"}}, False),
    ],
    ids=[
        "pinned-by-its-chain",
        "set-policy-unpinned",
        "intake-unpinned",
        "set-policy-path-unpinned",
        "intake-path-unpinned",
        "chain-switch-to-a-chain-that-does-not-pin-it",
        "chain-switch-keeps-a-stored-policy",
        "set-attachments-keeps-a-stored-policy",
    ],
)
def test_an_items_own_escalation_harness_runs_only_an_entry_it_pinned(
    client, repo, tmp_path, chain, filed_policy, patch, refused
):
    """An item's own `escalation_harness`, item-wide or under a path, is set after
    its chain picked its pins, so one on an add-on's entry the item did not pin is
    refused at filing, at set-policy and on a chain switch, never left to run the
    installed version's entry; one its chain pinned is taken, and a stored policy
    that names none does not stop a switch or a new attachment."""
    from support.acp import acp_entry, chains_on_an_addon_entry

    chains_on_an_addon_entry(client, tmp_path, acp_entry())
    (spec := repo / "spec.md").write_text("# spec\n")
    filed = {"title": "t", "repo": str(repo), "autostart": False, "chain_template": chain}
    r = client.post("/api/work-items", json={**filed, "policy": filed_policy or {}})
    if patch is not None:
        assert r.status_code in (200, 201), r.text
        if "attachments" in patch:
            patch = {"attachments": {"spec": str(spec)}}
        r = client.patch(f"/api/work-items/{r.json()['id']}", json=patch)

    if refused:
        assert r.status_code == 422, r.text
        assert "does not pin" in r.json()["detail"] and "release:opencode" in r.json()["detail"]
    else:
        assert r.status_code in (200, 201), r.text


@pytest.mark.parametrize(
    ("pinned", "lock", "door", "dropped"),
    [
        (True, False, "item", False),
        (False, True, "item", False),
        (True, False, "node", False),
        (False, True, "node", False),
        (False, True, "item", True),
        (False, True, "node", True),
    ],
    ids=[
        "pinned-maps-model-item",
        "lock-maps-model-item",
        "pinned-maps-model-node",
        "lock-maps-model-node",
        "pinned-store-gone-item",
        "pinned-store-gone-node",
    ],
)
def test_an_override_is_judged_on_the_addon_version_the_item_pinned(
    client, repo, tmp_path, pinned, lock, door, dropped
):
    """An item on an add-on's ACP entry pinned the release it was filed with; an
    update since changed whether the entry maps `model`. Both override routes judge
    against the pinned entry, which is the one its launch runs, never the lock's;
    a pinned store that has gone is restored first, as a launch restores it."""
    from support.acp import acp_entry, chains_on_an_addon_entry
    from support.addons import (
        drop_store,
        publish,
        store_of,
        update_addons,
    )

    from kraft.api import deps

    def entry(maps_model):
        return acp_entry(options={"model": {"config": "model"}} if maps_model else None)

    st = client.app.state
    chains_on_an_addon_entry(client, tmp_path, entry(pinned))
    wid = client.post(
        "/api/work-items",
        json={"title": "t", "repo": str(repo), "chain_template": "on-oc", "autostart": False},
    ).json()["id"]
    pinned_store = store_of(st.templates_dir, st.run_dirs.addons, "release")
    publish(tmp_path / "acme-kraft", "release", version="1.2.0", files=entry(lock))
    update_addons(st.templates_dir, st.run_dirs.addons, ["release@acme"])
    deps._reload_templates(st)

    if dropped:
        drop_store(pinned_store)
    body = {"model": "oc-large"}
    asked = {"agent_overrides": body} if door == "item" else {"node_overrides": {"n": body}}
    r = client.patch(f"/api/work-items/{wid}", json=asked)
    if pinned:
        assert r.status_code == 200, r.text
    else:
        assert r.status_code == 422, r.text
        assert "'model'" in r.json()["detail"] and "release:opencode" in r.json()["detail"]
