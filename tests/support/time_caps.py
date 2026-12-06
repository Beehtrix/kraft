"""Helpers from `tests/templates/test_time_caps.py`, shared with the
test files that import them."""

from __future__ import annotations

from kraft.policy import InstancePolicy, InstancePolicyInput
from kraft.templates.environment import WorkItemTarget
from kraft.templates.models import Chain, MaterializedChain, ResolvedChain


def _materialize(chain: dict, **policy_yaml) -> MaterializedChain:
    return ResolvedChain.from_chain(Chain.model_validate(chain)).materialize(
        target=WorkItemTarget.for_repository("target"),
        effective_policy=InstancePolicy.from_input(InstancePolicyInput.model_validate(policy_yaml)),
    )
