"""Helpers from `tests/adapters/forge/test_automated_review.py`, shared with the
test files that import them."""

from __future__ import annotations

import json

from adapters.forge.api_outputs import pr_by_branch, pull_request

from kraft.adapters import forge

HEAD = "abc123"


GH_PR = pr_by_branch(pull_request(oid=HEAD))


GH_RUNS = f"api*commits/{HEAD}/check-runs*check_name=review-bot*"


GH_STATUS = f"api repos/{{owner}}/{{repo}}/commits/{HEAD}/status"


GLAB_MR = json.dumps({"iid": 9, "sha": HEAD})


GLAB_STATUSES = f"api projects/:id/repository/commits/{HEAD}/statuses"


GH = type("GH", (), {"name": "gh", "cls": forge.GhCli})


GLAB = type("GLAB", (), {"name": "glab", "cls": forge.GlabCli})
