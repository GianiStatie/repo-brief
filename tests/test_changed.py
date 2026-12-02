"""What a change reaches: the files git says differ, their users and their tests."""
from __future__ import annotations

import io
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from repobrief import changes, cli, graph, kernel  # noqa: E402
from repobrief.adapters.generic import GenericAdapter  # noqa: E402
from repobrief.detect import detect  # noqa: E402
from repobrief.serve import tools  # noqa: E402

STAND = "godot/src/stand.gd"
STAR = "godot/src/star_platinum.gd"
JOTARO = "godot/src/jotaro.gd"
FILES = {
    "project.godot": "[application]\nconfig/name=\"stardust\"\n",
    STAND: "class_name Stand\nextends Node\n\nfunc ora() -> void:\n\tpass\n",
    STAR: "class_name StarPlatinum\nextends Stand\n",
    JOTARO: "class_name Jotaro\nextends Node\n\nvar stand: StarPlatinum\n",
    "godot/tests/test_stand.gd": "extends GdUnitTestSuite\n\nfunc test_ora() -> void:\n\tvar s := Stand.new()\n",
    "godot/tests/test_star.gd": (
        "extends GdUnitTestSuite\n\nfunc test_time_stop() -> void:\n\tvar s := StarPlatinum.new()\n"
    ),
    "docs/index.md": "# Stardust\n",
}


def git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.email=a@b", "-c", "user.name=a", *args], cwd=root, check=True,
        capture_output=True,
    )


def build() -> Path:
    root = Path(tempfile.mkdtemp(prefix="repo-brief-changed-")).resolve()
    for rel, text in FILES.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    git(root, "init", "-q", "-b", "main")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "init")
    return root


