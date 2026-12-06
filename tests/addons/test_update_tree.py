"""`addons.update` over a tree of add-ons: the moves settle as a set, a move
a range holds waits, and each tree is reviewed and accepted as one (design
"Update moves a set")."""

import shutil

import pytest
from support.addons import AGENT, chain, child_manifest, install, make_tree, publish
from support.update_tree import (
    COMPANY,
    NOT_INHERITED,
    TEAM,
    TREE,
    _company,
    _files,
    _move_together,
    _team,
    _update,
    _version,
)

from kraft.addons import fetch, load, update

TOOLS = "tools@corp"


R1 = "company@corp 2.0.0 is outside team@payments's range 1 (needs 1.x)"


def _company_drops_verify(repos):
    _company(
        repos,
        "2.0.0",
        library={"tasks": {"checked": AGENT}},
        chains={"default": chain("checked")},
    )
    _team(repos, "1.1.0", "2")


def _company_adds_base(repos):
    _company(repos, "2.0.0", chains={"default": chain("verify"), "base": chain("verify")})
    _team(repos, "1.1.0", "2", chains={"check": chain("scan"), "ship": {"extends": "company:base"}})


def _unrelated(repos):
    _company(repos, "1.1.0")
    publish(repos["corp"], "tools", version="1.1.0")


def _unrelated_refused(repos):
    """tools 1.1.0 names company's namespace, and is refused; company's own
    plain release is not judged against it."""
    publish(repos["corp"], "tools", version="1.1.0", library={"tasks": {"t": _skilled("company")}})
    _company(repos, "1.1.0")


def _team_removes_extra(repos):
    """team 1.1.0, still at range `1`, drops `extra`, which only a newer
    company has."""
    _team(
        repos,
        "1.1.0",
        "1",
        library={"tasks": {"scan": {"extends": "company:verify"}}, "remove": {"tasks": ["extra"]}},
    )


def _held_parent_adds_extra(repos):
    _company(repos, "2.0.0", library={"tasks": {"verify": AGENT, "extra": AGENT}})
    _team_removes_extra(repos)


def _refused_parent_adds_extra(repos):
    _company(repos, "1.1.0", library={"tasks": {"verify": _skilled("tools"), "extra": AGENT}})
    _team_removes_extra(repos)


def _parent_needs_a_harness(repos, version="1.1.0"):
    _company(repos, version, manifest={"requires": {"kraft": "2", "harnesses": ["nosuch"]}})
    _team(repos, "1.1.0", "1")


def _team_takes_own_skill(repos):
    _company(repos, "2.0.0")
    _team(
        repos,
        "1.1.0",
        "2",
        library={"tasks": {"scan": {"extends": "company:verify", "skill": "x"}}},
        skills={"x": "---\nname: x\ndescription: x\n---\nbody\n"},
    )


def _skilled(namespace):
    """A task naming another add-on's `namespace`: refused."""
    return {**AGENT, "skill": f"{namespace}:x"}


NOSUCH = "requires harness 'nosuch', which harnesses.yaml does not define"
#: The tree each row runs on, when it is not `TREE`.
TREES = {
    "unrelated-keep-their-own-review": {**TREE, TOOLS: TREE[COMPANY]},
    "unrelated-refusal-does-not-leak": {COMPANY: TREE[COMPANY], TOOLS: TREE[COMPANY]},
    "child-not-judged-against-refused-parent": {**TREE, TOOLS: TREE[COMPANY]},
}
#: Local chains a row's instance has.
LOCAL = {
    "tree-skill-of-a-later-member-is-its-own": {"mine": {"extends": "team:check"}},
    "tree-own-lines-go-to-its-first-member": {"mine": {"extends": "team:check"}},
}


