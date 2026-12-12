import json
import os
import struct
import subprocess
import sys
import unittest

from helpers import ROOT, LibraryCase, history, save, transcript, watch
from rewind_context import mcp
from rewind_context.store import Store


def run(args, stdin: bytes, home):
    env = {**os.environ, "REWIND_HOME": str(home), "PYTHONPATH": str(ROOT / "src")}
    return subprocess.run([sys.executable, "-m", "rewind_context", *args], input=stdin, capture_output=True, env=env, timeout=60)


def frame(message) -> bytes:
    body = json.dumps(message).encode()
    return struct.pack("=I", len(body)) + body


def unframe(data: bytes) -> list:
    out = []
    while data:
        (length,) = struct.unpack("=I", data[:4])
        out.append(json.loads(data[4 : 4 + length]))
        data = data[4 + length :]
    return out


class NativeHost(LibraryCase):
    def setUp(self):
        super().setUp()
        # The host starts a real worker for each record: it must find nothing to do and leave.
        self.configure(fetch_transcripts=False, stay_minutes=0)

    def test_the_browser_protocol_end_to_end(self):
        result = run(["host", "chrome-extension://x/"], frame({"type": "status"}) + frame(watch(title="Baking bread")) + frame({"type": "status"}) + frame({"type": "nonsense"}), self.home)
        self.assertEqual(result.returncode, 0, result.stderr)
        first, saved, second, unknown = unframe(result.stdout)
        self.assertEqual((first["ok"], first["videos"], first["saved"]), (True, 0, 0))
        self.assertEqual(first["accepts"], ["watch", "forget", "save", "share"])
        self.assertEqual(saved, {"ok": True, "video_id": "AAAAAAAAAAA", "new": True})
        self.assertEqual((second["videos"], second["recent"][0]["title"]), (1, "Baking bread"))
        self.assertFalse(unknown["ok"])
        self.assertEqual(Store().video("AAAAAAAAAAA")["watched_seconds"], 40.0)

    def test_a_bad_record_gets_an_error_reply_and_the_host_carries_on(self):
        bad = {"type": "watch", "video": {"id": "nope"}, "session": {"id": "s"}}
        replies = unframe(run(["host"], frame(bad) + frame(watch()), self.home).stdout)
        self.assertFalse(replies[0]["ok"])
        self.assertIn("not a YouTube video id", replies[0]["error"])
        self.assertTrue(replies[1]["ok"])

    def test_forget_from_the_browser(self):
        replies = unframe(run(["host"], frame(watch()) + frame({"type": "forget", "video_id": "AAAAAAAAAAA"}), self.home).stdout)
        self.assertTrue(replies[1]["removed"])
        self.assertEqual(Store().count(), 0)

    def test_several_records_in_one_message(self):
        ops = [history("AAAAAAAAAAA", position=600), {"type": "watch", "video": {"id": "nope"}, "session": {"id": "s"}}, history("BBBBBBBBBBB", position=90), {"type": "status"}]
        (reply,) = unframe(run(["host"], frame({"type": "batch", "ops": ops}), self.home).stdout)
        self.assertEqual((reply["ok"], reply["applied"], len(reply["skipped"])), (True, 2, 2))
        self.assertEqual(sorted(v["id"] for v in Store().list()), ["AAAAAAAAAAA", "BBBBBBBBBBB"])

    def test_the_watch_later_list_arrives_as_saved_videos(self):
        ops = [save("AAAAAAAAAAA", place=1, title="A talk for later"), save("nope"), save("BBBBBBBBBBB", place=2, position=300, duration=1800)]
        batch, single, status = unframe(run(["host"], frame({"type": "batch", "ops": ops}) + frame(save("CCCCCCCCCCC", place=3)) + frame({"type": "status"}), self.home).stdout)
        self.assertEqual((batch["applied"], len(batch["skipped"]), single["new"]), (2, 1, True))
        # They are counted apart, and the popup's list of what was watched stays as it was.
        self.assertEqual((status["videos"], status["saved"], status["pending"], status["recent"]), (3, 3, 3, []))
        self.assertEqual([v["id"] for v in Store().list(saved=True)], ["AAAAAAAAAAA", "BBBBBBBBBBB", "CCCCCCCCCCC"])

    def test_the_hourly_wake_is_answered(self):
        (reply,) = unframe(run(["host"], frame({"type": "wake"}), self.home).stdout)
        self.assertEqual(reply, {"ok": True})

    def test_records_are_queued_for_the_other_machine_only_when_one_is_set(self):
        run(["host"], frame(watch()), self.home)
        self.assertEqual(Store().outbox_size(), 0)
        self.configure(fetch_transcripts=False, stay_minutes=0, forward_command=["false"])
        run(["host"], frame(watch(ranges=[(0, 60)])), self.home)
        self.assertEqual(Store().outbox_size(), 1)


