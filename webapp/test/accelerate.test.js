import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';

import { accelerateOf, chosenAccelerate, acceleratePatch, goLabel, chosenNote, timeText } from '../src/gen/accelerate.js';
import { goPatch, planOf } from '../src/gen/plan.js';
import { mockAccelerate } from '../src/gen/mockRunner.js';

// The per-tour accelerate choice (engine/cloudrender.py review_fields; docs/VTOUR-GENERATE.md "Accelerate"): the PC by default,
// rented computers on request. The choice writes options.accelerate {workers, capUsd} and approvals.accelerateUsd = capUsd.

const ACC = {
  available: true,
  local: { finishMin: 185, finishText: '3 h 05 min' },
  options: [
    { key: 'w1', workers: 1, finishS: 7200, finishText: '2 h 00 min', localS: 11100, localText: '3 h 05 min', speedup: 1.54, usd: 1.2, capUsd: 1.8 },
    { key: 'w2', workers: 2, finishS: 4800, finishText: '1 h 20 min', localS: 11100, speedup: 2.31, usd: 2.5, capUsd: 3.75 },
  ],
};
const review = (acc) => ({ drone: { usd: 4, flightMin: 100, accelerate: acc } });

test('no accelerate field, an empty list, or available false: nothing new on the screen', () => {
  assert.equal(accelerateOf(null), null);
  assert.equal(accelerateOf({ drone: { usd: 4 } }), null);
  assert.equal(accelerateOf(review({ available: true, local: { finishText: '1 h' }, options: [] })), null);
  assert.equal(accelerateOf(review({ available: false, why: 'cloud rendering is off', local: { finishText: '1 h' }, options: [] })), null);
  assert.equal(accelerateOf(review({ available: false, options: ACC.options })), null);
  assert.equal(accelerateOf(review('yes')), null);
  assert.equal(accelerateOf(review({ options: 'w1' })), null);
});

test('the PC line and one line per option, in plain words', () => {
  const a = accelerateOf(review(ACC));
  assert.equal(a.local.line, 'Render on this PC: about 3 h 05 min');
  assert.deepEqual(a.options.map((o) => o.line), [
    'Finish about 1 h 05 min sooner — estimated $1.20, capped at $1.80',
    'Finish about 1 h 45 min sooner — estimated $2.50, capped at $3.75',
  ], 'sooner = the PC alone less the option’s finish time (finishText is the whole film’s time with workers)');
  assert.deepEqual(a.options.map((o) => [o.workers, o.capUsd]), [[1, 1.8], [2, 3.75]]);
  assert.match(a.options[1].detail, /^2 rented computers help; done in about 1 h 20 min in all\. It never spends more than \$3\.75/);
  assert.match(a.options[0].detail, /^One rented computer helps/);
  for (const t of [a.local.line, ...a.options.flatMap((o) => [o.line, o.detail])]) assert.doesNotMatch(t, /cloud|spot|\bL4\b|gpu|vm\b/i, t);
});

test('an option that cannot be stated safely is dropped; none left means nothing shown', () => {
  const bad = [
    { ...ACC.options[0], workers: 0 }, { ...ACC.options[0], workers: 1.5 }, { ...ACC.options[0], workers: 9 },
    { ...ACC.options[0], capUsd: 0 }, { ...ACC.options[0], capUsd: 900 }, { ...ACC.options[0], usd: null },
    { ...ACC.options[0], finishText: '', finishS: null }, null,
  ];
  assert.equal(accelerateOf(review({ ...ACC, options: bad })), null);
  const mixed = accelerateOf(review({ ...ACC, options: [...bad, ACC.options[1]] }));
  assert.deepEqual(mixed.options.map((o) => o.key), ['w2']);
});

test('without the PC’s own time the line still says when it finishes', () => {
  const a = accelerateOf(review({ available: true, options: [{ workers: 1, finishS: 3000, finishText: '50 min', usd: 0.8, capUsd: 1.2 }] }));
  assert.equal(a.local.line, 'Render on this PC');
  assert.equal(a.options[0].line, 'Finish in about 50 min — estimated $0.80, capped at $1.20');
  assert.equal(a.options[0].key, 'w1');
  assert.equal(timeText(3720), '1 h 02 min');
  assert.equal(timeText(2400), '40 min');
});

