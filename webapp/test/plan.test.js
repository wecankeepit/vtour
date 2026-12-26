import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';

import { planOf, goPatch, removeStopPatch, hoursText, holdOf, releasePatch, exceededOf, notesLine, approvedUpFront, resolveServerTime, reviewMapData, SERVER_TIME, DRONE_STOP_X, VIDEO_JUDGE_CAP_USD } from '../src/gen/plan.js';
import { mockReview, mockContract, mockRouteBuilt } from '../src/gen/mockRunner.js';

// The runner's one-Go review (worker3's contract, 2026-11-23): today's keys plus stops and plan.
const REVIEW = {
  routeM: 23800, allowance: { used: 1200, freeLeft: 3800, stopAt: 5000 },
  streetview: [{ key: 'full', spacingM: 10, panos: 2400, newLoads: 2400, withinFree: true, overUsd: 0 },
    { key: 'stops', spacingM: null, panos: 17, newLoads: 17, withinFree: true, overUsd: 0, requiresDrone: true }],
  clips: { count: 2399, usd: 119.95, onlyWith: ['full'] },
  drone: { flightMin: 46, usd: 5.47, ratePerHourUsd: 1.15, cruiseMps: 10, mode: 'ride' },
  timeMin: { full: 300, stops: 20, clipsExtra: 1900, droneExtra: 70 },
  stops: [
    { id: 'c3', title: 'Fermor House', kind: 'museum', why: 'Where Patrick Leigh Fermor lived.', where: 'a 140 m walk from the road, included', s: 2400 },
    { id: 'c1', title: 'Mourtzinos Tower', titleOriginal: 'Πύργος Μούρτζινου', kind: 'tower', why: 'A Mani tower house.', where: 'on the route', s: 100 },
  ],
  plan: {
    drone: { usd: 5.47, stopUsd: 7.11, flightMin: 46 },
    streetview: [{ key: 'stops', newLoads: 17, withinFree: true, overUsd: 0 }, { key: 'sparse', newLoads: 600, withinFree: true, overUsd: 0 },
      { key: 'full', newLoads: 2400, withinFree: true, overUsd: 0 }],
    videos: { capUsd: 2.0 },
    grading: { spentUsd: 0.03, capUsd: 0.25 },
    clips: { usd: 119.95, count: 2399, onlyWith: ['full'], note: 'Clips need the full Street View layout, so the total jumps.' },
    totalUsd: { stops: 7.47, sparse: 7.47, full: 7.47, fullWithClips: 127.42 },
  },
};
const REQ = { status: 'review_ready', review: REVIEW, selectedStopIds: ['c3', 'c1'] };

test('the plan from the runner’s review: the stops in route order, drone-first costs, clips an unticked opt-in', () => {
  const p = planOf(REQ);
  assert.equal(p.ready, true);
  assert.deepEqual(p.stops.map((s) => [s.title, s.titleOriginal, s.kind, s.why, s.where]), [
    ['Mourtzinos Tower', 'Πύργος Μούρτζινου', 'tower', 'A Mani tower house.', 'on the route'],
    ['Fermor House', '', 'museum', 'Where Patrick Leigh Fermor lived.', 'a 140 m walk from the road, included']]);
  const line = (k) => p.lines.find((l) => l.key === k);
  assert.equal(line('drone').value, '$5.47');
  assert.equal(line('drone').note, 'flown on AirGPU; hard stop at $7.11');
  assert.equal(line('streetview').value, '17 loads from the free pool');
  assert.equal(line('streetview').note, '3,800 left this month');
  assert.equal(line('videos').value, 'up to $2.00');
  assert.equal(line('grading').value, '$0.03');
  assert.equal(line('grading').note, 'already spent');
  assert.equal(line('clips').optIn, true);
  assert.equal(line('clips').on, false, 'unticked');
  assert.equal(line('clips').note, 'Clips need the full Street View layout, so the total jumps.');
  assert.equal(p.approveUsd, 7.47, 'the runner’s total for the stops layout');
  assert.equal(p.hours, 1.5, '20 + 70 min');
});

test('ticking clips: the full layout, its loads, the runner’s fullWithClips total and the clips’ hours', () => {
  const p = planOf(REQ, { clips: true });
  assert.equal(p.withClips, true);
  assert.equal(p.approveUsd, 127.42);
  assert.equal(p.lines.find((l) => l.key === 'streetview').value, '2,400 loads from the free pool');
  assert.equal(p.hours, Math.round(((300 + 70 + 1900) / 60) * 10) / 10);
});

test('Street View past the free pool is a cost line, in amber', () => {
  const rv = { ...REVIEW, plan: { ...REVIEW.plan, streetview: [{ key: 'stops', newLoads: 4000, withinFree: false, overUsd: 1.4 }] } };
  const l = planOf({ ...REQ, review: rv }).lines.find((x) => x.key === 'streetview');
  assert.equal(l.value, '4,000 loads: $1.40 past the free pool');
  assert.equal(l.warn, true);
});

