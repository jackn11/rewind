// Which seconds of a video were actually played. Shared by the content script and the tests.
(function (root) {
  'use strict';

  const JOIN_GAP = 0.5; // ranges closer than this are one range

  // Add [from, to] to a sorted list of [start, end] pairs and return the merged list.
  function add(ranges, from, to) {
    if (!(to > from) || from < 0) return ranges;
    const out = [];
    let a = from;
    let b = to;
    let placed = false;
    for (const [start, end] of ranges) {
      if (end < a - JOIN_GAP) {
        out.push([start, end]);
      } else if (start > b + JOIN_GAP) {
        if (!placed) {
          out.push([a, b]);
          placed = true;
        }
        out.push([start, end]);
      } else {
        a = Math.min(a, start);
        b = Math.max(b, end);
      }
    }
    if (!placed) out.push([a, b]);
    return out;
  }

  function total(ranges) {
    let sum = 0;
    for (const [start, end] of ranges) sum += end - start;
    return sum;
  }

  // The largest jump in the video's own time between two progress events that still counts as
  // playing. Events come about four times a second, once a second in a background tab.
  function maxStep(playbackRate) {
    const rate = Number.isFinite(playbackRate) && playbackRate > 0 ? playbackRate : 1;
    return 2 * Math.max(1, rate) + 0.5;
  }

  // Seconds that must be played before a video counts as watched: `minSeconds`, or nearly all
  // of a video that is shorter than that.
  function needed(minSeconds, duration) {
    const min = Number.isFinite(minSeconds) && minSeconds > 0 ? minSeconds : 30;
    if (Number.isFinite(duration) && duration > 0) return Math.min(min, duration * 0.9);
    return min;
  }

  function rounded(ranges) {
    return ranges.map(([start, end]) => [Math.round(start * 10) / 10, Math.round(end * 10) / 10]);
  }

  const api = { add, total, maxStep, needed, rounded };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.WatchedRanges = api;
})(typeof globalThis !== 'undefined' ? globalThis : this);
