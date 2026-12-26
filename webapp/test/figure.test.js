import assert from 'node:assert/strict';
import test from 'node:test';

import { projectPoint } from '../src/tour/project.js';
import {
  FIGURE_SCALE, TRAM_SCALE, cameraOffset, drawFigure, figureGeometry, legSwing, offsetLatLon, routeHeading,
} from '../src/view/figure.js';

// Poses from camera-msfs-chase.csv as flown (Mount Vernon Place to Inner Harbor, 2026-11-11): the chase
// camera 155.88 m behind and 90 m above the tourer, pitched 30 deg down at the tourer's ground point
// (targetLat, targetLon; ground on the ellipsoid = groundMslM - 33.6). Columns: lat, lon,
// altEllipsoidM, headingDeg, pitchDeg, rollDeg, targetLat, targetLon, groundMslM.
const CHASE = [
  [39.2973345, -76.6167384, 92.4, 90.83, -30, 0, 39.2973143, -76.614927, 36.0], // t 30, s 11, heading east
  [39.2967938, -76.6137821, 84.36, 176.14, -30, 0, 39.2953951, -76.6136602, 27.96], // t 133, s 321, south
  [39.2869902, -76.613609, 65.4, 130.6, -30, 0, 39.2860778, -76.6122338, 9.0], // t 600, s 1552, south-east
];
const GEOID = -33.6;
const W = 1280;
const H = 720;
const HFOV = 72.04; // the film's 1360x765 crop of MSFS's 60 deg (vertical) view: engine/chasefilm.py

function chase(row) {
  const [lat, lon, alt, heading, pitch, roll, tLat, tLon, gMsl] = row;
  return { pose: { lat, lon, alt, heading, pitch, roll }, target: { lat: tLat, lon: tLon, g: gMsl + GEOID } };
}

/** drone.js's projector: east, north, up metres from the ground point to frame pixels. */
function projector(pose, t) {
  return (e, n, u) => {
    const q = offsetLatLon(t.lat, t.lon, t.g, e, n, u);
    const p = projectPoint(pose, q.lat, q.lon, q.h, HFOV, W / H);
    return p ? [p.x * W, p.y * H] : null;
  };
}
const travel = (pose) => [Math.sin((pose.heading * Math.PI) / 180), Math.cos((pose.heading * Math.PI) / 180)];

/** A canvas context that records the colour of every fill and stroke. */
function recorder() {
  const log = [];
  const ctx = new Proxy({ log }, {
    get(o, k) {
      if (k in o) return o[k];
      if (k === 'fill') return () => log.push(['fill', o.fillStyle]);
      if (k === 'stroke') return () => log.push(['stroke', o.strokeStyle]);
      if (k === 'createRadialGradient') return () => ({ addColorStop() {} });
      return () => {};
    },
    set(o, k, v) { o[k] = v; return true; },
  });
  return ctx;
}

test('figure: the chase film puts the tourer\'s ground point at the frame centre', () => {
  for (const row of CHASE) {
    const { pose, target } = chase(row);
    const p = projectPoint(pose, target.lat, target.lon, target.g, HFOV, W / H);
    assert.ok(Math.abs(p.x - 0.5) < 0.005 && Math.abs(p.y - 0.5) < 0.005, `centre: ${JSON.stringify(p)}`);
    assert.ok(p.z > 170 && p.z < 190, `about 180 m away: ${p.z}`);
  }
});

test('figure: standing at the centre, upright, 7x life size (about 30 px in the panel), facing the way of travel', () => {
  for (const row of CHASE) {
    const { pose, target } = chase(row);
    const P = projector(pose, target);
    const fwd = travel(pose);
    const feet = P(0, 0, 0);
    assert.ok(Math.abs(feet[0] - W / 2) < 6 && Math.abs(feet[1] - H / 2) < 6, `feet at the centre: ${feet}`);
    const geo = figureGeometry('walk', fwd, 0);
    const head = geo.parts.find((q) => q.kind === 'head');
    assert.ok(Math.abs(head.c[2] - 1.64 * FIGURE_SCALE) < 1e-9, '7x life size');
    const hp = P(...head.c);
    assert.ok(Math.abs(hp[0] - feet[0]) < 1, `upright: head over the feet (${hp[0] - feet[0]} px)`);
    const tall = feet[1] - hp[1];
    // The side-by-side panel is about 780 px wide (778 in the headless check).
    const panel = (tall * 778) / W;
    assert.ok(panel > 25 && panel < 35, `about 30 px in the panel: ${panel.toFixed(1)}`);
    assert.ok(tall > 10 && tall < 60, `${tall.toFixed(1)} px tall in a 1280x720 frame`);
    // Ahead is up the frame (the chase camera looks along travel); its right hand is to the right.
    const ahead = P(fwd[0] * 3, fwd[1] * 3, 0);
    const right = P(fwd[1] * 3, -fwd[0] * 3, 0);
    assert.ok(ahead[1] < feet[1] - 3 && Math.abs(ahead[0] - feet[0]) < 2, `ahead: ${ahead}`);
    assert.ok(right[0] > feet[0] + 10, `right: ${right}`);
  }
});