test('the one Go: approval v1 with the drone and its hard stop, clips 0 unless ticked, the total shown, the stops removed', () => {
  const g = goPatch(planOf(REQ), { removedStopIds: ['c2', 'c2'], now: 0 });
  assert.equal(g.status, 'go_requested');
  assert.deepEqual(g.options, { streetview: 'stops', clips: false, drone: true });
  assert.deepEqual(g.approval, { v: 1, droneUsd: 5.47, droneStopUsd: 7.11, clipsUsd: 0, totalUsd: 7.47, removedStopIds: ['c2'], at: SERVER_TIME });
  assert.equal(g.updatedAt, new Date(0).toISOString());
  // Each store writes its own time for the sentinel (Firestore: serverTimestamp()).
  const ts = { serverTimestamp: true };
  const w = resolveServerTime(g, ts);
  assert.equal(w.approval.at, ts);
  assert.deepEqual(w.approval.removedStopIds, ['c2'], 'lists kept as they are');
  assert.equal(w.options.streetview, 'stops');
  const gc = goPatch(planOf(REQ, { clips: true }), { now: 0 });
  assert.deepEqual(gc.options, { streetview: 'full', clips: true, drone: true });
  assert.equal(gc.approval.clipsUsd, 119.95);
  assert.equal(gc.approval.totalUsd, 127.42);
  assert.throws(() => goPatch(planOf({ status: 'review_requested' })), /not ready/);
  assert.equal(approvedUpFront({ approval: g.approval }), true);
  assert.equal(approvedUpFront({ approvals: { droneUsd: 5 } }), false, 'an older request: its Approve buttons as before');
});

test('an older runner’s review (no plan, no stops) still gives a plan from today’s keys and the candidates', () => {
  const { stops, plan, ...old } = REVIEW;
  assert.ok(stops && plan);
  const p = planOf({ review: old, selectedStopIds: ['c1'], candidates: [{ id: 'c1', title: 'T', kind: 'tower', blurb: 'b', s: 1 }, { id: 'c9', title: 'X' }], rankerInfo: { usd: 0.02 } });
  assert.equal(p.ready, true);
  assert.deepEqual(p.stops.map((s) => s.title), ['T']);
  assert.equal(p.droneStopUsd, Math.round(5.47 * DRONE_STOP_X * 100) / 100);
  assert.equal(p.approveUsd, Math.round((5.47 + VIDEO_JUDGE_CAP_USD) * 100) / 100);
  assert.equal(p.spentUsd, 0.02);
});

test('removing a stop sends the rest back to the runner to re-plan (free); the plan shows the rest meanwhile', () => {
  const patch = removeStopPatch(REQ, 'c3', 0);
  assert.deepEqual(patch, { selectedStopIds: ['c1'], status: 'review_requested', updatedAt: new Date(0).toISOString() });
  assert.deepEqual(planOf({ ...REQ, ...patch }).stops.map((s) => s.id), ['c1']);
});

test('after Go: over the approved total (ask again), a hold and its release, the notes', () => {
  assert.deepEqual(exceededOf({ status: 'review_ready', approvalExceeded: { approvedUsd: 7.47, newUsd: 8.67 } }), { approvedUsd: 7.47, newUsd: 8.67 });
  assert.equal(exceededOf({ status: 'rendering', approvalExceeded: { approvedUsd: 1, newUsd: 2 } }), null);
  const approval = goPatch(planOf(REQ), { now: 0 }).approval;
  // A drone estimate past the stop: the new estimate, its own hard stop, the total up by the difference.
  const h = holdOf({ status: 'held', held: { reason: 'the drone estimate is past its hard stop', droneUsd: 9 }, approval });
  assert.equal(h.message, 'the drone estimate is past its hard stop');
  assert.deepEqual([h.approval.droneUsd, h.approval.droneStopUsd, h.approval.totalUsd, h.usd], [9, 11.7, 11, 11]);
  const r = releasePatch(h, 1000);
  assert.equal(r.status, 'go_requested');
  assert.equal(r.approval.at, SERVER_TIME);
  // A flight held after a retry: the same amounts again.
  const h2 = holdOf({ status: 'held', held: { reason: 'the flight failed twice' }, approval });
  assert.equal(h2.approval.totalUsd, 7.47);
  assert.equal(holdOf({ status: 'awaiting_approval', approvals: { droneUsd: 5 } }), null, 'an older request asks as before, no hold');
  assert.equal(notesLine({ notes: ['videos not judged: spend cap', 'no Mapillary token'] }), 'videos not judged: spend cap · no Mapillary token');
  assert.equal(notesLine({}), '');
  assert.equal(hoursText(1.5), 'about 1.5 h');
  assert.equal(hoursText(0.4), 'about 25 min');
  assert.equal(hoursText(null), '');
});

