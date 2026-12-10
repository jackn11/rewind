// node --test extension/tests/saved.test.mjs
// The pages here are built the way YouTube's Watch Later pages are; every video in them is invented.
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { test } from 'node:test';

const Saved = createRequire(import.meta.url)('../src/lib/saved.js');

const clock = (seconds) => `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;

// A row of the list's own page.
function row({ id, title = 'A video', channel = 'A channel', seconds = 600, percent, start, playable = true }) {
  const overlays = [{ thumbnailOverlayTimeStatusRenderer: { text: { simpleText: clock(seconds) } } }];
  if (percent !== undefined) overlays.unshift({ thumbnailOverlayResumePlaybackRenderer: { percentDurationWatched: percent } });
  return { playlistVideoRenderer: {
    videoId: id,
    title: { runs: [{ text: title }] },
    ...(channel ? { shortBylineText: { runs: [{ text: channel }] } } : {}),
    lengthText: { simpleText: clock(seconds) },
    lengthSeconds: String(seconds),
    isPlayable: playable,
    navigationEndpoint: { watchEndpoint: { videoId: id, playlistId: 'WL', ...(start === undefined ? {} : { startTimeSeconds: start }) } },
    thumbnailOverlays: overlays,
    // A menu entry that points at some other video must not be mistaken for this one's position.
    menu: { menuRenderer: { items: [{ menuServiceItemRenderer: { serviceEndpoint: { watchEndpoint: { videoId: 'OTHERvideo1', startTimeSeconds: 999 } } } }] } },
  } };
}

// The same row in the other layout YouTube has for a list's page.
function lockup({ id, title = 'A video', channel = 'A channel', length = '10:00' }) {
  return { lockupViewModel: {
    contentId: id, contentType: 'LOCKUP_CONTENT_TYPE_VIDEO',
    contentImage: { thumbnailViewModel: { overlays: [{ thumbnailBottomOverlayViewModel: { badges: [{ thumbnailBadgeViewModel: { text: length } }] } }] } },
    metadata: { lockupMetadataViewModel: {
      title: { content: title },
      metadata: { contentMetadataViewModel: { metadataRows: [{ metadataParts: [{ text: { content: channel } }] }] } },
    } },
    rendererContext: { commandContext: { onTap: { innertubeCommand: { watchEndpoint: { videoId: id, playlistId: 'WL' } } } } },
  } };
}

function html(data, signedIn = true) {
  return `<!doctype html><html><head><script nonce="x">ytcfg.set({"LOGGED_IN":${signedIn},"x":1});</script></head>` +
    `<body><script nonce="x">var ytInitialData = ${JSON.stringify(data)};</script><script nonce="x">var after = {};</script></body></html>`;
}

function listPage(rows, { more = false, signedIn = true, newLayout = false } = {}) {
  const contents = [...rows];
  if (more) contents.push(newLayout ? { continuationItemViewModel: { continuationCommand: {} } } : { continuationItemRenderer: { continuationEndpoint: {} } });
  const list = newLayout ? { itemSectionRenderer: { contents } } : { itemSectionRenderer: { contents: [{ playlistVideoListRenderer: { playlistId: 'WL', contents } }] } };
  return html({
    contents: { twoColumnBrowseResultsRenderer: { tabs: [{ tabRenderer: { content: { sectionListRenderer: { contents: [list] } } } }] } },
    header: { playlistHeaderRenderer: { numVideosText: { runs: [{ text: `${rows.length} videos` }] } } },
  }, signedIn);
}

// A watch page opened inside a list: its panel holds the entries around the video being played.
function watchPage(ids, { list = 'WL', total = ids.length, playing = ids[0] } = {}) {
  const entries = ids.map((id, at) => ({ playlistPanelVideoRenderer: {
    videoId: id,
    title: { simpleText: `Video ${id}` },
    longBylineText: { runs: [{ text: 'A channel' }] },
    lengthText: { simpleText: '12:00' },
    indexText: { simpleText: id === playing ? '▶' : String(at + 1) },
    selected: id === playing,
    navigationEndpoint: { watchEndpoint: { videoId: id, playlistId: list, index: at } },
  } }));
  return html({ contents: { twoColumnWatchNextResults: {
    playlist: { playlist: { playlistId: list, title: 'Watch later', totalVideos: total, contents: entries } },
    // What YouTube suggests next to the video is not on the list.
    secondaryResults: { secondaryResults: { results: [lockup({ id: 'SUGGESTED01' }), { continuationItemRenderer: {} }] } },
  } } });
}

test('the list page gives each video its length and how far it played', () => {
  const page = Saved.parse(listPage([
    row({ id: 'LATERvideo1', title: 'Sourdough at home', channel: 'Baking Lab', seconds: 720 }),
    row({ id: 'LATERvideo2', seconds: 2400, percent: 31, start: 754 }),
    row({ id: 'LATERvideo3', seconds: 600, percent: 100 }),
    row({ id: 'LATERvideo4', seconds: 3000, percent: 45 }),
    row({ id: 'LATERvideo5', seconds: 3000, percent: 10 }),
    row({ id: 'LATERvideo6', channel: '' }),
  ], { more: true }));
  assert.deepEqual([page.signedIn, page.readable, page.more], [true, true, true]);
  assert.deepEqual(page.entries, [
    { id: 'LATERvideo1', title: 'Sourdough at home', channel: 'Baking Lab', duration: 720, position: null, finished: false },
    { id: 'LATERvideo2', title: 'A video', channel: 'A channel', duration: 2400, position: 754, finished: false },
    { id: 'LATERvideo3', title: 'A video', channel: 'A channel', duration: 600, position: 600, finished: true },
    // No exact position: the bar says roughly how far.
    { id: 'LATERvideo4', title: 'A video', channel: 'A channel', duration: 3000, position: 1350, finished: false },
    // The bar is never shorter than this, so it says nothing.
    { id: 'LATERvideo5', title: 'A video', channel: 'A channel', duration: 3000, position: null, finished: false },
    { id: 'LATERvideo6', title: 'A video', channel: '', duration: 600, position: null, finished: false },
  ]);
});

test('a list that fits on its page has no more', () => {
  const page = Saved.parse(listPage([row({ id: 'LATERvideo1' })]));
  assert.deepEqual([page.more, page.entries.length], [false, 1]);
});

test('an empty list is still a list', () => {
  const page = Saved.parse(listPage([]));
  assert.deepEqual([page.signedIn, page.readable, page.more, page.entries], [true, true, false, []]);
});

test('a video that cannot be played, or is listed twice, is not read twice or at all', () => {
  const page = Saved.parse(listPage([
    row({ id: 'LATERvideo1' }),
    row({ id: 'GONEvideo01', title: '[Private video]', playable: false }),
    row({ id: 'LATERvideo1' }),
    { playlistVideoRenderer: { videoId: 'not an id', title: { simpleText: 'Odd' } } },
    row({ id: 'LATERvideo2' }),
  ]));
  assert.deepEqual(page.entries.map((entry) => entry.id), ['LATERvideo1', 'LATERvideo2']);
});

test('the other layout of a list page is read too', () => {
  const page = Saved.parse(listPage([lockup({ id: 'LATERvideo1', title: 'A talk', channel: 'Conference', length: '1:02:03' }), lockup({ id: 'LATERvideo2' })], { more: true, newLayout: true }));
  assert.equal(page.more, true);
  assert.deepEqual(page.entries, [
    { id: 'LATERvideo1', title: 'A talk', channel: 'Conference', duration: 3723, position: null, finished: false },
    { id: 'LATERvideo2', title: 'A video', channel: 'A channel', duration: 600, position: null, finished: false },
  ]);
});

test('signed out, the page has no list', () => {
  const page = Saved.parse(html({ alerts: [], topbar: {} }, false));
  assert.deepEqual([page.signedIn, page.readable, page.more, page.entries], [false, true, false, []]);
});

test('a page without its data is not readable', () => {
  for (const text of ['<html>"LOGGED_IN":true</html>', '<script>var ytInitialData = {broken;</script>', '', null]) {
    const page = Saved.parse(text);
    assert.deepEqual([page.readable, page.entries], [false, []], String(text));
  }
});

test('a watch page inside the list gives the entries around its video', () => {
  const ids = ['LATERvideo3', 'LATERvideo4', 'LATERvideo5', 'LATERvideo6'];
  const panel = Saved.parsePanel(watchPage(ids, { total: 180, playing: 'LATERvideo4' }), 'WL');
  assert.deepEqual([panel.readable, panel.total], [true, 180]);
  assert.deepEqual(panel.entries.map((entry) => entry.id), ids);
  assert.deepEqual(panel.entries[1], { id: 'LATERvideo4', title: 'Video LATERvideo4', channel: 'A channel', duration: 720, position: null, finished: false });
});

test('a watch page that is not inside the list asked for is not read', () => {
  assert.deepEqual(Saved.parsePanel(watchPage(['LATERvideo1'], { list: 'PLsomeoneElsesList' }), 'WL'), { readable: false, entries: [], total: null });
  // Opened outside any list, or signed out: the page has no panel.
  const alone = html({ contents: { twoColumnWatchNextResults: { secondaryResults: { secondaryResults: { results: [lockup({ id: 'SUGGESTED01' })] } } } } });
  assert.deepEqual(Saved.parsePanel(alone, 'WL'), { readable: false, entries: [], total: null });
  assert.deepEqual(Saved.parsePanel('<html></html>', 'WL'), { readable: false, entries: [], total: null });
});

test('an entry is passed on again only when how far it played changes', () => {
  const entry = { id: 'LATERvideo1', title: 'A talk', channel: 'Conference', duration: 1800, position: null, finished: false };
  assert.equal(Saved.mark(entry), '0');
  assert.equal(Saved.mark({ ...entry, position: 754.4 }), '754');
  assert.equal(Saved.mark({ ...entry, position: 1800, finished: true }), 'end');
});

test('the record says where the video stood on the list and how far it played', () => {
  const entry = { id: 'LATERvideo1', title: 'A talk', channel: 'Conference', duration: 1800, position: null, finished: false };
  assert.deepEqual(Saved.op(entry, 1796880600000, 3), {
    type: 'save', video: { id: 'LATERvideo1', title: 'A talk', channel: 'Conference', duration: 1800 }, at: 1796880600000, place: 3,
  });
  assert.deepEqual(Saved.op({ ...entry, position: 754 }, 5, 1).position, 754);
  assert.deepEqual(Saved.op({ ...entry, position: 1800, finished: true }, 5, 1).finished, true);
});
