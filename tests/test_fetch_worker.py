import io
import json
import os
import sys
import time
import types
import unittest
import wave
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread
from unittest import mock

from helpers import ROOT, LibraryCase, transcript, watch
from rewind_context import fetch, paths, transcribe, worker
from rewind_context.store import Store

try:
    import yt_dlp as REAL_YTDLP
except ImportError:
    REAL_YTDLP = None

JSON3 = json.dumps({"events": [{"tStartMs": 0, "dDurationMs": 4000, "segs": [{"utf8": "Welcome to the talk."}]}, {"tStartMs": 4000, "dDurationMs": 4000, "segs": [{"utf8": "Today: sourdough."}]}]}).encode()


def track(url="https://captions.test/track"):
    return [{"ext": "vtt", "url": url + ".vtt"}, {"ext": "json3", "url": url}]


def fake_ytdlp(info=None, error=None, caption=JSON3):
    """A stand-in for the yt_dlp module: no network, answers from the arguments."""
    module = types.ModuleType("yt_dlp")

    class YoutubeDL:
        last_options = None

        def __init__(self, options):
            YoutubeDL.last_options = options

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def extract_info(self, url, download=False):
            if error:
                raise RuntimeError(error)
            if download:
                target = YoutubeDL.last_options["outtmpl"].replace("%(ext)s", "m4a")
                Path(target).write_bytes(b"not really audio")
            return dict(info or {})

        def urlopen(self, url):
            return io.BytesIO(caption)

    module.YoutubeDL = YoutubeDL
    return mock.patch.dict(sys.modules, {"yt_dlp": module})


INFO = {
    "title": "Sourdough from scratch", "channel": "Kitchen", "channel_id": "UC123", "duration": 900,
    "description": "Flour, water, time.", "upload_date": "20250102", "language": "en", "live_status": "not_live",
}


