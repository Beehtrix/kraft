"""Helpers from `tests/worker/backends/test_docker.py`, shared with the
test files that import them."""


def _volumes(argv):
    return [argv[i + 1] for i, a in enumerate(argv) if a == "-v"]
