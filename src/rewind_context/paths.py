"""Where Rewind keeps its files, and its settings."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

DEFAULTS = {
    # Fetch captions for watched videos on this machine. Turn off on a machine that only
    # receives records from another one (see "forward_command").
    "fetch_transcripts": True,
    # How long a run waits around for something that failed and may be tried again soon.
    "stay_minutes": 15,
    # Seconds to leave between two videos' fetches, and how many videos a long list is spread
    # to in an hour (YouTube refuses a signed-out program at about 300). 0: no such limit.
    "fetch_pause_seconds": 3,
    "fetches_per_hour": 240,
    # Preferred caption languages when a video's own language has none.
    "languages": ["en"],
    # Passed to yt-dlp as --cookies-from-browser when set, for example "firefox".
    "cookies_from_browser": None,
    # What to do with a video that has no captions: "off", "local" or "api".
    "transcribe": "off",
    "transcribe_model": None,
    "transcribe_api_url": "https://api.openai.com/v1/audio/transcriptions",
    "transcribe_api_key_env": "OPENAI_API_KEY",
    "transcribe_api_key_file": None,
    "transcribe_max_minutes": 240,
    # Search by meaning as well as by words: "auto" (when the optional packages are installed)
    # or "off". "embed_passages" off on a machine that gets its vectors from another one.
    "semantic": "auto",
    "embed_passages": True,
    "semantic_threads": None,
    # The loaded model is shared by every session on the machine and leaves this many seconds
    # after the last search. 0: each search loads it for itself.
    "semantic_keep_seconds": 60,
    # A short entry per video, written by a language model from the transcript: "off" or "api"
    # (Claude, through Anthropic's SDK; the title and transcript are sent to Anthropic).
    "summarize": "off",
    "summary_model": "claude-opus-5-5",
    "summary_effort": "low",
    "summary_api_key_file": None,
    # A command that receives every new record as JSON lines on stdin, for example
    # ["ssh", "my-server", "rewind", "ingest"]. Used to copy the library to another machine.
    "forward_command": None,
}


def home() -> Path:
    env = os.environ.get("REWIND_HOME")
    if env:
        return Path(env).expanduser()
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "rewind"
    base = os.environ.get("XDG_DATA_HOME")
    return (Path(base).expanduser() if base else Path.home() / ".local" / "share") / "rewind"


def ensure_home() -> Path:
    path = home()
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    return path


def db_path() -> Path:
    return home() / "rewind.db"


def config_path() -> Path:
    return home() / "config.json"


def log_path() -> Path:
    return home() / "rewind.log"


def load_config() -> dict:
    cfg = dict(DEFAULTS)
    try:
        with open(config_path(), encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            cfg.update(data)
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as exc:
        raise SystemExit(f"rewind: cannot read {config_path()}: {exc}")
    return cfg


def save_config(values: dict) -> None:
    ensure_home()
    stored = {}
    try:
        with open(config_path(), encoding="utf-8") as fh:
            stored = json.load(fh)
    except (FileNotFoundError, ValueError):
        stored = {}
    stored.update(values)
    stored = {k: v for k, v in stored.items() if DEFAULTS.get(k, object()) != v}
    tmp = config_path().with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(stored, fh, indent=2)
        fh.write("\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, config_path())
