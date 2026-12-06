"""client.py against the real app, over ASGI — no server, no MCP client.

A test that needs the app takes the `wired` fixture (`tests/conftest.py`)
and hands its whole scenario, one `async def`, to `support.api.run_with_app`.
`httpx.ASGITransport` does not run the app's lifespan the way `TestClient`
does, so `run_with_app` enters it, and runs the scenario in the same event
loop, because the Database the lifespan opens is bound to the loop that opened
it. The tests here are sync functions for that reason, each handing one
coroutine to `run_with_app`; the few with no app to reach (`base_url`, a
`health` answer) call the client directly, or through `asyncio.run` for the
one coroutine among them.
"""

from __future__ import annotations

import asyncio

import httpx
import pytest
from support.api import run_with_app
from support.harness import connected_repo
from websockets.datastructures import Headers
from websockets.exceptions import InvalidStatus
from websockets.http11 import Response

from kraft import client


def test_base_url_prefers_loopback_over_a_wildcard_bind(monkeypatch, tmp_path):
    access = tmp_path / "templates"
    access.mkdir()
    (access / "access.yaml").write_text("bind: 0.0.0.0\nport: 9999\n")
    monkeypatch.setenv("KRAFT_CONFIG_DIR", str(access))
    monkeypatch.delenv("KRAFT_HOST", raising=False)
    monkeypatch.delenv("KRAFT_PORT", raising=False)
    # 0.0.0.0 is an address to listen on, never one to connect to
    assert client.base_url() == "http://127.0.0.1:9999"


def test_base_url_brackets_an_ipv6_bind(monkeypatch, tmp_path):
    """`http://::1:8765` is not a URL: httpx reads the colons as a port."""
    access = tmp_path / "templates"
    access.mkdir()
    (access / "access.yaml").write_text("bind: '::1'\nport: 9999\n")
    monkeypatch.setenv("KRAFT_CONFIG_DIR", str(access))
    monkeypatch.delenv("KRAFT_HOST", raising=False)
    monkeypatch.delenv("KRAFT_PORT", raising=False)
    assert client.base_url() == "http://[::1]:9999"
    assert httpx.URL(client.base_url()).port == 9999


async def _create(repo, title="read me") -> str:
    async with client.transport.http() as http:
        response = await http.post(
            "/api/work-items", json={"autostart": True, "title": title, "repo": str(repo)}
        )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def test_list_work_items_is_trimmed(wired, tmp_path):
    repo = connected_repo(tmp_path)

    async def scenario():
        await _create(repo)
        return await client.list_work_items()

    items = run_with_app(wired, scenario)
    assert [i["title"] for i in items] == ["read me"]
    # the board's full chain definition is not something an agent asked for
    assert set(items[0]) == {
        "id",
        "title",
        "repo",
        "status",
        "display_status",
        "current_node_id",
        "pending_gate",
        "progress",
        "takeover",
    }


def test_list_work_items_filters_by_status(wired, tmp_path):
    repo = connected_repo(tmp_path)

    async def scenario():
        await _create(repo)
        return await client.list_work_items(status="no-such-status")

    assert run_with_app(wired, scenario) == []


_ROW = {"title": "t", "repo": "r", "current_node_id": None, "pending_gate": None}

_BOARD = [
    {**_ROW, "id": "a", "status": "active", "display_status": "running"},
    {**_ROW, "id": "f", "status": "needs_human", "display_status": "failed"},
    {**_ROW, "id": "w", "status": "waiting", "display_status": "waiting"},
    {**_ROW, "id": "r", "status": "rate_limited", "display_status": "waiting"},
    {**_ROW, "id": "o", "status": "needs_human"},  # an older server: no display_status
    {**_ROW, "id": "p1", "status": "waiting", "display_status": "needs_you", "slices": {},
     "children": [{"id": "c1", "status": "completed", "display_status": "done"},
                  {"id": "c2", "status": "needs_human", "display_status": "needs_you"}]},
]  # fmt: skip


@pytest.mark.parametrize(
    ("status", "listed"),
    [
        pytest.param(
            "needs_human", [("f", []), ("o", []), ("p1", ["c2"])], id="a-stored-word-matches-status"
        ),
        pytest.param("failed", [("f", [])], id="a-display-only-word-matches-display-status"),
        # A rate-limited item displays `waiting`, but the stored word keeps its meaning.
        pytest.param(
            "waiting",
            [("w", []), ("p1", ["c1", "c2"])],
            id="a-shared-word-keeps-its-stored-meaning",
        ),
        pytest.param("done", [("p1", ["c1"])], id="a-child-matched-by-its-display-status"),
        pytest.param(
            "needs_you", [("p1", ["c1", "c2"])], id="an-older-servers-row-matches-no-display-word"
        ),
    ],
)
def test_the_status_filter_rule(status, listed):
    rows = client.trim_work_items(_BOARD, status)
    assert [(r["id"], [k["id"] for k in r.get("children", [])]) for r in rows] == listed


