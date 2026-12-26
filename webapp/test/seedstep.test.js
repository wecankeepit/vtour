import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';

import { isAreaFirst, seedPlan, seedCandidates, seedCase, chooseAlternative, initialSelection, isCustom, addStop, removeStop, byS, customChoice, countLine, seedReviewPatch, CUSTOM } from '../src/gen/seedstep.js';

// The wizard's area-first stop step (src/gen/seedstep.js), to worker3's contract version 1 (docs/VTOUR-GENERATE.md,
// "Area-first stop candidates in the request"): the plan, the route choices, the selection and its write. The
// corridor flow (no request.seed) is not this module's.

const A = { text: 'A', lat: 34.1, lon: -117.7 };
const B = { text: 'B', lat: 34.1, lon: -118.2 };
// Corridor row names (title, s, offRouteM, selected) plus the contract's additions.
const cand = (id, lon, s, extra = {}) => ({ id, title: `P ${id}`, lat: 34.1, lon, s, offRouteM: 100, kind: 'museum', grade: 'A', why: `why ${id}`, judgedOn: ['history'], notJudgedOn: [], ...extra });
const REQ = {
  status: 'candidates_ready', from: A, to: B, stopCount: 3, prompt: 'cheap dinners',
  seed: {
    mode: 'area',
    plan: { description: 'cheap places to eat', prompt: 'cheap dinners',
      criteria: [{ asks: 'cheap', judgedBy: null, judgedByParallel: 'price level', note: 'judged by the price level for 69 places; unjudged for the rest' },
        { asks: 'one-of-a-kind', judgedBy: ['OSM brand tag', 'name repeated'] }],
      filters: [{ asks: 'dinners', as: 'restaurants open in the evening' }], unjudged: ['cheap', 'delicious'], warning: 'NOT JUDGED: cheap, delicious.',
      stopsWanted: 1, stopsWantedWhy: 'dinner', position: 'end', positionWhy: 'dinner, before we arrive', version: 1 },
    area: { directRoadM: 50000, directSeconds: 1000, outline: [[-117.7, 34.0], [-118.2, 34.0], [-118.2, 34.2]] },
    lookups: { provider: 'parallel', searches: 12, cached: 3, usd: 0.06, stoppedBy: 'the day cap' }, spend: { geminiUsd: 0.004, parallelUsd: 0.06 },
    warnings: ['web lookups off (no answer)', 'grading capped at 50 places'],
  },
  candidates: [cand('c1', -117.8, 10000), cand('c2', -117.9, 20000, { notJudgedOn: ['cheap'], evidence: [{ url: 'https://timeout.com/x', site: 'timeout.com', title: 't', kind: 'citation' }, { url: null, site: 'nolink.com' }, { url: 'javascript:1', site: 'bad' }], parallel: { priceLevel: 1, rating: 'excellent' }, citedBy: ['timeout.com'], cappedAt: 'B' }),
    cand('c3', -118.0, 30000), cand('c4', -118.1, 40000), cand('bad', 'x', 1)],
  alternatives: [
    { key: 'interesting', label: 'Most interesting', rule: 'up to 1.4x', stops: ['c1', 'c4', 'c3'], driveS: 1400, driveM: 26000, line: [[-117.7, 34.1], [-118.2, 34.1]], estimates: { droneMin: 30 }, note: '3 stops need 1.53x; shown at that' },
    { key: 'balanced', label: 'Balanced', stops: ['c3'], driveS: 1100, line: [[-117.7, 34.1], [-118.2, 34.1]] },
    { key: 'direct', label: 'Most direct', stops: ['c3'], sameAs: 'balanced' },
  ],
  defaultKey: 'interesting',
};

test('area-first only with request.seed; the corridor request is not', () => {
  assert.equal(isAreaFirst(REQ), true);
  assert.equal(isAreaFirst({ candidates: [] }), false);
  assert.equal(isAreaFirst({ seed: null }), false);
});

