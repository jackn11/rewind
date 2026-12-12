// End-to-end test: the real extension in a real headless browser, the real native host and a
// throwaway library, against a local page that stands in for YouTube's player.
//
//   FIREFOX=/path/to/firefox node tests/e2e/e2e.mjs firefox
//   CHROMIUM=/path/to/chrome node tests/e2e/e2e.mjs chromium
//
// Nothing here talks to YouTube, and nothing touches your own library or browser profile.
import { execFileSync, spawn } from 'node:child_process';
import { appendFileSync, cpSync, existsSync, mkdirSync, mkdtempSync, readFileSync, renameSync, rmSync, statSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:http';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const target = process.argv[2];
if (!['firefox', 'chromium'].includes(target)) {
  console.error('usage: node tests/e2e/e2e.mjs firefox|chromium');
  process.exit(2);
}
const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..', '..');
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const CHROME_ID = 'oenikkjmheadcfikocadbmhebghejcdo';

const began = Date.now();
const trace = (...parts) => process.env.TRACE && console.error(`[${((Date.now() - began) / 1000).toFixed(1)}s]`, ...parts);
const results = [];
function check(name, ok, detail = '') {
  results.push(ok);
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${!ok && detail ? `\n      ${detail}` : ''}`);
}

// ---- a throwaway home, library and extension build
const work = mkdtempSync(join(tmpdir(), 'rewind-e2e-'));
const home = join(work, 'home');
const library = join(work, 'library');
const profile = join(work, 'profile');
for (const dir of [home, library, profile]) mkdirSync(dir, { recursive: true });
const env = { ...process.env, HOME: home, REWIND_HOME: library, PYTHONPATH: join(ROOT, 'src'), XDG_CONFIG_HOME: join(home, '.config') };
const python = (args, options = {}) => execFileSync('python3', args, { env, encoding: 'utf8', ...options });

trace('building the extension');
writeFileSync(join(library, 'config.json'), JSON.stringify({ fetch_transcripts: false }));
python([join(ROOT, 'scripts', 'build_extension.py'), '--out', join(work, 'ext'), '--also-match', 'http://127.0.0.1/*']);
const extension = join(work, 'ext', target === 'firefox' ? 'firefox' : 'chrome');
// The test copy opens its own popup in a tab, because a test cannot click the toolbar button.
appendFileSync(join(extension, 'background.js'), "\napi.tabs.create({ url: api.runtime.getURL('popup.html'), active: false });\n");
trace('connecting the native host');
python(['-m', 'rewind_context', 'install', '--browser', target]);
const manifestPath =
  target === 'firefox'
    ? join(home, '.mozilla', 'native-messaging-hosts', 'rewind_host.json')
    : join(profile, 'NativeMessagingHosts', 'rewind_host.json');
if (target === 'chromium') {
  mkdirSync(dirname(manifestPath), { recursive: true });
  cpSync(join(home, '.config', 'chromium', 'NativeMessagingHosts', 'rewind_host.json'), manifestPath);
}
trace('making the clip');
const clip = join(work, 'clip.wav');
python([join(ROOT, 'tests', 'e2e', 'make_clip.py'), clip, '150']);

const dump = () => JSON.parse(python([join(ROOT, 'tests', 'e2e', 'dump.py')]));
const videoRow = (id) => dump().videos.find((video) => video.id === id);
async function until(read, ok, ms = 8000) {
  const end = Date.now() + ms;
  let value;
  do {
    value = await read();
    if (ok(value)) return value;
    await sleep(200);
  } while (Date.now() < end);
  return value;
}

// ---- the stand-in for YouTube
const WATCH_PAGE = `<!doctype html><title>(3) Loading - YouTube</title>
<div id="movie_player" class="html5-video-player"><video id="main" preload="auto" muted></video></div>
<div id="inline-preview-player" class="html5-video-player"><video id="preview" src="/clip.wav?preview" preload="auto" muted></video></div>
<script>
  const VIDEOS = {
    TESTvideo01: { title: 'How transformers work', author: 'Test Channel' },
    TESTvideo02: { title: 'A second talk', author: 'Another Channel' },
    TESTvideo03: { title: 'Queued while the helper was away', author: 'Test Channel' },
    TESTvideo04: { title: 'Played while recording was off', author: 'Test Channel' },
  };
  const player = document.getElementById('movie_player');
  const main = document.getElementById('main');
  let current = null;
  player.getVideoData = () => (current ? { video_id: current, title: VIDEOS[current].title, author: VIDEOS[current].author, isLive: false } : {});
  player.getDuration = () => main.duration;
  player.getAdState = () => (window.advert ? 1 : -1);
  window.load = (id) => new Promise((resolve) => {
    current = id;
    if (new URL(location.href).searchParams.get('v') !== id) history.pushState({}, '', '/watch?v=' + id);
    main.addEventListener('canplay', () => resolve(true), { once: true });
    main.src = '/clip.wav?' + id;
    main.load();
  });
  // Play the main video from 'from' for 'seconds' of its own time, at four times speed.
  window.play = async (from, seconds, video = main) => {
    if (Math.abs(video.currentTime - from) > 0.01) {
      await new Promise((resolve) => { video.addEventListener('seeked', resolve, { once: true }); video.currentTime = from; });
    }
    video.playbackRate = 4;
    await video.play();
    await new Promise((resolve) => {
      const timer = setInterval(() => { if (video.currentTime >= from + seconds || video.ended) { clearInterval(timer); resolve(); } }, 50);
    });
    video.pause();
    return video.currentTime;
  };
  load(new URL(location.href).searchParams.get('v'));
</script>`;

// The stand-in for YouTube's history page: what the signed-in account watched on every device.
// It lists nothing until the test says so, and it knows the browser by the cookie the watch page set.
const pad = (number) => String(number).padStart(2, '0');
const localDay = (date) => `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
const YESTERDAY = localDay(new Date(Date.now() - 86400000));
const historyRequests = [];
let historyListed = false;
function historyEntry(id, title, length, percent, start) {
  return { lockupViewModel: {
    contentId: id, contentType: 'LOCKUP_CONTENT_TYPE_VIDEO',
    contentImage: { thumbnailViewModel: { overlays: [{ thumbnailBottomOverlayViewModel: {
      progressBar: { thumbnailOverlayProgressBarViewModel: { startPercent: percent } },
      badges: [{ thumbnailBadgeViewModel: { text: length } }],
    } }] } },
    metadata: { lockupMetadataViewModel: { title: { content: title }, metadata: { contentMetadataViewModel: { metadataRows: [{ metadataParts: [{ text: { content: 'Phone Channel' } }] }] } } } },
    rendererContext: { commandContext: { onTap: { innertubeCommand: { watchEndpoint: { videoId: id, ...(start === undefined ? {} : { startTimeSeconds: start }) } } } } },
  } };
}
function historyPage(signedIn) {
  const day = (heading, items) => ({ itemSectionRenderer: { header: { itemSectionHeaderRenderer: { title: { simpleText: heading } } }, contents: items } });
  const sections = signedIn && historyListed
    ? [
        day('Today', [
          historyEntry('PHONEvideo1', 'Finished on a phone', '10:00', 100),
          historyEntry('PHONEvideo2', 'Only glanced at on a phone', '50:00', 10, 12),
          historyEntry('TESTvideo01', 'How transformers work', '2:30', 84, 126),
        ]),
        day('Yesterday', [historyEntry('PHONEvideo3', 'Half of a long talk', '1:00:00', 47, 1692)]),
      ]
    : [];
  const data = { contents: { twoColumnBrowseResultsRenderer: { tabs: [{ tabRenderer: { content: { sectionListRenderer: { contents: sections } } } }] } } };
  return `<!doctype html><script>ytcfg.set({"LOGGED_IN":${signedIn}});</script><script>var ytInitialData = ${JSON.stringify(data)};</script>`;
}

// The stand-in for the account's Watch Later list: eight videos, one of them played above. Its
// own page shows the first three, and a watch page opened inside the list shows the entry before
// its video and the three after it. It lists nothing until the test says so.
const LATER = [
  { id: 'LATERvideo1', title: 'A talk saved for later', seconds: 1800 },
  { id: 'LATERvideo2', title: 'Begun on a phone', seconds: 2400, percent: 31, start: 754 },
  { id: 'LATERvideo3', title: 'Seen to the end elsewhere', seconds: 600, percent: 100 },
  { id: 'TESTvideo02', title: 'A second talk', seconds: 150 },
  ...[4, 5, 6, 7].map((number) => ({ id: `LATERvideo${number}`, title: `Saved talk ${number}`, seconds: 900 })),
];
const laterRequests = [];
const laterWatchRequests = [];
let laterListed = false;
const clock = (seconds) => `${Math.floor(seconds / 60)}:${pad(seconds % 60)}`;
const pageOf = (signedIn, data) => `<!doctype html><script>ytcfg.set({"LOGGED_IN":${signedIn}});</script><script>var ytInitialData = ${JSON.stringify(data)};</script>`;
function laterPage(signedIn) {
  if (!signedIn) return pageOf(false, { alerts: [] });
  const rows = (laterListed ? LATER.slice(0, 3) : []).map((entry) => ({ playlistVideoRenderer: {
    videoId: entry.id, title: { runs: [{ text: entry.title }] }, shortBylineText: { runs: [{ text: 'Later Channel' }] },
    lengthText: { simpleText: clock(entry.seconds) }, lengthSeconds: String(entry.seconds), isPlayable: true,
    navigationEndpoint: { watchEndpoint: { videoId: entry.id, playlistId: 'WL', ...(entry.start === undefined ? {} : { startTimeSeconds: entry.start }) } },
    thumbnailOverlays: entry.percent === undefined ? [] : [{ thumbnailOverlayResumePlaybackRenderer: { percentDurationWatched: entry.percent } }],
  } }));
  const contents = rows.length ? [...rows, { continuationItemRenderer: {} }] : [];
  return pageOf(true, { contents: { twoColumnBrowseResultsRenderer: { tabs: [{ tabRenderer: { content: { sectionListRenderer: { contents: [
    { itemSectionRenderer: { contents: [{ playlistVideoListRenderer: { playlistId: 'WL', contents } }] } },
  ] } } } }] } } });
}
function laterWatchPage(signedIn, id) {
  const at = LATER.findIndex((entry) => entry.id === id);
  if (!signedIn || !laterListed || at < 0) return pageOf(signedIn, { contents: { twoColumnWatchNextResults: {} } });
  const rows = LATER.slice(Math.max(0, at - 1), at + 4).map((entry) => ({ playlistPanelVideoRenderer: {
    videoId: entry.id, title: { simpleText: entry.title }, longBylineText: { runs: [{ text: 'Later Channel' }] },
    lengthText: { simpleText: clock(entry.seconds) }, navigationEndpoint: { watchEndpoint: { videoId: entry.id, playlistId: 'WL' } },
  } }));
  // One more than can be seen, as when YouTube hides a video that is no longer available.
  return pageOf(true, { contents: { twoColumnWatchNextResults: { playlist: { playlist: { playlistId: 'WL', totalVideos: LATER.length + 1, contents: rows } } } } });
}

// The stand-in for Instagram: the signed-in account's messages, where its chat with itself holds
// two reels and a note, and another chat holds a reel from a friend.
const ME = '900000000000001';
const instagramQueries = [];
const instagramMedia = [];
let instagramListed = false;
function igPage(signedIn) {
  return signedIn
    ? '<!doctype html><script>{"USER_ID":"0"}["DTSGInitialData",[],{"token":"NAf-test:1"},1]["LSD",[],{"token":"lsd-test"},2]{"actorID":"17800000000000001","viewer_igid":"4242"}</script>'
    : '<!doctype html><title>Instagram</title><a href="/accounts/login/">Log in</a>';
}
function igMessage(id, at, xma, sender = ME) {
  return { cursor: `c-${id}`, node: { id: `n-${id}`, message_id: id, sender_fbid: sender, timestamp_ms: String(at), text_body: xma ? null : 'a note to self',
    content: xma ? { __typename: 'SlideMessageXMAContent', xma } : { __typename: 'SlideMessageTextContent' } } };
}
const igReel = (code, mediaId, owner) => ({ __typename: 'SlideMessagePortraitXMA', header_title_text: owner, target_id: mediaId, target_url: `https://www.instagram.com/reel/${code}/?id=${mediaId}_7` });
const igThread = (edges, more) => ({ thread_fbid: 'SELF', is_group: false, viewer: { interop_messaging_user_fbid: ME },
  slide_messages: { edges, page_info: { end_cursor: more ? 'older-1' : null, has_next_page: more, has_previous_page: false } } });
function igAnswer(form) {
  const name = form.get('fb_api_req_friendly_name');
  const vars = JSON.parse(form.get('variables') || '{}');
  if (name === 'PolarisDirectInboxQuery') {
    return { data: { viewer: { threads: { edges: [
      { node: { thread_fbid: 'FRIEND', is_group: false, usersWithoutViewer: [{ id: 'a friend' }] } },
      { node: { thread_fbid: 'SELF', is_group: false, usersWithoutViewer: [] } },
    ] } } } };
  }
  if (name === 'IGDThreadDetailQuery' && vars.thread_fbid === 'SELF') {
    return { data: { get_slide_thread_nullable: { as_ig_direct_thread: igThread([
      igMessage('m3', Date.UTC(2026, 0, 6, 18), igReel('TESTreel001', '111', 'tidyhome')),
      igMessage('m2', Date.UTC(2026, 0, 5, 18), null),
    ], true) } } };
  }
  if (name === 'IGDMessageListOffMsysQuery' && vars.id === 'SELF' && vars.after === 'older-1') {
    return { data: { fetch__SlideThread: { as_ig_direct_thread: igThread([
      igMessage('m1', Date.UTC(2026, 0, 4, 18), igReel('TESTphoto01', '222', 'someone')),
      igMessage('m0', Date.UTC(2026, 0, 3, 18), igReel('TESTreel002', '333', 'cooking')),
    ], false) } } };
  }
  return { errors: [{ message: `no stand-in answer for ${name}` }] };
}
function igMediaInfo(id) {
  if (id === '222') return { items: [{ media_type: 1, image_versions2: {} }] };
  const reels = {
    111: { video_duration: 42.5, caption: { text: 'How to fold a fitted sheet #home' }, user: { username: 'tidyhome', full_name: 'Tidy Home' } },
    333: { video_duration: 61, caption: null, user: { username: 'cooking', full_name: '' } },
  };
  if (!reels[id]) return null;
  return { items: [{ media_type: 2, product_type: 'clips', video_versions: [{ width: 360, height: 640, url: `https://cdn.invalid/${id}.mp4` }], ...reels[id] }] };
}

trace('starting the page server');
const server = createServer((req, res) => {
  const url = new URL(req.url, 'http://127.0.0.1');
  trace('request', req.method, req.url, req.headers.range || '');
  const signedIn = /\bSID=signed-in\b/.test(req.headers.cookie || '');
  if (url.pathname === '/playlist' || (url.pathname === '/watch' && url.searchParams.get('list') === 'WL')) {
    (url.pathname === '/playlist' ? laterRequests : laterWatchRequests).push(`${url.searchParams.get('v') || ''} ${req.headers.cookie || ''}`);
    res.writeHead(200, { 'content-type': 'text/html; charset=utf-8', 'cache-control': 'no-store' });
    res.end(url.pathname === '/playlist' ? laterPage(signedIn) : laterWatchPage(signedIn, url.searchParams.get('v')));
    return;
  }
  if (url.pathname === '/feed/history') {
    const cookie = req.headers.cookie || '';
    historyRequests.push(cookie);
    res.writeHead(200, { 'content-type': 'text/html; charset=utf-8', 'cache-control': 'no-store' });
    res.end(historyPage(/\bSID=signed-in\b/.test(cookie)));
    return;
  }
  if (url.pathname === '/direct/inbox/') {
    res.writeHead(200, { 'content-type': 'text/html; charset=utf-8', 'cache-control': 'no-store' });
    res.end(igPage(instagramListed && signedIn));
    return;
  }
  if (url.pathname === '/api/graphql' && req.method === 'POST') {
    let body = '';
    req.on('data', (chunk) => { body += chunk; });
    req.on('end', () => {
      const form = new URLSearchParams(body);
      instagramQueries.push({ name: form.get('fb_api_req_friendly_name'), origin: req.headers.origin || '', signedIn, lsd: req.headers['x-fb-lsd'] || '', dtsg: form.get('fb_dtsg') });
      res.writeHead(200, { 'content-type': 'text/javascript; charset=utf-8' });
      // Like Instagram, a query that does not come from Instagram's own pages is turned away.
      if (req.headers.origin !== 'https://www.instagram.com' || !signedIn) res.end('for (;;);{"error":1357004,"errorSummary":"Sorry, something went wrong"}');
      else res.end(JSON.stringify(igAnswer(form)));
    });
    return;
  }
  const media = /^\/api\/v1\/media\/(\w+)\/info\/$/.exec(url.pathname);
  if (media) {
    instagramMedia.push(media[1]);
    const info = signedIn ? igMediaInfo(media[1]) : null;
    res.writeHead(info ? 200 : 400, { 'content-type': 'application/json' });
    res.end(JSON.stringify(info || { message: 'Invalid media_id', status: 'fail' }));
    return;
  }
  if (url.pathname === '/clip.wav') {
    const size = statSync(clip).size;
    const range = /bytes=(\d+)-(\d*)/.exec(req.headers.range || '');
    const start = range ? Number(range[1]) : 0;
    const end = range && range[2] ? Number(range[2]) : size - 1;
    res.writeHead(range ? 206 : 200, {
      'content-type': 'audio/wav', 'accept-ranges': 'bytes', 'content-length': end - start + 1,
      ...(range ? { 'content-range': `bytes ${start}-${end}/${size}` } : {}),
    });
    res.end(readFileSync(clip).subarray(start, end + 1));
    return;
  }
  // Opening the watch page signs this browser in, the way a YouTube sign-in leaves a cookie.
  res.writeHead(url.pathname === '/watch' ? 200 : 404, {
    'content-type': 'text/html; charset=utf-8', 'cache-control': 'no-store',
    ...(url.pathname === '/watch' ? { 'set-cookie': 'SID=signed-in; Path=/; Max-Age=3600' } : {}),
  });
  res.end(url.pathname === '/watch' ? WATCH_PAGE : 'not found');
});
await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
const base = `http://127.0.0.1:${server.address().port}`;
// The test copy reads the stand-in's history and Watch Later pages instead of YouTube's, and the
// stand-in's messages instead of Instagram's.
appendFileSync(
  join(extension, 'background.js'),
  `\nhistoryUrl = ${JSON.stringify(`${base}/feed/history`)};\nsavedUrl = ${JSON.stringify(`${base}/playlist?list=WL`)};\nsavedWatchUrl = ${JSON.stringify(`${base}/watch`)};\ninstagramUrl = ${JSON.stringify(base)};\n`,
);

// ---- drivers: WebDriver BiDi for Firefox, the DevTools protocol for Chromium
function connect(wsUrl, onEvent) {
  const ws = new WebSocket(wsUrl);
  let nextId = 0;
  const waiting = new Map();
  ws.onmessage = (event) => {
    const message = JSON.parse(event.data);
    const pending = waiting.get(message.id);
    if (!pending) return onEvent && onEvent(message);
    waiting.delete(message.id);
    if (message.error) pending.reject(new Error(typeof message.error === 'string' ? `${message.error}: ${message.message}` : message.error.message));
    else pending.resolve(message.result);
  };
  const send = (method, params = {}, extra = {}) =>
    new Promise((resolve, reject) => {
      const id = ++nextId;
      const timer = setTimeout(() => waiting.delete(id) && reject(new Error(`${method} got no answer in 30 s`)), 30000);
      waiting.set(id, { resolve: (value) => (clearTimeout(timer), resolve(value)), reject: (error) => (clearTimeout(timer), reject(error)) });
      ws.send(JSON.stringify({ id, method, params, ...extra }));
    });
  return new Promise((resolve, reject) => {
    ws.onopen = () => resolve({ send, close: () => ws.close() });
    ws.onerror = () => reject(new Error('could not connect to the browser'));
  });
}

function started(child, pattern, name) {
  return new Promise((resolve, reject) => {
    let seen = '';
    child.stderr.on('data', (chunk) => {
      seen += chunk;
      const found = seen.match(pattern);
      if (found) resolve(found[1]);
    });
    child.on('exit', (code) => reject(new Error(`${name} exited with ${code}: ${seen.slice(0, 300)} … ${seen.slice(-300)}`)));
    setTimeout(() => reject(new Error(`${name} did not start: ${seen.slice(-600)}`)), 90000);
  });
}

async function firefoxDriver() {
  writeFileSync(
    join(profile, 'user.js'),
    [
      'user_pref("datareporting.policy.dataSubmissionEnabled", false);',
      'user_pref("browser.shell.checkDefaultBrowser", false);',
      'user_pref("media.autoplay.default", 0);',
      'user_pref("media.autoplay.blocking_policy", 0);',
      'user_pref("media.block-autoplay-until-in-foreground", false);',
    ].join('\n'),
  );
  const child = spawn(process.env.FIREFOX || 'firefox', ['--headless', '--no-remote', '--profile', profile, '--remote-debugging-port=0'], {
    stdio: ['ignore', 'ignore', 'pipe'],
    // Lets the test read the extension's own popup page. Only this throwaway Firefox gets it.
    env: { ...env, MOZ_REMOTE_ALLOW_SYSTEM_ACCESS: '1' },
  });
  const bidi = await connect(`${await started(child, /WebDriver BiDi listening on (ws:\/\/[^\s]+)/, 'Firefox')}/session`);
  await bidi.send('session.new', { capabilities: {} });
  const evaluate = async (context, expression) => {
    const result = await bidi.send('script.evaluate', {
      expression: `(async () => JSON.stringify(await (async () => (${expression}))()))()`,
      target: { context },
      awaitPromise: true,
    });
    if (result.type !== 'success') throw new Error(result.exceptionDetails?.text || 'script failed');
    return result.result.value === undefined ? undefined : JSON.parse(result.result.value);
  };
  return {
    evaluate,
    async install() {
      await bidi.send('webExtension.install', { extensionData: { type: 'path', path: extension } });
    },
    async open(url) {
      // The browser's first tab is the one in front. Headless Firefox on some systems never finishes
      // opening or switching to another tab, and a tab behind has its timers slowed, so use the first.
      const { contexts } = await bidi.send('browsingContext.getTree', { maxDepth: 0 });
      const { context } = contexts.find((c) => c.url === 'about:blank') || contexts[0];
      await bidi.send('browsingContext.navigate', { context, url, wait: 'none' });
      const state = await until(() => evaluate(context, 'document.readyState + " " + location.href').catch(() => ''), (value) => value === `complete ${url}`, 20000);
      if (state !== `complete ${url}`) throw new Error(`the page did not load: ${state}`);
      trace('page loaded');
      return context;
    },
    async popup() {
      const found = await until(
        async () => (await bidi.send('browsingContext.getTree', {})).contexts.find((c) => c.url.startsWith('moz-extension://') && c.url.endsWith('/popup.html')),
        Boolean,
      );
      return found && found.context;
    },
    async reload(context) {
      await bidi.send('browsingContext.reload', { context, wait: 'complete' });
    },
    close() {
      bidi.close();
      child.kill();
    },
  };
}

async function chromiumDriver() {
  let child;
  const launch = (extra = []) => {
    child = spawn(
      process.env.CHROMIUM || 'chromium',
      [
        '--headless=new', '--no-first-run', '--no-default-browser-check', '--disable-gpu', '--mute-audio',
        '--autoplay-policy=no-user-gesture-required', `--user-data-dir=${profile}`, '--remote-debugging-port=0',
        `--disable-extensions-except=${extension}`, `--load-extension=${extension}`, ...extra, 'about:blank',
      ],
      { stdio: ['ignore', 'ignore', 'pipe'], env },
    );
    return started(child, /DevTools listening on (ws:\/\/[^\s]+)/, 'Chromium');
  };
  // Some Linux systems (Ubuntu 23.10 and later) do not let Chromium build its sandbox. The test
  // only opens its own local page, so it then runs without one.
  const address = await launch().catch((error) => {
    if (!/No usable sandbox/.test(error.message)) throw error;
    return launch(['--no-sandbox']);
  });
  const cdp = await connect(address);
  const sessions = new Map();
  const attach = async (targetId) => {
    if (!sessions.has(targetId)) sessions.set(targetId, (await cdp.send('Target.attachToTarget', { targetId, flatten: true })).sessionId);
    return sessions.get(targetId);
  };
  const evaluate = async (targetId, expression) => {
    const result = await cdp.send(
      'Runtime.evaluate',
      { expression: `(async () => JSON.stringify(await (async () => (${expression}))()))()`, awaitPromise: true, returnByValue: true },
      { sessionId: await attach(targetId) },
    );
    if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
    return result.result.value === undefined ? undefined : JSON.parse(result.result.value);
  };
  // The new tab's first document is about:blank, which is "complete" before the real page arrives.
  const loaded = async (targetId, url) => {
    let problem = '';
    const state = await until(
      () => evaluate(targetId, 'document.readyState + " " + location.href + " " + typeof main').catch((error) => ((problem = error.message), '')),
      (value) => value.startsWith(`complete ${url}`),
      20000,
    );
    trace('loaded', state, problem);
    if (!state.startsWith(`complete ${url}`)) throw new Error(`the page did not load: ${state || problem}`);
  };
  return {
    evaluate,
    async install() {},
    async open(url) {
      // Opening the tab straight at the address sometimes leaves it blank, so open it and then go there.
      const { targetId } = await cdp.send('Target.createTarget', { url: 'about:blank' });
      const went = await cdp.send('Page.navigate', { url }, { sessionId: await attach(targetId) });
      if (went.errorText) throw new Error(`could not open ${url}: ${went.errorText}`);
      await loaded(targetId, url);
      return targetId;
    },
    async popup() {
      const found = await until(
        async () => (await cdp.send('Target.getTargets')).targetInfos.find((t) => t.url === `chrome-extension://${CHROME_ID}/popup.html`),
        Boolean,
      );
      return found && found.targetId;
    },
    async reload(targetId) {
      const url = await evaluate(targetId, 'location.href');
      await evaluate(targetId, 'window.stale = true');
      await cdp.send('Page.reload', {}, { sessionId: await attach(targetId) });
      await until(() => evaluate(targetId, 'window.stale === true').catch(() => true), (stale) => stale === false);
      await loaded(targetId, url);
    },
    close() {
      cdp.close();
      child.kill();
    },
  };
}

// ---- the tests
let browser;
// A run that is stopped from outside still closes its browser and removes its folder.
for (const signal of ['SIGINT', 'SIGTERM']) {
  process.on(signal, () => {
    try {
      if (browser) browser.close();
    } catch (error) {
      // nothing more to do
    }
    rmSync(work, { recursive: true, force: true });
    process.exit(130);
  });
}
try {
  trace('starting the browser');
  browser = await (target === 'firefox' ? firefoxDriver() : chromiumDriver());
  trace('installing the extension');
  await browser.install();
  if (process.env.REAL) {
    // One check against YouTube itself, since everything below runs on a stand-in page:
    //   REAL=<video id> node tests/e2e/e2e.mjs firefox
    const id = process.env.REAL;
    const real = await browser.open(`https://www.youtube.com/watch?v=${id}`);
    const row = await until(() => videoRow(id), Boolean, Number(process.env.REAL_WAIT || 90) * 1000);
    const seen = await browser
      .evaluate(
        real,
        `(() => { const v = document.querySelector('#movie_player video'); const p = document.querySelector('#movie_player'); const d = p && typeof p.getVideoData === 'function' ? p.getVideoData() : null; return { at: v && v.currentTime, paused: v && v.paused, length: v && v.duration, player: d && { id: d.video_id, title: d.title, channel: d.author }, page: document.body.innerText.replace(/\\s+/g, ' ').slice(0, 160) }; })()`,
      )
      .catch((error) => ({ error: error.message }));
    check('the real player: a video that played is recorded', Boolean(row), JSON.stringify(seen));
    if (row) {
      check('the real player: title and channel are read', Boolean(row.title) && Boolean(row.channel), `${row.title} | ${row.channel}`);
      check('the real player: the length is read', row.duration > 0, String(row.duration));
      check('the real player: the seconds played are counted', row.watched_seconds > 0, String(row.watched_seconds));
    }
    throw { done: true };
  }
  trace('opening the page');
  const page = await browser.open(`${base}/watch?v=TESTvideo01`);
  const run = async (expression) => {
    trace('run', expression);
    const value = await browser.evaluate(page, expression);
    trace('  ->', JSON.stringify(value));
    return value;
  };
  await run('({ ready: main.readyState, duration: main.duration, error: main.error && main.error.message })');
  const total = (id) => (videoRow(id) || {}).watched_seconds || 0;

  await run('play(0, 20)');
  await sleep(1500);
  check('20 seconds played is not yet a watched video', dump().videos.length === 0, JSON.stringify(dump().videos));

  await run('play(main.currentTime, 14)');
  let first = await until(() => videoRow('TESTvideo01'), Boolean);
  check('30 seconds played records the video', Boolean(first), 'nothing in the library');
  first = first || {};
  check('title and channel come from the player', first.title === 'How transformers work' && first.channel === 'Test Channel', `${first.title} / ${first.channel}`);
  check('the length of the video is recorded', Math.abs((first.duration || 0) - 150) < 1, String(first.duration));
  await until(() => total('TESTvideo01'), (seconds) => seconds >= 33);
  check('the seconds played are counted', total('TESTvideo01') >= 33 && total('TESTvideo01') <= 37, String(total('TESTvideo01')));
  check('the browser is noted', dump().sessions[0].browser === (target === 'firefox' ? 'firefox' : 'chrome'), dump().sessions[0].browser);

  const beforeSeek = total('TESTvideo01');
  await run('play(100, 12)');
  const afterSeek = await until(() => total('TESTvideo01'), (seconds) => seconds > beforeSeek + 10);
  const ranges = (videoRow('TESTvideo01') || {}).watched_ranges || [];
  check('a jump forward is not counted as watching', afterSeek - beforeSeek >= 11 && afterSeek - beforeSeek <= 15, `${beforeSeek} -> ${afterSeek}`);
  // At four times speed a pause can leave a gap of a fraction of a second; that is not a jump.
  const parts = ranges.reduce((kept, [start, end]) => {
    const last = kept[kept.length - 1];
    if (last && start - last[1] < 1) last[1] = end;
    else kept.push([start, end]);
    return kept;
  }, []);
  check('the part before the jump and the part after it are kept apart', parts.length === 2 && parts[0][0] < 1 && Math.abs(parts[1][0] - 100) < 1.5, JSON.stringify(ranges));

  const beforeAdvert = total('TESTvideo01');
  await run('(player.classList.add("ad-showing"), window.advert = true, play(60, 12))');
  await run('(player.classList.remove("ad-showing"), window.advert = false, play(120, 6))');
  const afterAdvert = await until(() => total('TESTvideo01'), (seconds) => seconds > beforeAdvert + 5);
  check('an advert is not counted', afterAdvert - beforeAdvert >= 5 && afterAdvert - beforeAdvert <= 8, `${beforeAdvert} -> ${afterAdvert}`);

  await run('play(0, 34, preview)');
  await sleep(1200);
  check('a hover preview is not a watched video', dump().videos.length === 1, JSON.stringify(dump().videos.map((v) => v.id)));

  await run('load("TESTvideo02").then(() => play(0, 34))');
  const second = await until(() => videoRow('TESTvideo02'), Boolean);
  check('the next video on the same page is recorded separately', Boolean(second) && second.title === 'A second talk' && second.channel === 'Another Channel', JSON.stringify(second));
  check('each viewing is its own session', new Set(dump().sessions.map((s) => s.video_id)).size === 2 && dump().sessions.length === 2, JSON.stringify(dump().sessions.map((s) => s.video_id)));
  check('the first video is unchanged by the second', Math.abs(total('TESTvideo01') - afterAdvert) < 0.5, `${afterAdvert} -> ${total('TESTvideo01')}`);

  const popup = await browser.popup();
  check('the popup opens', Boolean(popup));
  if (popup) {
    await browser.reload(popup);
    const shown = await until(() => browser.evaluate(popup, '({ counts: document.getElementById("counts").textContent, rows: [...document.querySelectorAll("#recent a")].map((a) => a.textContent), problem: document.getElementById("problem").hidden })'), (state) => state.rows.length === 2);
    check('the popup lists what was watched', shown.counts.startsWith('2 videos') && shown.rows[0] === 'A second talk' && shown.problem, JSON.stringify(shown));

    // Other devices: the account's history page now lists three videos watched on a phone and the
    // one played above. Switching the setting off and on reads the page at once.
    const storage = '(globalThis.browser ?? globalThis.chrome).storage.local';
    const readHistory = async () => {
      const asked = historyRequests.length;
      await browser.evaluate(popup, '(document.getElementById("history").click(), true)');
      await sleep(300);
      await browser.evaluate(popup, '(document.getElementById("history").click(), true)');
      await until(() => historyRequests.length, (count) => count > asked);
      return until(() => browser.evaluate(popup, `${storage}.get("historyState").then((stored) => stored.historyState)`), (state) => state && state.at && state.listed > 0);
    };
    check('nothing came from the history before it listed anything', dump().videos.length === 2 && dump().sessions.every((s) => s.source === 'extension'), JSON.stringify(dump().sessions.map((s) => s.source)));
    const measured = videoRow('TESTvideo01');
    historyListed = true;
    const state = await readHistory();
    const phone = await until(() => videoRow('PHONEvideo1'), Boolean);
    check('the history page is asked for with the browser\'s sign-in', /SID=signed-in/.test(historyRequests[historyRequests.length - 1]), JSON.stringify(historyRequests));
    check('a video finished on another device is recorded', Boolean(phone) && phone.title === 'Finished on a phone' && phone.history_seconds === 600 && phone.watched_seconds === 600 && phone.watched_ranges.length === 0, JSON.stringify(phone));
    check('a video only glanced at on another device is not', !videoRow('PHONEvideo2') && state && state.listed === 4 && state.counted === 3, JSON.stringify(state));
    const older = videoRow('PHONEvideo3') || {};
    check('a video from an earlier day keeps its day and how far it got', older.last_watched_day === YESTERDAY && older.history_seconds === 1692, JSON.stringify([YESTERDAY, older.last_watched_day, older.history_seconds]));
    const both = videoRow('TESTvideo01');
    check(
      'a video played here and listed in the history is one video, with its played seconds kept',
      JSON.stringify(both.watched_ranges) === JSON.stringify(measured.watched_ranges) && both.history_seconds === 126 && both.watched_seconds === 126 && both.last_watched_at === measured.last_watched_at,
      JSON.stringify([measured.watched_seconds, both.watched_seconds, both.history_seconds, measured.last_watched_at, both.last_watched_at]),
    );
    const sessionsBefore = dump().sessions.length;
    const again = await readHistory();
    check('reading the history again passes nothing on twice', again && again.passedOn === 0 && again.counted === 3 && dump().sessions.length === sessionsBefore, JSON.stringify(again));

    // Watch Later: the account's list now holds eight videos. Switching the setting off and on
    // reads it at once.
    const readLater = async () => {
      const before = ((await browser.evaluate(popup, `${storage}.get("savedState").then((stored) => stored.savedState || null)`)) || {}).at || 0;
      await sleep(5);
      await browser.evaluate(popup, '(document.getElementById("watch-later").click(), true)');
      await sleep(300);
      await browser.evaluate(popup, '(document.getElementById("watch-later").click(), true)');
      return until(() => browser.evaluate(popup, `${storage}.get("savedState").then((stored) => stored.savedState || null)`), (read) => read && read.at > before, 20000);
    };
    const watchedBefore = dump().videos.length;
    check('nothing came from Watch Later before it listed anything', dump().saved.length === 0 && laterWatchRequests.length === 0, JSON.stringify([dump().saved.length, laterWatchRequests]));
    laterListed = true;
    const later = await readLater();
    check('the Watch Later page is asked for with the browser\'s sign-in', /SID=signed-in/.test(laterRequests[laterRequests.length - 1] || ''), JSON.stringify(laterRequests));
    check(
      'the whole list is read, past its first page',
      Boolean(later) && later.signedIn && later.listed === 8 && later.passedOn === 8 && !later.problem && laterWatchRequests.map((asked) => asked.split(' ')[0]).join() === 'LATERvideo3,LATERvideo5,LATERvideo7',
      JSON.stringify([later, laterWatchRequests]),
    );
    const kept = dump().saved;
    check(
      'saved videos are kept in the list\'s order, apart from the watched ones',
      kept.map((video) => video.id).join() === [1, 2, 3, 4, 5, 6, 7].map((number) => `LATERvideo${number}`).join() && dump().videos.length === watchedBefore,
      JSON.stringify([kept.map((video) => video.id), dump().videos.length, watchedBefore]),
    );
    const [plain, begun, ended] = kept;
    check(
      'a saved video has its title, channel and length, and no viewing',
      Boolean(plain) && plain.title === 'A talk saved for later' && plain.channel === 'Later Channel' && plain.duration === 1800 && plain.watched_seconds === 0 && !plain.last_watched_at && plain.saved_place === 1,
      JSON.stringify(plain),
    );
    check('how far YouTube shows a saved video played is kept', Boolean(ended) && begun.saved_position === 754 && ended.saved_position === 600, JSON.stringify([begun && begun.saved_position, ended && ended.saved_position]));
    const onBoth = videoRow('TESTvideo02') || {};
    check('a video on the list that was played here stays a watched one', onBoth.saved_place === 4 && onBoth.watched_seconds >= 30, JSON.stringify([onBoth.saved_place, onBoth.watched_seconds]));
    const laterAgain = await readLater();
    check(
      'read again the same day, only the list\'s first page is asked for and nothing is passed on twice',
      Boolean(laterAgain) && laterAgain.passedOn === 0 && laterAgain.listed === 3 && laterWatchRequests.length === 3 && dump().saved.length === 7,
      JSON.stringify([laterAgain, laterWatchRequests.length]),
    );
    await browser.reload(popup);
    const counted = await until(() => browser.evaluate(popup, 'document.getElementById("counts").textContent'), (text) => text.includes('Watch Later'));
    check('the popup counts them apart', counted.startsWith(`${watchedBefore} videos · 7 from Watch Later`), counted);

    // Instagram: the account's chat with itself holds two reels, a photo and a note. Switching the
    // setting off and on reads it at once.
    const readInstagram = async () => {
      const before = ((await browser.evaluate(popup, `${storage}.get("instagramState").then((stored) => stored.instagramState || null)`)) || {}).at || 0;
      await sleep(5);
      await browser.evaluate(popup, '(document.getElementById("instagram").click(), true)');
      await sleep(300);
      await browser.evaluate(popup, '(document.getElementById("instagram").click(), true)');
      return until(() => browser.evaluate(popup, `${storage}.get("instagramState").then((stored) => stored.instagramState || null)`), (read) => read && read.at > before && (read.passedOn > 0 || read.problem || !read.signedIn || read.messages > 0), 20000);
    };
    check('nothing came from Instagram before it was signed in', !dump().videos.some((video) => video.id.startsWith('ig:')) && instagramQueries.length === 0, JSON.stringify(instagramQueries));
    instagramListed = true;
    const reels = await readInstagram();
    check(
      'the chat with oneself is found and read to its start, with Instagram\'s origin',
      Boolean(reels) && reels.signedIn && reels.chat && reels.messages === 4 && reels.passedOn === 2 && !reels.problem
        && instagramQueries.map((query) => query.name).join() === 'PolarisDirectInboxQuery,IGDThreadDetailQuery,IGDMessageListOffMsysQuery'
        && instagramQueries.every((query) => query.origin === 'https://www.instagram.com' && query.lsd === 'lsd-test' && query.dtsg === 'NAf-test:1'),
      JSON.stringify([reels, instagramQueries]),
    );
    check('each reel and post is asked about once, and a photo is not kept', instagramMedia.join() === '111,222,333' && !videoRow('ig:TESTphoto01'), JSON.stringify(instagramMedia));
    const sheet = videoRow('ig:TESTreel001') || {};
    check(
      'a reel is kept as seen when it was sent, with its details',
      sheet.title === 'How to fold a fitted sheet' && sheet.channel === 'Tidy Home (@tidyhome)' && sheet.duration === 42.5 && sheet.kind === 'reel'
        && sheet.shared_at === '2026-01-06T18:00:00Z' && sheet.watched_seconds === 0 && sheet.url === 'https://www.instagram.com/reel/TESTreel001/'
        && sheet.media_url === 'https://cdn.invalid/111.mp4',
      JSON.stringify(sheet),
    );
    check('a reel with no caption is named for who posted it', (videoRow('ig:TESTreel002') || {}).title === 'Reel by @cooking', JSON.stringify(videoRow('ig:TESTreel002')));
    const reelsAgain = await readInstagram();
    check(
      'read again, only the newest page is asked for and nothing is passed on twice',
      Boolean(reelsAgain) && reelsAgain.passedOn === 0 && reelsAgain.messages === 2 && instagramMedia.length === 3 && instagramQueries.length === 4
        && dump().sessions.filter((session) => session.source === 'shared').length === 2,
      JSON.stringify([reelsAgain, instagramQueries.length, instagramMedia.length]),
    );
    await browser.reload(popup);
    const countedReels = await until(() => browser.evaluate(popup, 'document.getElementById("counts").textContent'), (text) => text.includes('Instagram'));
    check('the popup counts the reels apart', countedReels.startsWith(`${watchedBefore} videos · 7 from Watch Later · 2 Instagram reels`), countedReels);

    // The helper program goes away: reports wait in the extension and arrive when it is back.
    renameSync(manifestPath, `${manifestPath}.away`);
    await run('load("TESTvideo03").then(() => play(0, 34))');
    await sleep(1500);
    check('nothing is saved while the helper is unreachable', !videoRow('TESTvideo03'));
    await browser.reload(popup);
    const problem = await until(() => browser.evaluate(popup, 'document.getElementById("problem").textContent'), (text) => text.length > 0);
    check('the popup says the helper is not connected', /rewind install/.test(problem), problem);
    renameSync(`${manifestPath}.away`, manifestPath);
    await browser.reload(popup);
    const third = await until(() => videoRow('TESTvideo03'), Boolean);
    check('the waiting report is saved once the helper is back', Boolean(third) && third.watched_seconds >= 30, JSON.stringify(third));

    await browser.evaluate(popup, '(document.getElementById("recording").click(), true)');
    await sleep(400);
    await run('load("TESTvideo04").then(() => play(0, 34))');
    await sleep(1500);
    check('nothing is recorded while recording is switched off', !videoRow('TESTvideo04'));
    await browser.evaluate(popup, '(document.getElementById("recording").click(), document.getElementById("min-seconds").value = 10, document.getElementById("min-seconds").dispatchEvent(new Event("change")), true)');
    await sleep(400);
    await run('play(50, 12)');
    const fourth = await until(() => videoRow('TESTvideo04'), Boolean);
    check('a shorter time to count can be set', Boolean(fourth) && fourth.watched_seconds >= 10 && fourth.watched_seconds < 16, JSON.stringify(fourth && fourth.watched_seconds));

    await browser.reload(popup);
    await until(() => browser.evaluate(popup, 'document.querySelectorAll("#recent button").length'), (count) => count > 0);
    await browser.evaluate(popup, '(document.querySelector("#recent button").click(), true)');
    const gone = await until(() => videoRow('TESTvideo04'), (row) => !row);
    check('a video can be forgotten from the popup', Boolean(fourth) && !gone);
  }
} catch (error) {
  if (!error.done) check('the test ran to the end', false, error.stack || String(error));
} finally {
  if (browser) browser.close();
  server.close();
  await sleep(300);
  if (!process.env.KEEP) rmSync(work, { recursive: true, force: true });
  else console.log(`kept: ${work}`);
}

const failed = results.filter((ok) => !ok).length;
console.log(`\n${results.length - failed} of ${results.length} checks passed (${target})`);
process.exit(failed ? 1 : 0);
