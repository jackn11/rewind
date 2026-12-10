// node --test extension/tests/history.test.mjs
// The page here is built the way YouTube's history page is; every video in it is invented.
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { test } from 'node:test';

const History = createRequire(import.meta.url)('../src/lib/history.js');

// Wednesday 9 December 2026, mid-afternoon, in whatever zone the test runs in.
const NOW = new Date(2026, 11, 9, 15, 30);

function lockup({ id, title = 'A video', channel = 'A channel', length = '10:00', percent, start, type = 'LOCKUP_CONTENT_TYPE_VIDEO' }) {
  const endpoint = { videoId: id, ...(start === undefined ? {} : { startTimeSeconds: start }) };
  const overlays = [{ thumbnailBottomOverlayViewModel: {
    ...(percent === undefined ? {} : { progressBar: { thumbnailOverlayProgressBarViewModel: { startPercent: percent } } }),
    badges: [{ thumbnailBadgeViewModel: { text: length } }],
  } }];
  return { lockupViewModel: {
    contentId: id, contentType: type,
    contentImage: { thumbnailViewModel: { overlays } },
    metadata: { lockupMetadataViewModel: {
      title: { content: title },
      metadata: { contentMetadataViewModel: { metadataRows: [{ metadataParts: [{ text: { content: channel } }, { text: { content: '1.2M views' } }] }] } },
    } },
    rendererContext: { commandContext: { onTap: { innertubeCommand: { watchEndpoint: endpoint } } } },
    // A menu entry that points at some other video must not be mistaken for this one's position.
    menu: { items: [{ watchEndpoint: { videoId: 'OTHERvideo1', startTimeSeconds: 999 } }] },
  } };
}

function section(heading, items, runs = false) {
  const title = runs ? { runs: [{ text: heading }] } : { simpleText: heading };
  return { itemSectionRenderer: { header: { itemSectionHeaderRenderer: { title } }, contents: items } };
}

function page(sections, { signedIn = true } = {}) {
  const data = { contents: { twoColumnBrowseResultsRenderer: { tabs: [{ tabRenderer: { content: { sectionListRenderer: { contents: sections } } } }] } } };
  return `<!doctype html><html><head><script nonce="x">ytcfg.set({"LOGGED_IN":${signedIn},"x":1});window.ytInitialData?.topbar;</script></head>` +
    `<body><script nonce="x">var ytInitialData = ${JSON.stringify(data)};</script><script nonce="x">var after = {};</script></body></html>`;
}

test('day headings become dates', () => {
  assert.equal(History.parseDay('Today', NOW), '2026-12-09');
  assert.equal(History.parseDay('Yesterday', NOW), '2026-12-08');
  assert.equal(History.parseDay('Monday', NOW), '2026-12-07');
  assert.equal(History.parseDay('Thursday', NOW), '2026-12-03');
  assert.equal(History.parseDay('Wednesday', NOW), '2026-12-02', 'the same weekday as today is a week ago');
  assert.equal(History.parseDay('Dec 2', NOW), '2026-12-02');
  assert.equal(History.parseDay('Nov 30', NOW), '2026-11-30');
  assert.equal(History.parseDay('Dec 25', NOW), '2025-12-25', 'a date still ahead this year was last year');
  assert.equal(History.parseDay('Jan 5, 2025', NOW), '2025-01-05');
  assert.equal(History.parseDay('September 14', NOW), '2026-09-14');
});

test('a heading in another language, or nonsense, is not guessed', () => {
  for (const label of ['Heute', 'Gestern', '2 déc.', 'Feb 31', '', null, 'Dec']) assert.equal(History.parseDay(label, NOW), null, String(label));
});

test('clock text becomes seconds', () => {
  assert.equal(History.clockSeconds('6:54'), 414);
  assert.equal(History.clockSeconds('1:02:03'), 3723);
  assert.equal(History.clockSeconds('LIVE'), null);
  assert.equal(History.clockSeconds('Shorts'), null);
});

test('the page gives each video its day, length and how far it got', () => {
  const html = page([
    section('Today', [
      lockup({ id: 'PHONEvideo1', title: 'Sourdough at home', channel: 'Baking Lab', length: '12:00', percent: 100 }),
      lockup({ id: 'PHONEvideo2', length: '50:00', percent: 10, start: 12 }),
    ], true),
    section('Yesterday', [lockup({ id: 'PHONEvideo3', length: '1:00:00', percent: 47, start: 1692 })]),
    section('Nov 30', [lockup({ id: 'PHONEvideo1', length: '12:00', percent: 100 })]),
  ]);
  const result = History.parse(html, NOW);
  assert.equal(result.signedIn, true);
  assert.equal(result.readable, true);
  assert.deepEqual(result.entries.map((e) => [e.id, e.day, e.duration, e.position, e.finished, e.today]), [
    ['PHONEvideo1', '2026-12-09', 720, 720, true, true],
    ['PHONEvideo2', '2026-12-09', 3000, 12, false, true],
    ['PHONEvideo3', '2026-12-08', 3600, 1692, false, false],
    ['PHONEvideo1', '2026-11-30', 720, 720, true, false],
  ]);
  assert.equal(result.entries[0].title, 'Sourdough at home');
  assert.equal(result.entries[0].channel, 'Baking Lab');
});