test('the plan (seed.plan): read as, each criterion with what judged it, the unjudged, filters, position, warnings, costs', () => {
  const p = seedPlan(REQ.seed);
  assert.equal(p.readAs, 'cheap places to eat');
  assert.deepEqual(p.criteria.map((c) => [c.text, c.judgedBy, c.unjudged]), [['cheap', '', true], ['one-of-a-kind', 'OSM brand tag, name repeated', false], ['delicious', '', true]]);
  assert.equal(p.criteria[0].partly, 'price level');
  assert.match(p.criteria[0].note, /69 places/);
  assert.deepEqual(p.unjudged, ['cheap', 'delicious']);
  assert.deepEqual(p.filters, [{ asks: 'dinners', as: 'restaurants open in the evening' }]);
  assert.equal(p.planWarning, 'NOT JUDGED: cheap, delicious.');
  assert.deepEqual(p.stageWarnings, ['web lookups off (no answer)', 'grading capped at 50 places'], 'every stage skipped or cut short');
  assert.deepEqual(p.implied, { n: 1, why: 'dinner' });
  assert.deepEqual(p.position, { where: 'end', text: 'toward the end', why: 'dinner, before we arrive' });
  assert.equal(p.costs, 'lookups by parallel, 12 searches, 3 from the cache, $0.060, stopped by the day cap · spent on this request: grading $0.004, Parallel $0.060');
  assert.equal(seedPlan({ plan: { stopsWanted: null, position: 'nowhere' } }).position, null);
  assert.equal(seedPlan({ plan: {} }).implied, null);
  assert.equal(seedPlan({ plan: { criteria: [{ asks: 'x', judgedBy: 'y' }], unjudged: ['x'] } }).criteria[0].unjudged, true, 'listed as unjudged wins');
  assert.deepEqual(seedPlan({ criteria: [{ asks: 'flat' }] }).criteria.map((c) => c.text), ['flat'], 'a seed without plan (the dry run) reads as the plan');
});

test('candidates (corridor row names + additions): evidence with a url only, Parallel’s facts, capped grade, cited by', () => {
  const l = seedCandidates(REQ);
  assert.deepEqual(l.map((x) => x.id), ['c1', 'c2', 'c3', 'c4']);
  const c2 = l[1];
  assert.equal(c2.title, 'P c2');
  assert.equal(c2.s, 20000);
  assert.deepEqual(c2.notJudgedOn, ['cheap']);
  assert.deepEqual(c2.evidence, [{ label: 'timeout.com', url: 'https://timeout.com/x' }], 'links only: a null url and javascript: left out');
  assert.equal(c2.parallel, 'price level 1 of 4 · rating excellent');
  assert.equal(c2.cappedAt, 'B');
  assert.deepEqual(c2.citedBy, ['timeout.com']);
  assert.deepEqual(seedCandidates({ candidates: [{ id: 'w', title: 'W', lat: 1, lon: 1, source: 'Wikipedia', sourceUrl: 'https://en.wikipedia.org/wiki/W' }] })[0].evidence, [{ label: 'Wikipedia', url: 'https://en.wikipedia.org/wiki/W' }]);
});

test('the route choices in the request’s order, sameAs said once, the default preselected in ITS order, direct from seed.area', () => {
  const c = seedCase(REQ);
  assert.deepEqual(c.choices.map((x) => x.key), ['interesting', 'balanced', 'direct']);
  assert.equal(c.defaultKey, 'interesting');
  assert.deepEqual(c.choices[0].stops.map((s) => s.id), ['c1', 'c4', 'c3'], 'drive order kept');
  assert.equal(c.choices[0].note, '3 stops need 1.53x; shown at that');
  assert.equal(c.choices[2].sameAs, 'balanced');
  assert.equal(c.directS, 1000);
  assert.equal(c.directM, 50000);
  assert.equal(seedCase({ ...REQ, defaultKey: 'nope' }).defaultKey, 'interesting');
  assert.equal(seedCase({ ...REQ, defaultKey: 'balanced' }).defaultKey, 'balanced');
  assert.deepEqual(initialSelection(REQ, c), { key: 'interesting', ids: ['c1', 'c4', 'c3'] });
});

test('hand changes fall back to the order by s; untouched keeps the route’s own order', () => {
  const c = seedCase(REQ);
  let sel = chooseAlternative(c, 'interesting');
  assert.equal(isCustom(c, sel), false);
  sel = addStop(c, sel, 'c2');
  assert.deepEqual(sel.ids, ['c1', 'c2', 'c3', 'c4'], 'by s after a hand change');
  assert.equal(isCustom(c, sel), true);
  assert.deepEqual(addStop(c, sel, 'c2'), sel, 'already in');
  assert.deepEqual(addStop(c, sel, 'nope'), sel, 'unknown');
  sel = removeStop(c, sel, 'c2');
  assert.deepEqual(sel.ids, ['c1', 'c3', 'c4']);
  assert.equal(isCustom(c, sel), true, 'the same stops in another order than the route’s: custom');
  assert.deepEqual(chooseAlternative(c, 'interesting').ids, ['c1', 'c4', 'c3'], 'choosing it again restores its order');
  assert.deepEqual(byS(c, ['c4', 'c1', 'c3']), ['c1', 'c3', 'c4']);
  const noS = seedCase({ ...REQ, candidates: REQ.candidates.map((x) => ({ ...x, s: undefined })) });
  assert.deepEqual(byS(noS, ['c4', 'c1', 'c3']), ['c1', 'c3', 'c4'], 'without s: along A to B');
  const cc = customChoice(c, { key: 'interesting', ids: ['c4', 'c1'] });
  assert.equal(cc.key, CUSTOM);
  assert.deepEqual(cc.stops.map((s) => s.id), ['c4', 'c1']);
  assert.deepEqual(cc.line, []);
});

