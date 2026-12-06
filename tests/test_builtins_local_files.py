"""`local_files`: carrying ignored, uncommitted files (a `.python-version`
pin, say) from the developer's checkout into a new worktree (Kraft-gxcmy)."""

from support import worktree as wtree
from support.builtins_local_files import _linked_worktree
from support.harness import commit_all, entry_of, git, write

from kraft import builtins as kraft_builtins


async def test_setup_runs_after_local_files_are_carried(database, run_dirs, repo):
    """Kraft-gxcmy: uv picks an interpreter when it runs, so a pin that lands
    after the toolchain is a pin that changed nothing."""
    write(repo, ".gitignore", ".python-version\n")
    commit_all(repo, "ignore the pin")
    (repo / ".python-version").write_text("3.11\n")

    await wtree.make_item(database, repo)
    wt = await kraft_builtins.ensure_worktree(
        database,
        run_dirs,
        repo=str(repo),
        work_item_id="w1",
        repo_entry=entry_of(
            {
                "setup_command": "cp .python-version seen-by-setup.txt",
                "local_files": [".python-version"],
            }
        ),
    )
    assert (wt / "seen-by-setup.txt").read_text().strip() == "3.11"


def test_carry_local_files_copies_an_ignored_untracked_file(tmp_path, repo):
    """The whole point of Kraft-gxcmy: the pin exists in the developer's
    checkout and nowhere in the worktree, because it was never committed."""
    write(repo, ".gitignore", ".python-version\n")
    commit_all(repo, "ignore the pin")
    (repo / ".python-version").write_text("3.11\n")
    wt = _linked_worktree(repo, tmp_path)

    carried, refused = kraft_builtins._carry_local_files(repo, wt, [".python-version"])

    assert carried == [".python-version"]
    assert refused == []
    assert (wt / ".python-version").read_text() == "3.11\n"
    # and invisible to git, so `open_mr`'s dirty-worktree guard never sees it
    assert git(wt, "status", "--porcelain") == ""


def test_carry_local_files_refuses_a_file_the_worktree_would_not_ignore(tmp_path, repo):
    """Kraft cannot hold an unignored file out of a commit, so it declines to
    create one. A refusal is reported, never raised."""
    (repo / ".python-version").write_text("3.11\n")
    wt = _linked_worktree(repo, tmp_path)

    carried, refused = kraft_builtins._carry_local_files(repo, wt, [".python-version"])

    assert carried == []
    assert refused == [".python-version"]
    assert not (wt / ".python-version").exists()