@pytest.mark.parametrize(
    ("published", "accept", "outcomes", "problems"),
    [
        pytest.param(
            _move_together, True, {COMPANY: "applied", TEAM: "applied"}, {}, id="move-together"
        ),
        pytest.param(
            lambda repos: _company(repos, "2.0.0"),
            True,
            {COMPANY: "held", TEAM: "current"},
            {COMPANY: R1},
            id="parent-held",
        ),
        pytest.param(
            lambda repos: (_company(repos, "2.0.0"), _team(repos, "1.1.0", "1")),
            True,
            {COMPANY: "held", TEAM: "applied"},
            {COMPANY: R1},
            id="child-applies-parent-held",
        ),
        pytest.param(
            lambda repos: _team(repos, "1.1.0", "2"),
            True,
            {COMPANY: "current", TEAM: "held"},
            {TEAM: "team@payments's range 2 does not accept company@corp 1.0.0 (needs 2.x)"},
            id="child-held",
        ),
        pytest.param(
            _move_together,
            False,
            {COMPANY: "declined", TEAM: "declined"},
            {},
            id="tree-declined-writes-nothing",
        ),
        pytest.param(
            _company_adds_base,
            True,
            {COMPANY: "applied", TEAM: "applied"},
            {},
            id="tree-review-uses-moved-parent",
        ),
        pytest.param(
            _company_drops_verify,
            True,
            {COMPANY: "refused", TEAM: "refused"},
            {
                COMPANY: "team:check does not resolve: team@payments/chains/check.yaml",
                TEAM: "team:check does not resolve: team@payments/chains/check.yaml",
            },
            id="tree-break-refuses-every-member",
        ),
        pytest.param(
            _unrelated,
            True,
            {COMPANY: "applied", TEAM: "current", TOOLS: "applied"},
            {},
            id="unrelated-keep-their-own-review",
        ),
        pytest.param(
            _unrelated_refused,
            True,
            {COMPANY: "applied", TOOLS: "refused"},
            {TOOLS: "skill 'company:x' names another installed Kraft add-on"},
            id="unrelated-refusal-does-not-leak",
        ),
        pytest.param(
            _held_parent_adds_extra,
            True,
            {COMPANY: "held", TEAM: "refused"},
            {COMPANY: R1, TEAM: NOT_INHERITED},
            id="child-not-judged-against-held-parent",
        ),
        pytest.param(
            _refused_parent_adds_extra,
            True,
            {COMPANY: "refused", TEAM: "refused", TOOLS: "current"},
            {COMPANY: "skill 'tools:x' names another installed Kraft add-on", TEAM: NOT_INHERITED},
            id="child-not-judged-against-refused-parent",
        ),
        pytest.param(
            _parent_needs_a_harness,
            True,
            {COMPANY: "refused", TEAM: "applied"},
            {COMPANY: NOSUCH},
            id="child-not-refused-for-parents-requirements",
        ),
        pytest.param(
            lambda repos: _parent_needs_a_harness(repos, "2.0.0"),
            True,
            {COMPANY: "refused", TEAM: "applied"},
            {COMPANY: NOSUCH},
            id="child-not-refused-for-held-parents-requirements",
        ),
        pytest.param(
            _team_takes_own_skill,
            True,
            {COMPANY: "applied", TEAM: "applied"},
            {},
            id="tree-skill-of-a-later-member-is-its-own",
        ),
        pytest.param(
            _team_takes_own_skill,
            True,
            {COMPANY: "applied", TEAM: "applied"},
            {},
            id="tree-own-lines-go-to-its-first-member",
        ),
    ],
)
def test_a_tree_moves_as_a_set(tmp_path, request, published, accept, outcomes, problems):
    row = request.node.callspec.id
    repos, home = make_tree(tmp_path, TREES.get(row, TREE), chains=LOCAL.get(row))
    published(repos)
    before = _files(home)

    results, groups = _update(home, accept=accept)

    assert {i: r.outcome for i, r in results.items()} == outcomes, results
    for addon_id, said in problems.items():
        assert any(said in why for why in results[addon_id].problems), results[addon_id]
    if "applied" not in outcomes.values():
        assert _files(home) == before
    if row in ("move-together", "tree-declined-writes-nothing"):
        assert [g.title for g in groups] == ["company@corp, team@payments"]
    if row == "move-together":
        assert (_version(home, COMPANY), _version(home, TEAM)) == ("2.0.0", "1.1.0")
    if row == "child-applies-parent-held":
        assert (_version(home, COMPANY), _version(home, TEAM)) == ("1.0.0", "1.1.0")
    if row == "tree-review-uses-moved-parent":
        team = next(r for g in groups for r in g.reviews if r.addon_id == TEAM)
        assert "team:ship.nodes[n]: added (exec)" in team.content, team
        assert not any("removed" in line for line in (*team.reach, *team.content)), team
    if row == "unrelated-keep-their-own-review":
        assert [g.title for g in groups] == [COMPANY, TOOLS]
    if row == "child-not-refused-for-parents-requirements":
        assert (_version(home, COMPANY), _version(home, TEAM)) == ("1.0.0", "1.1.0")
    if row == "tree-skill-of-a-later-member-is-its-own":
        # The tree's local lines go to company, but team's own skill is no
        # other add-on's.
        lines = [line for g in groups for r in g.reviews for line in r.content]
        assert "mine.nodes[n].tasks[t]: skill set to 'team:x'" in lines, lines
        assert not any("plugin skill" in line for line in lines), lines
    if row == "tree-own-lines-go-to-its-first-member":
        # The instance's own chains are said once, in the first member's review.
        (group,) = groups
        said = {r.addon_id: r.content for r in group.reviews}
        mine = "mine.nodes[n].tasks[t]: skill set to 'team:x'"
        assert (mine in said[COMPANY], mine in said[TEAM]) == (True, False), said


