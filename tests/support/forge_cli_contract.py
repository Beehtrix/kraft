"""Helpers from `tests/adapters/forge/test_forge_cli_contract.py`, shared with the
test files that import them."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from adapters.forge import api_outputs, outputs
from adapters.forge.nodes import FAIL

from kraft.adapters import forge
from kraft.adapters.forge import credentials
from kraft.adapters.forge.github_api import GitHubApi
from kraft.adapters.forge.gitlab_api import GitLabApi
from kraft.forges import ForgeAccount, TokenSource
from support.forge_over_http import GhOverHttp, GlabOverHttp

#: The full sha a merge is asked to land.
HEAD = "a" * 40


#: The requests glab makes: the open merge request on the branch, by its iid, rewritten.
_LIST = ["api", "projects/:id/merge_requests", "-X", "GET", "-i"]
_LIST += ["-f", "source_branch=kraft/abc", "-f", "state=opened", "-F", "per_page=1"]


_GET_54 = ["api", "projects/:id/merge_requests/54", "-X", "GET", "-i"]


_PUT_54 = ["api", "projects/:id/merge_requests/54", "-X", "PUT", "-i"]


GLAB = SimpleNamespace(
    name="glab",
    cls=forge.GlabCli,
    view=outputs.GLAB_MR_VIEW,
    number=54,
    url="https://gitlab.com/itsOmidKarami/kraft/-/merge_requests/54",
    body_flag="--description",
    base_flag="--target-branch",
    routes=outputs.glab_mr(outputs.GLAB_MR_VIEW),
    ready_argv=[*_GET_54, *_PUT_54, "-f", "title=Teach it"],
    update_argv=[*_LIST, *_GET_54, *_PUT_54, "-f", "description=fresh"],
    # A merged GitLab merge request's `sha` can be the head it rebased for a fast-forward.
    merged_head="",
    merged_list=outputs.GLAB_MR_LIST_MERGED,
    queued_list=outputs.GLAB_MR_LIST_AUTO_MERGE,
    find_args={"-X": "GET", "source_branch=kraft/abc": None, "state=all": None, "per_page=5": None},
    close_argv=[*_PUT_54, "-f", "state_event=close"],
    reopen_argv=[*_PUT_54, "-f", "state_event=reopen"],
)


#: What the `git` stub answers a `GitLabApi` asking for its project: no push URL, an origin.
GIT_ROUTES = {
    "*config*pushurl*": FAIL,
    "*config*remote.origin.url*": "https://gitlab.com/itsOmidKarami/kraft.git",
}


_ACCOUNT = ForgeAccount(
    forge="gitlab",
    client="api",
    web_url="https://gitlab.com",
    token=TokenSource(**{"from": "env", "env": "CONTRACT_GL"}),
)


#: `GlabCli`'s namespace, built as `GitLabApi` over the glab stub. `twin` is the CLI whose
#: results and calls it must equal (test_forge_parity.py).
GLAB_API = SimpleNamespace(
    **{
        **vars(GLAB),
        "id": "gitlab-api",
        "twin": GLAB,
        "git_routes": GIT_ROUTES,
        "cls": lambda: GitLabApi("contract-gl", _ACCOUNT, http=GlabOverHttp().transport),
    }
)


GH = SimpleNamespace(
    name="gh",
    cls=forge.GhCli,
    view=outputs.GH_PR_VIEW,
    number=7,
    url="https://github.com/o/r/pull/7",
    body_flag="--body",
    base_flag="--base",
    merged_head="c0ffee0",
    merged_list=api_outputs.FIND_MERGED,
    queued_list=api_outputs.FIND_AUTO_MERGE,
    find_args={"owner={owner}": None, "name={repo}": None, "b=kraft/abc": None},
)


#: What the `git` stub answers a `GitHubApi` asking for its repository: no push URL, an origin.
GH_GIT_ROUTES = {
    "*config*pushurl*": FAIL,
    "*config*remote.origin.url*": "https://github.com/o/r.git",
}


_GH_ACCOUNT = ForgeAccount(
    forge="github",
    client="api",
    web_url="https://github.com",
    token=TokenSource(**{"from": "env", "env": "CONTRACT_GH"}),
)


GH_API = SimpleNamespace(
    **{
        **vars(GH),
        "id": "github-api",
        "twin": GH,
        "git_routes": GH_GIT_ROUTES,
        "cls": lambda: GitHubApi("contract-gh", _GH_ACCOUNT, http=GhOverHttp().transport),
    }
)


@pytest.fixture(autouse=True)
def _contract_token(monkeypatch):
    """The API backends' tokens as production gets them: taken from the server's environment."""
    monkeypatch.setitem(credentials._TAKEN, "CONTRACT_GL", "glpat-contract-fake")
    monkeypatch.setitem(credentials._TAKEN, "CONTRACT_GH", "ghp_contract_fake")