@pytest.mark.parametrize(
    ("sent", "kept"),
    [({"takeover": {"since": "t0"}}, {"since": "t0"}), ({}, None)],
    ids=["taken-over", "an-older-server-sends-none"],
)
def test_a_row_keeps_its_takeover(sent, kept):
    (row,) = client.trim_work_items([{**_ROW, "id": "t", "status": "paused", **sent}])
    assert row["takeover"] == kept


def test_cancelled_and_archived_items_are_reachable_on_request(wired, tmp_path):
    """Cancel stores `abandoned`, which the board leaves off. The flag (or
    asking for that status, or for `cancelled`, what a cancelled item
    displays, as the MCP tool does) brings it back, and
    `work_item_ids` -- doctor's list of every row -- has archived items too.
    Through the real transport: the flag once rode in the path, and httpx
    dropped it for the empty `params` beside it."""
    repo = connected_repo(tmp_path)

    async def scenario():
        open_id, cancelled, archived = [await _create(repo, title=t) for t in "abc"]
        async with client.transport.http() as http:
            for wid in (cancelled, archived):
                r = await http.post(f"/api/work-items/{wid}/cancel", json={"reason": "r"})
                assert r.status_code == 200, r.text
            r = await http.post(f"/api/work-items/{archived}/archive")
            assert r.status_code == 200, r.text
        lists = [
            await client.list_work_items(),
            await client.list_work_items(include_abandoned=True),
            await client.list_work_items(status="abandoned"),
            await client.list_work_items(status="cancelled"),
        ]
        return (open_id, cancelled, archived), lists, await client.work_item_ids()

    (open_id, cancelled, archived), lists, ids = run_with_app(wired, scenario)
    board, with_abandoned, only_abandoned, shown_cancelled = (
        [i["id"] for i in items] for items in lists
    )
    assert board == [open_id]
    assert with_abandoned == [open_id, cancelled]
    assert only_abandoned == shown_cancelled == [cancelled]
    assert ids == {open_id, cancelled, archived}


def test_get_work_item_defaults_to_the_resolved_context(wired, tmp_path, monkeypatch):
    repo = connected_repo(tmp_path)

    async def scenario():
        wid = await _create(repo, title="mine")
        # the executor injects this into every session it starts
        monkeypatch.setenv("KRAFT_WORK_ITEM_ID", wid)
        return wid, await client.get_work_item()

    wid, item = run_with_app(wired, scenario)
    assert item["id"] == wid
    assert item["title"] == "mine"
    # the detail endpoint's worker_sessions and usage rollup are not forwarded
    assert "worker_sessions" not in item


def test_get_work_item_without_a_context_says_so(wired):
    with pytest.raises(ValueError, match="no work item"):
        run_with_app(wired, client.get_work_item)


def test_search_passes_the_query_through(wired):
    out = run_with_app(wired, lambda: client.search("anything"))
    assert out["query"] == "anything"
    assert isinstance(out["results"], list)


def test_an_http_error_becomes_a_readable_message(wired):
    with pytest.raises(ValueError, match="404"):
        run_with_app(wired, lambda: client.get_work_item("no-such-item"))


def test_get_work_item_names_the_next_node(wired, tmp_path):
    """`kraft show --json` trims the chain away, so nothing in the CLI's output
    said what comes next — which is the one thing a status report needs
    (Kraft-9rs). A NULL current node means "not started": node zero is next, the
    same rule resume follows."""
    repo = connected_repo(tmp_path)

    async def scenario():
        async with client.transport.http() as http:
            created = await http.post(
                "/api/work-items",
                json={"title": "chain me", "repo": str(repo), "autostart": False},
            )
            assert created.status_code == 201, created.text
            wid = created.json()["id"]
            full = (await http.get(f"/api/work-items/{wid}")).json()
        return full, await client.get_work_item(wid)

    full, item = run_with_app(wired, scenario)
    node_ids = [node["id"] for node in full["chain_definition"]["nodes"]]
    assert full["current_node_id"] is None
    assert item["next_node_id"] == node_ids[0]
    # the badge word the board shows, as the server derived it (a filed item is paused)
    assert item["display_status"] == full["display_status"] == "paused"
    # the chain itself is still trimmed away: one string, not the whole chain
    assert "chain_definition" not in item


