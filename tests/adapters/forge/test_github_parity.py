"""`GitHubApi` and `GhCli` run one operation against the same `gh` stub routes and must return
the same result and send the same requests (`GhOverHttp` renders the HTTP the API backend sent
as the argv gh would have had). The body is `parity.assert_alike`, shared with test_forge_parity.py,
which also enforces that each of the two tables, on its own, has a row for every `Forge`
method but `push`."""

from __future__ import annotations

import pytest
from support.forge_cli_contract import GH_API, HEAD, _contract_token  # noqa: F401 -- autouse
from support.github_parity import ROWS

from .parity import assert_alike


@pytest.mark.parametrize("name", list(ROWS))
async def test_every_github_method_answers_alike(cli, tmp_path, name):
    await assert_alike(cli, tmp_path, ROWS[name], GH_API)
