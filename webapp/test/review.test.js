import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';

import * as Req from '../src/gen/request.js';
import { phase, initialTicks, REVIEW_WAIT_S } from '../src/gen/state.js';
import {
  reviewDefaults, normalizeOptions, reviewTotals, clipsAllowed, svLabel, svNote, clipsNote, droneNote, fmtDuration, fmtDay, chosenLine,
  cruiseChoices, cruiseLabel, sourcesLine, splitDroneNote, CRUISE_GUIDANCE, needsDrone, mapillaryNote,
} from '../src/gen/review.js';
import { mockReview } from '../src/gen/mockRunner.js';

// A review as the contract has it: a short walk, full inside the free allowance.
const R = {
  routeM: 4200,
  rough: false,
  allowance: { used: 24, freeLeft: 3476, stopAt: 3500, resetsOn: '2026-12-01' },
  streetview: [
    { key: 'full', spacingM: 10, panos: 421, newLoads: 400, withinFree: true, overUsd: 0 },
    { key: 'sparse', spacingM: 30, panos: 141, newLoads: 130, withinFree: true, overUsd: 0 },
  ],
  clips: { count: 420, usd: 21, onlyWith: ['full'] },
  drone: { flightMin: 6, usd: 3.6, ratePerHourUsd: 36, note: 'MSFS on the A10G' },
  timeMin: { full: 210, sparse: 70, clipsExtra: 336, droneExtra: 26 },
};
// The owner's 180 km Ride: 17,201 panoramas against 3,476 free.
const LONG = {
  ...R,
  routeM: 180000,
  streetview: [
    { key: 'full', spacingM: 10, panos: 17201, newLoads: 17201, withinFree: false, overUsd: 96.86 },
    { key: 'sparse', spacingM: 60, panos: 3001, newLoads: 3001, withinFree: true, overUsd: 0 },
  ],
  clips: { count: 17200, usd: 860, onlyWith: ['full'] },
  timeMin: { full: 14621, sparse: 2550, clipsExtra: 13760, droneExtra: 900 },
};

test('review defaults: Full when it is inside the free allowance, else Sparse; clips and drone off; nothing started', () => {
  assert.deepEqual(reviewDefaults(R), { streetview: 'full', clips: false, drone: false });
  assert.deepEqual(reviewDefaults(LONG), { streetview: 'sparse', clips: false, drone: false });
  const neither = { ...LONG, streetview: LONG.streetview.map((s) => ({ ...s, withinFree: false })) };
  assert.equal(reviewDefaults(neither).streetview, 'sparse');
  assert.equal(reviewTotals(neither, reviewDefaults(neither)).valid, false, 'and it cannot start');
  assert.equal(reviewDefaults({}).streetview, null);
});

test('option rules: clips only with Full; the drone only when offered; an unknown Street View falls back to the default', () => {
  assert.equal(clipsAllowed(R, 'full'), true);
  assert.equal(clipsAllowed(R, 'sparse'), false);
  assert.deepEqual(normalizeOptions(R, { streetview: 'sparse', clips: true, drone: true }), { streetview: 'sparse', clips: false, drone: true });
  assert.deepEqual(normalizeOptions(R, { streetview: 'full', clips: true }), { streetview: 'full', clips: true, drone: false });
  assert.deepEqual(normalizeOptions({ ...R, drone: null }, { streetview: 'full', drone: true }), { streetview: 'full', clips: false, drone: false });
  assert.equal(normalizeOptions(R, { streetview: 'ultra' }).streetview, 'full');
  assert.equal(clipsAllowed({ ...R, clips: { count: 0, usd: 0 } }, 'full'), false, 'no clips to make');
});

