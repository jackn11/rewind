"""Instagram reels the user sent to themselves: the record the extension sends, how agents see
them, and how their transcripts are made. Every reel, account and link here is invented."""
import json
import tempfile
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread
from unittest import mock

from helpers import LibraryCase, transcript, watch
from rewind_context import fetch, host, instagram, mcp, transcribe, worker
from rewind_context.store import RELINKS_AT_MOST, RETRY_MINUTES, StoreError, video_url

REEL = "ig:Cabc123XYZ_"


def share(video_id=REEL, message="m1", at="2026-12-10T08:00:00Z", media_url="https://cdn.test/reel.mp4", **video):
    details = {"title": "How to fold a fitted sheet", "channel": "Tidy Home (@tidyhome)", "duration": 42.5,
               "description": "How to fold a fitted sheet in three moves.\n\nAudio: A song by A singer"}
    details.update(video)
    return {"type": "share", "video": {"id": video_id, **details}, "at": at, "message_id": message, "media_url": media_url,
            "client": {"browser": "firefox", "extension": "0.1.4", "tz": "America/Los_Angeles"}}


class Sharing(LibraryCase):
    def test_a_reel_sent_to_oneself_is_kept_as_seen_with_its_details(self):
        self.store.apply(share())
        video = self.store.video(REEL)
        self.assertEqual((video["title"], video["channel"], video["duration"], video["kind"]), ("How to fold a fitted sheet", "Tidy Home (@tidyhome)", 42.5, "reel"))
        self.assertIn("three moves", video["description"])
        self.assertEqual((video["shared_at"], video["shared_day"]), ("2026-12-10T08:00:00Z", "2026-12-10"))
        self.assertEqual((video["last_watched_at"], video["watched_seconds"]), ("2026-12-10T08:00:00Z", 0.0))
        self.assertEqual(video["transcript_status"], "pending")
        self.assertEqual(video["media_url"], "https://cdn.test/reel.mp4")
        self.assertEqual(video["url"], "https://www.instagram.com/reel/Cabc123XYZ_/")
        self.assertEqual(video["platform"], "instagram")
        self.assertEqual([v["id"] for v in self.store.list()], [REEL])
        self.assertEqual(self.store.stats()["reels"], 1)

    def test_the_same_message_twice_changes_nothing_and_a_second_message_is_a_second_sending(self):
        self.store.apply(share())
        self.store.apply(share())
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0], 1)
        self.store.apply(share(message="m2", at="2026-12-11T09:00:00Z"))
        video = self.store.video(REEL)
        self.assertEqual((video["shared_at"], video["last_watched_at"]), ("2026-12-10T08:00:00Z", "2026-12-11T09:00:00Z"))

    def test_the_day_is_the_day_where_it_was_sent(self):
        self.store.apply(share(at="2026-12-10T05:30:00Z"))  # still 9 December in California
        self.assertEqual(self.store.video(REEL)["shared_day"], "2026-12-09")

    def test_a_reel_and_a_youtube_video_with_the_same_code_are_two_videos(self):
        self.store.apply(share(video_id="ig:AAAAAAAAAAA"))
        self.store.apply(watch("AAAAAAAAAAA", title="A YouTube video"))
        self.assertEqual(self.store.count(), 2)
        self.assertEqual(video_url("AAAAAAAAAAA", 30), "https://www.youtube.com/watch?v=AAAAAAAAAAA&t=30s")
        self.assertEqual(video_url("ig:AAAAAAAAAAA", 30), "https://www.instagram.com/reel/AAAAAAAAAAA/")

    def test_only_a_secure_link_to_the_video_is_kept(self):
        self.store.apply(share(media_url="http://cdn.test/reel.mp4"))
        self.assertIsNone(self.store.video(REEL)["media_url"])

    def test_records_that_are_not_a_reel_are_refused(self):
        for bad in (share(video_id="AAAAAAAAAAA"), share(message=""), share(at=None), share(video_id="ig:no spaces")):
            with self.assertRaises(StoreError):
                self.store.apply(bad)

    def test_a_forgotten_reel_comes_back_only_when_it_is_sent_again(self):
        self.store.apply(share())
        self.store.apply({"type": "forget", "video_id": REEL, "at": "2026-12-10T12:00:00Z"})
        self.assertEqual(self.store.apply(share())["ignored"], "forgotten")
        self.assertIsNone(self.store.video(REEL))
        self.store.apply(share(message="m2", at="2026-12-11T09:00:00Z"))
        self.assertIsNotNone(self.store.video(REEL))

    def test_a_fresh_link_puts_a_failed_reel_back_in_line(self):
        self.store.apply(share())
        self.store.apply({"type": "transcript", "video_id": REEL, "status": "error", "error": "the link to the reel's video has expired (HTTP 403)", "attempts": 9})
        self.assertEqual(self.store.needs_media_url(), [REEL])
        self.store.apply(share(media_url="https://cdn.test/fresh.mp4"))
        video = self.store.video(REEL)
        # One more try with the fresh link.
        self.assertEqual((video["transcript_status"], video["transcript_attempts"], video["media_url"]), ("pending", len(RETRY_MINUTES) - 1, "https://cdn.test/fresh.mp4"))
        self.assertIn(REEL, self.store.due_transcripts())
        self.assertEqual(self.store.needs_media_url(), [])

    def test_only_an_expired_link_is_asked_for_again_and_only_a_few_times(self):
        self.store.apply(share())
        self.store.apply({"type": "transcript", "video_id": REEL, "status": "error", "error": "the speech model failed", "attempts": 9})
        self.assertEqual(self.store.needs_media_url(), [])
        self.store.apply(share(media_url="https://cdn.test/other.mp4"))
        self.assertEqual(self.store.video(REEL)["transcript_status"], "error")
        for n in range(RELINKS_AT_MOST):
            self.store.apply({"type": "transcript", "video_id": REEL, "status": "error", "error": "the link to the reel's video has expired (HTTP 403)", "attempts": 9})
            self.assertEqual(self.store.needs_media_url(), [REEL])
            self.store.apply(share(media_url=f"https://cdn.test/fresh{n}.mp4"))
        self.store.apply({"type": "transcript", "video_id": REEL, "status": "error", "error": "the link to the reel's video has expired (HTTP 403)", "attempts": 9})
        self.assertEqual(self.store.needs_media_url(), [])

    def test_a_transcript_does_not_take_the_place_of_the_reels_caption(self):
        self.store.apply(share())
        self.store.apply(transcript(REEL, kind="speech-model", source="mlx-whisper test"))
        self.assertIn("three moves", self.store.video(REEL)["description"])
        found = self.store.search("fitted sheet")
        self.assertEqual([v["id"] for v in found], [REEL])
        self.assertEqual([v["id"] for v in self.store.search("Knead the dough")], [REEL])


