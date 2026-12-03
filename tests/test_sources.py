"""Source comments: recorded once, followed when the lines move, named when they change."""
from __future__ import annotations

import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fixture import build  # noqa: E402
from repobrief import checker, cli, overview, sources  # noqa: E402
from repobrief.adapters.generic import GenericAdapter  # noqa: E402

STAND = (
    "class_name StarPlatinum\n"
    "extends Stand\n"
    "\n"
    "const RANGE_METERS = 2\n"
    "const TIME_STOP_SECONDS = 5\n"
    "\n"
    "func ora() -> void:\n"
    "\tpass\n"
)
WRITTEN = "Star Platinum stops time for five seconds. <!-- source: stand.gd#L4-L5 -->"


class SourcesTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.stand = self.root / "stand.gd"
        self.stand.write_text(STAND, encoding="utf-8")
        self.recorded, results = sources.refresh(self.root, WRITTEN)
        self.assertEqual([item["status"] for item in results], [sources.NEW])

    def statuses(self, text=None):
        _text, results = sources.refresh(self.root, text or self.recorded)
        return [item["status"] for item in results]

    def test_a_new_comment_gets_its_hash_and_then_reads_current(self):
        self.assertRegex(self.recorded, r"<!-- source: stand\.gd#L4-L5 [0-9a-f]{12} -->")
        self.assertEqual(self.statuses(), [sources.CURRENT])
        self.assertEqual(sources.problems(sources.refresh(self.root, self.recorded)[1]), [])

    def test_lines_that_moved_are_followed(self):
        self.stand.write_text("# Jotaro's Stand\n# Part 3\n" + STAND, encoding="utf-8")
        text, results = sources.refresh(self.root, self.recorded)
        self.assertEqual(results[0]["status"], sources.MOVED)
        self.assertIn("stand.gd#L6-L7", text)
        self.assertEqual(self.statuses(text), [sources.CURRENT])

    def test_a_reindent_is_not_a_change(self):
        self.stand.write_text(STAND.replace("const RANGE_METERS = 2", "\tconst RANGE_METERS  =  2"), encoding="utf-8")
        self.assertEqual(self.statuses(), [sources.CURRENT])

    def test_changed_lines_are_named_and_the_comment_is_kept(self):
        self.stand.write_text(STAND.replace("SECONDS = 5", "SECONDS = 9"), encoding="utf-8")
        text, results = sources.refresh(self.root, self.recorded)
        self.assertEqual(results[0]["status"], sources.CHANGED)
        self.assertEqual(text, self.recorded)
        message = sources.problems(results)[0]
        self.assertIn("stand.gd#L4-L5", message)
        self.assertIn("Star Platinum stops time", message)

    def test_an_edit_elsewhere_in_the_file_is_not_a_change(self):
        self.stand.write_text(STAND.replace("pass", "print('ora')"), encoding="utf-8")
        self.assertEqual(self.statuses(), [sources.CURRENT])

    def test_the_nearest_of_two_identical_runs_is_followed(self):
        self.stand.write_text("# The World\n" + STAND + STAND, encoding="utf-8")
        text, _results = sources.refresh(self.root, self.recorded)
        self.assertIn("stand.gd#L5-L6", text)

    def test_a_whole_file_is_one_source(self):
        text, _results = sources.refresh(self.root, "Jotaro's Stand. <!-- source: stand.gd -->")
        self.assertEqual(self.statuses(text), [sources.CURRENT])
        self.stand.write_text(STAND + "# ora\n", encoding="utf-8")
        self.assertEqual(self.statuses(text), [sources.CHANGED])

    def test_a_source_that_is_not_there_is_missing(self):
        for comment in (
            "<!-- source: the_world.gd#L1-L2 -->",
            "<!-- source: stand.gd#L90-L99 -->",
            "<!-- source: stand.gd#L5-L4 -->",
            "<!-- source: ../stand.gd#L1-L2 -->",
            "<!-- source: %s#L1-L2 -->" % self.stand,
        ):
            self.assertEqual(self.statuses(comment), [sources.MISSING], comment)
        self.stand.unlink()
        self.assertEqual(self.statuses(), [sources.MISSING])

    def test_a_recheck_that_says_yes_records_the_changed_lines_again(self):
        self.stand.write_text(STAND.replace("SECONDS = 5", "SECONDS = 9"), encoding="utf-8")
        text, results = sources.refresh(self.root, self.recorded, lambda item: True)
        self.assertEqual(results[0]["status"], sources.CONFIRMED)
        self.assertNotEqual(text, self.recorded)
        self.assertEqual(self.statuses(text), [sources.CURRENT])

    def test_a_recheck_can_name_other_lines(self):
        self.stand.write_text(STAND.replace("SECONDS = 5", "SECONDS = 9"), encoding="utf-8")
        text, results = sources.refresh(self.root, self.recorded, lambda item: (5, 5))
        self.assertEqual(results[0]["ref"], "stand.gd#L5-L5")
        self.assertIn("stand.gd#L5-L5", text)
        text, results = sources.refresh(self.root, self.recorded, lambda item: (90, 99))
        self.assertEqual(results[0]["status"], sources.CHANGED)
        self.assertEqual(text, self.recorded)

    def test_a_recheck_is_asked_only_about_changed_lines_unless_told_every(self):
        asked = []
        sources.refresh(self.root, self.recorded, asked.append)
        self.assertEqual(asked, [])

        def refuse(item):
            item["reason"] = "contradicted: it is two meters"
            asked.append(item)

        text, results = sources.refresh(self.root, self.recorded, refuse, every=True)
        self.assertEqual(len(asked), 1)
        self.assertEqual(text, self.recorded)
        self.assertIn("did not accept a statement", sources.problems(results)[0])

    def test_a_comment_is_about_the_text_since_the_one_before(self):
        text = (
            "- Star Platinum is fast. <!-- source: stand.gd#L1-L2 --> It stops time. "
            "<!-- source: stand.gd#L5-L5 --><!-- source: stand.gd#L4-L4 --> ORA."
        )
        _text, results = sources.refresh(self.root, text)
        self.assertEqual(
            [item["text"] for item in results],
            ["Star Platinum is fast.", "It stops time.", "It stops time."],
        )
        self.assertEqual(sources.strip(text), "- Star Platinum is fast. It stops time. ORA.")

    def test_a_path_with_a_space_can_be_cited(self):
        path = self.root / "space dir" / "stand.gd"
        path.parent.mkdir()
        path.write_text(STAND, encoding="utf-8")
        text = "Its range is two meters. <!-- source: space dir/stand.gd#L4-L4 -->"
        recorded, results = sources.refresh(self.root, text)
        self.assertEqual([item["status"] for item in results], [sources.NEW])
        self.assertRegex(recorded, r"space dir/stand\.gd#L4-L4 [0-9a-f]{12} -->")
        self.assertEqual(sources.refresh(self.root, recorded)[1][0]["status"], sources.CURRENT)

    def test_a_comment_that_does_not_parse_is_named(self):
        text = "Something. <!-- source: --> <!-- source: stand.gd#L1-L2 -->"
        self.assertEqual(sources.unreadable(text), 1)
        _recorded, results = sources.refresh(self.root, text)
        self.assertEqual(len(results), 1)
        broken = text.replace("<!-- source: stand.gd#L1-L2 -->", "")
        self.assertEqual(sources.unreadable(broken), 1)

    def test_a_comment_before_any_text_is_about_the_whole_line(self):
        _text, results = sources.refresh(self.root, "<!-- source: stand.gd#L1-L2 --> Jotaro's Stand.")
        self.assertEqual(results[0]["text"], "Jotaro's Stand.")
        self.assertEqual(sources.strip("<!-- source: stand.gd -->  Jotaro's Stand."), "Jotaro's Stand.")

    def test_only_the_statement_whose_lines_changed_is_named(self):
        text = "Its range is two meters. <!-- source: stand.gd#L4-L4 --> It stops time. <!-- source: stand.gd#L5-L5 -->"
        recorded, _results = sources.refresh(self.root, text)
        self.stand.write_text(STAND.replace("SECONDS = 5", "SECONDS = 9"), encoding="utf-8")
        asked = []
        _text, results = sources.refresh(self.root, recorded, asked.append)
        self.assertEqual([item["text"] for item in asked], ["It stops time."])
        message = sources.problems(results)[0]
        self.assertIn("It stops time.", message)
        self.assertNotIn("two meters", message)

    def test_strip_leaves_the_text_an_agent_reads(self):
        text = "Stands:\n- Star Platinum. <!-- source: stand.gd#L1-L2 0123456789ab -->\n<!-- source: stand.gd -->\n- The World."
        self.assertEqual(sources.strip(text), "Stands:\n- Star Platinum.\n- The World.")


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = cli.main(argv)
    return code, out.getvalue() + err.getvalue()