test('thirty seconds reached counts, a glance does not', () => {
  const html = page([section('Today', [
    lockup({ id: 'GLANCEvideo', length: '50:00', percent: 10, start: 12 }),
    lockup({ id: 'ENOUGHvideo', length: '50:00', percent: 10, start: 30 }),
    lockup({ id: 'ENDEDvideo1', length: '0:20', percent: 100 }),
    lockup({ id: 'SHORTvideo1', length: '0:20', percent: 95, start: 19 }),
    lockup({ id: 'NOBARvideo1', length: '50:00' }),
    lockup({ id: 'FLOORvideo1', length: '50:00', percent: 10 }),
    lockup({ id: 'BARonlyVid1', length: '50:00', percent: 40 }),
  ])]);
  const counted = History.parse(html, NOW).entries.filter((entry) => History.counts(entry, 30)).map((entry) => entry.id);
  assert.deepEqual(counted, ['ENOUGHvideo', 'ENDEDvideo1', 'SHORTvideo1', 'BARonlyVid1']);
  const strict = History.parse(html, NOW).entries.filter((entry) => History.counts(entry, 600)).map((entry) => entry.id);
  assert.deepEqual(strict, ['ENDEDvideo1', 'SHORTvideo1', 'BARonlyVid1'], 'the setting for how long counts applies here too');
});

test('Shorts and things that are not videos are left out', () => {
  const html = page([section('Today', [
    lockup({ id: 'SHORTSvideo', type: 'LOCKUP_CONTENT_TYPE_SHORT', percent: 100 }),
    lockup({ id: 'not-an-id', percent: 100 }),
    { reelShelfRenderer: { items: [{ shortsLockupViewModel: { entityId: 'shorts-shelf-item-x' } }] } },
    lockup({ id: 'PHONEvideo1', percent: 100 }),
  ])]);
  assert.deepEqual(History.parse(html, NOW).entries.map((e) => e.id), ['PHONEvideo1']);
});

test('a video listed twice under one day is one entry', () => {
  const html = page([section('Today', [lockup({ id: 'PHONEvideo1', percent: 100 }), lockup({ id: 'PHONEvideo1', percent: 100 })])]);
  assert.equal(History.parse(html, NOW).entries.length, 1);
});

test('an unreadable heading falls back to the day the video was seen', () => {
  const html = page([section('Mittwoch', [lockup({ id: 'PHONEvideo1', percent: 100 })])]);
  const [entry] = History.parse(html, NOW).entries;
  assert.equal(entry.day, '2026-12-09');
});

test('signed out, or a page that is not the history page', () => {
  const signedOut = History.parse(page([], { signedIn: false }), NOW);
  assert.deepEqual([signedOut.signedIn, signedOut.readable, signedOut.entries.length], [false, true, 0]);
  const other = History.parse('<html><body>Sign in</body></html>', NOW);
  assert.deepEqual([other.signedIn, other.readable, other.entries.length], [false, false, 0]);
  const broken = History.parse('<script>var ytInitialData = {"a": ;</script>', NOW);
  assert.equal(broken.readable, false);
});

test('the record passed on says it is from the history', () => {
  const html = page([
    section('Today', [lockup({ id: 'PHONEvideo1', title: 'Sourdough at home', channel: 'Baking Lab', length: '12:00', percent: 100 })]),
    section('Yesterday', [lockup({ id: 'PHONEvideo3', length: '1:00:00', percent: 47, start: 1692 })]),
  ]);
  const [today, yesterday] = History.parse(html, NOW).entries;
  assert.deepEqual(History.op(today, 1234567890000), {
    type: 'watch',
    video: { id: 'PHONEvideo1', title: 'Sourdough at home', channel: 'Baking Lab', duration: 720 },
    session: { id: 'history:PHONEvideo1:2026-12-09', source: 'history', day: '2026-12-09', position: 720, finished: true, started_at: 1234567890000, updated_at: 1234567890000 },
  });
  const older = History.op(yesterday, 1234567890000);
  assert.equal(older.session.started_at, undefined, 'only the day is known for an older viewing');
  assert.equal(older.session.position, 1692);
  assert.equal(History.mark(today), 'end');
  assert.equal(History.mark(yesterday), '1692');
});
