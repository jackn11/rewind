"""The native messaging host: the browser extension talks to this over stdin and stdout.

Each message is a 4-byte length in native byte order followed by UTF-8 JSON, both ways.
Nothing but those messages may be written to stdout.
"""
from __future__ import annotations

import json
import struct
import subprocess
import sys

from . import __version__, paths
from .store import Store, StoreError

MAX_REPLY = 900_000  # browsers refuse replies over 1 MB

# The records an extension may send. The status reply names them, so that a newer extension
# does not send a kind this program would refuse.
ACCEPTS = ("watch", "forget", "save", "share")


def read_message(stream):
    header = stream.read(4)
    if len(header) < 4:
        return None
    (length,) = struct.unpack("=I", header)
    body = stream.read(length)
    if len(body) < length:
        return None
    return json.loads(body.decode("utf-8"))


def write_message(stream, message) -> None:
    body = json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(body) > MAX_REPLY:
        body = json.dumps({"ok": False, "error": "reply too large"}).encode("utf-8")
    stream.write(struct.pack("=I", len(body)))
    stream.write(body)
    stream.flush()


def start_worker() -> None:
    """Fetch transcripts and forward records in a process that outlives this one."""
    try:
        log = open(paths.log_path(), "ab")
    except OSError:
        log = subprocess.DEVNULL
    try:
        subprocess.Popen(
            [sys.executable, "-m", "rewind_context", "work"],
            stdin=subprocess.DEVNULL, stdout=log, stderr=log,
            start_new_session=True, close_fds=True,
        )
    except OSError:
        pass


def recent(store: Store, limit: int = 5) -> list:
    return [
        {
            "id": v["id"], "url": v["url"], "title": v["title"] or v["id"], "channel": v["channel"], "shared": bool(v.get("shared_at")),
            "last_watched_at": v["last_watched_at"], "watched_seconds": v["watched_seconds"],
            "duration": v["duration"], "transcript": v["transcript_status"],
        }
        for v in store.list(limit=limit)
    ]


def handle(store: Store, message: dict, cfg: dict) -> dict:
    kind = message.get("type") if isinstance(message, dict) else None
    if kind == "status":
        stats = store.stats()
        return {
            "ok": True, "version": __version__, "home": str(paths.home()),
            "videos": stats["videos"], "saved": stats["saved"], "with_transcript": stats["with_transcript"],
            "pending": stats["pending"], "reels": stats["reels"], "relink": store.needs_media_url(),
            "recent": recent(store, int(message.get("recent") if message.get("recent") is not None else 5)),
            "accepts": list(ACCEPTS),
        }
    if kind in ACCEPTS:
        result = store.apply(message, queue=bool(cfg.get("forward_command")))
        start_worker()
        return result
    if kind == "wake":
        # Sent by the extension once an hour, so that work which failed earlier is picked up again
        # even when nothing new has been watched.
        start_worker()
        return {"ok": True}
    if kind == "batch":
        applied, skipped = 0, []
        for op in message.get("ops") or []:
            try:
                if not isinstance(op, dict) or op.get("type") not in ACCEPTS:
                    raise StoreError("only watch, save, share and forget records can be sent together")
                store.apply(op, queue=bool(cfg.get("forward_command")))
                applied += 1
            except StoreError as exc:  # one bad record must not hold back the rest
                skipped.append(str(exc))
        if applied:
            start_worker()
        return {"ok": True, "applied": applied, "skipped": skipped[:20]}
    return {"ok": False, "error": f"unknown message type: {kind!r}"}


def main() -> int:
    stdin, stdout = sys.stdin.buffer, sys.stdout.buffer
    paths.ensure_home()
    cfg = paths.load_config()
    store = Store()
    try:
        while True:
            try:
                message = read_message(stdin)
            except ValueError as exc:
                write_message(stdout, {"ok": False, "error": f"bad message: {exc}"})
                continue
            if message is None:
                return 0
            try:
                reply = handle(store, message, cfg)
            except StoreError as exc:
                reply = {"ok": False, "error": str(exc)}
            except Exception as exc:  # never die silently: the extension shows this
                reply = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
            write_message(stdout, reply)
    finally:
        store.close()
