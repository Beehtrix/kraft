"""Helpers from `tests/adapters/test_agent.py`, shared with the
test files that import them."""

import sys
from pathlib import Path

_FAKE = Path(__file__).resolve().parents[1] / "support" / "fake_agent.py"


PY_FAKE = f"{sys.executable} {_FAKE}"


def _system_prompt(cmd):
    return cmd[cmd.index("--append-system-prompt") + 1]