test('the choice: by key, and only if the review still offers it', () => {
  const a = accelerateOf(review(ACC));
  assert.equal(chosenAccelerate(a, 'w2').workers, 2);
  assert.equal(chosenAccelerate(a, 'w9'), null);
  assert.equal(chosenAccelerate(a, null), null);
  assert.equal(chosenAccelerate(null, 'w1'), null);
});

const plan = () => planOf({ selectedStopIds: [], review: { plan: { drone: { usd: 4, stopUsd: 5.2 }, streetview: [{ key: 'stops', newLoads: 10, withinFree: true, overUsd: 0 }], totalUsd: { stops: 6 } } } });

test('Go with the PC default sends neither field', () => {
  const p = goPatch(plan(), { now: 0 });
  assert.deepEqual(p.options, { streetview: 'stops', clips: false, drone: true });
  assert.equal('approvals.accelerateUsd' in p, false);
  assert.deepEqual(goPatch(plan(), { now: 0, accelerate: null }), p);
});

test('Go with a rented computer writes options.accelerate {workers, capUsd} and approvals.accelerateUsd = capUsd', () => {
  const choice = chosenAccelerate(accelerateOf(review(ACC)), 'w2');
  const p = goPatch(plan(), { now: 0, accelerate: choice });
  assert.deepEqual(p.options, { streetview: 'stops', clips: false, drone: true, accelerate: { workers: 2, capUsd: 3.75 } });
  assert.equal(p['approvals.accelerateUsd'], 3.75);
  assert.equal(p.status, 'go_requested');
  assert.equal(p.approval.totalUsd, 6, 'the plan’s own total is unchanged');
  assert.deepEqual(Object.keys(p).sort(), ['approval', 'approvals.accelerateUsd', 'options', 'status', 'updatedAt']);
  assert.throws(() => acceleratePatch({ workers: 0, capUsd: 2 }));
  assert.throws(() => acceleratePatch({ workers: 2, capUsd: 0 }));
  assert.throws(() => acceleratePatch({ workers: 5, capUsd: 2 }));
  assert.throws(() => acceleratePatch({ workers: 2, capUsd: 501 }));
  assert.deepEqual(acceleratePatch({ workers: 1, capUsd: 1.005 }).options.accelerate.capUsd, 1, 'rounded to cents as the approval is');
});

test('the Go button and the after-Go line name the extra spend in plain words', () => {
  assert.equal(goLabel('$6.00', null), 'Go: approve $6.00 and build');
  assert.equal(goLabel('$6.00', { capUsd: 3.75 }), 'Go: approve $6.00 and up to $3.75 for a rented computer');
  assert.equal(chosenNote({ options: { accelerate: { workers: 2, capUsd: 3.75 } } }), '2 rented computers will help with the film, for at most $3.75.');
  assert.equal(chosenNote({ options: { accelerate: { workers: 1, capUsd: 1.8 } } }), 'A rented computer will help with the film, for at most $1.80.');
  assert.equal(chosenNote({ options: { streetview: 'stops' } }), '');
  assert.equal(chosenNote(null), '');
});

test('the rules allow options.accelerate (1 to 4 workers, a capped amount) and approvals.accelerateUsd', () => {
  const rules = fs.readFileSync(new URL('../firestore.rules', import.meta.url), 'utf8');
  assert.ok(rules.includes("d.options.keys().hasOnly(['streetview', 'clips', 'drone', 'droneCruiseMps', 'accelerate'])"));
  assert.ok(rules.includes("d.options.accelerate.keys().hasOnly(['workers', 'capUsd'])"));
  assert.ok(rules.includes('d.options.accelerate.workers is int && d.options.accelerate.workers >= 1 && d.options.accelerate.workers <= 4'));
  assert.ok(rules.includes('usd(d.options.accelerate.capUsd)'));
  assert.ok(rules.includes("(!('accelerateUsd' in d.approvals) || usd(d.approvals.accelerateUsd))"));
});

test('the mock runner’s accelerate fixture is read by the screen’s model', () => {
  const a = accelerateOf(review(mockAccelerate(100 * 60 * 30)));
  assert.ok(a && a.options.length >= 1);
  assert.match(a.local.line, /^Render on this PC: about /);
  for (const o of a.options) assert.match(o.line, /^Finish about .+ sooner — estimated \$\d+\.\d\d, capped at \$\d+\.\d\d$/);
});
