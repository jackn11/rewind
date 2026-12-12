<p align="center"><img src="icon.png" width="112" alt="Rewind"></p>

# Rewind

All the YouTube videos you watch are now context for your AI agent.

Ask an agent "what did that video say about sleep and caffeine?" and it finds the video you
watched and reads its whole transcript before answering.

## Install

For macOS and Linux, with Firefox or Chrome.

1. Open Terminal, paste this line and press Enter:

   ```sh
   curl -LsSf https://raw.githubusercontent.com/jackn11/rewind/main/install.sh | sh
   ```

2. Add the extension to your browser.
   - **Firefox:** click [Add to Firefox](https://github.com/jackn11/rewind/releases/latest/download/rewind-firefox.xpi) and confirm.
   - **Chrome:** download [rewind-chrome.zip](https://github.com/jackn11/rewind/releases/latest/download/rewind-chrome.zip)
     and unzip it. Open `chrome://extensions`, turn on Developer mode, click Load unpacked and
     choose the unzipped folder.

3. Restart your AI app.

Step 1 connects Claude Code, Codex and the Claude desktop app if they are on your computer.
Now watch a video, then ask your AI about it.

## How it works

1. The browser extension notices each YouTube video you play for 30 seconds or more.
2. A small program on your computer saves the video with its transcript.
3. Your AI searches those transcripts and reads the whole one it needs.

Videos you watch on a phone or a TV are added from your YouTube history, and the videos on your
Watch Later list are added as saved, not watched. Instagram reels you send to yourself in an
Instagram message are added too. Your library stays on your computer: there is no account and
no server.

## For technical users

### Install by hand

```sh
git clone https://github.com/jackn11/rewind && cd rewind
uv tool install .        # or: pipx install .   (Python 3.9 or newer)
rewind install           # connects the browsers found on this computer
rewind connect           # connects Claude Code, Codex and the Claude desktop app
```

- Any MCP client works: the server is `rewind mcp` over stdio.
- `rewind status` shows what is stored and what is connected.
- To remove it: `rewind connect --remove`, `rewind uninstall`, `uv tool uninstall rewind-context`.
  The library stays until you delete its folder.
- `python3 scripts/build_extension.py` builds both extensions into `extension/dist/`.
- Firefox keeps only add-ons Mozilla has signed, and an add-on's id belongs to the account that
  first signed it. So use the signed file above, load your own build for one session in
  `about:debugging`, or sign it under an id of your own: change the id in
  `scripts/build_extension.py` and `src/rewind_context/install.py`, then run
  `npx web-ext sign --channel unlisted --source-dir extension/dist/firefox`.

### What counts as watched

- 30 seconds played, or nearly all of a shorter video. Adverts, hover previews and parts you
  skip do not count. Shorts are off by default.
- The extension's button shows what was recorded. There you can turn recording off, change the
  30 seconds or forget a video.
- Videos from other devices come from YouTube's history page, which the extension reads once
  an hour with the browser's own sign-in. That page shows how far a video got, not which
  seconds played, and only about the last month is read. "Other devices" in the popup turns
  it off.
- Videos on your Watch Later list come from that list's own pages, read the same way: its
  first hundred every hour, the rest once a day. They are kept with their transcripts as
  saved, not watched, and your AI is told which is which. Playing one makes it a watched
  video. A video you forget is not added again from the list. "Watch Later" in the popup
  turns it off.
- Instagram reels come from your chat with yourself on Instagram (message yourself a reel
  from the app's Share button). The extension reads that one chat once an hour with the
  browser's own Instagram sign-in, all the way back the first time, and nothing else in your
  messages. A reel is kept as seen on the day you sent it; how much of it you watched is not
  known. Reels have no captions, so their transcripts come from the audio and need
  [`transcribe`](#transcripts) set (without it they are kept with no transcript, and
  `rewind fetch --retry` fetches them once it is set). "Instagram" in the popup turns it off;
  after an update from an earlier version, tick it once so Firefox can ask you for the access.

### What agents get

| Tool | What it does |
| --- | --- |
| `search_watched_videos` | Finds watched and saved videos by what was said in them, their title or channel. Returns whole videos, not passages. |
| `list_watched_videos` | Watched videos, newest first, with optional dates and channel. With `saved`, the Watch Later ones instead. |
| `read_video_transcript` | The whole transcript with timestamps, and which parts you watched. Takes a video id or a YouTube or Instagram link. |

The tools tell the agent to read the full transcript of a relevant video rather than answer
from an excerpt.

### Transcripts

Captions come from YouTube through [yt-dlp](https://github.com/yt-dlp/yt-dlp), in the language
the video was made in. A video without captions, and every Instagram reel, can be transcribed
from its audio:

```sh
rewind config transcribe local    # a Whisper model on this computer
rewind config transcribe api      # an OpenAI-compatible API; the audio is uploaded
```

`local` needs the `mlx` extra on Apple silicon or the `whisper` extra elsewhere
([extras](#extras)). `api` reads its key from the file named by `transcribe_api_key_file`, or
from `OPENAI_API_KEY`.

<details>
<summary>How accurate the local model is</summary>

Measured on an M5 Max against the captions people wrote for three English talks of 15 to 20
minutes: the share of words that differ.

| | lecture with one speaker | speech to a crowd | talk with audience laughter |
| --- | --- | --- | --- |
| YouTube's automatic captions | 1.7% | 3.4% | 11.9% |
| `whisper-large-v3-turbo` (the default) | 1.6% | 3.0% | 7.2% |
| `whisper-large-v3-mlx` (3 to 4 times slower) | 2.2% | 2.4% | 7.7% |

- The default took 7 to 12 seconds per video.
- On the third talk most of the difference is filler ("you know", "and") that the written
  captions leave out; about 1.6% of the words are different words.
- A second run moves a figure by about a point.
- Not measured: noisy recordings, music, strong accents, languages other than English.

</details>

### Search

A search matches the question's words against each video's title, channel, description and
whole transcript. With the `semantic` extra it also matches by meaning, so a question worded
differently from the video still finds it. The result is always whole videos, each with its
best moments.

- The model is Snowflake's [arctic-embed-m v1.5](https://huggingface.co/Snowflake/snowflake-arctic-embed-m-v1.5)
  (Apache 2.0, 436 MB, fetched once from Hugging Face). It runs on your processor, and nothing
  is sent anywhere.
- An hour of video takes about 50 KB of vectors.
- The model is English. Videos in other languages are still found by their words.
- Every agent session on the machine shares one loaded copy of the model (600 MB), which
  leaves memory a minute after the last search.

<details>
<summary>How well it finds things</summary>

Measured on one library of about 120 videos, with questions that Claude wrote from the
transcripts, two per video: one about a specific thing said in it, one a broad request by
subject. The share of questions whose video came first, in the first three, and in the first
eight (what a search returns), with summaries on:

| | Specific question | Broad request |
| --- | --- | --- |
| By words alone | 84% / 94% / 98% | 83% / 95% / 99% |
| By meaning alone | 79% / 89% / 95% | 83% / 95% / 99% |
| Both, as a search does it | 83% / 95% / 100% | 91% / 98% / 100% |

The numbers in `store.py` were set on these questions, so on another library expect a little
less. `scripts/search_bench` holds the two scripts: `make_questions.py` writes questions from
your own library (it sends each transcript to Anthropic once), and `score.py` prints this table.

</details>

### Summaries

```sh
rewind config summarize api
```

With the `summaries` extra and this setting, Claude writes a short entry for each video: a
paragraph on what is in it and a line of topics. Agents see it in search results, and it is
searched too. It uses Anthropic's SDK, which finds your credentials itself
(`ANTHROPIC_API_KEY`, or `ant auth login`). **This sends each video's title and transcript to
Anthropic.** It is off by default.

### Extras

The optional parts are `semantic`, `summaries`, `mlx` and `whisper`. Name every one you use:

```sh
curl -LsSf https://raw.githubusercontent.com/jackn11/rewind/main/install.sh | REWIND_EXTRAS=semantic,summaries sh
uv tool install --force '.[semantic,summaries]'      # the same, from a clone
```

### Agents on another machine

If your agents run on a different computer from your browser, set a command that receives
each record as a line of JSON, and run `rewind ingest` at the other end:

```sh
rewind config forward_command '["ssh", "my-server", "rewind", "ingest"]'
```

On the receiving machine turn fetching off (`rewind config fetch_transcripts false`): the
transcripts, vectors and summaries arrive with the records. Records wait in a queue while the
other machine is unreachable.

### Commands

```sh
rewind list
rewind list --saved         # on Watch Later and not watched yet
rewind search sleep caffeine
rewind show VIDEO_ID        # the whole transcript
rewind forget VIDEO_ID
rewind fetch --retry        # try again for videos that have no transcript yet
rewind fetch --again        # fetch stored automatic captions once more
rewind config               # every setting; `rewind config NAME VALUE` changes one
```

<details>
<summary>Settings</summary>

| Setting | Default | Meaning |
| --- | --- | --- |
| `fetch_transcripts` | `true` | Fetch captions on this machine. |
| `stay_minutes` | `15` | How long a run waits for something that failed and may be tried again soon. |
| `fetch_pause_seconds` | `3` | Gap between two videos' fetches. |
| `fetches_per_hour` | `240` | A long list is spread out to this many videos an hour. YouTube refuses a signed-out program for up to an hour at about 300. |
| `languages` | `["en"]` | Caption languages to prefer when the video's own language has none. |
| `cookies_from_browser` | none | Passed to yt-dlp (for example `"firefox"`) for videos that need your sign-in. |
| `transcribe` | `"off"` | `"local"` or `"api"` for videos without captions. |
| `transcribe_max_minutes` | `240` | Longer videos are not transcribed. |
| `semantic` | `"auto"` | Search by meaning when the extra is installed; `"off"` for words only. |
| `embed_passages` | `true` | Make the vectors on this machine. Off where they arrive from another one. |
| `semantic_keep_seconds` | `60` | How long the loaded model stays after the last search. |
| `summarize` | `"off"` | `"api"` has Claude write a short entry per video. |
| `summary_model` | `"claude-opus-5-5"` | The model that writes them. |
| `summary_api_key_file` | none | A file that holds the API key, when the SDK should not look for one itself. |
| `forward_command` | none | Where to send a copy of every record. |

</details>

The library is one SQLite file, in `~/Library/Application Support/rewind` on macOS and
`~/.local/share/rewind` on Linux (`REWIND_HOME` overrides it). Windows is not supported yet.

### Tests

```sh
python3 -m unittest discover -s tests -p 'test_*.py'
node --test extension/tests/*.test.mjs
FIREFOX=/path/to/firefox node tests/e2e/e2e.mjs firefox      # real browser, local stand-in page
CHROMIUM=/path/to/chrome node tests/e2e/e2e.mjs chromium
```

The tests never contact YouTube or any API and never touch your own library or browser
profile.

## License

MIT
