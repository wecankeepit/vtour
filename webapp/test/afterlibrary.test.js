import assert from 'node:assert/strict';
import test from 'node:test';

import { phase, progressStages, insetStage, afterLibrary, isInsetNote } from '../src/gen/state.js';
import { planOf, insetLine } from '../src/gen/plan.js';
import { mockReview, mockContract, mockRouteBuilt } from '../src/gen/mockRunner.js';

// The place labels (tourd's stage "places") and the street inset (engine/insetq.py, reported through the
// notes) run after the library entry (worker3's pipeline, main 1c241c4): the review shows the inset's plan
// before Go, the progress view both after it, and "in your library · ..." while they finish.

const T0 = Date.parse('2026-11-24T12:00:00Z');
const on = { at: new Date(T0 - 3000).toISOString() };
// tourd's STAGES order (places after streetview), as the runner writes them.
const KEYS = ['route', 'stops', 'rail', 'narration', 'videos', 'streetview', 'places', 'clips', 'drone', 'package', 'upload', 'library'];
const stages = (over = {}) => KEYS.map((key) => ({ key, label: key, state: 'done', detail: '', ...(over[key] || {}) }));
const approval = { v: 1, droneUsd: 5, droneStopUsd: 6.5, clipsUsd: 0, totalUsd: 7 };
const req = (extra = {}) => ({ status: 'rendering', options: { streetview: 'stops', clips: false, drone: true }, approval, ...extra });
const NOTE = 'street inset: 120 of about 1028 panoramas, more daily';

test('progress: Place labels moves after Library and the street inset follows it', () => {
  const r = req({ stages: stages({ places: { state: 'running', detail: 'gathering the place labels along the route' } }) });
  const keys = progressStages(r).map((s) => s.key);
  assert.deepEqual(keys.slice(-3), ['library', 'places', 'inset']);
  assert.equal(keys.filter((k) => k === 'places').length, 1);
  assert.equal(progressStages(r).find((s) => s.key === 'places').state, 'running');
  // An older runner (no places stage) and a tour that is not drone-led: no inset row.
  assert.deepEqual(progressStages(req({ stages: stages().filter((s) => s.key !== 'places') })).map((s) => s.key), KEYS.filter((k) => k !== 'places'));
  const full = req({ options: { streetview: 'full', clips: true }, stages: stages({ places: { state: 'skipped', detail: 'only for a drone-led tour' } }) });
  assert.deepEqual(progressStages(full).map((s) => s.key).slice(-2), ['library', 'places']);
  assert.deepEqual(progressStages({}), []);
});

test("progress: the street inset row reads the runner's notes", () => {
  const st = stages();
  const running = insetStage(req({ stages: st, notes: ['videos not judged: spend cap', NOTE] }));
  assert.equal(running.state, 'running');
  assert.equal(running.label, 'Street inset');
  assert.equal(running.detail, '120 of about 1028 panoramas, more daily');
  assert.ok(Math.abs(running.progress - 120 / 1028) < 1e-9);
  const commas = insetStage(req({ stages: st, notes: ['street inset: 1,200 of about 2,400 panoramas, more daily'] }));
  assert.equal(commas.progress, 0.5);
  const held = insetStage(req({ stages: st, notes: ['street inset held: C: below its floor'] }));
  assert.equal(held.state, 'blocked');
  assert.equal(held.detail, 'held: C: below its floor');
  assert.equal(insetStage(req({ stages: st, status: 'done', notes: [] })).state, 'done', 'no note once done: complete');
  assert.equal(insetStage(req({ stages: stages({ library: { state: 'pending' }, places: { state: 'pending' } }) })).state, 'pending');
  assert.ok(isInsetNote(NOTE) && isInsetNote({ text: 'street inset held: x' }) && !isInsetNote('videos not judged: spend cap'));
});

