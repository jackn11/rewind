// Watches the YouTube player on this page and reports each video once enough of it has played.
// Only seconds that really played count: seeking, pauses and adverts are left out.
(() => {
  'use strict';

  const api = globalThis.browser ?? globalThis.chrome;
  const Ranges = globalThis.WatchedRanges;
  const REPORT_EVERY_MS = 60_000;
  const VIDEO_ID = /^[\w-]{11}$/;

  const settings = { paused: false, minSeconds: 30, shorts: false };
  let session = null;
  let alive = true;

  function applySettings(values) {
    if (typeof values.paused === 'boolean') settings.paused = values.paused;
    if (typeof values.shorts === 'boolean') settings.shorts = values.shorts;
    if (Number.isFinite(values.minSeconds) && values.minSeconds > 0) settings.minSeconds = values.minSeconds;
  }

  function stop() {
    alive = false;
    session = null;
    for (const [type, handler] of listeners) document.removeEventListener(type, handler, true);
  }

  // Calls into the extension fail once it has been reloaded or removed; this copy then stops.
  function guard(run) {
    try {
      const result = run();
      if (result && typeof result.catch === 'function') result.catch(() => {});
      return result;
    } catch (error) {
      stop();
      return undefined;
    }
  }

  function playerOf(video) {
    return video.closest('#movie_player, #shorts-player');
  }

  function snapshot(player) {
    try {
      delete player.dataset.rewindSnapshot;
      player.dispatchEvent(new Event('rewind:snapshot', { bubbles: true }));
      const raw = player.dataset.rewindSnapshot;
      return raw ? JSON.parse(raw) : null;
    } catch (error) {
      return null;
    }
  }

  function addressVideoId() {
    const url = new URL(location.href);
    if (url.pathname === '/watch') return url.searchParams.get('v');
    const match = url.pathname.match(/^\/(?:shorts|live|embed|v)\/([\w-]{11})/);
    return match ? match[1] : null;
  }

  function pageTitle() {
    const media = navigator.mediaSession && navigator.mediaSession.metadata;
    if (media && media.title) return { title: media.title, channel: media.artist || '' };
    const title = document.title.replace(/^\(\d+\+?\)\s*/, '').replace(/\s*-\s*YouTube$/, '');
    return { title: title === 'YouTube' ? '' : title, channel: '' };
  }

  function newSession(videoId) {
    const now = Date.now();
    return {
      id: crypto.randomUUID(),
      videoId,
      startedAt: now,
      ranges: [],
      lastTime: null,
      title: '',
      channel: '',
      duration: null,
      kind: 'video',
      isLive: false,
      counted: false,
      dirty: false,
      reportedAt: 0,
    };
  }

  function report(current) {
    if (!alive || !current.counted || !current.dirty) return;
    current.dirty = false;
    current.reportedAt = Date.now();
    const op = {
      type: 'watch',
      video: {
        id: current.videoId,
        title: current.title,
        channel: current.channel,
        duration: current.duration,
        kind: current.kind,
        is_live: current.isLive,
      },
      session: {
        id: current.id,
        started_at: current.startedAt,
        updated_at: Date.now(),
        ranges: Ranges.rounded(current.ranges),
      },
    };
    guard(() => api.runtime.sendMessage({ rewind: 'report', op }));
  }

  function flush() {
    if (session) {
      session.lastTime = null;
      report(session);
    }
  }

  function onProgress(event) {
    const video = event.target;
    if (!alive || !(video instanceof HTMLVideoElement)) return;
    const player = playerOf(video);
    if (!player) return;
    if (settings.paused) {
      if (session) session.lastTime = null;
      return;
    }
    const snap = snapshot(player);
    const advert = (snap && snap.isAd) || player.classList.contains('ad-showing') || player.classList.contains('ad-interrupting');
    if (advert) {
      if (session) session.lastTime = null;
      return;
    }
    const videoId = (snap && snap.videoId) || addressVideoId();
    if (!videoId || !VIDEO_ID.test(videoId)) return;
    const isShort = player.id === 'shorts-player' || location.pathname.startsWith('/shorts/');
    if (isShort && !settings.shorts) return;

    if (!session || session.videoId !== videoId) {
      flush();
      session = newSession(videoId);
    }
    const current = session;
    const isLive = Boolean(snap && snap.isLive) || video.duration === Infinity;
    current.kind = isShort ? 'short' : isLive ? 'live' : 'video';
    current.isLive = isLive;
    const named = snap && snap.title ? snap : pageTitle();
    if (named.title) current.title = named.title;
    if (named.channel) current.channel = named.channel;
    const duration = (snap && snap.duration) || video.duration;
    if (!isLive && Number.isFinite(duration) && duration > 0) current.duration = Math.round(duration * 10) / 10;

    // A played piece runs from the last position seen to this one. A pause still closes the piece
    // that was playing; a seek does not, because the position has already jumped.
    const time = video.currentTime;
    if (current.lastTime !== null && !video.seeking) {
      const step = time - current.lastTime;
      if (step > 0 && step <= Ranges.maxStep(video.playbackRate)) {
        current.ranges = Ranges.add(current.ranges, current.lastTime, time);
        current.dirty = true;
      }
    }
    current.lastTime = video.paused || video.seeking ? null : time;

    if (!current.counted) {
      if (Ranges.total(current.ranges) >= Ranges.needed(settings.minSeconds, current.duration)) {
        current.counted = true;
        report(current);
      }
    } else if (Date.now() - current.reportedAt >= REPORT_EVERY_MS) {
      report(current);
    }
  }

  function onBreak(event) {
    if (session && event.target instanceof HTMLVideoElement && playerOf(event.target)) session.lastTime = null;
  }

  function onStop(event) {
    if (event.target instanceof HTMLVideoElement && playerOf(event.target)) flush();
  }

  // 'playing' and 'seeked' mark where a played piece starts, so its first moments are counted too.
  const listeners = [
    ['timeupdate', onProgress],
    ['playing', onProgress],
    ['seeked', onProgress],
    ['seeking', onBreak],
    ['waiting', onBreak],
    ['emptied', onBreak],
    ['pause', onStop],
    ['ended', onStop],
  ];
  for (const [type, handler] of listeners) document.addEventListener(type, handler, true);
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'hidden' && session) report(session);
  });
  window.addEventListener('pagehide', flush);

  guard(() => api.storage.local.get(['paused', 'minSeconds', 'shorts']).then(applySettings));
  guard(() =>
    api.storage.onChanged.addListener((changes, area) => {
      if (area !== 'local') return;
      const values = {};
      for (const [key, change] of Object.entries(changes)) values[key] = change.newValue;
      applySettings(values);
      if (settings.paused) flush();
    }),
  );
})();