class PickTrack(unittest.TestCase):
    def pick(self, **info):
        found = fetch.pick_track(info, ["en"])
        return found[:2] if found else None

    def test_uploader_captions_in_the_spoken_language_come_first(self):
        self.assertEqual(self.pick(language="en", subtitles={"en": track(), "de": track()}, automatic_captions={"en": track(), "en-orig": track()}), ("manual", "en"))
        self.assertEqual(self.pick(language="en-US", subtitles={"en-GB": track()}, automatic_captions={"en": track()}), ("manual", "en-GB"))

    def test_then_automatic_captions_of_what_was_said(self):
        self.assertEqual(self.pick(language="de", subtitles={"en": track()}, automatic_captions={"de-orig": track(), "en": track(), "de": track()}), ("auto", "de"))
        self.assertEqual(self.pick(language="en", automatic_captions={"en": track(), "fr": track()}), ("auto", "en"))

    def test_then_captions_in_a_preferred_language_then_any(self):
        self.assertEqual(self.pick(subtitles={"de": track(), "en": track()}), ("manual", "en"))
        self.assertEqual(self.pick(subtitles={"ja": track()}, automatic_captions={"en": track()}), ("manual", "ja"))

    def test_a_machine_translation_is_never_taken(self):
        said, translated = "https://captions.test/said-in-fr", "https://captions.test/said-in-fr?fmt=json3&tlang=en"
        self.assertIsNone(self.pick(automatic_captions={"en": track(translated)}))
        self.assertEqual(self.pick(language="fr", automatic_captions={"en": track(translated), "fr": track(said)}), ("auto", "fr"))
        # Under one language yt-dlp lists the audio's own captions among the translations into it.
        found = fetch.pick_track({"language": "fr", "automatic_captions": {"fr": track("https://captions.test/said-in-de?tlang=fr") + track(said)}}, ["en"])
        self.assertEqual(found, ("auto", "fr", said))
        self.assertTrue(fetch._translated(translated))
        self.assertFalse(fetch._translated("https://captions.test/track?lang=en&name=tlang"))

    def test_live_chat_and_tracks_without_the_needed_format_do_not_count(self):
        self.assertIsNone(self.pick(subtitles={"live_chat": track(), "en": [{"ext": "vtt", "url": "x"}]}))
        self.assertIsNone(self.pick())

    # A video with dubbed audio tracks, as YouTube answers for one: automatic captions "of the audio"
    # for every dub, marked the same way as the original's, beside the machine translations.
    DUBS = ["ar", "bn", "de-DE", "en", "es-US", "fr-FR", "hi", "id", "it", "pa", "pl", "pt-BR", "ru", "te"]

    def dubbed(self, *marked):
        """What yt-dlp lists for a video with these audio tracks: each track's captions marked
        "-orig", and under every language that track's captions translated into it by machine."""
        auto = {f"{lang}-orig": track(f"https://captions.test/said-in-{lang}") for lang in marked}
        for into in sorted(set(marked) | {"ar", "bn", "de", "en", "es", "fr"}):
            auto[into] = []
            for lang in marked:
                auto[into] += track(f"https://captions.test/said-in-{lang}" + ("" if lang == into else f"?tlang={into}"))
        return auto

    def test_a_dubbed_video_gets_the_captions_of_its_own_language(self):
        found = fetch.pick_track({"language": "en-US", "automatic_captions": self.dubbed(*self.DUBS)}, ["en"])
        self.assertEqual(found, ("auto", "en", "https://captions.test/said-in-en"))
        found = fetch.pick_track({"language": "de-DE", "automatic_captions": self.dubbed(*self.DUBS)}, ["en"])
        self.assertEqual(found, ("auto", "de-DE", "https://captions.test/said-in-de-DE"))
        found = fetch.pick_track({"language": "pt", "automatic_captions": self.dubbed(*self.DUBS)}, ["en"])
        self.assertEqual(found, ("auto", "pt-BR", "https://captions.test/said-in-pt-BR"))

    def test_without_a_stated_language_the_original_audio_track_tells(self):
        formats = [
            {"acodec": "opus", "language": "de-DE", "language_preference": -1},
            {"acodec": "opus", "language": "hi", "language_preference": -1},
            {"acodec": "opus", "language": "en-US", "language_preference": 10},
            {"acodec": "none", "vcodec": "vp9"},
        ]
        found = fetch.pick_track({"formats": formats, "automatic_captions": self.dubbed(*self.DUBS)}, ["de"])
        self.assertEqual(found, ("auto", "en", "https://captions.test/said-in-en"))
        self.assertEqual(fetch.spoken_language({"formats": formats[:2]}), "")  # two dubs, no original among them

    def test_dubs_with_no_known_original_never_go_by_the_first_name(self):
        found = fetch.pick_track({"automatic_captions": self.dubbed(*self.DUBS)}, ["en"])
        self.assertEqual(found, ("auto", "en", "https://captions.test/said-in-en"))
        found = fetch.pick_track({"automatic_captions": self.dubbed(*self.DUBS)}, ["nl", "ru"])
        self.assertEqual(found, ("auto", "ru", "https://captions.test/said-in-ru"))
        # None of the dubs is in a preferred language: nothing, not the Arabic dub and not a translation of it.
        self.assertIsNone(fetch.pick_track({"automatic_captions": self.dubbed("ar", "bn", "de-DE")}, ["en"]))
        self.assertIsNone(fetch.pick_track({"automatic_captions": {"ar-orig": track(), "bn-orig": track()}}, ["en"]))

    def test_a_dubbed_video_without_captions_of_its_own_audio(self):
        # An English video whose dubs have automatic captions and whose own audio has none.
        info = {"language": "en-US", "automatic_captions": self.dubbed("ar", "bn", "de-DE"), "subtitles": {"es": track("https://captions.test/by-the-uploader-es")}}
        self.assertEqual(fetch.pick_track(info, ["en"]), ("manual", "es", "https://captions.test/by-the-uploader-es"))
        self.assertIsNone(fetch.pick_track(info, ["en"], said_only=True))
        # A dub in a language the reader asked for is a last resort too.
        self.assertEqual(fetch.pick_track({**info, "subtitles": {}}, ["de"]), ("auto", "de-DE", "https://captions.test/said-in-de-DE"))
        self.assertIsNone(fetch.pick_track({**info, "subtitles": {}}, ["de"], said_only=True))
        # The uploader's captions in a preferred language are taken either way.
        info["subtitles"]["de"] = track("https://captions.test/by-the-uploader-de")
        self.assertEqual(fetch.pick_track(info, ["de"], said_only=True), ("manual", "de", "https://captions.test/by-the-uploader-de"))
        # With no language known, the only captions there are stay the best guess.
        self.assertEqual(fetch.pick_track({"subtitles": {"ja": track()}}, ["en"], said_only=True)[:2], ("manual", "ja"))

    def test_a_video_in_another_language_keeps_its_own_captions(self):
        self.assertEqual(self.pick(language="iw", automatic_captions={"iw-orig": track(), "iw": track(), "en": track()}), ("auto", "iw"))
        self.assertEqual(self.pick(automatic_captions={"iw-orig": track(), "en": track()}), ("auto", "iw"))
        # The same language under its newer code.
        self.assertEqual(self.pick(language="he", automatic_captions=self.dubbed("ar", "en", "iw")), ("auto", "iw"))

    def test_a_tracks_own_name_is_not_part_of_the_language(self):
        self.assertEqual(self.pick(language="en", subtitles={"en-aB3dE5fG7hI": track()}), ("manual", "en"))
        for key, language in (("en-GB", "en-GB"), ("zh-Hans", "zh-Hans"), ("es-419", "es-419"), ("pt-BR-orig", "pt-BR"), ("en-US-aB3dE5fG7hI", "en-US")):
            self.assertEqual(fetch._language(key), language)