test('totals: what it costs and how long the PC takes, updating with the choices', () => {
  const free = reviewTotals(R, { streetview: 'full', clips: false, drone: false });
  assert.equal(free.valid, true);
  assert.equal(free.costLine, 'Costs you: $0');
  assert.equal(free.timeLine, 'About 4 hours on the PC');
  const all = reviewTotals(R, { streetview: 'full', clips: true, drone: true });
  assert.equal(all.usd, 24.6);
  assert.equal(all.costLine, 'Costs you: $24.60');
  assert.equal(all.minutes, 210 + 336 + 26);
  assert.equal(all.timeLine, 'About 10 hours on the PC');
  const sparse = reviewTotals(R, { streetview: 'sparse', clips: true, drone: false });
  assert.equal(sparse.usd, 0, 'clips cannot come with Sparse');
  assert.equal(sparse.timeLine, 'About 70 minutes on the PC');
  const over = reviewTotals(LONG, { streetview: 'full', clips: true, drone: false });
  assert.equal(over.valid, false, 'over the free allowance: cannot start this month');
  assert.match(over.why, /cannot start this month/);
  assert.equal(over.timeLine, 'About 20 days on the PC');
});

test('durations and dates read plainly', () => {
  assert.equal(fmtDuration(0.4), '1 minute');
  assert.equal(fmtDuration(45), '45 minutes');
  assert.equal(fmtDuration(89), '89 minutes');
  assert.equal(fmtDuration(90), 'about 2 hours');
  assert.equal(fmtDuration(60 * 47), 'about 47 hours');
  assert.equal(fmtDuration(60 * 48), 'about 2 days');
  assert.equal(fmtDuration(14621), 'about 10 days');
  assert.equal(fmtDay('2026-12-01'), 'Dec 1');
  assert.equal(fmtDay(null), 'next month');
});

test('the words beside each choice', () => {
  assert.equal(svLabel(R.streetview[0]), 'Full (a panorama about every 10 m: 421 panoramas)');
  assert.equal(svLabel(LONG.streetview[1]), 'Sparse (one about every 60 m: 3,001 panoramas)');
  assert.deepEqual(svNote(R.streetview[0], R.allowance), { text: 'Inside this month’s free allowance (3,476 left, resets Dec 1)', warn: false, info: '', free: '' });
  const over = svNote(LONG.streetview[0], LONG.allowance);
  assert.equal(over.warn, true);
  assert.equal(over.text, 'Needs 13,725 more than the free allowance: this choice cannot start this month');
  assert.equal(over.info, 'Google would charge about $96.86 (information only: nothing is bought)');
  assert.equal(clipsNote(R, 'full'), '$21.00, 420 clips; charged only after your separate Approve tap, as today');
  assert.match(clipsNote(R, 'sparse'), /^Only with Full Street View/);
  assert.equal(droneNote(R), 'About 6 minutes of flying, about $3.60, flown by the manager, asked for when the tour gets there');
  assert.equal(droneNote({ ...R, drone: null }), 'No drone film for this route.');
  assert.equal(chosenLine({ streetview: 'full', clips: true, drone: false }, R), 'Street View full (421 panoramas) · clips on · drone off');
  assert.equal(chosenLine(null, R), '');
});

