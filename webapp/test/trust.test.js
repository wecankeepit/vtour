import assert from 'node:assert/strict';
import test from 'node:test';

import { createTrack } from '../src/tour/track.js';
import { createTour, update, jumpTo, view, dragLook } from '../src/tour/controller.js';
import { creditLine } from '../src/tour/droneled.js';

// A stop's panorama whose north is not known (worker2, 2026-11-19: a contributor's aerial photosphere by
// Cloudprint P. C. at the Mourtzinos Tower, recorded heading 0 while the tower is at about 358 in the
// image, not at the computed 59.5): never aimed by a bearing.
function manifest({ trusted = true, asView = false, layout = 'street' } = {}) {
  const S = [0, 10, 20, 30];
  const panos = S.map((s, i) => ({ i, id: `p${i}`, s, lat: 36.9, lon: 22.2 + s * 1e-5, heading: 30, centerHeading: 0, file: `p/${i}.jpg`,
    ...(i === 2 ? { contributor: true, credit: 'Cloudprint P. C.', date: '2022-01' } : {}) }));
  const steps = S.slice(1).map((s1, i) => ({ i, a: i, b: i + 1, s0: S[i], s1, gapM: 10, clip: `c/${i}.mp4` }));
  const st = asView
    ? { i: 0, id: 'st-tower', title: 'Mourtzinos Tower', s: 20, pano: null, viewPano: 2, viewHeading: 59.5, viewPitch: 5, heading: null, narrationS: 2,
      ...(trusted ? {} : { viewHeadingTrusted: false }) }
    : { i: 0, id: 'st-tower', title: 'Mourtzinos Tower', s: 20, pano: 2, heading: 59.5, pitch: 5, narrationS: 2, ...(trusted ? {} : { headingTrusted: false, contributor: true }) };
  return { layout, panos, steps, stops: [st], clip: { frames: 81, fps: 16 } };
}
const settle = (t) => { for (let k = 0; k < 90; k += 1) update(t, 1 / 30); };

test('an untrusted stop panorama opens at its image centre, level; a trusted one turns to the stop as before', () => {
  const tr = createTrack(manifest({ trusted: false }));
  assert.equal(tr.headingTrusted(2), false);
  assert.equal(tr.headingTrusted(1), true);
  const t = createTour(tr);
  jumpTo(t, 20);
  settle(t);
  const v = view(t);
  assert.equal(v.kind, 'pano');
  assert.ok(Math.abs(((v.yaw - 0 + 540) % 360) - 180) < 0.01, `the image's own centre (centerHeading 0), yaw ${v.yaw}`);
  assert.equal(v.pitch, 0, 'level');
  // Trusted: the computed bearing and pitch, as before.
  const t2 = createTour(createTrack(manifest({ trusted: true })));
  jumpTo(t2, 20);
  settle(t2);
  assert.ok(Math.abs(view(t2).yaw - 59.5) < 0.01);
  assert.equal(view(t2).pitch, 5);
});

test('dragging to look around stays at an untrusted panorama', () => {
  const t = createTour(createTrack(manifest({ trusted: false })));
  jumpTo(t, 20);
  settle(t);
  dragLook(t, 25, 3);
  assert.ok(Math.abs(view(t).yaw - 25) < 0.01);
  assert.equal(view(t).pitch, 3);
});

test('a stop\'s viewPano: framed by viewHeading when trusted, at its image centre when viewHeadingTrusted is false', () => {
  const tr = createTrack(manifest({ asView: true, trusted: true, layout: 'drone-led' }));
  assert.equal(tr.stops[0].viewK, 2);
  assert.equal(tr.stops[0].viewHeadingOf, 59.5);
  assert.equal(tr.headingTrusted(2), true);
  const t = createTour(tr);
  jumpTo(t, 20);
  settle(t);
  assert.ok(Math.abs(t.look.yaw - (59.5 - 30)) < 0.01, 'turned by viewHeading from the panorama\'s own heading');
  const tu = createTrack(manifest({ asView: true, trusted: false, layout: 'drone-led' }));
  assert.equal(tu.headingTrusted(2), false);
  const t3 = createTour(tu);
  jumpTo(t3, 20);
  settle(t3);
  assert.ok(Math.abs(t3.look.yaw - (0 - 30)) < 0.01, 'its image centre (centerHeading 0 against heading 30)');
  assert.equal(t3.look.pitch, 0);
});

test('the contributor\'s credit, and spurs matched by the stop id worker2 now writes (the standing point as fallback)', () => {
  assert.equal(creditLine(createTrack(manifest()).panos[2]), '© Cloudprint P. C. · Street View 2022-01');
  const m = manifest({ layout: 'drone-led' });
  m.stops.push({ i: 1, id: 'st-far', title: 'Far', s: 30, pano: 3, narrationS: 2 });
  // The span holds the first stop's s, but its stopId names the second: the id wins.
  m.spurs = [{ s0: 15, s1: 25, stopId: 'st-far', mode: 'foot' }, { s0: 26, s1: 29.9, stopId: 'unknown', mode: 'foot' }];
  const tr = createTrack(m);
  assert.equal(tr.spurs[0].stop.id, 'st-far');
  assert.equal(tr.spurs[1].stop, null, 'no id match and no stop in its span');
  const m2 = manifest({ layout: 'drone-led' });
  m2.spurs = [{ s0: 15, s1: 25, mode: 'foot' }];
  assert.equal(createTrack(m2).spurs[0].stop.id, 'st-tower', 'no stopId: the standing point');
});

test('held at a drone-led stop away from its panorama, the inset can be dragged and zoomed (the drone view follows its look)', () => {
  const m = manifest({ asView: true, trusted: true, layout: 'drone-led' });
  m.stops[0].s = 25; // holds at its own s, 5 m from its panorama (s 20)
  const t = createTour(createTrack(m));
  jumpTo(t, 25);
  for (let k = 0; k < 10; k += 1) update(t, 1 / 30);
  assert.ok(t.dwell, 'held at the stop');
  assert.ok(Math.abs(t.s - 25) < 0.01);
  const y0 = t.look.yaw;
  dragLook(t, -90, 0);
  assert.ok(Math.abs(t.look.yaw - (((y0 - 90 + 540) % 360) - 180)) < 0.01, `${y0} -> ${t.look.yaw}`);
});
