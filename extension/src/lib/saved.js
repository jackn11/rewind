// Reads the signed-in account's Watch Later list: videos saved to watch, which nothing else sees
// because they have not been played. Shared by the background script and the tests.
(function (root) {
  'use strict';

  const History = typeof module !== 'undefined' && module.exports ? require('./history.js') : root.WatchedHistory;
  const VIDEO_ID = /^[\w-]{11}$/;

  // One row of the list, as the list's own page and a watch page's panel hold it.
  function rowEntry(row) {
    const id = row.videoId;
    if (typeof id !== 'string' || !VIDEO_ID.test(id) || row.isPlayable === false || row.unplayableText) return null;
    const entry = {
      id,
      title: History.textOf(row.title),
      channel: History.textOf(row.shortBylineText) || History.textOf(row.longBylineText),
      duration: null,
      position: null,
      finished: false,
    };
    const seconds = Number(row.lengthSeconds);
    entry.duration = Number.isFinite(seconds) && seconds > 0 ? seconds : History.clockSeconds(History.textOf(row.lengthText));
    // Where the video would resume: YouTube keeps one position per video, whichever device played it.
    const watch = row.navigationEndpoint && row.navigationEndpoint.watchEndpoint;
    if (watch && watch.videoId === id && Number.isFinite(watch.startTimeSeconds)) entry.position = watch.startTimeSeconds;
    let percent = null;
    for (const overlay of row.thumbnailOverlays || []) {
      const bar = overlay && overlay.thumbnailOverlayResumePlaybackRenderer;
      if (bar && Number.isFinite(bar.percentDurationWatched)) percent = bar.percentDurationWatched;
    }
    return History.withBar(entry, percent);
  }

  // Every video under `node`, once each, in the order listed. YouTube has two layouts for a list's
  // page; both are read. Returns whether the list goes on past what is here.
  function collect(node, entries) {
    const seen = new Set(entries.map((entry) => entry.id));
    let more = false;
    History.walk(node, (item) => {
      const row = item.playlistVideoRenderer || item.playlistPanelVideoRenderer;
      if (!row && !item.lockupViewModel) {
        if (!item.continuationItemRenderer && !item.continuationItemViewModel) return false;
        more = true;
        return true;
      }
      const entry = row ? rowEntry(row) : History.entryOf(item.lockupViewModel);
      if (entry && !seen.has(entry.id)) {
        seen.add(entry.id);
        entries.push(entry);
      }
      return true;
    });
    return more;
  }

  // The list's own page: its first entries (YouTube sends a hundred) and whether there are more.
  function parse(html) {
    const text = String(html || '');
    const data = History.initialData(text);
    const page = { signedIn: /"LOGGED_IN":\s*true/.test(text), readable: Boolean(data), entries: [], more: false };
    if (data) page.more = collect(data.contents, page.entries);
    return page;
  }

  // A watch page opened inside the list: its panel holds the entries around that video, about
  // twenty before it and eighty after. `list` is the list asked for; another one is not read.
  function parsePanel(html, list) {
    const data = History.initialData(String(html || ''));
    const results = data && data.contents && data.contents.twoColumnWatchNextResults;
    const panel = results && results.playlist && results.playlist.playlist;
    const page = { readable: Boolean(panel) && panel.playlistId === list, entries: [], total: null };
    if (page.readable) {
      collect(panel.contents, page.entries);
      if (Number.isFinite(panel.totalVideos)) page.total = panel.totalVideos;
    }
    return page;
  }

  // What the entry's state was when it was last passed on, so an unchanged entry is passed on once.
  const mark = (entry) => (entry.finished ? 'end' : String(Math.round(entry.position || 0)));

  // `at` is when the list was read and `place` is where the video stood on it, counted from 1.
  function op(entry, at, place) {
    const record = { type: 'save', video: { id: entry.id, title: entry.title, channel: entry.channel, duration: entry.duration }, at, place };
    if (entry.position !== null) record.position = entry.position;
    if (entry.finished) record.finished = true;
    return record;
  }

  const api = { parse, parsePanel, mark, op };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.WatchedSaved = api;
})(typeof globalThis !== 'undefined' ? globalThis : this);
