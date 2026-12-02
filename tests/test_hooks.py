"""The git hook that runs `update` after a pull."""
from __future__ import annotations

import io
import os
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from repobrief import cli, hooks  # noqa: E402


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.email=a@b", "-c", "user.name=a", *args], cwd=root, check=True,
        capture_output=True, text=True,
    ).stdout


def build() -> Path:
    root = Path(tempfile.mkdtemp(prefix="repo-brief-hooks-")).resolve()
    (root / "stand.gd").write_text("class_name Stand\n", encoding="utf-8")
    git(root, "init", "-q", "-b", "main")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "init")
    return root


def run(root: Path, *args: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = cli.main(["--root", str(root), *args])
    return code, out.getvalue(), err.getvalue()


class HooksTest(unittest.TestCase):
    COMMAND = ["repo-brief", "update", "--root", "."]

    def setUp(self):
        self.root = build()
        self.folder = self.root / ".git" / "hooks"

    def text(self, name: str) -> str:
        return (self.folder / name).read_text(encoding="utf-8")

    def test_it_installs_one_executable_hook_per_way_a_pull_lands(self):
        done = hooks.install(self.root, self.COMMAND)
        self.assertEqual(done, [("post-merge", "installed"), ("post-rewrite", "installed")])
        for name in hooks.HOOKS:
            self.assertTrue(self.text(name).startswith("#!/bin/sh\n"), name)
            self.assertIn("(repo-brief update --root . >/dev/null 2>&1 &)", self.text(name))
            self.assertTrue(os.access(self.folder / name, os.X_OK), name)
        self.assertEqual(hooks.installed(self.root), list(hooks.HOOKS))

    def test_installing_again_leaves_one_block(self):
        hooks.install(self.root, self.COMMAND)
        done = hooks.install(self.root, ["repo-brief", "update", "--root", "stardust"])
        self.assertEqual(done[0], ("post-merge", "updated"))
        self.assertEqual(self.text("post-merge").count(hooks.START), 1)
        self.assertIn("--root stardust", self.text("post-merge"))

    def test_a_hook_already_there_is_kept_and_given_the_block(self):
        self.folder.mkdir(exist_ok=True)
        mine = "#!/usr/bin/env bash\necho 'Yare yare daze'\n"
        (self.folder / "post-merge").write_text(mine, encoding="utf-8")
        (self.folder / "post-merge").chmod(0o755)
        done = hooks.install(self.root, self.COMMAND)
        self.assertEqual(done[0], ("post-merge", "added to the hook already there"))
        self.assertTrue(self.text("post-merge").startswith(mine))
        hooks.remove(self.root)
        self.assertEqual(self.text("post-merge"), mine)

    def test_a_hook_that_is_not_shell_is_left_alone(self):
        self.folder.mkdir(exist_ok=True)
        mine = "#!/usr/bin/env python3\nprint('ora')\n"
        (self.folder / "post-merge").write_text(mine, encoding="utf-8")
        done = dict(hooks.install(self.root, self.COMMAND))
        self.assertIn("not a shell script", done["post-merge"])
        self.assertEqual(self.text("post-merge"), mine)
        self.assertEqual(done["post-rewrite"], "installed")

    def test_a_hook_git_will_not_run_is_said_so(self):
        self.folder.mkdir(exist_ok=True)
        (self.folder / "post-merge").write_text("#!/bin/sh\n", encoding="utf-8")
        (self.folder / "post-merge").chmod(0o644)
        self.assertIn("not executable", dict(hooks.install(self.root, self.COMMAND))["post-merge"])

    def test_remove_deletes_a_hook_that_held_nothing_else(self):
        hooks.install(self.root, self.COMMAND)
        self.assertEqual(hooks.remove(self.root), [("post-merge", "removed"), ("post-rewrite", "removed")])
        self.assertFalse((self.folder / "post-merge").exists())
        self.assertEqual(hooks.remove(self.root), [])

    def test_hooks_the_repository_commits_are_not_written_to(self):
        git(self.root, "config", "core.hooksPath", ".githooks")
        with self.assertRaises(hooks.NoHooks) as raised:
            hooks.install(self.root, self.COMMAND)
        self.assertIn("core.hooksPath", str(raised.exception))
        self.assertFalse((self.root / ".githooks").exists())

    def test_outside_git_there_is_no_hook(self):
        with self.assertRaises(hooks.NoHooks):
            hooks.install(Path(tempfile.mkdtemp(prefix="repo-brief-bare-")), self.COMMAND)
        self.assertEqual(hooks.installed(Path(tempfile.mkdtemp(prefix="repo-brief-bare-"))), [])

    def test_an_amend_does_not_run_it_and_a_merge_does(self):
        marker = self.root.parent / (self.root.name + "-ran")
        self.addCleanup(lambda: marker.unlink() if marker.exists() else None)
        hooks.install(self.root, [sys.executable, "-c", "open(%r, 'a').write('ora\\n')" % str(marker)])
        (self.root / "stand.gd").write_text("class_name Stand\n# Part 3\n", encoding="utf-8")
        git(self.root, "commit", "-qa", "--amend", "-m", "init")
        git(self.root, "checkout", "-qb", "part-4")
        (self.root / "josuke.gd").write_text("class_name Josuke\n", encoding="utf-8")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "Josuke")
        git(self.root, "checkout", "-q", "main")
        self.assertFalse(marker.exists())
        git(self.root, "merge", "-q", "part-4")
        deadline = time.time() + 10
        while not marker.exists() and time.time() < deadline:
            time.sleep(0.05)
        self.assertEqual(marker.read_text(encoding="utf-8"), "ora\n")


class CommandTest(unittest.TestCase):
    def setUp(self):
        self.root = build()

    def test_hook_names_the_repository_from_the_top_of_the_checkout(self):
        (self.root / "stardust").mkdir()
        code, out, _err = run(self.root / "stardust", "hook")
        self.assertEqual(code, 0)
        self.assertIn("post-merge: installed", out)
        text = (self.root / ".git" / "hooks" / "post-merge").read_text(encoding="utf-8")
        self.assertIn(" update --root stardust/ ", text)

    def test_hook_remove_says_when_there_was_none(self):
        code, out, _err = run(self.root, "hook", "--remove")
        self.assertEqual(code, 0)
        self.assertIn("no repo-brief hook here", out)

    def test_hook_fails_where_it_cannot_install(self):
        code, _out, err = run(Path(tempfile.mkdtemp(prefix="repo-brief-bare-")), "hook")
        self.assertEqual(code, 1)
        self.assertIn("not a git checkout", err)


if __name__ == "__main__":
    unittest.main()