test('the request: Review tour writes review_requested with the stops; Start tour writes go_requested with checked options', () => {
  const cands = [{ id: 'c2', s: 200 }, { id: 'c1', s: 50 }, { id: 'c3', s: 900 }];
  const T0 = Date.UTC(2026, 10, 18, 12);
  assert.deepEqual(Req.reviewTour(cands, new Set(['c2', 'c1']), T0), { selectedStopIds: ['c1', 'c2'], status: 'review_requested', updatedAt: '2026-11-18T12:00:00.000Z' });
  assert.throws(() => Req.reviewTour(cands, ['zz'], T0), /Unknown stop/);
  assert.deepEqual(Req.start({ streetview: 'full', clips: true, drone: false }, R, T0),
    { status: 'go_requested', options: { streetview: 'full', clips: true, drone: false }, updatedAt: '2026-11-18T12:00:00.000Z' });
  assert.deepEqual(Req.start({ streetview: 'sparse', clips: false, drone: true }, R, T0).options, { streetview: 'sparse', clips: false, drone: true });
  assert.throws(() => Req.start({ streetview: 'sparse', clips: true, drone: false }, R, T0), /Clips only with Full/);
  assert.throws(() => Req.start({ streetview: 'full', clips: false, drone: false }, LONG, T0), /cannot start this month/);
  assert.throws(() => Req.start({ streetview: 'full', clips: 'yes', drone: false }, R, T0), /on or off/);
  assert.throws(() => Req.start({ streetview: 'huge', clips: false, drone: false }, R, T0), /Full, Sparse or Stops only/);
  assert.throws(() => Req.start({ streetview: 'full', clips: false, drone: true }, { ...R, drone: null }, T0), /not offered/);
  // Start without review (an older runner): today's go.
  assert.deepEqual(Req.go(cands, ['c3'], T0), { selectedStopIds: ['c3'], status: 'go_requested', updatedAt: '2026-11-18T12:00:00.000Z' });
});

test('phases: working out cost and time, the offer to start without a review after 60 s, then the review', () => {
  const now = Date.UTC(2026, 10, 18, 12);
  const runner = { at: new Date(now - 2000).toISOString() };
  const sent = { status: 'review_requested', updatedAt: new Date(now - 10000).toISOString(), progress: { note: 'Counting panoramas…' } };
  const a = phase(sent, runner, now);
  assert.equal(a.phase, 'reviewing');
  assert.equal(a.note, 'The PC is working out cost and time…');
  assert.equal(a.progress, 'Counting panoramas…');
  assert.equal(a.noReview, false);
  const late = phase({ ...sent, updatedAt: new Date(now - (REVIEW_WAIT_S + 1) * 1000).toISOString() }, runner, now);
  assert.equal(late.noReview, true, 'no answer in 60 s: offer Start without review');
  assert.equal(phase({ status: 'review_ready', review: R }, runner, now).phase, 'review');
  assert.equal(phase({ status: 'candidates_requested', updatedAt: sent.updatedAt, progress: { note: 'Grading 80 places' } }, runner, now).progress, 'Grading 80 places');
  // While reviewing, the ticks are the stops sent for review.
  const req = { status: 'review_ready', review: R, stopCount: 1, selectedStopIds: ['c3', 'c1'], candidates: [{ id: 'c1', s: 1, selected: true }, { id: 'c3', s: 3 }] };
  assert.deepEqual([...initialTicks(req)], ['c3', 'c1']);
});

test('the rules allow the review status and the options map, limited as the contract says', () => {
  const rules = fs.readFileSync(new URL('../firestore.rules', import.meta.url), 'utf8');
  assert.match(rules, /request\.resource\.data\.status in \['candidates_requested', 'review_requested', 'go_requested'[,\]]/);
  assert.match(rules, /'updatedAt', 'ranker', 'options'[,\]]/);
  assert.match(rules, /d\.options\.keys\(\)\.hasOnly\(\['streetview', 'clips', 'drone'[,\]]/);
  assert.match(rules, /d\.options\.streetview in \['full', 'sparse', 'stops'\] && d\.options\.clips is bool && d\.options\.drone is bool/);
  assert.match(rules, /\(d\.options\.streetview != 'stops' \|\| d\.options\.drone == true\)/);
  assert.match(rules, /\(d\.options\.clips == false \|\| d\.options\.streetview == 'full'\)/);
});