class Fetch(LibraryCase):
    def test_captions_become_a_transcript_with_the_video_details(self):
        with fake_ytdlp({**INFO, "subtitles": {"en": track()}}):
            op = fetch.fetch("AAAAAAAAAAA", paths.load_config())
        self.assertEqual((op["status"], op["kind"], op["lang"], op["source"]), ("ok", "manual", "en", "youtube-captions"))
        self.assertEqual(op["segments"][1], [4.0, 4.0, "Today: sourdough."])
        self.assertEqual(op["meta"]["published"], "2025-01-02")
        self.store.apply(op)
        self.assertEqual(self.store.video("AAAAAAAAAAA")["title"], "Sourdough from scratch")

    def test_no_captions_and_no_transcribing_is_a_final_none(self):
        with fake_ytdlp(INFO):
            op = fetch.fetch("AAAAAAAAAAA", paths.load_config())
        self.assertEqual((op["status"], op["error"]), ("none", "the video has no captions"))
        self.assertEqual(op["meta"]["title"], "Sourdough from scratch")

    def test_a_removed_video_is_final_but_a_refusal_is_tried_again(self):
        with fake_ytdlp(error="ERROR: [youtube] AAAAAAAAAAA: Private video. Sign in if you've been granted access"):
            op = fetch.fetch("AAAAAAAAAAA", {})
        self.assertEqual((op["status"], op["error"]), ("none", "the video is private"))
        with fake_ytdlp(error="ERROR: Sign in to confirm you're not a bot"):
            with self.assertRaises(fetch.FetchError):
                fetch.fetch("AAAAAAAAAAA", {})
        # A refusal that also says the video is unavailable is still a refusal.
        limited = "ERROR: [youtube] AAAAAAAAAAA: Video unavailable. This content isn't available, try again later. The current session has been rate-limited by YouTube for up to an hour."
        with fake_ytdlp(error=limited):
            with self.assertRaises(fetch.FetchError):
                fetch.fetch("AAAAAAAAAAA", {})
        self.assertTrue(fetch.refused(limited))
        self.assertTrue(fetch.refused("HTTP Error 429: Too Many Requests"))
        self.assertFalse(fetch.refused("ERROR: [youtube] AAA429AAAAA: Video unavailable"))

    def test_why_a_video_cannot_be_had_is_said_in_plain_words(self):
        for said, plain in (
            ("ERROR: [youtube] AAAAAAAAAAA: Sign in to confirm your age. This video may be inappropriate for some users.", "the video is age-restricted, and YouTube gives those only to a signed-in viewer (see the cookies_from_browser setting)"),
            ("ERROR: [youtube] AAAAAAAAAAA: Join this channel to get access to members-only content like this video.", "the video is for the channel's members only"),
            ("ERROR: [youtube] AAAAAAAAAAA: Video unavailable. This video has been removed by the uploader", "the uploader removed the video"),
            ("ERROR: [youtube] AAAAAAAAAAA: This video is no longer available because the YouTube account associated with this video has been terminated.", "the uploader's account was closed"),
            ("ERROR: [youtube] AAAAAAAAAAA: Video unavailable. This video contains content from a label, who has blocked it on copyright grounds", "the video is blocked or was taken down over copyright"),
            ("ERROR: [youtube] AAAAAAAAAAA: Video unavailable. The uploader has not made this video available in your country", "YouTube does not show the video in your country"),
            # No plain words for it: what yt-dlp said, without what stands before it.
            ("ERROR: [youtube] AAAAAAAAAAA: Video unavailable", "Video unavailable"),
            ("could not download the audio: ERROR: [youtube] AAAAAAAAAAA: Video unavailable", "Video unavailable"),
            ("could not download the audio: ERROR: Video unavailable", "Video unavailable"),
            ("Unavailable: this video is not available here", "Unavailable: this video is not available here"),
        ):
            self.assertTrue(fetch.gone(said), said)
            self.assertEqual(fetch.why_gone(said), plain)

    def test_an_empty_caption_file_and_a_live_stream_are_tried_again(self):
        with fake_ytdlp({**INFO, "subtitles": {"en": track()}}, caption=b""):
            with self.assertRaises(fetch.FetchError):
                fetch.fetch("AAAAAAAAAAA", {})
        with fake_ytdlp({**INFO, "live_status": "is_live"}):
            with self.assertRaises(fetch.FetchError):
                fetch.fetch("AAAAAAAAAAA", {})