test('the stop count: the requester’s target, and what the prompt implies when it says its own', () => {
  const c = seedCase(REQ);
  const p = seedPlan(REQ.seed);
  const l = countLine(REQ, p, chooseAlternative(c, 'interesting'));
  assert.equal(l.text, '3 stops chosen · your target 3 · the prompt implies 1 stop (dinner)');
  assert.equal(l.base, '3 stops chosen · your target 3');
  assert.equal(l.differs, true);
  const plain = countLine({ stopCount: 5 }, seedPlan({}), { ids: ['a'] });
  assert.equal(plain.text, '1 stop chosen · your target 5');
  assert.equal(plain.offTarget, true);
});

test('Review tour: untouched, the route’s order and key; after a hand change, by s and custom', () => {
  const c = seedCase(REQ);
  assert.deepEqual(seedReviewPatch(c, chooseAlternative(c, 'interesting'), 0),
    { selectedStopIds: ['c1', 'c4', 'c3'], selectedAlternative: 'interesting', status: 'review_requested', updatedAt: '1970-01-01T00:00:00.000Z' });
  const q = seedReviewPatch(c, removeStop(c, chooseAlternative(c, 'interesting'), 'c4'), 0);
  assert.deepEqual(q.selectedStopIds, ['c1', 'c3']);
  assert.equal(q.selectedAlternative, 'custom');
  assert.throws(() => seedReviewPatch(c, { key: 'interesting', ids: ['zz'] }), /Unknown stop/);
  assert.deepEqual(initialSelection({ ...REQ, status: 'review_ready', selectedStopIds: ['c4', 'c1'], selectedAlternative: 'custom' }, c), { key: CUSTOM, ids: ['c4', 'c1'] });
  assert.deepEqual(initialSelection({ ...REQ, status: 'review_ready', selectedStopIds: ['c3'], selectedAlternative: 'balanced' }, c), { key: 'balanced', ids: ['c3'] });
});

test('the rules let the app write selectedAlternative on update: a key or custom, 40 characters at most', () => {
  const rules = fs.readFileSync(new URL('../firestore.rules', import.meta.url), 'utf8');
  assert.ok(rules.includes("(!('selectedAlternative' in d) || (str(d.selectedAlternative, 40) && d.selectedAlternative.matches('^[A-Za-z0-9_-]+$')))"));
  assert.ok(rules.includes("'selectedStopIds', 'selectedAlternative', 'approvals'"));
  assert.ok(!/allow create:[^;]*selectedAlternative/.test(rules), 'not on create');
  for (const k of ['interesting', 'interestingSlack', 'custom', 'a'.repeat(40)]) assert.match(k, /^[A-Za-z0-9_-]+$/);
});

test('the dev fixtures (contract v1, from the dry run): no prompt', () => {
  const read = (n) => JSON.parse(fs.readFileSync(new URL(`../dev/seedstep-fixtures/${n}.json`, import.meta.url), 'utf8'));
  for (const n of ['la-default']) {
    const d = read(n);
    assert.equal(d.seed.mode, 'area');
    assert.equal(d.seed.plan.version, 1);
    assert.ok(JSON.stringify(d).length < 800000, 'under the stage’s 800 KB');
    const ids = new Set(d.candidates.map((x) => x.id));
    for (const a of d.alternatives) for (const id of a.stops) assert.ok(ids.has(id), `${n}: ${id} in candidates`);
    assert.ok(d.candidates.every((x) => /^[A-Za-z0-9_-]{1,40}$/.test(x.id) && x.title && Number.isFinite(x.s)));
    assert.deepEqual(d.candidates.filter((x) => x.selected).map((x) => x.id).sort(), d.alternatives.find((a) => a.key === d.defaultKey).stops.slice().sort());
  }
  const c = seedCase(read('la-default'));
  assert.ok(c.list.length >= 150);
  assert.deepEqual(c.choices.map((x) => x.key), ['interesting', 'balanced', 'direct']);
});
