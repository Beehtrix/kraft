import pytest

from kraft import policy


@pytest.mark.parametrize(
    ("tail", "names"),
    [
        # #1692: a union field's `loc` put the validator arm in the key.
        ("maxima:\n  work_item: { budget_usd: x }\n", "maxima.work_item.budget_usd"),
        # #1692: a list index is part of the authored location.
        ("maxima: { allowed_tools: [git, 3] }\n", "maxima.allowed_tools.1"),
    ],
    ids=["union-loc", "list-index"],
)
def test_bad_policy_yaml_names_the_authored_location(tmp_path, tail, names):
    p = tmp_path / "policy.yaml"
    p.write_text("default: { attempts: 3, wall_clock_s: 60 }\n" + tail)
    with pytest.raises(policy.PolicyError, match=names):
        policy.PolicyInput.from_yaml(p)
