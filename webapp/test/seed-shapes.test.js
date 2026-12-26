import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';

import { lineOf, listOf } from '../src/seed/model.js';
import { areaGeo, choicesGeo, candidatesGeo, EMPTY } from '../src/seed/mapData.js';
import { isAreaFirst, seedCase, seedPlan, criterionLine, estimatesPlain } from '../src/gen/seedstep.js';

// Contract 1.1 (docs/VTOUR-GENERATE.md): a request document holds lines and the outline as [{lat, lon}] maps (as
// route.line; Firestore refuses arrays inside arrays) and any other nested array as {items: [...]}. The seedlab
// page still reads the bucket files' [[lon, lat]]. And the stop step's wording: three states for a criterion, the
// estimates in one plain line.

const LL = [[-117.7, 34.1], [-117.9, 34.0], [-118.2, 34.1]];
const OBJ = LL.map(([lon, lat]) => ({ lat, lon }));

test('lines and outlines read in every shape: [[lon, lat]], [{lat, lon}], {items}, pairs as {items}', () => {
  assert.deepEqual(lineOf(LL), LL);
  assert.deepEqual(lineOf(OBJ), LL);
  assert.deepEqual(lineOf({ items: OBJ }), LL);
  assert.deepEqual(lineOf({ items: LL.map((p) => ({ items: p })) }), LL);
  assert.deepEqual(lineOf([{ lat: 'x', lon: 1 }, null, [1]]), []);
  assert.deepEqual(lineOf(null), []);
  assert.deepEqual(listOf({ items: [1, 2] }), [1, 2]);
  assert.deepEqual(listOf('no'), []);
});

test('the map’s GeoJSON (routeMap) from a request’s [{lat, lon}] lines and outline', () => {
  const ring = areaGeo(OBJ);
  assert.deepEqual(ring.geometry.coordinates[0], [...LL, LL[0]], 'closed');
  assert.equal(areaGeo([{ lat: 1, lon: 1 }]), EMPTY);
  const g = choicesGeo([{ key: 'a', color: '#f00', line: OBJ }, { key: 'b', color: '#0f0', line: { items: OBJ } }, { key: 'c', line: OBJ, sameAs: 'a' }, { key: 'd', line: [OBJ[0]] }]);
  assert.deepEqual(g.features.map((f) => f.properties.key), ['a', 'b'], 'sameAs and a one-point line not drawn');
  assert.deepEqual(g.features[0].geometry.coordinates, LL);
  const dots = candidatesGeo({ candidates: [{ id: 'x', lat: 1, lon: 2, score: 1 }, { id: 'y', lat: 1, lon: 2, score: 0 }], minScore: 0, maxScore: 1 });
  assert.deepEqual(dots.features.map((f) => f.properties.id), ['y', 'x'], 'the best drawn last');
});

test('the stop step reads a 1.1 request: lines and outline as {lat, lon}, alternatives and stops as {items}', () => {
  const req = {
    from: { text: 'A', lat: 34.1, lon: -117.7 }, to: { text: 'B', lat: 34.1, lon: -118.2 },
    seed: { mode: 'area', plan: {}, area: { directSeconds: 1000, directRoadM: 50000, outline: OBJ } },
    candidates: [{ id: 'c1', title: 'C1', lat: 34.0, lon: -117.9, s: 1 }],
    alternatives: { items: [{ key: 'interesting', label: 'Most interesting', stops: { items: ['c1'] }, line: OBJ }] }, defaultKey: 'interesting',
  };
  const c = seedCase(req);
  assert.deepEqual(c.choices[0].line, LL);
  assert.deepEqual(c.choices[0].stops.map((s) => s.id), ['c1']);
  assert.deepEqual(c.area.outline, LL);
  assert.deepEqual(choicesGeo(c.choices).features[0].geometry.coordinates, LL);
});

test('a failed area stage falls back to corridor stops (seed.mode corridor): the corridor step, not this one', () => {
  assert.equal(isAreaFirst({ seed: { mode: 'corridor', warnings: ['area-first seeding failed (overpass down); corridor stops instead'] } }), false);
  assert.equal(isAreaFirst({ seed: { mode: 'area' } }), true);
  assert.equal(isAreaFirst({ seed: { plan: {} } }), true, 'no mode (the dry run) counts as area');
});

test('a criterion in three states: judged, judged for some places (amber), not judged (red)', () => {
  const p = seedPlan({ plan: { criteria: [
    { asks: 'one-of-a-kind', judgedBy: ['OSM brand tag'] },
    { asks: 'cheap', judgedBy: null, judgedByParallel: 'price level from Parallel Places', parallelPlaces: 69, ofPlaces: 254 },
    { asks: 'delicious', judgedBy: null, judgedByParallel: 'rating tier from Parallel Places', parallelPlaces: 253 },
    { asks: 'romantic', judgedBy: null },
  ], unjudged: ['cheap', 'delicious', 'romantic'] } });
  assert.deepEqual(p.criteria.map((c) => c.state), ['judged', 'partly', 'partly', 'unjudged']);
  assert.deepEqual(p.criteria.map((c) => c.line), [
    'judged by OSM brand tag',
    'Judged for 69 of 254 places by the price level from Parallel Places; not judged for the rest',
    'Judged for 253 places by the rating tier from Parallel Places; not judged for the rest',
    'Not judged: nothing we hold states this',
  ]);
  assert.equal(criterionLine({ state: 'partly', partly: 'price level', some: null, of: null }), 'Judged for some places by the price level; not judged for the rest');
});

test('the estimates in one plain line, as the review says costs: no rates, no internal counts', () => {
  assert.equal(estimatesPlain({ routeKm: 60.44, streetViewLoads: 2626, stopPanos: 27, insetPanos: 2599, droneMin: 104, droneMps: 10, airgpuHours: 4.92, airgpuUsd: 5.65, airgpuRatePerHourUsd: 1.15 }),
    'About 104 min of drone film (about $5.65 of AirGPU) · about 2,600 Street View loads');
  assert.equal(estimatesPlain({ streetViewLoads: 140 }), 'About 140 Street View loads');
  assert.equal(estimatesPlain({ streetViewLoads: 87, airgpuUsd: 2 }), 'About $2.00 of AirGPU · about 87 Street View loads');
  assert.equal(estimatesPlain(null), '');
});

test('the fixtures are in the 1.1 shape, and the stretched route (choice.json) says its note', () => {
  for (const n of ['la-default', 'la-default-choice']) {
    const d = JSON.parse(fs.readFileSync(new URL(`../dev/seedstep-fixtures/${n}.json`, import.meta.url), 'utf8'));
    const nested = (x) => Array.isArray(x) ? x.some((y) => Array.isArray(y) || nested(y)) : x && typeof x === 'object' ? Object.values(x).some(nested) : false;
    assert.equal(nested(d), false, `${n}: no array inside an array (Firestore)`);
    assert.ok(d.alternatives.every((a) => a.line.every((p) => Number.isFinite(p.lat) && Number.isFinite(p.lon))), n);
    assert.ok(d.seed.area.outline.every((p) => Number.isFinite(p.lat)), n);
  }
  const d = JSON.parse(fs.readFileSync(new URL('../dev/seedstep-fixtures/la-default-choice.json', import.meta.url), 'utf8'));
  const c = seedCase(d);
  assert.deepEqual(c.choices.map((x) => x.key), ['interesting', 'fewer']);
  assert.match(c.choices[0].note, /^7 stops need 1\.53x; shown at that/);
  assert.equal(c.choices[0].stops.length, 7);
  assert.ok(c.choices[0].line.length > 10);
});
