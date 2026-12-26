import assert from 'node:assert/strict';
import test from 'node:test';

import { placeWindow, createFixedPlace, liveLeader, windowSize } from '../src/view/videoPlace.js';

// drone.js asks whether the browser has requestVideoFrameCallback; node has no HTMLVideoElement.
globalThis.HTMLVideoElement ??= class {};
const { createDronePanel } = await import('../src/view/drone.js');

const R = 6371008.8;
const PLACE = { lat: 39.29, lon: -76.61 };
const offset = (p, e, n) => ({ lat: p.lat + (n / R) * (180 / Math.PI), lon: p.lon + (e / (R * Math.cos((p.lat * Math.PI) / 180))) * (180 / Math.PI) });
// A drone orbiting the place 250 m out and 150 m up, its heading still swinging onto it until t = 10
// (the film settling: the place drifts across the frame, then rests).
const poseAt = (t) => {
  const b = 200 + 6 * Math.min(t, 10); // the drone's bearing from the place
  const c = offset(PLACE, 250 * Math.sin((b * Math.PI) / 180), 250 * Math.cos((b * Math.PI) / 180));
  const swing = 25 * Math.max(0, 1 - t / 10);
  return { t, lat: c.lat, lon: c.lon, alt: 150, heading: (b + 180 + swing) % 360, pitch: -31, roll: 0 };
};
const ROUTE = [[0, 39.289, -76.61, 0], [1000, 39.299, -76.61, 0]];
function panel(w, h) {
  const canvas = { clientWidth: w, clientHeight: h, getContext: () => ({}) };
  const video = { style: {}, currentTime: 0, readyState: 0 };
  return { canvas, video, d: createDronePanel(video, canvas, { sync: { poseAt }, route: ROUTE, hfov: 70 }) };
}
const contains = (r, p) => p.x >= r.x && p.x <= r.x + r.w && p.y >= r.y && p.y <= r.y + r.h;

test('drone rest point: the place through the pose at the given film time, not the film shown now', () => {
  const { d, video } = panel(960, 540);
  const fig = { ...offset(PLACE, -20, 40), s: 100 };
  const a = d.restPoint(10, PLACE, 100, fig);
  video.currentTime = 3; // the film still settling: nothing changes
  const b = d.restPoint(10, PLACE, 100, fig);
  assert.deepEqual(a, b);
  assert.ok(Math.abs(a.anchor.x - 480) < 3, `at rest the drone looks straight at it: ${JSON.stringify(a.anchor)}`);
  assert.ok(a.anchor.y > 0 && a.anchor.y < 540);
  assert.ok(a.avoid && a.avoid.r >= 28, 'the figure, to keep clear of');
  const early = d.restPoint(0, PLACE, 100, fig);
  assert.ok(early.anchor.x < a.anchor.x - 100, 'early in the settle the place is well to one side');
  d.setCentred(true);
  const z = d.restPoint(10, PLACE, 100, fig);
  assert.notDeepEqual(z.anchor, a.anchor, 'the centred zoom: its settled crop');
});

test('kept placement: a settling film never moves the window or switches its side; a resize places it again', () => {
  const W = 960;
  const H = 540;
  const { d } = panel(W, H);
  const fig = { ...offset(PLACE, -20, 40), s: 100 };
  const fixed = createFixedPlace();
  const compute = (w, h) => () => {
    const rest = d.restPoint(10, PLACE, 100, fig);
    const path = [];
    for (let t = 0; t < 10; t += 0.5) path.push(d.restPoint(t, PLACE, 100, fig).anchor);
    return placeWindow({ panelW: w, panelH: h, anchor: rest.anchor, behind: rest.behind, avoid: rest.avoid, path });
  };
  const first = fixed.get(`1|${W}x${H}`, compute(W, H));
  const seen = new Set();
  for (let t = 0; t <= 12; t += 0.25) {
    // Each frame: the same key, the live point where the settling film shows it now.
    const p = fixed.get(`1|${W}x${H}`, compute(W, H));
    seen.add(`${p.x},${p.y},${p.side}`);
    const live = d.restPoint(t, PLACE, 100, fig).anchor;
    const l = liveLeader(p, live, W, H);
    if (l) assert.deepEqual([l.x2, l.y2], [Math.round(live.x), Math.round(live.y)], 'only the dot follows the place');
  }
  assert.equal(seen.size, 1, 'one place, one side, the whole settle');
  assert.ok(!contains(first, d.restPoint(10, PLACE, 100, fig).anchor), 'not over the place at rest');
  for (let t = 0; t < 10; t += 0.5) assert.ok(!contains(first, d.restPoint(t, PLACE, 100, fig).anchor), `not over the place on its way (t ${t})`);
  // A resize: placed again, for the new panel.
  const { d: d2 } = panel(760, 428);
  const again = fixed.get('1|760x428', () => placeWindow({ panelW: 760, panelH: 428, anchor: d2.restPoint(10, PLACE, 100, fig).anchor }));
  assert.notDeepEqual([again.x, again.w], [first.x, first.w]);
  assert.equal(again.w, windowSize(760, 428).w);
  fixed.reset();
  assert.equal(fixed.key, null, 'leaving the stop forgets it');
});

