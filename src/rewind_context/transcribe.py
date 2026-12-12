"""For a video with no captions: download its audio and turn the speech into text.

    transcribe = "local"   a Whisper model on this computer (mlx-whisper on Apple silicon,
                           faster-whisper elsewhere); nothing leaves the machine
    transcribe = "api"     an OpenAI-compatible transcription API; the audio is uploaded
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import uuid
import wave
from pathlib import Path

from . import fetch, text

LOCAL_MODELS = {"mlx": "mlx-community/whisper-large-v3-turbo", "faster-whisper": "large-v3-turbo"}
API_MODEL = "whisper-1"
API_LIMIT_BYTES = 24_000_000  # the API refuses files over 25 MB
CHUNK_SECONDS = 600
SAMPLE_RATE = 16_000


class CannotTranscribe(Exception):
    """This setup cannot transcribe (something is missing); trying again will not help."""


# ---- audio --------------------------------------------------------------------------------

# yt-dlp's order of preference for the upload: the video's own language first, then the smaller file.
SMALLEST = ["lang", "+size", "+br"]


def download_audio(video_id: str, cfg: dict, folder: Path, smallest: bool = False) -> Path:
    import yt_dlp

    # macOS's own converter reads m4a but not webm, so m4a comes first.
    opts = fetch.ydl_options(cfg, skip_download=False, format="bestaudio[ext=m4a]/bestaudio/best", outtmpl=str(folder / "audio.%(ext)s"))
    if smallest:
        # Not "worstaudio": on a video with dubbed audio tracks that is a dub. This is the smallest
        # file among the audio in the video's own language.
        opts["format_sort"] = SMALLEST
    opts.pop("ignore_no_formats_error", None)
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=True)
    except Exception as exc:
        raise fetch.FetchError(f"could not download the audio: {' '.join(str(exc).split())[:240]}")
    files = sorted(p for p in folder.glob("audio.*") if not p.name.endswith(".part"))
    if not files:
        raise fetch.FetchError("could not download the audio: nothing was saved")
    return files[0]


def to_wav(audio: Path, folder: Path):
    """16 kHz mono WAV of the audio, or None when this machine has nothing that can decode it."""
    fetch.extend_path()
    out = folder / "speech.wav"
    if sys.platform == "darwin" and shutil.which("afconvert") and audio.suffix.lower() in (".m4a", ".mp4", ".aac", ".mp3", ".wav"):
        command = ["afconvert", "-f", "WAVE", "-d", f"LEI16@{SAMPLE_RATE}", "-c", "1", str(audio), str(out)]
    elif shutil.which("ffmpeg"):
        command = ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", str(audio), "-ac", "1", "-ar", str(SAMPLE_RATE), str(out)]
    else:
        return None
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0 or not out.exists():
        raise fetch.FetchError(f"could not decode the audio: {result.stderr.strip()[-200:]}")
    return out


def split_wav(wav: Path, folder: Path, seconds: int = CHUNK_SECONDS) -> list:
    """Cut a WAV into pieces of `seconds`. Returns [(path, offset_seconds)]."""
    pieces = []
    with wave.open(str(wav), "rb") as source:
        rate = source.getframerate()
        index = 0
        while True:
            frames = source.readframes(rate * seconds)
            if not frames:
                break
            path = folder / f"piece-{index:04d}.wav"
            with wave.open(str(path), "wb") as piece:
                piece.setnchannels(source.getnchannels())
                piece.setsampwidth(source.getsampwidth())
                piece.setframerate(rate)
                piece.writeframes(frames)
            pieces.append((path, index * seconds))
            index += 1
    return pieces


def shrink(wav: Path):
    """A small compressed copy for uploading, when this machine can make one."""
    out = wav.with_suffix(".m4a")
    if sys.platform == "darwin" and shutil.which("afconvert"):
        command = ["afconvert", "-f", "m4af", "-d", "aac", "-b", "32000", str(wav), str(out)]
    elif shutil.which("ffmpeg"):
        command = ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", str(wav), "-b:a", "32k", str(out)]
    else:
        return wav
    result = subprocess.run(command, capture_output=True)
    return out if result.returncode == 0 and out.exists() and out.stat().st_size > 0 else wav


# ---- a model on this computer -------------------------------------------------------------

def local_backend():
    try:
        import mlx_whisper  # noqa: F401

        return "mlx"
    except ImportError:
        pass
    try:
        import faster_whisper  # noqa: F401

        return "faster-whisper"
    except ImportError:
        return None


def transcribe_local(audio: Path, cfg: dict, folder: Path):
    backend = local_backend()
    if backend is None:
        raise CannotTranscribe('no speech model is installed (install the "mlx" extra on Apple silicon or the "whisper" extra elsewhere; see the README)')
    model = cfg.get("transcribe_model") or LOCAL_MODELS[backend]
    # The model hub draws a progress bar each time it checks its files; keep it out of the log.
    os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
    if backend == "mlx":
        import mlx_whisper
        import numpy

        wav = to_wav(audio, folder)
        if wav is None:
            raise CannotTranscribe("nothing on this computer can decode the audio (install ffmpeg)")
        with wave.open(str(wav), "rb") as source:
            samples = numpy.frombuffer(source.readframes(source.getnframes()), dtype=numpy.int16)
        # Whisper can be given its own earlier text as context, and that is its default. Measured on
        # whole videos, it then sometimes falls into repeating one phrase dozens of times; without
        # it the transcripts were closer to the human captions and no slower.
        result = mlx_whisper.transcribe(
            samples.astype(numpy.float32) / 32768.0, path_or_hf_repo=model, verbose=None, condition_on_previous_text=False
        )
        segments = [[seg["start"], seg["end"] - seg["start"], seg["text"]] for seg in result.get("segments") or []]
        return segments, result.get("language") or "", f"mlx-whisper {model.split('/')[-1]}"

    from faster_whisper import WhisperModel

    found, info = WhisperModel(model, device="auto", compute_type="auto").transcribe(str(audio), vad_filter=True, condition_on_previous_text=False)
    segments = [[seg.start, seg.end - seg.start, seg.text] for seg in found]
    return segments, getattr(info, "language", "") or "", f"faster-whisper {model}"


# ---- an API -------------------------------------------------------------------------------

def api_key(cfg: dict) -> str:
    path = cfg.get("transcribe_api_key_file")
    if path:
        try:
            return Path(os.path.expanduser(path)).read_text().strip()
        except OSError as exc:
            raise CannotTranscribe(f"cannot read the API key file: {exc}")
    key = os.environ.get(cfg.get("transcribe_api_key_env") or "OPENAI_API_KEY", "").strip()
    if not key:
        raise CannotTranscribe("no API key: set transcribe_api_key_file to a file that holds it")
    return key


def _post(url: str, key: str, fields: dict, upload: Path) -> dict:
    boundary = uuid.uuid4().hex
    body = bytearray()
    for name, value in fields.items():
        body += f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
    body += f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{upload.name}"\r\nContent-Type: application/octet-stream\r\n\r\n'.encode()
    body += upload.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
    request = urllib.request.Request(
        url, data=bytes(body), method="POST",
        headers={"Authorization": f"Bearer {key}", "Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    with urllib.request.urlopen(request, timeout=600) as response:
        return json.loads(response.read().decode("utf-8"))


def _api_piece(url: str, key: str, model: str, piece: Path) -> dict:
    try:
        return _post(url, key, {"model": model, "response_format": "verbose_json", "timestamp_granularities[]": "segment"}, piece)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:300]
        if exc.code == 400 and ("response_format" in detail or "timestamp" in detail):
            # A model that returns text without times: the piece's start is its time.
            try:
                return _post(url, key, {"model": model, "response_format": "json"}, piece)
            except urllib.error.HTTPError as again:
                exc, detail = again, again.read().decode("utf-8", "replace")[:300]
        if exc.code in (401, 403):
            raise CannotTranscribe(f"the transcription API refused the key (HTTP {exc.code})")
        if exc.code in (408, 409, 429) or exc.code >= 500:
            raise fetch.FetchError(f"transcription API: HTTP {exc.code}")
        raise CannotTranscribe(f"transcription API: HTTP {exc.code}: {detail}")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise fetch.FetchError(f"transcription API unreachable: {exc}")


def transcribe_api(audio: Path, cfg: dict, folder: Path):
    key = api_key(cfg)
    url = cfg.get("transcribe_api_url") or "https://api.openai.com/v1/audio/transcriptions"
    model = cfg.get("transcribe_model") or API_MODEL
    wav = to_wav(audio, folder)
    if wav is not None:
        pieces = [(shrink(path), offset) for path, offset in split_wav(wav, folder)]
    elif audio.stat().st_size <= API_LIMIT_BYTES:
        pieces = [(audio, 0)]
    else:
        raise CannotTranscribe("the audio is over the API's 25 MB limit and nothing here can split it (install ffmpeg)")
    segments, language = [], ""
    for piece, offset in pieces:
        if piece.stat().st_size > API_LIMIT_BYTES:
            raise CannotTranscribe("a piece of the audio is over the API's 25 MB limit (install ffmpeg)")
        answer = _api_piece(url, key, model, piece)
        language = language or answer.get("language") or ""
        if answer.get("segments"):
            segments += [[offset + seg["start"], seg["end"] - seg["start"], seg["text"]] for seg in answer["segments"]]
        elif (answer.get("text") or "").strip():
            segments.append([offset, CHUNK_SECONDS, answer["text"]])
    return segments, language, f"api {model}"


# ---- entry --------------------------------------------------------------------------------

def transcribe_file(audio: Path, op: dict, cfg: dict, folder: Path, lacking: str = "no captions") -> dict:
    """Finish a transcript op from a downloaded audio or video file. `lacking` says why the
    audio is being transcribed, for the reason given when that gives nothing."""
    mode = cfg.get("transcribe")
    try:
        if mode == "local":
            segments, language, source = transcribe_local(audio, cfg, folder)
        elif mode == "api":
            segments, language, source = transcribe_api(audio, cfg, folder)
        else:
            raise CannotTranscribe(f"unknown transcribe setting: {mode!r}")
    except CannotTranscribe as exc:
        op.update(status="none", error=f"{lacking}; {exc}")
        return op
    segments = text.normalize_segments(segments)
    if not segments:
        op.update(status="none", error=f"{lacking}, and no speech was found in the audio")
        return op
    op.update(status="ok", lang=language, kind="speech-model", source=source, segments=segments)
    return op


def over_limit(duration, cfg: dict) -> str:
    """Why a video is too long to transcribe under "transcribe_max_minutes", or ""."""
    limit = float(cfg.get("transcribe_max_minutes") or 0)
    if limit and (duration or 0) > limit * 60:
        return f"at {text.fmt_time(duration)} it is over the {limit:g}-minute limit for transcribing"
    return ""


def transcribe_video(video_id: str, op: dict, cfg: dict, workdir=None) -> dict:
    """Finish the transcript op for a YouTube video that has no captions."""
    mode = cfg.get("transcribe")
    too_long = over_limit((op.get("meta") or {}).get("duration"), cfg)
    if too_long:
        op.update(status="none", error=f"no captions, and {too_long}")
        return op
    try:
        with tempfile.TemporaryDirectory(dir=workdir or fetch.cache_dir()) as tmp:
            folder = Path(tmp)
            audio = download_audio(video_id, cfg, folder, smallest=(mode == "api"))
            return transcribe_file(audio, op, cfg, folder)
    except fetch.FetchError as exc:
        if not fetch.gone(str(exc)):
            raise
        # An age-restricted video, say: YouTube lists it but gives its audio only to a signed-in viewer.
        op.update(status="none", error=f"no captions, and the audio cannot be had: {fetch.why_gone(str(exc))}")
        return op
