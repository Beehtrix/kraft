"""Helpers from `tests/test_intake_poller.py`, shared with the
test files that import them."""

from __future__ import annotations

import sys

import yaml

from kraft import config, policy
from support.harness import fake_templates_dir, make_repo, v1_library


def _ready(rows, *, seen: list | None = None):
    """A stand-in for `beads.ready`: the poller's scheduling logic is what is
    under test, and `test_adapters_beads.py` already covers the passthrough."""

    async def ready(*, cwd=None):
        if seen is not None:
            seen.append(cwd)
        return [dict(r) for r in rows]

    return ready


def _state(
    tmp_path, *, repo_entry=None, budget=policy.NO_BUDGET, max_concurrent=3, **intake_overrides
) -> dict:
    """What `intake.tick` reads off `app.state` besides the database
    (`stub_app`), and nothing else.

    Not a TestClient: `tick` makes a scheduling decision, and driving a whole
    server to observe one is slower and hides which of these it actually used.
    """
    templates_dir = fake_templates_dir(tmp_path, sys.executable)
    repo = make_repo(tmp_path)
    entry = {"path": str(repo), "enabled": True, "default_chain_template": "default"}
    entry.update(repo_entry or {})
    (templates_dir / "repos.yaml").write_text(yaml.safe_dump({"repos": [entry]}))
    return {
        "library": v1_library(templates_dir),
        "templates_dir": templates_dir,
        "skills_dir": tmp_path / "skills",
        "policy": policy.Policy(
            loops={},
            default=policy.Cap(attempts=3, wall_clock_s=3600),
            budget=budget,
            max_concurrent=max_concurrent,
        ),
        "invalid_policy": [],
        "instance_policy": policy.InstancePolicy.from_input(policy.InstancePolicyInput()),
        "intake": {**config.INTAKE_DEFAULT, "enabled": True, **intake_overrides},
    }


def _work_items(app) -> list[dict]:
    rows = app.state.db.read(
        lambda c: c.execute(
            "SELECT id, bead_id, title, description, status FROM work_items"
        ).fetchall()
    )
    return [dict(r) for r in rows]