test('kept placement: nothing to place yet (no panel size) tries again next frame', () => {
  const fixed = createFixedPlace();
  assert.equal(fixed.get('k', () => null), null);
  const p = fixed.get('k', () => ({ x: 1 }));
  assert.deepEqual(p, { x: 1 });
  assert.equal(fixed.get('k', () => ({ x: 2 })), p);
});

test('a path the place takes keeps the window off it when a side allows', () => {
  const W = 960;
  const H = 540;
  // The point rests low in the middle; on its way it passes up through where "above" would go.
  const anchor = { x: 480, y: 420 };
  const path = [{ x: 480, y: 250 }, { x: 470, y: 200 }];
  const plain = placeWindow({ panelW: W, panelH: H, anchor });
  assert.equal(plain.side, 'above');
  assert.ok(contains(plain, path[0]), 'centred above: over the path');
  const p = placeWindow({ panelW: W, panelH: H, anchor, path });
  for (const q of path) assert.ok(!contains(p, q), `off the path: ${JSON.stringify(p)}`);
  assert.ok(!contains(p, anchor));
  assert.equal(p.w, plain.w, 'the full size still (sliding was enough)');
});

// The Pagoda at rest, as measured live (a 1529 px screenshot; the drone panel x 766..1525, y 180..605):
// the place's dot at (1062, 381), the walker at (1170, 401). In panel pixels:
const ROT = { panelW: 759, panelH: 425, anchor: { x: 1062 - 766, y: 381 - 180 }, avoid: { x: 1170 - 766, y: 401 - 180, r: 28 } };
const overlaps = (r, c) => {
  const nx = Math.max(r.x, Math.min(c.x, r.x + r.w));
  const ny = Math.max(r.y, Math.min(c.y, r.y + r.h));
  return Math.hypot(c.x - nx, c.y - ny) < c.r;
};
const insidePanel = (p, W, H) => p.x >= 8 && p.y >= 8 && p.x + p.w <= W - 8 && p.y + p.h <= H - 8;

test('the Pagoda at rest: the window slides (and shrinks to the floor size if it must) rather than cover the walker', () => {
  const was = placeWindow({ ...ROT, avoid: null });
  assert.equal(was.side, 'right', 'without the figure: right of the place, as before ...');
  assert.ok(overlaps(was, ROT.avoid), '... which is where the walker is');
  const p = placeWindow(ROT);
  assert.ok(!overlaps(p, ROT.avoid), `clear of the walker: ${JSON.stringify(p)}`);
  assert.ok(!contains(p, ROT.anchor), 'not over the place');
  assert.ok(insidePanel(p, ROT.panelW, ROT.panelH));
  // Above and left do not fit and a centred below covers the walker: nothing at 318 px clears it here,
  // so the floor size, slid to the panel's left edge.
  assert.equal(p.w, 280);
  assert.equal(p.x, 8);
  assert.equal(p.side, 'below', 'below and to the left, where it was measured to fit (x 766..1084, y 395..605 there)');
  assert.ok(Math.hypot(p.leader.x2 - p.leader.x1, p.leader.y2 - p.leader.y1) >= 8, 'a leader one can see');
  assert.ok(p.leader && p.leader.x2 === ROT.anchor.x && p.leader.y2 === ROT.anchor.y, 'the leader still reaches the place');
});

test('a slid placement that clears the figure beats a centred one over it, at full size when it can', () => {
  // Below the point is the only side that fits; the walker sits just under it, centred.
  const W = 960;
  const H = 540;
  const anchor = { x: 480, y: 60 };
  const avoid = { x: 480, y: 200, r: 28 };
  const centred = placeWindow({ panelW: W, panelH: H, anchor });
  assert.equal(centred.side, 'below');
  assert.ok(overlaps(centred, avoid));
  const p = placeWindow({ panelW: W, panelH: H, anchor, avoid });
  assert.equal(p.side, 'below', 'the same side, slid along it');
  assert.equal(p.w, centred.w, 'at full size');
  assert.ok(!overlaps(p, avoid) && !contains(p, anchor) && insidePanel(p, W, H));
  assert.equal(p.y, centred.y, 'the same gap below the point');
});

test('clearing the figure at rest outranks keeping off the path of the orbit', () => {
  // Every place clear of the walker also crosses the path: the walker wins.
  const path = [];
  for (let x = 8; x <= 751; x += 20) for (let y = 8; y <= 417; y += 20) path.push({ x, y });
  const p = placeWindow({ ...ROT, path });
  assert.ok(!overlaps(p, ROT.avoid));
  assert.ok(!contains(p, ROT.anchor));
});

test('live leader: from the kept window to where the place is now; none when it is behind, out of the panel or under the window', () => {
  const p = placeWindow({ panelW: 960, panelH: 540, anchor: { x: 480, y: 420 } });
  assert.equal(p.side, 'above');
  const l = liveLeader(p, { x: 520, y: 430 }, 960, 540);
  assert.deepEqual([l.x2, l.y2, l.y1], [520, 430, p.y + p.h]);
  assert.equal(liveLeader(p, { behind: true }, 960, 540), null);
  assert.equal(liveLeader(p, { x: 1200, y: 300 }, 960, 540), null);
  assert.equal(liveLeader(p, { x: p.x + 20, y: p.y + 20 }, 960, 540), null);
  assert.equal(liveLeader(p, null, 960, 540), null);
});
