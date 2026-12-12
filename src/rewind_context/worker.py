"""Background work after a video is recorded: fetch its transcript, then forward new records.

One worker runs at a time (a lock file). It exits when nothing is due, and the native host
starts it again whenever the extension reports something.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time

from . import fetch, instagram, paths
from .store import Store, StoreError, is_instagram, now_iso

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None

MAX_LOG_BYTES = 2_000_000


def log(message: str) -> None:
    line = f"{now_iso()} {message}\n"
    try:
        path = paths.log_path()
        if path.exists() and path.stat().st_size > MAX_LOG_BYTES:
            path.write_text("")
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(line)
    except OSError:
        pass


def _lock():
    handle = open(paths.ensure_home() / "worker.lock", "w")
    if fcntl is None:
        return handle
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


_last_fetch = [0.0]

# YouTube refuses a signed-out program for up to an hour once it has asked for about 300 videos
# in an hour (yt-dlp's figures). A few videos are fetched one after the other; a longer list, a
# Watch Later list on its first reading say, is spread out to "fetches_per_hour".
QUICK_FETCHES = 20


class _Allowance:
    """How many fetches may still go one after the other. One comes back every `every` seconds."""

    def __init__(self, most: int):
        self.most = most
        self.reset()

    def reset(self) -> None:
        self.left = float(self.most)
        self.at = None

    def wait(self, every: float) -> float:
        """Seconds until the next fetch may start."""
        now = time.monotonic()
        if self.at is not None:
            self.left = min(float(self.most), self.left + (now - self.at) / every)
        self.at = now
        return 0.0 if self.left >= 1 - 1e-6 else (1 - self.left) * every

    def take(self) -> None:
        self.left -= 1


_allowance = _Allowance(QUICK_FETCHES)


def _pace(cfg: dict) -> None:
    """Leave a gap between two videos' fetches, and a longer one once many have been fetched in
    a row. A burst of them (the first read of a month of history, say) would otherwise look like
    a scraper to YouTube, which then refuses for a while."""
    pause = float(cfg.get("fetch_pause_seconds") or 0)
    wait = _last_fetch[0] + pause - time.monotonic() if _last_fetch[0] else 0.0
    per_hour = float(cfg.get("fetches_per_hour") or 0)
    if per_hour > 0:
        wait = max(wait, _allowance.wait(3600 / per_hour))
    if wait > 0:
        time.sleep(wait)
    if per_hour > 0:
        _allowance.wait(3600 / per_hour)  # counts the time just waited
        _allowance.take()


def fetch_one(store: Store, video_id: str, cfg: dict) -> dict:
    """The transcript op for one video: YouTube's captions, or an Instagram reel's audio."""
    if is_instagram(video_id):
        video = store.video(video_id) or {}
        return instagram.fetch_reel(video_id, cfg, media_url=video.get("media_url"), duration=video.get("duration"))
    return fetch.fetch(video_id, cfg)


REFUSALS_BEFORE_STOPPING = 3
HOLD_MINUTES = 60
_said_held = [False]


def fetch_due(store: Store, cfg: dict, limit: int = 20, verbose: bool = False) -> int:
    done = 0
    held = store.fetching_held_seconds()
    if held and verbose and not _said_held[0]:
        _said_held[0] = True
        print(f"YouTube is refusing this address: transcripts wait another {max(1, round(held / 60))} min (rewind fetch --retry tries now)", file=sys.stderr)
    forwarding = bool(cfg.get("forward_command"))
    refused_in_a_row = 0
    # While YouTube is held off, Instagram reels are still made: their videos come from elsewhere.
    for video_id in store.due_transcripts(limit, instagram_only=bool(held)):
        reel = is_instagram(video_id)
        if not reel:
            _pace(cfg)  # YouTube's limits; a reel's video comes from Instagram's servers
        started = time.time()
        try:
            op = fetch_one(store, video_id, cfg)
        except fetch.FetchError as exc:
            op = store.retry_op(video_id, str(exc))
        except Exception as exc:
            op = store.retry_op(video_id, f"{type(exc).__name__}: {exc}")
        # A retry is local bookkeeping; only outcomes go to the other machine.
        store.apply(op, queue=forwarding and op["status"] != "pending")
        detail = op.get("error") or f"{op.get('kind')} {op.get('lang')}, {len(op.get('segments') or [])} lines"
        message = f"transcript {video_id}: {op['status']} ({detail}) in {time.time() - started:.1f}s"
        log(message)
        if verbose:
            print(message, file=sys.stderr)
        done += 1
        # Only YouTube's refusals count: Instagram's have nothing to do with this address.
        if not reel:
            _last_fetch[0] = time.monotonic()
            refused_in_a_row = refused_in_a_row + 1 if op["status"] in ("pending", "error") and fetch.refused(op.get("error") or "") else 0
        if refused_in_a_row >= REFUSALS_BEFORE_STOPPING:
            # Asking for the rest would only add to it: they wait, untried, until the hold is over.
            store.hold_fetching(HOLD_MINUTES)
            message = f"YouTube refused {REFUSALS_BEFORE_STOPPING} videos in a row: no transcripts are fetched for {HOLD_MINUTES} minutes"
            log(message)
            if verbose:
                print(message, file=sys.stderr)
            break
    return done


def fetch_again(store: Store, cfg: dict, video_ids, verbose: bool = False) -> dict:
    """Fetch transcripts once more for videos that already have one.

    A stored transcript is replaced only by a new transcript: when the new attempt fails or finds
    nothing, what is stored stays. Three refusals in a row end the run. Returns how many were
    replaced, how many of those came back in another language, how many were kept, and how many
    were not tried."""
    counts = {"replaced": 0, "language_changed": 0, "kept": 0, "not_tried": 0}
    forwarding = bool(cfg.get("forward_command"))
    video_ids = list(video_ids)
    refused_in_a_row = 0
    for index, video_id in enumerate(video_ids):
        before = store.video(video_id)
        if not before:
            continue
        if refused_in_a_row >= REFUSALS_BEFORE_STOPPING:
            # YouTube is refusing, or the network is gone: asking for the rest would only add to it.
            counts["not_tried"] = sum(1 for rest in video_ids[index:] if store.video(rest))
            message = f"stopped after {refused_in_a_row} refusals in a row; {counts['not_tried']} not tried. Run it again later."
            log(message)
            if verbose:
                print(message, file=sys.stderr)
            break
        reel = is_instagram(video_id)
        if not reel:
            _pace(cfg)
        started = time.time()
        try:
            op = fetch_one(store, video_id, cfg)
            refused_in_a_row = 0
        except Exception as exc:  # a refusal, no network: the stored transcript stays
            op = {"status": "error", "error": str(exc) or type(exc).__name__}
            refused_in_a_row += 1
        if not reel:
            _last_fetch[0] = time.monotonic()
        if op.get("status") == "ok":
            store.apply(op, queue=forwarding)
            counts["replaced"] += 1
            was = f"{before.get('transcript_kind')} {before.get('transcript_lang')}"
            now = f"{op.get('kind')} {op.get('lang')}"
            if was != now:
                counts["language_changed"] += 1
            detail = f"{now}, {len(op.get('segments') or [])} lines" + (f", was {was}" if was != now else "")
            message = f"transcript {video_id} again: ok ({detail}) in {time.time() - started:.1f}s"
            if forwarding and counts["replaced"] % 20 == 0:
                forward(store, cfg)
        else:
            counts["kept"] += 1
            message = f"transcript {video_id} again: kept what is stored ({op.get('error') or op.get('status')})"
        log(message)
        if verbose:
            print(message, file=sys.stderr)
    return counts


def forward(store: Store, cfg: dict, verbose: bool = False) -> int:
    """Send queued records to `forward_command` as JSON lines. Returns how many went."""
    command = cfg.get("forward_command")
    if not command:
        return 0
    if isinstance(command, str):
        command = [command]
    command = [os.path.expanduser(part) for part in command]
    sent = 0
    # Only what is queued now: records that keep coming in (a long first reading) would otherwise
    # keep this going while no transcript is fetched. They go on the next round.
    last = store.outbox_last()
    while True:
        rows = [row for row in store.outbox(200) if row["seq"] <= last]
        if not rows:
            return sent
        payload = "".join(row["payload"] + "\n" for row in rows).encode("utf-8")
        try:
            result = subprocess.run(command, input=payload, capture_output=True, timeout=300)
        except (OSError, subprocess.TimeoutExpired) as exc:
            log(f"forward failed: {exc}")
            if verbose:
                print(f"forward failed: {exc}", file=sys.stderr)
            return sent
        if result.returncode != 0:
            detail = result.stderr.decode("utf-8", "replace").strip()[-300:]
            log(f"forward failed (exit {result.returncode}): {detail}")
            if verbose:
                print(f"forward failed (exit {result.returncode}): {detail}", file=sys.stderr)
            return sent
        store.outbox_done(rows[-1]["seq"])
        sent += len(rows)
        log(f"forwarded {len(rows)} records")


def embed_due(store: Store, cfg: dict, verbose: bool = False, embedder=None) -> int:
    """Make the vectors that searching by meaning needs, for transcripts that have none yet."""
    from . import embed

    if not embed.wanted(cfg) or (embedder is None and not embed.available()):
        return 0
    # Passages are embedded where "embed_passages" is on; a summary's one vector is made
    # wherever the summary is, since that may be the machine that wrote it.
    ids = store.without_vectors(embed.KEY, 1000) if cfg.get("embed_passages", True) else []
    summaries = store.without_summary_vector(embed.SUMMARY_KEY)
    if not ids and not summaries:
        return 0
    done = 0
    try:
        if embedder is None:
            if not embed.model_ready():
                log(f"fetching the search model {embed.MODEL['name']} (once, 436 MB)")
                embed.download()
            embedder = embed.Embedder(threads=cfg.get("semantic_threads"))
        for video_id in summaries:
            video = store.video(video_id)
            if not video or not video.get("summary"):
                continue
            vector = embedder.passages([embed.summary_text(video["title"], video["channel"], video["summary"], video.get("topics"))])
            result = store.apply(
                {"type": "summary_vector", "video_id": video_id, "key": embed.SUMMARY_KEY, "dim": int(vector.shape[1]),
                 "vector": embed.to_text(embed.pack(vector)), "summary_at": video.get("summary_at")},
                queue=bool(cfg.get("forward_command")),
            )
            done += 1 if result.get("summary_vector") else 0
        for video_id in ids:
            video = store.video(video_id)
            passages = store.passages(video_id)
            if not video or not passages:
                continue
            vectors = embedder.passages([embed.passage_text(video["title"], video["channel"], passage) for _start, passage in passages])
            result = store.apply(
                {
                    "type": "embedding", "video_id": video_id, "key": embed.KEY, "dim": int(vectors.shape[1]),
                    "starts": [start for start, _passage in passages], "vectors": embed.to_text(embed.pack(vectors)),
                },
                queue=bool(cfg.get("forward_command")),
            )
            if result.get("passages"):
                done += 1
                if verbose:
                    print(f"{video_id}: {result['passages']} passages embedded", file=sys.stderr)
    except Exception as exc:  # searching by words goes on working; the next run tries again
        log(f"embedding failed: {type(exc).__name__}: {exc}")
        if verbose:
            print(f"embedding failed: {type(exc).__name__}: {exc}", file=sys.stderr)
    if done:
        log(f"embedded {done} transcript{'s' if done != 1 else ''} or summar{'ies' if done != 1 else 'y'}")
    return done


def summarize_due(store: Store, cfg: dict, verbose: bool = False, api=None, limit: int = 1000) -> int:
    """Have the model write the entry of each video that has a transcript and none yet."""
    from . import summarize

    if not summarize.wanted(cfg) or (api is None and not summarize.available()):
        return 0
    ids = store.without_summary(limit)
    if not ids:
        return 0
    done = failed = 0
    for video_id in ids:
        video, segments = store.video(video_id), store.segments(video_id)
        if not video or not segments:
            continue
        try:
            if api is None:
                api = summarize.client(cfg)
            summary, topics, model = summarize.summarize(api, cfg, video, segments)
        except Exception as exc:  # the next run tries again; three in a row and this run stops
            failed += 1
            log(f"summary {video_id}: failed: {type(exc).__name__}: {str(exc)[:200]}")
            if verbose:
                print(f"{video_id}: no summary: {type(exc).__name__}: {str(exc)[:200]}", file=sys.stderr)
            if failed >= 3:
                break
            continue
        failed = 0
        store.apply(
            {"type": "summary", "video_id": video_id, "summary": summary, "topics": topics, "model": model,
             "transcript_at": video.get("transcript_at"), "at": now_iso()},
            queue=bool(cfg.get("forward_command")),
        )
        done += 1
        if verbose:
            print(f"{video_id}: summary written ({len(summary.split())} words)", file=sys.stderr)
    if done:
        log(f"wrote {done} summar{'ies' if done != 1 else 'y'}")
    return done


def has_own_work(store: Store, cfg: dict) -> bool:
    """Whether a run on this machine would write a summary or make vectors."""
    from . import embed, summarize

    if summarize.wanted(cfg) and summarize.available() and store.without_summary(1):
        return True
    if not embed.wanted(cfg) or not embed.available():
        return False
    return bool(store.without_summary_vector(embed.SUMMARY_KEY, 1) or (cfg.get("embed_passages", True) and store.without_vectors(embed.KEY, 1)))


def _until_something_is_due(store: Store, cfg: dict):
    """Seconds until something that failed can be tried again; None when nothing is waiting."""
    waits = []
    if cfg.get("fetch_transcripts", True):
        held = store.fetching_held_seconds()
        if held:
            if store.transcripts_waiting():
                waits.append(held)
            reel = store.seconds_to_next_retry(instagram_only=True)  # reels are not held
            if reel is not None:
                waits.append(reel)
        else:
            retry = store.seconds_to_next_retry()
            if retry is not None:
                waits.append(retry)
    if cfg.get("forward_command") and store.outbox_size():
        waits.append(60.0)
    return min(waits) if waits else None


def run(verbose: bool = False) -> int:
    lock = _lock()
    if lock is None:
        return 0
    cfg = paths.load_config()
    store = Store()
    try:
        # A run ends when nothing is left to do. When something failed and may be tried again soon
        # (the network dropped for a minute, say), it stays for that instead of leaving the work
        # until the next video is watched.
        stay = float(cfg.get("stay_minutes") or 0) * 60
        stay_until = time.monotonic() + stay
        for _ in range(5000):
            # What is already recorded goes to the other machine first; transcripts follow as they come.
            forwarded = forward(store, cfg, verbose=verbose)
            fetched = fetch_due(store, cfg, verbose=verbose) if cfg.get("fetch_transcripts", True) else 0
            fetched += embed_due(store, cfg, verbose=verbose)
            if summarize_due(store, cfg, verbose=verbose):
                fetched += 1 + embed_due(store, cfg, verbose=verbose)  # the new summaries' vectors
            forwarded += forward(store, cfg, verbose=verbose)
            if fetched or forwarded:
                stay_until = time.monotonic() + stay
                continue
            wait = _until_something_is_due(store, cfg)
            if wait is None or time.monotonic() + wait > stay_until:
                break
            time.sleep(min(max(wait, 0.05), 15))
    finally:
        store.close()
        lock.close()
    return 0


def ingest(stream, verbose: bool = False) -> int:
    """Apply JSON-lines records from another machine's `forward_command`."""
    cfg = paths.load_config()
    store = Store()
    count = 0
    try:
        for raw in stream:
            raw = raw.strip()
            if not raw:
                continue
            try:
                store.apply(json.loads(raw), queue=bool(cfg.get("forward_command")))
            except (ValueError, StoreError) as exc:
                # One bad record must not block every record behind it.
                log(f"ingest skipped a record: {exc}")
                print(f"rewind ingest: skipped a record: {exc}", file=sys.stderr)
                continue
            count += 1
    finally:
        store.close()
    if verbose:
        print(f"ingested {count} records", file=sys.stderr)
    return count
