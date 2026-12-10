"""Print the test library as JSON."""
import json

from rewind_context.store import Store

store = Store()
videos = store.list(limit=100)
sessions = [dict(row) for row in store.db.execute("SELECT * FROM sessions ORDER BY started_at")]
for session in sessions:
    session["ranges"] = json.loads(session["ranges"])
print(json.dumps({"videos": videos, "saved": store.list(limit=100, saved=True), "sessions": sessions}))