test('the mock runner answers review in the contract shape; a long route defaults to Sparse', () => {
  const short = mockReview({ route: { lengthM: 1600 } });
  assert.equal(short.streetview[0].panos, 161);
  assert.deepEqual(reviewDefaults(short), { streetview: 'full', clips: false, drone: false });
  assert.equal(reviewTotals(short, reviewDefaults(short)).costLine, 'Costs you: $0');
  const long = mockReview({ route: { lengthM: 180000 } });
  assert.equal(long.streetview[0].withinFree, false);
  assert.equal(long.streetview[1].spacingM, 30, 'sparse fits the month across the three pools');
  assert.equal(long.streetview[0].beyondPools > 0, true);
  assert.equal(mockReview({ route: { lengthM: 180000 }, mode: 'ride' }).drone.cruiseChoices.length, 4, 'Ride: four speeds');
  assert.equal(mockReview({ route: { lengthM: 1500 }, mode: 'walk' }).drone.cruiseChoices.length, 1, 'Walk: one');
  assert.equal(long.streetview[1].withinFree, true);
  assert.equal(reviewDefaults(long).streetview, 'sparse');
  assert.ok(Req.start(reviewDefaults(long), long));
});

test('Resume a cancelled request: resume_requested with the cancel flag cleared; the rules allow it', () => {
  const T0 = Date.UTC(2026, 10, 18, 12);
  assert.deepEqual(Req.resume(T0), { status: 'resume_requested', cancel: false, updatedAt: '2026-11-18T12:00:00.000Z' });
  const now = Date.UTC(2026, 10, 18, 12);
  const runner = { at: new Date(now - 2000).toISOString() };
  const stages = [{ key: 'route', state: 'done' }, { key: 'streetview', state: 'pending' }];
  const c = phase({ status: 'cancelled', cancel: true, stages }, runner, now);
  assert.equal(c.phase, 'cancelled');
  assert.equal(c.canResume, true, 'Resume offered on a cancelled request');
  const r = phase({ status: 'resume_requested', cancel: false, stages }, runner, now);
  assert.equal(r.phase, 'working');
  assert.equal(r.resuming, true);
  assert.match(r.note, /keeps what is already done/);
  assert.deepEqual(r.approvals, [], 'nothing to approve (nothing is charged by pressing Resume)');
  assert.equal(phase({ status: 'done', result: {} }, runner, now).canResume, undefined, 'only a cancelled request');
  const rules = fs.readFileSync(new URL('../firestore.rules', import.meta.url), 'utf8');
  assert.match(rules, /status in \['candidates_requested', 'review_requested', 'go_requested', 'resume_requested'\]/);
});

// The runner's newer review (main a207bf3): the free pools and each choice's sources; Ride's drone speeds.
const RIDE = {
  ...LONG,
  allowance: { ...LONG.allowance, freePanos: 7531, pools: {
    dynamic: { freePanos: 3476 }, tiles: { freePanos: 2555, dayStop: 1095, perPano: 3 }, static: { freePanos: 1500 } } },
  streetview: [
    { key: 'full', spacingM: 10, panos: 17201, newLoads: 17201, withinFree: false, overUsd: 96.86,
      sources: [{ pool: 'dynamic', panos: 3476 }, { pool: 'tiles', panos: 2555, days: 7 }, { pool: 'static', panos: 1500 }], beyondPools: 9670 },
    { key: 'sparse', spacingM: 30, panos: 6001, newLoads: 6001, withinFree: true, overUsd: 0,
      sources: [{ pool: 'dynamic', panos: 3476 }, { pool: 'tiles', panos: 2525, days: 7 }], beyondPools: 0 },
  ],
  drone: { flightMin: 306, usd: 6.25, ratePerHourUsd: 1.15, cruiseMps: 10, fps: 60, mode: 'ride',
    note: 'the chase path flies at 10 m/s (ride), 5.1 h of flying for 180.0 km in real time counting about 8 s at each stop, filmed at 60 fps, with about 20 min to set up; $1.15/h from JE_AIRGPU_USD_PER_HOUR',
    cruiseChoices: [
      { cruiseMps: 10, accelMps2: 1, flightMin: 306, usd: 6.25, default: true },
      { cruiseMps: 15, accelMps2: 1.5, flightMin: 205, usd: 4.31, default: false },
      { cruiseMps: 20, accelMps2: 2, flightMin: 154, usd: 3.34, default: false },
      { cruiseMps: 25, accelMps2: 2.5, flightMin: 124, usd: 2.76, default: false }] },
  timeMin: { full: 14621, sparse: 2550, clipsExtra: 13760, droneExtra: 326 },
};

