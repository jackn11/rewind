// Passes what the content scripts report to the native host (the `rewind` program), and keeps
// reports in a queue while the host cannot be reached. It also reads two of the signed-in
// account's own pages now and then: the history, for videos watched on other devices, and the
// Watch Later list. And it reads the signed-in Instagram account's chat with itself, for the
// reels sent there.
'use strict';

// Chrome runs this file as a service worker, which loads its helpers itself; Firefox lists them
// in the manifest.
if (typeof importScripts === 'function') importScripts('lib/ranges.js', 'lib/history.js', 'lib/saved.js', 'lib/instagram.js');

const api = globalThis.browser ?? globalThis.chrome;
const History = globalThis.WatchedHistory;
const Saved = globalThis.WatchedSaved;
const Instagram = globalThis.WatchedInstagram;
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
let instagramUrl = 'https://www.instagram.com';
const INSTAGRAM_PAGES_AT_MOST = 100;
const INSTAGRAM_REELS_AT_MOST = 60;
const INSTAGRAM_PAUSE_MS = 2000;
const INSTAGRAM_REMEMBER = 5000;
const ORIGIN_RULE = 1;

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
async function readPage(url, site = 'YouTube') {
  const response = await fetch(url, { credentials: 'include', cache: 'no-store' });
  if (!response.ok) throw new Error(`${site} answered ${response.status}`);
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

// Instagram's web app sends its queries from its own pages. A query from here carries the
// extension's own origin, which Instagram turns away, so this rule gives the extension's own
// requests (no tab) to Instagram's query address the origin of Instagram's pages.
async function instagramOrigin() {
  await api.declarativeNetRequest.updateSessionRules({
    removeRuleIds: [ORIGIN_RULE],
    addRules: [{
      id: ORIGIN_RULE, priority: 1,
      action: { type: 'modifyHeaders', requestHeaders: [
        { header: 'Origin', operation: 'set', value: 'https://www.instagram.com' },
        { header: 'Referer', operation: 'set', value: 'https://www.instagram.com/direct/inbox/' },
      ] },
      condition: { urlFilter: `|${instagramUrl}/api/graphql`, tabIds: [-1], requestMethods: ['post'] },
    }],
  });
}

async function instagramQuery(page, kind, thread, cursor) {
  const { headers, body } = Instagram.request(page, kind, thread, cursor);
  const response = await fetch(`${instagramUrl}/api/graphql`, { method: 'POST', credentials: 'include', cache: 'no-store', headers, body });
  if (!response.ok) throw new Error(`Instagram answered ${response.status}`);
  const answer = Instagram.parse(await response.text());
  if (!answer.ok) throw new Error(answer.problem);
  return answer.data;
}

// Instagram's own entry for a reel: its video, length, caption and who posted it.
async function instagramMedia(mediaId) {
  const response = await fetch(`${instagramUrl}/api/v1/media/${encodeURIComponent(mediaId)}/info/`, {
    credentials: 'include', cache: 'no-store', headers: { 'X-IG-App-ID': Instagram.APP_ID, 'X-Requested-With': 'XMLHttpRequest' },
  });
  // A reel that was deleted or made private since: nothing to keep.
  if (response.status === 400 || response.status === 404) return null;
  if (!response.ok) throw new Error(`Instagram answered ${response.status} for a reel`);
  const data = await response.json();
  return Instagram.details(data && data.items && data.items[0]);
}

async function instagramAllowed() {
  const site = new URL(instagramUrl);
  return api.permissions.contains({ origins: [`${site.protocol}//${site.hostname}/*`] }).catch(() => false);
}

// Reels the signed-in Instagram account sent to itself. The chat is read from its newest message
// back to the newest one read before; the first time, and until it is done, it also goes on back
// from where the last reading stopped, a hundred pages at a time. Each reel found waits in a queue
// until its details have been asked for, a few seconds apart, sixty at most in a reading; so a
// reading cut short by an error or the limit loses nothing, and the next one carries on.
//
// Kept between readings: instagramSeen (every message read, by id, with its time),
// instagramQueue (reels found and not yet passed on), instagramReels (reels passed on, for
// asking again when a video link expires), instagramBack (where the walk back stopped: a cursor,
// or null once the start of the chat was reached; absent before the first reading).
async function importInstagram() {
  const stored = await api.storage.local.get(['paused', 'instagram', 'instagramSent', 'instagramSeen', 'instagramQueue', 'instagramReels', 'instagramBack', 'instagramBackFailed', 'instagramThread', 'instagramNotSelf', 'instagramState']);
  if (stored.paused || stored.instagram === false) return null;
  const state = { at: Date.now(), signedIn: false, chat: false, messages: 0, reels: 0, passedOn: 0, whole: false, problem: '' };
  let seen = stored.instagramSeen || {};
  let reels = stored.instagramReels || {};
  let queue = Array.isArray(stored.instagramQueue) ? stored.instagramQueue : [];
  let back = 'instagramBack' in stored ? stored.instagramBack : undefined;
  if (stored.instagramSent) {
    // From 0.1.3 and 0.1.4: what they passed on is known, but not how far back they read.
    for (const [id, mark] of Object.entries(stored.instagramSent)) {
      if (mark && mark.c) { seen[id] = mark.t || 0; reels[id] = mark; }
    }
    await api.storage.local.set({ instagramSeen: seen, instagramReels: reels });
    await api.storage.local.remove('instagramSent');
  }
  const notSelf = Array.isArray(stored.instagramNotSelf) ? stored.instagramNotSelf : [];
  const keep = async () => {
    await api.storage.local.set({ instagramSeen: newest(seen), instagramQueue: queue, instagramReels: newest(reels, 't') });
    // No place to go on from (see below) means the next reading starts again from the newest.
    if (back === undefined) await api.storage.local.remove('instagramBack');
    else await api.storage.local.set({ instagramBack: back });
  };
  try {
    // Until the user agrees to it (see the popup), there is no access to Instagram.
    state.access = await instagramAllowed();
    if (!state.access) return null;
    const host = await native({ type: 'status', recent: 0 });
    if (!Array.isArray(host.accepts) || !host.accepts.includes('share')) throw new Error('the helper program is older than this extension');
    const page = Instagram.tokens(await readPage(`${instagramUrl}/direct/inbox/`, 'Instagram'));
    state.signedIn = page.signedIn;
    if (!page.signedIn) return null;
    await instagramOrigin();
    let thread = stored.instagramThread && stored.instagramThread.viewer === page.account ? stored.instagramThread.id : '';
    if (!thread) thread = Instagram.selfThread(await instagramQuery(page, 'inbox'), notSelf);
    if (!thread) return null; // no chat with oneself yet
    const first = Instagram.threadIn(await instagramQuery(page, 'thread', thread));
    let read = Instagram.messages(first);
    if (!first || !Instagram.onlyFrom(first, read.list)) {
      // Never read again: a chat that only looked like one with oneself.
      await api.storage.local.set({ instagramNotSelf: [...notSelf, thread].slice(-20) });
      await api.storage.local.remove('instagramThread');
      throw new Error('the Instagram chat that was read is not a chat with yourself');
    }
    state.chat = true;
    await api.storage.local.set({ instagramThread: { id: thread, viewer: page.account } });

    // What a page adds: every message it holds is seen, and its reels wait in the queue.
    const take = (list) => {
      for (const message of list) {
        if (message.id in seen) continue;
        seen[message.id] = message.at;
        if (message.shared && message.media) queue.push({ id: message.id, at: message.at, code: message.shared.code, kind: message.shared.kind, media: message.media });
      }
    };
    const older = async (cursor) => {
      // An extension call between pages: it keeps Chrome's service worker awake, and a pause
      // set in the popup meanwhile ends the reading.
      if ((await api.storage.local.get('paused')).paused) throw new Error('paused');
      await new Promise((resolve) => setTimeout(resolve, SAVED_PAUSE_MS));
      const answer = Instagram.threadIn(await instagramQuery(page, 'older', thread, cursor));
      const next = Instagram.messages(answer);
      if (!answer || !Instagram.onlyFrom(first, next.list)) throw new Error('an older page of the Instagram chat could not be read');
      if (next.more && (!next.cursor || next.cursor === cursor)) throw new Error('Instagram gave the same page of the chat twice');
      return next;
    };

    // The newest messages, back to the first one read before. Kept only once it joins up with
    // what was read before, so a reading cut short here leaves no gap.
    let pages = 1;
    const recent = [];
    for (;;) {
      state.messages += read.list.length;
      const joined = back !== undefined && read.list.some((message) => message.id in seen);
      recent.push(...read.list);
      if (joined) break;
      if (!read.more) { back = null; break; }
      if (pages >= INSTAGRAM_PAGES_AT_MOST) {
        // More new messages than one reading takes: the next one goes on from here.
        back = read.cursor;
        break;
      }
      read = await older(read.cursor);
      pages += 1;
    }
    take(recent);
    await keep();
    // Then on back from where the walk stopped before, each page kept as it comes. A place
    // Instagram no longer answers for, three readings in a row, is given up: the next reading
    // starts again from the newest message, skipping what it has seen.
    let resumed = false;
    while (back && pages < INSTAGRAM_PAGES_AT_MOST) {
      try {
        read = await older(back);
      } catch (error) {
        const counts = !resumed && error.message !== 'paused';
        if (counts && (stored.instagramBackFailed || 0) >= 2) back = undefined;
        await keep();
        if (counts) await api.storage.local.set({ instagramBackFailed: back === undefined ? 0 : (stored.instagramBackFailed || 0) + 1 });
        throw error;
      }
      if (!resumed) { resumed = true; await api.storage.local.set({ instagramBackFailed: 0 }); }
      pages += 1;
      state.messages += read.list.length;
      take(read.list);
      back = read.more ? read.cursor : null;
      await keep();
    }

    // Reels whose video link expired before their transcript was made are asked for again.
    const relink = new Set(Array.isArray(host.relink) ? host.relink : []);
    const again = Object.entries(reels).filter(([id, mark]) => mark && mark.c && relink.has(`ig:${mark.c}`) && !queue.some((item) => item.id === id))
      .map(([id, mark]) => ({ id, at: mark.t, code: mark.c, kind: 'reel', media: mark.m }));
    queue.sort((a, b) => b.at - a.at);
    const wanted = [...again, ...queue];
    state.reels = wanted.length;
    let asked = 0;
    for (const item of wanted) {
      if (asked >= INSTAGRAM_REELS_AT_MOST) break;
      if ((await api.storage.local.get('paused')).paused) break;
      if (asked) await new Promise((resolve) => setTimeout(resolve, INSTAGRAM_PAUSE_MS));
      asked += 1;
      const reel = await instagramMedia(item.media);
      if (reel) {
        const message = { id: item.id, at: item.at, sender: '', shared: { kind: item.kind, code: item.code }, media: item.media, owner: '' };
        await native({ type: 'batch', ops: [stamp(Instagram.op(message, reel))] });
        reels[item.id] = { c: item.code, t: item.at, m: item.media };
        state.passedOn += 1;
      }
      // Passed on, or not a video (a photo, or gone): out of the queue either way.
      queue = queue.filter((other) => other.id !== item.id);
      await keep();
    }
    state.whole = back === null && !queue.length;
  } catch (error) {
    const problem = String((error && error.message) || error);
    state.problem = problem === 'paused' ? '' : problem;
  } finally {
    state.queued = queue.length;
    await api.storage.local.set({ instagramState: state });
  }
  return state;
}

// The newest entries of a record kept by message id, at most INSTAGRAM_REMEMBER of them.
function newest(record, field) {
  const entries = Object.entries(record);
  if (entries.length <= INSTAGRAM_REMEMBER) return record;
  const time = ([, value]) => Number(field ? value && value[field] : value) || 0;
  return Object.fromEntries(entries.sort((a, b) => time(b) - time(a)).slice(0, INSTAGRAM_REMEMBER));
}

let readingInstagram = null;
function readInstagram() {
  if (!readingInstagram) readingInstagram = importInstagram().finally(() => { readingInstagram = null; });
  return readingInstagram;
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
  const stored = await api.storage.local.get(['paused', 'minSeconds', 'shorts', 'history', 'watchLater', 'instagram', 'historyState', 'savedState', 'instagramState', 'queue']);
  const result = {
    settings: {
      paused: Boolean(stored.paused), minSeconds: stored.minSeconds || 30, shorts: Boolean(stored.shorts),
      history: stored.history !== false, watchLater: stored.watchLater !== false, instagram: stored.instagram !== false,
    },
    history: stored.historyState || null,
    saved: stored.savedState || null,
    instagram: stored.instagramState || null,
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
  readInstagram();
});

// The account's pages are read when the extension is added or updated, when the browser starts,
// once an hour while it is open, and when their setting is switched on.
api.runtime.onInstalled.addListener(() => {
  inOrder(importHistory);
  readSaved();
  readInstagram();
});
api.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name !== HISTORY_ALARM) return;
  inOrder(importHistory);
  readSaved();
  readInstagram();
  // Wakes the helper even when nothing new was watched, so a transcript that failed is tried again.
  inOrder(() => native({ type: 'wake' }).catch(() => {}));
});
// The user has just agreed to the access Instagram needs.
api.permissions.onAdded.addListener((added) => {
  if ((added.origins || []).some((origin) => origin.includes('instagram.com'))) readInstagram();
});

api.storage.onChanged.addListener((changes, area) => {
  if (area !== 'local') return;
  if (changes.history && changes.history.newValue !== false) inOrder(importHistory);
  if (changes.watchLater && changes.watchLater.newValue !== false) readSaved();
  if (changes.instagram && changes.instagram.newValue !== false) readInstagram();
});
scheduleHistory();
