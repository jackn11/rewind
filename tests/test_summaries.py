"""The short entry a language model writes for each video. The model is stood in for."""
import contextlib
import io
import os
import tempfile
import unittest
from unittest import mock

from helpers import LibraryCase, watch
from rewind_context import mcp, summarize, worker
from rewind_context.store import Store, StoreError


def speech(words, per_line=10, seconds=4.0):
    words = words.split()
    return [[i / per_line * seconds, seconds, " ".join(words[i : i + per_line])] for i in range(0, len(words), per_line)]


ENTRY = (
    "A baker explains sourdough from starter to loaf. " + "She covers hydration, folding and proofing times in detail. " * 3
    + "\n\nTopics: sourdough, starter, hydration, proofing"
)


class Block:
    type = "text"

    def __init__(self, text):
        self.text = text


class Message:
    def __init__(self, text, stop_reason="end_turn"):
        self.content, self.stop_reason, self.model = [Block(text)], stop_reason, "stand-in-model"


class Api:
    """What the worker uses of Anthropic's client: beta.messages.stream(...) as a context manager."""

    def __init__(self, text=ENTRY, stop_reason="end_turn", fail=False):
        self.text, self.stop_reason, self.fail, self.calls = text, stop_reason, fail, []
        self.beta = self
        self.messages = self

    def stream(self, **request):
        if self.fail:
            raise RuntimeError("no connection")
        self.calls.append(request)
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get_final_message(self):
        return Message(self.text, self.stop_reason)


