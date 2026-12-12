"""The library: one SQLite file holding watched videos, watch sessions and transcripts.

Everything that changes the library is a small JSON record (an "op"). The browser extension
sends ops to the native host, the transcript fetcher produces them, and `rewind ingest`
replays them on another machine. Applying the same op twice leaves the library unchanged.

    {"type": "watch", "video": {...}, "session": {...}, "client": {...}}
    {"type": "save", "video": {...}, "at": ..., "place": ..., "position": ..., "client": {...}}
    {"type": "share", "video": {...}, "at": ..., "message_id": "...", "media_url": "...", "client": {...}}
    {"type": "transcript", "video_id": "...", "status": "ok" | "none" | "error", ...}
    {"type": "forget", "video_id": "..."}

A watch session comes from one of two places. The extension measures a video played in its
browser: which seconds played. YouTube's own history covers every other device, and says only
which day a video was watched and how far it got ("source": "history", "day", "position").

A save is a video on the account's Watch Later list: when the list was read ("at"), where the
video stood on it ("place") and how far YouTube shows it played ("position"), if at all. It is
not a viewing: the video is kept with its transcript, marked as saved, until a watch session
makes it a watched one.

A share is an Instagram reel the user sent to themselves in an Instagram message: when it was
sent ("at") and which message it was. They saw it, but how much of it is not known. Its id is
"ig:" and the reel's code, and its transcript comes from its audio ("media_url" is where the
video file was when the message was read; Instagram's links last a few days).
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import paths, text

# A YouTube video's id, or "ig:" and an Instagram reel's code.
VIDEO_ID = re.compile(r"^(?:[A-Za-z0-9_-]{11}|ig:[A-Za-z0-9_-]{5,80})$")
DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SCHEMA_VERSION = 8

# How long to wait before trying a video's captions again, by attempt number.
RETRY_MINUTES = [2, 10, 60, 360, 1440, 1440, 2880, 5760]

# Search by words and by meaning, put together. The numbers come from measuring on a library
# of about 120 videos with two questions per video written from the transcripts, and 20 on
# subjects it has nothing on (see the README):
# - a passage counts as near the query from this closeness (the nearest passage to an
#   unrelated question reached 0.40; the right video's best passage was under it 1 time in 50);
# - a video found by its words alone stands as if it had a passage just under that;
# - the word match adds up to WORDS_WEIGHT, scaled to the best word match of the search;
# - how much of the video was watched moves the result by at most WATCHED_WEIGHT of it, which
#   settles which of two like matches comes first and nothing more.
# - a video that shares a word with the query and has nothing even this near it is left out
#   (no right answer was lost to that, and a question on a subject never watched no longer
#   brings up eight videos that happen to say one of its words). Quoted words always count,
#   and so do videos in other languages, which the English model cannot place.
CANDIDATES = 50
CLOSE_ENOUGH = 0.40
WORDS_ONLY_CLOSENESS = 0.35
WORDS_NEED_CLOSENESS = 0.30
WORDS_WEIGHT = 0.10
WATCHED_WEIGHT = 0.02

STOPWORDS = frozenset(
    "a an and are as at be but by did do does for from had has have how i if in into is it its "
    "me my of on or so that the their them then there these they this to was we were what when "
    "where which who why will with would you your about video videos watched".split()
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS videos (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL DEFAULT '',
    channel TEXT NOT NULL DEFAULT '',
    channel_id TEXT,
    duration REAL,
    kind TEXT NOT NULL DEFAULT 'video',
    is_live INTEGER NOT NULL DEFAULT 0,
    description TEXT NOT NULL DEFAULT '',
    published TEXT,
    meta_final INTEGER NOT NULL DEFAULT 0,
    first_watched_at TEXT,
    last_watched_at TEXT,
    first_watched_day TEXT,
    last_watched_day TEXT,
    watched_seconds REAL NOT NULL DEFAULT 0,
    watched_ranges TEXT NOT NULL DEFAULT '[]',
    history_seconds REAL,
    saved_at TEXT,
    saved_day TEXT,
    saved_place INTEGER,
    saved_position REAL,
    shared_at TEXT,
    shared_day TEXT,
    media_url TEXT,
    media_relinks INTEGER NOT NULL DEFAULT 0,
    transcript_status TEXT NOT NULL DEFAULT 'pending',
    transcript_lang TEXT,
    transcript_kind TEXT,
    transcript_source TEXT,
    transcript_words INTEGER NOT NULL DEFAULT 0,
    transcript_chars INTEGER NOT NULL DEFAULT 0,
    transcript_at TEXT,
    transcript_attempts INTEGER NOT NULL DEFAULT 0,
    transcript_next_at TEXT,
    transcript_error TEXT,
    summary TEXT,
    topics TEXT,
    summary_model TEXT,
    summary_at TEXT,
    updated_at TEXT
);
CREATE INDEX IF NOT EXISTS videos_last_watched ON videos (last_watched_at);

CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    video_id TEXT NOT NULL,
    started_at TEXT,
    updated_at TEXT,
    seconds REAL NOT NULL DEFAULT 0,
    ranges TEXT NOT NULL DEFAULT '[]',
    browser TEXT,
    tz TEXT,
    source TEXT NOT NULL DEFAULT 'extension',
    position REAL,
    day TEXT
);
CREATE INDEX IF NOT EXISTS sessions_video ON sessions (video_id);

CREATE TABLE IF NOT EXISTS transcripts (
    video_id TEXT PRIMARY KEY,
    segments TEXT NOT NULL
);

-- A transcript's passages as vectors, for searching by meaning: `key` names the model and the
-- cut of passages, `starts` is each passage's time, `vectors` their numbers in 16 bits.
CREATE TABLE IF NOT EXISTS embeddings (
    video_id TEXT PRIMARY KEY,
    key TEXT NOT NULL,
    dim INTEGER NOT NULL,
    starts TEXT NOT NULL,
    vectors BLOB NOT NULL,
    at TEXT
);

-- The vector of a video's summary, searched with its passages.
CREATE TABLE IF NOT EXISTS summary_vectors (
    video_id TEXT PRIMARY KEY,
    key TEXT NOT NULL,
    dim INTEGER NOT NULL,
    vector BLOB NOT NULL
);

CREATE TABLE IF NOT EXISTS outbox (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    payload TEXT NOT NULL,
    created_at TEXT
);

-- Videos the user removed, and when. YouTube's history goes on listing them, and a late record
-- may still arrive: this is what keeps them from coming back.
CREATE TABLE IF NOT EXISTS forgotten (
    video_id TEXT PRIMARY KEY,
    at TEXT NOT NULL
);
"""

