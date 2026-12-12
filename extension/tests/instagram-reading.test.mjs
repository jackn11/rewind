// The extension's real background script, reading a stand-in Instagram chat over several
// readings: nothing may be lost when a reading is cut short, however long the chat is.
import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

const SRC = fileURLToPath(new URL('../src/', import.meta.url));

// A chat of `total` messages from oneself, newest first; every `reelEvery`th one shares a reel.
function chat({ total, reelEvery, sender = () => 'ME' }) {
  const messages = [];
  for (let i = total - 1; i >= 0; i -= 1) {
    const reel = i % reelEvery === 0;
    messages.push({ node: {
      message_id: `mid.${i}`, sender_fbid: sender(i), timestamp_ms: String(1.7e12 + i * 1000),
      content: reel ? { xma: { target_url: `https://www.instagram.com/reel/CODE${String(i).padStart(5, '0')}/`, target_id: String(1000 + i), header_title_text: 'x' } } : {},
    } });
  }
  return { messages, failMedia: new Set(), sameCursor: false, threads: ['SELF'], graphql: 0, asked: [], threadsRead: [] };
}

function reelsIn(world) {
  return world.messages.filter((m) => m.node.content.xma).map((m) => `ig:${m.node.content.xma.target_url.match(/CODE\d+/)[0]}`);
}

// One reading, with the storage that readings share.
async function reading(world, storage) {
  const ops = [];
  const listen = () => ({ addListener() {} });
  const chrome = {
    runtime: {
      sendNativeMessage: async (host, message) => {
        if (message.type === 'status') return { ok: true, accepts: ['watch', 'forget', 'save', 'share'], relink: [] };
        if (message.type === 'batch') { ops.push(...message.ops); return { ok: true, applied: message.ops.length }; }
        return { ok: true };
      },
      getManifest: () => ({ version: 't' }), onStartup: listen(), onInstalled: listen(), onMessage: listen(),
    },
    storage: {
      local: {
        get: async (keys) => { const out = {}; for (const key of [].concat(keys)) if (key in storage) out[key] = structuredClone(storage[key]); return out; },
        set: async (values) => { for (const [key, value] of Object.entries(values)) storage[key] = structuredClone(value); },
        remove: async (keys) => { for (const key of [].concat(keys)) delete storage[key]; },
      },
      onChanged: listen(),
    },
    alarms: { get: async () => true, create: async () => {}, onAlarm: listen() },
    permissions: { contains: async () => true, onAdded: listen() },
    declarativeNetRequest: { updateSessionRules: async () => {} },
    action: { setBadgeText: async () => {}, setBadgeBackgroundColor: async () => {} },
  };
  const page = (from) => {
    const edges = world.messages.slice(from, from + 20);
    const more = from + 20 < world.messages.length;
    return { viewer: { interop_messaging_user_fbid: 'ME' }, is_group: false, slide_messages: { edges, page_info: { has_next_page: more, end_cursor: more ? String(world.sameCursor ? 20 : from + 20) : null } } };
  };
  const fetch = async (url, init = {}) => {
    const address = String(url);
    if (address.endsWith('/direct/inbox/')) return { ok: true, status: 200, text: async () => '["DTSGInitialData",[],{"token":"T"},1]["LSD",[],{"token":"L"},2]{"actorID":"17","viewer_igid":"42"}' };
    if (address.endsWith('/api/graphql')) {
      world.graphql += 1;
      const form = new URLSearchParams(init.body);
      const name = form.get('fb_api_req_friendly_name');
      const variables = JSON.parse(form.get('variables'));
      let data;
      if (name === 'PolarisDirectInboxQuery') data = { threads: world.threads.map((id) => ({ thread_fbid: id, usersWithoutViewer: [] })) };
      else if (name === 'IGDThreadDetailQuery') { world.threadsRead.push(variables.thread_fbid || variables.id || ''); data = { get_slide_thread_nullable: { as_ig_direct_thread: page(0) } }; }
      else data = { fetch__SlideThread: { as_ig_direct_thread: page(Number(variables.after)) } };
      return { ok: true, status: 200, text: async () => JSON.stringify({ data }) };
    }
    const media = /media\/(\d+)\/info/.exec(address);
    if (media) {
      world.asked.push(media[1]);
      if (world.failMedia.has(media[1])) { world.failMedia.delete(media[1]); return { ok: false, status: 429, json: async () => ({}) }; }
      return { ok: true, status: 200, json: async () => ({ items: [{ media_type: 2, video_versions: [{ url: `https://cdn.test/${media[1]}.mp4` }], user: { username: 'u' } }] }) };
    }
    throw new Error(`unexpected request ${address}`);
  };
  const context = {
    chrome, fetch, navigator: { userAgent: 'Chrome' }, URL, URLSearchParams, console, Intl, Date, Promise, Object, Array, Set, Map, JSON,
    String, Number, Boolean, Math, Error, crypto: globalThis.crypto, Uint8Array, setTimeout: (fn) => setImmediate(fn), structuredClone,
  };
  context.globalThis = context;
  context.importScripts = (...files) => { for (const file of files) vm.runInContext(readFileSync(`${SRC}/${file}`, 'utf8'), context); };
  vm.createContext(context);
  vm.runInContext(readFileSync(`${SRC}/background.js`, 'utf8'), context);
  const state = await context.importInstagram();
  return { state, reels: ops.map((op) => op.video.id) };
}