class Reply:
    returncode = 0

    def __init__(self, stdout):
        self.stdout = stdout


class CheckerTest(unittest.TestCase):
    def setUp(self):
        for name, value in (
            ("REPO_BRIEF_CONFIG_DIR", tempfile.mkdtemp(prefix="repo-brief-config-")),
            (checker.ENV_COMMAND, None),
            (checker.ENV_AUTO, None),
        ):
            self.addCleanup(os.environ.pop, name, None)
            os.environ.pop(name, None)
            if value:
                os.environ[name] = value
        self.root = Path(tempfile.mkdtemp())
        (self.root / "stand.gd").write_text(STAND, encoding="utf-8")
        self.item = {"path": "stand.gd", "start": 4, "end": 5, "text": "Star Platinum stops time."}

    def test_nothing_is_set_until_someone_sets_it(self):
        self.assertEqual(checker.command(), [])
        self.assertFalse(checker.auto())
        self.assertEqual(checker.ask(self.root, self.item)["verdict"], checker.FAILED)
        checker.set_command("speedwagon --print")
        checker.set_auto(True)
        self.assertEqual(checker.command(), ["speedwagon", "--print"])
        self.assertTrue(checker.auto())
        os.environ[checker.ENV_AUTO] = "0"
        self.assertFalse(checker.auto())
        checker.set_command("")
        self.assertEqual(checker.command(), [])

    def test_the_last_verdict_line_is_the_answer(self):
        self.assertEqual(
            checker.parse("Let me look.\nUNCLEAR at first.\n**SUPPORTED L4-L5**\n"),
            {"verdict": checker.SUPPORTED, "reason": "", "range": (4, 5)},
        )
        self.assertEqual(
            checker.parse("contradicted: it stops time for nine seconds"),
            {"verdict": checker.CONTRADICTED, "reason": "it stops time for nine seconds"},
        )
        self.assertEqual(checker.parse("Yare yare daze.")["verdict"], checker.FAILED)

    def test_the_command_gets_the_statement_and_numbered_lines(self):
        checker.set_command("speedwagon --print")
        seen = {}

        def runner(args, **kwargs):
            seen.update(kwargs, args=args)
            return Reply("SUPPORTED L5-L5")

        answer = checker.ask(self.root, self.item, runner)
        self.assertEqual(answer["range"], (5, 5))
        self.assertEqual(seen["args"], ["speedwagon", "--print"])
        self.assertIn("Star Platinum stops time.", seen["input"])
        self.assertIn("5: const TIME_STOP_SECONDS = 5", seen["input"])

    def test_a_command_that_cannot_run_is_a_failed_verdict(self):
        checker.set_command("no-such-stand-user-command")
        self.assertEqual(checker.ask(self.root, self.item)["verdict"], checker.FAILED)


