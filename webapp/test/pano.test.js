import assert from 'node:assert/strict';
import test from 'node:test';

import { evictKeys, KEEP } from '../src/view/pano.js';

const E = (size, used, loading = false) => ({ size, used, loading });

test('the panorama cache evicts the least recently used beyond its cap, never one on a sphere or wanted', () => {
  // Eight small panoramas, cap 5: the three oldest go.
  const entries = Array.from({ length: 8 }, (_, i) => [`p${i}:lo`, E('lo', i)]);
  assert.deepEqual(evictKeys(entries, { size: 'lo', max: 5 }), ['p0:lo', 'p1:lo', 'p2:lo']);
  // The oldest is still on the back sphere (a crossfade from it) and the next is shown: the next oldest go instead.
  assert.deepEqual(evictKeys(entries, { size: 'lo', max: 5, inUse: new Set(['p0:lo', 'p1:lo']) }), ['p2:lo', 'p3:lo', 'p4:lo']);
  // Wanted now, or still loading: kept.
  const e2 = entries.map(([k, e]) => [k, k === 'p3:lo' ? { ...e, loading: true } : e]);
  assert.deepEqual(evictKeys(e2, { size: 'lo', max: 5, keep: new Set(['p2:lo']) }), ['p0:lo', 'p1:lo', 'p4:lo']);
  // Other sizes are not counted against this one.
  assert.deepEqual(evictKeys([...entries, ['q:hi', E('hi', -1)]], { size: 'hi', max: 1 }), []);
  assert.ok(KEEP.hi >= 2 && KEEP.lo >= 4, 'room for the one shown and the one faded from');
});