class McpServer(LibraryCase):
    def setUp(self):
        super().setUp()
        self.store.apply(watch(title="Baking bread at home", channel="Kitchen", duration=600))
        lines = [f"Step {i}: knead the dough and wait." for i in range(400)]
        self.store.apply(transcript(lines=lines, meta={"title": "Baking bread at home", "channel": "Kitchen", "duration": 2000, "published": "2025-01-02"}))
        self.store.apply(watch("BBBBBBBBBBB", session="s2", title="No captions here", channel="Quiet"))
        self.store.apply({"type": "transcript", "video_id": "BBBBBBBBBBB", "status": "none", "error": "the video has no captions", "meta": {"description": "Just music."}})

    def talk(self, *messages):
        stdin = "".join(json.dumps(m) + "\n" for m in messages).encode()
        result = run(["mcp"], stdin, self.home)
        self.assertEqual(result.returncode, 0, result.stderr)
        return [json.loads(line) for line in result.stdout.decode().splitlines()]

    def call(self, name, **arguments):
        (reply,) = self.talk({"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": name, "arguments": arguments}})
        return reply["result"]

    def test_handshake(self):
        replies = self.talk(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "ping"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 4, "method": "no/such"},
        )
        self.assertEqual([r["id"] for r in replies], [1, 2, 3, 4])
        init = replies[0]["result"]
        self.assertEqual(init["protocolVersion"], "2025-06-18")
        self.assertEqual(init["serverInfo"]["name"], "rewind")
        self.assertIn("whole transcript", init["instructions"])
        self.assertEqual([t["name"] for t in replies[2]["result"]["tools"]], ["search_watched_videos", "list_watched_videos", "read_video_transcript"])
        self.assertEqual(replies[3]["error"]["code"], -32601)

    def test_an_unknown_protocol_version_gets_one_the_server_speaks(self):
        (reply,) = self.talk({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "1999-01-01"}})
        self.assertIn(reply["result"]["protocolVersion"], mcp.PROTOCOL_VERSIONS)

    def test_search_points_to_the_video_and_says_to_read_it_all(self):
        result = self.call("search_watched_videos", query="knead dough")
        body = result["content"][0]["text"]
        self.assertFalse(result["isError"])
        self.assertIn('1 video matches "knead dough" (best first; 2 videos in the library).', body)
        self.assertIn("id: AAAAAAAAAAA", body)
        self.assertIn("0:40 of 33:20", body)
        self.assertIn("read its whole transcript", body)

    def test_a_video_from_another_device_says_where_the_time_comes_from(self):
        self.store.apply(history("CCCCCCCCCCC", day="2026-03-02", position=1692, title="A phone video", duration=3600))
        self.store.apply(history("DDDDDDDDDDD", day="2026-03-03", position=None, finished=True, title="Watched to the end", duration=720))
        self.store.apply(watch("EEEEEEEEEEE", session="e1", ranges=[(0, 40)], title="Started here", duration=3600))
        self.store.apply(history("EEEEEEEEEEE", day="2026-03-04", position=1800))
        listing = self.call("list_watched_videos")["content"][0]["text"]
        self.assertIn("watched 2026-03-02 (reached 28:12 of 1:00:00, from YouTube's history)", listing)
        self.assertIn("watched 2026-03-03 (reached the end of 12:00, from YouTube's history)", listing)
        self.assertIn("watched 2026-03-01 to 2026-03-04 (0:40 played in the browser; reached 30:00 of 1:00:00 with other devices, from YouTube's history)", listing)
        self.assertIn("The user watched 2026-03-02 (reached 28:12 of 1:00:00, from YouTube's history)", self.call("read_video_transcript", video_id="CCCCCCCCCCC")["content"][0]["text"])

    def test_a_search_with_no_match_says_so(self):
        body = self.call("search_watched_videos", query="volcano")["content"][0]["text"]
        self.assertIn('No video matches "volcano" (2 videos in the library).', body)

    def test_list(self):
        body = self.call("list_watched_videos")["content"][0]["text"]
        self.assertIn("Watched videos 1 to 2 of 2, newest first.", body)
        self.assertIn("transcript: none", body)
        self.assertNotIn("Watch Later", body)

    def test_videos_saved_to_watch_later_are_told_apart_from_watched_ones(self):
        self.store.apply(save("CCCCCCCCCCC", place=1, title="A talk for later", channel="Conference", duration=1800))
        self.store.apply(transcript("CCCCCCCCCCC"))
        self.store.apply(save("DDDDDDDDDDD", place=2, title="Half seen", position=754, duration=2400))
        self.store.apply(save("EEEEEEEEEEE", place=3, title="Seen to the end", finished=True, duration=720))
        since = "seen on the list since 2026-03-10"

        watched = self.call("list_watched_videos")["content"][0]["text"]
        self.assertIn("Watched videos 1 to 2 of 2, newest first.", watched)
        self.assertNotIn("A talk for later", watched)
        self.assertTrue(watched.endswith("Not in this list: 3 videos saved to Watch Later and not watched. list_watched_videos(saved=true) lists them."))

        listing = self.call("list_watched_videos", saved=True)["content"][0]["text"]
        self.assertIn("Videos saved to Watch Later and not watched, 1 to 3 of 3 ", listing)
        self.assertNotIn("Baking bread", listing)
        self.assertIn(f"id: CCCCCCCCCCC · saved to Watch Later, not watched ({since}) · transcript: 19 words", listing)
        self.assertIn(f"id: DDDDDDDDDDD · saved to Watch Later ({since}); no viewing recorded, but YouTube shows it played to 12:34 of 40:00, on a day that is not known · transcript: not fetched yet", listing)
        self.assertIn(f"id: EEEEEEEEEEE · saved to Watch Later ({since}); no viewing recorded, but YouTube shows it played to the end, on a day that is not known", listing)
        self.assertLess(listing.index("CCCCCCCCCCC"), listing.index("DDDDDDDDDDD"))
        self.assertNotIn("Not in this list", listing)
        paged = self.call("list_watched_videos", saved=True, limit=2)["content"][0]["text"]
        self.assertIn("More: list_watched_videos(saved=true, offset=2).", paged)
        self.assertIn("No videos saved to Watch Later match.", self.call("list_watched_videos", saved=True, channel="Kitchen")["content"][0]["text"])

        found = self.call("search_watched_videos", query="knead dough")["content"][0]["text"]
        self.assertIn('2 videos match "knead dough" (best first; 5 videos in the library, 3 of them saved to Watch Later and not watched).', found)
        self.assertIn(f"id: CCCCCCCCCCC · saved to Watch Later, not watched ({since})", found)
        self.assertIn("id: AAAAAAAAAAA · watched 2026-03-01 (0:40 of 33:20)", found)
        # A day asked for is a day watched, which a saved video does not have.
        self.assertNotIn("CCCCCCCCCCC", self.call("search_watched_videos", query="knead dough", after="2026-01-01")["content"][0]["text"])

        body = self.call("read_video_transcript", video_id="CCCCCCCCCCC")["content"][0]["text"]
        self.assertIn(f"The user has this saved to Watch Later, not watched ({since}).\nTranscript (en, captions by the uploader)", body)
        self.assertIn("[0:00] Bread needs flour, water, salt and yeast.", body)

    def test_agents_are_told_what_saved_means(self):
        init, tools = self.talk(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        )
        self.assertIn("never say the user watched it", init["result"]["instructions"])
        listing = next(tool for tool in tools["result"]["tools"] if tool["name"] == "list_watched_videos")
        self.assertEqual(listing["inputSchema"]["properties"]["saved"]["type"], "boolean")

    def test_a_transcript_that_fits_comes_whole(self):
        body = self.call("read_video_transcript", video_id="AAAAAAAAAAA")["content"][0]["text"]
        self.assertIn("# Baking bread at home", body)
        self.assertIn("published 2025-01-02", body)
        self.assertIn("The user watched 2026-03-01 (0:40 of 33:20): 0:00\u20130:40", body)
        self.assertIn("Transcript (en, captions by the uploader)\n", body)
        self.assertNotIn("part 1 of", body)
        self.assertIn("[0:00] Step 0:", body)
        self.assertTrue(body.endswith("Step 399: knead the dough and wait."))

    def test_a_long_transcript_comes_in_parts_that_together_hold_every_line(self):
        os.environ["REWIND_PART_CHARS"] = "3000"
        self.addCleanup(os.environ.pop, "REWIND_PART_CHARS", None)
        first = self.call("read_video_transcript", video_id="https://www.youtube.com/watch?v=AAAAAAAAAAA&t=5s")["content"][0]["text"]
        total = int(first.split("part 1 of ")[1].split(",")[0].split()[0])
        self.assertGreater(total, 3)
        self.assertIn(f'part=2)', first)
        everything = first
        for part in range(2, total + 1):
            everything += self.call("read_video_transcript", video_id="AAAAAAAAAAA", part=part)["content"][0]["text"]
        for i in range(400):
            self.assertIn(f"Step {i}:", everything)
        self.assertIn(f"End of the transcript (part {total} of {total})", everything)
        self.assertTrue(self.call("read_video_transcript", video_id="AAAAAAAAAAA", part=total + 1)["isError"])

    def test_a_video_without_a_transcript_says_why(self):
        body = self.call("read_video_transcript", video_id="BBBBBBBBBBB")["content"][0]["text"]
        self.assertIn("It has no transcript (the video has no captions).", body)
        self.assertIn("Just music.", body)

    def test_mistakes_come_back_as_tool_errors(self):
        self.assertTrue(self.call("read_video_transcript", video_id="ZZZZZZZZZZZ")["isError"])
        self.assertTrue(self.call("search_watched_videos", query="  ")["isError"])
        self.assertTrue(self.call("no_such_tool")["isError"])


if __name__ == "__main__":
    unittest.main()
