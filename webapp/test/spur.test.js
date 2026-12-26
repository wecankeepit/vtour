import assert from 'node:assert/strict';
import test from 'node:test';

import { createTrack } from '../src/tour/track.js';
import { createTour, update, press, jumpTo, setRideMps, SPUR_MPS } from '../src/tour/controller.js';
import { spurLine } from '../src/tour/droneled.js';
import { candidateReach, routeBuiltLines } from '../src/gen/reach.js';
import { mockRouteBuilt } from '../src/gen/mockRunner.js';

// A drone-led route with a foot spur: the road passes the place at s 500, the route walks out to it
// (standing point s 640, the stop's s) and back to the road (s 780), then rides on.
function manifest() {
  const S = [0, 10, 20, 1000, 1010];
  const panos = S.map((s, i) => ({ i, id: `p${i}`, s, lat: 39.3 + s * 1e-5, lon: -76.6, heading: 0, file: `p/${i}.jpg` }));
  const steps = S.slice(1).map((s1, i) => ({ i, a: i, b: i + 1, s0: S[i], s1, gapM: s1 - S[i], ...(s1 - S[i] > 60 ? { far: true, clip: null } : { clip: `c/${i}.mp4` }) }));
  const stops = [
    { i: 0, title: 'First', s: 10, pano: 1, narrationS: 2, approach: 'road' },
    { i: 1, title: 'The Tower', s: 640, pano: null, narrationS: 2, approach: 'spur', spurM: 140, reachM: 0, standLat: 39.31, standLon: -76.6 },
    { i: 2, title: 'Last', s: 1010, pano: 4, narrationS: 2, approach: 'road' },
  ];
  return { layout: 'drone-led', panos, steps, stops, spurs: [{ s0: 500, s1: 780, stopId: 'st-tower', mode: 'foot' }], clip: { frames: 81, fps: 16 } };
}

test('spurs are read from the manifest and matched to their stop by its standing point', () => {
  const tr = createTrack(manifest());
  assert.equal(tr.spurs.length, 1);
  assert.equal(tr.spurs[0].stop.title, 'The Tower');
  assert.equal(tr.spurAt(499), null);
  assert.equal(tr.spurAt(600).stop.i, 1);
  assert.deepEqual(tr.spurAhead(400, 1).d, 100);
  assert.equal(tr.spurAhead(800, 1), null);
  assert.equal(tr.spurAhead(900, -1).d, 120);
  assert.equal(tr.stops[1].panoS, 640, 'the stop holds at its standing point, the spur\'s far end');
  assert.equal(createTrack({ ...manifest(), spurs: undefined }).spurs.length, 0, 'old tours: none');
});

test('riding a spur: walking pace inside it (slowing to it on the way in), the dwell at its far end, on again', () => {
  const tr = createTrack(manifest());
  const t = createTour(tr);
  jumpTo(t, 20);
  press(t, 'ArrowUp');
  setRideMps(t, 25);
  let maxIn = 0;
  let atEntry = null;
  let arrived = null;
  let left = false;
  for (let k = 0; k < 30 * 600 && !left; k += 1) {
    const ev = update(t, 1 / 30);
    if (tr.spurAt(t.s)) {
      if (atEntry == null) atEntry = Math.abs(t.v);
      maxIn = Math.max(maxIn, Math.abs(t.v));
    }
    const a = ev.find((e) => e.type === 'stopArrive' && e.stop === 1);
    if (a) arrived = t.s;
    if (arrived != null && t.s > 790) left = true;
  }
  assert.equal(SPUR_MPS, 3);
  assert.ok(atEntry <= SPUR_MPS + 0.2, `slowed to walking pace by the spur's start (${atEntry?.toFixed(2)} m/s)`);
  assert.ok(maxIn <= SPUR_MPS + 1e-6, `never faster than walking inside it (${maxIn.toFixed(2)})`);
  assert.equal(arrived, 640, 'the dwell at the spur\'s far end (the stop\'s standing point)');
  assert.ok(left, 'back to the road and on');
});

