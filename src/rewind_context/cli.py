"""The `rewind` command."""
from __future__ import annotations

import argparse
import json
import sys

from . import __version__, paths, text


def _store():
    from .store import Store

    return Store()


def cmd_install(args) -> int:
    from . import install

    written = install.install(browsers=args.browser or None, chrome_ids=args.chrome_id or None, everything=args.all)
    if not written:
        print("No supported browser found. Name one: rewind install --browser firefox")
        return 1
    print("Browsers connected: " + ", ".join(name for name, _ in written))
    return 0


def cmd_connect(args) -> int:
    from . import agents

    done = agents.connect(remove=args.remove)
    for name, what in done:
        print(f"{name}: {what}")
    if not done:
        print("No AI app found here (Claude Code, Codex or the Claude desktop app).")
        if not args.remove:
            print(f"Any MCP client works: the server is `{' '.join(agents.server_command())}` over stdio.")
    return 0


def cmd_uninstall(args) -> int:
    from . import install

    removed = install.uninstall()
    for name, path in removed:
        print(f"removed {name}: {path}")
    print(f"The library was kept: {paths.home()}")
    return 0


def cmd_host(args) -> int:
    from . import host

    return host.main()


def cmd_work(args) -> int:
    from . import worker

    return worker.run(verbose=args.verbose)


def cmd_hold(args) -> int:
    from . import holder

    return holder.serve()


def cmd_mcp(args) -> int:
    from . import mcp

    return mcp.main()


def cmd_ingest(args) -> int:
    from . import worker

    worker.ingest(sys.stdin, verbose=True)
    # What this machine is set to add to the records (summaries, vectors) is done by a worker
    # that outlives this command, as on the machine with the browser.
    cfg = paths.load_config()
    store = _store()
    waiting = worker.has_own_work(store, cfg)
    store.close()
    if waiting:
        from . import host

        host.start_worker()
    return 0


def cmd_status(args) -> int:
    from . import fetch, install

    cfg = paths.load_config()
    store = _store()
    stats = store.stats()
    held = store.fetching_held_seconds()
    store.close()
    if args.json:
        print(json.dumps({"version": __version__, "home": str(paths.home()), **stats}, indent=2))
        return 0
    print(f"Rewind {__version__}")
    print(f"Library:      {paths.db_path()}")
    print(f"Videos:       {stats['videos'] - stats['saved']} ({text.fmt_time(stats['watched_seconds'])} watched)")
    if stats["saved"]:
        print(f"Watch Later:  {stats['saved']} saved, not watched")
    print(f"Transcripts:  {stats['with_transcript']} stored, {stats['pending']} waiting, {stats['without_transcript']} without")
    print(f"Last watched: {stats['last_watched_day'] or 'nothing yet'}")
    try:
        browsers = ", ".join(name for name, _ in install.installed()) or "none (run: rewind install)"
    except SystemExit:
        browsers = "not supported on this system"
    print(f"Browsers:     {browsers}")
    if cfg.get("fetch_transcripts", True):
        if held:
            print(f"Captions:     YouTube is refusing this address; trying again in {max(1, round(held / 60))} min (now: rewind fetch --retry)")
        else:
            print(f"Captions:     {'yt-dlp ready' if fetch.have_ytdlp() else 'yt-dlp is MISSING (pip install yt-dlp)'}")
    else:
        print("Captions:     not fetched on this machine (fetch_transcripts is off)")
    print(f"No captions:  transcribe = {cfg.get('transcribe') or 'off'}")
    from . import embed

    if not embed.wanted(cfg):
        meaning = "off (semantic is off)"
    elif not embed.available():
        meaning = 'by words only (the "semantic" extra adds search by meaning; see the README)'
    else:
        meaning = f"by words and meaning ({stats['with_vectors']} of {stats['with_transcript']} transcripts embedded)"
        from . import holder

        if holder.running():
            meaning += "; the model is in memory now, shared by every session"
    print(f"Search:       {meaning}")
    from . import summarize

    if summarize.wanted(cfg) or stats["with_summary"]:
        if not summarize.wanted(cfg):
            how = "none written here (summarize is off)"
        elif not summarize.available():
            how = 'summarize is on, but the package is missing (install the "summaries" extra; see the README)'
        else:
            how = f"written by {cfg.get('summary_model')}"
        print(f"Summaries:    {stats['with_summary']} of {stats['with_transcript']} transcripts; {how}")
    if cfg.get("forward_command"):
        print(f"Forwarding:   {' '.join(cfg['forward_command'])} ({stats['outbox']} waiting)")
    return 0


