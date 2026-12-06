"""Helpers from `tests/addons/test_update_tree.py`, shared with the
test files that import them."""

from kraft.addons import builtin, update
from kraft.addons.config import AddonsLock
from support.addons import AGENT, chain, child_manifest, publish

COMPANY = "company@corp"


TEAM = "team@payments"


#: company 1.0.0, with team 1.0.0 under it at range `1`, whose task and chain
#: are built on company's `verify`.
TREE = {
    COMPANY: {"library": {"tasks": {"verify": AGENT}}, "chains": {"default": chain("verify")}},
    TEAM: {
        "library": {"tasks": {"scan": {"extends": "company:verify"}}},
        "chains": {"check": chain("scan")},
        "parent": (COMPANY, "1"),
    },
}


def _update(home, ids=None, *, accept=True, entries=None, **kw):
    """`update` on `home`: results by id, and every group `accept` (an answer,
    or a function of the group) was asked."""
    groups = []

    def answer(group):
        groups.append(group)
        return accept(group) if callable(accept) else accept

    results = update.update(
        ids, accept=answer, entries=entries, config_dir=home[0], addons_root=home[1], **kw
    )
    return {r.addon_id: r for r in results}, groups


def _files(home):
    """Both files `update` writes, and the store's entries (None and empty
    before anything is installed)."""
    files = [home[0] / "addons.yaml", home[0] / "addons.lock"]
    store = home[1] / "store"
    return (
        [f.read_text() if f.exists() else None for f in files],
        sorted(p.name for p in store.iterdir() if p.name != builtin.store_name())
        if store.exists()
        else [],
    )


def _version(home, addon_id):
    return AddonsLock.load(home[0] / "addons.lock").addons[addon_id].version


def _company(repos, version, **spec):
    publish(repos["corp"], "company", version=version, **spec)


def _team(repos, version, range_, **spec):
    publish(
        repos["payments"], "team", version=version, manifest=child_manifest(COMPANY, range_), **spec
    )


def _move_together(repos):
    _company(repos, "2.0.0")
    _team(repos, "1.1.0", "2")


NOT_INHERITED = "remove.tasks: extra is not inherited from company"
