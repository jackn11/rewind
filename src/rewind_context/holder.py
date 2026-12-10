"""One loaded copy of the search model for every session on the machine.

Each agent session runs its own Rewind server, and loading the model takes about a second and a
half and 600 MB. So a search does not load the model itself: it asks a small process that holds
the one copy. The first question starts that process, it answers every session's questions, and
it leaves `semantic_keep_seconds` after the last one, so nothing stays in memory while nobody is
searching. When it can't be reached or started, the caller loads the model itself as before."""
from __future__ import annotations

import base64
import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

from . import embed, paths

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None

MAX_REQUEST = 65536
CANNOT_LOAD = 3  # the holder's exit code when it has no model to hold

_started = []  # holders this process started, kept so they are reaped when they leave


def usable() -> bool:
    return fcntl is not None and hasattr(socket, "AF_UNIX")


def socket_path() -> Path:
    return paths.home() / "search-model.sock"


# ---- the process that holds the model ----------------------------------------------------

def serve(make=None, keep=None, cfg=None) -> int:
    """Hold the model and answer questions until none has come for `keep` seconds."""
    if not usable():
        return CANNOT_LOAD
    cfg = paths.load_config() if cfg is None else cfg
    keep = float(cfg.get("semantic_keep_seconds") or 0) if keep is None else float(keep)
    lock = open(paths.ensure_home() / "search-model.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock.close()
        return 0  # another holder has the model, or is loading it
    path, server, asked, began = socket_path(), None, 0, time.monotonic()
    try:
        try:
            embedder = make() if make else embed.Embedder(threads=cfg.get("semantic_threads") or 4)
        except Exception as exc:
            _log(f"the search model could not be loaded: {type(exc).__name__}: {str(exc)[:200]}")
            return CANNOT_LOAD
        try:
            path.unlink()  # left by a holder that was killed
        except FileNotFoundError:
            pass
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        mask = os.umask(0o177)  # the socket is this user's alone
        try:
            server.bind(str(path))
        finally:
            os.umask(mask)
        server.listen(32)
        server.settimeout(0.2)
        try:
            signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))  # leave tidily when told to
        except ValueError:
            pass  # not the main thread (the tests)
        last = time.monotonic()
        while True:
            try:
                conn, _ = server.accept()
            except socket.timeout:
                if time.monotonic() - last >= keep:
                    break
                continue
            with conn:
                if _answer(conn, embedder):
                    asked += 1
                    last = time.monotonic()
    except OSError as exc:
        _log(f"the search model's holder stopped: {exc}")
        return CANNOT_LOAD
    finally:
        if server is not None:
            server.close()
            try:
                path.unlink()
            except OSError:
                pass
            _log(f"search model let go after {asked} question{'s' if asked != 1 else ''}, {time.monotonic() - began:.0f} s in memory")
        lock.close()
    return 0


def _answer(conn, embedder) -> int:
    try:
        conn.settimeout(5)
        data = b""
        while not data.endswith(b"\n") and len(data) < MAX_REQUEST:
            piece = conn.recv(65536)
            if not piece:
                break
            data += piece
        request = json.loads(data)
        if request.get("key") != embed.KEY:
            reply = {"error": "this holder has another model"}  # one from before an upgrade
        else:
            vector = embedder.query(str(request.get("query") or ""))
            reply = {"vector": base64.b64encode(_floats(vector)).decode("ascii")}
    except Exception as exc:
        reply = {"error": f"{type(exc).__name__}: {str(exc)[:200]}"}
    try:
        conn.sendall((json.dumps(reply) + "\n").encode("utf-8"))
    except OSError:
        return 0
    return 1 if "vector" in reply else 0


def _floats(vector) -> bytes:
    import numpy as np

    return np.asarray(vector, dtype="<f4").tobytes()


def _log(message: str) -> None:
    from . import worker

    worker.log(message)


# ---- asking it ----------------------------------------------------------------------------

def ask(text: str, cfg: dict, start=None, wait: float = 20.0):
    """The question's vector from the shared model, starting its holder when none is running.
    None when that can't be done here; the caller then loads the model itself."""
    if not usable():
        return None
    _started[:] = [proc for proc in _started if proc.poll() is None]
    request = (json.dumps({"key": embed.KEY, "query": text}) + "\n").encode("utf-8")
    if len(request) > MAX_REQUEST:
        return None
    reply = _send(request)
    if reply is None:
        proc = (start or _start)()
        if proc is not None:
            _started.append(proc)
        deadline = time.monotonic() + wait
        while reply is None and time.monotonic() < deadline:
            # 0 means another holder already has the model: it is that one we are waiting for.
            if proc is not None and proc.poll() not in (None, 0):
                return None
            time.sleep(0.05)
            reply = _send(request)
    if not reply or "vector" not in reply:
        return None
    try:
        import numpy as np

        vector = np.frombuffer(base64.b64decode(reply["vector"]), dtype="<f4").astype(np.float32)
    except (ValueError, TypeError):
        return None
    return vector if vector.shape == (embed.MODEL["dim"],) else None


def running() -> bool:
    """Whether a holder has the model in memory now."""
    if not usable():
        return False
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(1)
            conn.connect(str(socket_path()))
    except OSError:
        return False
    return True


def _send(request: bytes):
    """One question to a running holder: its reply, or None when there is none to ask."""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(15)
            conn.connect(str(socket_path()))
            conn.sendall(request)
            data = b""
            while not data.endswith(b"\n"):
                piece = conn.recv(65536)
                if not piece:
                    break
                data += piece
        return json.loads(data)
    except (OSError, ValueError):
        return None


def _start():
    try:
        log = open(paths.log_path(), "ab")
    except OSError:
        log = None
    try:
        return subprocess.Popen(
            [sys.executable, "-m", "rewind_context", "hold"],
            stdin=subprocess.DEVNULL, stdout=log or subprocess.DEVNULL, stderr=log or subprocess.DEVNULL,
            start_new_session=True, close_fds=True,
        )
    except OSError:
        return None
    finally:
        if log is not None:
            log.close()