class Worker(LibraryCase):
    def setUp(self):
        super().setUp()
        self.configure(fetch_pause_seconds=0)

    def test_a_gap_is_left_between_two_videos(self):
        self.configure(fetch_pause_seconds=0.4)
        self.store.apply(watch("AAAAAAAAAAA", session="a"))
        self.store.apply(watch("BBBBBBBBBBB", session="b"))
        with fake_ytdlp({**INFO, "automatic_captions": {"en": track()}}):
            started = time.monotonic()
            self.assertEqual(worker.fetch_due(self.store, paths.load_config()), 2)
            took = time.monotonic() - started
        self.assertGreaterEqual(took, 0.4)
        self.assertLess(took, 3)

    def test_a_few_videos_go_one_after_the_other_and_a_long_list_is_spread_out(self):
        clock = [1000.0]
        with mock.patch.object(worker.time, "monotonic", lambda: clock[0]):
            allowance = worker._Allowance(3)
            waits = []
            for _ in range(6):
                waits.append(allowance.wait(15))
                clock[0] += waits[-1]
                allowance.wait(15)
                allowance.take()
            self.assertEqual([round(wait) for wait in waits], [0, 0, 0, 15, 15, 15])
            clock[0] += 3600  # an hour with nothing to fetch: three may go at once again, not more
            waits = []
            for _ in range(4):
                waits.append(allowance.wait(15))
                clock[0] += waits[-1]
                allowance.wait(15)
                allowance.take()
            self.assertEqual([round(wait) for wait in waits], [0, 0, 0, 15])

    def test_a_long_list_waits_between_videos(self):
        self.configure(fetch_pause_seconds=0, fetches_per_hour=3600 * 5)  # one every 0.2 s
        for index in range(4):
            self.store.apply(watch(f"AAAAAAAAAA{index}", session=f"s{index}"))
        with mock.patch.object(worker, "_allowance", worker._Allowance(2)), fake_ytdlp({**INFO, "automatic_captions": {"en": track()}}):
            started = time.monotonic()
            self.assertEqual(worker.fetch_due(self.store, paths.load_config()), 4)
            took = time.monotonic() - started
        self.assertGreaterEqual(took, 0.3)
        self.assertLess(took, 3)

    def test_fetching_stops_for_a_while_when_youtube_refuses(self):
        for index in range(5):
            self.store.apply(watch(f"AAAAAAAAAA{index}", session=f"s{index}"))
        cfg = paths.load_config()
        with fake_ytdlp(error="ERROR: [youtube] AAAAAAAAAA0: Video unavailable. This content isn't available, try again later. The current session has been rate-limited by YouTube for up to an hour."):
            self.assertEqual(worker.fetch_due(self.store, cfg), 3)
        attempts = sorted(self.store.video(f"AAAAAAAAAA{index}")["transcript_attempts"] for index in range(5))
        self.assertEqual(attempts, [0, 0, 1, 1, 1])  # two were not asked for at all
        self.assertGreater(self.store.fetching_held_seconds(), 3000)
        self.assertIn("refused 3 videos in a row", paths.log_path().read_text())
        with fake_ytdlp({**INFO, "automatic_captions": {"en": track()}}):
            # Held: nothing is asked for, and a run does not stay around for it.
            self.assertEqual(worker.fetch_due(self.store, cfg), 0)
            self.configure(stay_minutes=1)
            started = time.monotonic()
            worker.run()
            self.assertLess(time.monotonic() - started, 5)
            self.assertEqual(self.store.stats()["with_transcript"], 0)
            # Over, or lifted by hand: the two that were never tried are fetched.
            self.store.resume_fetching()
            self.assertEqual(self.store.fetching_held_seconds(), 0)
            self.assertEqual(worker.fetch_due(self.store, paths.load_config()), 2)
        self.assertEqual(self.store.stats()["with_transcript"], 2)

    def test_a_video_that_fails_by_itself_does_not_stop_the_rest(self):
        for index in range(5):
            self.store.apply(watch(f"AAAAAAAAAA{index}", session=f"s{index}"))
        with fake_ytdlp(error="ERROR: unable to download video data: timed out"):
            self.assertEqual(worker.fetch_due(self.store, paths.load_config()), 5)
        self.assertEqual(self.store.fetching_held_seconds(), 0)

    def test_fetching_again_replaces_what_is_stored(self):
        self.store.apply(watch("AAAAAAAAAAA", session="a"))
        self.store.apply(watch("BBBBBBBBBBB", session="b"))
        self.store.apply(transcript("AAAAAAAAAAA", lang="ar", kind="auto"))
        self.store.apply(transcript("BBBBBBBBBBB", lang="en", kind="manual"))
        self.assertEqual(self.store.stored_captions("auto"), ["AAAAAAAAAAA"])
        with fake_ytdlp({**INFO, "language": "en-US", "automatic_captions": {"ar-orig": track(), "en-orig": track()}}):
            counts = worker.fetch_again(self.store, paths.load_config(), self.store.stored_captions("auto"))
        self.assertEqual(counts, {"replaced": 1, "language_changed": 1, "kept": 0, "not_tried": 0})
        video = self.store.video("AAAAAAAAAAA")
        self.assertEqual((video["transcript_status"], video["transcript_kind"], video["transcript_lang"]), ("ok", "auto", "en"))
        self.assertEqual(self.store.segments("AAAAAAAAAAA")[0][2], "Welcome to the talk.")
        self.assertEqual(self.store.segments("BBBBBBBBBBB")[0][2], "Bread needs flour, water, salt and yeast.")

    def test_fetching_again_keeps_what_is_stored_when_the_new_attempt_fails(self):
        self.store.apply(watch())
        self.store.apply(transcript(kind="auto"))
        with fake_ytdlp(error="ERROR: Sign in to confirm you're not a bot"):
            first = worker.fetch_again(self.store, paths.load_config(), ["AAAAAAAAAAA", "CCCCCCCCCCC"])
        with fake_ytdlp(INFO):  # no captions any more, and no transcribing
            second = worker.fetch_again(self.store, paths.load_config(), ["AAAAAAAAAAA"])
        self.assertEqual((first, second), ({"replaced": 0, "language_changed": 0, "kept": 1, "not_tried": 0},) * 2)
        video = self.store.video("AAAAAAAAAAA")
        self.assertEqual((video["transcript_status"], video["transcript_attempts"]), ("ok", 0))
        self.assertEqual(self.store.segments("AAAAAAAAAAA")[0][2], "Bread needs flour, water, salt and yeast.")
        self.assertEqual(self.store.count(), 1)

    def test_fetching_again_stops_when_youtube_keeps_refusing(self):
        ids = [letter * 11 for letter in "ABCDEFG"]
        for number, video_id in enumerate(ids):
            self.store.apply(watch(video_id, session=f"s{number}"))
            self.store.apply(transcript(video_id, kind="auto"))
        asked = []

        def refusing(video_id, cfg, workdir=None):
            asked.append(video_id)
            raise fetch.FetchError("HTTP Error 429: Too Many Requests")

        with mock.patch.object(worker.fetch, "fetch", refusing):
            counts = worker.fetch_again(self.store, paths.load_config(), ids)
        self.assertEqual(asked, ids[:3])
        self.assertEqual(counts, {"replaced": 0, "language_changed": 0, "kept": 3, "not_tried": 4})
        self.assertEqual(self.store.stats()["with_transcript"], 7)

    def test_what_was_fetched_again_goes_to_the_other_machine(self):
        self.store.apply(watch())
        self.store.apply(transcript(lang="bn", kind="auto"))
        received = self.home / "received.jsonl"
        self.configure(forward_command=[sys.executable, "-c", f"import sys; open({str(received)!r}, 'a').write(sys.stdin.read())"])
        with fake_ytdlp({**INFO, "language": "en", "automatic_captions": {"bn-orig": track(), "en-orig": track()}}):
            worker.fetch_again(self.store, paths.load_config(), ["AAAAAAAAAAA"])
        worker.forward(self.store, paths.load_config())
        sent = [json.loads(line) for line in received.read_text().splitlines()]
        self.assertEqual([(op["type"], op["video_id"], op["lang"]) for op in sent], [("transcript", "AAAAAAAAAAA", "en")])

    def test_a_run_waits_for_a_retry_that_is_due_soon(self):
        # The network is gone for the first attempt and back for the second.
        self.configure(fetch_pause_seconds=0, stay_minutes=1)
        self.store.apply(watch())
        attempts = []

        def flaky(video_id, cfg, workdir=None):
            attempts.append(video_id)
            if len(attempts) == 1:
                raise RuntimeError("Failed to resolve 'www.youtube.com'")
            return {"type": "transcript", "video_id": video_id, "status": "ok", "kind": "auto", "lang": "en", "source": "youtube-captions", "segments": [[0.0, 4.0, "Back online."]], "meta": {}}

        from rewind_context import store as store_module

        with mock.patch.object(worker.fetch, "fetch", flaky), mock.patch.object(store_module, "RETRY_MINUTES", [0.005, 60]):
            started = time.monotonic()
            worker.run()
            took = time.monotonic() - started
        self.assertEqual(len(attempts), 2)
        self.assertLess(took, 10)
        from rewind_context.store import Store

        self.assertEqual(Store().video("AAAAAAAAAAA")["transcript_status"], "ok")

    def test_a_run_does_not_wait_for_a_retry_that_is_far_off(self):
        self.configure(fetch_pause_seconds=0, stay_minutes=1)
        self.store.apply(watch())
        with fake_ytdlp(error="HTTP Error 429: Too Many Requests"):
            started = time.monotonic()
            worker.run()
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(self.store.video("AAAAAAAAAAA")["transcript_attempts"], 1)

    def test_due_videos_get_their_transcripts(self):
        self.store.apply(watch())
        with fake_ytdlp({**INFO, "automatic_captions": {"en": track()}}):
            self.assertEqual(worker.fetch_due(self.store, paths.load_config()), 1)
        video = self.store.video("AAAAAAAAAAA")
        self.assertEqual((video["transcript_status"], video["transcript_kind"]), ("ok", "auto"))
        self.assertEqual(self.store.due_transcripts(), [])
        self.assertIn("transcript AAAAAAAAAAA: ok", paths.log_path().read_text())

    def test_a_failure_is_recorded_and_retried_later_not_at_once(self):
        self.store.apply(watch())
        with fake_ytdlp(error="HTTP Error 429: Too Many Requests"):
            worker.fetch_due(self.store, paths.load_config())
            self.assertEqual(worker.fetch_due(self.store, paths.load_config()), 0)
        video = self.store.video("AAAAAAAAAAA")
        self.assertEqual((video["transcript_status"], video["transcript_attempts"]), ("pending", 1))
        self.assertIn("429", video["transcript_error"])

    def test_forwarding_copies_the_library_to_another_one(self):
        other = self.home / "other"
        command = [sys.executable, "-c", f"import os, sys; os.environ['REWIND_HOME'] = {str(other)!r}; sys.path.insert(0, {str(ROOT / 'src')!r}); from rewind_context.cli import main; main(['ingest'])"]
        self.configure(forward_command=command)
        cfg = paths.load_config()
        self.store.apply(watch(title="Baking bread", channel="Kitchen"), queue=True)
        self.store.apply(transcript(), queue=True)
        self.store.apply(watch("BBBBBBBBBBB", session="s2"), queue=True)
        self.store.apply({"type": "forget", "video_id": "BBBBBBBBBBB"}, queue=True)
        self.assertEqual(worker.forward(self.store, cfg), 4)
        self.assertEqual(self.store.outbox_size(), 0)
        copy = Store(other / "rewind.db")
        self.assertEqual([v["id"] for v in copy.list()], ["AAAAAAAAAAA"])
        self.assertEqual(copy.search("knead dough")[0]["title"], "Baking bread")
        self.assertEqual(copy.video("AAAAAAAAAAA")["watched_seconds"], 40.0)
        copy.close()

    def test_records_that_arrive_while_forwarding_go_on_the_next_round(self):
        # The other machine is slow and every trip there sees a new record queued meanwhile, as in
        # a long first reading: forwarding must still end, so that transcripts are fetched.
        library = self.home / "rewind.db"
        script = (
            "import sys, uuid; sys.stdin.read(); sys.path.insert(0, {src!r}); "
            "from rewind_context.store import Store; s = Store({db!r}); "
            "s.apply({{'type': 'watch', 'video': {{'id': 'BBBBBBBBBBB'}}, 'session': {{'id': uuid.uuid4().hex, 'seconds': 40}}}}, queue=True)"
        ).format(src=str(ROOT / "src"), db=str(library))
        self.configure(forward_command=[sys.executable, "-c", script])
        self.store.apply(watch(), queue=True)
        self.assertEqual(worker.forward(self.store, paths.load_config()), 1)
        self.assertEqual(self.store.outbox_size(), 1)
        self.assertEqual(worker.forward(self.store, paths.load_config()), 1)

    def test_records_wait_when_the_other_machine_cannot_be_reached(self):
        self.configure(forward_command=[sys.executable, "-c", "import sys; sys.exit(3)"])
        self.store.apply(watch(), queue=True)
        self.assertEqual(worker.forward(self.store, paths.load_config()), 0)
        self.assertEqual(self.store.outbox_size(), 1)

    def test_ingest_skips_a_bad_record_and_keeps_the_rest(self):
        lines = [json.dumps(watch()), "{not json", json.dumps({"type": "watch", "video": {"id": "bad"}, "session": {"id": "s"}}), json.dumps(transcript())]
        with mock.patch("sys.stderr", io.StringIO()):
            self.assertEqual(worker.ingest(io.StringIO("\n".join(lines) + "\n")), 2)
        self.assertEqual(Store().video("AAAAAAAAAAA")["transcript_status"], "ok")

    def test_retries_stay_on_this_machine_but_outcomes_are_forwarded(self):
        self.configure(forward_command=["true"])
        self.store.apply(watch())
        with fake_ytdlp(error="timed out"):
            worker.fetch_due(self.store, paths.load_config())
        self.assertEqual(self.store.outbox_size(), 0)
        self.store.requeue(statuses=("pending",))
        self.store.db.execute("UPDATE videos SET transcript_next_at = NULL")
        self.store.db.commit()
        with fake_ytdlp(INFO):
            worker.fetch_due(self.store, paths.load_config())
        self.assertEqual(self.store.outbox_size(), 1)


