// Passes what the content scripts report to the native host (the `rewind` program), and keeps
// reports in a queue while the host cannot be reached. It also reads YouTube's own history page
// now and then, for videos watched on other devices.
'use strict';

// Chrome runs this file as a service worker, which loads its helpers itself; Firefox lists them
// in the manifest.
if (typeof importScripts === 'function') importScripts('lib/ranges.js', 'lib/history.js');

const api = globalThis.browser ?? globalThis.chrome;
const History = globalThis.WatchedHistory;
const HOST = 'rewind_host';
const QUEUE_LIMIT = 500;
const HISTORY_ALARM = 'history';
const HISTORY_EVERY_MINUTES = 60;
const HISTORY_REMEMBER_DAYS = 120;
let historyUrl = 'https://www.youtube.com/feed/history';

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

// Videos watched on a phone, a TV or another computer never pass through this browser, but the
// signed-in account's history page lists them. A video there counts by the same rule as one played
// here, applied to how far it got.
async function importHistory() {
  const stored = await api.storage.local.get(['paused', 'history', 'minSeconds', 'historySent']);
  if (stored.paused || stored.history === false) return null;
  const state = { at: Date.now(), signedIn: false, listed: 0, counted: 0, passedOn: 0, problem: '' };
  try {
    const response = await fetch(historyUrl, { credentials: 'include', cache: 'no-store' });
    if (!response.ok) throw new Error(`YouTube answered ${response.status}`);
    const page = History.parse(await response.text(), new Date());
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

async function scheduleHistory() {
  if (!(await api.alarms.get(HISTORY_ALARM))) {
    await api.alarms.create(HISTORY_ALARM, { delayInMinutes: HISTORY_EVERY_MINUTES, periodInMinutes: HISTORY_EVERY_MINUTES });
  }
}

async function status() {
  const stored = await api.storage.local.get(['paused', 'minSeconds', 'shorts', 'history', 'historyState', 'queue']);
  const result = {
    settings: {
      paused: Boolean(stored.paused), minSeconds: stored.minSeconds || 30, shorts: Boolean(stored.shorts),
      history: stored.history !== false,
    },
    history: stored.historyState || null,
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
});

// The history page is read when the extension is added, when the browser starts, once an hour
// while it is open, and when the setting is switched on.
api.runtime.onInstalled.addListener(() => inOrder(importHistory));
api.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name !== HISTORY_ALARM) return;
  inOrder(importHistory);
  // Wakes the helper even when nothing new was watched, so a transcript that failed is tried again.
  inOrder(() => native({ type: 'wake' }).catch(() => {}));
});
api.storage.onChanged.addListener((changes, area) => {
  if (area === 'local' && changes.history && changes.history.newValue !== false) inOrder(importHistory);
});
scheduleHistory();
