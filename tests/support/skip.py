"""Helpers from `tests/api/test_skip.py`, shared with the
test files that import them."""


def _at_spec_approval(client, repo):
    """A not-started item put straight onto the default chain's first gate."""
    from kraft import store

    wid = client.post(
        "/api/work-items",
        json={"title": "t", "repo": str(repo), "chain_template": "default", "autostart": False},
    ).json()["id"]
    db = client.app.state.db

    async def at_the_gate():
        await db.write(lambda c: store.load_chain(c, wid, "spec_approval"))
        await db.write(lambda c: store.request_gate(c, wid, "spec_approval", "spec_approval"))

    client.portal.call(at_the_gate)
    return wid
