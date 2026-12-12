"""Transcripts of Instagram reels: the reels the user sent to themselves in an Instagram message.

Instagram has no caption files to fetch, so a reel's transcript comes from its audio, written
down by the speech model (the "transcribe" setting). The browser extension reads the messages
with the browser's own sign-in and sends, with each reel, where its video file was then; that
link lasts a few days, which is plenty for a reel that is transcribed within minutes. When it has
expired, yt-dlp is asked for the reel's page instead, and the extension sends a fresh link the
next time it reads the messages.
"""
from __future__ import annotations

import re
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

from . import fetch

MAX_BYTES = 400_000_000
AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:140.0) Gecko/20100101 Firefox/140.0"

# yt-dlp's words when Instagram will not show a reel to a program that is not signed in.
NEEDS_SIGN_IN = ("login required", "rate-limit reached", "requested content is not available", "log in", "sign in")
# yt-dlp's words for a reel that is gone; and words it also uses for one that is still there.
GONE = ("has been removed", "deleted")
MAYBE_GONE = ("private", "unavailable", "not found")


def page_url(video_id: str) -> str:
    return f"https://www.instagram.com/reel/{video_id[3:]}/"


def download(media_url, folder: Path) -> Path:
    """The reel's video file from the link the extension sent. Raises FetchError."""
    if not media_url:
        raise fetch.FetchError("no link to the reel's video yet")
    target = folder / "reel.mp4"
    request = urllib.request.Request(media_url, headers={"User-Agent": AGENT, "Accept": "*/*"})
    try:
        with urllib.request.urlopen(request, timeout=60) as response, open(target, "wb") as out:
            total = 0
            while True:
                block = response.read(1 << 20)
                if not block:
                    break
                total += len(block)
                if total > MAX_BYTES:
                    raise fetch.FetchError("the reel's video is larger than Rewind downloads")
                out.write(block)
    except urllib.error.HTTPError as exc:
        raise fetch.FetchError(f"the link to the reel's video has expired (HTTP {exc.code})")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise fetch.FetchError(f"could not download the reel's video: {exc}")
    if target.stat().st_size == 0:
        raise fetch.FetchError("the reel's video came back empty")
    return target


def download_page(video_id: str, cfg: dict, folder: Path) -> Path:
    """The reel's audio through yt-dlp, from its page. Raises FetchError."""
    try:
        import yt_dlp
    except ImportError:
        raise fetch.FetchError("yt-dlp is not installed for this Python (pip install yt-dlp)")
    opts = fetch.ydl_options(cfg, skip_download=False, format="bestaudio[ext=m4a]/bestaudio/best", outtmpl=str(folder / "page.%(ext)s"))
    opts.pop("ignore_no_formats_error", None)
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.extract_info(page_url(video_id), download=True)
    except Exception as exc:
        raise fetch.FetchError(" ".join(str(exc).split())[:300] or type(exc).__name__)
    files = sorted(p for p in folder.glob("page.*") if not p.name.endswith(".part"))
    if not files:
        raise fetch.FetchError("yt-dlp saved nothing")
    return files[0]


def fetch_reel(video_id: str, cfg: dict, media_url=None, duration=None, workdir=None) -> dict:
    """Return the transcript op for one reel. Raises FetchError when it is worth trying again."""
    from . import transcribe

    op = {"type": "transcript", "video_id": video_id}
    if (cfg.get("transcribe") or "off") == "off":
        op.update(status="none", error="Instagram reels have no captions, and transcribing is off (see the transcribe setting)")
        return op
    too_long = transcribe.over_limit(duration, cfg)
    if too_long:
        op.update(status="none", error=f"Instagram reels have no captions, and {too_long}")
        return op
    with tempfile.TemporaryDirectory(dir=workdir or fetch.cache_dir()) as tmp:
        folder = Path(tmp)
        try:
            media = download(media_url, folder)
        except fetch.FetchError as first:
            try:
                media = download_page(video_id, cfg, folder)
            except fetch.FetchError as second:
                said = str(second).lower()
                # When the link the extension sent had only expired, the reel is there: yt-dlp's
                # words are not trusted over that, and the extension is asked for a fresh link.
                expired = "has expired" in str(first)
                gone = any(marker in said for marker in GONE) or (not expired and any(marker in said for marker in MAYBE_GONE))
                if gone and not any(marker in said for marker in NEEDS_SIGN_IN):
                    op.update(status="none", error="the reel is no longer on Instagram, or is private")
                    return op
                raise fetch.FetchError(f"{first}; Instagram would not give the reel to yt-dlp either ({str(second)[:160]})")
        try:
            return transcribe.transcribe_file(media, op, cfg, folder, lacking="Instagram reels have no captions")
        except fetch.FetchError as exc:
            if "could not decode" not in str(exc):
                raise
            if not has_sound(media):
                op.update(status="none", error="the reel's video has no sound")
                return op
            # Sound this machine cannot decode: the reel's audio alone, through yt-dlp.
            audio = download_page(video_id, cfg, folder)
            return transcribe.transcribe_file(audio, op, cfg, folder, lacking="Instagram reels have no captions")


SOUND_TRACK = re.compile(rb"hdlr.{8}soun", re.S)


def has_sound(path: Path) -> bool:
    """Whether an MP4 file holds a sound track (a handler box of type "soun"), read in pieces."""
    tail = b""
    with open(path, "rb") as source:
        while True:
            block = source.read(1 << 22)
            if not block:
                return False
            if SOUND_TRACK.search(tail + block):
                return True
            tail = block[-16:]
