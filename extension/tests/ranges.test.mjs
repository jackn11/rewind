// node --test extension/tests/
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { test } from 'node:test';

const Ranges = createRequire(import.meta.url)('../src/lib/ranges.js');

test('playing straight through is one range', () => {
  let ranges = [];
  for (let t = 0; t < 40; t += 0.25) ranges = Ranges.add(ranges, t, t + 0.25);
  assert.deepEqual(ranges, [[0, 40]]);
  assert.equal(Ranges.total(ranges), 40);
});

test('a part played twice counts once', () => {
  let ranges = Ranges.add([], 0, 30);
  ranges = Ranges.add(ranges, 10, 20);
  ranges = Ranges.add(ranges, 25, 45);
  assert.deepEqual(ranges, [[0, 45]]);
});

test('separate parts stay separate and sorted', () => {
  let ranges = Ranges.add([], 100, 130);
  ranges = Ranges.add(ranges, 0, 20);
  ranges = Ranges.add(ranges, 50, 60);
  assert.deepEqual(ranges, [[0, 20], [50, 60], [100, 130]]);
  assert.equal(Ranges.total(ranges), 60);
});

test('a new part that bridges two joins them', () => {
  const ranges = Ranges.add([[0, 20], [50, 60], [100, 130]], 19, 51);
  assert.deepEqual(ranges, [[0, 60], [100, 130]]);
});

test('parts a fraction of a second apart are one', () => {
  assert.deepEqual(Ranges.add([[0, 10]], 10.3, 12), [[0, 12]]);
  assert.deepEqual(Ranges.add([[0, 10]], 11, 12), [[0, 10], [11, 12]]);
});

test('empty and backwards pieces are ignored', () => {
  assert.deepEqual(Ranges.add([[0, 10]], 5, 5), [[0, 10]]);
  assert.deepEqual(Ranges.add([[0, 10]], 8, 3), [[0, 10]]);
  assert.deepEqual(Ranges.add([], -2, 3), []);
});

test('the step that still counts as playing grows with playback speed', () => {
  assert.equal(Ranges.maxStep(1), 2.5);
  assert.equal(Ranges.maxStep(2), 4.5);
  assert.equal(Ranges.maxStep(0.5), 2.5);
  assert.equal(Ranges.maxStep(NaN), 2.5);
});

test('thirty seconds, or nearly all of a shorter video', () => {
  assert.equal(Ranges.needed(30, 600), 30);
  assert.equal(Ranges.needed(30, 19), 19 * 0.9);
  assert.equal(Ranges.needed(30, null), 30);
  assert.equal(Ranges.needed(30, Infinity), 30);
  assert.equal(Ranges.needed(undefined, 600), 30);
  assert.equal(Ranges.needed(10, 600), 10);
});

test('what is reported is rounded to tenths', () => {
  assert.deepEqual(Ranges.rounded([[0.04, 31.26]]), [[0, 31.3]]);
});