@pytest.mark.parametrize(
    ("team_moves", "team"),
    [
        pytest.param(None, "current", id="child-stays"),
        pytest.param("1", "refused", id="child-move-refused"),
        pytest.param("2", "held", id="child-move-held"),
    ],
)
def test_a_parent_move_that_leaves_its_child_out_is_refused(tmp_path, team_moves, team):
    """company 1.1.0 builds on another root named team, so team@payments,
    under it, would no longer load. That team's own move (at range
    `team_moves`) is refused or held leaves it on its locked side, still left
    out."""
    other = {"library": {"tasks": {"t": AGENT}}}
    repos, home = make_tree(tmp_path, {**TREE, "team@tools": other}, installed=[COMPANY, TEAM])
    install(*home, repos["tools"], "team", alias="other")
    _company(repos, "1.1.0", manifest=child_manifest("team@tools", "1"))
    if team_moves:
        _team(repos, "1.1.0", team_moves)
    before = _files(home)

    results, _groups = _update(home)

    assert (results[COMPANY].outcome, results[TEAM].outcome) == ("refused", team), results
    assert results[COMPANY].problems == (
        "team@payments would no longer load: its ancestor team@tools has its name team",
    )
    assert _files(home) == before


def _team_drops_scan(repos, range_):
    """team 1.1.0 at `range_` without its task `scan`, which a local chain
    extends as `team:scan`."""
    _team(
        repos,
        "1.1.0",
        range_,
        library={"tasks": {"other": {"extends": "company:verify"}}},
        chains={"check": chain("other")},
    )


def _company_drops_gone(repos):
    """company 1.1.0 without `gone`, which a local chain extends as
    `company:gone`, and with `extra`."""
    _company(repos, "1.1.0", library={"tasks": {"verify": AGENT, "extra": AGENT}})


def _team_names_a_harness(repos):
    """team 1.1.0 whose `profiles.yaml` chooses a harness: refused as it is read."""
    _team(repos, "1.1.0", "1", files={"profiles.yaml": "harnesses: {}\n"})


def _payments_gone(repos):
    """team's collection cannot be fetched any more."""
    shutil.rmtree(repos["payments"])


AUDIT = "audit@corp"
#: company keeps a task `gone` that a local chain extends.
GONE = {
    COMPANY: {
        "library": {"tasks": {"verify": AGENT, "gone": AGENT}},
        "chains": {"default": chain("verify")},
    },
    TEAM: TREE[TEAM],
}
#: The tree each row runs on, when it is not `TREE`, and the local chains it has.
RELATED_TREES = {
    "unrelated-is-not-taken": {**TREE, TOOLS: TREE[COMPANY]},
    "refused-relative-is-silent": {**TREE, TOOLS: TREE[COMPANY]},
    "relatives-follow-in-tree-order": {
        **TREE,
        AUDIT: {"library": {"tasks": {"t": AGENT}}, "parent": (TEAM, "1")},
    },
    "named-child-stale-remove-after-relative-held": GONE,
    "only-relatives-move-held": GONE,
}
RELATED_LOCAL = {
    "broken-relative-held": {"mine": chain("team:scan")},
    "broken-needed-relative-refuses": {"mine": chain("team:scan")},
    "named-child-stale-remove-after-relative-held": {"mine": chain("company:gone")},
    "only-relatives-move-held": {"mine": chain("company:gone")},
}


