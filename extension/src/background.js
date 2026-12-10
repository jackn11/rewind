// Passes what the content scripts report to the native host (the `rewind` program), and keeps
// reports in a queue while the host cannot be reached. It also reads two of the signed-in
// account's own pages now and then: the history, for videos watched on other devices, and the
// Watch Later list.
'use strict';

// Chrome runs this file as a service worker, which loads its helpers itself; Firefox lists them
// in the manifest.
if (typeof importScripts === 'function') importScripts('lib/ranges.js', 'lib/history.js', 'lib/saved.js');

const api = globalThis.browser ?? globalThis.chrome;
const History = globalThis.WatchedHistory;
const Saved = globalThis.WatchedSaved;
const HOST = 'rewind_host';
const QUEUE_LIMIT = 500;
const HISTORY_ALARM = 'history';
const HISTORY_EVERY_MINUTES = 60;
const HISTORY_REMEMBER_DAYS = 120;
const SAVED_LIST = 'WL';
const SAVED_REST_EVERY_HOURS = 24;
const SAVED_LOADS_AT_MOST = 80;
const SAVED_PAUSE_MS = 700;
const SAVED_AT_ONCE = 200;
let historyUrl = 'https://www.youtube.com/feed/history';
let savedUrl = `https://www.youtube.com/playlist?list=${SAVED_LIST}`;
let savedWatchUrl = 'https://www.youtube.com/watch';

function browserName() {
  const agent = navigator.userAgent;
  if (agent.includes('Firefox/')) return 'firefox';
  if (agent.includes('Edg/')) return 'edge';
  return 'chrome';
}

function stamp(op) {
  op.client = {
    browser: browserName(),
    extension: api.runtime.getManifest().version,
    tz: Intl.DateTimeFormat().resolvedOptions().timeZone,
  };
  return op;
}

async function native(message) {
  const reply = await api.runtime.sendNativeMessage(HOST, message);
  if (!reply || reply.ok === false) throw new Error((reply && reply.error) || 'the helper program did not answer');
  return reply;
}

// One thing at a time: reports from several tabs must not overwrite each other's queue changes.
let chain = Promise.resolve();
function inOrder(task) {
  chain = chain.then(task, task);
  return chain;
}

async function setProblem(problem) {
  await api.storage.local.set({ problem: problem || '' });
  await api.action.setBadgeText({ text: problem ? '!' : '' });
  if (problem) await api.action.setBadgeBackgroundColor({ color: '#c0392b' });
}

async function loadQueue() {
  const stored = await api.storage.local.get('queue');
  return stored.queue && typeof stored.queue === 'object' ? stored.queue : {};
}

async function sendQueued() {
  const queue = await loadQueue();
  for (const key of Object.keys(queue)) {
    await native(queue[key]);
    delete queue[key];
    await api.storage.local.set({ queue });
  }
}

async function deliver(op) {
  stamp(op);
  try {
    await sendQueued();
    await native(op);
    await setProblem('');
  } catch (error) {
    // A session's newest report holds everything its older ones did, so one per session is kept.
    const queue = await loadQueue();
    queue[op.session ? op.session.id : `${op.type}:${op.video_id}`] = op;
    const keys = Object.keys(queue);
    for (const key of keys.slice(0, Math.max(0, keys.length - QUEUE_LIMIT))) delete queue[key];
    await api.storage.local.set({ queue });
    await setProblem(String((error && error.message) || error));
  }
}

// Several records in one message to the helper. Any that cannot be passed on now wait in the queue.
async function deliverMany(ops) {
  if (!ops.length) return;
  ops.forEach(stamp);
  try {
    await sendQueued();
    await native({ type: 'batch', ops });
    await setProblem('');
  } catch (error) {
    const queue = await loadQueue();
    for (const op of ops) queue[op.session.id] = op;
    const keys = Object.keys(queue);
    for (const key of keys.slice(0, Math.max(0, keys.length - QUEUE_LIMIT))) delete queue[key];
    await api.storage.local.set({ queue });
    await setProblem(String((error && error.message) || error));
  }
}

// A page of the signed-in account, asked for the way the browser itself would, sign-in included.
async function readPage(url) {
  const response = await fetch(url, { credentials: 'include', cache: 'no-store' });
  if (!response.ok) throw new Error(`YouTube answered ${response.status}`);
  return response.text();
}

