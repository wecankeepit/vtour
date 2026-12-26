import assert from 'node:assert/strict';
import test from 'node:test';

import { blendAt } from './offline.js';

const panos = [{ s: 100 }, { s: 120 }, { s: 200 }];

test('before, between and after panoramas', () => {
  assert.deepEqual(blendAt(panos, 50).a, 0);
  assert.equal(blendAt(panos, 50).gapM, 50);
  assert.equal(blendAt(panos, 300).a, 2);
  assert.equal(blendAt(panos, 300).gapM, 100);
});

test('crossfade runs around the midpoint and is capped at 60% of the spacing', () => {
  // 100 -> 120: fade 12 m centred on 110.
  assert.equal(blendAt(panos, 103).t, 0);
  assert.equal(blendAt(panos, 110).t, 0.5);
  assert.equal(blendAt(panos, 117).t, 1);
  // 120 -> 200: fade 14 m centred on 160.
  assert.equal(blendAt(panos, 150).t, 0);
  assert.ok(blendAt(panos, 160).t > 0.49 && blendAt(panos, 160).t < 0.51);
  assert.equal(blendAt(panos, 170).t, 1);
  assert.equal(blendAt(panos, 165).a, 1);
  assert.equal(blendAt(panos, 165).b, 2);
});

test('nearest distance flags gaps', () => {
  assert.equal(blendAt(panos, 160).nearestM, 40);
  assert.equal(blendAt(panos, 121).nearestM, 1);
});
