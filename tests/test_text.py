import json
import unittest

import helpers  # noqa: F401
from rewind_context import text


class Ranges(unittest.TestCase):
    def test_merge_joins_overlaps_and_sorts(self):
        self.assertEqual(text.merge_ranges([[50, 60], [0, 10], [9, 20], [20.3, 25]]), [[0, 25], [50, 60]])

    def test_merge_drops_empty_and_bad_ranges(self):
        self.assertEqual(text.merge_ranges([[5, 5], [8, 3], ["x", 2], [1, 2]]), [[1, 2]])

    def test_total(self):
        self.assertEqual(text.ranges_total([[0, 10], [50, 60.5]]), 20.5)

    def test_times(self):
        self.assertEqual(text.fmt_time(0), "0:00")
        self.assertEqual(text.fmt_time(75), "1:15")
        self.assertEqual(text.fmt_time(3723), "1:02:03")
        self.assertEqual(text.fmt_ranges([[0, 61], [120, 185]]), "0:00–1:01, 2:00–3:05")


class Captions(unittest.TestCase):
    def test_json3_keeps_spoken_lines_and_skips_layout_events(self):
        data = {
            "events": [
                {"tStartMs": 0, "dDurationMs": 5000, "id": 1, "wpWinPosId": 1},
                {"tStartMs": 80, "dDurationMs": 4000, "segs": [{"utf8": "hello"}, {"utf8": " world", "tOffsetMs": 400}]},
                {"tStartMs": 4070, "dDurationMs": 10, "aAppend": 1, "segs": [{"utf8": "\n"}]},
                {"tStartMs": 4080, "dDurationMs": 3000, "segs": [{"utf8": "it&#39;s  me"}]},
            ]
        }
        self.assertEqual(text.parse_json3(json.dumps(data).encode()), [[0.08, 4.0, "hello world"], [4.08, 3.0, "it's me"]])

    def test_json3_drops_a_line_repeated_while_it_scrolls(self):
        data = {"events": [{"tStartMs": 0, "dDurationMs": 2000, "segs": [{"utf8": "one"}]}, {"tStartMs": 2000, "dDurationMs": 2000, "segs": [{"utf8": "one"}]}]}
        self.assertEqual(len(text.parse_json3(data)), 1)

    def test_segments_from_a_speech_model(self):
        got = text.normalize_segments([{"start": 3, "end": 5.5, "text": "  second "}, {"start": 0, "end": 3, "text": "first"}, {"start": 6, "end": 7, "text": " "}])
        self.assertEqual(got, [[0.0, 3.0, "first"], [3.0, 2.5, "second"]])


class Reading(unittest.TestCase):
    def test_paragraphs_break_at_sentence_ends_after_half_a_minute(self):
        segments = [[i * 5.0, 5.0, f"Sentence {i}."] for i in range(20)]
        paragraphs = text.paragraphs(segments)
        self.assertEqual([start for start, _ in paragraphs], [0.0, 35.0, 70.0])
        self.assertTrue(paragraphs[0][1].startswith("Sentence 0. Sentence 1."))

    def test_captions_without_punctuation_still_break(self):
        segments = [[i * 5.0, 5.0, "no full stops here"] for i in range(40)]
        starts = [start for start, _ in text.paragraphs(segments)]
        self.assertGreater(len(starts), 2)
        self.assertTrue(all(b - a <= 80 for a, b in zip(starts, starts[1:])))

    def test_every_word_survives_paragraphs_and_parts(self):
        segments = [[i * 4.0, 4.0, f"word{i} again."] for i in range(500)]
        lines = text.transcript_lines(segments)
        parts = text.split_parts(lines, 2000)
        self.assertGreater(len(parts), 3)
        self.assertTrue(all(sum(len(line) + 1 for line in part) <= 2000 for part in parts))
        joined = " ".join(line for part in parts for line in part)
        for i in range(500):
            self.assertIn(f"word{i} ", joined)

    def test_one_part_when_short(self):
        self.assertEqual(text.split_parts(["a", "b"], 100), [["a", "b"]])
        self.assertEqual(text.split_parts([], 100), [[]])


if __name__ == "__main__":
    unittest.main()