// Videos watched on a phone, a TV or another computer never pass through this browser, but the
// signed-in account's history page lists them. A video there counts by the same rule as one played
// here, applied to how far it got.
async function importHistory() {
  const stored = await api.storage.local.get(['paused', 'history', 'minSeconds', 'historySent']);
  if (stored.paused || stored.history === false) return null;
  const state = { at: Date.now(), signedIn: false, listed: 0, counted: 0, passedOn: 0, problem: '' };
  try {
    const page = History.parse(await readPage(historyUrl), new Date());
    state.signedIn = page.signedIn;
    state.listed = page.entries.length;
    if (page.signedIn && !page.readable) throw new Error('the history page could not be read');
    if (page.signedIn) {
      const sent = stored.historySent || {};
      const ops = [];
      for (const entry of page.entries) {
        if (!History.counts(entry, stored.minSeconds || 30)) continue;
        state.counted += 1;
        const key = `${entry.id}:${entry.day}`;
        if (sent[key] === History.mark(entry)) continue;
        sent[key] = History.mark(entry);
        ops.push(History.op(entry, Date.now()));
      }
      await deliverMany(ops);
      state.passedOn = ops.length;
      const oldest = History.dayOf(new Date(Date.now() - HISTORY_REMEMBER_DAYS * 86400000));
      for (const key of Object.keys(sent)) if (key.slice(12) < oldest) delete sent[key];
      await api.storage.local.set({ historySent: sent });
    }
  } catch (error) {
    state.problem = String((error && error.message) || error);
  }
  await api.storage.local.set({ historyState: state });
  return state;
}

// Videos saved to Watch Later have not been played, so nothing above sees them. The list's own
// page holds its first hundred entries and is read every hour. The rest of a longer list is read
// once a day from watch pages opened inside the list, each of which shows the entries around its
// video. Nothing is played, and these are plain page loads like any other here.
async function importSaved() {
  const stored = await api.storage.local.get(['paused', 'watchLater', 'savedSent', 'savedState']);
  if (stored.paused || stored.watchLater === false) return null;
  const state = { at: Date.now(), signedIn: false, listed: 0, passedOn: 0, restAt: (stored.savedState || {}).restAt || 0, problem: '' };
  const sent = stored.savedSent || {};
  const listed = new Set();
  // What each page lists goes to the helper at once, so a long list that is cut short keeps what was
  // read. Unlike a viewing, an entry that cannot be passed on now needs no queue: the list still
  // holds it at the next reading.
  const passOn = async (entries) => {
    const changed = [];
    for (const entry of entries) {
      listed.add(entry.id);
      if (sent[entry.id] !== Saved.mark(entry)) changed.push([entry, stamp(Saved.op(entry, state.at, listed.size))]);
    }
    for (let from = 0; from < changed.length; from += SAVED_AT_ONCE) {
      const some = changed.slice(from, from + SAVED_AT_ONCE);
      await native({ type: 'batch', ops: some.map(([, op]) => op) });
      for (const [entry] of some) sent[entry.id] = Saved.mark(entry);
      await api.storage.local.set({ savedSent: sent });
      state.passedOn += some.length;
    }
  };
  try {
    // A helper from before Watch Later would refuse these records, and they would count as passed on.
    const host = await native({ type: 'status', recent: 1 });
    if (!Array.isArray(host.accepts) || !host.accepts.includes('save')) throw new Error('the helper program is older than this extension');
    const page = Saved.parse(await readPage(savedUrl));
    state.signedIn = page.signedIn;
    if (page.signedIn && !page.readable) throw new Error('the Watch Later page could not be read');
    if (page.signedIn) {
      await passOn(page.entries);
      let whole = !page.more;
      if (page.more && page.entries.length && state.at - state.restAt >= SAVED_REST_EVERY_HOURS * 3600000) {
        whole = await readRestOfSaved(page.entries[page.entries.length - 1], listed, passOn);
        // A reading that fails on the way is tried again the next hour, not the next day.
        state.restAt = state.at;
      }
      if (whole) {
        // Only what is on the list needs remembering.
        for (const id of Object.keys(sent)) if (!listed.has(id)) delete sent[id];
        await api.storage.local.set({ savedSent: sent });
      }
    }
  } catch (error) {
    state.problem = String((error && error.message) || error);
  }
  state.listed = listed.size;
  await api.storage.local.set({ savedState: state });
  return state;
}

