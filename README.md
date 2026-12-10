# Rewind

The YouTube videos you watch, with their transcripts, kept on your own computer so your AI
agents can use them.

Ask an agent "what did that video say about sleep and caffeine?" and it finds the video you
watched and reads its whole transcript before answering.

## How it works

1. A browser extension (Firefox and Chrome) notices which YouTube videos you actually play.
   A video counts once 30 seconds of it have played (or nearly all of a shorter one).
   Adverts, hover previews and seeking past a part do not count. Shorts are off by default.
2. The extension hands each watched video to a small program on your computer, which keeps
   a library in one SQLite file.
3. That program fetches the video's captions with [yt-dlp](https://github.com/yt-dlp/yt-dlp):
   the ones in the language the video was made in, not those of a dubbed audio track or a
   machine translation. For a video with no captions it can transcribe the audio, with a
   speech model on your computer or with an API key.
4. An MCP server gives agents three read-only tools: search the library, list it, and read a
   video's transcript from start to end.

Two things can be added to that, both optional: search by meaning as well as by words, with a
small model that runs on your computer ([Search](#search)), and a short entry per video
written by Claude ([Summaries](#summaries)).

### Videos watched on a phone, a TV or another computer

Those never pass through your browser, but YouTube's own history page lists them when you are
signed in to the same account. Once an hour, while the browser is open, the extension reads
that page (the browser's own sign-in is used; nothing is sent anywhere else) and adds what it
finds. The page says which day a video was watched and where its progress bar is, so the same
rule applies: a video counts when it got 30 seconds in, or to its end.

What that leaves out: the page shows how far a video got, not which seconds played, so a video
opened from a link into its middle counts. Shorts are skipped. The days are read from an
English YouTube; in another language a video gets the day it was first seen in the list.
Only the first page of the history is read, about the last month. It needs YouTube's watch
history to be switched on. "Other devices" in the extension's popup turns this off.

Nothing leaves your computer unless you turn on the API transcription or the forwarding
described below. There is no account and no server.

## Install

You need Python 3.9 or newer.

```sh
git clone https://github.com/jackn11/rewind
cd rewind
pipx install .           # or: uv tool install .
rewind install           # connects the browsers found on this computer
```

Then add the extension. `python3 scripts/build_extension.py` builds both into `extension/dist/`.

- **Firefox**: download the `.xpi` from the [latest release](https://github.com/jackn11/rewind/releases/latest)
  (it is signed by Mozilla), open `about:addons`, click the gear and choose Install Add-on From
  File. To run your own build instead, open `about:debugging`, choose This Firefox > Load
  Temporary Add-on and pick `extension/dist/firefox/manifest.json` (it lasts until Firefox
  closes). Keeping your own build needs Mozilla's signature under an id of your own, since an
  id belongs to the account that first signed it: change it in `scripts/build_extension.py` and
  `src/rewind_context/install.py`, then `npx web-ext sign --channel unlisted --source-dir
  extension/dist/firefox` with your addons.mozilla.org API key.
- **Chrome** (also Brave, Edge, Vivaldi, Arc): open `chrome://extensions`, turn on Developer
  mode, choose "Load unpacked" and pick `extension/dist/chrome`.

Click the extension's button to see what has been recorded, to turn recording off, to change
the 30 seconds, or to forget a video. A forgotten video stays out of the library even though
YouTube's history goes on listing it; playing it again brings it back.

`rewind status` shows what is stored and which browsers are connected.

## Give it to your agents

```sh
claude mcp add -s user rewind -- rewind mcp      # Claude Code
codex mcp add rewind -- rewind mcp               # Codex
```

Any MCP client works: the server is `rewind mcp` over stdio.

| Tool | What it does |
| --- | --- |
| `search_watched_videos` | Finds watched videos by what was said in them (by words and by meaning), their title or channel. Returns the videos, not passages. |
| `list_watched_videos` | Watched videos, newest first, with optional dates and channel. |
| `read_video_transcript` | The whole transcript with timestamps, and which parts you watched. Long ones come in numbered parts. |

Search ranks whole videos, and the tools tell the agent to read the full transcript of a
relevant video rather than answer from an excerpt.

## Search

A search reads the library two ways and puts them together:

- **By words**: the query's words against each video's title, channel, description, summary
  and whole transcript (SQLite's FTS5).
- **By meaning**: the query against every passage of every transcript, and against each
  video's summary, as vectors. A question worded differently from the video still finds it.

A video's place comes from the passage (or summary) nearest the question, plus a share for how
well its words match. Of two that match alike, the one you watched more of comes first. A video
that only happens to say one of the question's words, with nothing in it near the question, is
left out, so asking about something you never watched returns little or nothing rather than
eight videos. Words in "quotes" are always looked for as they stand. The result is always whole
videos, each with its best moments.

Search by meaning needs the optional packages:

```sh
pipx install --force '.[semantic]'      # or: uv tool install --force '.[semantic]'
```

The model is Snowflake's [arctic-embed-m v1.5](https://huggingface.co/Snowflake/snowflake-arctic-embed-m-v1.5)
(Apache 2.0, 436 MB, fetched once from Hugging Face and checked against its hash), run with
ONNX Runtime on the processor. Nothing is sent anywhere. Transcripts are cut into passages of
120 words with 30 repeated, each with the video's title and channel in front, and stored as 256
numbers in 16 bits: about 50 KB for an hour of video. The model is English: videos in other
languages are still found by their words.

With `forward_command` the vectors travel with the records, so the receiving machine only has
to turn a question into a vector (set `embed_passages` to `false` there).

An agent's session keeps its Rewind server running for hours, and many sessions run at once,
so no session keeps the model in memory (600 MB). A search asks one small process that holds
the single loaded copy for every session on the machine: the first search starts it (about
2 seconds, nearly all of it the loading), searches that follow or come from other sessions
meanwhile use the same copy (about 0.2 seconds), and it leaves a minute after the last one.
`semantic_keep_seconds` sets that minute; `0` has each search load the model for itself.

### How well it finds things

Measured on one library of about 120 videos, with questions that Claude wrote from the
transcripts, two per video: one about a specific thing said in it, one a broad request by
subject. The share of questions whose video came first, in the first
three, and in the first eight (what a search returns), with summaries on:

| | Specific question | Broad request |
|---|---|---|
| By words alone | 84% / 94% / 98% | 83% / 95% / 99% |
| By meaning alone | 79% / 89% / 95% | 83% / 95% / 99% |
| Both, as a search does it | 83% / 95% / 100% | 91% / 98% / 100% |

Before the summaries were written, words alone put the right video first for 74% and 77%,
and both together for 77% and 85%.

The numbers in `store.py` (how near a passage must be, what a word match adds, how little the
share watched counts) were set on these questions, so on another library expect a little less.
`scripts/search_bench` holds the two scripts: `make_questions.py` writes the questions from your
own library (it sends each transcript to Anthropic once), `score.py` prints this table for the
library as it stands.

## Summaries

```sh
pipx install --force '.[semantic,summaries]'
rewind config summarize api
```

With this on, Claude writes a short entry for each video from its whole transcript: a
paragraph on what is in it and a line of topics. Agents see the entry in search results, so
they can tell what a two-hour video is about before reading it; its words are searched, and
with search by meaning on it gets a vector of its own, the one thing a question can be near
that is about the whole video. In the library measured above a video took about 12,000 tokens
of input on average.
It uses Anthropic's SDK, which finds your credentials itself (`ANTHROPIC_API_KEY`, or
`ant auth login`); `summary_api_key_file` names a file that holds a key instead. **This sends
each video's title and transcript to Anthropic.** It is off by default.

## From the command line

```sh
rewind list
rewind search sleep caffeine
rewind show VIDEO_ID        # the whole transcript
rewind forget VIDEO_ID
rewind fetch --retry        # try again for videos that have no transcript yet
rewind fetch --again        # fetch stored automatic captions once more (or: --again VIDEO...)
```

## Videos without captions

```sh
rewind config transcribe local    # a Whisper model on this computer
rewind config transcribe api      # an OpenAI-compatible API; the audio is uploaded
rewind config transcribe off      # the default
```

- `local` needs `pipx install --force '.[mlx]'` on Apple silicon or `'.[whisper]'` elsewhere.
  The extras add up: name every one you use, as in `'.[semantic,summaries,mlx]'`.
- `api` reads the key from the file named by `transcribe_api_key_file`, or from the
  `OPENAI_API_KEY` environment variable. `transcribe_api_url` and `transcribe_model` point it
  at another service.
- Videos longer than `transcribe_max_minutes` (240) are skipped.

How close the local model gets, measured on an M5 Max against the captions people wrote for three
English talks of 15 to 20 minutes (share of words that differ; the model runs once per video, and
a second run moves a figure by about a point):

| | lecture with one speaker | speech to a crowd | talk with audience laughter |
| --- | --- | --- | --- |
| YouTube's automatic captions | 1.7% | 3.4% | 11.9% |
| `whisper-large-v3-turbo` (the default) | 1.6% | 3.0% | 7.2% |
| `whisper-large-v3-mlx` (3 to 4 times slower) | 2.2% | 2.4% | 7.7% |

- The default took 7 to 12 seconds per video, about 100 times faster than playing it.
- On the third talk most of the difference is filler ("you know", "and") that the written
  captions leave out; about 1.6% of the words are different words.
- Whisper is given no earlier text as context. With it, the same videos sometimes came back
  with one phrase repeated 20 to 46 times.
- Not measured: noisy recordings, music, strong accents, languages other than English.

## Agents on another machine

If your agents run on a different computer from your browser, set a command that receives
each record as a line of JSON, and run `rewind ingest` at the other end:

```sh
rewind config forward_command '["ssh", "my-server", "rewind", "ingest"]'
```

On the receiving machine turn fetching off (`rewind config fetch_transcripts false`): the
transcripts arrive with the records, and so do the vectors and summaries made on the first
machine. Summaries can also be written on the receiving machine (`summarize` there). Records
wait in a queue while the other machine is unreachable.

## Settings

`rewind config` prints them all; `rewind config NAME VALUE` changes one.

| Setting | Default | Meaning |
| --- | --- | --- |
| `fetch_transcripts` | `true` | Fetch captions on this machine. |
| `stay_minutes` | `15` | How long a run waits for something that failed and may be tried again soon. |
| `fetch_pause_seconds` | `3` | Gap between two videos' fetches, so a long list does not look like a scraper. |
| `languages` | `["en"]` | Caption languages to prefer when the video's own language has none. |
| `cookies_from_browser` | none | Passed to yt-dlp (for example `"firefox"`) for videos that need your sign-in. |
| `transcribe` | `"off"` | `"local"` or `"api"` for videos without captions. |
| `semantic` | `"auto"` | Search by meaning when the optional packages are installed; `"off"` for words only. |
| `embed_passages` | `true` | Make the vectors on this machine. Off where they arrive from another one. |
| `semantic_keep_seconds` | `60` | How long the loaded model, shared by every session, stays after the last search. |
| `summarize` | `"off"` | `"api"` has Claude write a short entry per video. |
| `summary_model` | `"claude-opus-5-5"` | The model that writes them. |
| `summary_api_key_file` | none | A file that holds the API key, when the SDK should not look for one itself. |
| `forward_command` | none | Where to send a copy of every record. |

The library lives in `~/Library/Application Support/rewind` on macOS and
`~/.local/share/rewind` on Linux (`REWIND_HOME` overrides it). Windows is not supported yet.

## Tests

```sh
python3 -m unittest discover -s tests -p 'test_*.py'
node --test extension/tests/ranges.test.mjs extension/tests/history.test.mjs
FIREFOX=/path/to/firefox node tests/e2e/e2e.mjs firefox      # real browser, local stand-in page
CHROMIUM=/path/to/chrome node tests/e2e/e2e.mjs chromium
```

The tests never contact YouTube or any API and never touch your own library or browser
profile. Those of search by meaning need `numpy` and are skipped without it; none loads the model.

## License

MIT
