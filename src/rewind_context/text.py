"""Transcript text: parsing caption files, time ranges, paragraphs and pages."""
from __future__ import annotations

import html
import json
import re

SENTENCE_END = (".", "!", "?", "。", "！", "？")


# ---- time ranges -------------------------------------------------------------------------

def merge_ranges(ranges, gap: float = 0.5) -> list:
    """Union of [start, end] pairs, sorted, joined when closer than `gap` seconds."""
    clean = []
    for item in ranges or []:
        try:
            a, b = float(item[0]), float(item[1])
        except (TypeError, ValueError, IndexError):
            continue
        if b > a >= 0:
            clean.append([a, b])
    clean.sort()
    out: list = []
    for a, b in clean:
        if out and a <= out[-1][1] + gap:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [[round(a, 2), round(b, 2)] for a, b in out]


def ranges_total(ranges) -> float:
    return round(sum(b - a for a, b in ranges or []), 2)


def fmt_time(seconds) -> str:
    seconds = int(max(0, round(float(seconds or 0))))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def fmt_ranges(ranges, limit: int = 6) -> str:
    parts = [f"{fmt_time(a)}–{fmt_time(b)}" for a, b in (ranges or [])[:limit]]
    if ranges and len(ranges) > limit:
        parts.append(f"and {len(ranges) - limit} more")
    return ", ".join(parts)


# ---- caption files -----------------------------------------------------------------------

def clean(text: str) -> str:
    text = html.unescape(text or "")
    text = text.replace("​", "").replace("\xa0", " ")
    return re.sub(r"\s+", " ", text).strip()


def parse_json3(data) -> list:
    """YouTube's json3 caption format -> [[start_seconds, duration_seconds, text], ...]."""
    if isinstance(data, (bytes, bytearray)):
        data = data.decode("utf-8", "replace")
    if isinstance(data, str):
        data = json.loads(data)
    segments = []
    for event in data.get("events") or []:
        segs = event.get("segs")
        if not segs:
            continue
        text = clean("".join(seg.get("utf8", "") for seg in segs))
        if not text:
            continue
        start = (event.get("tStartMs") or 0) / 1000.0
        dur = (event.get("dDurationMs") or 0) / 1000.0
        segments.append([round(start, 2), round(dur, 2), text])
    segments.sort(key=lambda s: s[0])
    return _drop_rollup_repeats(segments)


def _drop_rollup_repeats(segments: list) -> list:
    """Some caption tracks repeat the previous line while the next one scrolls in."""
    out: list = []
    for seg in segments:
        if out and seg[2] == out[-1][2] and seg[0] - out[-1][0] < 15:
            continue
        out.append(seg)
    return out


def normalize_segments(segments) -> list:
    """Segments from anywhere (a caption file, a speech model) in the stored shape."""
    out = []
    for seg in segments or []:
        if isinstance(seg, dict):
            start, dur, text = seg.get("start", 0), seg.get("dur", seg.get("duration", 0)), seg.get("text", "")
            if "end" in seg and not dur:
                dur = float(seg["end"]) - float(start or 0)
        else:
            start, dur, text = seg[0], seg[1], seg[2]
        text = clean(str(text))
        if text:
            out.append([round(float(start or 0), 2), round(max(0.0, float(dur or 0)), 2), text])
    out.sort(key=lambda s: s[0])
    return out


# ---- reading ------------------------------------------------------------------------------

def paragraphs(segments, min_seconds: float = 30, max_seconds: float = 75, max_chars: int = 1200) -> list:
    """Group caption lines into paragraphs of roughly half a minute to a minute.

    A paragraph ends at the end of a sentence once it is `min_seconds` long, and always at
    `max_seconds` or `max_chars`, so captions without punctuation still break regularly.
    """
    out: list = []
    start = None
    buf: list = []
    size = 0
    for seg_start, _dur, text in segments:
        if start is None:
            start = seg_start
        buf.append(text)
        size += len(text) + 1
        elapsed = seg_start - start
        ends_sentence = text.endswith(SENTENCE_END)
        if elapsed >= max_seconds or size >= max_chars or (elapsed >= min_seconds and ends_sentence):
            out.append((start, " ".join(buf)))
            start, buf, size = None, [], 0
    if buf:
        out.append((start, " ".join(buf)))
    return out


def chunks(segments, window: float = 60, max_chars: int = 900) -> list:
    """Search units: about a minute of speech each, as (start_seconds, text)."""
    return paragraphs(segments, min_seconds=window, max_seconds=window, max_chars=max_chars)


def passages(segments, words: int = 120, overlap: int = 30) -> list:
    """What is said, cut into pieces of `words` words with `overlap` repeated, as
    (start_seconds, text): the units that are searched by meaning."""
    spoken = [(start, word) for start, _dur, text in segments for word in text.split()]
    step = max(1, words - overlap)
    out = []
    for at in range(0, len(spoken), step):
        piece = spoken[at : at + words]
        # A last piece that only repeats the end of the one before adds nothing.
        if out and len(piece) <= overlap:
            break
        out.append((piece[0][0], " ".join(word for _start, word in piece)))
    return out


def transcript_lines(segments) -> list:
    return [f"[{fmt_time(start)}] {text}" for start, text in paragraphs(segments)]


def split_parts(lines: list, max_chars: int) -> list:
    """Split lines into parts no longer than `max_chars`, never inside a paragraph."""
    parts: list = []
    cur: list = []
    size = 0
    for line in lines:
        if cur and size + len(line) + 1 > max_chars:
            parts.append(cur)
            cur, size = [], 0
        cur.append(line)
        size += len(line) + 1
    if cur:
        parts.append(cur)
    return parts or [[]]


def word_count(segments) -> int:
    return sum(len(text.split()) for _s, _d, text in segments)