test('drone speed (Ride): labelled with flying time and cost; the totals use the chosen speed and its flying time plus the setup', () => {
  assert.equal(cruiseChoices(RIDE).length, 4);
  assert.equal(cruiseLabel(RIDE.drone.cruiseChoices[0]), '10 m/s (about 5.1 h of flying, about $6.25)');
  assert.equal(cruiseLabel({ cruiseMps: 3, flightMin: 7.4, usd: 0.51 }), '3 m/s (about 7 minutes of flying, about $0.51)');
  assert.match(CRUISE_GUIDANCE, /^10 m\/s matches the test flights’ clean range/);
  const def = reviewTotals(RIDE, { streetview: 'sparse', clips: false, drone: true });
  assert.equal(def.usd, 6.25, 'the default speed');
  assert.equal(def.minutes, 2550 + 306 + 20);
  assert.equal(def.options.droneCruiseMps, undefined, 'the default speed is not written');
  const fast = reviewTotals(RIDE, { streetview: 'sparse', clips: false, drone: true, droneCruiseMps: 20 });
  assert.equal(fast.usd, 3.34);
  assert.equal(fast.minutes, 2550 + 154 + 20);
  assert.equal(fast.costLine, 'Costs you: $3.34');
  assert.equal(fast.options.droneCruiseMps, 20);
  assert.equal(droneNote(RIDE, { drone: true, droneCruiseMps: 20 }), 'About 2.6 h of flying, about $3.34, flown by the manager, asked for when the tour gets there');
  // Speed dropped with the drone off, an unoffered speed, or Walk's single speed.
  assert.equal(normalizeOptions(RIDE, { streetview: 'sparse', drone: false, droneCruiseMps: 20 }).droneCruiseMps, undefined);
  assert.equal(normalizeOptions(RIDE, { streetview: 'sparse', drone: true, droneCruiseMps: 12 }).droneCruiseMps, undefined);
  const walk = { ...R, drone: { ...R.drone, cruiseChoices: [{ cruiseMps: 3, flightMin: 6, usd: 3.6, default: true }] } };
  assert.equal(cruiseChoices(walk).length, 1, 'Walk: one speed, nothing to choose');
  assert.equal(normalizeOptions(walk, { streetview: 'full', drone: true, droneCruiseMps: 3 }).droneCruiseMps, undefined);
  // An older review (no choices): the drone's own figures.
  assert.equal(reviewTotals(R, { streetview: 'full', drone: true }).usd, 3.6);
  assert.equal(reviewTotals(R, { streetview: 'full', drone: true }).minutes, 210 + 26);
  assert.equal(chosenLine({ streetview: 'sparse', clips: false, drone: true, droneCruiseMps: 20 }, RIDE), 'Street View sparse (6,001 panoramas) · clips off · drone on at 20 m/s');
});

