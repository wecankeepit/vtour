import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';

import { caseOf, planView, promptShort, scoreShare, fmtDur, fmtLen, totalsOf, estimateLines, pairsOf, indexOf, caseFromUrl, caseLabel, safeUrl, CHOICES } from '../src/seed/model.js';
import { routeOf } from '../src/gen/route.js';
import { seedIndex } from '../dev/seedindex.mjs';

// The seedlab review page's model (src/seed/model.js): the dry run's two files per case read into what the
// page shows, never thrown on, and its numbers.

const CANDS = {
  case: 'la-default', mode: 'ride', prompt: '', from: { lat: 34.1, lon: -117.7, label: 'Claremont' }, to: { lat: 34.0, lon: -118.2, label: 'LA' },
  area: { factor: 1.5, outline: [[-117.7, 34.1], [-118.2, 34.0], [-118.0, 34.2]] },
  candidates: [
    { id: 'a', name: 'Alpha', lat: 34.05, lon: -117.9, kind: 'museum', score: 0.9, grade: 'A', why: 'w', sourceUrl: 'https://example.org/a', atlasObscura: true },
    { id: 'b', name: 'Beta', lat: 34.06, lon: -118.0, score: 0.3, sourceUrl: 'javascript:alert(1)' },
    { id: 'c', name: 'Bad', lat: 'x', lon: 1 },
    { id: 'd', name: 'Far', lat: 95, lon: 1 },
  ],
  currentStops: [{ name: 'Old stop', lat: 34.07, lon: -117.8 }],
};
const ROUTES = {
  case: 'la-default', directS: 3600, directM: 50000,
  alternatives: [
    { key: 'direct', budget: 1.05, driveS: 3700, driveM: 51000, interest: 0.3, stops: [{ id: 'b', name: 'Beta', lat: 34.06, lon: -118.0, addedS: 100 }], line: [[-117.7, 34.1], [-118.2, 34.0]] },
    { key: 'interesting', budget: 1.4, driveS: 5000, driveM: 62000, interest: 1.2, stops: [{ id: 'a', addedS: 600, toBS: 1800 }, { id: 'b', name: 'Beta', lat: 34.06, lon: -118.0 }],
      line: [[-117.7, 34.1], [-117.9, 34.05], ['x', 1], [-118.2, 34.0]], estimates: { droneUsd: 4.512, stopPanos: 10, ok: true } },
    { key: 'interesting', budget: 9 },
  ],
  current: { interest: 0.5, driveS: 3600, driveM: 50000, stops: [{ id: 'a', name: 'Alpha', lat: 34.05, lon: -117.9 }] },
};

test('case: candidates kept when placed, links only http(s), choices in order with the live tour last', () => {
  const c = caseOf(CANDS, ROUTES);
  assert.deepEqual(c.candidates.map((x) => x.id), ['a', 'b']);
  assert.equal(c.byId.get('a').sourceUrl, 'https://example.org/a');
  assert.equal(c.byId.get('b').sourceUrl, null, 'no javascript: link');
  assert.equal(c.maxScore, 0.9);
  assert.equal(c.minScore, 0.3);
  assert.deepEqual(c.choices.map((x) => x.key), ['direct', 'interesting', 'current'], 'the file’s order; a repeated key once; the live tour last');
  const it = c.choices[1];
  assert.equal(it.color, CHOICES[0].color);
  assert.equal(it.stops[0].name, 'Alpha', 'a stop by id takes the candidate’s name and place');
  assert.equal(it.stops[0].lat, 34.05);
  assert.equal(it.stops[0].score, 0.9);
  assert.equal(it.stops[0].candidate.why, 'w');
  assert.equal(it.line.length, 3, 'a bad line point dropped');
  assert.equal(c.choices[2].live, true);
  assert.equal(c.choices[2].stops[0].name, 'Alpha');
  assert.equal(c.directS, 3600);
  assert.equal(c.area.outline.length, 3);
});

