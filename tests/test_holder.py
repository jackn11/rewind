"""The one loaded copy of the search model that every session shares.

The model is stood in for, and the holder runs in a thread of the test instead of a process of
its own, so nothing is loaded and nothing is left running."""
import socket
import threading
import time
import unittest
from unittest import mock

try:
    import numpy as np
except ImportError:  # the optional packages are not installed
    np = None

from helpers import LibraryCase
from rewind_context import embed, holder


class Model:
    """Counts how often it is loaded, and takes a moment to load as the real one does."""

    loads = 0

    def __init__(self):
        time.sleep(0.15)
        type(self).loads += 1

    def query(self, text):
        vector = np.zeros(embed.MODEL["dim"], dtype=np.float32)
        vector[len(text) % embed.MODEL["dim"]] = 1.0
        return vector


@unittest.skipUnless(np is not None and holder.usable(), "needs numpy and Unix sockets")
class Holder(LibraryCase):
    def setUp(self):
        super().setUp()
        Model.loads = 0
        self.threads = []

    def tearDown(self):
        # Before the library folder goes: a holder that outlived it would write its last log
        # line wherever REWIND_HOME points by then.
        self.wait_for_holders()
        super().tearDown()

    def start(self, keep=0.4):
        def run():
            thread = threading.Thread(target=holder.serve, kwargs={"make": Model, "keep": keep, "cfg": {}}, daemon=True)
            thread.start()
            self.threads.append(thread)

        return run

    def wait_for_holders(self):
        for thread in self.threads:
            thread.join(timeout=5)
        self.assertFalse(any(thread.is_alive() for thread in self.threads))

    def test_a_question_gets_its_vector_and_the_next_one_finds_the_model_loaded(self):
        first = holder.ask("bread", {}, start=self.start())
        self.assertEqual(first.shape, (embed.MODEL["dim"],))
        self.assertEqual(first[5], 1.0)
        self.assertTrue(holder.running())
        second = holder.ask("sourdough", {}, start=self.fail)  # nothing has to be started now
        self.assertEqual(second[9], 1.0)
        self.assertEqual(Model.loads, 1)

    def test_sessions_asking_at_once_share_one_loaded_copy(self):
        answers = []

        def session(text):
            answers.append(holder.ask(text, {}, start=self.start()))

        sessions = [threading.Thread(target=session, args=("q" * n,)) for n in range(1, 7)]
        for thread in sessions:
            thread.start()
        for thread in sessions:
            thread.join(timeout=10)
        self.assertEqual(len(answers), 6)
        self.assertTrue(all(answer is not None for answer in answers))
        self.assertEqual(Model.loads, 1)  # each started a holder; one loaded the model, the rest left

    def test_it_leaves_when_nobody_has_asked_for_a_while(self):
        self.assertIsNotNone(holder.ask("bread", {}, start=self.start(keep=0.3)))
        self.wait_for_holders()
        self.assertFalse(holder.running())
        self.assertFalse(holder.socket_path().exists())
        # The next question starts it again.
        self.assertIsNotNone(holder.ask("bread", {}, start=self.start(keep=0.3)))
        self.assertEqual(Model.loads, 2)

    def test_a_socket_left_by_a_killed_holder_is_replaced(self):
        left = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        left.bind(str(holder.socket_path()))
        left.close()  # the file stays, with nobody behind it
        self.assertFalse(holder.running())
        self.assertIsNotNone(holder.ask("bread", {}, start=self.start()))

    def test_a_holder_of_another_model_is_not_used(self):
        # A holder still running from before an upgrade says so instead of answering.
        self.assertIsNotNone(holder.ask("bread", {}, start=self.start()))
        reply = holder._send(b'{"key": "another-model/1", "query": "bread"}\n')
        self.assertEqual(list(reply), ["error"])
        with mock.patch.object(holder, "_send", return_value=reply):
            self.assertIsNone(holder.ask("bread", {}, start=self.fail))

    def test_with_no_holder_to_be_had_the_answer_is_none(self):
        self.assertIsNone(holder.ask("bread", {}, start=lambda: None, wait=0.2))
        self.assertEqual(Model.loads, 0)


@unittest.skipUnless(np is not None, "needs numpy")
class QuestionVector(unittest.TestCase):
    """Where the question's vector comes from. Neither the holder nor the model is the real one."""

    def setUp(self):
        for name, value in (("available", lambda: True), ("model_ready", lambda: True), ("Embedder", self.embedder)):
            patch = mock.patch.object(embed, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.loaded_here = 0

    def embedder(self, threads=None):
        self.loaded_here += 1
        return mock.Mock(query=lambda text: "loaded here")

    def test_the_shared_holder_is_asked_first(self):
        with mock.patch.object(holder, "ask", return_value="from the holder") as ask:
            self.assertEqual(embed.query_vector("bread", {"semantic_keep_seconds": 60}), "from the holder")
        ask.assert_called_once()
        self.assertEqual(self.loaded_here, 0)

    def test_without_a_holder_the_model_is_loaded_for_the_one_question(self):
        with mock.patch.object(holder, "ask", return_value=None):
            self.assertEqual(embed.query_vector("bread", {"semantic_keep_seconds": 60}), "loaded here")
        self.assertEqual(self.loaded_here, 1)

    def test_keep_seconds_of_zero_means_no_holder_at_all(self):
        with mock.patch.object(holder, "ask") as ask:
            self.assertEqual(embed.query_vector("bread", {"semantic_keep_seconds": 0}), "loaded here")
        ask.assert_not_called()

    def test_search_by_meaning_switched_off_asks_nobody(self):
        with mock.patch.object(holder, "ask") as ask:
            self.assertIsNone(embed.query_vector("bread", {"semantic": "off"}))
        ask.assert_not_called()
        self.assertEqual(self.loaded_here, 0)


if __name__ == "__main__":
    unittest.main()
