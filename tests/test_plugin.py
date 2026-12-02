"""The Claude Code plugin this repository is: its manifest, catalog and wrapper."""
from __future__ import annotations

import json
import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import repobrief  # noqa: E402


def load(rel: str) -> dict:
    return json.loads((ROOT / rel).read_text(encoding="utf-8"))


class PluginTest(unittest.TestCase):
    def test_every_place_that_states_the_version_agrees(self):
        project = re.search(r'^version = "([^"]+)"', (ROOT / "pyproject.toml").read_text(encoding="utf-8"), re.M)
        self.assertEqual(project.group(1), repobrief.__version__)
        self.assertEqual(load(".claude-plugin/plugin.json")["version"], repobrief.__version__)

    def test_the_manifest_points_at_the_shipped_skills(self):
        manifest = load(".claude-plugin/plugin.json")
        for folder in manifest["skills"]:
            self.assertTrue(folder.startswith("./"), folder)
            names = sorted(path.parent.name for path in (ROOT / folder).glob("*/SKILL.md"))
            self.assertEqual(names, ["document", "retrieve"])

    def test_the_server_runs_this_checkout_for_the_project_in_hand(self):
        server = load(".claude-plugin/plugin.json")["mcpServers"]["repo-brief"]
        self.assertEqual(server["env"], {"PYTHONPATH": "${CLAUDE_PLUGIN_ROOT}"})
        self.assertEqual(server["args"][-4:], ["repobrief.cli", "serve", "--root", "${CLAUDE_PROJECT_DIR}"])
        extra = re.search(r'^mcp = \["([^"]+)"\]', (ROOT / "pyproject.toml").read_text(encoding="utf-8"), re.M)
        self.assertIn(extra.group(1), server["args"])

    def test_the_catalog_lists_the_plugin_at_its_root(self):
        catalog = load(".claude-plugin/marketplace.json")
        self.assertEqual(
            [(entry["name"], entry["source"]) for entry in catalog["plugins"]], [("repo-brief", "./")]
        )
        self.assertEqual(load(".claude-plugin/plugin.json")["name"], "repo-brief")

    def test_the_wrapper_runs_the_command_line_from_any_directory(self):
        found = subprocess.run(
            [str(ROOT / "bin" / "repo-brief"), "--help"], cwd="/", capture_output=True, text=True
        )
        self.assertEqual(found.returncode, 0, found.stderr)
        self.assertIn("usage: repo-brief", found.stdout)


if __name__ == "__main__":
    unittest.main()