test('Start with a drone speed: written only when not the default and offered; the rules allow 3 to 25 m/s', () => {
  const T0 = Date.UTC(2026, 10, 18, 12);
  assert.deepEqual(Req.start({ streetview: 'sparse', clips: false, drone: true, droneCruiseMps: 20 }, RIDE, T0).options,
    { streetview: 'sparse', clips: false, drone: true, droneCruiseMps: 20 });
  assert.deepEqual(Req.start({ streetview: 'sparse', clips: false, drone: true, droneCruiseMps: 10 }, RIDE, T0).options,
    { streetview: 'sparse', clips: false, drone: true }, 'the default speed: not written');
  assert.deepEqual(Req.start({ streetview: 'sparse', clips: false, drone: true }, RIDE, T0).options, { streetview: 'sparse', clips: false, drone: true });
  assert.throws(() => Req.start({ streetview: 'sparse', clips: false, drone: false, droneCruiseMps: 20 }, RIDE, T0), /only with the drone on/);
  assert.throws(() => Req.start({ streetview: 'sparse', clips: false, drone: true, droneCruiseMps: 40 }, RIDE, T0), /3 to 25 m\/s/);
  assert.throws(() => Req.start({ streetview: 'sparse', clips: false, drone: true, droneCruiseMps: '20' }, RIDE, T0), /3 to 25 m\/s/);
  assert.throws(() => Req.start({ streetview: 'sparse', clips: false, drone: true, droneCruiseMps: 12 }, RIDE, T0), /not offered/);
  const rules = fs.readFileSync(new URL('../firestore.rules', import.meta.url), 'utf8');
  assert.match(rules, /d\.options\.keys\(\)\.hasOnly\(\['streetview', 'clips', 'drone', 'droneCruiseMps', 'accelerate'\]\)/);
  assert.match(rules, /\(!\('droneCruiseMps' in d\.options\) \|\| \(d\.options\.droneCruiseMps is number\s+&& d\.options\.droneCruiseMps >= 3 && d\.options\.droneCruiseMps <= 25\)\)/);
});

test('where the panoramas come from: the pools named in plain words; the amber line from beyondPools; an older review keeps its line', () => {
  assert.equal(sourcesLine(RIDE.streetview[1]), 'Free this month: 3,476 from Street View, 2,525 from Street View tiles over about 7 days (the capture pauses overnight and continues by itself)');
  assert.equal(sourcesLine({ sources: [{ pool: 'dynamic', panos: 400 }], beyondPools: 0 }), 'Free this month: 400 from Street View');
  assert.equal(sourcesLine({ sources: [{ pool: 'dynamic', panos: 3476 }, { pool: 'tiles', panos: 300, days: 1 }] }), 'Free this month: 3,476 from Street View, 300 from Street View tiles', 'one day: no overnight note');
  assert.equal(sourcesLine({ sources: [{ pool: 'dynamic', panos: 3476 }, { pool: 'tiles', panos: 2555, days: 7 }, { pool: 'static', panos: 1500 }] }),
    'Free this month: 3,476 from Street View, 2,555 from Street View tiles over about 7 days, 1,500 as lower-resolution images (the capture pauses overnight and continues by itself)');
  const sparse = svNote(RIDE.streetview[1], RIDE.allowance);
  assert.equal(sparse.warn, false);
  assert.match(sparse.text, /^Free this month: 3,476 from Street View/);
  const full = svNote(RIDE.streetview[0], RIDE.allowance);
  assert.equal(full.warn, true);
  assert.equal(full.text, 'Needs 9,670 more than the free allowances: this choice cannot start this month');
  assert.match(full.free, /1,500 as lower-resolution images/);
  assert.match(full.info, /Google would charge about \$96\.86/);
  // An older review: no pools or sources: today's lines.
  assert.equal(svNote(LONG.streetview[1], LONG.allowance).text, 'Inside this month’s free allowance (3,476 left, resets Dec 1)');
  assert.equal(svNote(LONG.streetview[0], LONG.allowance).text, 'Needs 13,725 more than the free allowance: this choice cannot start this month');
  assert.equal(sourcesLine(LONG.streetview[0]), '');
});

test('the drone note: speed and flying time first, the rest behind details', () => {
  assert.deepEqual(splitDroneNote(RIDE.drone.note), {
    summary: 'The chase path flies at 10 m/s (ride), 5.1 h of flying for 180.0 km',
    details: 'In real time counting about 8 s at each stop, filmed at 60 fps, with about 20 min to set up; $1.15/h from JE_AIRGPU_USD_PER_HOUR',
  });
  assert.deepEqual(splitDroneNote('rough: a rented GPU hour, queued for the manager'), { summary: 'Rough: a rented GPU hour, queued for the manager', details: '' });
  assert.deepEqual(splitDroneNote('Short note. With more after it.'), { summary: 'Short note', details: 'With more after it.' });
  assert.deepEqual(splitDroneNote(''), { summary: '', details: '' });
});