@pytest.mark.parametrize(
    ("published", "ids", "outcomes", "problems"),
    [
        pytest.param(
            _move_together,
            [COMPANY],
            {COMPANY: "applied", TEAM: "applied"},
            {},
            id="id-takes-descendant",
        ),
        pytest.param(
            _move_together,
            [TEAM],
            {TEAM: "applied", COMPANY: "applied"},
            {},
            id="id-takes-ancestor",
        ),
        pytest.param(
            lambda repos: _company(repos, "1.1.0"),
            [COMPANY],
            {COMPANY: "applied"},
            {},
            id="relative-without-move-is-silent",
        ),
        pytest.param(_unrelated, [COMPANY], {COMPANY: "applied"}, {}, id="unrelated-is-not-taken"),
        pytest.param(
            lambda repos: (_company(repos, "1.1.0"), _team_drops_scan(repos, "1")),
            [COMPANY],
            {COMPANY: "applied", TEAM: "held"},
            {TEAM: "team:scan"},
            id="broken-relative-held",
        ),
        pytest.param(
            lambda repos: (_company(repos, "2.0.0"), _team_drops_scan(repos, "2")),
            [COMPANY],
            {COMPANY: "refused", TEAM: "refused"},
            {COMPANY: "team:scan", TEAM: "team:scan"},
            id="broken-needed-relative-refuses",
        ),
        pytest.param(
            lambda repos: (
                _company(repos, "2.0.0"),
                _team(repos, "1.1.0", "2", chains={"check": chain("nosuch")}),
            ),
            [COMPANY],
            {COMPANY: "refused", TEAM: "refused"},
            {COMPANY: "team:check", TEAM: "team:check"},
            id="broken-needed-relative-own-chain-refuses",
        ),
        pytest.param(
            lambda repos: (
                _company(repos, "1.1.0"),
                _team(repos, "1.1.0", "1", library={"tasks": {"scan": _skilled("tools")}}),
            ),
            [COMPANY],
            {COMPANY: "applied"},
            {},
            id="refused-relative-is-silent",
        ),
        pytest.param(
            lambda repos: (
                _move_together(repos),
                publish(
                    repos["corp"], "audit", version="1.1.0", manifest=child_manifest(TEAM, "1")
                ),
            ),
            [COMPANY],
            {COMPANY: "applied", TEAM: "applied", AUDIT: "applied"},
            {},
            id="relatives-follow-in-tree-order",
        ),
        pytest.param(
            lambda repos: (
                _company_drops_gone(repos),
                _team(
                    repos,
                    "1.1.0",
                    "1",
                    library={
                        "tasks": {"scan": {"extends": "company:verify"}},
                        "remove": {"tasks": ["extra"]},
                    },
                ),
            ),
            [TEAM],
            {TEAM: "refused", COMPANY: "held"},
            {TEAM: NOT_INHERITED, COMPANY: "company:gone"},
            id="named-child-stale-remove-after-relative-held",
        ),
        pytest.param(
            _company_drops_gone,
            [TEAM],
            {TEAM: "current", COMPANY: "held"},
            {COMPANY: "company:gone"},
            id="only-relatives-move-held",
        ),
        pytest.param(
            lambda repos: _company(repos, "1.1.0"),
            [TEAM],
            {TEAM: "current", COMPANY: "applied"},
            {},
            id="current-id-takes-relatives",
        ),
        pytest.param(
            lambda repos: (_company(repos, "1.1.0"), _team_names_a_harness(repos)),
            [TEAM],
            {TEAM: "refused"},
            {TEAM: "'harnesses' is refused"},
            id="refused-id-takes-no-relatives",
        ),
        pytest.param(
            lambda repos: (_company(repos, "1.1.0"), _payments_gone(repos)),
            [TEAM],
            {TEAM: "failed"},
            {},
            id="failed-id-takes-no-relatives",
        ),
        pytest.param(
            _move_together,
            [COMPANY],
            {COMPANY: "held"},
            {COMPANY: R1},
            id="re-install-takes-no-descendant",
        ),
    ],
)
def test_update_takes_waiting_relatives(
    tmp_path, monkeypatch, request, published, ids, outcomes, problems
):
    """`update <id>` also takes the waiting moves of the id's installed
    ancestors and descendants (design "Update moves a set", Scope). A
    relative's move that breaks a chain is held when the named moves, judged
    again without the relatives, break none. `--re-install <id>` takes none of a descendant's."""
    row = request.node.callspec.id
    scratch, write_scratch = [], fetch.write_scratch
    monkeypatch.setattr(
        fetch, "write_scratch", lambda *a: scratch.append(write_scratch(*a)) or scratch[-1]
    )
    repos, home = make_tree(tmp_path, RELATED_TREES.get(row, TREE), chains=RELATED_LOCAL.get(row))
    published(repos)
    before = _files(home)

    results, groups = _update(home, ids, re_install=row.startswith("re-install-"))

    assert {i: r.outcome for i, r in results.items()} == outcomes, results
    # The named ids first, then the relatives in tree order: `outcomes`' own.
    assert list(results) == list(outcomes), results
    for addon_id, said in problems.items():
        assert any(said in why for why in results[addon_id].problems), results[addon_id]
        assert not [
            why for why in results[addon_id].problems for root in scratch if str(root) in why
        ]
    if "applied" not in outcomes.values():
        assert _files(home) == before
    if row in ("id-takes-descendant", "id-takes-ancestor"):
        assert [g.title for g in groups] == ["company@corp, team@payments"]
        assert (_version(home, COMPANY), _version(home, TEAM)) == ("2.0.0", "1.1.0")
    if row == "unrelated-is-not-taken":
        assert _version(home, TOOLS) == "1.0.0"
    if row == "broken-relative-held":
        assert results[TEAM].kind == "breaks"
        assert [g.title for g in groups] == [COMPANY]
        assert (_version(home, COMPANY), _version(home, TEAM)) == ("1.1.0", "1.0.0")
    if row in ("named-child-stale-remove-after-relative-held", "only-relatives-move-held"):
        assert results[COMPANY].kind == "breaks"
        assert groups == []
    if row == "current-id-takes-relatives":
        assert _version(home, COMPANY) == "1.1.0"


