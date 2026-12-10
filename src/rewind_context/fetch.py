"""Getting a video's transcript: YouTube's captions first, a speech model second.

YouTube's own web player needs a token for caption files that nothing outside the player can
make, so captions are fetched with yt-dlp, which asks YouTube the way its other apps do. It
runs on the machine the videos were watched on, because YouTube refuses servers.
"""
from __future__ import annotations

import re
import os
import shutil
import urllib.parse
from pathlib import Path

from . import text

EXTRA_PATH = ("~/.local/bin", "~/.deno/bin", "/opt/homebrew/bin", "/usr/local/bin")

# yt-dlp messages that mean the video itself cannot be had, so trying again is pointless.
GONE = (
    "private video", "video unavailable", "has been removed", "has been terminated",
    "members-only", "join this channel", "this video is not available", "confirm your age",
    "removed by the uploader", "no longer available", "copyright",
)


# How YouTube words it when it has had enough of this address for a while. It can say "Video
# unavailable" in the same breath, so these are looked for before the marks above.
REFUSED = ("too many requests", "rate-limit", "rate limit", "try again later", "not a bot", "captcha")


def refused(message: str) -> bool:
    """Whether YouTube is turning this address away, whatever the video."""
    message = message.lower()
    return any(marker in message for marker in REFUSED)


def gone(message: str) -> bool:
    """Whether the video itself will not be given (removed, private, behind a sign-in): asking
    again will not help."""
    return not refused(message) and any(marker in message.lower() for marker in GONE)


# The same messages in plain words, for the person and the agents who read why a video has no
# transcript. The first that fits is used.
PLAIN = (
    ("confirm your age", "the video is age-restricted, and YouTube gives those only to a signed-in viewer (see the cookies_from_browser setting)"),
    ("private video", "the video is private"),
    ("members-only", "the video is for the channel's members only"),
    ("join this channel", "the video is for the channel's members only"),
    ("removed by the uploader", "the uploader removed the video"),
    ("has been terminated", "the uploader's account was closed"),
    ("copyright", "the video is blocked or was taken down over copyright"),
    ("has been removed", "the video was removed"),
    ("no longer available", "the video is no longer available"),
    ("available in your country", "YouTube does not show the video in your country"),
)


def why_gone(message: str) -> str:
    low = message.lower()
    for marker, words in PLAIN:
        if marker in low:
            return words
    # What yt-dlp said, without what stands before it: "ERROR: [youtube] <id>:", and before that
    # whatever this program said it was doing ("could not download the audio:").
    said = re.split(r"\bERROR:\s*", message)[-1]
    return re.sub(r"^\[[\w:+-]+\]\s+(?:[\w-]{11}:\s*)?", "", said).strip()[:240]


class FetchError(Exception):
    """Could not fetch right now; worth trying again later."""


def extend_path() -> None:
    """A browser starts the native host with a bare PATH; add where tools usually live."""
    current = os.environ.get("PATH", "").split(os.pathsep)
    for entry in EXTRA_PATH:
        full = os.path.expanduser(entry)
        if full not in current and os.path.isdir(full):
            current.append(full)
    os.environ["PATH"] = os.pathsep.join(p for p in current if p)


def have_ytdlp() -> bool:
    try:
        import yt_dlp  # noqa: F401
    except ImportError:
        return False
    return True


class _Quiet:
    def __init__(self):
        self.errors = []

    def debug(self, message):
        pass

    def info(self, message):
        pass

    def warning(self, message):
        pass

    def error(self, message):
        self.errors.append(str(message))


def ydl_options(cfg: dict, **extra) -> dict:
    extend_path()
    opts = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "skip_download": True,
        "ignore_no_formats_error": True,
        "socket_timeout": 20,
        "retries": 2,
        "logger": _Quiet(),
    }
    if cfg.get("cookies_from_browser"):
        opts["cookiesfrombrowser"] = (str(cfg["cookies_from_browser"]),)
    runtimes = {}
    for name in ("deno", "node", "bun"):
        found = shutil.which(name)
        if found:
            runtimes[name] = {"path": found}
    if runtimes:
        opts["js_runtimes"] = runtimes
    opts.update(extra)
    return opts