// Stops only (drone-led, 2026-11-18): panoramas only at the stops, the drone film carrying the ride.
const STOPS = { key: 'stops', spacingM: null, panos: 35, newLoads: 35, withinFree: true, overUsd: 0,
  sources: [{ pool: 'dynamic', panos: 35 }], beyondPools: 0, requiresDrone: true, mapillary: { available: true, note: 'Mapillary adds 12 photos between the stops' } };
const LED = { ...RIDE, streetview: [{ ...RIDE.streetview[0] }, { ...RIDE.streetview[1], withinFree: false, beyondPools: 120 }, STOPS],
  timeMin: { ...RIDE.timeMin, stops: 40 } };

test('Stops only: the third choice; the drone on and locked, clips off; the default when neither Full nor Sparse fits', () => {
  assert.equal(svLabel(STOPS, 7), 'Stops only, drone-led (panoramas at the 7 stops: 35 panoramas; the drone film carries the ride between them)');
  assert.equal(svLabel(STOPS, 1), 'Stops only, drone-led (panoramas at the 1 stop: 35 panoramas; the drone film carries the ride between them)');
  assert.equal(mapillaryNote(STOPS), 'Mapillary adds 12 photos between the stops');
  assert.equal(mapillaryNote({ ...STOPS, mapillary: null }), 'Mapillary photos are added between stops where they exist.');
  assert.equal(mapillaryNote(RIDE.streetview[0]), '');
  assert.equal(needsDrone(LED, 'stops'), true);
  assert.equal(needsDrone(LED, 'full'), false);
  // A Walk's default order when Full does not fit: Sparse if it fits, else Stops (with its drone on).
  assert.deepEqual(reviewDefaults(LED, 'walk'), { streetview: 'stops', clips: false, drone: true });
  assert.equal(reviewDefaults({ ...LED, streetview: [LED.streetview[0], RIDE.streetview[1], STOPS] }, 'walk').streetview, 'sparse');
  // Choosing it: the drone on (whatever was asked), clips off; the speed choice as today.
  assert.deepEqual(normalizeOptions(LED, { streetview: 'stops', clips: true, drone: false }), { streetview: 'stops', clips: false, drone: true });
  assert.deepEqual(normalizeOptions(LED, { streetview: 'stops', drone: false, droneCruiseMps: 20 }), { streetview: 'stops', clips: false, drone: true, droneCruiseMps: 20 });
  const t = reviewTotals(LED, { streetview: 'stops' });
  assert.equal(t.valid, true);
  assert.equal(t.usd, 6.25, 'the drone at its default speed');
  assert.equal(t.minutes, 40 + 306 + 20);
  // No drone film offered: Stops only cannot start.
  const noDrone = { ...LED, drone: null };
  assert.equal(reviewTotals(noDrone, { streetview: 'stops' }).valid, false);
  assert.match(reviewTotals(noDrone, { streetview: 'stops' }).why, /needs the drone film/);
  assert.equal(chosenLine({ streetview: 'stops', clips: false, drone: true }, LED), 'Street View at the stops only, drone-led (35 panoramas) · clips off · drone on');
});

test('Stops only on Start: the drone must be on; the rules say so too', () => {
  const T0 = Date.UTC(2026, 10, 18, 12);
  assert.deepEqual(Req.start({ streetview: 'stops', clips: false, drone: true }, LED, T0).options, { streetview: 'stops', clips: false, drone: true });
  assert.deepEqual(Req.start({ streetview: 'stops', clips: false, drone: true, droneCruiseMps: 25 }, LED, T0).options,
    { streetview: 'stops', clips: false, drone: true, droneCruiseMps: 25 });
  assert.throws(() => Req.start({ streetview: 'stops', clips: false, drone: false }, LED, T0), /needs the drone film/);
  assert.throws(() => Req.start({ streetview: 'stops', clips: true, drone: true }, LED, T0), /Clips only with Full/);
  const rules = fs.readFileSync(new URL('../firestore.rules', import.meta.url), 'utf8');
  assert.match(rules, /\['full', 'sparse', 'stops'\]/);
  assert.match(rules, /d\.options\.streetview != 'stops' \|\| d\.options\.drone == true/);
});

