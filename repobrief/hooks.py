"""A git hook that runs `update` after a pull.

A pull moves the tree under the derived layer: the index, the caches, and in a
local-only setup the map itself. The hook refreshes them in the background, so
the pull returns at once and the next question is asked of the tree as it is.

Hooks live in the checkout's git directory, never in the repository: the
command names repo-brief by its path on this machine. A hook someone else
wrote is kept, with one marked block added to it.
"""
from __future__ import annotations

import os
import re
import shlex
import subprocess
from pathlib import Path

# A merge is how a plain pull lands, and a rewrite how `pull --rebase` does.
HOOKS = ("post-merge", "post-rewrite")
START = "# >>> repo-brief update >>>"
END = "# <<< repo-brief update <<<"
BLOCK_RE = re.compile(r"\n?%s\n.*?%s\n?" % (re.escape(START), re.escape(END)), re.S)
SHELL_RE = re.compile(r"^#!\s*(?:/usr/bin/env\s+)?(?:\S*/)?(?:sh|bash|zsh|dash|ksh)\b")
SHEBANG = "#!/bin/sh\n"


class NoHooks(Exception):
    """This checkout has no place for a machine-local hook."""


def hooks_dir(root: Path) -> Path:
    """Where git reads this checkout's hooks, or `NoHooks` with the reason.

    `core.hooksPath` can point into the work tree, at hooks the repository
    commits. A path on this machine does not belong in a committed file.
    """
    root = Path(root).resolve()
    try:
        found = subprocess.run(
            ["git", "rev-parse", "--path-format=absolute", "--git-path", "hooks", "--git-common-dir"],
            cwd=root, capture_output=True, text=True,
        )
    except OSError as exc:
        raise NoHooks("git did not run: %s" % exc)
    lines = found.stdout.splitlines()
    if found.returncode != 0 or len(lines) < 2:
        raise NoHooks("not a git checkout")
    folder, common = Path(lines[0]), Path(lines[1])
    if common not in folder.parents and folder != common:
        raise NoHooks(
            "this checkout keeps its hooks in %s (core.hooksPath), which is not its git "
            "directory; add the line to the hooks there by hand" % folder
        )
    return folder


def block(command: list) -> str:
    """The marked lines that run `command` in the background.

    `post-rewrite` also runs after an amend, which is no pull; its first
    argument says which. `post-merge` never passes that word.
    """
    return (
        "%s\n"
        "# Added by `repo-brief hook`: refresh the map and the index after a pull.\n"
        "# `repo-brief hook --remove` takes it out.\n"
        'if [ "${1:-}" != "amend" ]; then\n'
        "  (%s >/dev/null 2>&1 &)\n"
        "fi\n"
        "%s\n" % (START, shlex.join(command), END)
    )


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def install(root: Path, command: list) -> list:
    """Add the block to each hook, and say what happened to each.

    A hook that is not a shell script cannot take a shell block, and one that
    is not executable is not run by git; both are reported and left alone.
    """
    folder = hooks_dir(root)
    folder.mkdir(parents=True, exist_ok=True)
    lines = block(command)
    done = []
    for name in HOOKS:
        path = folder / name
        text = _read(path)
        if not path.exists():
            path.write_text(SHEBANG + lines, encoding="utf-8")
            path.chmod(0o755)
            done.append((name, "installed"))
            continue
        if not SHELL_RE.match(text):
            done.append((name, "left alone: it is not a shell script"))
            continue
        kept = BLOCK_RE.sub("\n", text).rstrip("\n") + "\n"
        path.write_text(kept + lines, encoding="utf-8")
        if not os.access(path, os.X_OK):
            done.append((name, "added, but the hook is not executable, so git will not run it"))
        else:
            done.append((name, "updated" if START in text else "added to the hook already there"))
    return done


def remove(root: Path) -> list:
    """Take the block out of each hook; a hook that held nothing else goes too."""
    folder = hooks_dir(root)
    done = []
    for name in HOOKS:
        path = folder / name
        text = _read(path)
        if START not in text:
            continue
        kept = BLOCK_RE.sub("\n", text).strip("\n")
        if kept.strip() in ("", SHEBANG.strip()):
            path.unlink()
        else:
            path.write_text(kept + "\n", encoding="utf-8")
        done.append((name, "removed"))
    return done


def installed(root: Path) -> list:
    try:
        folder = hooks_dir(root)
    except NoHooks:
        return []
    return [name for name in HOOKS if START in _read(folder / name)]