test('a reading cut short by an error loses no reel', async () => {
  const world = chat({ total: 200, reelEvery: 5 });
  world.failMedia.add(String(1000 + 150)); // the 10th reel asked about
  const storage = {};
  const got = new Set();
  const first = await reading(world, storage);
  assert.match(first.state.problem, /429/);
  first.reels.forEach((id) => got.add(id));
  for (let n = 0; n < 2; n += 1) (await reading(world, storage)).reels.forEach((id) => got.add(id));
  assert.deepEqual([...got].sort(), reelsIn(world).sort());
  const last = await reading(world, storage);
  assert.equal(last.state.whole, true);
  assert.equal(last.reels.length, 0);
});

test('a chat longer than one reading takes is read to its start, and then only its newest page', async () => {
  const world = chat({ total: 2600, reelEvery: 50 });
  const storage = {};
  const got = new Set();
  let state;
  for (let n = 0; n < 3; n += 1) {
    const read = await reading(world, storage);
    read.reels.forEach((id) => got.add(id));
    state = read.state;
  }
  assert.deepEqual([...got].sort(), reelsIn(world).sort());
  assert.equal(state.whole, true);
  world.graphql = 0;
  const after = await reading(world, storage);
  assert.equal(after.reels.length, 0);
  assert.equal(world.graphql, 1);
});

test('new messages are read back to the ones read before', async () => {
  const world = chat({ total: 60, reelEvery: 7 });
  const storage = {};
  await reading(world, storage);
  // Three new messages, one of them a reel.
  for (let i = 60; i < 63; i += 1) {
    world.messages.unshift({ node: { message_id: `mid.${i}`, sender_fbid: 'ME', timestamp_ms: String(1.7e12 + i * 1000),
      content: i === 61 ? { xma: { target_url: 'https://www.instagram.com/someone/reel/NEWREEL1/', target_id: '9999', header_title_text: 'x' } } : {} } });
  }
  world.graphql = 0;
  const read = await reading(world, storage);
  assert.deepEqual(read.reels, ['ig:NEWREEL1']);
  assert.equal(world.graphql, 1);
});

test('what an earlier version passed on is not asked for again', async () => {
  const world = chat({ total: 40, reelEvery: 10 });
  const storage = { instagramSent: { 'mid.30': { c: 'CODE00030', t: 1.7e12 + 30000, m: '1030' }, 'mid.31': 0 } };
  const read = await reading(world, storage);
  assert.deepEqual(read.reels.sort(), ['ig:CODE00000', 'ig:CODE00010', 'ig:CODE00020']);
  assert.ok(!world.asked.includes('1030'));
  assert.equal('instagramSent' in storage, false);
});

test('a chat that turns out to have someone else in it is not read again', async () => {
  const world = chat({ total: 20, reelEvery: 5, sender: (i) => (i === 3 ? 'SOMEONE' : 'ME') });
  world.threads = ['OTHER'];
  const storage = {};
  const first = await reading(world, storage);
  assert.match(first.state.problem, /not a chat with yourself/);
  const second = await reading(world, storage);
  assert.equal(second.state, null); // no chat with oneself is left to read
  assert.equal(world.threadsRead.length, 1);
});

test('a page that does not move on ends the reading instead of reading it again and again', async () => {
  const world = chat({ total: 100, reelEvery: 3 });
  world.sameCursor = true;
  const storage = {};
  const read = await reading(world, storage);
  assert.match(read.state.problem, /same page/);
  assert.equal(new Set(read.reels).size, read.reels.length);
});
