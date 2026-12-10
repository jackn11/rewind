import json
import sqlite3
import unittest

from helpers import LibraryCase, history, save, transcript, watch
from rewind_context import paths
from rewind_context.store import Store, StoreError


class Watching(LibraryCase):
    def test_a_watch_creates_the_video(self):
        self.store.apply(watch(title="Baking bread", channel="Kitchen", duration=600))
        video = self.store.video("AAAAAAAAAAA")
        self.assertEqual((video["title"], video["channel"], video["duration"]), ("Baking bread", "Kitchen", 600.0))
        self.assertEqual(video["watched_seconds"], 40.0)
        self.assertEqual(video["transcript_status"], "pending")
        self.assertEqual(video["first_watched_at"], "2026-03-01T10:00:00Z")

    def test_updates_of_one_session_grow_and_never_shrink(self):
        self.store.apply(watch(ranges=[(0, 40)]))
        self.store.apply(watch(ranges=[(0, 40), (100, 130)]))
        self.store.apply(watch(ranges=[(0, 20)]))  # an older report arriving late
        video = self.store.video("AAAAAAAAAAA")
        self.assertEqual(video["watched_ranges"], [[0.0, 40.0], [100.0, 130.0]])
        self.assertEqual(video["watched_seconds"], 70.0)

    def test_the_same_report_twice_changes_nothing(self):
        self.store.apply(watch())
        before = self.store.video("AAAAAAAAAAA")
        self.store.apply(watch())
        after = self.store.video("AAAAAAAAAAA")
        before.pop("updated_at"), after.pop("updated_at")
        self.assertEqual(before, after)

    def test_watching_again_is_a_second_session_and_seconds_are_not_counted_twice(self):
        self.store.apply(watch(session="s1", ranges=[(0, 40)]))
        again = watch(session="s2", ranges=[(30, 90)])
        again["session"].update(started_at="2026-03-05T08:00:00Z", updated_at="2026-03-05T08:02:00Z")
        self.store.apply(again)
        video = self.store.video("AAAAAAAAAAA")
        self.assertEqual(video["watched_seconds"], 90.0)
        self.assertEqual((video["first_watched_at"], video["last_watched_at"]), ("2026-03-01T10:00:00Z", "2026-03-05T08:02:00Z"))

    def test_times_sent_as_milliseconds(self):
        op = watch()
        op["session"].update(started_at=1772359200000, updated_at=1772359260000)
        self.store.apply(op)
        self.assertEqual(self.store.video("AAAAAAAAAAA")["first_watched_at"], "2026-03-01T10:00:00Z")

    def test_the_day_is_the_day_where_it_was_watched(self):
        late = watch()  # 9:30 in the evening of 9 December in California is already the 10th in UTC
        late["session"].update(started_at="2026-12-10T05:30:00Z", updated_at="2026-12-10T05:40:00Z")
        self.store.apply(late)
        video = self.store.video("AAAAAAAAAAA")
        self.assertEqual((video["first_watched_day"], video["last_watched_day"]), ("2026-12-09", "2026-12-09"))
        self.assertEqual([v["id"] for v in self.store.list(before="2026-12-09")], ["AAAAAAAAAAA"])
        self.assertEqual(self.store.list(after="2026-12-10"), [])
        self.assertEqual(len(self.store.list(after="2026-12-10T05:00:00Z")), 1)

    def test_an_unknown_time_zone_falls_back_to_utc(self):
        odd = watch()
        odd["client"]["tz"] = "Mars/Olympus"
        odd["session"].update(started_at="2026-12-10T05:30:00Z", updated_at="2026-12-10T05:40:00Z")
        self.store.apply(odd)
        self.assertEqual(self.store.video("AAAAAAAAAAA")["last_watched_day"], "2026-12-10")

    def test_bad_records_are_refused(self):
        for bad in ({"type": "watch", "video": {"id": "short"}, "session": {"id": "s"}}, {"type": "watch", "video": {"id": "AAAAAAAAAAA"}, "session": {}}, {"type": "nope"}, "text"):
            with self.assertRaises(StoreError):
                self.store.apply(bad)
        self.assertEqual(self.store.count(), 0)


