'use strict';

const api = globalThis.browser ?? globalThis.chrome;
const $ = (id) => document.getElementById(id);
// Firefox gives an extension the site access a later version added only when the user agrees,
// so reading Instagram waits for the user to tick its box.
const INSTAGRAM_ACCESS = { origins: ['https://www.instagram.com/*'] };
let instagramAccess = true;

function clock(seconds) {
  const total = Math.max(0, Math.round(seconds || 0));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const rest = String(total % 60).padStart(2, '0');
  return hours ? `${hours}:${String(minutes).padStart(2, '0')}:${rest}` : `${minutes}:${rest}`;
}

function showProblem(problem) {
  const box = $('problem');
  box.hidden = !problem;
  box.textContent = '';
  if (!problem) return;
  const missing = /not found|no such native application|forbidden/i.test(problem);
  box.append(missing ? 'The helper program is not connected. In a terminal, run:' : problem);
  if (missing) {
    const command = document.createElement('code');
    command.textContent = 'rewind install';
    box.append(command);
  }
}

function showRecent(videos) {
  const list = $('recent');
  list.textContent = '';
  for (const video of videos) {
    const item = document.createElement('li');
    const link = document.createElement('a');
    link.href = video.url || `https://www.youtube.com/watch?v=${video.id}`;
    link.target = '_blank';
    link.rel = 'noreferrer';
    link.textContent = video.title;
    link.title = video.channel ? `${video.title} — ${video.channel}` : video.title;
    const amount = document.createElement('span');
    // A reel sent to oneself was seen, but how much of it is not known.
    const watched = video.shared && !video.watched_seconds ? 'sent' : clock(video.watched_seconds);
    amount.textContent = video.duration ? `${watched} / ${clock(video.duration)}` : watched;
    const forget = document.createElement('button');
    forget.textContent = '×';
    forget.title = 'Forget this video';
    forget.addEventListener('click', async () => {
      await api.runtime.sendMessage({ rewind: 'forget', videoId: video.id });
      refresh();
    });
    item.append(link, amount, forget);
    list.append(item);
  }
}

async function refresh() {
  const state = await api.runtime.sendMessage({ rewind: 'status' });
  instagramAccess = await api.permissions.contains(INSTAGRAM_ACCESS).catch(() => false);
  $('recording').checked = !state.settings.paused;
  $('min-seconds').value = state.settings.minSeconds;
  $('shorts').checked = state.settings.shorts;
  $('history').checked = state.settings.history;
  $('watch-later').checked = state.settings.watchLater;
  $('instagram').checked = state.settings.instagram && instagramAccess;
  showProblem(state.problem || '');
  if (state.host) {
    // Videos saved to Watch Later and not watched are counted apart from the watched ones.
    const saved = state.host.saved || 0;
    const reels = state.host.reels || 0;
    const watched = state.host.videos - saved - reels;
    const parts = [`${watched} video${watched === 1 ? '' : 's'}`];
    if (saved) parts.push(`${saved} from Watch Later`);
    if (reels) parts.push(`${reels} Instagram reel${reels === 1 ? '' : 's'}`);
    if (state.host.pending) parts.push(`${state.host.pending} waiting for a transcript`);
    const signedOut = (wanted, read) => wanted && read && !read.signedIn && !read.problem;
    const missing = [signedOut(state.settings.history, state.history) && 'other devices', signedOut(state.settings.watchLater, state.saved) && 'Watch Later'].filter(Boolean);
    if (missing.length) parts.push(`sign in to YouTube here for ${missing.join(' and ')}`);
    // A helper from before Watch Later says nothing of what it accepts.
    if (state.settings.watchLater && !(state.host.accepts || []).includes('save')) parts.push('update the rewind program for Watch Later');
    else if (state.settings.instagram && !(state.host.accepts || []).includes('share')) parts.push('update the rewind program for Instagram');
    if (state.settings.instagram && !instagramAccess) parts.push('tick Instagram to let Rewind read your chat with yourself');
    else if (state.settings.instagram && state.instagram && state.instagram.problem) parts.push(`Instagram: ${state.instagram.problem}`);
    $('counts').textContent = parts.join(' · ');
    showRecent(state.host.recent || []);
  } else {
    $('counts').textContent = state.queued ? `${state.queued} waiting to be saved` : '';
    showRecent([]);
  }
}

$('recording').addEventListener('change', (event) => api.storage.local.set({ paused: !event.target.checked }));
$('shorts').addEventListener('change', (event) => api.storage.local.set({ shorts: event.target.checked }));
$('history').addEventListener('change', (event) => api.storage.local.set({ history: event.target.checked }));
$('watch-later').addEventListener('change', (event) => api.storage.local.set({ watchLater: event.target.checked }));
$('instagram').addEventListener('change', (event) => {
  const on = event.target.checked;
  api.storage.local.set({ instagram: on });
  if (!on || instagramAccess) return;
  // Asked for in the click itself, which is when Firefox allows it. The popup may close while
  // Firefox asks; the extension starts reading as soon as access is given.
  api.permissions.request(INSTAGRAM_ACCESS).then((granted) => {
    instagramAccess = granted;
    if (!granted) refresh();
  }, () => refresh());
});
$('min-seconds').addEventListener('change', (event) => {
  const value = Math.min(3600, Math.max(5, Math.round(Number(event.target.value) || 30)));
  event.target.value = value;
  api.storage.local.set({ minSeconds: value });
});

refresh();