test('choices: any keys in the file’s order with their label and rule; sameAs said, drawn as the other', () => {
  const r = { directS: 100, alternatives: [
    { key: 'interestingOnTheWay', label: 'On the way', rule: 'no stop past B or behind A', stops: [{ id: 'a' }], line: [[0, 0], [1, 1]] },
    { key: 'interesting', stops: [{ id: 'a' }, { id: 'b' }], line: [[0, 0], [2, 2]] },
    { key: 'interestingSlack', label: 'Start slack', sameAs: 'interesting', line: [[0, 0], [2, 2]] },
    { key: 'scenicNew', label: 'Scenic', rule: 'r', line: [[0, 0], [3, 3]] },
    { key: 'ghost', sameAs: 'nowhere' },
    { key: 'bad key!' },
  ] };
  const c = caseOf(CANDS, r);
  assert.deepEqual(c.choices.map((x) => x.key), ['interestingOnTheWay', 'interesting', 'interestingSlack', 'scenicNew', 'ghost', 'alt6', 'current']);
  const [otw, it, slack, scenic, ghost] = c.choices;
  assert.equal(otw.label, 'On the way');
  assert.equal(otw.rule, 'no stop past B or behind A');
  assert.equal(it.label, 'Most interesting', 'a known key without a label');
  assert.equal(scenic.label, 'Scenic');
  assert.equal(slack.sameAs, 'interesting');
  assert.equal(slack.drawKey, 'interesting');
  assert.equal(slack.sameLabel, 'Most interesting');
  assert.equal(slack.stops.length, 2, 'its stops are the other’s');
  assert.equal(ghost.sameAs, null, 'sameAs a key not in the list: drawn as itself');
  assert.equal(ghost.drawKey, 'ghost');
  assert.equal(new Set(c.choices.map((x) => x.color)).size, c.choices.length, 'a colour each');
  assert.equal(c.choices.at(-1).live, true);
});

test('a stop the start slack let in is marked by letInBySlack (worker2), nothing else', () => {
  const c = caseOf(CANDS, { alternatives: [{ key: 'interestingSlack', stops: [{ id: 'a', letInBySlack: true }, { id: 'b', slack: true }, { id: 'b', letInBySlack: false }] }] });
  assert.deepEqual(c.choices[0].stops.map((s) => s.slack), [true, false, false]);
});

test('case: half a run still shows (no routes, junk, currentStops only)', () => {
  const only = caseOf(CANDS, null);
  assert.deepEqual(only.choices.map((x) => x.key), ['current'], 'the candidates file’s currentStops');
  assert.equal(only.choices[0].stops[0].name, 'Old stop');
  const junk = caseOf({ candidates: 'no' }, { alternatives: {} });
  assert.deepEqual(junk.candidates, []);
  assert.deepEqual(junk.choices, []);
  assert.equal(junk.maxScore, null);
  assert.doesNotThrow(() => caseOf(null, null));
});

test('numbers: score share, durations, lengths, totals against direct, estimates', () => {
  assert.equal(scoreShare(0.9, 0.3, 0.9), 1);
  assert.equal(scoreShare(0.3, 0.3, 0.9), 0);
  assert.equal(scoreShare(0.6, 0.6, 0.6), 0.5, 'no spread');
  assert.equal(scoreShare(null, 0, 1), 0);
  assert.equal(fmtDur(45), '45 s');
  assert.equal(fmtDur(1080), '18 min');
  assert.equal(fmtDur(4320), '1 h 12 min');
  assert.equal(fmtDur(7200), '2 h');
  assert.equal(fmtDur(-600), '−10 min');
  assert.equal(fmtDur(null), '');
  assert.equal(fmtLen(850), '850 m');
  assert.equal(fmtLen(12400), '12.4 km');
  const c = caseOf(CANDS, ROUTES);
  const t = totalsOf(c.choices[1], c);
  assert.equal(t.time, '1 h 23 min');
  assert.equal(t.ratio, 1.39);
  assert.equal(t.vsTime, '+23 min (1.39× direct)');
  assert.equal(t.vsLength, '+12.0 km');
  assert.equal(totalsOf({ driveS: null }, c).vsTime, '');
  assert.deepEqual(estimateLines(c.choices[1].estimates), [{ label: 'Drone usd', value: '4.51' }, { label: 'Stop panos', value: '10' }, { label: 'Ok', value: 'yes' }]);
  assert.deepEqual(estimateLines(null), []);
});

