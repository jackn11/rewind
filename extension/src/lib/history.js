// Reads YouTube's own watch-history page, which lists what the signed-in account watched on every
// device (phone, TV, other computers). Shared by the background script and the tests.
(function (root) {
  'use strict';

  const Ranges = typeof module !== 'undefined' && module.exports ? require('./ranges.js') : root.WatchedRanges;
  const VIDEO_ID = /^[\w-]{11}$/;
  const MONTHS = ['jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec'];
  const WEEKDAYS = ['sunday', 'monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday'];
  // The progress bar on a thumbnail never shows less than this, so at or under it the bar says nothing.
  const BAR_FLOOR_PERCENT = 10;

  const pad = (number) => String(number).padStart(2, '0');
  const dayOf = (date) => `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;

  // The page's data sits in a script element as "var ytInitialData = {...};".
  function initialData(html) {
    const found = /(?:var\s+ytInitialData|window\[["']ytInitialData["']\])\s*=\s*\{/.exec(html);
    if (!found) return null;
    const start = found.index + found[0].length - 1;
    const end = html.indexOf(';</script>', start);
    if (end < 0) return null;
    try {
      return JSON.parse(html.slice(start, end));
    } catch (error) {
      return null;
    }
  }

  function textOf(node) {
    if (!node) return '';
    if (typeof node === 'string') return node;
    if (typeof node.content === 'string') return node.content;
    if (typeof node.simpleText === 'string') return node.simpleText;
    if (Array.isArray(node.runs)) return node.runs.map((run) => run.text || '').join('');
    return '';
  }

  // Visit every object under `node`. A visitor that returns true keeps the walk out of that object.
  function walk(node, visit) {
    if (!node || typeof node !== 'object') return;
    if (Array.isArray(node)) {
      for (const item of node) walk(item, visit);
      return;
    }
    if (visit(node) === true) return;
    for (const value of Object.values(node)) walk(value, visit);
  }

  // "6:54" or "1:02:03" as seconds.
  function clockSeconds(value) {
    if (typeof value !== 'string' || !/^\d+(:\d{1,2}){1,2}$/.test(value.trim())) return null;
    return value.trim().split(':').reduce((sum, part) => sum * 60 + Number(part), 0);
  }

  // A day heading ("Today", "Yesterday", "Monday", "Dec 2", "Dec 2, 2025") as YYYY-MM-DD.
  // Null when it is none of those, which is the case when YouTube is not shown in English.
  function parseDay(label, now) {
    const value = String(label || '').trim().toLowerCase();
    const back = (days) => dayOf(new Date(now.getFullYear(), now.getMonth(), now.getDate() - days));
    if (value === 'today') return back(0);
    if (value === 'yesterday') return back(1);
    const weekday = WEEKDAYS.indexOf(value);
    if (weekday >= 0) return back((now.getDay() - weekday + 7) % 7 || 7);
    const found = /^([a-z]{3})[a-z]*\.? (\d{1,2})(?:, (\d{4}))?$/.exec(value);
    if (!found || !MONTHS.includes(found[1])) return null;
    const month = MONTHS.indexOf(found[1]);
    const date = Number(found[2]);
    let year = found[3] ? Number(found[3]) : now.getFullYear();
    if (!found[3] && new Date(year, month, date) > now) year -= 1;
    const day = new Date(year, month, date);
    return day.getMonth() === month && day.getDate() === date ? dayOf(day) : null;
  }

  // One video in the list. `position` is where its progress bar is now, in seconds: YouTube keeps
  // one position for a video, so every day it is listed under shows the same one.
  function entryOf(lockup) {
    const id = lockup.contentId;
    if (lockup.contentType !== 'LOCKUP_CONTENT_TYPE_VIDEO' || typeof id !== 'string' || !VIDEO_ID.test(id)) return null;
    const entry = { id, title: '', channel: '', duration: null, position: null, finished: false };
    const meta = lockup.metadata && lockup.metadata.lockupMetadataViewModel;
    if (meta) {
      entry.title = textOf(meta.title);
      const rows = (meta.metadata && meta.metadata.contentMetadataViewModel && meta.metadata.contentMetadataViewModel.metadataRows) || [];
      const first = rows[0] && rows[0].metadataParts && rows[0].metadataParts[0];
      entry.channel = first ? textOf(first.text) : '';
    }
    let percent = null;
    walk(lockup, (node) => {
      const bar = node.thumbnailOverlayProgressBarViewModel;
      if (bar && Number.isFinite(bar.startPercent)) percent = bar.startPercent;
      const badge = node.thumbnailBadgeViewModel;
      if (badge && clockSeconds(badge.text) !== null) entry.duration = clockSeconds(badge.text);
      const watch = node.watchEndpoint;
      if (watch && watch.videoId === id && Number.isFinite(watch.startTimeSeconds)) entry.position = watch.startTimeSeconds;
      return false;
    });
    return withBar(entry, percent);
  }

  // What the progress bar adds to an entry: whether the video was finished, and roughly how far it
  // got when the entry holds no exact position.
  function withBar(entry, percent) {
    entry.finished = percent !== null && percent >= 100;
    if (entry.position === null) {
      if (entry.finished) entry.position = entry.duration;
      else if (percent !== null && percent > BAR_FLOOR_PERCENT && entry.duration) entry.position = Math.round((percent / 100) * entry.duration);
    }
    return entry;
  }

  // Everything the history page lists, newest first: one entry per video per day.
  function parse(html, now) {
    const data = initialData(String(html || ''));
    const page = { signedIn: /"LOGGED_IN":\s*true/.test(html), readable: Boolean(data), entries: [] };
    if (!data) return page;
    const today = dayOf(now);
    const seen = new Set();
    walk(data, (node) => {
      const section = node.itemSectionRenderer;
      if (!section) return false;
      const header = section.header && section.header.itemSectionHeaderRenderer;
      const day = header ? parseDay(textOf(header.title), now) : null;
      walk(section.contents, (inner) => {
        if (!inner.lockupViewModel) return false;
        const entry = entryOf(inner.lockupViewModel);
        if (entry) {
          // A heading that cannot be read: the day the video was first seen in the list stands in.
          entry.day = day || today;
          entry.today = entry.day === today;
          const key = `${entry.id}:${entry.day}`;
          if (!seen.has(key)) {
            seen.add(key);
            page.entries.push(entry);
          }
        }
        return true;
      });
      return true;
    });
    return page;
  }

  // The same rule as for a video played in this browser, applied to how far the video got.
  function counts(entry, minSeconds) {
    if (entry.finished) return true;
    return entry.position !== null && entry.position >= Ranges.needed(minSeconds, entry.duration);
  }

  // What the entry's state was when it was last passed on, so an unchanged entry is passed on once.
  const mark = (entry) => (entry.finished ? 'end' : String(Math.round(entry.position || 0)));

  function op(entry, now) {
    const session = { id: `history:${entry.id}:${entry.day}`, source: 'history', day: entry.day, position: entry.position, finished: entry.finished };
    // Only a video listed under today has a known time: about now. Older days have just the day.
    if (entry.today) {
      session.started_at = now;
      session.updated_at = now;
    }
    return { type: 'watch', video: { id: entry.id, title: entry.title, channel: entry.channel, duration: entry.duration }, session };
  }

  const api = { parse, parseDay, counts, mark, op, clockSeconds, dayOf, initialData, textOf, walk, entryOf, withBar };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.WatchedHistory = api;
})(typeof globalThis !== 'undefined' ? globalThis : this);
