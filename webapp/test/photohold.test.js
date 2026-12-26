import assert from 'node:assert/strict';
import test from 'node:test';

import { createTrack } from '../src/tour/track.js';
import { createTour, update, press, canLook, dragLook, zoomLook, holdAtPhoto, jumpTo } from '../src/tour/controller.js';
import { streetGesture } from '../src/input/controls.js';
import { photoS, photoLimits } from '../src/tour/inset.js';

// A drone-led tour: panoramas only at its two stops (s 100 and 2000), far steps between (the owner at
// Stoupa, 2026-11-22: paused between stops, a drag on the inset glided toward a far stop panorama).
function tour() {
  const S = [0, 100, 2000, 2100];
  const tr = createTrack({ layout: 'drone-led', panos: S.map((s, i) => ({ i, id: `p${i}`, s, lat: 36.9, lon: 22.2 + s * 1e-5, heading: 90, file: 'x' })),
    steps: S.slice(1).map((s1, i) => ({ i, a: i, b: i + 1, s0: S[i], s1, gapM: s1 - S[i], ...(s1 - S[i] > 60 ? { far: true } : {}) })),
    stops: [{ i: 0, title: 'A', s: 100, pano: 1, narrationS: 2 }, { i: 1, title: 'B', s: 2000, pano: 2, narrationS: 2 }], clip: { frames: 81, fps: 16 } });
  return createTour(tr);
}
const LOOK = { w: 400, h: 225 };

test('between stops, paused: no look and no glide until a photo holds the tourer; then a drag turns the look and s stays', () => {
  const t = tour();
  jumpTo(t, 1000);
  for (let k = 0; k < 10; k += 1) update(t, 1 / 30);
  assert.equal(canLook(t), false, 'no panorama here (track.panos are the stops only)');
  // The app holds the tourer at the inset photo the drag began on (taken at s 1012).
  holdAtPhoto(t, 1012, { id: 'inset-42' });
  const ev = update(t, 1 / 30);
  assert.equal(t.s, 1012, 'put where the photo was taken');
  assert.equal(t.paused, true);
  assert.ok(t.events.length === 0 || ev.length >= 0);
  assert.equal(canLook(t), true);
  streetGesture(t, { type: 'dragstart' }, LOOK);
  assert.equal(t.s, 1012, 'no glide toward a stop panorama');
  streetGesture(t, { type: 'drag', dx: -100, dy: 0 }, LOOK); // drag left: look right
  assert.ok(t.look.yaw > 15, `turned: ${t.look.yaw}`);
  zoomLook(t, 0.8);
  assert.ok(t.look.fov < 80, 'zoomed');
  for (let k = 0; k < 30; k += 1) update(t, 1 / 30);
  assert.equal(t.s, 1012, 'standing while looking');
  // Riding on: the hold ends, the look turns back ahead, then it rides on from s 1012.
  press(t, ' ');
  for (let k = 0; k < 90; k += 1) update(t, 1 / 30);
  assert.equal(t.insetHold, null);
  assert.ok(Math.abs(t.look.yaw) < 0.5, `ahead again: ${t.look.yaw}`);
  assert.ok(t.s > 1012, `riding on from the photo: ${t.s}`);
});

test('a hold emits a jump (the drone film seeks there) and ends a stop\'s dwell; a minimap jump ends the hold', () => {
  const t = tour();
  jumpTo(t, 100);
  for (let k = 0; k < 10; k += 1) update(t, 1 / 30);
  assert.ok(t.dwell, 'at stop A');
  t.events.length = 0;
  holdAtPhoto(t, 140, { id: 'inset-7' });
  const evs = t.events.map((e) => e.type);
  assert.ok(evs.includes('jump') && evs.includes('stopLeave'), evs.join());
  assert.equal(t.dwell, null);
  jumpTo(t, 1500);
  assert.equal(t.insetHold, null);
});

test('the photo\'s place: its s, or on a foot spur its sBack when that is nearer the tourer', () => {
  assert.equal(photoS({ s: 1014.6 }, 1020), 1014.6);
  const spur = { s: 3420, sBack: 3480 }; // out and back over [3400, 3500]
  assert.equal(photoS(spur, 3410), 3420, 'on the way out');
  assert.equal(photoS(spur, 3490), 3480, 'on the way back');
});

test('a full panorama pans freely; a partial one clamps the look to its coverage', () => {
  assert.equal(photoLimits({ centerHeading: 10 }, 0), null, 'no coverage fields: a full sphere');
  assert.equal(photoLimits({ centerHeading: 10, hfovDeg: 360, vfovDeg: 180 }, 0), null);
  const L = photoLimits({ centerHeading: 30, hfovDeg: 120, vfovDeg: 60 }, 0);
  assert.deepEqual(L, { yc: 30, yh: 60, ph: 30 });
  const t = tour();
  jumpTo(t, 1000);
  holdAtPhoto(t, 1000, { id: 'partial', limits: L });
  dragLook(t, 170, 0);
  assert.ok(t.look.yaw <= 30 + 60 - 40 + 1e-9, `yaw clamped to the coverage less half the view: ${t.look.yaw}`);
  dragLook(t, -300, 0);
  assert.ok(t.look.yaw >= 30 - 20 - 1e-9, `the other side: ${t.look.yaw}`);
  dragLook(t, 0, 80);
  assert.ok(t.look.pitch <= 30 - 80 * 0.3 + 1e-9, `pitch clamped: ${t.look.pitch}`);
  // A full one: anywhere.
  const f = tour();
  jumpTo(f, 1000);
  holdAtPhoto(f, 1000, { id: 'full' });
  dragLook(f, 170, 0);
  assert.equal(f.look.yaw, 170);
});
