"""Helpers from `tests/worker/test_host_git_trust.py`, shared with the
test files that import them."""

from __future__ import annotations

import shlex
from pathlib import Path


def _run(marker: Path) -> str:
    """A shell command that leaves `marker` behind and passes stdin through,
    so it serves as a clean/smudge filter, a textconv or a hook alike."""
    return f"touch {shlex.quote(str(marker))}; cat"


def _program(planted: Path, marker: Path) -> str:
    """An executable for keys git runs without a shell: it leaves `marker`."""
    path = planted / "program"
    path.write_text(f"#!/bin/sh\ntouch {shlex.quote(str(marker))}\ncat >/dev/null\n")
    path.chmod(0o755)
    return str(path)


def _hooks(planted: Path, marker: Path) -> str:
    hooks = planted / "hooks"
    hooks.mkdir(exist_ok=True)
    for name in _HOOK_NAMES:
        (hooks / name).write_text(f"#!/bin/sh\ntouch {shlex.quote(str(marker))}\n")
        (hooks / name).chmod(0o755)
    return str(hooks)


def _include_file(planted: Path, marker: Path) -> str:
    extra = planted / "include"
    extra.write_text(f'[filter "evil"]\n\tclean = {_run(marker)}\n')
    return str(extra)


_HOOK_NAMES = ("pre-push", "pre-commit", "post-checkout", "reference-transaction")


_STATUS_M = ["status", "--porcelain"]


_CHECKOUT_M = ["checkout", "-q", "-f", "HEAD~1"]


_DIFF_M = ["diff", "HEAD~1"]


_FETCH_M = ["fetch", "-q", "origin"]


_SSH = "ssh://kraft.invalid/x"


#: Every program-valued key the bead names: its config, given the marker and a
#: directory for what it points at, and what runs it -- a git command, or for
#: a key nothing non-interactive runs, `("var", NAME)`/`("get", KEY)`: whether
#: git in the member resolves it at all.
PROGRAM_KEYS = {
    "hooks": (lambda m, p: {"core.hooksPath": _hooks(p, m)}, _CHECKOUT_M),
    "ssh-command": (
        lambda m, p: {"remote.origin.url": _SSH, "core.sshCommand": _run(m)},
        _FETCH_M,
    ),
    "ssh-variant": (
        lambda m, p: {"remote.origin.url": _SSH, "ssh.variant": "ssh", "core.sshCommand": _run(m)},
        _FETCH_M,
    ),
    "filter-clean": (lambda m, p: {"filter.evil.clean": _run(m)}, _STATUS_M),
    "filter-smudge": (lambda m, p: {"filter.evil.smudge": _run(m)}, _CHECKOUT_M),
    "filter-process": (lambda m, p: {"filter.evil.process": _run(m)}, _STATUS_M),
    "diff-external": (lambda m, p: {"diff.external": _run(m)}, _DIFF_M),
    "diff-command": (lambda m, p: {"diff.evil.command": _run(m)}, _DIFF_M),
    "textconv": (lambda m, p: {"diff.evil.textconv": _run(m)}, _DIFF_M),
    "pager": (lambda m, p: {"core.pager": _run(m)}, ("var", "GIT_PAGER")),
    "editor": (lambda m, p: {"core.editor": _run(m)}, ("var", "GIT_EDITOR")),
    "sequence-editor": (lambda m, p: {"sequence.editor": _run(m)}, ("var", "GIT_SEQUENCE_EDITOR")),
    "gpg": (
        lambda m, p: {"gpg.program": _program(p, m), "commit.gpgsign": "true"},
        ["commit", "-q", "--allow-empty", "-m", "signed"],
    ),
    "credential-helper": (
        lambda m, p: {
            "remote.origin.url": "https://kraft.invalid/x",
            "credential.helper": f"!{_run(m)}",
        },
        ["credential", "fill"],
    ),
    "alternate-refs-command": (
        lambda m, p: {"core.alternateRefsCommand": _program(p, m)},
        ("get", "core.alternateRefsCommand"),
    ),
    "pack-objects-hook": (
        lambda m, p: {"uploadpack.packObjectsHook": _program(p, m)},
        ("get", "uploadpack.packObjectsHook"),
    ),
    "fsmonitor": (lambda m, p: {"core.fsmonitor": _run(m)}, _STATUS_M),
    "include-path": (lambda m, p: {"include.path": _include_file(p, m)}, _STATUS_M),
    "include-if": (lambda m, p: {"includeIf.gitdir:/.path": _include_file(p, m)}, _STATUS_M),
}