DEPT = "dept@platform"
GATED = {"nodes": [*chain("verify")["nodes"], {"id": "approve", "kind": "gate"}]}
#: company with a gated `default` and a `hotfix` chain, which team is built on.
GATED_TREE = {
    COMPANY: {
        "library": {"tasks": {"verify": AGENT}},
        "chains": {"default": GATED, "hotfix": chain("verify")},
    },
    TEAM: TREE[TEAM],
}
#: team removes `hotfix`, which company 1.1.0 stops having.
STALE_TREE = {**GATED_TREE, TEAM: {**TREE[TEAM], "library": {"remove": {"chains": ["hotfix"]}}}}
#: dept between company and team; neither moves.
THREE_LEVELS = {
    COMPANY: GATED_TREE[COMPANY],
    DEPT: {"library": {"tasks": {"mine": {"extends": "company:verify"}}}, "parent": (COMPANY, "1")},
    TEAM: {**TREE[TEAM], "parent": (DEPT, "1")},
}
SHADOWED = {"tasks": {"scan": {"extends": "company:verify"}, "pci_review": AGENT}}


def _gate_dropped(repos):
    _company(repos, "1.1.0", chains={"default": chain("verify"), "hotfix": chain("verify")})


def _task_added(repos):
    _company(repos, "1.1.0", library={"tasks": {"verify": AGENT, "pci_review": AGENT}})


def _chain_dropped(repos):
    (repos["corp"] / "addons/company/chains/hotfix.yaml").unlink()
    _company(repos, "1.1.0")


def _both_move(repos):
    _gate_dropped(repos)
    _team(repos, "1.1.0", "1")