// The entries after the list's first page. A watch page shows about twenty entries before its
// video and eighty after it, so each load starts from the last entry of the one before. True once
// the end of the list is reached.
async function readRestOfSaved(last, listed, passOn) {
  for (let loads = 0; loads < SAVED_LOADS_AT_MOST; loads += 1) {
    await new Promise((resolve) => setTimeout(resolve, SAVED_PAUSE_MS));
    const panel = Saved.parsePanel(await readPage(`${savedWatchUrl}?v=${last.id}&list=${SAVED_LIST}`), SAVED_LIST);
    if (!panel.readable || !panel.entries.some((entry) => entry.id === last.id)) throw new Error('the rest of the Watch Later list could not be read');
    const fresh = panel.entries.filter((entry) => !listed.has(entry.id));
    if (!fresh.length) return true;
    await passOn(fresh);
    if (panel.total !== null && listed.size >= panel.total) return true;
    last = fresh[fresh.length - 1];
  }
  return false;
}

// One reading at a time: a long list takes a while, and the hourly alarm may come during it.
let readingSaved = null;
function readSaved() {
  if (!readingSaved) readingSaved = importSaved().finally(() => { readingSaved = null; });
  return readingSaved;
}

async function scheduleHistory() {
  if (!(await api.alarms.get(HISTORY_ALARM))) {
    await api.alarms.create(HISTORY_ALARM, { delayInMinutes: HISTORY_EVERY_MINUTES, periodInMinutes: HISTORY_EVERY_MINUTES });
  }
}

async function status() {
  const stored = await api.storage.local.get(['paused', 'minSeconds', 'shorts', 'history', 'watchLater', 'historyState', 'savedState', 'queue']);
  const result = {
    settings: {
      paused: Boolean(stored.paused), minSeconds: stored.minSeconds || 30, shorts: Boolean(stored.shorts),
      history: stored.history !== false, watchLater: stored.watchLater !== false,
    },
    history: stored.historyState || null,
    saved: stored.savedState || null,
    queued: Object.keys(stored.queue || {}).length,
  };
  try {
    result.host = await native({ type: 'status', recent: 5 });
    await inOrder(async () => {
      await sendQueued();
      await setProblem('');
    });
  } catch (error) {
    result.problem = String((error && error.message) || error);
  }
  return result;
}

api.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (!message || typeof message.rewind !== 'string') return false;
  if (message.rewind === 'report' && message.op && message.op.type === 'watch') {
    inOrder(() => deliver(message.op)).then(() => sendResponse({ ok: true }));
    return true;
  }
  if (message.rewind === 'status') {
    status().then(sendResponse);
    return true;
  }
  if (message.rewind === 'forget' && typeof message.videoId === 'string') {
    inOrder(() => native(stamp({ type: 'forget', video_id: message.videoId })))
      .then(() => sendResponse({ ok: true }), (error) => sendResponse({ ok: false, error: String(error.message || error) }));
    return true;
  }
  return false;
});

// Anything left from a time the helper could not be reached goes out when the browser starts.
api.runtime.onStartup.addListener(() => {
  inOrder(async () => {
    try {
      await sendQueued();
      await setProblem('');
    } catch (error) {
      // Still unreachable; the next report tries again.
    }
  });
  inOrder(importHistory);
  readSaved();
});

// The account's pages are read when the extension is added or updated, when the browser starts,
// once an hour while it is open, and when their setting is switched on.
api.runtime.onInstalled.addListener(() => {
  inOrder(importHistory);
  readSaved();
});
api.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name !== HISTORY_ALARM) return;
  inOrder(importHistory);
  readSaved();
  // Wakes the helper even when nothing new was watched, so a transcript that failed is tried again.
  inOrder(() => native({ type: 'wake' }).catch(() => {}));
});
api.storage.onChanged.addListener((changes, area) => {
  if (area !== 'local') return;
  if (changes.history && changes.history.newValue !== false) inOrder(importHistory);
  if (changes.watchLater && changes.watchLater.newValue !== false) readSaved();
});
scheduleHistory();
