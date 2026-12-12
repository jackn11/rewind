// node --test extension/tests/instagram.test.mjs
// The answers here are built the way Instagram's web app receives them; every account, reel and
// message in them is invented.
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { test } from 'node:test';

const Instagram = createRequire(import.meta.url)('../src/lib/instagram.js');

const ME = '900000000000001';

function page({ actor = '17800000000000001', userId = '0', dtsg = 'NAf-token:12:34', lsd = 'lsd-token' } = {}) {
  return `<script>{"USER_ID":"${userId}"}["DTSGInitialData",[],{"token":"${dtsg}"},1]["LSD",[],{"token":"${lsd}"},2]`
    + `{"actorID":"${actor}","viewer_igid":"12345"}</script>`;
}

function reel(id, code, { at = 1796000000000, sender = ME, owner = 'tidyhome', mediaId = '3000000000000000001' } = {}) {
  return { cursor: `c-${id}`, node: {
    id: `n-${id}`, message_id: id, sender_fbid: sender, timestamp_ms: String(at), text_body: null,
    content: { __typename: 'SlideMessageXMAContent', xma: {
      __typename: 'SlideMessagePortraitXMA', header_title_text: owner, target_id: mediaId,
      target_url: `https://www.instagram.com/reel/${code}/?id=${mediaId}_1&igsh=x`,
      xmaPreviewImage: { preview_image_decoration_type: 'REEL', url: 'https://cdn.test/p.jpg' },
    } },
  } };
}

function text(id, words, sender = ME) {
  return { cursor: `c-${id}`, node: { id: `n-${id}`, message_id: id, sender_fbid: sender, timestamp_ms: '1796000000000', text_body: words, content: { __typename: 'SlideMessageTextContent' } } };
}

function thread(edges, { more = false, viewer = ME, group = false } = {}) {
  return { thread_fbid: ME, is_group: group, viewer: { interop_messaging_user_fbid: viewer },
    slide_messages: { edges, page_info: { end_cursor: more ? 'older' : null, has_next_page: more, has_previous_page: false } } };
}

test('the page gives the tokens its queries need, and a signed-out page none', () => {
  const signedIn = Instagram.tokens(page());
  assert.equal(signedIn.signedIn, true);
  assert.equal(signedIn.viewer, '17800000000000001');
  assert.equal(signedIn.account, '12345');
  assert.equal(signedIn.dtsg, 'NAf-token:12:34');
  assert.equal(signedIn.lsd, 'lsd-token');
  assert.equal(signedIn.jazoest, `2${[...'NAf-token:12:34'].reduce((sum, ch) => sum + ch.charCodeAt(0), 0)}`);
  assert.equal(Instagram.tokens('<html>Log in to Instagram</html>').signedIn, false);
  assert.equal(Instagram.tokens(page({ actor: '0' })).signedIn, false);
});

test('a query is posted as the web app posts it', () => {
  const { headers, body } = Instagram.request(Instagram.tokens(page()), 'older', ME, 'cursor-1');
  const form = new URLSearchParams(body);
  assert.equal(form.get('doc_id'), Instagram.QUERIES.older.doc);
  assert.equal(form.get('fb_api_req_friendly_name'), 'IGDMessageListOffMsysQuery');
  assert.equal(form.get('av'), '17800000000000001');
  assert.deepEqual(JSON.parse(form.get('variables')), {
    after: 'cursor-1', before: null, first: 20, last: null, newer_than_message_id: null, older_than_message_id: null, id: ME,
    __relay_internal__pv__IGDInitialMessagePageCountrelayprovider: 20, __relay_internal__pv__IGDStoryReplyGroupingEnabledrelayprovider: false,
  });
  assert.equal(headers['X-FB-LSD'], 'lsd-token');
  assert.match(JSON.parse(new URLSearchParams(Instagram.request(Instagram.tokens(page()), 'inbox').body).get('variables')).device_id_for_iris_subscription, /^[0-9a-f-]{36}$/);
});

test('an error answer is said in words', () => {
  assert.deepEqual(Instagram.parse('{"data":{"x":1}}'), { ok: true, data: { x: 1 } });
  assert.match(Instagram.parse('for (;;);{"error":1357004,"errorSummary":"Sorry, something went wrong"}').problem, /Sorry, something went wrong/);
  assert.equal(Instagram.parse('<html>').ok, false);
  assert.match(Instagram.parse('{"errors":[{"message":"doc not found"}]}').problem, /doc not found/);
});