test('the HUD on a spur: on foot to the stop on the way out, at it, back to the road on the way back (and backwards)', () => {
  const tr = createTrack(manifest());
  assert.equal(spurLine(tr, 400, 1), '', 'off a spur: nothing');
  assert.equal(spurLine(tr, 560, 1), 'on foot to The Tower');
  assert.equal(spurLine(tr, 640, 1), 'on foot at The Tower');
  assert.equal(spurLine(tr, 700, 1), 'back to the road');
  assert.equal(spurLine(tr, 700, -1), 'on foot to The Tower', 'riding backwards the way out is the other half');
  assert.equal(spurLine(tr, 560, -1), 'back to the road');
});

test('a long gap riding a far step never jumps into a spur', () => {
  const tr = createTrack(manifest());
  const t = createTour(tr);
  jumpTo(t, 100);
  press(t, 'ArrowUp');
  setRideMps(t, 10);
  for (let k = 0; k < 30 * 4; k += 1) update(t, 1 / 30);
  update(t, 120);
  assert.ok(t.s <= 500 - 60 + 10 + 1e-6, `stopped short of the spur (${t.s.toFixed(1)})`);
});

test('the suggestion list: the PC\'s honest line, what a large detour adds; before the build the distance off the route', () => {
  assert.deepEqual(candidateReach({ offRouteM: 34.6 }), { where: '35 m off the route', adds: '', warn: false });
  assert.deepEqual(candidateReach({ where: 'a 140 m walk from the road, included', reach: { approach: 'spur' } }),
    { where: 'a 140 m walk from the road, included', adds: '', warn: false });
  assert.deepEqual(candidateReach({ where: 'the tour stops 60 m short: no path closer', reach: { approach: 'short' } }),
    { where: 'the tour stops 60 m short: no path closer', adds: '', warn: true });
  assert.deepEqual(candidateReach({ offRouteM: 1250, detourEstM: 3200, adds: 'adds about 3.2 km' }), { where: '1250 m off the route', adds: 'adds about 3.2 km', warn: true });
  assert.equal(candidateReach({ reach: { adds: 'adds 4.1 km' }, where: 'on the route' }).adds, 'adds 4.1 km');
});

test('the review: the route as built, what the stops added, each stop\'s honest line', () => {
  const rb = { lengthM: 24600, directM: 21200, addedM: 3400, engine: 'graphhopper', orderNote: 'Stops in route order.',
    stops: [{ id: 'c1', where: 'on the route', approach: 'road' }, { id: 'c2', where: 'a 140 m walk from the road, included', approach: 'spur', spurM: 140 },
      { id: 'c3', where: 'the tour stops 60 m short: no path closer', approach: 'short', reachM: 60 }, { id: 'c4', where: 'on the route', adds: 'adds 3.2 km' }] };
  const cands = [{ id: 'c1', title: 'Mill' }, { id: 'c2', title: 'Mourtzinos Tower', titleOriginal: 'Πύργος Μούρτζινου' }, { id: 'c3', title: 'Chapel' }, { id: 'c4', title: 'Castle' }];
  const r = routeBuiltLines(rb, cands);
  assert.equal(r.summary, 'The route: 24.6 km, 3.4 km more than the direct way (21.2 km) to reach the stops');
  assert.equal(r.order, 'Stops in route order.');
  assert.deepEqual(r.stops.map((s) => [s.title, s.where, s.adds, s.warn]), [
    ['Mill', 'on the route', '', false], ['Mourtzinos Tower', 'a 140 m walk from the road, included', '', false],
    ['Chapel', 'the tour stops 60 m short: no path closer', '', true], ['Castle', 'on the route', 'adds 3.2 km', true]]);
  assert.equal(r.stops[1].titleOriginal, 'Πύργος Μούρτζινου');
  assert.equal(routeBuiltLines({ lengthM: 5000, directM: 4990, addedM: 10, stops: [] }).summary, 'The route: 5.0 km, about the direct way');
  assert.equal(routeBuiltLines(null), null, 'an older runner: nothing');
  assert.equal(mockRouteBuilt({ selectedStopIds: ['a', 'b', 'c'], route: { lengthM: 1000 } }).stops[1].approach, 'spur');
});
