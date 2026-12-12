// Reads the reels the signed-in Instagram account sent to itself: its chat with itself, which
// Instagram's web app loads with three GraphQL queries. Shared by the background script and the
// tests. Only that one chat is read, and only the reels and videos in it are passed on.
(function (root) {
  'use strict';

  const APP_ID = '936619743392459';
  // Instagram's web app names its queries by these numbers. They change now and then: when one
  // stops answering, the reading says so and nothing else is affected.
  const QUERIES = {
    inbox: { name: 'PolarisDirectInboxQuery', doc: '30045970898424867' },
    thread: { name: 'IGDThreadDetailQuery', doc: '29293392310330710' },
    older: { name: 'IGDMessageListOffMsysQuery', doc: '40483612347953686' },
  };
  const PAGE = { __relay_internal__pv__IGDInitialMessagePageCountrelayprovider: 20, __relay_internal__pv__IGDStoryReplyGroupingEnabledrelayprovider: false };
  const SHARED = /^https:\/\/(?:www\.)?instagram\.com\/(?:[\w.]+\/)?(reels?|p)\/([\w-]{5,80})/;

  // What a page of the signed-in web app holds that its queries need.
  function tokens(html) {
    const text = String(html || '');
    const token = (name) => (text.match(new RegExp(`"${name}",\\[\\],\\{"token":"([^"]+)"`)) || [])[1] || '';
    const number = (key) => {
      const found = [...text.matchAll(new RegExp(`"${key}":"(\\d+)"`, 'g'))].map((m) => m[1]).find((value) => value !== '0');
      return found || '';
    };
    // The account's id as the page's own requests send it, and as Instagram's messages name it.
    const viewer = number('actorID') || number('NON_FACEBOOK_USER_ID') || number('USER_ID');
    const page = { dtsg: token('DTSGInitialData'), lsd: token('LSD'), viewer, account: number('viewer_igid') || viewer };
    page.signedIn = Boolean(page.dtsg && page.viewer);
    // The check value Meta's pages send with each request: "2" and the sum of the token's characters.
    page.jazoest = `2${[...page.dtsg].reduce((sum, ch) => sum + ch.charCodeAt(0), 0)}`;
    return page;
  }

  function variables(kind, thread, cursor) {
    if (kind === 'inbox') {
      return {
        device_id_for_iris_subscription: '', __relay_internal__pv__IGDIsProfessionalAccountGKrelayprovider: false,
        __relay_internal__pv__IGDPinnedThreadsRenderEnabledGKrelayprovider: true, __relay_internal__pv__IGDMaxUnreadMessagesCountrelayprovider: 5,
        __relay_internal__pv__IGDThreadListActionsEnabledGKrelayprovider: true,
      };
    }
    if (kind === 'thread') {
      return {
        min_uq_seq_id: null, thread_fbid: thread, __relay_internal__pv__IGDEnableOffMsysChatThemesQErelayprovider: false, ...PAGE,
        __relay_internal__pv__IGDHideSeenWhenReadReceiptsOffGKrelayprovider: false, __relay_internal__pv__IGDSafetyNoticesWebEnabledrelayprovider: true,
      };
    }
    return { after: cursor, before: null, first: 20, last: null, newer_than_message_id: null, older_than_message_id: null, id: thread, ...PAGE };
  }

  // The form a query is posted as, the way the web app posts it.
  function request(page, kind, thread, cursor) {
    const query = QUERIES[kind];
    const vars = variables(kind, thread, cursor);
    if (kind === 'inbox') vars.device_id_for_iris_subscription = randomId();
    return {
      headers: { 'Content-Type': 'application/x-www-form-urlencoded', 'X-IG-App-ID': APP_ID, 'X-FB-LSD': page.lsd, 'X-FB-Friendly-Name': query.name },
      body: new URLSearchParams({
        av: page.viewer, __user: '0', __a: '1', __comet_req: '7', fb_dtsg: page.dtsg, jazoest: page.jazoest, lsd: page.lsd,
        fb_api_caller_class: 'RelayModern', fb_api_req_friendly_name: query.name, server_timestamps: 'true', doc_id: query.doc,
        variables: JSON.stringify(vars),
      }).toString(),
    };
  }

  function randomId() {
    const bytes = new Uint8Array(16);
    (globalThis.crypto || require('node:crypto').webcrypto).getRandomValues(bytes);
    const hex = [...bytes].map((b) => b.toString(16).padStart(2, '0')).join('');
    return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
  }

  // A query's answer. Meta puts "for (;;);" before the ones that are errors.
  function parse(text) {
    let data = null;
    try {
      data = JSON.parse(String(text || '').replace(/^for \(;;\);/, ''));
    } catch (error) {
      return { ok: false, problem: 'Instagram did not answer with data' };
    }
    if (data && data.error) return { ok: false, problem: `Instagram refused the request (${data.errorSummary || data.error})` };
    if (!data || !data.data) return { ok: false, problem: `Instagram answered without data${data && data.errors ? ` (${String((data.errors[0] || {}).message || '').slice(0, 120)})` : ''}` };
    return { ok: true, data: data.data };
  }

  // The chat with nobody but the account itself, from the inbox. Null when there is none.
  function selfThread(data, skip = []) {
    let found = null;
    const walk = (node) => {
      if (found || !node || typeof node !== 'object') return;
      if (Array.isArray(node)) { node.forEach(walk); return; }
      if (typeof node.thread_fbid === 'string' && Array.isArray(node.usersWithoutViewer) && !node.usersWithoutViewer.length && node.is_group !== true && !skip.includes(node.thread_fbid)) {
        found = node.thread_fbid;
        return;
      }
      Object.values(node).forEach(walk);
    };
    walk(data);
    return found;
  }

  // The thread in the answer to the thread query or the older-messages query.
  function threadIn(data) {
    const holder = data && (data.get_slide_thread_nullable || data.fetch__SlideThread);
    return (holder && holder.as_ig_direct_thread) || null;
  }

  // A shared post's address as its kind and code: reels and posts only (a story is gone in a day).
  function sharedCode(url) {
    const match = SHARED.exec(String(url || ''));
    if (!match) return null;
    return { kind: match[1] === 'p' ? 'post' : 'reel', code: match[2] };
  }

  // The messages of one page of the chat, newest first as Instagram sends them, and how to get
  // the page before. Each says who sent it and, for a shared reel or post, which one.
  function messages(thread) {
    const list = [];
    const connection = thread && thread.slide_messages;
    for (const edge of (connection && connection.edges) || []) {
      const node = (edge && edge.node) || {};
      if (!node.message_id) continue;
      const xma = node.content && node.content.xma;
      const shared = xma ? sharedCode(xma.target_url) : null;
      list.push({
        id: String(node.message_id), at: Number(node.timestamp_ms) || 0, sender: String(node.sender_fbid || ''),
        shared, media: shared && xma.target_id ? String(xma.target_id) : '', owner: (xma && xma.header_title_text) || '',
      });
    }
    const info = (connection && connection.page_info) || {};
    return { list, more: Boolean(info.has_next_page), cursor: info.end_cursor || '' };
  }

  // Whether everyone who wrote in these messages is the account itself, as in a chat with oneself.
  function onlyFrom(thread, list) {
    const me = thread && thread.viewer && String(thread.viewer.interop_messaging_user_fbid || '');
    return Boolean(me) && thread.is_group !== true && list.every((message) => message.sender === me);
  }

  const clean = (value) => String(value || '').replace(/\s+/g, ' ').trim();

  // What Rewind keeps of a reel, from Instagram's own entry for it. Null when it is not a video.
  function details(item) {
    if (!item || item.media_type !== 2 || !Array.isArray(item.video_versions) || !item.video_versions.length) return null;
    // The smallest file: the words are the same in every size.
    const smallest = [...item.video_versions].sort((a, b) => (a.width || 0) * (a.height || 0) - (b.width || 0) * (b.height || 0))[0];
    const user = item.user || {};
    const caption = item.caption && typeof item.caption.text === 'string' ? item.caption.text.trim() : '';
    const firstLine = clean(caption.split('\n').find((line) => clean(line.replace(/[#@][\w.]+/g, ''))) || '').replace(/\s*(#[\w.]+\s*)+$/, '');
    const handle = user.username ? `@${user.username}` : '';
    const music = (item.clips_metadata && item.clips_metadata.music_info && item.clips_metadata.music_info.music_asset_info) || null;
    const lines = [];
    if (caption) lines.push(caption);
    if (music && music.title) lines.push(`Audio: ${clean(music.title)}${music.display_artist ? ` by ${clean(music.display_artist)}` : ''}`);
    return {
      title: firstLine.length > 100 ? `${firstLine.slice(0, 97).trimEnd()}…` : firstLine || `${item.product_type === 'clips' ? 'Reel' : 'Video'} by ${handle || 'someone on Instagram'}`,
      channel: user.full_name && handle ? `${clean(user.full_name)} (${handle})` : handle || clean(user.full_name),
      duration: Number(item.video_duration) > 0 ? Number(item.video_duration) : null,
      description: lines.join('\n\n'),
      mediaUrl: typeof smallest.url === 'string' ? smallest.url : '',
    };
  }

  // The record for the helper: one message that shared a reel, with the reel's details.
  function op(message, reel) {
    return {
      type: 'share',
      video: { id: `ig:${message.shared.code}`, title: reel.title, channel: reel.channel, duration: reel.duration, description: reel.description },
      at: message.at, message_id: message.id, media_url: reel.mediaUrl,
    };
  }

  const api = { APP_ID, QUERIES, tokens, request, parse, selfThread, threadIn, sharedCode, messages, onlyFrom, details, op };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.WatchedInstagram = api;
})(typeof globalThis !== 'undefined' ? globalThis : this);
