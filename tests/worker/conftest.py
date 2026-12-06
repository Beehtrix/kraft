"""Fixtures for the worker tests: a git image for the tests that run a sandboxed
worker in a real container, and the reattach tests' work item."""

import pytest
from support.reattach import _CHAIN
from support.sandbox_image import build_git_image


@pytest.fixture(
    params=[
        pytest.param("docker", marks=pytest.mark.e2e("docker")),
        pytest.param("podman", marks=pytest.mark.e2e("podman")),
    ]
)
def git_image(request, tmp_path, monkeypatch):
    return build_git_image(request.param, tmp_path, monkeypatch)


@pytest.fixture
async def item(item_on):
    """Work item `w1` standing at `implementation` of the reattach tests' chain."""
    return await item_on(_CHAIN, "implementation")