# YouTube still names a few languages by codes that were replaced long ago.
OLD_CODES = {"iw": "he", "in": "id", "ji": "yi"}


def _base(lang) -> str:
    base = str(lang or "").split("-")[0].lower()
    return OLD_CODES.get(base, base)


def _language(key) -> str:
    """A caption track's key as a language: "en-US" stays, "en-orig" is "en", and a key with the
    track's own name stuck to it ("en-eEY6OEpapPo") is just "en"."""
    parts = str(key or "").split("-")
    kept = [parts[0].lower()]
    for part in parts[1:]:
        # A region ("US"), a script ("Hans") or an area number ("419"); anything else is not language.
        if not re.fullmatch(r"[A-Za-z]{2}|[A-Za-z]{4}|[0-9]{3}", part) or part.lower() == "orig":
            break
        kept.append(part)
    return "-".join(kept)


def _translated(url: str) -> bool:
    """A translation YouTube makes by machine when asked ("tlang"), not a track the video has."""
    try:
        return bool(urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get("tlang"))
    except ValueError:
        return False


def _json3(track_list):
    for fmt in track_list or []:
        if fmt.get("ext") == "json3" and fmt.get("url") and not _translated(fmt["url"]):
            return fmt["url"]
    return None


def spoken_language(info: dict) -> str:
    """The language the video was made in: what yt-dlp says, or else the language of the audio
    track it marks as the original one. Empty when neither is known."""
    if info.get("language"):
        return str(info["language"])
    best = {}
    for fmt in info.get("formats") or []:
        if fmt.get("language") and fmt.get("acodec") not in (None, "none") and isinstance(fmt.get("language_preference"), (int, float)):
            best[str(fmt["language"])] = max(best.get(str(fmt["language"]), -1e9), fmt["language_preference"])
    top = sorted(best.items(), key=lambda item: -item[1])
    if top and (len(top) == 1 or top[0][1] > top[1][1]):
        return top[0][0]
    return ""


def pick_track(info: dict, languages=("en",), said_only=False):
    """Choose the caption track that is closest to what was said.

    The uploader's captions in the video's own language come first, then YouTube's automatic
    captions of the original audio, then the uploader's captions in a preferred language. After
    those come the last resorts: any other uploader's captions, then the automatic captions of an
    audio track in a preferred language. With "said_only" the last resorts are left out when the
    video's language is known, because none of them is what was said.

    A video with dubbed audio tracks has automatic captions "of the audio" for every dub, each
    marked the same way as the original's ("ar-orig", "bn-orig", "en-orig", ...). Only the one in
    the video's own language is what was said.

    YouTube also offers every automatic track translated by machine into every language. yt-dlp
    lists those under the language they are translated into, so a dubbed video with no captions
    of its own audio still has "en" tracks: translations of the dubs' captions. They are never
    taken: they are not what was said, and YouTube refuses most requests for them.
    Returns (kind, language, url) or None.
    """
    manual = {k: v for k, v in (info.get("subtitles") or {}).items() if k != "live_chat" and _json3(v)}
    auto = {k: v for k, v in (info.get("automatic_captions") or {}).items() if _json3(v)}
    spoken_full = spoken_language(info)
    original = _base(spoken_full)
    wanted = [_base(lang) for lang in languages or []]

    def first(tracks: dict, base: str):
        exact = [k for k in sorted(tracks) if k.lower() == base]
        close = [k for k in sorted(tracks) if _base(k) == base and not k.endswith("-orig")]
        return (exact + close or [None])[0]

    def of_the_audio():
        marked = sorted(k for k in auto if k.endswith("-orig"))
        if len(marked) == 1:
            return marked[0]  # no dubs: the one marked track is the audio's
        for base in ([original] if original else wanted):
            exact = [k for k in marked if k[:-5].lower() == spoken_full.lower()]
            same = [k for k in marked if _base(k) == base]
            if exact + same:
                return (exact + same)[0]
        return None  # several dubs and no way to tell which is the original: none of them, never the first by name

    candidates = []
    if original:
        candidates.append(("manual", first(manual, original)))
    candidates.append(("auto", of_the_audio()))
    if original:
        candidates.append(("auto", first(auto, original)))
    for lang in wanted:
        candidates.append(("manual", first(manual, lang)))
    if not (said_only and original):
        candidates.append(("manual", sorted(manual)[0] if manual else None))
        for lang in wanted:
            candidates.append(("auto", first(auto, lang)))
    for kind, key in candidates:
        if key:
            tracks = manual if kind == "manual" else auto
            return kind, _language(key), _json3(tracks[key])
    return None