test('the chat with oneself is the one with nobody else in it', () => {
  const inbox = { viewer: { threads: { edges: [
    { node: { thread_fbid: '1', is_group: false, usersWithoutViewer: [{ id: 'a friend' }] } },
    { node: { thread_fbid: '2', is_group: true, usersWithoutViewer: [] } },
    { node: { thread_fbid: '3', is_group: false, usersWithoutViewer: [] } },
  ] } } };
  assert.equal(Instagram.selfThread(inbox), '3');
  assert.equal(Instagram.selfThread({ viewer: { threads: { edges: [] } } }), null);
});

test('the reels and posts in a page of the chat, and how to get the page before', () => {
  const answer = { get_slide_thread_nullable: { as_ig_direct_thread: thread([
    reel('m3', 'CodeThree_1', { at: 1796000300000 }),
    text('m2', 'a note to self'),
    { cursor: 'c-m1', node: { message_id: 'm1', sender_fbid: ME, timestamp_ms: '1796000100000', content: { xma: { target_url: 'https://www.instagram.com/p/PostCode1/', target_id: '77' } } } },
    { cursor: 'c-m0', node: { message_id: 'm0', sender_fbid: ME, timestamp_ms: '1796000000000', content: { xma: { target_url: 'https://www.instagram.com/stories/someone/1/' } } } },
  ], { more: true }) } };
  const read = Instagram.messages(Instagram.threadIn(answer));
  assert.equal(read.more, true);
  assert.equal(read.cursor, 'older');
  assert.deepEqual(read.list.map((m) => [m.id, m.shared && m.shared.code, m.media]), [['m3', 'CodeThree_1', '3000000000000000001'], ['m2', null, ''], ['m1', 'PostCode1', '77'], ['m0', null, '']]);
  assert.equal(read.list[0].at, 1796000300000);
  assert.equal(Instagram.onlyFrom(Instagram.threadIn(answer), read.list), true);
  // The older-messages query answers under another name.
  assert.equal(Instagram.threadIn({ fetch__SlideThread: { as_ig_direct_thread: thread([]) } }).thread_fbid, ME);
});

test('a chat where anyone else wrote is not taken for the chat with oneself', () => {
  const someone = thread([reel('m1', 'CodeOne_11'), text('m2', 'hi', '900000000000999')]);
  assert.equal(Instagram.onlyFrom(someone, Instagram.messages(someone).list), false);
  const group = thread([reel('m1', 'CodeOne_11')], { group: true });
  assert.equal(Instagram.onlyFrom(group, Instagram.messages(group).list), false);
});

test('a reel\'s details come from Instagram\'s entry for it; a photo has none', () => {
  const item = {
    media_type: 2, product_type: 'clips', video_duration: 42.5,
    video_versions: [{ width: 720, height: 1280, url: 'https://cdn.test/big.mp4' }, { width: 360, height: 640, url: 'https://cdn.test/small.mp4' }],
    caption: { text: '#tips\nHow to fold a fitted sheet in three moves #home #laundry\n\nMore below' },
    user: { username: 'tidyhome', full_name: 'Tidy Home' },
    clips_metadata: { music_info: { music_asset_info: { title: 'A song', display_artist: 'A singer' } } },
  };
  const reelDetails = Instagram.details(item);
  assert.deepEqual(reelDetails, {
    title: 'How to fold a fitted sheet in three moves', channel: 'Tidy Home (@tidyhome)', duration: 42.5,
    description: '#tips\nHow to fold a fitted sheet in three moves #home #laundry\n\nMore below\n\nAudio: A song by A singer',
    mediaUrl: 'https://cdn.test/small.mp4',
  });
  assert.equal(Instagram.details({ ...item, caption: null, clips_metadata: null }).title, 'Reel by @tidyhome');
  assert.equal(Instagram.details({ media_type: 1, image_versions2: {} }), null);
  assert.equal(Instagram.details(undefined), null);
  const message = Instagram.messages(thread([reel('m9', 'CodeNine_9', { at: 1796000900000 })])).list[0];
  assert.deepEqual(Instagram.op(message, reelDetails), {
    type: 'share', at: 1796000900000, message_id: 'm9', media_url: 'https://cdn.test/small.mp4',
    video: { id: 'ig:CodeNine_9', title: reelDetails.title, channel: reelDetails.channel, duration: 42.5, description: reelDetails.description },
  });
});