class Transcripts(LibraryCase):
    def test_a_transcript_is_stored_and_fills_in_the_details(self):
        self.store.apply(watch(title="page title"))
        self.store.apply(transcript(meta={"title": "Baking bread at home", "channel": "Kitchen", "duration": 600, "description": "A slow loaf.", "published": "2025-01-02"}))
        video = self.store.video("AAAAAAAAAAA")
        self.assertEqual((video["transcript_status"], video["transcript_lang"], video["transcript_kind"]), ("ok", "en", "manual"))
        self.assertEqual((video["title"], video["published"], video["transcript_words"]), ("Baking bread at home", "2025-01-02", 19))
        self.assertEqual(len(self.store.segments("AAAAAAAAAAA")), 3)

    def test_the_page_title_does_not_replace_the_fetched_one(self):
        self.store.apply(watch(title="first guess"))
        self.store.apply(transcript(meta={"title": "The real title", "channel": "Kitchen"}))
        self.store.apply(watch(title="(3) first guess", ranges=[(0, 50)]))
        self.assertEqual(self.store.video("AAAAAAAAAAA")["title"], "The real title")

    def test_a_failed_attempt_never_replaces_a_stored_transcript(self):
        self.store.apply(watch())
        self.store.apply(transcript())
        self.store.apply({"type": "transcript", "video_id": "AAAAAAAAAAA", "status": "none", "error": "gone"})
        self.assertEqual(self.store.video("AAAAAAAAAAA")["transcript_status"], "ok")
        self.assertEqual(len(self.store.segments("AAAAAAAAAAA")), 3)

    def test_a_transcript_that_arrives_before_its_watch_is_kept(self):
        self.store.apply(transcript())
        self.store.apply(watch())
        video = self.store.video("AAAAAAAAAAA")
        self.assertEqual((video["transcript_status"], video["watched_seconds"]), ("ok", 40.0))

    def test_retries_wait_longer_each_time_and_then_stop(self):
        self.store.apply(watch())
        self.assertEqual(self.store.due_transcripts(), ["AAAAAAAAAAA"])
        waits = []
        for _ in range(9):
            op = self.store.retry_op("AAAAAAAAAAA", "network down")
            self.store.apply(op)
            waits.append((op["status"], op.get("next_at")))
        self.assertEqual([status for status, _ in waits], ["pending"] * 8 + ["error"])
        self.assertEqual(sorted(w for _, w in waits[:8]), [w for _, w in waits[:8]])
        self.assertEqual(self.store.due_transcripts(), [])
        self.assertEqual(self.store.requeue(), 1)
        self.assertEqual(self.store.due_transcripts(), ["AAAAAAAAAAA"])

    def test_forget_removes_everything(self):
        self.store.apply(watch(title="Baking bread"))
        self.store.apply(transcript())
        self.assertTrue(self.store.apply({"type": "forget", "video_id": "AAAAAAAAAAA"})["removed"])
        self.assertIsNone(self.store.video("AAAAAAAAAAA"))
        self.assertEqual(self.store.search("bread dough"), [])
        self.assertEqual(self.store.segments("AAAAAAAAAAA"), [])
        for table in ("sessions", "video_index", "chunk_index", "transcripts"):
            self.assertEqual(self.store.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)