def _line(video: dict) -> str:
    if video.get("saved_at") and not video.get("last_watched_at"):
        # Saved to Watch Later and not watched: the day it was first seen on the list, and how
        # far YouTube shows it played, if at all.
        day = video.get("saved_day") or video["saved_at"]
        amount = "~" + text.fmt_time(video["saved_position"]) if video.get("saved_position") else "saved"
    else:
        day = video.get("last_watched_day") or video.get("last_watched_at") or ""
        # "~" marks a time that is how far the video got on another device, not seconds played.
        amount = ("~" if video.get("history_seconds") is not None and not video.get("watched_ranges") else "") + text.fmt_time(video["watched_seconds"])
        if video.get("shared_at") and not video["watched_seconds"]:
            amount = "sent"  # an Instagram reel sent to oneself: seen, for how long is not known
    if video.get("duration"):
        amount += f"/{text.fmt_time(video['duration'])}"
    mark = {"ok": "T", "pending": "…", "none": "-", "error": "!"}.get(video["transcript_status"], "?")
    title = video["title"] or "(title not known yet)"
    channel = f"  [{video['channel']}]" if video.get("channel") else ""
    return f"{str(day)[:10]}  {video['id']}  {mark}  {amount:>15}  {title}{channel}"


def cmd_list(args) -> int:
    store = _store()
    for video in store.list(limit=args.limit, after=args.after, before=args.before, channel=args.channel, saved=args.saved):
        print(_line(video))
    store.close()
    return 0


def cmd_search(args) -> int:
    from . import mcp

    store = _store()
    print(mcp.format_search(store, {"query": " ".join(args.query), "limit": args.limit, "after": args.after, "before": args.before, "channel": args.channel}))
    store.close()
    return 0


def cmd_show(args) -> int:
    from . import mcp
    from .store import StoreError

    store = _store()
    try:
        first = mcp.format_transcript(store, {"video_id": args.video, "part": 1})
        print(first)
        part = 2
        while f"part={part})" in first.rsplit("\n", 1)[-1]:
            first = mcp.format_transcript(store, {"video_id": args.video, "part": part})
            print("\n" + first)
            part += 1
    except StoreError as exc:
        print(f"rewind: {exc}", file=sys.stderr)
        return 1
    finally:
        store.close()
    return 0


def cmd_forget(args) -> int:
    from . import mcp, worker

    cfg = paths.load_config()
    store = _store()
    video_id = mcp.parse_video_id(args.video)
    video = store.video(video_id)
    if not video:
        print(f"rewind: no video {video_id!r} in the library", file=sys.stderr)
        return 1
    store.apply({"type": "forget", "video_id": video_id}, queue=bool(cfg.get("forward_command")))
    worker.forward(store, cfg, verbose=True)
    store.close()
    print(f"forgot {video_id}: {video['title']}")
    return 0


def cmd_fetch(args) -> int:
    from . import worker

    from . import mcp

    store = _store()
    ids = [mcp.parse_video_id(video) for video in args.video]
    if args.retry:
        store.resume_fetching()
        # The ones that failed for good or had none, and the ones waiting for their next try.
        count = sum(store.requeue(video_id) + store.bring_forward(video_id) for video_id in ids) if ids else store.requeue() + store.bring_forward()
        print(f"{count} video{'s' if count != 1 else ''} queued again")
    if args.again:
        # Without ids: every transcript that is YouTube's automatic captions, the kind a better
        # choice of caption track can change.
        chosen = ids or store.stored_captions("auto")
        print(f"fetching {len(chosen)} stored transcript{'s' if len(chosen) != 1 else ''} again", file=sys.stderr)
        counts = worker.fetch_again(store, paths.load_config(), chosen, verbose=True)
        left = f", {counts['not_tried']} not tried" if counts["not_tried"] else ""
        print(f"{counts['replaced']} replaced ({counts['language_changed']} in another language or kind), {counts['kept']} kept as they were{left}")
    store.close()
    return worker.run(verbose=True)