def video_meta(info: dict) -> dict:
    date = str(info.get("upload_date") or "")
    return {
        "title": info.get("title") or "",
        "channel": info.get("channel") or info.get("uploader") or "",
        "channel_id": info.get("channel_id") or "",
        "duration": info.get("duration"),
        "description": info.get("description") or "",
        "published": f"{date[:4]}-{date[4:6]}-{date[6:8]}" if len(date) == 8 else "",
        "is_live": info.get("live_status") == "is_live",
    }


def _read_captions(ydl, picked, op: dict) -> bool:
    kind, lang, track_url = picked
    data = ydl.urlopen(track_url).read()
    if not data.strip():
        raise FetchError("YouTube returned an empty caption file")
    segments = text.parse_json3(data)
    if not segments:
        return False
    op.update(status="ok", lang=lang, kind=kind, source="youtube-captions", segments=segments)
    return True


def fetch(video_id: str, cfg: dict, workdir=None) -> dict:
    """Return the transcript op for one video. Raises FetchError when it is worth retrying.

    Captions of what was said come first. Without them a speech model, when one is set up, writes
    down the audio itself; captions that are not what was said (the uploader's translation into
    another language, a dub's captions) are used only when that gives nothing.
    """
    try:
        import yt_dlp
    except ImportError:
        raise FetchError("yt-dlp is not installed for this Python (pip install yt-dlp)")

    url = f"https://www.youtube.com/watch?v={video_id}"
    op = {"type": "transcript", "video_id": video_id}
    opts = ydl_options(cfg)
    languages = cfg.get("languages") or ["en"]
    mode = cfg.get("transcribe") or "off"
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
            if not info:
                raise FetchError("yt-dlp returned nothing")
            op["meta"] = video_meta(info)
            picked = pick_track(info, languages, said_only=(mode != "off"))
            if picked and _read_captions(ydl, picked, op):
                return op
    except FetchError:
        raise
    except Exception as exc:  # yt-dlp raises many kinds of error; the message tells them apart
        message = " ".join(str(exc).split())
        if gone(message):
            op.update(status="none", error=why_gone(message))
            return op
        raise FetchError(message[:300] or type(exc).__name__)

    if info.get("live_status") in ("is_live", "is_upcoming", "post_live"):
        raise FetchError("live stream: captions are not ready yet")

    if mode == "off":
        op.update(status="none", error="the video has no captions")
        return op

    from . import transcribe

    op = transcribe.transcribe_video(video_id, op, cfg, workdir=workdir)
    other = pick_track(info, languages) if op.get("status") == "none" else None
    if other and other != picked:
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                if _read_captions(ydl, other, op):
                    op.pop("error", None)
        except Exception:
            pass  # the last resort failed too: the reason the audio gave nothing stands
    return op


def cache_dir() -> Path:
    from . import paths

    path = paths.ensure_home() / "cache"
    path.mkdir(exist_ok=True)
    return path
