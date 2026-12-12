"""Shared by the tests: a throwaway library and sample records. All data here is invented."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from rewind_context import embed, paths, worker  # noqa: E402
from rewind_context.store import Store  # noqa: E402


def watch(video_id="AAAAAAAAAAA", session="s1", ranges=((0, 40),), **video):
    return {
        "type": "watch",
        "video": {"id": video_id, **video},
        "session": {"id": session, "started_at": "2026-03-01T10:00:00Z", "updated_at": "2026-03-01T10:05:00Z", "ranges": [list(r) for r in ranges]},
        "client": {"browser": "firefox", "extension": "0.1.0", "tz": "America/Los_Angeles"},
    }


def history(video_id="AAAAAAAAAAA", day="2026-03-01", position=600, finished=False, seen_at=None, **video):
    """A video as YouTube's history lists it: watched on some device on `day`, and how far it got."""
    session = {"id": f"history:{video_id}:{day}", "source": "history", "day": day, "position": position, "finished": finished}
    if seen_at:
        session.update(started_at=seen_at, updated_at=seen_at)
    return {
        "type": "watch", "video": {"id": video_id, **video}, "session": session,
        "client": {"browser": "firefox", "extension": "0.1.0", "tz": "America/Los_Angeles"},
    }


def save(video_id="AAAAAAAAAAA", at="2026-03-10T18:00:00Z", place=1, position=None, finished=False, **video):
    """A video as the Watch Later list has it: where it stood when the list was read at `at`."""
    op = {
        "type": "save", "video": {"id": video_id, **video}, "at": at, "place": place,
        "client": {"browser": "firefox", "extension": "0.1.3", "tz": "America/Los_Angeles"},
    }
    if position is not None:
        op["position"] = position
    if finished:
        op["finished"] = True
    return op


def transcript(video_id="AAAAAAAAAAA", lines=None, **extra):
    lines = lines or ["Bread needs flour, water, salt and yeast.", "Knead the dough for ten minutes.", "Let it rise until it doubles."]
    return {
        "type": "transcript", "video_id": video_id, "status": "ok", "lang": "en", "kind": "manual",
        "source": "youtube-captions", "segments": [[i * 5.0, 5.0, line] for i, line in enumerate(lines)], **extra,
    }


class LibraryCase(unittest.TestCase):
    """Each test gets its own empty library folder through REWIND_HOME."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = os.environ.get("REWIND_HOME")
        os.environ["REWIND_HOME"] = self._tmp.name
        self.home = Path(self._tmp.name)
        self.store = Store()
        # What the worker remembers between two fetches belongs to one test.
        worker._last_fetch[0] = 0.0
        worker._allowance.reset()
        # No test fetches the search model (436 MB), whatever is installed on this machine: a
        # test of search by meaning brings its own stand-in for it.
        no_model = mock.patch.object(embed, "available", lambda: False)
        no_model.start()
        self.addCleanup(no_model.stop)

    def tearDown(self):
        self.store.close()
        if self._old is None:
            os.environ.pop("REWIND_HOME", None)
        else:
            os.environ["REWIND_HOME"] = self._old
        self._tmp.cleanup()

    def configure(self, **values):
        paths.save_config(values)