class Transcribing(LibraryCase):
    def make_wav(self, seconds):
        path = self.home / "speech.wav"
        with wave.open(str(path), "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(16000)
            out.writeframes(b"\x00\x00" * 16000 * seconds)
        return path

    def test_audio_is_cut_into_pieces_that_know_where_they_start(self):
        pieces = transcribe.split_wav(self.make_wav(25), self.home, seconds=10)
        self.assertEqual([offset for _, offset in pieces], [0, 10, 20])
        with wave.open(str(pieces[-1][0])) as last:
            self.assertEqual(last.getnframes(), 5 * 16000)

    def test_too_long_to_transcribe_is_said_plainly(self):
        op = transcribe.transcribe_video("AAAAAAAAAAA", {"type": "transcript", "video_id": "AAAAAAAAAAA", "meta": {"duration": 6 * 3600}}, {"transcribe": "local", "transcribe_max_minutes": 240})
        self.assertEqual(op["status"], "none")
        self.assertIn("240-minute limit", op["error"])

    def test_audio_that_needs_a_sign_in_is_final_but_a_failed_download_is_tried_again(self):
        op = {"type": "transcript", "video_id": "AAAAAAAAAAA", "meta": {"duration": 600}}
        with fake_ytdlp(error="ERROR: [youtube] AAAAAAAAAAA: Sign in to confirm your age. This video may be inappropriate for some users."):
            done = transcribe.transcribe_video("AAAAAAAAAAA", dict(op), {"transcribe": "local"}, workdir=str(self.home))
        self.assertEqual(done["status"], "none")
        self.assertEqual(done["error"], "no captions, and the audio cannot be had: the video is age-restricted, and YouTube gives those only to a signed-in viewer (see the cookies_from_browser setting)")
        with fake_ytdlp(error="ERROR: [youtube] AAAAAAAAAAA: Video unavailable"):
            done = transcribe.transcribe_video("AAAAAAAAAAA", dict(op), {"transcribe": "local"}, workdir=str(self.home))
        self.assertEqual((done["status"], done["error"]), ("none", "no captions, and the audio cannot be had: Video unavailable"))
        with fake_ytdlp(error="ERROR: unable to download video data: timed out"):
            with self.assertRaises(fetch.FetchError):
                transcribe.transcribe_video("AAAAAAAAAAA", dict(op), {"transcribe": "local"}, workdir=str(self.home))

    DUBBED = {**INFO, "language": "en", "subtitles": {"es": track("https://captions.test/by-the-uploader-es")},
              "automatic_captions": {"ar-orig": track("https://captions.test/said-in-ar"), "hi-orig": track("https://captions.test/said-in-hi"),
                                     "en": track("https://captions.test/said-in-ar?tlang=en") + track("https://captions.test/said-in-hi?tlang=en")}}

    def test_the_audio_is_written_down_before_captions_that_are_not_what_was_said(self):
        heard = ([[0.0, 4.0, "Bread needs flour."]], "en", "a speech model")
        with fake_ytdlp(self.DUBBED), mock.patch.object(transcribe, "transcribe_local", return_value=heard):
            op = fetch.fetch("AAAAAAAAAAA", {"transcribe": "local"}, workdir=str(self.home))
        self.assertEqual((op["status"], op["kind"], op["lang"]), ("ok", "speech-model", "en"))
        self.assertEqual(op["segments"], [[0.0, 4.0, "Bread needs flour."]])
        # Without a speech model the uploader's Spanish captions are all there is.
        with fake_ytdlp(self.DUBBED):
            op = fetch.fetch("AAAAAAAAAAA", {})
        self.assertEqual((op["status"], op["kind"], op["lang"]), ("ok", "manual", "es"))

    def test_other_captions_are_used_when_the_audio_gives_nothing(self):
        with fake_ytdlp(self.DUBBED), mock.patch.object(transcribe, "local_backend", return_value=None):
            op = fetch.fetch("AAAAAAAAAAA", {"transcribe": "local"}, workdir=str(self.home))
        self.assertEqual((op["status"], op["kind"], op["lang"], op["source"]), ("ok", "manual", "es", "youtube-captions"))
        self.assertNotIn("error", op)
        long = {**self.DUBBED, "duration": 6 * 3600}
        with fake_ytdlp(long):
            op = fetch.fetch("AAAAAAAAAAA", {"transcribe": "local", "transcribe_max_minutes": 240}, workdir=str(self.home))
        self.assertEqual((op["status"], op["kind"]), ("ok", "manual"))
        # And when those cannot be read either, the reason the audio gave nothing stands.
        with fake_ytdlp(long, caption=b"{}"):
            op = fetch.fetch("AAAAAAAAAAA", {"transcribe": "local", "transcribe_max_minutes": 240}, workdir=str(self.home))
        self.assertEqual(op["status"], "none")
        self.assertIn("240-minute limit", op["error"])

    def test_the_audio_to_upload_is_the_smallest_in_the_videos_own_language(self):
        with fake_ytdlp(INFO):
            transcribe.download_audio("AAAAAAAAAAA", {}, self.home, smallest=True)
            small = dict(sys.modules["yt_dlp"].YoutubeDL.last_options)
            transcribe.download_audio("AAAAAAAAAAA", {}, self.home)
            best = dict(sys.modules["yt_dlp"].YoutubeDL.last_options)
        self.assertEqual(small["format"], best["format"])
        self.assertEqual(small["format_sort"][0], "lang")
        self.assertNotIn("format_sort", best)
        self.assertNotIn("worst", small["format"])

    @unittest.skipUnless(REAL_YTDLP, "needs yt-dlp")
    def test_yt_dlp_takes_the_original_audio_of_a_dubbed_video(self):
        def audio(name, language, preference, size, ext="m4a"):
            return {"format_id": name, "ext": ext, "acodec": "mp4a.40.2" if ext == "m4a" else "opus", "vcodec": "none", "language": language,
                    "language_preference": preference, "filesize": size, "abr": size / 1000, "tbr": size / 1000, "url": f"https://media.test/{name}", "protocol": "https"}

        def chosen(formats, **options):
            video = {"id": "AAAAAAAAAAA", "title": "Sourdough", "extractor": "test", "extractor_key": "Test", "webpage_url": "https://media.test/watch", "formats": [dict(f) for f in formats]}
            with REAL_YTDLP.YoutubeDL({"quiet": True, "no_warnings": True, "simulate": True, **options}) as ydl:
                return ydl.process_video_result(video, download=False)["format_id"]

        dubbed = [audio("ar-low", "ar", -1, 2000), audio("ar-mid", "ar", -1, 5000), audio("hi-low", "hi", -1, 2100), audio("hi-mid", "hi", -1, 5100),
                  audio("en-opus", "en-US", 10, 1800, ext="webm"), audio("en-low", "en-US", 10, 2500), audio("en-mid", "en-US", 10, 5500),
                  {"format_id": "picture", "ext": "mp4", "acodec": "none", "vcodec": "avc1", "height": 720, "filesize": 90000, "url": "https://media.test/picture", "protocol": "https"}]
        plain = [audio("low", None, -1, 2500), audio("mid", None, -1, 5500), audio("opus", None, -1, 1800, ext="webm")]
        with fake_ytdlp(INFO):
            transcribe.download_audio("AAAAAAAAAAA", {}, self.home, smallest=True)
            small = dict(sys.modules["yt_dlp"].YoutubeDL.last_options)
            transcribe.download_audio("AAAAAAAAAAA", {}, self.home)
            best = dict(sys.modules["yt_dlp"].YoutubeDL.last_options)
        small = {"format": small["format"], "format_sort": small["format_sort"]}
        self.assertEqual(chosen(dubbed, **small), "en-low")
        self.assertEqual(chosen(dubbed, format=best["format"]), "en-mid")
        self.assertEqual(chosen(plain, **small), "low")
        self.assertEqual(chosen(plain, format=best["format"]), "mid")
        # What "the worst audio" would take: a dub.
        self.assertEqual(chosen(dubbed, format="worstaudio[ext=m4a]/worstaudio/worst"), "ar-low")

    def test_a_missing_speech_model_is_final_and_says_what_to_install(self):
        with fake_ytdlp(INFO), mock.patch.object(transcribe, "local_backend", return_value=None):
            op = fetch.fetch("AAAAAAAAAAA", {"transcribe": "local"}, workdir=str(self.home))
        self.assertEqual(op["status"], "none")
        self.assertIn("no speech model is installed", op["error"])

    def test_the_local_model_is_not_fed_its_own_earlier_text(self):
        calls = []

        class Samples:
            def astype(self, kind):
                return self

            def __truediv__(self, number):
                return self

        def transcribe_stub(samples, **options):
            calls.append(options)
            return {"language": "en", "segments": [{"start": 0.0, "end": 4.0, "text": " Bread needs flour."}, {"start": 4.0, "end": 9.5, "text": " And time."}]}

        fakes = {
            "mlx_whisper": types.SimpleNamespace(transcribe=transcribe_stub),
            "numpy": types.SimpleNamespace(frombuffer=lambda data, dtype: Samples(), int16="int16", float32="float32"),
        }
        with mock.patch.dict(sys.modules, fakes), mock.patch.object(transcribe, "to_wav", return_value=self.make_wav(2)):
            segments, language, source = transcribe.transcribe_local(self.home / "audio.m4a", {}, self.home)
        self.assertEqual(calls[0]["condition_on_previous_text"], False)
        self.assertEqual((segments, language), ([[0.0, 4.0, " Bread needs flour."], [4.0, 5.5, " And time."]], "en"))
        self.assertIn("mlx-whisper", source)

    def test_the_api_route_uploads_the_audio_and_keeps_the_times(self):
        seen = {}

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["content-length"]))
                seen.update(auth=self.headers["authorization"], body=body, type=self.headers["content-type"])
                answer = json.dumps({"language": "english", "text": "Hello there. General remarks.", "segments": [{"start": 0.0, "end": 2.5, "text": " Hello there."}, {"start": 2.5, "end": 6.0, "text": " General remarks."}]}).encode()
                self.send_response(200)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(answer)))
                self.end_headers()
                self.wfile.write(answer)

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        key_file = self.home / "key"
        key_file.write_text("test-key-123\n")
        cfg = {"transcribe": "api", "transcribe_api_url": f"http://127.0.0.1:{server.server_port}/v1/audio/transcriptions", "transcribe_api_key_file": str(key_file)}
        with fake_ytdlp(INFO), mock.patch.object(transcribe, "to_wav", return_value=None):
            op = fetch.fetch("AAAAAAAAAAA", cfg, workdir=str(self.home))
        self.assertEqual((op["status"], op["kind"], op["source"], op["lang"]), ("ok", "speech-model", "api whisper-1", "english"))
        self.assertEqual(op["segments"], [[0.0, 2.5, "Hello there."], [2.5, 3.5, "General remarks."]])
        self.assertEqual(seen["auth"], "Bearer test-key-123")
        self.assertIn(b'name="model"\r\n\r\nwhisper-1', seen["body"])
        self.assertIn(b"not really audio", seen["body"])
        self.assertEqual(list(self.home.glob("tmp*")), [], "the downloaded audio must not be left behind")

    def test_no_api_key_is_final(self):
        with fake_ytdlp(INFO), mock.patch.dict(os.environ, {"OPENAI_API_KEY": ""}):
            op = fetch.fetch("AAAAAAAAAAA", {"transcribe": "api"}, workdir=str(self.home))
        self.assertEqual(op["status"], "none")
        self.assertIn("no API key", op["error"])


if __name__ == "__main__":
    unittest.main()