def test_carry_local_files_skips_a_symlinked_destination(tmp_path, repo):
    write(repo, ".gitignore", ".python-version\n")
    commit_all(repo, "ignore the pin")
    (repo / ".python-version").write_text("3.11\n")
    wt = _linked_worktree(repo, tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_text("untouched\n")
    (wt / ".python-version").symlink_to(outside)

    carried, refused = kraft_builtins._carry_local_files(repo, wt, [".python-version"])

    assert carried == []
    assert refused == []
    assert outside.read_text() == "untouched\n"


def test_carry_local_files_leaves_an_existing_destination_alone(tmp_path, repo):
    write(repo, ".gitignore", ".python-version\n")
    commit_all(repo, "ignore the pin")
    (repo / ".python-version").write_text("3.11\n")
    wt = _linked_worktree(repo, tmp_path)
    (wt / ".python-version").write_text("3.12\n")

    carried, refused = kraft_builtins._carry_local_files(repo, wt, [".python-version"])

    assert carried == []
    assert refused == []
    assert (wt / ".python-version").read_text() == "3.12\n"


def test_carry_local_files_ignores_a_source_that_is_not_there(tmp_path, repo):
    write(repo, ".gitignore", ".python-version\n")
    commit_all(repo, "ignore the pin")
    wt = _linked_worktree(repo, tmp_path)

    carried, refused = kraft_builtins._carry_local_files(repo, wt, [".python-version"])

    assert carried == []
    assert refused == []


def test_carry_local_files_refuses_a_directory_entry_missing_its_trailing_slash(tmp_path, repo):
    """`config.py` only rejects a directory entry that ends in `/`, so a plain
    `.venv` in `local_files` passes validation and reaches here. It is not a
    file, so it always fails `src.is_file()` -- the same branch a genuinely
    absent source takes. Without this, a typo like this is carried nowhere,
    refused nowhere, and never shows up in the preparation report either
    (`_uncarried_local_files`'s `"/" not in n` filter drops the `--directory`
    listing's `.venv/` entry) -- zero feedback for a plausible mistake."""
    (repo / ".venv").mkdir()
    (repo / ".venv" / "pyvenv.cfg").write_text("home = /usr/bin\n")
    wt = _linked_worktree(repo, tmp_path)

    carried, refused = kraft_builtins._carry_local_files(repo, wt, [".venv"])

    assert carried == []
    assert refused == [".venv"]


async def test_ensure_worktree_without_local_files_is_unchanged(database, run_dirs, repo):
    """The feature is opt-in: an unconfigured repo must behave exactly as before."""
    write(repo, ".gitignore", ".python-version\n")
    commit_all(repo, "ignore the pin")
    (repo / ".python-version").write_text("3.11\n")

    await wtree.make_item(database, repo, chain_template="default")
    worktree = await wtree.ensure(database, run_dirs, repo)
    assert not (worktree / ".python-version").exists()


def test_uncarried_local_files_names_root_files_missing_from_the_worktree(tmp_path, repo):
    """An unconfigured repo is the default, so the gap has to be visible
    without anyone having configured anything (Kraft-gxcmy)."""
    write(repo, ".gitignore", ".venv/\n.env\n")
    commit_all(repo, "ignore local state")
    (repo / ".python-version").write_text("3.11\n")  # untracked, not ignored
    (repo / ".env").write_text("TOKEN=x\n")  # untracked and ignored
    (repo / ".venv").mkdir()  # a directory: never reported
    (repo / ".venv" / "marker").write_text("x\n")
    wt = _linked_worktree(repo, tmp_path)

    missing = kraft_builtins._uncarried_local_files(repo, wt)

    assert missing == [".env", ".python-version"]


def test_uncarried_local_files_omits_what_was_carried(tmp_path, repo):
    write(repo, ".gitignore", ".python-version\n")
    commit_all(repo, "ignore the pin")
    (repo / ".python-version").write_text("3.11\n")
    wt = _linked_worktree(repo, tmp_path)
    kraft_builtins._carry_local_files(repo, wt, [".python-version"])

    assert kraft_builtins._uncarried_local_files(repo, wt) == []


async def test_the_preparation_report_names_a_refused_entry_apart_from_noise(
    database, run_dirs, repo
):
    """Kraft-hro48: a configured entry that was not carried -- root-level or
    nested -- is named as such in the report the item's events carry, not only
    in the server's logger, and not buried in the untracked-noise list."""
    (repo / ".python-version").write_text("3.11\n")  # root, not ignored: refused
    (repo / "config").mkdir()
    (repo / "config" / "secrets.local.json").write_text("{}\n")  # nested, not ignored
    (repo / ".DS_Store").write_text("x")  # noise nobody configured
    await wtree.make_item(database, repo)

    report = await wtree.prepare(
        database,
        run_dirs,
        repo,
        repo_entry=entry_of(
            {
                "setup_command": "",
                "local_files": [".python-version", "config/secrets.local.json"],
            }
        ),
    )

    refused, _, noise = report.partition("untracked root-level files")
    assert "  .python-version\n" in refused
    assert "  config/secrets.local.json\n" in refused
    assert "NOT carried" in refused
    assert "  .DS_Store\n" in noise
    assert ".python-version" not in noise
