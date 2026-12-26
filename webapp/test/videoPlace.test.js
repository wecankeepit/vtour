import assert from 'node:assert/strict';
import test from 'node:test';

import { placeWindow, windowSize, streetAnchor, bearingTo, BAR_H, MARGIN, GAP, W_MIN, W_MAX } from '../src/view/videoPlace.js';

const inside = (p, W, H) => p.x >= MARGIN - 0.5 && p.y >= MARGIN - 0.5 && p.x + p.w <= W - MARGIN + 0.5 && p.y + p.h <= H - MARGIN + 0.5;
const covers = (p, pt) => pt.x >= p.x && pt.x <= p.x + p.w && pt.y >= p.y && pt.y <= p.y + p.h;

test('video window size: 42% of the panel, 280..560 px wide, 16:9 over the bar; a compact panel fills its width', () => {
  assert.deepEqual(windowSize(1200, 680), { w: 504, h: 284 + BAR_H, compact: false });
  assert.equal(windowSize(760, 428).w, 319, 'a 760 px panel: about 320 px (was 250)');
  assert.equal(windowSize(600, 400).w, W_MIN, 'floor');
  assert.equal(windowSize(2400, 1400).w, W_MAX, 'ceiling');
  const c = windowSize(388, 223); // side by side in a 794 px window
  assert.equal(c.compact, true);
  assert.ok(c.h <= 223 - 2 * MARGIN && c.w <= 388 - 2 * MARGIN, `fits the small panel: ${JSON.stringify(c)}`);
  const narrow = windowSize(480, 600);
  assert.equal(narrow.compact, true);
  assert.equal(narrow.w, 480 - 2 * MARGIN, 'narrow but tall: the full width');
});

test('video window in frame: above the point with a leader to it; below when there is no room above', () => {
  const W = 960;
  const H = 540;
  const p = placeWindow({ panelW: W, panelH: H, anchor: { x: 480, y: 420 } });
  assert.equal(p.side, 'above');
  assert.ok(inside(p, W, H));
  assert.equal(p.y + p.h, 420 - GAP, 'its bottom edge GAP above the point');
  assert.deepEqual([p.leader.x2, p.leader.y2], [480, 420], 'the leader ends at the point');
  assert.equal(p.leader.y1, p.y + p.h);
  const top = placeWindow({ panelW: W, panelH: H, anchor: { x: 480, y: 60 } });
  assert.equal(top.side, 'below');
  assert.equal(top.y, 60 + GAP);
  assert.ok(inside(top, W, H));
});

test('video window: shifted along its side to stay inside, and never over the figure when another side will do', () => {
  const W = 960;
  const H = 540;
  const corner = placeWindow({ panelW: W, panelH: H, anchor: { x: 20, y: 500 } });
  assert.ok(inside(corner, W, H), 'clamped inside');
  assert.ok(!covers(corner, { x: 20, y: 500 }), 'not over the point');
  // The figure up and to the left of the point: above would cover it, so it goes to the right.
  const fig = { x: 380, y: 220, r: 25 };
  const p = placeWindow({ panelW: W, panelH: H, anchor: { x: 480, y: 300 }, avoid: fig });
  assert.equal(p.side, 'right');
  assert.ok(!covers(p, fig));
  assert.ok(inside(p, W, H));
  // No side can avoid a figure right on the point: it still goes somewhere inside, off the point.
  const p2 = placeWindow({ panelW: W, panelH: H, anchor: { x: 480, y: 300 }, avoid: { x: 480, y: 290, r: 40 } });
  assert.ok(inside(p2, W, H) && !covers(p2, { x: 480, y: 300 }));
});

test('video window: a place off the frame or behind the camera pins the window to the nearest edge with a hint, no leader', () => {
  const W = 960;
  const H = 540;
  const right = placeWindow({ panelW: W, panelH: H, anchor: { x: 1400, y: 200 } });
  assert.equal(right.side, 'pinned');
  assert.equal(right.hint, 'right');
  assert.equal(right.x + right.w, W - MARGIN, 'on the right edge');
  assert.equal(right.leader, null);
  const up = placeWindow({ panelW: W, panelH: H, anchor: { x: 500, y: -900 } });
  assert.equal(up.hint, 'up');
  assert.equal(up.y, MARGIN);
  const behind = placeWindow({ panelW: W, panelH: H, anchor: null, behind: true });
  assert.equal(behind.hint, 'behind');
  assert.ok(inside(behind, W, H));
  // No place known (the drone frame not drawn yet): inside, no hint, no leader.
  const none = placeWindow({ panelW: W, panelH: H, anchor: null });
  assert.equal(none.hint, null);
  assert.equal(none.leader, null);
  assert.ok(inside(none, W, H));
  // A compact panel: full width, still inside.
  const small = placeWindow({ panelW: 388, panelH: 223, anchor: { x: 200, y: 180 } });
  assert.ok(inside(small, 388, 223));
  assert.equal(small.compact, true);
});

test('street view anchor: the bearing from the pano to the place, moving as one looks around', () => {
  const { bearing, dist } = bearingTo(39.29, -76.61, 39.2909, -76.61); // 100 m due north
  assert.ok(Math.abs(bearing) < 0.5 || Math.abs(bearing - 360) < 0.5);
  assert.ok(Math.abs(dist - 100) < 1);
  const W = 832;
  const H = 480;
  const ahead = streetAnchor({ yaw: 0, hfov: 80, w: W, h: H, bearing: 0, dist: 100 });
  assert.ok(Math.abs(ahead.x - W / 2) < 1, 'straight ahead: the centre');
  assert.ok(ahead.y > H / 2 && ahead.y < H / 2 + 20, 'its ground just under the horizon');
  const right = streetAnchor({ yaw: 0, hfov: 80, w: W, h: H, bearing: 30, dist: 100 });
  assert.ok(right.x > W / 2 + 150 && right.x < W, 'to the right, in frame');
  const lookRight = streetAnchor({ yaw: 30, hfov: 80, w: W, h: H, bearing: 30, dist: 100 });
  assert.ok(Math.abs(lookRight.x - W / 2) < 1, 'turn to it: it comes to the centre');
  const up = streetAnchor({ yaw: 0, pitch: 10, hfov: 80, w: W, h: H, bearing: 0, dist: 100 });
  assert.ok(up.y > ahead.y + 40, 'looking up: the place goes down the frame');
  const out = streetAnchor({ yaw: 0, hfov: 80, w: W, h: H, bearing: 60, dist: 100 });
  assert.ok(out.x > W, 'off to the right: outside the frame (the window pins right)');
  assert.equal(placeWindow({ panelW: W, panelH: H, anchor: out }).hint, 'right');
  const back = streetAnchor({ yaw: 0, hfov: 80, w: W, h: H, bearing: 180, dist: 100 });
  assert.equal(back.behind, true);
  assert.equal(placeWindow({ panelW: W, panelH: H, anchor: back, behind: back.behind }).hint, 'behind');
});
