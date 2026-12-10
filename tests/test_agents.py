import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from helpers import ROOT

DESKTOP = "Library/Application Support/Claude" if sys.platform == "darwin" else ".config/Claude"


class Connect(unittest.TestCase):
    """Runs the real command with HOME an empty folder and stand-ins for the apps' own commands."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.bin = self.home / "bin"
        self.bin.mkdir()
        self.calls = self.home / "calls"
        self.env = {
            "HOME": str(self.home), "REWIND_HOME": str(self.home / "library"), "PYTHONPATH": str(ROOT / "src"),
            "XDG_CONFIG_HOME": str(self.home / ".config"), "PATH": f"{self.bin}:/usr/bin:/bin",
        }

    def app(self, name: str, says: str = "", code: int = 0):
        path = self.bin / name
        path.write_text(f'#!/bin/sh\necho "{name} $*" >> "{self.calls}"\necho "{says}"\nexit {code}\n')
        path.chmod(path.stat().st_mode | stat.S_IXUSR)

    def run_cli(self, *args):
        result = subprocess.run([sys.executable, "-m", "rewind_context", *args], capture_output=True, text=True, env=self.env, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def called(self):
        return self.calls.read_text().splitlines() if self.calls.exists() else []

    def test_nothing_is_touched_when_no_app_is_there(self):
        out = self.run_cli("connect")
        self.assertIn("No AI app found here", out)
        self.assertIn(" mcp` over stdio", out)
        self.assertFalse((self.home / DESKTOP).exists())

    def test_claude_code_and_codex_are_given_the_server(self):
        self.app("claude")
        self.app("codex")
        out = self.run_cli("connect")
        self.assertIn("Claude Code: connected", out)
        self.assertIn("Codex: connected", out)
        claude, codex = self.called()
        self.assertTrue(claude.startswith("claude mcp add -s user rewind -- "), claude)
        self.assertTrue(claude.endswith(" mcp"), claude)
        self.assertTrue(codex.startswith("codex mcp add rewind -- "), codex)

    def test_an_app_that_already_has_it_counts_as_connected_and_a_failure_is_said(self):
        self.app("claude", says="MCP server rewind already exists in user config", code=1)
        self.app("codex", says="no such command", code=2)
        out = self.run_cli("connect")
        self.assertIn("Claude Code: connected", out)
        self.assertIn("Codex: could not connect: no such command", out)

    def test_the_desktop_app_keeps_its_other_settings(self):
        folder = self.home / DESKTOP
        folder.mkdir(parents=True)
        config = folder / "claude_desktop_config.json"
        config.write_text(json.dumps({"theme": "dark", "mcpServers": {"files": {"command": "files-server"}}}))
        self.assertIn("Claude desktop app: connected (restart the app)", self.run_cli("connect"))
        data = json.loads(config.read_text())
        self.assertEqual(data["theme"], "dark")
        self.assertEqual(data["mcpServers"]["files"], {"command": "files-server"})
        self.assertEqual(data["mcpServers"]["rewind"]["args"][-1], "mcp")
        self.assertTrue(os.path.isabs(data["mcpServers"]["rewind"]["command"]))
        before = config.read_text()
        self.assertIn("Claude desktop app: connected\n", self.run_cli("connect"))
        self.assertEqual(config.read_text(), before)
        self.assertEqual(list(folder.iterdir()), [config])

    def test_a_desktop_app_with_no_settings_file_gets_one_and_a_broken_file_is_left_alone(self):
        folder = self.home / DESKTOP
        folder.mkdir(parents=True)
        config = folder / "claude_desktop_config.json"
        self.run_cli("connect")
        self.assertEqual(list(json.loads(config.read_text())), ["mcpServers"])
        config.write_text("{ not json")
        self.assertIn("left alone", self.run_cli("connect"))
        self.assertEqual(config.read_text(), "{ not json")

    def test_remove_takes_it_out_again(self):
        self.app("claude")
        folder = self.home / DESKTOP
        folder.mkdir(parents=True)
        config = folder / "claude_desktop_config.json"
        config.write_text(json.dumps({"mcpServers": {"files": {"command": "files-server"}}}))
        self.run_cli("connect")
        out = self.run_cli("connect", "--remove")
        self.assertIn("Claude Code: disconnected", out)
        self.assertIn("Claude desktop app: disconnected", out)
        self.assertEqual(self.called()[-1], "claude mcp remove -s user rewind")
        self.assertEqual(json.loads(config.read_text()), {"mcpServers": {"files": {"command": "files-server"}}})
        self.assertIn("Claude desktop app: was not connected", self.run_cli("connect", "--remove"))


if __name__ == "__main__":
    unittest.main()