class Searching(LibraryCase):
    def setUp(self):
        super().setUp()
        library = {
            "AAAAAAAAAAA": ("Baking bread at home", "Kitchen", ["Bread needs flour, water, salt and yeast.", "Knead the dough for ten minutes.", "Let the dough rise until it doubles."]),
            "BBBBBBBBBBB": ("Sleep and caffeine", "Health Talk", ["Caffeine blocks the adenosine receptors.", "Stop drinking coffee eight hours before sleeping.", "Morning light sets the body clock."]),
            "CCCCCCCCCCC": ("A walk in the hills", "Outdoors", ["We packed bread and coffee for the walk.", "The path climbs steeply after the bridge."]),
        }
        for day, (video_id, (title, channel, lines)) in enumerate(library.items(), 1):
            op = watch(video_id, session=f"s{day}", title=title, channel=channel)
            op["session"].update(started_at=f"2026-03-0{day}T10:00:00Z", updated_at=f"2026-03-0{day}T10:05:00Z")
            self.store.apply(op)
            self.store.apply(transcript(video_id, lines))

    def ids(self, query, **filters):
        return [video["id"] for video in self.store.search(query, **filters)]

    def test_what_was_said_finds_the_video(self):
        self.assertEqual(self.ids("adenosine receptors")[0], "BBBBBBBBBBB")
        self.assertEqual(self.ids("how long should I knead dough")[0], "AAAAAAAAAAA")

    def test_word_forms_match(self):
        self.assertEqual(self.ids("kneading")[0], "AAAAAAAAAAA")
        self.assertEqual(self.ids("sleeps")[0], "BBBBBBBBBBB")

    def test_a_title_match_outranks_a_passing_mention(self):
        self.assertEqual(self.ids("bread")[:2], ["AAAAAAAAAAA", "CCCCCCCCCCC"])

    def test_a_video_about_all_the_words_outranks_one_about_some(self):
        self.assertEqual(self.ids("coffee before sleeping")[0], "BBBBBBBBBBB")

    def test_channel_names_are_searchable(self):
        self.assertEqual(self.ids("Outdoors"), ["CCCCCCCCCCC"])

    def test_quoted_words_must_be_together(self):
        self.assertEqual(self.ids('"body clock"'), ["BBBBBBBBBBB"])
        self.assertEqual(self.ids('"clock body"'), [])

    def test_moments_point_into_the_transcript(self):
        hit = self.store.search("adenosine")[0]
        self.assertEqual(hit["moments"][0]["start"], 0.0)
        self.assertIn("adenosine", hit["moments"][0]["text"])

    def test_filters(self):
        self.assertEqual(self.ids("bread", after="2026-03-02"), ["CCCCCCCCCCC"])
        self.assertEqual(self.ids("bread", before="2026-03-01"), ["AAAAAAAAAAA"])
        self.assertEqual(self.ids("bread", channel="kitch"), ["AAAAAAAAAAA"])

    def test_odd_queries_do_not_break(self):
        for query in ('"', "a AND (b", "*", "-", "NEAR(", "日本語", "", "the of and"):
            self.store.search(query)

    def test_list_is_newest_first(self):
        self.assertEqual([v["id"] for v in self.store.list()], ["CCCCCCCCCCC", "BBBBBBBBBBB", "AAAAAAAAAAA"])
        self.assertEqual(self.store.count(channel="Kitchen"), 1)

    def test_a_second_connection_sees_the_same_library(self):
        other = Store()
        self.assertEqual(other.count(), 3)
        other.close()


class Outbox(LibraryCase):
    def test_queued_ops_keep_their_order_until_done(self):
        self.store.apply(watch(), queue=True)
        self.store.apply(transcript(), queue=True)
        rows = self.store.outbox()
        self.assertEqual(len(rows), 2)
        self.assertIn('"type":"watch"', rows[0]["payload"])
        self.store.outbox_done(rows[0]["seq"])
        self.assertEqual(self.store.outbox_size(), 1)

    def test_a_refused_op_is_not_queued(self):
        with self.assertRaises(StoreError):
            self.store.apply({"type": "watch", "video": {"id": "bad"}, "session": {"id": "s"}}, queue=True)
        self.assertEqual(self.store.outbox_size(), 0)