class Agents(LibraryCase):
    def test_agents_are_told_it_was_sent_on_instagram_and_how_much_was_watched_is_not_known(self):
        self.store.apply(share())
        self.store.apply(transcript(REEL, kind="speech-model", source="mlx-whisper test"))
        listed = mcp.format_list(self.store, {})
        self.assertIn(f"id: {REEL}", listed)
        self.assertIn("sent to themselves on Instagram 2026-12-10 (they saw it, but how much of it they watched is not known; it is 0:42 long)", listed)
        read = mcp.format_transcript(self.store, {"video_id": "https://www.instagram.com/reel/Cabc123XYZ_/?igsh=xyz"})
        self.assertIn("https://www.instagram.com/reel/Cabc123XYZ_/", read)
        self.assertIn("Knead the dough", read)
        self.assertIn("Instagram reel", mcp.INSTRUCTIONS)

    def test_links_and_ids_of_reels_are_understood(self):
        for value in ("ig:Cabc123XYZ_", "https://www.instagram.com/reel/Cabc123XYZ_/", "instagram.com/reels/Cabc123XYZ_?x=1", "https://instagram.com/p/Cabc123XYZ_/"):
            self.assertEqual(mcp.parse_video_id(value), REEL)
        self.assertEqual(mcp.parse_video_id("https://youtu.be/AAAAAAAAAAA?t=4"), "AAAAAAAAAAA")

    def test_the_extension_hears_how_many_reels_and_which_need_a_fresh_link(self):
        self.store.apply(share())
        status = host.handle(self.store, {"type": "status", "recent": 0}, {})
        self.assertEqual((status["reels"], status["relink"], status["recent"]), (1, [], []))
        self.assertIn("share", status["accepts"])
        recent = host.handle(self.store, {"type": "status"}, {})["recent"][0]
        self.assertEqual((recent["url"], recent["shared"]), ("https://www.instagram.com/reel/Cabc123XYZ_/", True))


