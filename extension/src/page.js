// Runs in the page's own world, where YouTube's player object can be asked what it is playing.
// The content script fires 'rewind:snapshot' on a player element and reads the answer from
// that element's data-rewind-snapshot attribute. Nothing else happens here.
(() => {
  'use strict';

  const number = (value) => (typeof value === 'number' && Number.isFinite(value) && value > 0 ? value : null);

  document.addEventListener(
    'rewind:snapshot',
    (event) => {
      const player = event.target;
      if (!player || !player.dataset) return;
      const snapshot = {};
      try {
        const data = typeof player.getVideoData === 'function' ? player.getVideoData() : null;
        if (data && typeof data.video_id === 'string') {
          snapshot.videoId = data.video_id;
          snapshot.title = typeof data.title === 'string' ? data.title : '';
          snapshot.channel = typeof data.author === 'string' ? data.author : '';
          snapshot.isLive = Boolean(data.isLive);
          snapshot.duration = typeof player.getDuration === 'function' ? number(player.getDuration()) : null;
          snapshot.isAd = typeof player.getAdState === 'function' && player.getAdState() === 1;
        }
      } catch (error) {
        // The player is not ready; the content script falls back to the address bar.
      }
      player.dataset.rewindSnapshot = JSON.stringify(snapshot);
    },
    true,
  );
})();