test('index, pairs (same A and B flip), the URL, labels, safe links', () => {
  const idx = indexOf({ cases: [
    { case: 'la-default', from: { lat: 34.1001, lon: -117.7 }, to: { lat: 34, lon: -118.2 } },
    { case: 'la-atlas', prompt: 'points of interest along the lines of Atlas Obscura', from: { lat: 34.1, lon: -117.7004 }, to: { lat: 34, lon: -118.2 } },
    { case: 'kardamyli-default', from: { lat: 36.9, lon: 22.2 }, to: { lat: 36.8, lon: 22.3 } },
    { case: '../evil' }, { nope: 1 },
  ] });
  assert.deepEqual(idx.map((e) => e.case), ['la-default', 'la-atlas', 'kardamyli-default'], 'a case name the page accepts only');
  const p = pairsOf(idx);
  assert.deepEqual(p.get('la-default'), ['la-atlas']);
  assert.deepEqual(p.get('la-atlas'), ['la-default']);
  assert.equal(p.has('kardamyli-default'), false);
  assert.equal(caseFromUrl('?seedlab=la-atlas', ''), 'la-atlas');
  assert.equal(caseFromUrl('?seedlab=1', ''), '');
  assert.equal(caseFromUrl('', '#seedlab/kardamyli-default'), 'kardamyli-default');
  assert.equal(caseFromUrl('?tour=x', ''), '');
  assert.match(caseLabel(idx[1]), /“points of interest along the lines of At…”$/);
  assert.equal(caseLabel({ case: 'x', label: 'LA · fixture' }), 'LA · fixture');
  assert.equal(safeUrl('ftp://x'), null);
});

test('route: ?seedlab and #seedlab open the review; the other places stay theirs', () => {
  assert.deepEqual(routeOf('', '?seedlab=la-default'), { screen: 'seedlab', id: null });
  assert.deepEqual(routeOf('#seedlab/la-atlas', ''), { screen: 'seedlab', id: 'la-atlas' });
  assert.deepEqual(routeOf('#seedlab', ''), { screen: 'seedlab', id: null });
  assert.deepEqual(routeOf('#library', '?seedlab=la-default'), { screen: 'library' }, 'the nav leaves it');
  assert.deepEqual(routeOf('#play', '?seedlab=la-default'), { screen: 'app' });
  assert.deepEqual(routeOf('', ''), { screen: 'app' });
  assert.deepEqual(routeOf('#new/abc'), { screen: 'newtour', id: 'abc' });
});

test('plan: criteria with what judged them, the unjudged marked; stops wanted; fame weighting apart', () => {
  const v = planView({ criteria: [{ text: 'cheap', judgedBy: null }, { text: 'delicious', judgedBy: '' }, { text: 'one-of-a-kind', judgedBy: 'not a chain' }, 'dinners', { judgedBy: 'x' }],
    stopsWanted: 6, fameWeight: 0.15, notabilityFrom: 'sitelinks', radiusKm: 2 });
  assert.deepEqual(v.criteria.map((c) => [c.text, c.judgedBy, c.unjudged]), [['cheap', null, true], ['delicious', null, true], ['one-of-a-kind', 'not a chain', false], ['dinners', null, true]]);
  assert.equal(v.unjudged, 3);
  assert.equal(v.stopsWanted, 6);
  assert.deepEqual(v.fame, [{ label: 'Fame weight', value: '0.15' }, { label: 'Notability from', value: 'sitelinks' }]);
  assert.deepEqual(v.other, [{ label: 'Radius km', value: '2' }]);
  assert.equal(planView(null), null);
  assert.deepEqual(planView({}).criteria, []);
  assert.equal(caseOf({ ...CANDS, plan: { criteria: [{ text: 'a', judgedBy: null }] } }, null).planView.unjudged, 1);
  assert.equal(promptShort({ prompt: '' }), 'no prompt');
  assert.equal(promptShort({ prompt: 'cheap and delicious one-of-a-kind dinners' }), 'cheap and delicious one-of…');
});

test('the dev fixtures read as cases: four, the LA three flip, every choice drawn', () => {
  const dir = new URL('../dev/seedlab-fixtures/', import.meta.url);
  const idx = indexOf(seedIndex(dir.pathname.replace(/^\/([A-Z]:)/, '$1')));
  assert.deepEqual(idx.map((e) => e.case).sort(), ['kardamyli-default', 'la-atlas', 'la-default', 'la-dinners']);
  assert.deepEqual(pairsOf(idx).get('la-default'), ['la-atlas', 'la-dinners']);
  for (const e of idx) {
    const read = (f) => JSON.parse(fs.readFileSync(new URL(`${e.case}/${f}`, dir), 'utf8'));
    const c = caseOf(read('candidates.json'), read('routes.json'));
    assert.ok(c.candidates.length > (e.case === 'la-dinners' ? 4900 : 100), e.case);
    assert.deepEqual(c.choices.map((x) => x.key), ['interesting', 'balanced', 'direct', 'current'], e.case);
    for (const ch of c.choices) assert.ok(ch.stops.length > 0, `${e.case} ${ch.key}`);
    assert.ok(c.choices.slice(0, 3).every((ch) => ch.line.length > 1));
    assert.ok(c.area.outline.length > 10);
  }
});