# Columns added after the first version, for libraries made before them: (table, column, type).
ADDED_COLUMNS = [
    ("videos", "history_seconds", "REAL"),
    ("sessions", "source", "TEXT NOT NULL DEFAULT 'extension'"),
    ("sessions", "position", "REAL"),
    ("sessions", "day", "TEXT"),
    ("videos", "summary", "TEXT"),
    ("videos", "topics", "TEXT"),
    ("videos", "summary_model", "TEXT"),
    ("videos", "summary_at", "TEXT"),
    ("videos", "saved_at", "TEXT"),
    ("videos", "saved_day", "TEXT"),
    ("videos", "saved_place", "INTEGER"),
    ("videos", "saved_position", "REAL"),
    ("videos", "shared_at", "TEXT"),
    ("videos", "shared_day", "TEXT"),
    ("videos", "media_url", "TEXT"),
    ("videos", "media_relinks", "INTEGER NOT NULL DEFAULT 0"),
]

# A reel whose video link expired is given a fresh one by the extension at most this many times.
RELINKS_AT_MOST = 3
# What instagram.download says when the link it was given no longer works.
LINK_FAILED = "%link to the reel's video%"

FTS_SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS video_index USING fts5(
    title, channel, description, body, video_id UNINDEXED,
    tokenize = 'porter unicode61 remove_diacritics 2'
);
CREATE VIRTUAL TABLE IF NOT EXISTS chunk_index USING fts5(
    text, video_id UNINDEXED, start UNINDEXED,
    tokenize = 'porter unicode61 remove_diacritics 2'
);
"""


class StoreError(Exception):
    pass


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _iso(value, default=None):
    """Any timestamp the extension may send (ISO text or epoch milliseconds) as UTC ISO text."""
    if value is None or value == "":
        return default
    if isinstance(value, (int, float)):
        seconds = value / 1000.0 if value > 1e11 else float(value)
        return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    raw = str(value).strip()
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return default
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def local_day(iso, tz=None):
    """The calendar date of a UTC timestamp where the viewer was (their browser's time zone)."""
    if not iso:
        return None
    try:
        moment = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        return str(iso)[:10]
    if tz:
        try:
            from zoneinfo import ZoneInfo

            moment = moment.astimezone(ZoneInfo(str(tz)))
        except Exception:  # an unknown zone name, or no zone data on this machine
            pass
    return moment.strftime("%Y-%m-%d")


def day_noon(day: str, tz=None) -> str:
    """Midday of a calendar date where the viewer was, as UTC: the time given to a viewing of
    which only the day is known."""
    moment = datetime.strptime(day, "%Y-%m-%d").replace(hour=12)
    zone = timezone.utc
    if tz:
        try:
            from zoneinfo import ZoneInfo

            zone = ZoneInfo(str(tz))
        except Exception:
            pass
    return moment.replace(tzinfo=zone).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def is_instagram(video_id) -> bool:
    return str(video_id or "").startswith("ig:")


def video_url(video_id: str, at=None) -> str:
    """The video's page. A YouTube link can start at a moment; an Instagram reel's cannot."""
    if is_instagram(video_id):
        return f"https://www.instagram.com/reel/{video_id[3:]}/"
    url = f"https://www.youtube.com/watch?v={video_id}"
    return f"{url}&t={int(at)}s" if at else url


class Store:
    def __init__(self, path=None):
        if path is None:
            paths.ensure_home()
            path = paths.db_path()
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(self.path), timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode = WAL")
        self.db.execute("PRAGMA synchronous = NORMAL")
        self.db.execute("PRAGMA busy_timeout = 30000")
        self.db.executescript(SCHEMA)
        for table, column, kind in ADDED_COLUMNS:
            if column not in {row["name"] for row in self.db.execute(f"PRAGMA table_info({table})")}:
                self.db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
        try:
            self.db.executescript(FTS_SCHEMA)
        except sqlite3.OperationalError as exc:
            raise StoreError(
                "This Python's SQLite has no FTS5 full-text search, which Rewind needs "
                f"({exc}). Use a Python built with a newer SQLite."
            )
        self.db.execute(
            "INSERT INTO meta (key, value) VALUES ('schema_version', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (str(SCHEMA_VERSION),),
        )
        self.db.commit()
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def close(self) -> None:
        self.db.close()

    # ---- applying ops ---------------------------------------------------------------------

    def apply(self, op: dict, queue: bool = False) -> dict:
        """Apply one op. With `queue`, also keep it in the outbox for `forward_command`."""
        if not isinstance(op, dict):
            raise StoreError("an op must be a JSON object")
        kind = op.get("type")
        handler = {
            "watch": self._apply_watch, "save": self._apply_save, "share": self._apply_share,
            "transcript": self._apply_transcript, "forget": self._apply_forget,
            "embedding": self._apply_embedding, "summary": self._apply_summary,
            "summary_vector": self._apply_summary_vector,
        }.get(kind)
        if handler is None:
            raise StoreError(f"unknown op type: {kind!r}")
        with self.db:
            result = handler(op)
            if queue:
                self.db.execute(
                    "INSERT INTO outbox (payload, created_at) VALUES (?, ?)",
                    (json.dumps(op, ensure_ascii=False, separators=(",", ":")), now_iso()),
                )
        return result

    def _check_id(self, video_id) -> str:
        if not isinstance(video_id, str) or not VIDEO_ID.match(video_id):
            raise StoreError(f"not a YouTube video id or an Instagram reel's: {video_id!r}")
        return video_id

    def _ensure_video(self, video_id: str, now: str) -> bool:
        cur = self.db.execute(
            "INSERT OR IGNORE INTO videos (id, transcript_next_at, updated_at) VALUES (?, ?, ?)",
            (video_id, now, now),
        )
        return cur.rowcount > 0

    def _apply_watch(self, op: dict) -> dict:
        video = op.get("video") or {}
        session = op.get("session") or {}
        video_id = self._check_id(video.get("id"))
        session_id = str(session.get("id") or "")
        if not session_id:
            raise StoreError("a watch op needs session.id")
        now = now_iso()
        if self._from_before_forgetting(video_id, session, op.get("client") or {}, now):
            return {"ok": True, "video_id": video_id, "new": False, "ignored": "forgotten"}
        created = self._ensure_video(video_id, now)
        row = self.db.execute("SELECT * FROM videos WHERE id = ?", (video_id,)).fetchone()

        changes = self._details_from_page(row, video)
        if video.get("kind") in ("video", "short", "live") and video.get("kind") != row["kind"]:
            changes["kind"] = video["kind"]
        if video.get("is_live") is not None and int(bool(video.get("is_live"))) != row["is_live"]:
            changes["is_live"] = int(bool(video.get("is_live")))
        if changes:
            sets = ", ".join(f"{name} = ?" for name in changes)
            self.db.execute(f"UPDATE videos SET {sets} WHERE id = ?", (*changes.values(), video_id))

        old = self.db.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
        client = op.get("client") or {}
        browser = str(client.get("browser") or (old["browser"] if old else "") or "")
        tz = str(client.get("tz") or (old["tz"] if old else "") or "")[:64]
        if session.get("source") == "history":
            # From YouTube's history: the day, and how far the video had got. No seconds played.
            source, ranges = "history", []
            day = str(session.get("day") or "")
            if not DAY.match(day):
                raise StoreError("a history session needs session.day as YYYY-MM-DD")
            position = session.get("position")
            position = float(position) if isinstance(position, (int, float)) and 0 <= position < 1e7 else None
            if position is None and session.get("finished"):
                duration = changes.get("duration") or row["duration"]
                position = float(duration) if duration else None
            if old and old["position"] is not None:
                position = max(position or 0.0, old["position"])
            default = day_noon(day, tz)
        else:
            source, day, position, default = "extension", None, None, now
            ranges = text.merge_ranges((json.loads(old["ranges"]) if old else []) + list(session.get("ranges") or []))
        started = _iso(session.get("started_at"), default)
        updated = _iso(session.get("updated_at"), default)
        if old:
            started = min(started, old["started_at"] or started)
            updated = max(updated, old["updated_at"] or updated)
        self.db.execute(
            "INSERT INTO sessions (id, video_id, started_at, updated_at, seconds, ranges, browser, tz, source, position, day) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET started_at = excluded.started_at, updated_at = excluded.updated_at, "
            "seconds = excluded.seconds, ranges = excluded.ranges, browser = excluded.browser, tz = excluded.tz, "
            "source = excluded.source, position = excluded.position, day = excluded.day",
            (session_id, video_id, started, updated, text.ranges_total(ranges), json.dumps(ranges), browser, tz, source, position, day),
        )
        self._refresh_watch_totals(video_id, now)
        if created or "title" in changes or "channel" in changes:
            self._reindex(video_id)
        return {"ok": True, "video_id": video_id, "new": created}

    @staticmethod
    def _details_from_page(row, video: dict) -> dict:
        """What a page of YouTube says of a video (title, channel, length), as changes to its row.
        Once a transcript's fetch has given the video's own details, the page's no longer count."""
        changes = {}
        if row["meta_final"]:
            return changes
        for field in ("title", "channel"):
            value = text.clean(str(video.get(field) or ""))
            if value and value != row[field]:
                changes[field] = value
        if video.get("channel_id") and video.get("channel_id") != row["channel_id"]:
            changes["channel_id"] = str(video["channel_id"])
        duration = video.get("duration")
        if isinstance(duration, (int, float)) and 0 < duration < 1e7 and duration != row["duration"]:
            changes["duration"] = float(duration)
        return changes

    def _apply_save(self, op: dict) -> dict:
        """A video on the Watch Later list. Kept of it: when it was first seen there and where it
        stood on the list then, and the furthest YouTube has shown it played. That position has
        no date, so it is not a viewing."""
        video = op.get("video") or {}
        video_id = self._check_id(video.get("id"))
        now = now_iso()
        # A forgotten video is still on the list, which would bring it back at every reading.
        # Playing it brings it back.
        if self._forgotten_at(video_id):
            return {"ok": True, "video_id": video_id, "new": False, "ignored": "forgotten"}
        created = self._ensure_video(video_id, now)
        row = self.db.execute("SELECT * FROM videos WHERE id = ?", (video_id,)).fetchone()
        changes = self._details_from_page(row, video)
        at = _iso(op.get("at"), now)
        if not row["saved_at"] or at < row["saved_at"]:
            place = op.get("place")
            place = place if isinstance(place, int) and not isinstance(place, bool) and 0 < place < 1e6 else None
            changes.update(saved_at=at, saved_day=local_day(at, (op.get("client") or {}).get("tz")), saved_place=place)
        duration = changes.get("duration") or row["duration"]
        position = op.get("position")
        position = float(position) if isinstance(position, (int, float)) and not isinstance(position, bool) and 0 <= position < 1e7 else None
        if position is None and op.get("finished") and duration:
            position = float(duration)
        if position and duration:
            position = min(position, duration)
        if position and position > (row["saved_position"] or 0.0):
            changes["saved_position"] = position
        if changes:
            changes["updated_at"] = now
            sets = ", ".join(f"{name} = ?" for name in changes)
            self.db.execute(f"UPDATE videos SET {sets} WHERE id = ?", (*changes.values(), video_id))
        if created or "title" in changes or "channel" in changes:
            self._reindex(video_id)
        return {"ok": True, "video_id": video_id, "new": created}

    def _apply_share(self, op: dict) -> dict:
        """An Instagram reel the user sent to themselves. Each message is a viewing of which only
        the time is known; the reel's details and where its video file is come with it."""
        video = op.get("video") or {}
        video_id = self._check_id(video.get("id"))
        if not is_instagram(video_id):
            raise StoreError("a share op is for an Instagram reel (an id that starts with ig:)")
        message = str(op.get("message_id") or "")[:120]
        at = _iso(op.get("at"))
        if not message or not at:
            raise StoreError("a share op needs message_id and at")
        now = now_iso()
        # A reel that was forgotten comes back only when it is sent again after that.
        forgotten = self._forgotten_at(video_id)
        if forgotten and at <= forgotten:
            return {"ok": True, "video_id": video_id, "new": False, "ignored": "forgotten"}
        created = self._ensure_video(video_id, now)
        row = self.db.execute("SELECT * FROM videos WHERE id = ?", (video_id,)).fetchone()
        changes = self._details_from_page(row, video)
        description = str(video.get("description") or "").strip()
        if description and description != row["description"] and not row["meta_final"]:
            changes["description"] = description
        if row["kind"] != "reel":
            changes["kind"] = "reel"
        media_url = op.get("media_url")
        if isinstance(media_url, str) and media_url.startswith("https://") and media_url != row["media_url"]:
            changes["media_url"] = media_url
            # A fresh link is what a reel whose old link had expired was waiting for. It is tried
            # at once; one that ran out of tries gets one more.
            if row["transcript_status"] in ("pending", "error") and "link to the reel's video" in (row["transcript_error"] or ""):
                changes.update(transcript_status="pending", transcript_next_at=now, transcript_error=None, media_relinks=(row["media_relinks"] or 0) + 1)
                if row["transcript_status"] == "error":
                    changes["transcript_attempts"] = len(RETRY_MINUTES) - 1
        if changes:
            changes["updated_at"] = now
            sets = ", ".join(f"{name} = ?" for name in changes)
            self.db.execute(f"UPDATE videos SET {sets} WHERE id = ?", (*changes.values(), video_id))
        client = op.get("client") or {}
        tz = str(client.get("tz") or "")[:64]
        self.db.execute(
            "INSERT INTO sessions (id, video_id, started_at, updated_at, seconds, ranges, browser, tz, source, position, day) "
            "VALUES (?, ?, ?, ?, 0, '[]', ?, ?, 'shared', NULL, ?) "
            "ON CONFLICT(id) DO UPDATE SET browser = excluded.browser, tz = excluded.tz",
            (f"share:{message}", video_id, at, at, str(client.get("browser") or ""), tz, local_day(at, tz)),
        )
        self._refresh_watch_totals(video_id, now)
        if created or {"title", "channel", "description"} & set(changes):
            self._reindex(video_id)
        return {"ok": True, "video_id": video_id, "new": created}

    def _refresh_watch_totals(self, video_id: str, now: str) -> None:
        rows = self.db.execute(
            "SELECT started_at, updated_at, ranges, tz, source, position, day FROM sessions WHERE video_id = ?", (video_id,)
        ).fetchall()
        measured = [row for row in rows if row["source"] not in ("history", "shared")]
        history = [row for row in rows if row["source"] == "history"]
        # A reel sent in a message: a time, and no seconds.
        shared = [row for row in rows if row["source"] == "shared"]
        merged = text.merge_ranges([r for row in measured for r in json.loads(row["ranges"])])
        # YouTube's history also lists what was played in this browser. On a day the extension
        # measured, its times stand; a history entry adds a time only for a day it alone knows.
        measured_days = {local_day(row[key], row["tz"]) for row in measured for key in ("started_at", "updated_at")}
        timed = measured + [row for row in history if row["day"] not in measured_days] + shared
        first = min(((row["started_at"], row["tz"]) for row in timed if row["started_at"]), default=(None, None))
        last = max(((row["updated_at"], row["tz"]) for row in timed if row["updated_at"]), default=(None, None))
        # How far the video got on any device. It is one number for the video, not seconds played.
        reached = max((row["position"] for row in history if row["position"] is not None), default=None)
        duration = self.db.execute("SELECT duration FROM videos WHERE id = ?", (video_id,)).fetchone()["duration"]
        if reached is not None and duration:
            reached = min(reached, duration)
        sent = min(((row["started_at"], row["tz"]) for row in shared if row["started_at"]), default=(None, None))
        self.db.execute(
            "UPDATE videos SET watched_ranges = ?, watched_seconds = ?, history_seconds = ?, first_watched_at = ?, "
            "last_watched_at = ?, first_watched_day = ?, last_watched_day = ?, shared_at = ?, shared_day = ?, updated_at = ? WHERE id = ?",
            (
                json.dumps(merged), max(text.ranges_total(merged), reached or 0.0), reached if history else None,
                first[0], last[0], local_day(*first), local_day(*last), sent[0], local_day(*sent), now, video_id,
            ),
        )

    def _apply_transcript(self, op: dict) -> dict:
        video_id = self._check_id(op.get("video_id"))
        status = op.get("status")
        if status not in ("ok", "none", "error", "pending"):
            raise StoreError(f"unknown transcript status: {status!r}")
        now = now_iso()
        if self._forgotten_at(video_id) and not self.db.execute("SELECT 1 FROM videos WHERE id = ?", (video_id,)).fetchone():
            # A transcript that was still being fetched when the video was forgotten.
            return {"ok": True, "video_id": video_id, "ignored": "forgotten"}
        self._ensure_video(video_id, now)
        row = self.db.execute("SELECT * FROM videos WHERE id = ?", (video_id,)).fetchone()

        meta = op.get("meta") or {}
        changes = {}
        for field in ("title", "channel", "channel_id", "description", "published"):
            value = meta.get(field)
            if isinstance(value, str) and value.strip():
                changes[field] = value.strip() if field == "description" else text.clean(value)
        duration = meta.get("duration")
        if isinstance(duration, (int, float)) and duration > 0:
            changes["duration"] = float(duration)
        if meta.get("is_live") is not None:
            changes["is_live"] = int(bool(meta["is_live"]))
        if changes.get("title"):
            changes["meta_final"] = 1

        if status == "ok":
            segments = text.normalize_segments(op.get("segments"))
            if not segments:
                raise StoreError("a transcript op with status ok needs segments")
            packed = json.dumps(segments, ensure_ascii=False, separators=(",", ":"))
            before = self.db.execute("SELECT segments FROM transcripts WHERE video_id = ?", (video_id,)).fetchone()
            if before is None or before["segments"] != packed:
                self.db.execute(
                    "INSERT INTO transcripts (video_id, segments) VALUES (?, ?) "
                    "ON CONFLICT(video_id) DO UPDATE SET segments = excluded.segments",
                    (video_id, packed),
                )
                # Vectors and the summary belong to the text they were made from.
                self.db.execute("DELETE FROM embeddings WHERE video_id = ?", (video_id,))
                self.db.execute("DELETE FROM summary_vectors WHERE video_id = ?", (video_id,))
                changes.update(summary=None, topics=None, summary_model=None, summary_at=None)
            changes.update(
                transcript_status="ok",
                transcript_lang=op.get("lang"),
                transcript_kind=op.get("kind"),
                transcript_source=op.get("source"),
                transcript_words=text.word_count(segments),
                transcript_chars=sum(len(seg[2]) + 1 for seg in segments),
                transcript_at=_iso(op.get("at"), now),
                transcript_error=None,
                transcript_next_at=None,
            )
        elif row["transcript_status"] != "ok":
            # A failed attempt never replaces a transcript that is already stored.
            attempts = op.get("attempts")
            changes.update(
                transcript_status=status,
                transcript_error=(str(op.get("error"))[:500] if op.get("error") else None),
                transcript_next_at=_iso(op.get("next_at")),
                transcript_attempts=int(attempts) if isinstance(attempts, int) else row["transcript_attempts"],
            )
        changes["updated_at"] = now
        sets = ", ".join(f"{name} = ?" for name in changes)
        self.db.execute(f"UPDATE videos SET {sets} WHERE id = ?", (*changes.values(), video_id))
        self._reindex(video_id)
        return {"ok": True, "video_id": video_id, "status": status}

    def _apply_forget(self, op: dict) -> dict:
        video_id = self._check_id(op.get("video_id"))
        # The time is written into the record, so a machine it is passed on to forgets as of the
        # same moment.
        at = op["at"] = _iso(op.get("at")) or now_iso()
        for table in ("video_index", "chunk_index", "transcripts", "sessions", "embeddings", "summary_vectors"):
            self.db.execute(f"DELETE FROM {table} WHERE video_id = ?", (video_id,))
        cur = self.db.execute("DELETE FROM videos WHERE id = ?", (video_id,))
        self.db.execute(
            "INSERT INTO forgotten (video_id, at) VALUES (?, ?) "
            "ON CONFLICT(video_id) DO UPDATE SET at = MAX(at, excluded.at)",
            (video_id, at),
        )
        return {"ok": True, "video_id": video_id, "removed": cur.rowcount > 0}

    def _apply_embedding(self, op: dict) -> dict:
        """Vectors for a stored transcript's passages, made here or on the machine that sent them."""
        from . import embed

        video_id = self._check_id(op.get("video_id"))
        key, dim, starts = op.get("key"), op.get("dim"), op.get("starts")
        if not isinstance(key, str) or not isinstance(dim, int) or dim <= 0 or not isinstance(starts, list):
            raise StoreError("an embedding op needs key, dim and starts")
        try:
            blob = embed.from_text(op.get("vectors") or "")
        except (ValueError, TypeError) as exc:
            raise StoreError(f"an embedding op's vectors can't be read: {exc}")
        if len(blob) != len(starts) * dim * 2:
            raise StoreError("an embedding op's vectors don't match its passages")
        # They count only for the transcript that is stored now: one fetched again since then
        # has other passages.
        stored = [start for start, _text in self.passages(video_id)]
        if not stored or len(stored) != len(starts) or any(abs(float(a) - float(b)) > 0.011 for a, b in zip(stored, starts)):
            return {"ok": True, "video_id": video_id, "ignored": "not this transcript"}
        self.db.execute(
            "INSERT INTO embeddings (video_id, key, dim, starts, vectors, at) VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(video_id) DO UPDATE SET key = excluded.key, dim = excluded.dim, starts = excluded.starts, "
            "vectors = excluded.vectors, at = excluded.at",
            (video_id, key, dim, json.dumps(stored), blob, _iso(op.get("at"), now_iso())),
        )
        return {"ok": True, "video_id": video_id, "passages": len(stored)}

    def _apply_summary(self, op: dict) -> dict:
        """A short entry for a video, written from its transcript by a language model."""
        video_id = self._check_id(op.get("video_id"))
        summary = " ".join(str(op.get("summary") or "").split())
        if not summary:
            raise StoreError("a summary op needs a summary")
        row = self.db.execute("SELECT transcript_at FROM videos WHERE id = ?", (video_id,)).fetchone()
        if row is None:
            return {"ok": True, "video_id": video_id, "ignored": "no such video"}
        # One written from a transcript that has been replaced since says what is no longer stored.
        made_from = _iso(op.get("transcript_at"))
        if made_from and row["transcript_at"] and made_from != row["transcript_at"]:
            return {"ok": True, "video_id": video_id, "ignored": "not this transcript"}
        self.db.execute(
            "UPDATE videos SET summary = ?, topics = ?, summary_model = ?, summary_at = ?, updated_at = ? WHERE id = ?",
            (summary, " ".join(str(op.get("topics") or "").split()) or None, op.get("model"), _iso(op.get("at"), now_iso()), now_iso(), video_id),
        )
        self.db.execute("DELETE FROM summary_vectors WHERE video_id = ?", (video_id,))
        self._reindex(video_id)
        return {"ok": True, "video_id": video_id, "summary": True}

    def _apply_summary_vector(self, op: dict) -> dict:
        from . import embed

        video_id = self._check_id(op.get("video_id"))
        key, dim = op.get("key"), op.get("dim")
        if not isinstance(key, str) or not isinstance(dim, int) or dim <= 0:
            raise StoreError("a summary_vector op needs key and dim")
        try:
            blob = embed.from_text(op.get("vector") or "")
        except (ValueError, TypeError) as exc:
            raise StoreError(f"a summary_vector op's vector can't be read: {exc}")
        if len(blob) != dim * 2:
            raise StoreError("a summary_vector op's vector is not of its size")
        row = self.db.execute("SELECT summary_at FROM videos WHERE id = ? AND summary IS NOT NULL", (video_id,)).fetchone()
        if row is None or (op.get("summary_at") and _iso(op.get("summary_at")) != row["summary_at"]):
            return {"ok": True, "video_id": video_id, "ignored": "not this summary"}
        self.db.execute(
            "INSERT INTO summary_vectors (video_id, key, dim, vector) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(video_id) DO UPDATE SET key = excluded.key, dim = excluded.dim, vector = excluded.vector",
            (video_id, key, dim, blob),
        )
        return {"ok": True, "video_id": video_id, "summary_vector": True}

    def without_summary_vector(self, key: str, limit: int = 1000) -> list:
        """Videos whose summary has no vector made with `key` yet."""
        return [
            row["id"]
            for row in self.db.execute(
                "SELECT v.id FROM videos v LEFT JOIN summary_vectors s ON s.video_id = v.id AND s.key = ? "
                "WHERE v.summary IS NOT NULL AND s.video_id IS NULL ORDER BY v.last_watched_at DESC, v.saved_at DESC, v.saved_place LIMIT ?",
                (key, int(limit)),
            )
        ]

    def without_summary(self, limit: int = 50) -> list:
        """Videos with a transcript and no summary yet, newest watched first."""
        return [
            row["id"]
            for row in self.db.execute(
                "SELECT id FROM videos WHERE transcript_status = 'ok' AND summary IS NULL ORDER BY last_watched_at DESC, saved_at DESC, saved_place LIMIT ?",
                (int(limit),),
            )
        ]

    def passages(self, video_id: str) -> list:
        """The stored transcript cut the way it is embedded: (start, text)."""
        from . import embed

        return text.passages(self.segments(video_id), embed.PASSAGE_WORDS, embed.PASSAGE_OVERLAP)

    def without_vectors(self, key: str, limit: int = 50) -> list:
        """Videos whose transcript has no vectors made with `key` yet, newest watched first."""
        return [
            row["id"]
            for row in self.db.execute(
                "SELECT v.id FROM videos v LEFT JOIN embeddings e ON e.video_id = v.id AND e.key = ? "
                "WHERE v.transcript_status = 'ok' AND e.video_id IS NULL ORDER BY v.last_watched_at DESC, v.saved_at DESC, v.saved_place LIMIT ?",
                (key, int(limit)),
            )
        ]

    def _forgotten_at(self, video_id: str):
        row = self.db.execute("SELECT at FROM forgotten WHERE video_id = ?", (video_id,)).fetchone()
        return row["at"] if row else None

    def _from_before_forgetting(self, video_id: str, session: dict, client: dict, now: str) -> bool:
        """Whether a watch record tells of a viewing from before the video was forgotten.

        YouTube's history lists a forgotten video for as long as it likes, with only a day: its
        entries count again from the day after. A viewing measured in the browser counts as soon
        as it reports after the forgetting, so playing the video again brings it back."""
        at = self._forgotten_at(video_id)
        if not at:
            return False
        if session.get("source") == "history":
            day = str(session.get("day") or "")
            return bool(DAY.match(day)) and day <= local_day(at, client.get("tz"))
        return _iso(session.get("updated_at"), now) <= at

    def _reindex(self, video_id: str) -> None:
        self.db.execute("DELETE FROM video_index WHERE video_id = ?", (video_id,))
        self.db.execute("DELETE FROM chunk_index WHERE video_id = ?", (video_id,))
        row = self.db.execute("SELECT title, channel, description, summary, topics FROM videos WHERE id = ?", (video_id,)).fetchone()
        if row is None:
            return
        segments = self.segments(video_id)
        body = " ".join(seg[2] for seg in segments)
        # The summary and its topics are searched with the description.
        about = "\n".join(part for part in (row["topics"], row["summary"], row["description"]) if part)
        self.db.execute(
            "INSERT INTO video_index (title, channel, description, body, video_id) VALUES (?, ?, ?, ?, ?)",
            (row["title"], row["channel"], about, body, video_id),
        )
        self.db.executemany(
            "INSERT INTO chunk_index (text, video_id, start) VALUES (?, ?, ?)",
            [(chunk, video_id, start) for start, chunk in text.chunks(segments)],
        )

    # ---- transcript fetch queue -----------------------------------------------------------

    def due_transcripts(self, limit: int = 20, instagram_only: bool = False) -> list:
        rows = self.db.execute(
            "SELECT id FROM videos WHERE transcript_status = 'pending' "
            "AND (transcript_next_at IS NULL OR transcript_next_at <= ?) "
            + ("AND id LIKE 'ig:%' " if instagram_only else "") +
            # What was watched comes first, then what is only saved, in the list's order.
            "ORDER BY last_watched_at DESC, saved_at DESC, saved_place LIMIT ?",
            (now_iso(), limit),
        ).fetchall()
        return [row["id"] for row in rows]

    def seconds_to_next_retry(self, instagram_only: bool = False):
        """How long until a transcript that failed may be tried again; None when none is waiting."""
        row = self.db.execute(
            "SELECT MIN(transcript_next_at) AS at FROM videos WHERE transcript_status = 'pending' AND transcript_next_at IS NOT NULL"
            + (" AND id LIKE 'ig:%'" if instagram_only else "")
        ).fetchone()
        if not row or not row["at"]:
            return None
        at = datetime.fromisoformat(row["at"].replace("Z", "+00:00"))
        return max(0.0, (at - datetime.now(timezone.utc)).total_seconds())

    def retry_op(self, video_id: str, error: str) -> dict:
        """The op that records a failed attempt and when to try again."""
        row = self.db.execute("SELECT transcript_attempts FROM videos WHERE id = ?", (video_id,)).fetchone()
        attempts = (row["transcript_attempts"] if row else 0) + 1
        if attempts > len(RETRY_MINUTES):
            return {"type": "transcript", "video_id": video_id, "status": "error", "error": error, "attempts": attempts}
        next_at = datetime.now(timezone.utc) + timedelta(minutes=RETRY_MINUTES[attempts - 1])
        return {
            "type": "transcript", "video_id": video_id, "status": "pending", "error": error,
            "attempts": attempts, "next_at": next_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
        }

    def stored_captions(self, kind="auto") -> list:
        """Videos whose stored transcript is YouTube captions of this kind ("auto" or "manual")."""
        rows = self.db.execute(
            "SELECT id FROM videos WHERE transcript_status = 'ok' AND transcript_source = 'youtube-captions' AND id NOT LIKE 'ig:%' "
            "AND transcript_kind = ? ORDER BY last_watched_at DESC",
            (kind,),
        ).fetchall()
        return [row["id"] for row in rows]

    def requeue(self, video_id=None, statuses=("error", "none")) -> int:
        marks = ", ".join("?" for _ in statuses)
        sql = (
            "UPDATE videos SET transcript_status = 'pending', transcript_attempts = 0, "
            f"transcript_next_at = NULL, transcript_error = NULL WHERE transcript_status IN ({marks})"
        )
        args = list(statuses)
        if video_id:
            sql += " AND id = ?"
            args.append(video_id)
        with self.db:
            return self.db.execute(sql, args).rowcount

    def bring_forward(self, video_id=None) -> int:
        """Make the videos that are waiting for a later try due now. Returns how many."""
        sql = "UPDATE videos SET transcript_next_at = NULL WHERE transcript_status = 'pending' AND transcript_next_at > ?"
        args = [now_iso()]
        if video_id:
            sql += " AND id = ?"
            args.append(video_id)
        with self.db:
            return self.db.execute(sql, args).rowcount

    def hold_fetching(self, minutes: float) -> None:
        """No transcript is fetched for a while: YouTube is turning this address away. Kept in
        the library, so that a run started in the meantime does not ask again."""
        until = datetime.now(timezone.utc) + timedelta(minutes=minutes)
        with self.db:
            self.db.execute(
                "INSERT INTO meta (key, value) VALUES ('fetch_held_until', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (until.strftime("%Y-%m-%dT%H:%M:%SZ"),),
            )

    def resume_fetching(self) -> None:
        with self.db:
            self.db.execute("DELETE FROM meta WHERE key = 'fetch_held_until'")

    def fetching_held_seconds(self) -> float:
        """How long fetching is still held off; 0 when it is not."""
        row = self.db.execute("SELECT value FROM meta WHERE key = 'fetch_held_until'").fetchone()
        try:
            until = datetime.fromisoformat(row["value"].replace("Z", "+00:00"))
        except (TypeError, AttributeError, ValueError):
            return 0.0
        return max(0.0, (until - datetime.now(timezone.utc)).total_seconds())

    def needs_media_url(self, limit: int = 20) -> list:
        """Instagram reels whose transcript could not be made because their video's link had
        expired: the extension sends a fresh one when it reads the messages."""
        return [
            row["id"]
            for row in self.db.execute(
                "SELECT id FROM videos WHERE id LIKE 'ig:%' AND transcript_status IN ('pending', 'error') "
                "AND transcript_attempts > 0 AND transcript_error LIKE ? AND media_relinks < ? "
                "ORDER BY last_watched_at DESC LIMIT ?",
                (LINK_FAILED, RELINKS_AT_MOST, int(limit)),
            )
        ]

    def transcripts_waiting(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM videos WHERE transcript_status = 'pending'").fetchone()[0]

    # ---- outbox ---------------------------------------------------------------------------

    def outbox(self, limit: int = 200) -> list:
        return self.db.execute("SELECT seq, payload FROM outbox ORDER BY seq LIMIT ?", (limit,)).fetchall()

    def outbox_last(self) -> int:
        """The newest queued record's number; 0 when nothing is queued."""
        return self.db.execute("SELECT COALESCE(MAX(seq), 0) FROM outbox").fetchone()[0]

    def outbox_done(self, upto_seq: int) -> None:
        with self.db:
            self.db.execute("DELETE FROM outbox WHERE seq <= ?", (upto_seq,))

    def outbox_size(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0]

    # ---- reading --------------------------------------------------------------------------

    def video(self, video_id: str):
        row = self.db.execute("SELECT * FROM videos WHERE id = ?", (video_id,)).fetchone()
        return self._video_dict(row) if row else None

    def segments(self, video_id: str) -> list:
        row = self.db.execute("SELECT segments FROM transcripts WHERE video_id = ?", (video_id,)).fetchone()
        return json.loads(row["segments"]) if row else []

    def _video_dict(self, row) -> dict:
        data = dict(row)
        data["watched_ranges"] = json.loads(data.get("watched_ranges") or "[]")
        data["url"] = video_url(data["id"])
        data["platform"] = "instagram" if is_instagram(data["id"]) else "youtube"
        return data

    def _filters(self, after=None, before=None, channel=None, alias="v", saved=None):
        """`saved` picks the videos that are on the Watch Later list and were never watched (True),
        every other video (False), or both (None). For the saved ones the dates are those they
        were first seen on the list."""
        where, args = [], []
        only_saved = f"({alias}.last_watched_at IS NULL AND {alias}.saved_at IS NOT NULL)"
        if saved is not None:
            where.append(only_saved if saved else f"NOT {only_saved}")
        first, last = ("saved", "saved") if saved else ("first_watched", "last_watched")
        # A bare date means that day where the viewer was; a full timestamp is compared exactly.
        if after:
            exact = len(str(after)) > 10
            where.append(f"{alias}.{last}_{'at' if exact else 'day'} >= ?")
            args.append(_iso(after, after) if exact else str(after))
        if before:
            exact = len(str(before)) > 10
            where.append(f"{alias}.{first}_{'at' if exact else 'day'} <= ?")
            args.append(_iso(before, before) if exact else str(before))
        if channel:
            where.append(f"{alias}.channel LIKE ? ESCAPE '\\'")
            escaped = channel.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            args.append(f"%{escaped}%")
        return where, args

    def list(self, limit: int = 50, offset: int = 0, after=None, before=None, channel=None, saved: bool = False) -> list:
        """The watched videos, last watched first; with `saved`, the ones that are on the Watch
        Later list and were never watched: the latest found there first, and those found together
        in the list's order."""
        where, args = self._filters(after, before, channel, saved=bool(saved))
        sql = "SELECT v.* FROM videos v"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += f" ORDER BY {'v.saved_at DESC, v.saved_place' if saved else 'v.last_watched_at DESC'}, v.id LIMIT ? OFFSET ?"
        return [self._video_dict(r) for r in self.db.execute(sql, (*args, int(limit), int(offset)))]

    def count(self, after=None, before=None, channel=None, saved=None) -> int:
        where, args = self._filters(after, before, channel, saved=saved)
        sql = "SELECT COUNT(*) FROM videos v"
        if where:
            sql += " WHERE " + " AND ".join(where)
        return self.db.execute(sql, args).fetchone()[0]

    def stats(self) -> dict:
        row = self.db.execute(
            "SELECT COUNT(*) AS videos, COALESCE(SUM(transcript_status = 'ok'), 0) AS with_transcript, "
            "COALESCE(SUM(transcript_status = 'pending'), 0) AS pending, "
            "COALESCE(SUM(transcript_status IN ('none', 'error')), 0) AS without_transcript, "
            "COALESCE(SUM(last_watched_at IS NULL AND saved_at IS NOT NULL), 0) AS saved, "
            "COALESCE(SUM(id LIKE 'ig:%'), 0) AS reels, "
            "COALESCE(SUM(watched_seconds), 0) AS watched_seconds, MAX(last_watched_at) AS last_watched_at, "
            "MAX(last_watched_day) AS last_watched_day "
            "FROM videos"
        ).fetchone()
        data = dict(row)
        data["outbox"] = self.outbox_size()
        data["with_vectors"] = self.db.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0]
        data["with_summary_vector"] = self.db.execute("SELECT COUNT(*) FROM summary_vectors").fetchone()[0]
        data["with_summary"] = self.db.execute("SELECT COUNT(*) FROM videos WHERE summary IS NOT NULL").fetchone()[0]
        return data

    @staticmethod
    def match_query(query: str) -> str:
        """A user's words as an FTS5 query: every word optional, quoted phrases kept whole."""
        phrases = [p.strip() for p in re.findall(r'"([^"]+)"', query or "") if p.strip()]
        rest = re.sub(r'"[^"]*"', " ", query or "")
        words = [w for w in re.findall(r"\w+", rest.lower()) if len(w) > 1 or w.isdigit()]
        kept = [w for w in words if w not in STOPWORDS] or words
        terms, seen = [], set()
        for term in phrases + kept:
            term = term.replace('"', " ").strip()
            if term and term not in seen:
                seen.add(term)
                terms.append(f'"{term}"')
        return " OR ".join(terms)

    def search(self, query: str, limit: int = 8, after=None, before=None, channel=None, snippets: int = 3, vector=None) -> list:
        """Videos ranked by how well they match, each with the best-matching moments.

        Two readings are put together: the query's words against the whole video (title, channel,
        description, summary, transcript), and, when `vector` is given (the query as the embedding
        model sees it), its meaning against every passage of every transcript. A video's place
        comes from its nearest passage plus a share for its word match; of two that match alike,
        the one more of which was watched comes first. Without `vector`, the words decide."""
        where, args = self._filters(after, before, channel)
        by_words = self._by_words(query, where, args)
        by_meaning, nearest = self._by_meaning(vector, where, args) if vector is not None else ({}, {})
        if nearest and by_words and '"' not in (query or ""):
            english = {
                row["id"]
                for row in self.db.execute("SELECT id FROM videos WHERE transcript_lang LIKE 'en%'")
            }
            by_words = {
                video_id: score for video_id, score in by_words.items()
                if video_id in by_meaning or video_id not in english or nearest.get(video_id, 1.0) >= WORDS_NEED_CLOSENESS
            }
        if not by_words and not by_meaning:
            return []
        best_words = min(by_words.values()) if by_words else 0.0  # bm25: the more negative, the better
        places = {}
        for video_id in set(by_words) | set(by_meaning):
            words = by_words[video_id] / best_words if video_id in by_words and best_words < 0 else 0.0
            if vector is None:
                places[video_id] = words
            else:
                near = by_meaning[video_id][0][0] if video_id in by_meaning else WORDS_ONLY_CLOSENESS
                places[video_id] = near + WORDS_WEIGHT * words
        rows = {
            row["id"]: row
            for row in self.db.execute(f"SELECT * FROM videos WHERE id IN ({', '.join('?' for _ in places)})", list(places))
        }
        scored = []
        for video_id, score in places.items():
            row = rows.get(video_id)
            if row is None:
                continue
            scored.append((score * (1.0 + WATCHED_WEIGHT * self._share_watched(row)), video_id))
        scored.sort(reverse=True)
        match = self.match_query(query)
        results = []
        for score, video_id in scored[: int(limit)]:
            video = self._video_dict(rows[video_id])
            video["score"] = round(score, 3)
            moments = {}
            if video_id in by_words and snippets:
                for hit in self.db.execute(
                    "SELECT start, snippet(chunk_index, 0, '', '', ' … ', 36) AS snip "
                    "FROM chunk_index WHERE chunk_index MATCH ? AND video_id = ? "
                    "ORDER BY bm25(chunk_index) LIMIT ?",
                    (match, video_id, int(snippets)),
                ):
                    moments[float(hit["start"])] = hit["snip"]
            if video_id in by_meaning:
                video["closeness"] = round(by_meaning[video_id][0][0], 3)
                passages = dict(self.passages(video_id)) if snippets else {}
                near = [start for _close, start in by_meaning[video_id] if start is not None]
                for start in near[: int(snippets)]:
                    # A moment the words already found is not shown twice.
                    if start in passages and not any(abs(start - other) < 45 for other in moments):
                        moments[start] = _shorten(passages[start], 60)
            video["moments"] = [{"start": start, "text": moments[start]} for start in sorted(moments)]
            results.append(video)
        return results

    def _by_words(self, query: str, where: list, args: list) -> dict:
        """Video ids in the order of their word match (best first)."""
        match = self.match_query(query)
        if not match:
            return {}
        sql = (
            "SELECT v.id, bm25(video_index, 8.0, 4.0, 1.5, 1.0) AS score "
            "FROM video_index JOIN videos v ON v.id = video_index.video_id "
            "WHERE video_index MATCH ?"
        )
        if where:
            sql += " AND " + " AND ".join(where)
        sql += " ORDER BY score LIMIT ?"
        try:
            rows = self.db.execute(sql, (match, *args, CANDIDATES)).fetchall()
        except sqlite3.OperationalError as exc:
            raise StoreError(f"could not search for {query!r}: {exc}")
        return {row["id"]: row["score"] for row in rows}

    def _by_meaning(self, vector, where: list, args: list):
        """Video ids in the order of their closest passage: {id: [(closeness, start), ...]},
        each video's passages closest first, without the videos that have no passage near the
        query; and every embedded video's nearest closeness, {id: closeness}."""
        from . import embed

        try:
            import numpy as np
        except ImportError:
            return {}, {}
        sql = "SELECT e.video_id, e.dim, e.starts, e.vectors FROM embeddings e JOIN videos v ON v.id = e.video_id WHERE e.key = ?"
        if where:
            sql += " AND " + " AND ".join(where)
        query = np.asarray(vector, dtype=np.float32)
        best_of, nearest = {}, {}
        for row in self.db.execute(sql, (embed.KEY, *args)):
            if row["dim"] != query.shape[0]:
                continue
            close = embed.unpack(row["vectors"], row["dim"]).astype(np.float32) @ query
            if not close.size:
                continue
            nearest[row["video_id"]] = float(close.max())
            starts = json.loads(row["starts"])
            order = np.argsort(-close)[:5]
            best = [(float(close[i]), float(starts[i])) for i in order if close[i] >= CLOSE_ENOUGH]
            if best:
                best_of[row["video_id"]] = best
        # A video's summary is one more thing the query can be near: it has no moment (None).
        sql = "SELECT s.video_id, s.dim, s.vector FROM summary_vectors s JOIN videos v ON v.id = s.video_id WHERE s.key = ?"
        if where:
            sql += " AND " + " AND ".join(where)
        for row in self.db.execute(sql, (embed.SUMMARY_KEY, *args)):
            if row["dim"] != query.shape[0]:
                continue
            close = float(embed.unpack(row["vector"], row["dim"]).astype(np.float32)[0] @ query)
            nearest[row["video_id"]] = max(close, nearest.get(row["video_id"], -1.0))
            if close >= CLOSE_ENOUGH:
                best_of[row["video_id"]] = sorted(best_of.get(row["video_id"], []) + [(close, None)], key=lambda item: -item[0])
        found = sorted(best_of, key=lambda video_id: -best_of[video_id][0][0])
        return {video_id: best_of[video_id] for video_id in found[:CANDIDATES]}, nearest

    @staticmethod
    def _share_watched(row) -> float:
        """How much of the video was watched, 0 to 1 (0.5 when its length is not known)."""
        if not row["duration"]:
            return 0.5
        return max(0.0, min(1.0, max(row["watched_seconds"] or 0, row["saved_position"] or 0) / row["duration"]))


def _shorten(passage: str, words: int) -> str:
    parts = passage.split()
    return " ".join(parts[:words]) + (" …" if len(parts) > words else "")
