"""Two questions per video in your library, written by Claude from the transcript, for measuring
the search: one about a specific thing said in it, one broad request by subject.

    python scripts/search_bench/make_questions.py questions.json

This sends every transcript to Anthropic once (about 12,000 tokens a video). The file it writes
holds questions about what you watched: keep it out of the repository."""
import json, sys, os, concurrent.futures as cf
from pathlib import Path
from rewind_context.store import Store
from rewind_context import paths, summarize

out = Path(sys.argv[1])
done = json.loads(out.read_text()) if out.exists() else {}
api = summarize.client(paths.load_config())
SYSTEM = """You help test a search over a person's library of YouTube videos they watched. Given one video's transcript, write two things the person might type to an AI assistant some months later, when this video holds the answer and they no longer remember its title or channel:

S: a question about one specific thing that is said or explained in the video (not in its first two minutes).
B: a broad request by subject, the way someone half-remembers a video ("what was that talk about ...", "have I watched anything on ...").

Write them the way people type: short, their own words, not the transcript's phrasing, and never the video's title, the channel's name or the speaker's name. English only. Give exactly two lines, starting "S: " and "B: "."""

def one(video_id):
    store = Store()
    video, segments = store.video(video_id), store.segments(video_id)
    store.close()
    message = api.messages.create(model="claude-opus-5-5", max_tokens=4000, output_config={"effort": "low"}, system=SYSTEM,
                                  messages=[{"role": "user", "content": summarize.request_text(video, segments)}])
    lines = "".join(b.text for b in message.content if b.type == "text").splitlines()
    got = {line[0]: line[2:].strip() for line in lines if line[:2] in ("S:", "B:")}
    return video_id, got, message.usage.input_tokens, message.usage.output_tokens

store = Store(); ids = [v["id"] for v in store.list(limit=1000) if v["transcript_status"] == "ok" and v["id"] not in done]; store.close()
tokens = [0, 0]; failed = 0
with cf.ThreadPoolExecutor(6) as pool:
    for future in cf.as_completed([pool.submit(one, i) for i in ids]):
        try:
            video_id, got, tin, tout = future.result()
        except Exception as exc:
            failed += 1; print("failed:", type(exc).__name__, str(exc)[:120]); continue
        tokens[0] += tin; tokens[1] += tout
        if len(got) == 2:
            done[video_id] = got
        out.write_text(json.dumps(done))
print(f"{len(done)} videos with questions, {failed} failed, tokens in {tokens[0]} out {tokens[1]}")
