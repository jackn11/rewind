'use strict';

const api = globalThis.browser ?? globalThis.chrome;
const $ = (id) => document.getElementById(id);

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
    link.href = `https://www.youtube.com/watch?v=${video.id}`;
    link.target = '_blank';
    link.rel = 'noreferrer';
    link.textContent = video.title;
    link.title = video.channel ? `${video.title} — ${video.channel}` : video.title;
    const amount = document.createElement('span');
    amount.textContent = video.duration ? `${clock(video.watched_seconds)} / ${clock(video.duration)}` : clock(video.watched_seconds);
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
  $('recording').checked = !state.settings.paused;
  $('min-seconds').value = state.settings.minSeconds;
  $('shorts').checked = state.settings.shorts;
  $('history').checked = state.settings.history;
  showProblem(state.problem || '');
  if (state.host) {
    const parts = [`${state.host.videos} video${state.host.videos === 1 ? '' : 's'}`];
    if (state.host.pending) parts.push(`${state.host.pending} waiting for a transcript`);
    if (state.settings.history && state.history && !state.history.signedIn && !state.history.problem) parts.push('sign in to YouTube here for other devices');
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
$('min-seconds').addEventListener('change', (event) => {
  const value = Math.min(3600, Math.max(5, Math.round(Number(event.target.value) || 30)));
  event.target.value = value;
  api.storage.local.set({ minSeconds: value });
});

refresh();
