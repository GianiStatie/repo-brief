"""Which files a change touches, read from git.

The working tree against a commit: what is staged, what is not yet, and the
new files git does not ignore. Nothing is stored; `graph --changed` asks when
it runs, and `graph.reach` says what those files reach.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

from .detect import STATE_DIR

DEFAULT_BASE = "HEAD"
TIMEOUT_SECONDS = 30


def _git(root: Path, *args: str) -> tuple[int, bytes]:
    try:
        found = subprocess.run(
            ["git", *args], cwd=root, capture_output=True, timeout=TIMEOUT_SECONDS
        )
    except (OSError, subprocess.TimeoutExpired):
        return 1, b""
    return found.returncode, found.stdout


def _paths(listed: bytes) -> set[str]:
    return {name for name in os.fsdecode(listed).split("\0") if name}


def changed_files(root: Path, base: str = "") -> tuple[list[str], str]:
    """The files that differ from `base`, and why not when git cannot say.

    Paths are relative to `root`, and only files under it count, so a
    repository that is one folder of a larger checkout sees its own changes.
    A base that is not a commit is refused instead of guessed at; a checkout
    with no commit yet has only new files. repo-brief's own files are left
    out: a refreshed map is not a change to check.
    """
    root = Path(root)
    base = (base or DEFAULT_BASE).strip()
    code, _out = _git(root, "rev-parse", "--is-inside-work-tree")
    if code != 0:
        return [], "not a git checkout, so there is no change to read"
    code, sha = _git(root, "rev-parse", "--verify", "--quiet", "--end-of-options", base + "^{commit}")
    changed: set[str] = set()
    if code == 0:
        code, listed = _git(
            root, "diff", "--name-only", "-z", "--relative", sha.decode().strip(), "--", "."
        )
        if code != 0:
            return [], "git could not compare the tree with %s" % base
        changed |= _paths(listed)
    elif base != DEFAULT_BASE:
        return [], "%r is not a commit here" % base
    code, listed = _git(root, "ls-files", "--others", "--exclude-standard", "-z", "--", ".")
    if code == 0:
        changed |= _paths(listed)
    return sorted(path for path in changed if not path.startswith(STATE_DIR + "/")), ""