test('progress: "in your library · ..." while the labels or the inset finish', () => {
  // Before the library entry: nothing to say yet.
  assert.equal(afterLibrary(req({ stages: stages({ library: { state: 'running' }, places: { state: 'pending' } }) })), null);
  // In the library, the labels gathering.
  const labels = req({ stages: stages({ places: { state: 'running' } }) });
  assert.equal(afterLibrary(labels), 'in your library · adding place labels');
  const ph = phase(labels, on, T0);
  assert.equal(ph.phase, 'working');
  assert.equal(ph.note, 'In your library · adding place labels');
  // Both; then the labels done and the inset capturing, after status done.
  assert.equal(afterLibrary(req({ stages: stages({ places: { state: 'running' } }), notes: [NOTE] })),
    'in your library · adding place labels · adding the street inset (120 of about 1028 panoramas, more daily)');
  const done = req({ status: 'done', result: { slug: 'la', title: 'LA' }, stages: stages(), notes: [NOTE] });
  const pd = phase(done, on, T0);
  assert.equal(pd.phase, 'done');
  assert.equal(pd.note, 'LA is in your library · adding the street inset (120 of about 1028 panoramas, more daily)');
  // A held inset says so; a complete one leaves the plain done line.
  assert.match(afterLibrary({ ...done, notes: ['street inset held: by the manager'] }), /street inset held: by the manager/);
  assert.equal(phase({ ...done, notes: [] }, on, T0).note, 'Done: LA is in the library.');
  // The flight queued with the tour in the library: both said.
  const fl = req({ status: 'waiting_for_flight', stages: stages({ places: { state: 'running' } }) });
  assert.equal(phase(fl, on, T0).note, 'In your library · adding place labels · The drone flight is queued; the tour finishes by itself.');
  // A hold speaks for itself.
  assert.equal(phase(req({ status: 'held', held: { reason: 'x' }, stages: stages({ places: { state: 'running' } }) }), on, T0).note, 'On hold: see below.');
  // Skipped labels (not drone-led), library done: plain.
  assert.equal(afterLibrary(req({ options: { streetview: 'full' }, stages: stages({ places: { state: 'skipped' } }) })), null);
});

// --- the review before Go: plan.inset ---------------------------------------------------------------

const INSET = { km: 23.8, perKm: 43, spacingM: 20, panos: 1023, pools: [{ pool: 'tiles', panos: 421 }, { pool: 'dynamic', panos: 602 }],
  days: 1, nextMonth: 0, usd: 0, note: 'free pools only; the tour is published without it and gains it when it is done', onlyWith: ['stops'] };

test("review: the inset line shows panoramas, pools, days and the runner's note, free", () => {
  const l = insetLine(INSET);
  assert.equal(l.key, 'inset');
  assert.equal(l.label, 'Street inset');
  assert.equal(l.usd, 0);
  assert.equal(l.value, 'about 1,023 panoramas over 23.8 km: free');
  assert.equal(l.note, 'from Map Tiles 421 + Dynamic Street View 602, today; free pools only; the tour is published without it and gains it when it is done');
  assert.ok(!l.warn);
  const capped = 'free pools only; the tour is published without it and gains it when it is done; 123 panoramas wait for next month\'s pools';
  const short = insetLine({ ...INSET, pools: [{ pool: 'tiles', panos: 900 }], days: 4, nextMonth: 123, note: capped });
  assert.equal(short.note, `from Map Tiles 900, about 4 days; ${capped}`);
  assert.equal(short.warn, true, 'capped by the pools: the line says so');
  assert.equal(insetLine(null), null);
  assert.equal(insetLine({}), null);
});

test('review: plan.inset is a line of the drone-led plan, in no total, gone with clips', () => {
  const rv = { routeM: 23800, allowance: { freeLeft: 3800 }, streetview: [{ key: 'stops', newLoads: 17, withinFree: true, overUsd: 0 }],
    plan: { drone: { usd: 5.47, stopUsd: 7.11 }, streetview: [{ key: 'stops', newLoads: 17, withinFree: true, overUsd: 0 }, { key: 'full', newLoads: 2400, withinFree: true, overUsd: 0 }],
      videos: { capUsd: 2 }, grading: { spentUsd: 0.03, capUsd: 0.25 }, clips: { usd: 119.95, count: 2399, onlyWith: ['full'] }, inset: INSET,
      totalUsd: { stops: 7.47, full: 7.47, fullWithClips: 127.42 } } };
  const r = { status: 'review_ready', review: rv, selectedStopIds: [] };
  const p = planOf(r);
  const keys = p.lines.map((l) => l.key);
  assert.deepEqual(keys.slice(0, 3), ['drone', 'streetview', 'inset'], 'beside the Street View line');
  assert.equal(p.approveUsd, 7.47);
  const without = planOf({ ...r, review: { ...rv, plan: { ...rv.plan, inset: undefined } } });
  assert.equal(without.approveUsd, p.approveUsd, 'free: the total is the same');
  assert.ok(!without.lines.some((l) => l.key === 'inset'), 'an older runner: no line');
  const clips = planOf(r, { clips: true });
  assert.ok(!clips.lines.some((l) => l.key === 'inset'), 'onlyWith stops: not with the full layout');
  assert.equal(clips.approveUsd, 127.42);
});

test('review: the dev mock carries plan.inset', () => {
  const d = { route: { lengthM: 4000 }, candidates: [{ id: 'a', title: 'A', s: 100 }], selectedStopIds: ['a'] };
  const rv = mockReview(d);
  const c = mockContract(d, rv, mockRouteBuilt(d));
  assert.equal(c.plan.inset.panos, 172, '4 km at 43 a km');
  assert.deepEqual(c.plan.inset.onlyWith, ['stops']);
});
