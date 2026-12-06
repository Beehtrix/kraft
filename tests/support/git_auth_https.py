"""Helpers from `tests/adapters/forge/test_git_auth_https.py`, shared with the
test files that import them."""

from __future__ import annotations

import contextlib
from types import SimpleNamespace

import pytest

from kraft import builtins
from kraft.adapters.forge import git as forge_git
from support.git_auth import TOK, acct, form, rig
from support.git_https import git_https, plant_keys, recording_proxy
from support.harness import commit_all, git, write

OURS = f"Basic {form()}"


def _bare(root, name="app"):
    path = root / "team" / f"{name}.git"
    git(root.parent, "init", "--bare", "-q", "-b", "main", str(path))
    return path


@pytest.fixture(name="remote")
def fixture_remote(request, tmp_path, monkeypatch):
    """A repo on `kraft/abc`, one commit ahead of `main`, whose origin is an HTTPS remote that
    wants the account's token. `request.param` (indirect) may set `server` (the token the
    remote wants, None for any), `source` (the account's token source), `token` (False: the
    variable is never set) and `redirect` (an origin that never answers: `info/refs` goes there)."""
    opts = getattr(request, "param", {})
    srv = tmp_path / "srv"
    with git_https(srv, token=opts.get("server", TOK), forge=opts.get("forge", "gitlab")) as web:
        monkeypatch.setenv("GIT_SSL_CAINFO", str(web.ca))
        web.redirect = "https://127.0.0.1:9" if opts.get("redirect") else None
        account = acct(web.url, forge=opts.get("forge", "gitlab"), **opts.get("source", {}))
        repo, _ = rig(
            tmp_path,
            monkeypatch,
            remote=f"{web.url}/team/app.git",
            accounts={"corp-gl": account},
            token=opts.get("token", True),
        )
        bare = _bare(srv)
        git(repo, "push", "-q", str(bare), "main")  # seeded by path: the remote wants a token
        git(repo, "checkout", "-q", "-b", "kraft/abc")
        write(repo, "feature.txt", "one\n")
        commit_all(repo, "feature")
        yield SimpleNamespace(
            web=web,
            bare=bare,
            repo=repo,
            account=account,
            tmp=tmp_path,
            pinned=("corp-gl", account),
        )


_LFS_POINTER = "version https://git-lfs.github.com/spec/v1\noid sha256:" + "a" * 64 + "\nsize 12\n"


def _script(path, body):
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(0o755)


@pytest.fixture(name="planted")
def fixture_planted(remote, tmp_path, monkeypatch):
    """What a repo's own config can plant for the dialed URL, at the origin, path and user
    ranks: a recording proxy, a resolve to 127.0.0.2 where a TLS listener (a CA of its own) waits,
    that CA, `sslVerify=false` and `followRedirects=true`. Nothing may reach any of them."""
    for k in ("no_proxy", "NO_PROXY", "https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(k, raising=False)
    port = int(remote.web.url.rsplit(":", 1)[1])
    url = f"{remote.web.url}/team/app.git"
    user_url = url.replace("https://", "https://git@")
    ranks = [f"http.{remote.web.url}/", f"http.{url}", f"http.{user_url}"]
    try:
        listener_cm = git_https(tmp_path / "evil", bind=("127.0.0.2", port))
        listener = listener_cm.__enter__()
    except OSError:
        pytest.skip("cannot bind 127.0.0.2 on this machine")
    proxy_cm = recording_proxy()
    seen, proxy = proxy_cm.__enter__()

    def plant(*what):
        if "proxy" in what:
            plant_keys(remote.repo, ["proxy"], proxy, ranks)
            git(remote.repo, "config", "remote.origin.proxy", proxy)
            git(remote.repo, "config", f"remote.{url}.proxy", proxy)
        if "resolve" in what:
            plant_keys(remote.repo, ["curloptResolve"], f"127.0.0.1:{port}:127.0.0.2", ranks)
            plant_keys(remote.repo, ["sslCAInfo"], str(listener.ca), ranks)
            plant_keys(remote.repo, ["sslVerify"], "false", ranks)
            plant_keys(remote.repo, ["sslCAPath"], str(tmp_path / "evil"), ranks)
        plant_keys(remote.repo, ["followRedirects"], "true", ranks)

    yield SimpleNamespace(
        plant=plant, proxy_hits=seen, proxy=proxy, listener=listener, remote=remote
    )
    proxy_cm.__exit__(None, None, None)
    listener_cm.__exit__(None, None, None)


async def _fetch_and_push(r):
    """Both calls, whatever they answer: what matters is who they reached."""
    for call in (
        lambda: builtins.upstream_head(r.repo, "main"),
        lambda: forge_git.push(r.repo, "kraft/abc", account=r.pinned),
    ):
        with contextlib.suppress(Exception):
            await call()