def test_the_last_node_has_no_next_node(wired, tmp_path):
    """There is no route that parks an item on its last node without running the
    whole chain, so this calls the helper directly on a doctored copy of the
    item's own chain definition."""
    repo = connected_repo(tmp_path)

    async def scenario():
        async with client.transport.http() as http:
            created = await http.post(
                "/api/work-items",
                json={"title": "nearly done", "repo": str(repo), "autostart": False},
            )
            assert created.status_code == 201, created.text
            wid = created.json()["id"]
            full = (await http.get(f"/api/work-items/{wid}")).json()
        full["current_node_id"] = full["chain_definition"]["nodes"][-1]["id"]
        return client.reads._next_node_id(full)

    assert run_with_app(wired, scenario) is None


def test_health_rejects_a_server_that_omits_run_dir(monkeypatch, tmp_path):
    """A payload missing run_dir must not be waved through as this instance --
    that is exactly how an older kraft daemon (or anything else on the port)
    passed itself off as this one (Kraft-kquf)."""
    monkeypatch.setenv("KRAFT_RUN_DIR", str(tmp_path / "run"))

    async def fake_get(path, **params):
        return {"status": "ok"}

    monkeypatch.setattr(client.reads.transport, "_get", fake_get)

    with pytest.raises(ValueError, match="older kraft daemon"):
        asyncio.run(client.reads.health())


def test_board_rows_are_the_servers_whole_rows_with_their_cursor(wired, tmp_path):
    """The console draws the board from `display_status`, `actions` and
    `stop`, which `board()` trims away, and starts its stream at the cursor so
    it does not replay every event the server ever committed."""
    repo = connected_repo(tmp_path)

    async def scenario():
        created = await client.create_work_item("draw me", repo=str(repo))
        rows, cursor = await client.board_rows()
        return created["id"], rows, cursor, await client.events(created["id"])

    wid, rows, cursor, evts = run_with_app(wired, scenario)
    assert [r["id"] for r in rows] == [wid]
    assert {"display_status", "actions", "updated_at", "stop", "bead_id"} <= set(rows[0])
    # the cursor is the newest event of any item, so at least this one's newest
    assert cursor >= evts[-1]["seq"]


def test_events_pages_back_from_before_seq(wired, tmp_path, monkeypatch):
    """The Activity tab loads the newest page, then pages back. The server
    refuses `after_seq` alongside `before_seq`, so only one is sent."""
    import kraft.executor

    async def walk(_db, _run_dirs, **kwargs):
        return None

    monkeypatch.setattr(kraft.executor, "run", walk)
    repo = connected_repo(tmp_path)

    async def scenario():
        created = await client.create_work_item("page me", repo=str(repo))
        await client.resume(work_item_id=created["id"])
        everything = await client.events(created["id"])
        before = await client.events(created["id"], limit=1, before_seq=everything[-1]["seq"])
        first = await client.events(created["id"], limit=1)
        return everything, before, first

    everything, before, first = run_with_app(wired, scenario)
    assert len(everything) >= 2
    assert before == [everything[-2]]
    assert first == [everything[0]]


def test_cancel_preview_says_what_a_cancel_would_keep(wired, tmp_path):
    """The console's cancel confirm shows what stays (branch, worktree) and
    what was spent before the person commits; nothing changes."""
    repo = connected_repo(tmp_path)

    async def scenario():
        created = await client.create_work_item("keep me", repo=str(repo))
        preview = await client.cancel_preview(created["id"])
        return created["id"], preview, await client.get_work_item(created["id"])

    wid, preview, item = run_with_app(wired, scenario)
    assert set(preview) == {"running", "kept", "mr", "spend", "beads"}
    assert preview["kept"]["worktree"].endswith(wid)
    assert item["status"] == "paused"


def _handshake(status: int) -> InvalidStatus:
    return InvalidStatus(Response(status, "", Headers()))


@pytest.mark.parametrize(
    ("refusal", "kind"),
    [
        (_handshake(401), client.Failure.UNAUTHORIZED),
        (_handshake(403), client.Failure.UNAUTHORIZED),
        (_handshake(502), client.Failure.UNREACHABLE),
        (ConnectionRefusedError(61, "refused"), client.Failure.UNREACHABLE),
    ],
    ids=["401", "403", "502", "refused"],
)
def test_a_refused_event_stream_says_whether_the_token_was_refused(monkeypatch, refusal, kind):
    """The server closes the handshake on a token it does not accept, which
    arrives as a 403. Read as "no server", the console told a person whose
    server was running to start one."""
    import websockets.asyncio.client

    def connect(url, **kwargs):
        raise refusal

    monkeypatch.setattr(websockets.asyncio.client, "connect", connect)

    async def first():
        return await anext(client.stream_events())

    with pytest.raises(client.ClientError) as caught:
        asyncio.run(first())
    assert caught.value.kind == kind