def cmd_config(args) -> int:
    if not args.key:
        print(json.dumps(paths.load_config(), indent=2))
        print(f"\n# {paths.config_path()}", file=sys.stderr)
        return 0
    if args.key not in paths.DEFAULTS and args.key != "chrome_extension_ids":
        print(f"rewind: unknown setting {args.key!r}. Settings: {', '.join(sorted(paths.DEFAULTS))}", file=sys.stderr)
        return 1
    if args.value is None:
        print(json.dumps(paths.load_config().get(args.key)))
        return 0
    try:
        value = json.loads(args.value)
    except ValueError:
        value = args.value
    paths.save_config({args.key: value})
    print(f"{args.key} = {json.dumps(value)}")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="rewind", description="The YouTube videos you watch, with transcripts, as context for AI agents.")
    parser.add_argument("--version", action="version", version=f"rewind {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    p = sub.add_parser("install", help="connect the browser extension to this program")
    p.add_argument("--browser", action="append", help="firefox, chrome, chromium, brave, edge, vivaldi or arc (default: every browser found)")
    p.add_argument("--all", action="store_true", help="every supported browser, installed or not")
    p.add_argument("--chrome-id", action="append", help="allow another Chrome extension id (an unpacked copy in a different folder has its own)")
    p.set_defaults(func=cmd_install)

    p = sub.add_parser("connect", help="tell the AI apps on this computer about Rewind")
    p.add_argument("--remove", action="store_true", help="take Rewind out of them again")
    p.set_defaults(func=cmd_connect)

    p = sub.add_parser("uninstall", help="disconnect the browsers (the library is kept)")
    p.set_defaults(func=cmd_uninstall)

    p = sub.add_parser("status", help="what is stored and whether everything is connected")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("list", help="watched videos, newest first")
    p.add_argument("-n", "--limit", type=int, default=30)
    p.add_argument("--after")
    p.add_argument("--before")
    p.add_argument("--channel")
    p.add_argument("--saved", action="store_true", help="the videos saved to Watch Later and not watched, instead")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("search", help="search titles, channels and transcripts")
    p.add_argument("query", nargs="+")
    p.add_argument("-n", "--limit", type=int, default=8)
    p.add_argument("--after")
    p.add_argument("--before")
    p.add_argument("--channel")
    p.set_defaults(func=cmd_search)

    p = sub.add_parser("show", help="print a video's whole transcript")
    p.add_argument("video", help="video id, or a YouTube or Instagram link")
    p.set_defaults(func=cmd_show)

    p = sub.add_parser("forget", help="remove a video from the library")
    p.add_argument("video", help="video id, or a YouTube or Instagram link")
    p.set_defaults(func=cmd_forget)

    p = sub.add_parser("fetch", help="fetch transcripts that are waiting, now")
    p.add_argument("--retry", action="store_true", help="also try again, now, the ones that failed, had none or are waiting for their next try")
    p.add_argument("--again", action="store_true", help="fetch stored transcripts once more: the videos named, or all automatic captions")
    p.add_argument("video", nargs="*", help="with --retry or --again: only these videos (ids or links)")
    p.set_defaults(func=cmd_fetch)

    p = sub.add_parser("config", help="show or change settings")
    p.add_argument("key", nargs="?")
    p.add_argument("value", nargs="?")
    p.set_defaults(func=cmd_config)

    p = sub.add_parser("mcp", help="run the MCP server for AI agents (stdio)")
    p.set_defaults(func=cmd_mcp)

    p = sub.add_parser("ingest", help="apply records sent by another machine's forward_command (stdin)")
    p.set_defaults(func=cmd_ingest)

    p = sub.add_parser("host")  # no help text: started by the browser, kept out of the list
    p.add_argument("rest", nargs="*", help=argparse.SUPPRESS)
    p.set_defaults(func=cmd_host)

    p = sub.add_parser("hold")  # the search model's holder, started by a search
    p.set_defaults(func=cmd_hold)

    p = sub.add_parser("work")
    p.add_argument("-v", "--verbose", action="store_true")
    p.set_defaults(func=cmd_work)

    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 0
    return args.func(args) or 0


if __name__ == "__main__":
    sys.exit(main())
