"""Searching by meaning: passages, stored vectors and the two readings put together.

The model is stood in for by vectors written by hand, so nothing is fetched and the tests run
without the optional packages' model."""
import os
import tempfile
import unittest
from unittest import mock

try:
    import numpy as np
except ImportError:  # the optional packages are not installed
    np = None

from rewind_context import embed, text
from rewind_context.store import Store, StoreError


def speech(words, per_line=10, seconds=4.0):
    words = words.split()
    return [[i / per_line * seconds, seconds, " ".join(words[i : i + per_line])] for i in range(0, len(words), per_line)]


class Passages(unittest.TestCase):
    def test_pieces_repeat_their_ends_and_keep_their_times(self):
        segments = speech(" ".join(f"w{i}" for i in range(300)))
        pieces = text.passages(segments, words=120, overlap=30)
        self.assertEqual([len(piece.split()) for _start, piece in pieces], [120, 120, 120])
        self.assertEqual(pieces[1][1].split()[0], "w90")
        self.assertEqual(pieces[1][0], 36.0)  # word 90 is in the line that starts at 36 s
        self.assertEqual(pieces[2][1].split()[-1], "w299")

    def test_a_tail_that_only_repeats_is_left_out(self):
        pieces = text.passages(speech(" ".join(f"w{i}" for i in range(115))), words=120, overlap=30)
        self.assertEqual(len(pieces), 1)
        self.assertEqual(text.passages([], 120, 30), [])

    def test_a_short_transcript_is_one_passage(self):
        self.assertEqual(text.passages([[2.0, 1.0, "hello there"]], 120, 30), [(2.0, "hello there")])