test('figure: the legs swing with the gait, the right foot forward on a positive swing', () => {
  assert.equal(legSwing(null), 0);
  assert.equal(legSwing({ phase: 0, amp: 0, press: null }), 0, 'standing still');
  assert.ok(Math.abs(legSwing({ phase: Math.PI / 2, amp: 1, press: null }) - 1) < 1e-9);
  assert.ok(Math.abs(legSwing({ phase: 0, amp: 0, press: { f: 0.5, n: 0 } }) - 1) < 1e-9, 'a press: one leg');
  assert.ok(Math.abs(legSwing({ phase: 0, amp: 0, press: { f: 0.5, n: 1 } }) + 1) < 1e-9, 'the next press: the other');
  const fwd = [0, 1]; // north
  const legs = (sw) => figureGeometry('walk', fwd, sw).parts.filter((q) => q.kind === 'limb' && q.colour === 'legs');
  const [l, r] = legs(1).sort((a, b) => a.side - b.side);
  assert.ok(r.b[1] > 0.5 && l.b[1] < -0.5, `right forward, left back: ${r.b[1]} ${l.b[1]}`);
  const [l2, r2] = legs(-1).sort((a, b) => a.side - b.side);
  assert.ok(r2.b[1] < -0.5 && l2.b[1] > 0.5, 'and the other way');
  const [l0, r0] = legs(0).sort((a, b) => a.side - b.side);
  assert.ok(Math.abs(r0.b[1]) < 1e-9 && Math.abs(l0.b[1]) < 1e-9 && r0.b[2] === 0, 'together, on the ground');
});

test('figure: the tram keeps 3x (a city block at 7x), the walker 7x', () => {
  const { pose, target } = chase(CHASE[1]);
  const P = projector(pose, target);
  const f = travel(pose);
  assert.equal(TRAM_SCALE, 3);
  const roof = figureGeometry('ride', f).parts.find((q) => q.colour === 'roof');
  // Roof corners: back left, front left, front right, back right.
  const m = (a, b) => Math.hypot(...a.map((x, k) => x - b[k]));
  assert.ok(Math.abs(m(roof.pts[0], roof.pts[1]) - 5.2 * TRAM_SCALE) < 1e-9, '5.2 m long at TRAM_SCALE');
  const q = roof.pts.map((v) => P(...v));
  const px = (a, b) => (Math.hypot(a[0] - b[0], a[1] - b[1]) * 778) / W;
  // From behind, its length foreshortens (about half) and its width shows in full.
  assert.ok(px(q[0], q[1]) > 12 && px(q[0], q[1]) < 40, `length ${px(q[0], q[1]).toFixed(1)} px in the panel`);
  assert.ok(px(q[1], q[2]) > 10 && px(q[1], q[2]) < 40, `width ${px(q[1], q[2]).toFixed(1)} px in the panel`);
  const head = figureGeometry('walk', f).parts.find((p2) => p2.kind === 'head');
  assert.ok(Math.abs(head.c[2] - 1.64 * FIGURE_SCALE) < 1e-9 && FIGURE_SCALE === 7);
});

test('figure: the tram shows its back, side and roof to the chase camera, not its front', () => {
  const { pose, target } = chase(CHASE[1]);
  const P = projector(pose, target);
  const cam = cameraOffset(pose, target.lat, target.lon, target.g);
  assert.ok(Math.abs(Math.hypot(cam[0], cam[1]) - 155.88) < 1.5 && Math.abs(cam[2] - 90) < 0.5, `chase offset: ${cam}`);
  const ppm = Math.hypot(...[0, 1].map((j) => P(1, 0, 0)[j] - P(0, 0, 0)[j]));
  const ahead = recorder();
  drawFigure(ahead, P, cam, ppm, 'ride', travel(pose), 0);
  const fills = ahead.log.filter((x) => x[0] === 'fill').map((x) => x[1]);
  assert.ok(fills.includes('#f3ead6'), 'the roof');
  assert.ok(!fills.includes('#fff6d8'), 'no headlamps from behind');
  assert.ok(!fills.includes('#eb6e19'), 'no front face from behind');
  // Facing back towards the camera (riding backwards): the front and its lamps show.
  const back = recorder();
  const f = travel(pose);
  drawFigure(back, P, cam, ppm, 'ride', [-f[0], -f[1]], 0);
  const fills2 = back.log.filter((x) => x[0] === 'fill').map((x) => x[1]);
  assert.ok(fills2.includes('#fff6d8') && fills2.includes('#eb6e19'), 'front and lamps');
  // A soft shadow is drawn first, for both figures.
  assert.equal(typeof ahead.log[0][1], 'object', 'the shadow gradient first');
  const walker = recorder();
  drawFigure(walker, P, cam, ppm, 'walk', f, 0.5);
  assert.equal(typeof walker.log[0][1], 'object');
  assert.ok(walker.log.some((x) => x[1] === '#e6b68e'), 'a head');
});

test('figure: route heading along travel, reversed walking back', () => {
  const route = [[0, 39, -76, 2], [100, 39 + 100 / 111195, -76, 2], [200, 39 + 100 / 111195, -76 + 100 / (111195 * Math.cos((39 * Math.PI) / 180)), 2]];
  const n = routeHeading(route, 50, 1);
  assert.ok(Math.abs(n[0]) < 1e-6 && Math.abs(n[1] - 1) < 1e-6, `north: ${n}`);
  const s = routeHeading(route, 50, -1);
  assert.ok(Math.abs(s[1] + 1) < 1e-6, 'south walking back');
  const e = routeHeading(route, 150, 1);
  assert.ok(Math.abs(e[0] - 1) < 1e-3, `east after the corner: ${e}`);
  const end = routeHeading(route, 200, 1);
  assert.ok(Math.abs(Math.hypot(...end) - 1) < 1e-9, 'a unit vector at the route end');
});