test('the mock runner speaks the contract, and its plan reads the same as the runner’s would', () => {
  const d = { route: { lengthM: 1500 }, mode: 'ride', selectedStopIds: ['c1', 'c2'], candidates: [{ id: 'c1', title: 'A', kind: 'k', why: 'w', s: 5 }, { id: 'c2', title: 'B', kind: 'k', why: 'w', s: 9 }] };
  const rv = mockReview(d);
  const c = mockContract(d, rv, mockRouteBuilt(d));
  assert.deepEqual(Object.keys(c.plan).sort(), ['clips', 'drone', 'grading', 'inset', 'streetview', 'totalUsd', 'videos']);
  assert.deepEqual(c.stops.map((s) => [s.id, s.where]), [['c1', 'on the route'], ['c2', 'a 140 m walk from the road, included']]);
  const p = planOf({ review: { ...rv, ...c }, selectedStopIds: d.selectedStopIds });
  assert.equal(p.approveUsd, c.plan.totalUsd.stops);
});

test('the rules let the one Go write its approval (v 1, capped amounts, at most 40 removed stops, the server’s time)', () => {
  const rules = fs.readFileSync(new URL('../firestore.rules', import.meta.url), 'utf8');
  assert.ok(rules.includes("d.approval.keys().hasOnly(['v', 'droneUsd', 'droneStopUsd', 'clipsUsd', 'totalUsd', 'removedStopIds', 'at'])"));
  assert.ok(rules.includes('d.approval.v == 1 && usd(d.approval.droneUsd) && usd(d.approval.droneStopUsd) && usd(d.approval.totalUsd)'));
  assert.ok(rules.includes('d.approval.removedStopIds.size() <= 40 && d.approval.at is timestamp'));
  assert.ok(rules.includes("'selectedStopIds', 'selectedAlternative', 'approvals', 'approval', 'skipStages'"));
  assert.ok(rules.includes("d.approvals.keys().hasOnly(['clipsUsd', 'droneUsd', 'accelerateUsd'])"), 'the older per-stage approvals unchanged, accelerateUsd added');
  const g = goPatch(planOf(REQ, { clips: true }), { now: 0 });
  assert.deepEqual(Object.keys(g.approval).sort(), ['at', 'clipsUsd', 'droneStopUsd', 'droneUsd', 'removedStopIds', 'totalUsd', 'v']);
  assert.deepEqual(Object.keys(g).sort(), ['approval', 'options', 'status', 'updatedAt']);
});

test('the dev store writes its own time for approval.at (never the sentinel)', async () => {
  const { createMemoryStore } = await import('../src/gen/store.js');
  const st = createMemoryStore({}, { persist: false });
  const id = await st.createRequest({ status: 'review_ready', review: REVIEW, selectedStopIds: ['c3', 'c1'] });
  await st.updateRequest(id, goPatch(planOf(REQ), { now: 0 }));
  const d = st._get('tourRequests', id);
  assert.match(d.approval.at, /^\d{4}-\d\d-\d\dT/);
  assert.equal(d.approval.totalUsd, 7.47);
});

test('after one Go nothing is asked stage by stage (no Approve, no Continue without); held and the flight queue are working phases', async () => {
  const { phase } = await import('../src/gen/state.js');
  const e = { clipsUsd: 6, droneUsd: 4.2 };
  const approval = goPatch(planOf(REQ), { now: 0 }).approval;
  for (const status of ['rendering', 'awaiting_approval', 'waiting_for_flight', 'held']) {
    const ph = phase({ status, estimate: e, approval, options: { streetview: 'stops', clips: false, drone: true } }, null);
    assert.equal(ph.phase, 'working', status);
    assert.deepEqual(ph.approvals, [], status);
  }
  assert.match(phase({ status: 'waiting_for_flight', approval }, null).note, /the tour finishes by itself/);
  assert.deepEqual(phase({ status: 'awaiting_approval', estimate: e }, null).approvals.map((a) => a.stage), ['clips', 'drone'], 'an older request asks as before');
});

test('reviewMapData shows the built route and only the chosen stops in visit order on Review, keeping the direct route during picking', () => {
  const direct = [{ lat: 39.3, lon: -76.6 }, { lat: 39.26, lon: -76.58 }];
  const built = [{ lat: 39.3, lon: -76.6 }, { lat: 39.29, lon: -76.55 }, { lat: 39.26, lon: -76.58 }];
  const cands = [
    { id: 'c1', title: 'Stop 1', lat: 39.29, lon: -76.61, s: 200 },
    { id: 'c2', title: 'Unpicked', lat: 39.28, lon: -76.62, s: 300 },
    { id: 'c3', title: 'Stop 3', lat: 39.29, lon: -76.55, s: 100 },
  ];
  const req = {
    route: { line: direct },
    candidates: cands,
    selectedStopIds: ['c1', 'c3'],
    review: {
      routeBuilt: { line: built },
      stops: [{ id: 'c1', title: 'Stop 1', s: 500 }, { id: 'c3', title: 'Stop 3', s: 100 }],
    },
  };
  const picking = reviewMapData(req, true, new Set(['c1']), cands);
  assert.deepEqual(picking.line, direct);
  assert.equal(picking.cands.length, 3);
  const rev = reviewMapData(req, false, new Set(['c2']), cands);
  assert.deepEqual(rev.line, built);
  assert.deepEqual(rev.cands.map((c) => c.id), ['c3', 'c1'], 'ordered by built-route s, unselected omitted');
  assert.deepEqual([...rev.ticks].sort(), ['c1', 'c3']);
});
