"""Helpers from `tests/adapters/forge/test_git_auth.py`, shared with the
test files that import them."""

from __future__ import annotations

import subprocess
from pathlib import Path

from kraft import config
from kraft.adapters.forge import credentials, git_auth
from kraft.adapters.forge.git_auth import GitAuth
from kraft.config import RepoEntry
from kraft.forges import ForgeAccount, ForgesFile, TokenSource
from support.harness import git, make_repo

TOK = "tok-0123456789"


WEB = "https://code.corp.example"


SSH = "git@code.corp.example:team/app.git"


HTTPS = "https://code.corp.example/team/app.git"


def acct(
    web=WEB, *, client="api", forge="gitlab", default=False, ca_file=None, **token
) -> ForgeAccount:
    token = token or {"from": "env", "env": "CORP_GL", "kind": "pat"}
    return ForgeAccount(
        forge=forge,
        client=client,
        web_url=web,
        default_for_host=default,
        ca_file=ca_file,
        token=TokenSource(**token) if client == "api" else None,
    )


def form(token=TOK, forge="gitlab") -> str:
    return credentials.basic_form(token, "pat", forge=forge)


def rig(
    tmp_path,
    monkeypatch,
    *,
    remote=SSH,
    config_lines=(),
    accounts=None,
    entry=None,
    entry_fields=None,
    reader=True,
    loaded=True,
    token=True,
) -> tuple[Path, list[str]]:
    """A repo on `remote` with an installed reader, and the git calls made after this."""
    repo = make_repo(tmp_path)
    git(repo, "remote", "add", "origin", remote)
    for args in config_lines:
        git(repo, "config", *args)
    if token:
        monkeypatch.setenv("CORP_GL", TOK)
        credentials.take_env(["CORP_GL"])
    accounts = {"corp-gl": acct()} if accounts is None else accounts
    fields = entry_fields or {"forge": "gitlab", "forge_account": "corp-gl"}
    entries = [entry or RepoEntry(path=str(repo), **fields)]
    forges = ForgesFile(accounts=accounts) if loaded else None

    async def read():
        return entries, forges

    git_auth.set_reader(read if reader else None)
    calls: list[str] = []
    real_read, real_run = config.git_read, subprocess.run
    monkeypatch.setattr(
        config, "git_read", lambda *a, **k: (calls.append("read"), real_read(*a, **k))[1]
    )
    monkeypatch.setattr(
        subprocess, "run", lambda *a, **k: (calls.append("run"), real_run(*a, **k))[1]
    )
    return repo, calls


CA = "/ca/default.pem"


def auth(origin=WEB, header=None, urls=None, ca_info=CA, ca_path="") -> GitAuth:
    return GitAuth(
        "corp-gl",
        acct(),
        origin,
        header or f"Authorization: Basic {form()}",
        (URL,) if urls is None else urls,
        ca_info,
        ca_path,
    )


URL = f"{WEB}/team/app.git"