class OtherDevices(LibraryCase):
    """Videos known only from YouTube's own history: the day, and how far the video got."""

    def test_a_history_entry_is_a_watched_video(self):
        self.store.apply(history(position=1692, title="A long talk", channel="Lectures", duration=3600))
        video = self.store.video("AAAAAAAAAAA")
        self.assertEqual((video["title"], video["channel"], video["duration"]), ("A long talk", "Lectures", 3600.0))
        self.assertEqual((video["watched_seconds"], video["history_seconds"], video["watched_ranges"]), (1692.0, 1692.0, []))
        self.assertEqual(video["transcript_status"], "pending")
        # Only the day is known, so the time is midday there: 12:00 in California is 20:00 UTC.
        self.assertEqual((video["first_watched_at"], video["first_watched_day"], video["last_watched_day"]), ("2026-03-01T20:00:00Z", "2026-03-01", "2026-03-01"))
        self.assertEqual([v["id"] for v in self.store.list(after="2026-03-01", before="2026-03-01")], ["AAAAAAAAAAA"])

    def test_a_video_seen_in_the_list_today_gets_the_time_it_was_seen(self):
        self.store.apply(history(day="2026-03-01", seen_at=1772395200000))  # 12:00 in California, sent as milliseconds
        self.store.apply(history(day="2026-03-01", position=900, seen_at=1772402400000))  # two hours later, further on
        video = self.store.video("AAAAAAAAAAA")
        self.assertEqual((video["first_watched_at"], video["last_watched_at"]), ("2026-03-01T20:00:00Z", "2026-03-01T22:00:00Z"))
        self.assertEqual(video["history_seconds"], 900.0)

    def test_a_finished_video_reached_its_end(self):
        self.store.apply(history(position=None, finished=True, duration=720))
        self.assertEqual(self.store.video("AAAAAAAAAAA")["history_seconds"], 720.0)

    def test_the_same_entry_again_changes_nothing_and_the_position_never_goes_back(self):
        self.store.apply(history(position=600))
        before = self.store.video("AAAAAAAAAAA")
        self.store.apply(history(position=600))
        self.store.apply(history(position=45))  # the video was started again from the beginning
        after = self.store.video("AAAAAAAAAAA")
        before.pop("updated_at"), after.pop("updated_at")
        self.assertEqual(before, after)
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0], 1)

    def test_each_day_the_video_is_listed_under_is_kept(self):
        self.store.apply(history(day="2026-03-01", position=300))
        self.store.apply(history(day="2026-03-04", position=900))
        video = self.store.video("AAAAAAAAAAA")
        self.assertEqual((video["first_watched_day"], video["last_watched_day"], video["history_seconds"]), ("2026-03-01", "2026-03-04", 900.0))

    def test_a_video_also_played_in_the_browser_is_not_counted_twice(self):
        self.store.apply(watch(ranges=[(0, 40)], duration=3600))  # measured on 1 March, 02:00 in California
        self.store.apply(history(day="2026-03-01", position=40))  # the same viewing, as YouTube lists it
        video = self.store.video("AAAAAAAAAAA")
        self.assertEqual((video["watched_seconds"], video["watched_ranges"], video["history_seconds"]), (40.0, [[0.0, 40.0]], 40.0))
        self.assertEqual((video["first_watched_at"], video["last_watched_at"]), ("2026-03-01T10:00:00Z", "2026-03-01T10:05:00Z"), "the measured times stand")

    def test_carried_on_elsewhere_the_video_got_further_than_the_browser_played(self):
        self.store.apply(watch(ranges=[(0, 40)], duration=3600))
        self.store.apply(history(day="2026-03-02", position=1800))  # the next day, on a phone
        video = self.store.video("AAAAAAAAAAA")
        self.assertEqual((video["watched_seconds"], video["history_seconds"], video["watched_ranges"]), (1800.0, 1800.0, [[0.0, 40.0]]))
        self.assertEqual((video["first_watched_day"], video["last_watched_day"]), ("2026-03-01", "2026-03-02"))

    def test_a_position_past_the_end_is_the_end(self):
        self.store.apply(history(position=5000, duration=3600))
        self.assertEqual(self.store.video("AAAAAAAAAAA")["watched_seconds"], 3600.0)

    def test_a_history_entry_without_a_day_is_refused(self):
        for day in (None, "", "yesterday", "2026-3-1"):
            with self.assertRaises(StoreError):
                self.store.apply(history(day=day))
        self.assertEqual(self.store.count(), 0)

    def test_forget_removes_history_entries_too(self):
        self.store.apply(history())
        self.store.apply({"type": "forget", "video_id": "AAAAAAAAAAA"})
        self.assertEqual((self.store.count(), self.store.db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]), (0, 0))

    def test_a_library_made_before_history_entries_gains_the_columns(self):
        self.store.close()
        paths.db_path().unlink()
        old = sqlite3.connect(paths.db_path())
        old.executescript(
            "CREATE TABLE videos (id TEXT PRIMARY KEY, title TEXT NOT NULL DEFAULT '', channel TEXT NOT NULL DEFAULT '', channel_id TEXT, "
            "duration REAL, kind TEXT NOT NULL DEFAULT 'video', is_live INTEGER NOT NULL DEFAULT 0, description TEXT NOT NULL DEFAULT '', "
            "published TEXT, meta_final INTEGER NOT NULL DEFAULT 0, first_watched_at TEXT, last_watched_at TEXT, first_watched_day TEXT, "
            "last_watched_day TEXT, watched_seconds REAL NOT NULL DEFAULT 0, watched_ranges TEXT NOT NULL DEFAULT '[]', "
            "transcript_status TEXT NOT NULL DEFAULT 'pending', transcript_lang TEXT, transcript_kind TEXT, transcript_source TEXT, "
            "transcript_words INTEGER NOT NULL DEFAULT 0, transcript_chars INTEGER NOT NULL DEFAULT 0, transcript_at TEXT, "
            "transcript_attempts INTEGER NOT NULL DEFAULT 0, transcript_next_at TEXT, transcript_error TEXT, updated_at TEXT);"
            "CREATE TABLE sessions (id TEXT PRIMARY KEY, video_id TEXT NOT NULL, started_at TEXT, updated_at TEXT, "
            "seconds REAL NOT NULL DEFAULT 0, ranges TEXT NOT NULL DEFAULT '[]', browser TEXT, tz TEXT);"
            "INSERT INTO videos (id, title, watched_seconds, watched_ranges) VALUES ('BBBBBBBBBBB', 'Kept', 40, '[[0, 40]]');"
            "INSERT INTO sessions (id, video_id, started_at, updated_at, seconds, ranges) VALUES ('old', 'BBBBBBBBBBB', '2026-02-01T10:00:00Z', '2026-02-01T10:05:00Z', 40, '[[0, 40]]');"
        )
        old.commit()
        old.close()
        self.store = Store()
        self.store.apply(history("BBBBBBBBBBB", day="2026-03-01", position=900))
        video = self.store.video("BBBBBBBBBBB")
        self.assertEqual((video["title"], video["watched_seconds"], video["history_seconds"], video["watched_ranges"]), ("Kept", 900.0, 900.0, [[0.0, 40.0]]))
        self.assertEqual((video["first_watched_day"], video["last_watched_day"]), ("2026-02-01", "2026-03-01"))