@unittest.skipIf(np is None, "numpy is not installed")
class StoredVectors(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        # The worker writes its log into the library folder: this one, never the real one.
        home = mock.patch.dict(os.environ, {"REWIND_HOME": self.dir.name})
        home.start()
        self.addCleanup(home.stop)
        self.store = Store(os.path.join(self.dir.name, "rewind.db"))
        self.addCleanup(self.store.close)

    def add(self, video_id, title, words, watched=30.0, duration=600.0):
        self.store.apply({"type": "watch", "video": {"id": video_id, "title": title, "channel": "Channel", "duration": duration},
                          "session": {"id": "s-" + video_id, "seconds": watched, "ranges": [[0, watched]]}})
        self.store.apply({"type": "transcript", "video_id": video_id, "status": "ok", "segments": speech(words), "lang": "en", "kind": "auto"})

    def vectors(self, video_id, rows):
        rows = np.asarray(rows, dtype=np.float32)
        starts = [start for start, _text in self.store.passages(video_id)]
        return {"type": "embedding", "video_id": video_id, "key": embed.KEY, "dim": rows.shape[1],
                "starts": starts, "vectors": embed.to_text(embed.pack(rows))}

    def test_vectors_are_stored_and_counted(self):
        self.add("aaaaaaaaaaa", "Bread", "flour water salt yeast " * 10)
        self.assertEqual(self.store.without_vectors(embed.KEY), ["aaaaaaaaaaa"])
        result = self.store.apply(self.vectors("aaaaaaaaaaa", [[1, 0, 0, 0]]))
        self.assertEqual(result["passages"], 1)
        self.assertEqual(self.store.without_vectors(embed.KEY), [])
        self.assertEqual(self.store.stats()["with_vectors"], 1)

    def test_vectors_made_for_another_transcript_are_ignored(self):
        self.add("aaaaaaaaaaa", "Bread", "flour water salt yeast " * 10)
        op = self.vectors("aaaaaaaaaaa", [[1, 0, 0, 0], [0, 1, 0, 0]])
        op["starts"] = [0.0, 50.0]
        self.assertEqual(self.store.apply(op).get("ignored"), "not this transcript")
        self.assertEqual(self.store.stats()["with_vectors"], 0)

    def test_broken_vectors_are_refused(self):
        self.add("aaaaaaaaaaa", "Bread", "flour water salt yeast " * 10)
        op = self.vectors("aaaaaaaaaaa", [[1, 0, 0, 0]])
        op["vectors"] = op["vectors"][:-4]
        with self.assertRaises(StoreError):
            self.store.apply(op)

    def test_a_new_transcript_drops_the_old_vectors(self):
        self.add("aaaaaaaaaaa", "Bread", "flour water salt yeast " * 10)
        self.store.apply(self.vectors("aaaaaaaaaaa", [[1, 0, 0, 0]]))
        self.store.apply({"type": "transcript", "video_id": "aaaaaaaaaaa", "status": "ok", "segments": speech("other words now " * 10)})
        self.assertEqual(self.store.without_vectors(embed.KEY), ["aaaaaaaaaaa"])

    def test_forgetting_removes_the_vectors(self):
        self.add("aaaaaaaaaaa", "Bread", "flour water salt yeast " * 10)
        self.store.apply(self.vectors("aaaaaaaaaaa", [[1, 0, 0, 0]]))
        self.store.apply({"type": "forget", "video_id": "aaaaaaaaaaa"})
        self.assertEqual(self.store.stats()["with_vectors"], 0)

    def test_meaning_finds_a_video_that_shares_no_word_with_the_question(self):
        self.add("aaaaaaaaaaa", "Bread", "flour water salt yeast " * 10)
        self.add("bbbbbbbbbbb", "Sailing", "wind sail rope harbour " * 10)
        self.store.apply(self.vectors("aaaaaaaaaaa", [[1, 0, 0, 0]]))
        self.store.apply(self.vectors("bbbbbbbbbbb", [[0, 1, 0, 0]]))
        self.assertEqual(self.store.search("baking a loaf"), [])
        found = self.store.search("baking a loaf", vector=[0.9, 0.1, 0, 0])
        self.assertEqual([video["id"] for video in found], ["aaaaaaaaaaa"])
        self.assertEqual(found[0]["moments"][0]["start"], 0.0)
        self.assertIn("flour", found[0]["moments"][0]["text"])

    def test_a_video_high_in_both_readings_comes_first(self):
        self.add("aaaaaaaaaaa", "Bread", "flour water salt yeast " * 10)
        self.add("bbbbbbbbbbb", "Sailing", "wind sail rope harbour flour " * 10)
        self.add("ccccccccccc", "Ovens", "heat stone steam crust " * 10)
        self.store.apply(self.vectors("aaaaaaaaaaa", [[1, 0, 0, 0]]))
        self.store.apply(self.vectors("bbbbbbbbbbb", [[0.35, 0.9368, 0, 0]]))  # somewhat near, found by its word
        self.store.apply(self.vectors("ccccccccccc", [[0.8, 0, 0.6, 0]]))
        found = self.store.search("flour", vector=[1, 0, 0, 0])
        self.assertEqual(found[0]["id"], "aaaaaaaaaaa")
        self.assertEqual({video["id"] for video in found}, {"aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc"})

    def test_of_two_alike_the_one_watched_more_comes_first(self):
        self.add("aaaaaaaaaaa", "Bread one", "flour water salt yeast " * 10, watched=40)
        self.add("bbbbbbbbbbb", "Bread two", "flour water salt yeast " * 10, watched=600)
        self.store.apply(self.vectors("aaaaaaaaaaa", [[1, 0, 0, 0]]))
        self.store.apply(self.vectors("bbbbbbbbbbb", [[1, 0, 0, 0]]))
        found = self.store.search("something else entirely", vector=[1, 0, 0, 0])
        self.assertEqual([video["id"] for video in found], ["bbbbbbbbbbb", "aaaaaaaaaaa"])

    def test_filters_hold_for_meaning_too(self):
        self.add("aaaaaaaaaaa", "Bread", "flour water salt yeast " * 10)
        self.store.apply(self.vectors("aaaaaaaaaaa", [[1, 0, 0, 0]]))
        self.assertEqual(self.store.search("loaf", vector=[1, 0, 0, 0], channel="Nobody"), [])
        self.assertEqual(len(self.store.search("loaf", vector=[1, 0, 0, 0], channel="Channel")), 1)

    def test_a_passage_far_from_the_question_does_not_count(self):
        self.add("aaaaaaaaaaa", "Bread", "flour water salt yeast " * 10)
        self.store.apply(self.vectors("aaaaaaaaaaa", [[1, 0, 0, 0]]))
        self.assertEqual(self.store.search("pastry", vector=[0.1, 0.99, 0, 0]), [])

    def test_the_worker_embeds_what_has_no_vectors_and_queues_them(self):
        from rewind_context import worker

        class Stand:
            def passages(self, texts):
                self.texts = list(texts)
                return np.tile(np.asarray([[0, 0, 1, 0]], dtype=np.float32), (len(texts), 1))

        self.add("aaaaaaaaaaa", "Bread", "flour water salt yeast " * 10)
        stand = Stand()
        cfg = {"semantic": "auto", "embed_passages": True, "forward_command": ["cat"]}
        self.assertEqual(worker.embed_due(self.store, cfg, embedder=stand), 1)
        self.assertTrue(stand.texts[0].startswith("Bread | Channel\nflour"))
        self.assertEqual(worker.embed_due(self.store, cfg, embedder=stand), 0)
        self.assertIn('"type":"embedding"', self.store.outbox()[-1]["payload"])
        self.assertEqual(worker.embed_due(self.store, {"semantic": "off"}, embedder=stand), 0)

    def test_a_near_passage_outranks_a_video_found_by_one_word(self):
        self.add("aaaaaaaaaaa", "Bread", "flour water salt yeast " * 10)
        self.add("bbbbbbbbbbb", "Sailing", "wind sail rope harbour loaf " * 10)
        self.store.apply(self.vectors("aaaaaaaaaaa", [[1, 0, 0, 0]]))
        self.store.apply(self.vectors("bbbbbbbbbbb", [[0.35, 0.9368, 0, 0]]))
        found = self.store.search("loaf", vector=[1, 0, 0, 0])
        self.assertEqual([video["id"] for video in found], ["aaaaaaaaaaa", "bbbbbbbbbbb"])
        self.assertEqual(found[0]["closeness"], 1.0)
        self.assertNotIn("closeness", found[1])

    def test_a_stray_word_does_not_bring_up_a_video_nothing_in_which_is_near(self):
        self.add("aaaaaaaaaaa", "Bread", "flour water salt yeast test " * 10)
        self.store.apply(self.vectors("aaaaaaaaaaa", [[1, 0, 0, 0]]))
        far = [0.1, 0.99, 0, 0]
        self.assertEqual(self.store.search("a test about bicycles", vector=far), [])
        # Quoted words are asked for as they stand, and a video without vectors is judged by its words.
        self.assertEqual(len(self.store.search('"test" about bicycles', vector=far)), 1)
        self.add("bbbbbbbbbbb", "Sailing", "wind sail rope harbour test " * 10)
        self.assertEqual([video["id"] for video in self.store.search("a test about bicycles", vector=far)], ["bbbbbbbbbbb"])

    def test_a_video_in_another_language_is_still_found_by_its_words(self):
        self.store.apply({"type": "watch", "video": {"id": "ccccccccccc", "title": "שיחה", "channel": "Channel", "duration": 600.0},
                          "session": {"id": "s-c", "seconds": 30.0, "ranges": [[0, 30]]}})
        self.store.apply({"type": "transcript", "video_id": "ccccccccccc", "status": "ok", "segments": speech("שלום עולם בדיקה " * 10), "lang": "iw", "kind": "auto"})
        self.store.apply(self.vectors("ccccccccccc", [[1, 0, 0, 0]]))
        self.assertEqual(len(self.store.search("בדיקה", vector=[0.1, 0.99, 0, 0])), 1)

    def test_without_a_vector_the_words_decide_as_before(self):
        self.add("aaaaaaaaaaa", "Bread", "flour water salt yeast " * 10)
        self.add("bbbbbbbbbbb", "Flour mills", "flour flour flour grain stone " * 10)
        self.store.apply(self.vectors("aaaaaaaaaaa", [[1, 0, 0, 0]]))
        found = self.store.search("flour mills")
        self.assertEqual(found[0]["id"], "bbbbbbbbbbb")
        self.assertTrue(all("closeness" not in video for video in found))

    def test_a_receiving_machine_knows_when_it_has_work_of_its_own(self):
        from rewind_context import worker

        self.add("aaaaaaaaaaa", "Bread", "flour water salt yeast " * 10)
        self.assertFalse(worker.has_own_work(self.store, {"semantic": "off", "summarize": "off"}))
        self.assertFalse(worker.has_own_work(self.store, {"semantic": "auto", "embed_passages": False, "summarize": "off"}))

    def summary(self, video_id, row):
        self.store.apply({"type": "summary", "video_id": video_id, "summary": "An entry about the whole video.", "topics": "one, two"})
        return self.store.apply({"type": "summary_vector", "video_id": video_id, "key": embed.SUMMARY_KEY, "dim": 4,
                                 "vector": embed.to_text(embed.pack(np.asarray([row], dtype=np.float32)))})

    def test_a_question_near_the_summary_finds_the_video(self):
        self.add("aaaaaaaaaaa", "Bread", "flour water salt yeast " * 10)
        self.store.apply(self.vectors("aaaaaaaaaaa", [[1, 0, 0, 0]]))
        self.assertTrue(self.summary("aaaaaaaaaaa", [0, 0, 1, 0])["summary_vector"])
        found = self.store.search("the craft as a whole", vector=[0, 0, 1, 0])
        self.assertEqual([video["id"] for video in found], ["aaaaaaaaaaa"])
        self.assertEqual(found[0]["closeness"], 1.0)
        self.assertEqual(found[0]["moments"], [])  # a summary is about the whole video: no moment
        self.assertEqual(self.store.stats()["with_summary_vector"], 1)

    def test_a_summary_vector_goes_with_its_summary(self):
        self.add("aaaaaaaaaaa", "Bread", "flour water salt yeast " * 10)
        self.summary("aaaaaaaaaaa", [0, 0, 1, 0])
        self.assertEqual(self.store.without_summary_vector(embed.SUMMARY_KEY), [])
        # A new summary, a new transcript and forgetting each take the old vector away.
        self.store.apply({"type": "summary", "video_id": "aaaaaaaaaaa", "summary": "Another entry."})
        self.assertEqual(self.store.without_summary_vector(embed.SUMMARY_KEY), ["aaaaaaaaaaa"])
        self.summary("aaaaaaaaaaa", [0, 0, 1, 0])
        self.store.apply({"type": "transcript", "video_id": "aaaaaaaaaaa", "status": "ok", "segments": speech("other words now " * 10)})
        self.assertEqual(self.store.stats()["with_summary_vector"], 0)
        stale = {"type": "summary_vector", "video_id": "aaaaaaaaaaa", "key": embed.SUMMARY_KEY, "dim": 4,
                 "vector": embed.to_text(embed.pack(np.asarray([[1, 0, 0, 0]], dtype=np.float32)))}
        self.assertEqual(self.store.apply(stale).get("ignored"), "not this summary")

    def test_the_worker_embeds_a_summary_even_where_passages_come_from_elsewhere(self):
        from rewind_context import worker

        class Stand:
            def passages(self, texts):
                self.texts = list(texts)
                return np.tile(np.asarray([[0, 0, 1, 0]], dtype=np.float32), (len(texts), 1))

        self.add("aaaaaaaaaaa", "Bread", "flour water salt yeast " * 10)
        self.store.apply({"type": "summary", "video_id": "aaaaaaaaaaa", "summary": "An entry about bread.", "topics": "flour, yeast"})
        stand = Stand()
        cfg = {"semantic": "auto", "embed_passages": False}
        self.assertEqual(worker.embed_due(self.store, cfg, embedder=stand), 1)
        self.assertEqual(stand.texts, ["Bread | Channel\nAn entry about bread.\nTopics: flour, yeast"])
        self.assertEqual(self.store.stats()["with_vectors"], 0)
        self.assertEqual(worker.embed_due(self.store, cfg, embedder=stand), 0)

    def test_sent_vectors_arrive_the_same(self):
        rows = np.asarray([[0.6, 0.8, 0, 0], [0, 0, 1, 0]], dtype=np.float32)
        back = embed.unpack(embed.from_text(embed.to_text(embed.pack(rows))), 4)
        self.assertTrue(np.allclose(back, rows, atol=1e-3))


if __name__ == "__main__":
    unittest.main()
