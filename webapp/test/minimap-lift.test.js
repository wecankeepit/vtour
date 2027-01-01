import test from 'node:test';
import assert from 'node:assert/strict';
import { liftOver } from '../src/view/minimap.js';

const rect = (left, top, right, bottom) => ({ left, top, right, bottom });
const stage = rect(0, 0, 844, 390);

test('the map goes up where the corner buttons would lie over it', () => {
  const map = rect(700, 260, 820, 363), buttons = rect(640, 320, 830, 376);
  const lift = liftOver(map, buttons, stage, 16);
  assert.equal(lift, 363 + 16 + 6 - 320);
  assert.equal(liftOver(rect(700, 260 - lift, 820, 363 - lift), buttons, stage, 16), 0);
});

test('it stays where nothing meets: no buttons (a mouse), buttons below or beside it', () => {
  const map = rect(700, 160, 820, 263);
  assert.equal(liftOver(map, rect(0, 0, 0, 0), stage), 0);
  assert.equal(liftOver(map, rect(640, 320, 830, 376), stage, 16), 0);
  assert.equal(liftOver(rect(200, 260, 300, 363), rect(640, 320, 830, 376), stage), 0);
});

test('it never leaves the top of a very low stage', () => {
  const map = rect(700, 30, 820, 180);
  assert.equal(liftOver(map, rect(640, 100, 830, 190), rect(0, 0, 844, 200)), 26);
});
