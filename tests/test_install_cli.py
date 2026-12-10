import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from helpers import ROOT


class Install(unittest.TestCase):
    """Runs the real command with HOME pointed at an empty folder."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.env = {**os.environ, "HOME": str(self.home), "REWIND_HOME": str(self.home / "library"), "PYTHONPATH": str(ROOT / "src"), "XDG_CONFIG_HOME": str(self.home / ".config")}

    def run_cli(self, *args, stdin=None):
        return subprocess.run([sys.executable, "-m", "rewind_context", *args], capture_output=True, text=True, env=self.env, input=stdin, timeout=60)

    @unittest.skipUnless(sys.platform.startswith("linux"), "paths below are the Linux ones")
    def test_install_writes_a_manifest_per_browser_and_a_working_launcher(self):
        (self.home / ".mozilla").mkdir()
        result = self.run_cli("install", "--chrome-id", "abcdefghijklmnopabcdefghijklmnop", "--browser", "firefox", "--browser", "chrome")
        self.assertEqual(result.returncode, 0, result.stderr)
        firefox = json.loads((self.home / ".mozilla/native-messaging-hosts/rewind_host.json").read_text())
        chrome = json.loads((self.home / ".config/google-chrome/NativeMessagingHosts/rewind_host.json").read_text())
        self.assertEqual((firefox["name"], firefox["type"], firefox["allowed_extensions"]), ("rewind_host", "stdio", ["rewind@rewind-context"]))
        self.assertEqual(chrome["allowed_origins"], ["chrome-extension://oenikkjmheadcfikocadbmhebghejcdo/", "chrome-extension://abcdefghijklmnopabcdefghijklmnop/"])
        self.assertNotIn("allowed_origins", firefox)
        launcher = Path(firefox["path"])
        self.assertTrue(os.access(launcher, os.X_OK))
        # The launcher must work from a bare environment, as a browser starts it.
        import struct
        body = json.dumps({"type": "status"}).encode()
        bare = {"HOME": str(self.home), "REWIND_HOME": self.env["REWIND_HOME"], "PATH": "/usr/bin:/bin"}
        reply = subprocess.run([str(launcher), "x"], input=struct.pack("=I", len(body)) + body, capture_output=True, env=bare, timeout=60)
        self.assertEqual(json.loads(reply.stdout[4:])["ok"], True, reply.stderr)

    @unittest.skipUnless(sys.platform.startswith("linux"), "paths below are the Linux ones")
    def test_only_browsers_that_are_there_get_a_manifest_and_uninstall_removes_them(self):
        (self.home / ".mozilla/firefox").mkdir(parents=True)
        (self.home / ".mozilla/firefox/profiles.ini").write_text("[Profile0]\n")
        # Another program's manifest folder for a browser that was never run is not that browser.
        (self.home / ".config/google-chrome/NativeMessagingHosts").mkdir(parents=True)
        self.assertEqual(self.run_cli("install").stdout, "Browsers connected: firefox\n")
        self.assertFalse((self.home / ".config/google-chrome/NativeMessagingHosts/rewind_host.json").exists())
        self.assertIn("firefox", self.run_cli("status").stdout)
        self.run_cli("uninstall")
        self.assertFalse((self.home / ".mozilla/native-messaging-hosts/rewind_host.json").exists())
        self.assertIn("none (run: rewind install)", self.run_cli("status").stdout)

    def test_the_command_line_reads_the_library(self):
        watch = {"type": "watch", "video": {"id": "AAAAAAAAAAA", "title": "Baking bread", "channel": "Kitchen", "duration": 600}, "session": {"id": "s1", "ranges": [[0, 45]]}}
        text = {"type": "transcript", "video_id": "AAAAAAAAAAA", "status": "ok", "lang": "en", "kind": "auto", "segments": [[0, 5, "Knead the dough for ten minutes."]]}
        result = self.run_cli("ingest", stdin=json.dumps(watch) + "\n" + json.dumps(text) + "\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Baking bread", self.run_cli("list").stdout)
        self.assertIn("id: AAAAAAAAAAA", self.run_cli("search", "knead", "dough").stdout)
        self.assertIn("[0:00] Knead the dough for ten minutes.", self.run_cli("show", "AAAAAAAAAAA").stdout)
        self.assertEqual(json.loads(self.run_cli("status", "--json").stdout)["with_transcript"], 1)
        self.assertIn("forgot AAAAAAAAAAA", self.run_cli("forget", "https://youtu.be/AAAAAAAAAAA").stdout)
        self.assertEqual(self.run_cli("list").stdout, "")

    def test_videos_saved_to_watch_later_have_their_own_list(self):
        watch = {"type": "watch", "video": {"id": "AAAAAAAAAAA", "title": "Baking bread", "duration": 600}, "session": {"id": "s1", "ranges": [[0, 45]]}}
        later = {"type": "save", "video": {"id": "BBBBBBBBBBB", "title": "A talk for later", "channel": "Conference", "duration": 1800}, "at": "2026-03-10T18:00:00Z", "place": 1}
        begun = {"type": "save", "video": {"id": "CCCCCCCCCCC", "title": "Half seen", "duration": 2400}, "at": "2026-03-10T18:00:00Z", "place": 2, "position": 754}
        self.run_cli("config", "fetch_transcripts", "false")
        result = self.run_cli("ingest", stdin="".join(json.dumps(op) + "\n" for op in (watch, later, begun)))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([line.split()[1] for line in self.run_cli("list").stdout.splitlines()], ["AAAAAAAAAAA"])
        saved = self.run_cli("list", "--saved").stdout.splitlines()
        self.assertEqual([line.split()[1] for line in saved], ["BBBBBBBBBBB", "CCCCCCCCCCC"])
        self.assertRegex(saved[0], r"^2026-03-10  BBBBBBBBBBB  …\s+saved/30:00  A talk for later  \[Conference\]$")
        self.assertRegex(saved[1], r"^2026-03-10  CCCCCCCCCCC  …\s+~12:34/40:00  Half seen$")
        status = self.run_cli("status").stdout
        self.assertRegex(status, r"Videos:\s+1 \(0:45 watched\)")
        self.assertRegex(status, r"Watch Later:\s+2 saved, not watched")
        self.assertEqual(json.loads(self.run_cli("status", "--json").stdout)["saved"], 2)
        self.assertIn("forgot BBBBBBBBBBB", self.run_cli("forget", "BBBBBBBBBBB").stdout)
        self.assertEqual(len(self.run_cli("list", "--saved").stdout.splitlines()), 1)

    def test_status_says_when_youtube_is_refusing_and_a_retry_lifts_it(self):
        from rewind_context.store import Store

        self.run_cli("config", "stay_minutes", "0")
        store = Store(self.home / "library" / "rewind.db")
        store.hold_fetching(60)
        store.close()
        self.assertRegex(self.run_cli("status").stdout, r"Captions:\s+YouTube is refusing this address; trying again in (59|60) min")
        result = self.run_cli("fetch", "--retry")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("refusing", self.run_cli("status").stdout)

    def test_a_retry_tries_the_waiting_ones_now(self):
        from rewind_context.store import Store

        self.run_cli("config", "stay_minutes", "0")
        self.run_cli("config", "fetch_transcripts", "false")  # this test asks YouTube nothing
        store = Store(self.home / "library" / "rewind.db")
        for video_id in ("AAAAAAAAAAA", "BBBBBBBBBBB", "CCCCCCCCCCC"):
            store.apply({"type": "watch", "video": {"id": video_id}, "session": {"id": "s-" + video_id, "ranges": [[0, 40]]}})
        # One failed a moment ago and waits for its next try, one has no captions, one was never tried.
        store.apply({"type": "transcript", "video_id": "AAAAAAAAAAA", "status": "pending", "error": "timed out", "attempts": 3, "next_at": "2099-01-01T00:00:00Z"})
        store.apply({"type": "transcript", "video_id": "BBBBBBBBBBB", "status": "none", "error": "the video has no captions"})
        self.assertEqual(store.due_transcripts(), ["CCCCCCCCCCC"])
        store.close()
        result = self.run_cli("fetch", "--retry")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("2 videos queued again", result.stdout)
        store = Store(self.home / "library" / "rewind.db")
        self.assertEqual(sorted(store.due_transcripts()), ["AAAAAAAAAAA", "BBBBBBBBBBB", "CCCCCCCCCCC"])
        self.assertEqual(store.video("AAAAAAAAAAA")["transcript_attempts"], 3)  # the next failure waits longer, as before
        store.apply({"type": "transcript", "video_id": "AAAAAAAAAAA", "status": "pending", "error": "timed out", "attempts": 4, "next_at": "2099-01-01T00:00:00Z"})
        store.close()
        self.assertIn("1 video queued again", self.run_cli("fetch", "--retry", "AAAAAAAAAAA").stdout)
        self.assertIn("0 videos queued again", self.run_cli("fetch", "--retry", "AAAAAAAAAAA").stdout)

    def test_fetch_again_with_no_stored_captions_fetches_nothing(self):
        result = self.run_cli("fetch", "--again")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("fetching 0 stored transcripts again", result.stderr)
        self.assertIn("0 replaced", result.stdout)

    def test_settings(self):
        self.assertEqual(self.run_cli("config", "transcribe", "local").stdout.strip(), 'transcribe = "local"')
        self.assertEqual(self.run_cli("config", "transcribe").stdout.strip(), '"local"')
        self.assertEqual(self.run_cli("config", "forward_command", '["ssh", "box", "rewind", "ingest"]').returncode, 0)
        stored = json.loads((self.home / "library" / "config.json").read_text())
        self.assertEqual(stored, {"transcribe": "local", "forward_command": ["ssh", "box", "rewind", "ingest"]})
        self.assertEqual(self.run_cli("config", "no_such_setting", "1").returncode, 1)


if __name__ == "__main__":
    unittest.main()