class OverviewSourcesTest(unittest.TestCase):
    def setUp(self):
        for name, value in (
            ("REPO_BRIEF_CONFIG_DIR", tempfile.mkdtemp(prefix="repo-brief-config-")),
            (checker.ENV_COMMAND, None),
            (checker.ENV_AUTO, None),
        ):
            self.addCleanup(os.environ.pop, name, None)
            os.environ.pop(name, None)
            if value:
                os.environ[name] = value
        self.root = build()
        self.adapter = GenericAdapter()
        self.barrier = self.root / "godot/src/abilities/emeraldbarrier.gd"
        self.write()
        path = self.root / overview.OVERVIEW
        written = "%s\nThe barrier freezes its target. <!-- source: godot/src/abilities/emeraldbarrier.gd#L4-L6 -->\n%s" % (
            overview.WRITTEN_START, overview.WRITTEN_END
        )
        path.write_text(path.read_text(encoding="utf-8").replace(overview.PLACEHOLDER, written), encoding="utf-8")

    def write(self):
        detected = self.adapter.detected(self.root)
        return overview.write(self.root, self.adapter, detected, self.adapter.units(self.root))

    def test_update_records_the_source_and_agents_never_see_it(self):
        self.assertEqual(len(overview.stale(self.root)), 1)
        self.write()
        self.assertEqual(overview.stale(self.root), [])
        self.assertRegex((self.root / overview.OVERVIEW).read_text(encoding="utf-8"), r"#L4-L6 [0-9a-f]{12} -->")
        self.assertEqual(overview.written(self.root), "The barrier freezes its target.")

    def test_preflight_warns_when_the_lines_changed_and_does_not_fail(self):
        run(["--root", str(self.root), "init"])
        passed, before = run(["--root", str(self.root), "preflight"])
        self.assertNotIn("overview:", before)
        self.barrier.write_text(
            self.barrier.read_text(encoding="utf-8").replace("Freezes", "Slows"), encoding="utf-8"
        )
        run(["--root", str(self.root), "update"])
        code, after = run(["--root", str(self.root), "preflight"])
        self.assertIn("warn: overview: the lines behind a statement changed", after)
        self.assertIn("The barrier freezes its target.", after)
        self.assertEqual(code, passed)

    def change(self):
        self.write()
        self.barrier.write_text(
            self.barrier.read_text(encoding="utf-8").replace("Freezes", "Slows"), encoding="utf-8"
        )
        self.assertEqual(len(overview.stale(self.root)), 1)

    def script(self, reply):
        path = self.root.parent / ("%s-checker.py" % self.root.name)
        path.write_text("import sys\nsys.stdin.read()\nprint(%r)\n" % reply, encoding="utf-8")
        self.addCleanup(path.unlink)
        return '"%s" "%s"' % (sys.executable, path)

    def test_confirm_records_the_changed_lines_again(self):
        self.change()
        code, out = run(["--root", str(self.root), "overview", "--confirm", "docs/index.md"])
        self.assertIn("0 statement(s) confirmed", out)
        self.assertEqual(len(overview.stale(self.root)), 1)
        code, out = run(["--root", str(self.root), "overview", "--confirm"])
        self.assertEqual(code, 0)
        self.assertIn("1 statement(s) confirmed", out)
        self.assertEqual(overview.stale(self.root), [])

    def test_check_needs_a_command(self):
        self.change()
        code, out = run(["--root", str(self.root), "overview", "--check"])
        self.assertEqual(code, 1)
        self.assertIn("no check command", out)

    def test_check_confirms_what_the_command_supports(self):
        self.change()
        run(["--root", str(self.root), "overview", "--checker", self.script("SUPPORTED L5-L6")])
        code, out = run(["--root", str(self.root), "overview", "--check"])
        self.assertEqual(code, 0, out)
        self.assertIn("1 statement(s) confirmed", out)
        self.assertEqual(overview.stale(self.root), [])
        self.assertIn("emeraldbarrier.gd#L5-L6", (self.root / overview.OVERVIEW).read_text(encoding="utf-8"))

    def test_check_leaves_what_the_command_contradicts(self):
        self.change()
        run(["--root", str(self.root), "overview", "--checker", self.script("CONTRADICTED: it slows")])
        code, out = run(["--root", str(self.root), "overview", "--check"])
        self.assertEqual(code, 1)
        self.assertIn("contradicted: it slows", out)
        self.assertEqual(len(overview.stale(self.root)), 1)

    def test_update_asks_by_itself_only_when_told_to(self):
        run(["--root", str(self.root), "init"])
        self.change()
        run(["--root", str(self.root), "overview", "--checker", self.script("SUPPORTED")])
        _code, out = run(["--root", str(self.root), "update"])
        self.assertIn("the lines behind a statement changed", out)
        run(["--root", str(self.root), "overview", "--auto-confirm", "on"])
        _code, out = run(["--root", str(self.root), "update"])
        self.assertIn("1 statement(s) confirmed", out)
        self.assertNotIn("warn: overview", out)
        self.assertEqual(overview.stale(self.root), [])

    def test_the_prompt_asks_for_the_comment(self):
        self.assertIn("<!-- source: ", overview.PROMPT)


if __name__ == "__main__":
    unittest.main()