#: Per row: the tree, the publish, and the lines a descendant adds to
#: company's review (`reach`, `content`; each a substring of one line).
DESCENDANTS = {
    "inherited-gate-removed": (
        GATED_TREE,
        _gate_dropped,
        ["team:default.nodes[approve]: gate removed"],
        [],
    ),
    "shadow": (
        {**GATED_TREE, TEAM: {**TREE[TEAM], "library": SHADOWED}},
        _task_added,
        ["team@payments: its task pci_review now overrides company@corp's new task pci_review"],
        [],
    ),
    "stale-remove": (
        STALE_TREE,
        _chain_dropped,
        [],
        [
            "team@payments: warning: remove.chains: hotfix is not inherited from company; "
            "it does nothing"
        ],
    ),
    "through-a-middle-level": (
        THREE_LEVELS,
        _gate_dropped,
        ["dept:default.nodes[approve]: gate removed", "team:default.nodes[approve]: gate removed"],
        [],
    ),
    "moving-child-not-repeated": (GATED_TREE, _both_move, [], []),
}


@pytest.mark.parametrize("row", list(DESCENDANTS))
def test_a_parent_review_shows_each_descendants_changes(tmp_path, row):
    """company moves and team (and dept) do not: company's review, which is
    what an unattended update is judged on, says how each one's effective
    chains change, and a child that moves itself is not said twice."""
    tree, published, reach, content = DESCENDANTS[row]
    repos, home = make_tree(tmp_path, tree)
    published(repos)

    results, groups = _update(home)

    assert results[COMPANY].outcome == "applied", results
    ours = next(r for g in groups for r in g.reviews if r.addon_id == COMPANY)
    for said in reach:
        assert sum(said in line for line in ours.reach) == 1, ours
    for said in content:
        assert sum(said in line for line in ours.content) == 1, ours
    if row == "moving-child-not-repeated":
        assert results[TEAM].outcome == "applied", results
        lines = [*ours.reach, *ours.content]
        assert not [line for line in lines if line.startswith(("team@payments:", "team:"))], lines


def _tampered(home, edit):
    """team's installed store, changed behind the lock's back: `edit` gets its
    check chain, whose folder is writable only while it does."""
    team = next(a for a in load.installed(*home) if a.id == TEAM)
    path = team.root / "chains/check.yaml"
    path.parent.chmod(0o755)
    path.chmod(0o644)
    edit(path)
    path.parent.chmod(0o555)


def _append(path):
    path.write_text(path.read_text() + "\n# edited\n")


def _hard_link(path):
    path.parent.joinpath("also.yaml").hardlink_to(path)


#: How team's store is changed, and the line company's review then says.
TAMPERED = {
    # Still loads (only the manifest is checked): its edited files are read as
    # loading reads them, so the shadow is shown.
    "edited-file-still-shown": (_append, "its task pci_review now overrides"),
    "unreadable-store": (_hard_link, "its store does not read"),
}


@pytest.mark.parametrize("row", list(TAMPERED))
def test_a_descendant_that_cannot_be_read_holds_its_parents_update(tmp_path, row):
    """team's store was edited and company moves: company's review either
    shows team as loading reads it or, when it cannot, says so, and either
    way a Reach line holds an unattended update for a person."""
    edit, said = TAMPERED[row]
    repos, home = make_tree(tmp_path, {**GATED_TREE, TEAM: {**TREE[TEAM], "library": SHADOWED}})
    _task_added(repos)
    _tampered(home, edit)

    results, groups = _update(home)

    assert results[COMPANY].outcome == "applied", results
    ours = next(r for g in groups for r in g.reviews if r.addon_id == COMPANY)
    assert sum(said in line for line in ours.reach) == 1, ours
    assert update.may_apply_unattended(ours) is not None


def test_a_descendants_lines_go_to_its_nearest_moving_ancestor(tmp_path):
    """company and dept both move and team, below dept, does not: team's
    shadow is in dept's review, not company's."""
    tree = {**THREE_LEVELS, TEAM: {**THREE_LEVELS[TEAM], "library": SHADOWED}}
    repos, home = make_tree(tmp_path, tree)
    _task_added(repos)
    publish(
        repos["platform"],
        "dept",
        version="1.1.0",
        manifest=child_manifest(COMPANY, "1"),
        library=THREE_LEVELS[DEPT]["library"],
    )

    results, groups = _update(home)

    assert results[COMPANY].outcome == results[DEPT].outcome == "applied", results
    said = "team@payments: its task pci_review now overrides"
    reviews = {r.addon_id: r for g in groups for r in g.reviews}
    assert not [line for line in reviews[COMPANY].reach if said in line], reviews[COMPANY]
    assert sum(said in line for line in reviews[DEPT].reach) == 1, reviews[DEPT]