def run(root: Path, *args: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = cli.main(["--root", str(root), *args])
    return code, out.getvalue(), err.getvalue()


class ChangedFilesTest(unittest.TestCase):
    def setUp(self):
        self.root = build()

    def test_a_clean_tree_has_no_change(self):
        self.assertEqual(changes.changed_files(self.root), ([], ""))

    def test_staged_unstaged_new_and_deleted_files_all_count(self):
        (self.root / STAND).write_text("class_name Stand\n", encoding="utf-8")
        (self.root / STAR).write_text("class_name StarPlatinum\n", encoding="utf-8")
        git(self.root, "add", STAR)
        (self.root / "godot/src/dio.gd").write_text("class_name Dio\n", encoding="utf-8")
        (self.root / "docs/index.md").unlink()
        paths, problem = changes.changed_files(self.root)
        self.assertEqual(problem, "")
        self.assertEqual(paths, ["docs/index.md", "godot/src/dio.gd", STAND, STAR])

    def test_a_base_compares_with_that_commit(self):
        git(self.root, "checkout", "-qb", "part-4")
        (self.root / JOTARO).write_text("class_name Jotaro\n", encoding="utf-8")
        git(self.root, "commit", "-qam", "Jotaro alone")
        self.assertEqual(changes.changed_files(self.root), ([], ""))
        self.assertEqual(changes.changed_files(self.root, "main"), ([JOTARO], ""))

    def test_a_base_that_is_no_commit_is_refused(self):
        paths, problem = changes.changed_files(self.root, "--output=menacing")
        self.assertEqual(paths, [])
        self.assertIn("is not a commit here", problem)

    def test_an_ignored_file_is_no_change(self):
        (self.root / ".gitignore").write_text("*.log\n", encoding="utf-8")
        (self.root / "ora.log").write_text("ora\n", encoding="utf-8")
        self.assertEqual(changes.changed_files(self.root)[0], [".gitignore"])

    def test_a_refreshed_map_is_no_change(self):
        (self.root / ".repo-brief").mkdir()
        (self.root / ".repo-brief/map.md").write_text("# Map\n", encoding="utf-8")
        self.assertEqual(changes.changed_files(self.root), ([], ""))

    def test_a_folder_of_a_larger_checkout_sees_its_own_changes(self):
        (self.root / STAND).write_text("class_name Stand\n", encoding="utf-8")
        (self.root / "docs/index.md").write_text("# Crusaders\n", encoding="utf-8")
        self.assertEqual(changes.changed_files(self.root / "godot")[0], ["src/stand.gd"])

    def test_outside_git_it_says_so(self):
        paths, problem = changes.changed_files(Path(tempfile.mkdtemp(prefix="repo-brief-bare-")))
        self.assertEqual(paths, [])
        self.assertIn("not a git checkout", problem)


class ReachTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = build()
        cls.units = GenericAdapter().units(cls.root)
        cls.edges = graph.infer_edges(cls.units, None, detect(cls.root).autoloads)
        cls.coverage = kernel.tests_for(cls.units)

    def reach(self, *paths):
        return graph.reach(self.units, self.edges, paths, self.coverage)

    def test_a_changed_file_comes_with_its_users_and_its_tests(self):
        found = self.reach(STAND)
        self.assertEqual(found["changed"], [{
            "path": STAND,
            "users": [{"path": STAR, "kind": "extends"}],
            "tests": ["godot/tests/test_stand.gd"],
        }])
        self.assertEqual(found["tests"], ["godot/tests/test_stand.gd"])
        self.assertEqual(found["user_tests"], ["godot/tests/test_star.gd"])

    def test_users_stop_at_one_step(self):
        users = [user["path"] for user in self.reach(STAND)["changed"][0]["users"]]
        self.assertNotIn(JOTARO, users)

    def test_a_changed_file_is_not_another_ones_user(self):
        found = self.reach(STAND, STAR)
        self.assertEqual(found["changed"][0]["users"], [])
        self.assertEqual(found["changed"][1]["users"], [{"path": JOTARO, "kind": "uses"}])
        self.assertEqual(found["user_tests"], [])

    def test_a_changed_test_is_a_test_to_run(self):
        self.assertEqual(self.reach("godot/tests/test_star.gd")["tests"], ["godot/tests/test_star.gd"])

    def test_a_path_the_map_does_not_hold_is_named_apart(self):
        found = self.reach("godot/src/the_world.gd")
        self.assertEqual(found["changed"], [])
        self.assertEqual(found["unmapped"], ["godot/src/the_world.gd"])

    def test_it_reads_as_a_list_of_what_to_check(self):
        text = graph.render_reach(self.reach(STAND, "godot/src/the_world.gd"), "main")
        self.assertEqual(text.splitlines(), [
            "2 files changed since main.",
            STAND,
            "  used by 1: %s*" % STAR,
            "  tests: godot/tests/test_stand.gd",
            "Not in the map (deleted, or not a file it reads): godot/src/the_world.gd",
            "Tests that name the changed files (1): godot/tests/test_stand.gd",
            "Tests that name the files that use them (1): godot/tests/test_star.gd",
            "* extends or implements it. Templates, config and method calls are not links: Grep for those.",
        ])

    def test_nothing_changed_is_one_line(self):
        self.assertEqual(graph.render_reach(self.reach()), "Nothing changed since HEAD.")

    def test_a_file_many_use_names_the_first_and_counts_the_rest(self):
        users = [{"path": "godot/src/stand_%02d.gd" % n, "kind": "uses"} for n in range(11)]
        found = {"changed": [{"path": STAND, "users": users, "tests": []}], "unmapped": [],
                 "tests": [], "user_tests": []}
        text = graph.render_reach(found)
        self.assertIn("used by 11: godot/src/stand_00.gd", text)
        self.assertIn("stand_07.gd and 3 more", text)
        self.assertIn("No test names these files.", text)


class CommandTest(unittest.TestCase):
    def setUp(self):
        self.root = build()
        (self.root / STAND).write_text(FILES[STAND] + "\nfunc muda() -> void:\n\tpass\n", encoding="utf-8")

    def test_graph_changed_lists_what_the_work_in_progress_reaches(self):
        code, out, _err = run(self.root, "graph", "--changed")
        self.assertEqual(code, 0)
        self.assertIn("1 file changed since HEAD.", out)
        self.assertIn("used by 1: %s*" % STAR, out)
        self.assertIn("godot/tests/test_star.gd", out)

    def test_a_bad_base_fails_with_the_reason(self):
        code, _out, err = run(self.root, "graph", "--changed", "part-9")
        self.assertEqual(code, 2)
        self.assertIn("'part-9' is not a commit here", err)

    def test_it_is_one_view_at_a_time(self):
        code, _out, err = run(self.root, "graph", "--changed", "--hubs")
        self.assertEqual(code, 2)
        self.assertIn("--changed", err)

    def test_the_server_tool_says_the_same(self):
        text = tools.changed_text(self.root, GenericAdapter())
        self.assertTrue(text.startswith("1 file changed since HEAD."), text)
        self.assertIn("Tests that name the changed files (1): godot/tests/test_stand.gd", text)
        self.assertEqual(tools.changed_text(self.root, GenericAdapter(), "part-9"), "'part-9' is not a commit here.")

    def test_the_server_tool_reads_the_tests_through_the_index(self):
        self.assertEqual(run(self.root, "update", "--index")[0], 0)
        text = tools.changed_text(self.root, GenericAdapter())
        self.assertIn("Tests that name the files that use them (1): godot/tests/test_star.gd", text)


if __name__ == "__main__":
    unittest.main()