class WatchLater(LibraryCase):
    """Videos on the Watch Later list are kept with their transcripts, apart from the watched ones."""

    def ids(self, **options):
        return [video["id"] for video in self.store.list(**options)]

    def test_a_saved_video_is_kept_and_is_not_a_watched_one(self):
        self.assertTrue(self.store.apply(save(title="A talk for later", channel="Conference", duration=1800))["new"])
        video = self.store.video("AAAAAAAAAAA")
        self.assertEqual((video["title"], video["channel"], video["duration"]), ("A talk for later", "Conference", 1800.0))
        self.assertEqual((video["saved_at"], video["saved_day"], video["saved_place"], video["saved_position"]), ("2026-03-10T18:00:00Z", "2026-03-10", 1, None))
        self.assertEqual((video["last_watched_at"], video["watched_seconds"], video["transcript_status"]), (None, 0.0, "pending"))
        self.assertEqual((self.ids(), self.ids(saved=True)), ([], ["AAAAAAAAAAA"]))
        self.assertEqual((self.store.count(), self.store.count(saved=True), self.store.count(saved=False)), (1, 1, 0))
        stats = self.store.stats()
        self.assertEqual((stats["videos"], stats["saved"], stats["pending"]), (1, 1, 1))
        self.assertEqual(self.store.due_transcripts(), ["AAAAAAAAAAA"])

    def test_the_day_is_the_day_where_the_list_was_read(self):
        self.store.apply(save(at=1796880600000))  # 05:30 UTC on 10 December, the evening of the 9th in California
        video = self.store.video("AAAAAAAAAAA")
        self.assertEqual((video["saved_at"], video["saved_day"]), ("2026-12-10T05:30:00Z", "2026-12-09"))
        self.assertEqual((self.ids(saved=True, before="2026-12-09"), self.ids(saved=True, after="2026-12-10")), (["AAAAAAAAAAA"], []))

    def test_watching_it_makes_it_a_watched_video(self):
        self.store.apply(save(title="A talk for later"))
        self.store.apply(watch())
        self.assertEqual((self.ids(), self.ids(saved=True), self.store.stats()["saved"]), (["AAAAAAAAAAA"], [], 0))
        self.assertEqual(self.store.video("AAAAAAAAAAA")["saved_at"], "2026-03-10T18:00:00Z")

    def test_a_watched_video_put_on_the_list_stays_a_watched_one(self):
        self.store.apply(watch(title="Baking bread"))
        self.assertFalse(self.store.apply(save())["new"])
        self.assertEqual((self.ids(), self.ids(saved=True), self.store.count(saved=False)), (["AAAAAAAAAAA"], [], 1))

    def test_read_again_it_keeps_its_first_time_and_place_and_the_furthest_it_played(self):
        self.store.apply(save(at="2026-03-10T18:00:00Z", place=7, position=300, duration=1800))
        self.store.apply(save(at="2026-03-12T09:00:00Z", place=3, position=120))
        self.store.apply(save(at="2026-03-14T09:00:00Z", place=2))
        video = self.store.video("AAAAAAAAAAA")
        self.assertEqual((video["saved_at"], video["saved_place"], video["saved_position"]), ("2026-03-10T18:00:00Z", 7, 300.0))
        # Another browser that read the list earlier.
        self.store.apply(save(at="2026-03-09T08:00:00Z", place=5, position=900))
        video = self.store.video("AAAAAAAAAAA")
        self.assertEqual((video["saved_at"], video["saved_day"], video["saved_place"], video["saved_position"]), ("2026-03-09T08:00:00Z", "2026-03-09", 5, 900.0))

    def test_how_far_it_played_stops_at_the_end(self):
        self.store.apply(save("AAAAAAAAAAA", position=5000, duration=1800))
        self.store.apply(save("BBBBBBBBBBB", finished=True, duration=720))
        self.store.apply(save("CCCCCCCCCCC", finished=True))  # its length is not known yet
        self.store.apply(save("DDDDDDDDDDD", position=0, duration=600))
        self.assertEqual([self.store.video(video_id)["saved_position"] for video_id in ("AAAAAAAAAAA", "BBBBBBBBBBB", "CCCCCCCCCCC", "DDDDDDDDDDD")], [1800.0, 720.0, None, None])

    def test_the_list_keeps_its_order_and_later_additions_come_first(self):
        for place, video_id in enumerate(("CCCCCCCCCCC", "AAAAAAAAAAA", "BBBBBBBBBBB"), 1):
            self.store.apply(save(video_id, place=place))
        self.assertEqual(self.ids(saved=True), ["CCCCCCCCCCC", "AAAAAAAAAAA", "BBBBBBBBBBB"])
        self.store.apply(save("DDDDDDDDDDD", at="2026-03-11T18:00:00Z", place=4))
        self.assertEqual(self.ids(saved=True), ["DDDDDDDDDDD", "CCCCCCCCCCC", "AAAAAAAAAAA", "BBBBBBBBBBB"])
        self.assertEqual(self.ids(saved=True, limit=2, offset=1), ["CCCCCCCCCCC", "AAAAAAAAAAA"])

    def test_transcripts_of_watched_videos_are_fetched_first_then_the_list_in_order(self):
        self.store.apply(save("BBBBBBBBBBB", place=2))
        self.store.apply(save("AAAAAAAAAAA", place=1))
        self.store.apply(watch("CCCCCCCCCCC", session="c1"))
        self.assertEqual(self.store.due_transcripts(), ["CCCCCCCCCCC", "AAAAAAAAAAA", "BBBBBBBBBBB"])

    def test_saved_videos_are_searched_with_the_rest_but_have_no_day_watched(self):
        self.store.apply(save(title="Sourdough for later", duration=600))
        self.store.apply(transcript())
        self.store.apply(watch("BBBBBBBBBBB", session="b1", title="Knead dough by hand"))
        self.assertEqual({video["id"] for video in self.store.search("knead dough")}, {"AAAAAAAAAAA", "BBBBBBBBBBB"})
        self.assertEqual([video["id"] for video in self.store.search("knead dough", after="2026-01-01")], ["BBBBBBBBBBB"])

    def test_forgotten_it_stays_gone_while_it_is_on_the_list_and_playing_it_brings_it_back(self):
        self.store.apply(save())
        self.store.apply({"type": "forget", "video_id": "AAAAAAAAAAA", "at": "2026-03-11T00:00:00Z"})
        self.assertEqual(self.store.apply(save(at="2026-03-12T18:00:00Z")).get("ignored"), "forgotten")
        self.assertEqual(self.store.count(), 0)
        again = watch()
        again["session"].update(started_at="2026-03-13T10:00:00Z", updated_at="2026-03-13T10:05:00Z")
        self.assertTrue(self.store.apply(again)["new"])
        self.assertEqual((self.ids(), self.ids(saved=True)), (["AAAAAAAAAAA"], []))

    def test_bad_records_are_refused(self):
        with self.assertRaises(StoreError):
            self.store.apply({"type": "save", "video": {"id": "nope"}})
        with self.assertRaises(StoreError):
            self.store.apply({"type": "save"})
        # Odd values are left out, not stored.
        self.store.apply({"type": "save", "video": {"id": "AAAAAAAAAAA", "duration": "long"}, "place": "first", "position": True})
        video = self.store.video("AAAAAAAAAAA")
        self.assertEqual((video["duration"], video["saved_place"], video["saved_position"]), (None, None, None))
        self.assertRegex(video["saved_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")

    @unittest.skipIf(sqlite3.sqlite_version_info < (3, 35), "this SQLite cannot drop a column")
    def test_a_library_made_before_watch_later_gains_the_columns(self):
        self.store.apply(watch(title="Kept"))
        self.store.close()
        old = sqlite3.connect(paths.db_path())
        for column in ("saved_at", "saved_day", "saved_place", "saved_position"):
            old.execute(f"ALTER TABLE videos DROP COLUMN {column}")
        old.commit()
        old.close()
        self.store = Store()
        self.store.apply(save("BBBBBBBBBBB", title="For later"))
        self.assertEqual((self.ids(), self.ids(saved=True), self.store.stats()["saved"]), (["AAAAAAAAAAA"], ["BBBBBBBBBBB"], 1))


class Forgetting(LibraryCase):
    """A forgotten video stays gone: YouTube's history goes on listing it, and late records arrive."""

    def forget(self, at="2026-03-02T05:00:00Z", **options):  # 9 PM on March 1 in Los Angeles
        return self.store.apply({"type": "forget", "video_id": "AAAAAAAAAAA", "at": at}, **options)

    def sessions(self):
        return self.store.db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]

    def test_youtubes_history_does_not_bring_a_forgotten_video_back(self):
        self.store.apply(history(day="2026-03-01"))
        self.forget()
        for day in ("2026-02-27", "2026-03-01"):
            self.assertEqual(self.store.apply(history(day=day, position=900)).get("ignored"), "forgotten")
        self.assertEqual((self.store.count(), self.sessions()), (0, 0))

    def test_a_history_entry_from_a_later_day_counts_again(self):
        self.store.apply(history(day="2026-03-01"))
        self.forget()
        # March 2 where the viewer is, though the forgetting was already on March 2 by UTC.
        self.assertTrue(self.store.apply(history(day="2026-03-02", position=300))["new"])
        self.assertEqual(self.store.apply(history(day="2026-03-01")).get("ignored"), "forgotten")
        self.assertEqual((self.store.count(), self.sessions()), (1, 1))

    def test_playing_it_again_in_the_browser_brings_it_back(self):
        self.store.apply(watch())
        self.forget(at="2026-03-01T11:00:00Z")
        # A report from before the forgetting that arrives late.
        self.assertEqual(self.store.apply(watch(ranges=[(0, 90)])).get("ignored"), "forgotten")
        self.assertEqual(self.store.count(), 0)
        again = watch(session="s2", ranges=[(0, 45)])
        again["session"].update(started_at="2026-03-01T12:00:00Z", updated_at="2026-03-01T12:01:00Z")
        self.assertTrue(self.store.apply(again)["new"])
        self.assertEqual(self.store.video("AAAAAAAAAAA")["watched_seconds"], 45)

    def test_a_transcript_that_arrives_after_the_forgetting_is_dropped(self):
        self.store.apply(watch())
        self.forget()
        self.assertEqual(self.store.apply(transcript()).get("ignored"), "forgotten")
        self.assertEqual(self.store.count(), 0)

    def test_the_time_of_forgetting_travels_with_the_record(self):
        self.store.apply(watch())
        self.store.apply({"type": "forget", "video_id": "AAAAAAAAAAA"}, queue=True)
        sent = json.loads(self.store.outbox()[-1]["payload"])
        self.assertRegex(sent["at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        other = Store(self.home / "other" / "rewind.db")
        try:
            other.apply(watch())
            other.apply(sent)
            self.assertEqual(other._forgotten_at("AAAAAAAAAAA"), sent["at"])
            self.assertEqual(other.count(), 0)
        finally:
            other.close()

    def test_forgetting_again_keeps_the_later_time(self):
        self.forget(at="2026-03-05T00:00:00Z")
        self.forget(at="2026-03-01T00:00:00Z")
        self.assertEqual(self.store._forgotten_at("AAAAAAAAAAA"), "2026-03-05T00:00:00Z")


if __name__ == "__main__":
    unittest.main()