class Summaries(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        # The worker writes its log into the library folder: this one, never the real one.
        home = mock.patch.dict(os.environ, {"REWIND_HOME": self.dir.name})
        home.start()
        self.addCleanup(home.stop)
        self.store = Store(os.path.join(self.dir.name, "rewind.db"))
        self.addCleanup(self.store.close)
        self.cfg = {"summarize": "api", "forward_command": ["cat"]}

    def add(self, video_id="aaaaaaaaaaa", title="Bread", words="flour water salt yeast " * 10):
        self.store.apply({"type": "watch", "video": {"id": video_id, "title": title, "channel": "Channel", "duration": 600.0},
                          "session": {"id": "s-" + video_id, "seconds": 30.0, "ranges": [[0, 30]]}})
        self.store.apply({"type": "transcript", "video_id": video_id, "status": "ok", "segments": speech(words), "lang": "en", "kind": "auto"})

    def test_the_entry_is_split_into_summary_and_topics(self):
        summary, topics = summarize.split_entry(ENTRY)
        self.assertTrue(summary.startswith("A baker explains"))
        self.assertNotIn("Topics", summary)
        self.assertEqual(topics, "sourdough, starter, hydration, proofing")
        self.assertEqual(summarize.split_entry("Just a paragraph."), ("Just a paragraph.", ""))

    def test_the_model_is_given_the_whole_transcript(self):
        self.add(words=" ".join(f"w{i}" for i in range(3000)))
        text = summarize.request_text(self.store.video("aaaaaaaaaaa"), self.store.segments("aaaaaaaaaaa"))
        self.assertIn("Title: Bread", text)
        self.assertIn("w0 ", text)
        self.assertTrue(text.rstrip().endswith("w2999"))

    def test_the_worker_writes_stores_and_queues_a_summary(self):
        self.add()
        api = Api()
        self.assertEqual(worker.summarize_due(self.store, self.cfg, api=api), 1)
        video = self.store.video("aaaaaaaaaaa")
        self.assertTrue(video["summary"].startswith("A baker explains"))
        self.assertEqual(video["topics"], "sourdough, starter, hydration, proofing")
        self.assertEqual(video["summary_model"], "stand-in-model")
        self.assertEqual(api.calls[0]["model"], "claude-opus-5-5")
        self.assertIn('"type":"summary"', self.store.outbox()[-1]["payload"])
        self.assertEqual(worker.summarize_due(self.store, self.cfg, api=api), 0)
        self.assertEqual(self.store.stats()["with_summary"], 1)

    def test_nothing_is_sent_unless_asked_for(self):
        self.add()
        api = Api()
        self.assertEqual(worker.summarize_due(self.store, {"summarize": "off"}, api=api), 0)
        self.assertEqual(api.calls, [])

    def test_a_model_that_declines_or_fails_leaves_the_video_for_later(self):
        self.add()
        self.assertEqual(worker.summarize_due(self.store, self.cfg, api=Api(stop_reason="refusal")), 0)
        self.assertEqual(worker.summarize_due(self.store, self.cfg, api=Api(text="Too short.")), 0)
        self.assertEqual(worker.summarize_due(self.store, self.cfg, api=Api(fail=True)), 0)
        self.assertEqual(self.store.without_summary(), ["aaaaaaaaaaa"])

    def test_a_run_stops_after_three_failures_in_a_row(self):
        for n in range(5):
            self.add(video_id=f"aaaaaaaaaa{n}")
        api = Api(fail=True)
        calls = []
        api.stream = lambda **request: calls.append(1) or (_ for _ in ()).throw(RuntimeError("down"))
        worker.summarize_due(self.store, self.cfg, api=api)
        self.assertEqual(len(calls), 3)

    def test_the_summary_is_found_by_its_words_and_shown(self):
        self.add()
        self.assertEqual(self.store.search("sourdough hydration"), [])
        worker.summarize_due(self.store, self.cfg, api=Api())
        self.assertEqual([video["id"] for video in self.store.search("sourdough hydration")], ["aaaaaaaaaaa"])
        shown = mcp.format_search(self.store, {"query": "sourdough hydration"})
        self.assertIn("About: A baker explains", shown)
        self.assertIn("Topics: sourdough, starter", shown)
        listed = mcp.format_list(self.store, {})
        self.assertIn("Topics: sourdough", listed)
        self.assertNotIn("About:", listed)

    def test_a_replaced_transcript_drops_the_summary_and_the_same_one_keeps_it(self):
        self.add()
        worker.summarize_due(self.store, self.cfg, api=Api())
        self.store.apply({"type": "transcript", "video_id": "aaaaaaaaaaa", "status": "ok", "segments": speech("flour water salt yeast " * 10)})
        self.assertIsNotNone(self.store.video("aaaaaaaaaaa")["summary"])
        self.store.apply({"type": "transcript", "video_id": "aaaaaaaaaaa", "status": "ok", "segments": speech("other words entirely " * 10)})
        self.assertIsNone(self.store.video("aaaaaaaaaaa")["summary"])
        self.assertEqual(self.store.search("sourdough"), [])

    def test_a_summary_of_an_earlier_transcript_is_ignored(self):
        self.add()
        result = self.store.apply({"type": "summary", "video_id": "aaaaaaaaaaa", "summary": "An entry.", "transcript_at": "2020-01-01T00:00:00Z"})
        self.assertEqual(result.get("ignored"), "not this transcript")
        self.assertEqual(self.store.apply({"type": "summary", "video_id": "bbbbbbbbbbb", "summary": "An entry."}).get("ignored"), "no such video")
        with self.assertRaises(StoreError):
            self.store.apply({"type": "summary", "video_id": "aaaaaaaaaaa", "summary": "  "})


class Status(LibraryCase):
    """Run against the test's own empty library folder, never the real one."""

    def status(self):
        from rewind_context import cli

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli.main(["status"])
        return out.getvalue()

    def test_status_says_how_many_are_written(self):
        self.configure(fetch_transcripts=False)
        self.store.apply(watch(title="Bread"))
        self.store.apply({"type": "transcript", "video_id": "AAAAAAAAAAA", "status": "ok", "segments": speech("flour water salt yeast " * 10)})
        self.assertNotIn("Summaries:", self.status())  # off, and none written: nothing to say
        self.store.apply({"type": "summary", "video_id": "AAAAAAAAAAA", "summary": "An entry.", "topics": "one"})
        self.assertIn("Summaries:    1 of 1 transcripts; none written here (summarize is off)", self.status())


if __name__ == "__main__":
    unittest.main()