async def test_active_items_are_the_active_rows_with_whether_they_run_in_place(monkeypatch):
    from kraft.client import reads

    row = {"title": "t", "repo": "/r", "current_node_id": "n", "pending_gate": None}
    rows = [
        {**row, "id": "a", "status": "active", "in_place": True},
        {**row, "id": "b", "status": "paused", "in_place": True},
        {**row, "id": "c", "status": "active", "in_place": False},
        {**row, "id": "d", "status": "active"},  # a server too old to say
    ]

    async def board_rows(**_):
        return rows, 0

    monkeypatch.setattr(reads, "board_rows", board_rows)

    assert [(i["id"], i["in_place"]) for i in await client.active_items()] == [
        ("a", True),
        ("c", False),
        ("d", False),
    ]


class _Socket:
    """What `websockets.asyncio.client.connect` yields: no messages."""

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def __aiter__(self):
        return self

    async def __anext__(self):
        raise StopAsyncIteration


@pytest.mark.parametrize(
    ("base", "ws"),
    [
        ("https://kraft.example:443", "wss://kraft.example:443"),
        ("http://100.64.0.7:8765", "ws://100.64.0.7:8765"),
    ],
    ids=["https-is-wss", "http-is-ws"],
)
def test_a_remote_event_stream_follows_the_scheme_and_sends_only_the_cookie(
    monkeypatch, tmp_path, base, ws
):
    import websockets.asyncio.client

    from kraft import auth
    from kraft.client import remote

    monkeypatch.setattr(client.transport, "_target", remote.Target(base, "tok-1"))
    monkeypatch.setenv("KRAFT_RUN_DIR", str(tmp_path))
    auth.ensure_mcp_token(tmp_path)
    monkeypatch.setattr(auth, "read_mcp_token", lambda *_: pytest.fail("token read"))
    got = {}

    def connect(url, **kwargs):
        got.update(url=url, **kwargs)
        return _Socket()

    monkeypatch.setattr(websockets.asyncio.client, "connect", connect)

    async def drain():
        return [e async for e in client.stream_events(7)]

    asyncio.run(drain())
    assert got["url"] == f"{ws}/api/ws/events?after_seq=7"
    assert got["additional_headers"] == {"Cookie": "kraft_session=tok-1"}


@pytest.mark.parametrize(
    ("confirm_status", "kind"),
    [(401, client.Failure.UNAUTHORIZED), (200, client.Failure.REFUSED)],
    ids=["session-gone", "perimeter-refused-the-handshake"],
)
def test_a_refused_remote_stream_is_confirmed_with_one_http_call(
    monkeypatch, remote_server, confirm_status, kind
):
    """A handshake refusal is 403 whether the session ended or the perimeter said no."""
    import websockets.asyncio.client

    calls = []

    async def confirm(method, path, **kw):
        calls.append((method, path))
        return httpx.Response(confirm_status, json={"detail": "x"})

    monkeypatch.setattr(client.transport, "_send", confirm)
    monkeypatch.setattr(
        websockets.asyncio.client,
        "connect",
        lambda url, **kw: (_ for _ in ()).throw(_handshake(403)),
    )
    with pytest.raises(client.ClientError) as caught:
        asyncio.run(anext(client.stream_events()))
    assert caught.value.kind == kind
    assert calls == [("GET", "/sessions")]


def test_a_remote_health_does_not_compare_run_dirs(remote_server, monkeypatch):
    async def get(path, **kw):
        return {"status": "ok", "run_dir": "/somewhere/else"}

    monkeypatch.setattr(client.transport, "_get", get)
    assert asyncio.run(client.health())["status"] == "ok"


def test_a_remote_certificate_failure_on_the_stream_names_the_variable(monkeypatch, remote_server):
    import ssl

    import websockets.asyncio.client

    def connect(url, **kw):
        raise ssl.SSLCertVerificationError("self signed")

    monkeypatch.setattr(websockets.asyncio.client, "connect", connect)
    with pytest.raises(client.ClientError) as caught:
        asyncio.run(anext(client.stream_events()))
    assert "SSL_CERT_FILE" in str(caught.value)