test('the mock runner offers Stops only (five panoramas a stop, the drone required)', () => {
  const r = mockReview({ route: { lengthM: 180000 }, mode: 'ride', selectedStopIds: ['a', 'b', 'c', 'd', 'e', 'f', 'g'] });
  const st = r.streetview.find((x) => x.key === 'stops');
  assert.equal(st.panos, 35);
  assert.equal(st.requiresDrone, true);
  assert.ok(Req.start({ streetview: 'stops', clips: false, drone: true }, r));
});

test("waiting_for_drone: its own state with the drone stage's line, Progress and Cancel as during a run", () => {
  const now = Date.UTC(2026, 10, 18, 12);
  const runner = { at: new Date(now - 2000).toISOString() };
  const p = phase({ status: 'waiting_for_drone', droneRequired: true, stages: [{ key: 'drone', state: 'blocked', detail: 'queued for the manager' }] }, runner, now);
  assert.equal(p.phase, 'working');
  assert.equal(p.note, 'Waiting for the drone flight: the tour cannot finish without it (queued for the manager)');
  assert.equal(p.canCancel, true);
  assert.equal(phase({ status: 'waiting_for_drone', stages: [] }, runner, now).note, 'Waiting for the drone flight: the tour cannot finish without it');
  // A refusal comes back as an error: its text is the error line.
  const e = phase({ status: 'error', error: { message: 'A drone-led tour needs the drone film' } }, runner, now);
  assert.equal(e.phase, 'error');
  assert.equal(e.error.message, 'A drone-led tour needs the drone film');
});

test('a Ride starts on Stops only, drone-led (drone on, clips off), whatever fits; Full and Sparse stay choices; a Walk as before', () => {
  // The owner, 2026-11-21: the drone-led layout is the default for new tours.
  const fits = { ...LED, streetview: [{ ...RIDE.streetview[0], withinFree: true }, { ...RIDE.streetview[1], withinFree: true }, STOPS] };
  assert.deepEqual(reviewDefaults(fits, 'ride'), { streetview: 'stops', clips: false, drone: true });
  assert.deepEqual(reviewDefaults(fits), { streetview: 'stops', clips: false, drone: true }, 'the mode from the review drone when not given');
  assert.deepEqual(reviewDefaults(fits, 'walk'), { streetview: 'full', clips: false, drone: false }, 'a Walk: unchanged');
  // The totals and time are the preselection's: the drone at its default speed, the stops' capture time.
  const t = reviewTotals(fits, reviewDefaults(fits, 'ride'));
  assert.equal(t.valid, true);
  assert.equal(t.usd, 6.25);
  assert.deepEqual(t, reviewTotals(fits, { streetview: 'stops', clips: false, drone: true }));
  // Full and Sparse (and clips with Full) can still be chosen.
  assert.deepEqual(normalizeOptions(fits, { streetview: 'full', clips: true, drone: false }, 'ride'), { streetview: 'full', clips: true, drone: false });
  assert.equal(normalizeOptions(fits, { streetview: 'sparse' }, 'ride').streetview, 'sparse');
  // No Stops choice offered (an older review), or no drone: the old order.
  assert.equal(reviewDefaults({ ...R, drone: { ...R.drone, mode: 'ride' } }, 'ride').streetview, 'full');
  assert.equal(reviewDefaults({ ...fits, drone: null }, 'ride').streetview, 'full');
});
