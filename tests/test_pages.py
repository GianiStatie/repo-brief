"""Pages: statements tied to their lines, ranked for the questions names do not answer."""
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
from repobrief import checker, cli, kernel, log, pages, render, sources  # noqa: E402
from repobrief.adapters.generic import GenericAdapter  # noqa: E402

BARRIER = "godot/src/abilities/emeraldbarrier.gd"
QUESTION = "what protects Kakyoin from a punch"
PAGE = (
    "# Defending\n"
    "\n"
    "How a Stand user avoids damage.\n"
    "\n"
    "- A wall of emeralds protects Kakyoin from a punch. <!-- source: %s#L4-L6 -->"
    " Every ability waits out a cooldown. <!-- source: godot/src/abilities/base_ability.gd#L5-L7 -->\n"
) % BARRIER


def run(argv):
    out = io.StringIO()
    with redirect_stdout(out), redirect_stderr(out):
        code = cli.main(argv)
    return code, out.getvalue()


class PagesTest(unittest.TestCase):
    def setUp(self):
        for name, value in (
            ("REPO_BRIEF_CONFIG_DIR", tempfile.mkdtemp(prefix="repo-brief-config-")),
            ("REPO_BRIEF_DATA_DIR", tempfile.mkdtemp(prefix="repo-brief-data-")),
            (checker.ENV_COMMAND, None),
            (checker.ENV_AUTO, None),
        ):
            self.addCleanup(os.environ.pop, name, None)
            os.environ.pop(name, None)
            if value:
                os.environ[name] = value
        self.root = build()
        self.adapter = GenericAdapter()
        self.barrier = self.root / BARRIER
        self.page = self.root / pages.DIR / "defending.md"

    def write(self, text=PAGE):
        self.page.parent.mkdir(parents=True, exist_ok=True)
        self.page.write_text(text, encoding="utf-8")
        return pages.update(self.root)

    def context(self, question=QUESTION):
        return kernel.build_context(self.root, self.adapter, question)

    def slow(self):
        self.barrier.write_text(
            self.barrier.read_text(encoding="utf-8").replace("Freezes", "Slows"), encoding="utf-8"
        )

    def test_a_repo_without_pages_has_nothing_to_say(self):
        self.assertEqual(pages.update(self.root), ([], []))
        self.assertEqual(pages.stale(self.root), [])
        self.assertEqual(self.context()["pages"], [])

    def test_update_records_each_statements_lines(self):
        self.page.parent.mkdir(parents=True)
        self.page.write_text(PAGE, encoding="utf-8")
        self.assertIn("pages/defending.md: 2 source comment(s) to record", pages.stale(self.root)[0])
        results, messages = pages.update(self.root)
        self.assertEqual([item["status"] for item in results], [sources.NEW, sources.NEW])
        self.assertEqual(messages, [])
        self.assertEqual(pages.stale(self.root), [])
        self.assertRegex(self.page.read_text(encoding="utf-8"), r"#L4-L6 [0-9a-f]{12} -->")

    def test_a_statement_sends_a_question_to_a_file_that_shares_no_word_with_it(self):
        self.assertNotIn(BARRIER, [item["path"] for item in self.context()["read_plan"]])
        self.write()
        context = self.context()
        self.assertEqual(context["read_plan"][0]["path"], BARRIER)
        said = context["pages"][0]
        self.assertEqual((said["path"], said["start"], said["end"]), (BARRIER, 4, 6))
        self.assertEqual(said["text"], "A wall of emeralds protects Kakyoin from a punch.")
        self.assertIn(
            "  %s:4-6  # A wall of emeralds protects Kakyoin from a punch. (pages/defending)" % BARRIER,
            render.render_brief(context),
        )

    def test_a_page_is_never_a_read_itself(self):
        self.write()
        context = self.context()
        paths = [item["path"] for item in context["read_plan"]] + context["also_matched"]
        self.assertFalse([path for path in paths if path.startswith(".repo-brief")])

    def test_a_long_question_still_matches_a_statement_that_answers_it(self):
        self.write()
        question = (
            "Reshape complet al sectiunii de istoric, cu unificarea afisarii pentru "
            "consistenta cross-channel si template-uri de actiune, plus integrarea cu "
            "sistemul de business one voice si preluarea din CRM. " + QUESTION
        )
        self.assertEqual(self.context(question)["pages"][0]["path"], BARRIER)

    def test_one_shared_word_is_not_a_match(self):
        self.write()
        self.assertEqual(self.context("where does Kakyoin eat cherries")["pages"], [])
        self.assertEqual(len(self.context("Kakyoin")["pages"]), 1)

    def test_a_statement_whose_lines_changed_stops_ranking_until_it_is_confirmed(self):
        self.write()
        self.slow()
        self.assertEqual(self.context()["pages"], [])
        message = pages.stale(self.root)[0]
        self.assertIn("pages/defending.md: the lines behind a statement changed", message)
        self.assertIn("A wall of emeralds", message)
        self.assertIn("`repo-brief pages --confirm`", message)
        self.assertNotIn("cooldown", message)
        results, messages = pages.confirm(self.root)
        self.assertEqual(messages, [])
        self.assertEqual(len(self.context()["pages"]), 1)

    def test_a_source_comment_that_does_not_parse_is_named(self):
        self.page.parent.mkdir(parents=True)
        self.page.write_text("# Defending\n\nSomething. <!-- source: -->\n", encoding="utf-8")
        messages = pages.stale(self.root)
        self.assertIn("pages/defending.md: 1 source comment(s) could not be read", messages[0])
        run(["--root", str(self.root), "init"])
        code, out = run(["--root", str(self.root), "preflight"])
        self.assertIn("warn: pages/defending.md: 1 source comment(s) could not be read", out)

    def test_a_statement_follows_lines_that_moved_before_update_ran(self):
        self.write()
        self.barrier.write_text("# ORA\n# ORA\n" + self.barrier.read_text(encoding="utf-8"), encoding="utf-8")
        said = self.context()["pages"][0]
        self.assertEqual((said["start"], said["end"]), (6, 8))
        self.assertIn("[%s:6-8]" % BARRIER, pages.read(self.root, "defending"))

    def test_a_page_is_read_with_each_statements_lines_beside_it(self):
        self.write()
        text = pages.read(self.root, "defending")
        self.assertIn("protects Kakyoin from a punch. [%s:4-6] Every ability" % BARRIER, text)
        self.assertNotIn("<!--", text)
        self.assertEqual(pages.read(self.root, "../overview"), "")
        self.assertEqual(pages.read(self.root, "stardust"), "")

    def test_the_check_command_rechecks_a_page(self):
        self.write()
        self.slow()
        asked = []

        def ask(root, item):
            asked.append(item["text"])
            return {"verdict": checker.CONTRADICTED, "reason": "it slows"}

        results, messages = pages.check(self.root, ask=ask)
        self.assertEqual(asked, ["A wall of emeralds protects Kakyoin from a punch."])
        self.assertIn("pages/defending.md: the lines behind a statement changed and the recheck did not accept it", messages[0])

    def test_the_command_lists_prints_and_prompts(self):
        code, out = run(["--root", str(self.root), "pages"])
        self.assertIn("no pages in .repo-brief/pages", out)
        self.write()
        code, out = run(["--root", str(self.root), "pages"])
        self.assertIn("defending", out)
        self.assertIn("Defending (", out)
        self.assertIn("2 source comment(s))", out)
        code, out = run(["--root", str(self.root), "pages", "defending"])
        self.assertIn("[%s:4-6]" % BARRIER, out)
        code, out = run(["--root", str(self.root), "pages", "stardust"])
        self.assertEqual(code, 1)
        code, out = run(["--root", str(self.root), "pages", "--prompt"])
        self.assertIn(".repo-brief/pages/", out)
        self.assertIn("<!-- source: path/to/file#L10-L24 -->", out)
        self.assertIn("**build, run and test**", out)
        self.assertIn("Stop at those five", out)
        self.assertIn("`abilities (2 file(s), e.g. godot/src/abilities)`", out)

    def test_the_prompt_lists_the_questions_the_read_plan_missed(self):
        log.enable(self.root)
        log.record_ask(
            self.root, "cine poate folosi abilitatea de inghet", "",
            status="imported", client="claude", source="claude", external_id="q1",
            at="2026-01-01T10:00:00",
            calls=[{"tool": "Read", "input": {"file_path": "docs/decisions/D-002.md"}}],
        )
        log.record_ask(
            self.root, "emerald barrier ability", "",
            status="imported", client="claude", source="claude", external_id="q2",
            at="2026-01-01T11:00:00",
            calls=[{"tool": "Read", "input": {"file_path": BARRIER}}],
        )
        code, out = run(["--root", str(self.root), "pages", "--prompt"])
        self.assertIn("Then write at most 12 further pages", out)
        self.assertIn("These questions were asked about this repository", out)
        self.assertNotIn("Stop at those five", out)
        self.assertIn("cine poate folosi abilitatea de inghet", out)
        self.assertIn("docs/decisions/D-002.md", out)
        self.assertNotIn("emerald barrier ability", out)
        code, out = run(["--root", str(self.root), "pages", "--prompt", "--asked", "0"])
        self.assertNotIn("cine poate folosi", out)

    def test_update_and_preflight_name_a_statement_to_recheck_and_do_not_fail(self):
        run(["--root", str(self.root), "init"])
        self.page.parent.mkdir(parents=True, exist_ok=True)
        self.page.write_text(PAGE, encoding="utf-8")
        code, out = run(["--root", str(self.root), "update"])
        self.assertIn("pages: 2 source comment(s) in 1 page(s)", out)
        passed, before = run(["--root", str(self.root), "preflight"])
        self.assertNotIn("pages/", before)
        self.slow()
        code, out = run(["--root", str(self.root), "update"])
        self.assertIn("warn: pages/defending.md: the lines behind a statement changed", out)
        code, after = run(["--root", str(self.root), "preflight"])
        self.assertIn("warn: pages/defending.md: the lines behind a statement changed", after)
        self.assertEqual(code, passed)
        code, out = run(["--root", str(self.root), "pages", "--confirm"])
        self.assertIn("pages: 1 statement(s) confirmed", out)


if __name__ == "__main__":
    unittest.main()
