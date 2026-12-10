"""Where the right video lands for each question of make_questions.py: by words alone, by
meaning alone, and as a search puts them together.

    python scripts/search_bench/score.py questions.json"""
import json, sys
from pathlib import Path
import numpy as np
from rewind_context import embed, store as store_module
from rewind_context.store import Store

questions = json.loads(Path(sys.argv[1]).read_text())
store = Store()
embedder = embed.Embedder(threads=6)
have = {row[0] for row in store.db.execute("SELECT video_id FROM embeddings WHERE key = ?", (embed.KEY,))}
kinds = {"S": "specific", "B": "broad"}
rows = {mode: {kind: [] for kind in kinds} for mode in ("words", "meaning", "both")}
closeness = {kind: [] for kind in kinds}
for video_id, pair in questions.items():
    if video_id not in have:
        continue
    for kind, question in pair.items():
        vector = embedder.query(question)
        ranked = {
            "words": list(store._by_words(question, [], [])),
            "meaning": list(store._by_meaning(vector, [], [])[0]),
            "both": [video["id"] for video in store.search(question, limit=50, vector=vector, snippets=0)],
        }
        for mode, ids in ranked.items():
            rows[mode][kind].append(ids.index(video_id) + 1 if video_id in ids else 999)
        own = store.db.execute("SELECT dim, vectors FROM embeddings WHERE video_id = ?", (video_id,)).fetchone()
        closeness[kind].append(float((embed.unpack(own["vectors"], own["dim"]).astype(np.float32) @ vector).max()))
print(f"{len(have)} videos with vectors, {sum(len(v) for v in rows['both'].values())} questions")
for kind, name in kinds.items():
    for mode in rows:
        places = rows[mode][kind]
        n = len(places)
        print(f"{name:9} {mode:8} first {sum(p == 1 for p in places) / n:5.0%}  top 3 {sum(p <= 3 for p in places) / n:5.0%}  top 8 {sum(p <= 8 for p in places) / n:5.0%}  not found {sum(p == 999 for p in places):3d}")
    c = np.array(closeness[kind])
    print(f"{name:9} closeness of the right video's best passage: lowest {c.min():.2f}, 5th percentile {np.percentile(c, 5):.2f}, median {np.median(c):.2f}")