class Server(BaseHTTPRequestHandler):
    """A stand-in for Instagram's video server."""
    status = 200
    body = b"\x00\x00\x00\x18ftypmp42 a small video"

    def do_GET(self):  # noqa: N802
        self.send_response(self.status)
        self.end_headers()
        if self.status == 200:
            self.wfile.write(self.body)

    def log_message(self, *args):
        pass


class Transcripts(LibraryCase):
    def setUp(self):
        super().setUp()
        self.server = HTTPServer(("127.0.0.1", 0), Server)
        Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_port}/reel.mp4"
        Server.status = 200
        self.heard = []

        def fake_local(audio, cfg, folder):
            self.heard.append(Path(audio).read_bytes())
            return [[0.0, 3.0, "Fold the corners into each other."], [3.0, 3.0, "Then fold it in thirds."]], "en", "mlx-whisper test"

        patch = mock.patch.object(transcribe, "transcribe_local", fake_local)
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_reel_is_transcribed_from_the_video_the_extension_pointed_to(self):
        op = instagram.fetch_reel(REEL, {"transcribe": "local"}, media_url=self.url, duration=42)
        self.assertEqual((op["status"], op["kind"], op["source"], op["lang"]), ("ok", "speech-model", "mlx-whisper test", "en"))
        self.assertEqual(op["segments"][0][2], "Fold the corners into each other.")
        self.assertEqual(self.heard, [Server.body])

    def test_without_a_speech_model_a_reel_has_no_transcript(self):
        op = instagram.fetch_reel(REEL, {"transcribe": "off"}, media_url=self.url)
        self.assertEqual(op["status"], "none")
        self.assertIn("transcribing is off", op["error"])

    def test_an_expired_link_falls_back_to_the_page_and_is_tried_again_later(self):
        Server.status = 403
        with mock.patch.object(instagram, "download_page", side_effect=fetch.FetchError("Requested content is not available, rate-limit reached or login required")):
            with self.assertRaises(fetch.FetchError) as caught:
                instagram.fetch_reel(REEL, {"transcribe": "local"}, media_url=self.url)
        self.assertIn("expired (HTTP 403)", str(caught.exception))

    def test_the_page_is_used_when_the_link_has_expired(self):
        Server.status = 410

        def page(video_id, cfg, folder):
            path = Path(folder) / "page.m4a"
            path.write_bytes(b"audio from the page")
            return path

        with mock.patch.object(instagram, "download_page", page):
            op = instagram.fetch_reel(REEL, {"transcribe": "local"}, media_url=self.url)
        self.assertEqual(op["status"], "ok")
        self.assertEqual(self.heard, [b"audio from the page"])

    def test_a_silent_reel_ends_without_a_transcript_and_other_sound_goes_through_the_page(self):
        def undecodable(audio, cfg, folder):
            raise fetch.FetchError("could not decode the audio: Error: Couldn't open input file ('dta?')")

        Server.body = b"\x00\x00\x00\x18ftypisom" + b"hdlr" + b"\x00" * 8 + b"vide" + b" a video with no sound"
        self.addCleanup(setattr, Server, "body", b"\x00\x00\x00\x18ftypmp42 a small video")
        with mock.patch.object(transcribe, "transcribe_local", undecodable):
            op = instagram.fetch_reel(REEL, {"transcribe": "local"}, media_url=self.url)
        self.assertEqual((op["status"], op["error"]), ("none", "the reel's video has no sound"))
        # A sound track this machine cannot decode: the reel's audio comes from its page instead.
        Server.body = b"\x00\x00\x00\x18ftypisom" + b"hdlr" + b"\x00" * 8 + b"soun" + b" sound in another codec"
        decoded = []

        def first_fails(audio, cfg, folder):
            if not decoded:
                decoded.append(audio)
                raise fetch.FetchError("could not decode the audio: Error: Couldn't open input file ('dta?')")
            return [[0.0, 2.0, "Heard from the page."]], "en", "mlx-whisper test"

        def page(video_id, cfg, folder):
            path = Path(folder) / "page.m4a"
            path.write_bytes(b"audio from the page")
            return path

        with mock.patch.object(transcribe, "transcribe_local", first_fails), mock.patch.object(instagram, "download_page", page):
            op = instagram.fetch_reel(REEL, {"transcribe": "local"}, media_url=self.url)
        self.assertEqual((op["status"], op["segments"][0][2]), ("ok", "Heard from the page."))

    def test_an_expired_link_is_not_taken_for_a_deleted_reel(self):
        Server.status = 403
        refusal = fetch.FetchError("This content is unavailable for certain audiences")
        with mock.patch.object(instagram, "download_page", side_effect=refusal):
            with self.assertRaises(fetch.FetchError):
                instagram.fetch_reel(REEL, {"transcribe": "local"}, media_url=self.url)

    def test_a_deleted_reel_is_final(self):
        Server.status = 404
        with mock.patch.object(instagram, "download_page", side_effect=fetch.FetchError("This content is unavailable: the post has been removed")):
            op = instagram.fetch_reel(REEL, {"transcribe": "local"}, media_url=self.url)
        self.assertEqual(op["status"], "none")

    def test_the_worker_transcribes_reels_and_their_failures_never_hold_youtube_back(self):
        asked = []

        def download(media_url, folder):
            asked.append(media_url)
            if Server.status != 200:
                raise fetch.FetchError(f"the link to the reel's video has expired (HTTP {Server.status})")
            path = Path(folder) / "reel.mp4"
            path.write_bytes(Server.body)
            return path

        patch = mock.patch.object(instagram, "download", download)
        patch.start()
        self.addCleanup(patch.stop)
        self.store.apply(share())
        self.assertEqual(worker.fetch_due(self.store, {"transcribe": "local"}), 1)
        self.assertEqual(asked, ["https://cdn.test/reel.mp4"])
        self.assertEqual(self.store.video(REEL)["transcript_status"], "ok")
        # Three reels that Instagram refuses in a row do not stop the fetching of YouTube's captions.
        Server.status = 403
        refusal = fetch.FetchError("Requested content is not available, rate-limit reached or login required")
        for n in range(3):
            self.store.apply(share(video_id=f"ig:Reel{n}abcdef", message=f"r{n}"))
        with mock.patch.object(instagram, "download_page", side_effect=refusal):
            worker.fetch_due(self.store, {"transcribe": "local"})
        self.assertEqual(self.store.fetching_held_seconds(), 0.0)
        self.assertEqual(sorted(self.store.needs_media_url()), ["ig:Reel0abcdef", "ig:Reel1abcdef", "ig:Reel2abcdef"])

    def test_reels_are_made_while_youtube_is_held_off_and_take_none_of_its_allowance(self):
        def download(media_url, folder):
            path = Path(folder) / "reel.mp4"
            path.write_bytes(Server.body)
            return path

        patch = mock.patch.object(instagram, "download", download)
        patch.start()
        self.addCleanup(patch.stop)
        self.store.apply(watch())
        self.store.apply(share())
        self.store.hold_fetching(60)
        cfg = {"transcribe": "local", "fetch_pause_seconds": 3, "fetches_per_hour": 240}
        before = (worker._allowance.left, worker._last_fetch[0])
        with mock.patch.object(worker.time, "sleep") as sleep:
            self.assertEqual(worker.fetch_due(self.store, cfg), 1)
        sleep.assert_not_called()
        self.assertEqual((worker._allowance.left, worker._last_fetch[0]), before)
        self.assertEqual(self.store.video(REEL)["transcript_status"], "ok")
        self.assertEqual(self.store.video("AAAAAAAAAAA")["transcript_status"], "pending")


if __name__ == "__main__":
    unittest.main()
