import assert from 'node:assert/strict';
import test from 'node:test';

import { ambientIndex, visibleAt, viewPoint, placeLabels, labelAt, labelBudget, minImportance, safeWikiUrl, LABEL_BUDGET } from '../src/tour/ambient.js';
import * as AMB_MOD from '../src/tour/ambient.js';

// worker3's ambient.json and worker2's ambient-view.json, as agreed (2026-11-22).
const AMB = { places: [
  { id: 'wd-Q1', kind: 'settlement', kindLabel: 'village', title: 'Kardamyli', titleOriginal: 'Καρδαμύλη', importance: 0.82, wikipedia: { url: 'https://en.wikipedia.org/wiki/Kardamyli', extract: 'A village.' } },
  { id: 'wd-Q2', kind: 'peak', kindLabel: 'peak', title: 'Taygetus', importance: 0.7 },
  { id: 'osm-n3', kind: 'church', kindLabel: 'chapel', title: 'Agios Spyridon', importance: 0.2 },
] };
const VIEW = { places: ['wd-Q1', 'osm-n3', 'wd-Q2', 'gone'], dot: [[36.888, 22.232, 47], [36.89, 22.24, 60], [37.0, 22.3, 1559], [0, 0, 0]],
  drone: { visible: [[1, 30, 40], [0, 10, 20], [0, 25, 35], [3, 0, 99]] },
  panos: { inset: { insetA: [[0, 90, 2, 120], [1, 180, -1, 80]] }, stops: { p7: [[2, 45, 8, 13000]] } } };

test('the two files joined by id; the drone view\'s places at a base-film time', () => {
  const ix = ambientIndex(AMB, VIEW);
  assert.equal(ix.n, 4);
  assert.equal(ix.place(0).title, 'Kardamyli');
  assert.equal(ix.place(3), null, 'a view place with no entry in ambient.json is left out');
  assert.deepEqual(ix.dot(2), [37.0, 22.3, 1559]);
  const ids = (t) => visibleAt(ix, t).map((x) => x.i).sort();
  assert.deepEqual(ids(5), []);
  assert.deepEqual(ids(15), [0]);
  assert.deepEqual(ids(32), [0, 1]);
  assert.deepEqual(ids(41), []);
  assert.deepEqual(visibleAt(ix, 15)[0].dot, [36.888, 22.232, 47], 'the own dot of the place');
  assert.equal(ix.panos.get('insetA').length, 2);
  assert.equal(ix.panos.get('p7')[0][3], 13000, 'stop panoramas too, a far peak among them');
});

test('in the inset: a place at its bearing and elevation from the panorama, turning with the look', () => {
  const look = { yaw: 90, pitch: 0, hfov: 80, vfov: 50, w: 400, h: 250 };
  const p = viewPoint(90, 0, look);
  assert.ok(Math.abs(p.x - 200) < 1e-9 && Math.abs(p.y - 125) < 1e-9, 'straight ahead: the centre');
  const up = viewPoint(90, 10, look);
  assert.ok(up.y < 125, 'higher: above the centre');
  const right = viewPoint(110, 0, look);
  assert.ok(Math.abs(right.x - (200 + 200 * Math.tan((20 * Math.PI) / 180) / Math.tan((40 * Math.PI) / 180))) < 1e-9, 'perspective to the right');
  assert.equal(viewPoint(270, 0, look), null, 'behind');
  assert.equal(viewPoint(140, 0, look), null, 'outside the view');
  // Dragged 90 degrees left: what was ahead is now off to the right edge (outside 40 degrees).
  assert.equal(viewPoint(90, 0, { ...look, yaw: 0 }), null);
  assert.ok(viewPoint(20, 0, { ...look, yaw: 0 }).x > 200);
});

const measure = (t) => t.length * 7;
test('a budget of labels: the most important first, none overlapping, inside the panel, off the avoided rects', () => {
  // 30 places in a cluster: no more than the budget, no two cards overlapping.
  const cands = Array.from({ length: 30 }, (_, k) => ({ i: k, x: 100 + (k % 6) * 120, y: 100 + Math.floor(k / 6) * 80, importance: 1 - k / 30, dist: 500, title: `Place ${k}`, detail: 'village' }));
  const placed = placeLabels(cands, { w: 960, h: 540, budget: LABEL_BUDGET, measure });
  assert.ok(placed.length <= LABEL_BUDGET && placed.length >= 6, `${placed.length}`);
  assert.equal(placed[0].i, 0, 'the most important first');
  for (let a = 0; a < placed.length; a += 1) {
    const A = placed[a].box;
    assert.ok(A.x >= 0 && A.y >= 0 && A.x + A.w <= 960 && A.y + A.h <= 540);
    for (let b = a + 1; b < placed.length; b += 1) {
      const B = placed[b].box;
      assert.ok(!(A.x < B.x + B.w && B.x < A.x + A.w && A.y < B.y + B.h && B.y < A.y + A.h), `${a} and ${b} overlap`);
    }
  }
  // An avoided rect (the HUD): no card in it.
  const avoid = [{ x: 0, y: 0, w: 960, h: 200 }];
  for (const p of placeLabels(cands, { w: 960, h: 540, measure, avoid })) assert.ok(p.box.y >= 200 && p.y >= 200);
  // At speed: fewer, and only the important.
  assert.equal(labelBudget(5), LABEL_BUDGET);
  assert.equal(labelBudget(27.8), 6);
  assert.equal(labelBudget(250), 3);
  const fast = placeLabels(cands, { w: 960, h: 540, budget: labelBudget(250), measure, minImp: minImportance(250) });
  assert.ok(fast.length <= 3 && fast.every((p) => p.importance >= 0.55));
});

test('a click on a dot or a card finds its label; only Wikipedia links open', () => {
  const placed = placeLabels([{ i: 4, x: 300, y: 300, importance: 0.5, dist: 100, title: 'Kardamyli', detail: 'village' }], { w: 960, h: 540, measure });
  const b = placed[0].box;
  assert.equal(labelAt(placed, 302, 299).i, 4, 'the dot');
  assert.equal(labelAt(placed, b.x + 5, b.y + 5).i, 4, 'the card');
  assert.equal(labelAt(placed, 900, 50), null);
  assert.equal(safeWikiUrl('https://en.wikipedia.org/wiki/Kardamyli'), 'https://en.wikipedia.org/wiki/Kardamyli');
  assert.equal(safeWikiUrl('https://el.m.wikipedia.org/wiki/x'), 'https://el.m.wikipedia.org/wiki/x');
  assert.equal(safeWikiUrl('http://en.wikipedia.org/wiki/x'), null);
  assert.equal(safeWikiUrl('https://evil.example/wikipedia.org'), null);
  assert.equal(safeWikiUrl('javascript:alert(1)'), null);
});

// The owner's screenshot at Kardamyli's start (2026-11-22): the inset's panorama TAiVFkRzWjTz0jbev7nJ0g
// (heading 320.6, its default look) has three places in view within 85 px of one another; only one or two
// labels showed (the Bust of Captain Zakas lost on overlap, and its title is wider than the inset).
test('Kardamyli start: all three places in view are labelled, stacked, none covering another\'s dot', () => {
  const w = 376;
  const h = 217;
  const look = { yaw: 320.6, pitch: 0, hfov: 80, vfov: (2 * Math.atan(Math.tan((40 * Math.PI) / 180) / (w / h)) * 180) / Math.PI, w, h };
  const rows = [[140, 314.4, 3.2, 55, 'Bust of Captain Zakas (Grig. Falireas) in Kardamyli', 'bust', 0.31],
    [136, 335.7, 4.7, 60, 'War Memorial of Kardamyli', 'war memorial', 0.35],
    [117, 332.3, 2.2, 131, 'Church of the Assumption of the Virgin Mary', 'church', 0.45],
    [138, 242, 11.2, 23, 'Bust of Kolokotronis in Kardamyli', 'bust', 0.3]];
  const cands = [];
  for (const [i, b, e, d, title, detail, importance] of rows) {
    const p = viewPoint(b, e, look);
    if (p) cands.push({ i, x: p.x, y: p.y, dist: d, title, detail, importance });
  }
  assert.equal(cands.length, 3, 'Kolokotronis (242 degrees) is out of view');
  const m = (t, font) => t.length * (font.includes('12px') ? 7.2 : 6.3);
  const placed = placeLabels(cands, { w, h, budget: 5, measure: m });
  assert.deepEqual(placed.map((p) => p.i).sort(), [117, 136, 140], 'Zakas, the memorial and the church');
  // The cards in the left-to-right order of their dots, each nearer its own dot than any other.
  const byDot = [...placed].sort((a, b) => a.x - b.x);
  const mids = byDot.map((p) => p.box.x + p.box.w / 2);
  assert.deepEqual(mids, [...mids].sort((a, b) => a - b), `card order ${byDot.map((p) => p.i)} by ${mids.map(Math.round)}`);
  const dd = (px, py, r) => Math.hypot(Math.max(r.x - px, 0, px - r.x - r.w), Math.max(r.y - py, 0, py - r.y - r.h));
  for (const a of placed) for (const o of placed) if (o !== a) assert.ok(dd(a.x, a.y, a.box) < dd(o.x, o.y, a.box), `${a.i}'s card is nearer ${o.i}'s dot`);
  assert.ok(placed.every((p) => typeof p.accent === 'string') && new Set(placed.map((p) => p.accent)).size === 3, 'each its own accent');
  const zakas = placed.find((p) => p.i === 140);
  assert.ok(zakas.title.endsWith('…') && zakas.box.w <= w * 0.6 + 1, `a long title cut to the card: ${zakas.title}`);
  for (const a of placed) {
    assert.ok(a.box.x >= 2 && a.box.y >= 2 && a.box.x + a.box.w <= w - 2 && a.box.y + a.box.h <= h - 2, 'inside the inset');
    for (const b of placed) {
      if (a === b) continue;
      const B = b.box;
      assert.ok(!(a.box.x < B.x + B.w && B.x < a.box.x + a.box.w && a.box.y < B.y + B.h && B.y < a.box.y + a.box.h), `${a.i} and ${b.i} cards overlap`);
      assert.ok(!(b.x > a.box.x && b.x < a.box.x + a.box.w && b.y > a.box.y && b.y < a.box.y + a.box.h), `${a.i}'s card covers ${b.i}'s dot`);
    }
  }
});

test('a cluster in the drone view: close pairs both labelled (one each side); every card unambiguous and in order', () => {
  const dd = (px, py, r) => Math.hypot(Math.max(r.x - px, 0, px - r.x - r.w), Math.max(r.y - py, 0, py - r.y - r.h));
  // Two dots 20 px apart (their natural spots overlap): both labelled, the left one's card on the left.
  const pair = placeLabels([{ i: 0, x: 480, y: 300, importance: 0.8, dist: 100, title: 'Left place', detail: 'church' },
    { i: 1, x: 500, y: 300, importance: 0.7, dist: 100, title: 'Right place', detail: 'church' }], { w: 960, h: 540, measure });
  assert.equal(pair.length, 2);
  assert.ok(pair.find((p) => p.i === 0).box.x + pair.find((p) => p.i === 0).box.w <= 480 && pair.find((p) => p.i === 1).box.x >= 500, 'each on its own side');
  // A grid 12 px apart: what is placed is unambiguous (nearer its own dot) and in the dots' order.
  const cands = Array.from({ length: 8 }, (_, k) => ({ i: k, x: 480 + (k % 4) * 12, y: 300 + Math.floor(k / 4) * 12, importance: 0.9 - k / 20, dist: 300, title: `Place number ${k}`, detail: 'village' }));
  const placed = placeLabels(cands, { w: 960, h: 540, budget: 8, measure });
  assert.ok(placed.length >= 2);
  for (const a of placed) for (const o of cands) if (o.i !== a.i) assert.ok(dd(a.x, a.y, a.box) < dd(o.x, o.y, a.box), `${a.i}'s card nearer ${o.i}'s dot`);
  const byDot = [...placed].sort((a, b) => a.x - b.x || a.y - b.y);
  for (let k = 1; k < byDot.length; k += 1) {
    if (byDot[k].x === byDot[k - 1].x) continue;
    assert.ok(byDot[k].box.x + byDot[k].box.w / 2 >= byDot[k - 1].box.x + byDot[k - 1].box.w / 2, 'in the order of the dots');
  }
});

test('an area drone row may carry its own dot (a visible point of it in frame); consecutive rows move it', () => {
  const view = { places: ['wd-Q1'], dot: [[36.888, 22.232, 47]],
    drone: { visible: [[0, 10, 20, 36.9, 22.25, 30], [0, 20, 30, 36.91, 22.26, 31], [0, 40, 50]] } };
  const ix = ambientIndex(AMB, view);
  assert.deepEqual(visibleAt(ix, 15), [{ i: 0, dot: [36.9, 22.25, 30] }]);
  assert.deepEqual(visibleAt(ix, 25), [{ i: 0, dot: [36.91, 22.26, 31] }]);
  assert.deepEqual(visibleAt(ix, 45), [{ i: 0, dot: [36.888, 22.232, 47] }], 'a row without a dot: the dot of the place');
  // An area with no place dot at all but rows with their own: still shown.
  const ix2 = ambientIndex(AMB, { places: ['wd-Q1'], dot: [null], drone: { visible: [[0, 0, 9, 36.9, 22.25, 30]] } });
  assert.equal(visibleAt(ix2, 5).length, 1);
});

test('a dot under the status line, the top bar, the minimap or the inset gets no label (not one hung below it)', () => {
  // The Stoupa frame (2026-11-22): the HUD at x 16-416, y 38-100; the top bar at x 425-670, y 0-52; the inset lower left.
  const hud = { x: 16, y: 38, w: 400, h: 62 };
  const bar = { x: 425, y: 0, w: 245, h: 52 };
  const inset = { x: 0, y: 390, w: 380, h: 230 };
  const avoid = [hud, bar, inset];
  // As main.js widens them for dots: 8 px all round, the top ones up to the panel's edge.
  const dotAvoid = avoid.map((r) => { const top = r.y < 90 ? 0 : r.y - 8; return { x: r.x - 8, y: top, w: r.w + 16, h: r.y + r.h + 8 - top }; });
  const c = (i, x, y) => ({ i, x, y, importance: 0.6, dist: 300, title: `Place ${i}`, detail: 'church' });
  const placed = placeLabels([c(1, 384, 32) /* above the HUD, by the bar: Agia Trias's spot */, c(2, 500, 40) /* under the bar */,
    c(3, 200, 450) /* under the inset */, c(4, 700, 300) /* in the open */], { w: 1095, h: 616, measure, avoid, dotAvoid });
  assert.deepEqual(placed.map((p) => p.i), [4], 'only the place in the open');
  // Without dotAvoid (the inset's own labels): the plain rects only.
  assert.deepEqual(placeLabels([c(1, 384, 32)], { w: 1095, h: 616, measure, avoid }).map((p) => p.i), [1]);
});

test('one colour per place in both views (the tour start: the inset and the drone view), kept while it stays', async () => {
  const { createAccentKeeper } = await import('../src/tour/ambient.js');
  const k = createAccentKeeper();
  // Kardamyli's start (place indexes as in ambient-view): inset Zakas 140, church 117, memorial 136; drone
  // Salio 127, Kolokotronis 138, Zakas 140, memorial 136, Kardamyli 0.
  const inset = [{ i: 140, x: 163 }, { i: 117, x: 233 }, { i: 136, x: 247 }];
  const drone = [{ i: 127, x: 120 }, { i: 138, x: 300 }, { i: 140, x: 420 }, { i: 136, x: 560 }, { i: 0, x: 800 }];
  k.assign(inset, 0);
  k.assign(drone, 1);
  const col = (list, i) => list.find((p) => p.i === i).accent;
  assert.equal(col(inset, 140), col(drone, 140), 'Zakas: the same in both');
  assert.equal(col(inset, 136), col(drone, 136), 'the memorial: the same in both');
  const all = new Set([...inset, ...drone].map((p) => `${p.i}:${p.accent}`));
  const colours = new Set([...all].map((x) => x.split(':')[1]));
  assert.equal(colours.size, 6, `six places, six colours: ${[...all]}`);
  // Next frames: the order on screen changes, the colours do not.
  const before = new Map([...inset, ...drone].map((p) => [p.i, p.accent]));
  for (let t = 16; t < 1000; t += 16) {
    const shuffled = drone.map((p) => ({ i: p.i, x: 1000 - p.x }));
    k.assign(shuffled, t);
    k.assign(inset.map((p) => ({ ...p })), t);
    for (const p of shuffled) assert.equal(p.accent, before.get(p.i));
  }
  // A place gone from both views for over 2 s gives its colour back; one still shown keeps its own.
  k.assign([{ i: 140, x: 10 }], 3500);
  k.assign([{ i: 999, x: 50 }], 3500);
  assert.equal(k.colorOf(140), before.get(140));
  assert.notEqual(k.colorOf(999), before.get(140), 'a new place never takes a colour held on screen');
});

test('the tour start in the drone view (1095 x 616): Zakas in open ground is labelled; cards ordered where their leaders meet them, no leaders crossing', () => {
  // The dots and panels as the player had them at Kardamyli's start (1280 x 720 window).
  const cands = [{ i: 0, title: 'Kardamyli', detail: 'village', x: 570, y: 343, importance: 0.817, dist: 0 },
    { i: 136, title: 'War Memorial of Kardamyli', detail: 'war memorial', x: 585, y: 149, importance: 0.3, dist: 60 },
    { i: 138, title: 'Bust of Kolokotronis in Kardamyli', detail: 'bust', x: 414, y: 294, importance: 0.3, dist: 23 },
    { i: 140, title: 'Bust of Captain Zakas (Grig. Falireas) in Kardamyli', detail: 'commemorative bust', x: 498, y: 167, importance: 0.3, dist: 55 },
    { i: 127, title: 'Salio Beach', detail: 'beach', x: 41, y: 242, importance: 0.3, dist: 117 }];
  const avoid = [{ x: 12.4, y: 34, w: 408, h: 67.8 }, { x: 850.1, y: 356, w: 227, h: 227 }, { x: 420.2, y: -2, w: 254.5, h: 60 },
    { x: 6, y: 4, w: 89.7, h: 27 }, { x: -70.5, y: 386.6, w: 384.8, h: 225.4 }];
  const dotAvoid = avoid.map((r) => { const top = r.y < 90 ? 0 : r.y - 8; return { x: r.x - 8, y: top, w: r.w + 16, h: r.y + r.h + 8 - top }; });
  const m = (t, font) => t.length * (font.includes('12px') ? 7.2 : 6.3);
  const placed = placeLabels(cands, { w: 1095, h: 616, measure: m, avoid, dotAvoid });
  assert.ok(placed.some((p) => p.i === 140), `Zakas labelled: ${placed.map((p) => p.i)}`);
  const { attachPoint } = AMB_MOD;
  const by = [...placed].sort((a, b) => a.x - b.x);
  const att = by.map((p) => attachPoint(p.x, p.y, p.box)[0]);
  assert.deepEqual(att, [...att].sort((a, b) => a - b), 'in the order of the dots, where the leaders meet the cards');
});

test('the inset labels only what the drone view labels: the start frame (the church only once the drone view has it), a budget, a 0.3 s grace', async () => {
  const { createInsetGate, INSET_GRACE_MS } = AMB_MOD;
  assert.equal(INSET_GRACE_MS, 300);
  const g = createInsetGate();
  const insetRows = [117, 136, 140]; // the start panorama sees the church, the memorial and Zakas
  const insetCands = (now) => insetRows.filter((i) => g.allows(i, now));
  // Before t 10 s the church is above the drone frame: the drone view labels Kardamyli, Kolokotronis, Zakas,
  // the memorial and Salio.
  g.noteDrone([0, 138, 140, 136, 127].map((i) => ({ i })), 5000);
  assert.deepEqual(insetCands(5000), [136, 140], 'no church in the inset');
  // After t 10 s the drone view labels the church too: it may show in the inset.
  g.noteDrone([0, 138, 140, 136, 127, 117].map((i) => ({ i })), 10100);
  assert.deepEqual(insetCands(10100), [117, 136, 140]);
  // The drone view's budget left the memorial out from 10.2 s: it stays 0.3 s, then leaves the inset.
  g.noteDrone([0, 138, 140, 117].map((i) => ({ i })), 10200);
  assert.ok(insetCands(10200 + 200).includes(136), 'within the grace');
  g.noteDrone([0, 138, 140, 117].map((i) => ({ i })), 10600);
  assert.deepEqual(insetCands(10600), [117, 140], 'gone from the inset after 0.3 s');
  // A place never labelled in the drone view is never in the inset.
  assert.equal(g.allows(999, 10600), false);
});

test('every place card has links out: Wikipedia, else Wikidata; always Google Maps at its dot; OpenStreetMap when it has an element', () => {
  const { placeLinks } = AMB_MOD;
  const withWiki = { wikipedia: { url: 'https://en.wikipedia.org/wiki/Kardamyli' }, wikidata: 'Q3068920', osm: 'node/338271090' };
  assert.deepEqual(placeLinks(withWiki, [36.888381, 22.2323753]), [
    { label: 'Wikipedia', href: 'https://en.wikipedia.org/wiki/Kardamyli' },
    { label: 'Google Maps', href: 'https://www.google.com/maps/search/?api=1&query=36.888381,22.232375' },
    { label: 'OpenStreetMap', href: 'https://www.openstreetmap.org/node/338271090' }]);
  // Only Wikidata (no article): Wikidata, Google Maps, OSM when present.
  assert.deepEqual(placeLinks({ wikipedia: null, wikidata: 'Q115106421', osm: 'way/296391927' }, [36.8884, 22.2321]).map((l) => l.label), ['Wikidata', 'Google Maps', 'OpenStreetMap']);
  assert.equal(placeLinks({ wikidata: 'Q115106421' }, [1, 2])[0].href, 'https://www.wikidata.org/wiki/Q115106421');
  // Neither (Aghios Spyridon's kind: wikipedia null, no wikidata): Google Maps at its dot, and OSM.
  assert.deepEqual(placeLinks({ wikipedia: null, wikidata: null, osm: 'way/296391927' }, [36.8879, 22.2335]).map((l) => l.label), ['Google Maps', 'OpenStreetMap']);
  assert.deepEqual(placeLinks({ lat: 36.9, lon: 22.3 }, null).map((l) => l.label), ['Google Maps'], 'the place’s own position when no dot is given');
  // Nothing unsafe: a non-wikipedia url, a malformed id or element is left out.
  assert.deepEqual(placeLinks({ wikipedia: { url: 'https://evil.example/x' }, wikidata: 'X1', osm: 'node/abc' }, null), []);
});

test('backfilling after a blocked label never duplicates places already chosen past hidden top-ranked ones', () => {
  const avoid = [{ x: 0, y: 0, w: 960, h: 90 }];
  // Two top-ranked places hidden under the top bar, two crowded visible ones (one cannot fit), two open ones
  // already inside the initial budget=4 slice, and a fresh replacement beyond them.
  const cands = [
    { i: 1, x: 200, y: 40, importance: 0.99, dist: 100, title: 'Hidden A', detail: 'museum' },
    { i: 2, x: 400, y: 40, importance: 0.98, dist: 100, title: 'Hidden B', detail: 'museum' },
    { i: 3, x: 20, y: 100, importance: 0.9, dist: 100, title: 'Crowded A', detail: 'place' },
    { i: 4, x: 21, y: 100, importance: 0.89, dist: 100, title: 'Crowded B', detail: 'place' },
    { i: 5, x: 650, y: 180, importance: 0.8, dist: 100, title: 'Parkway Theatre', detail: 'movie theater' },
    { i: 6, x: 780, y: 260, importance: 0.7, dist: 100, title: 'Jones Falls', detail: 'stream' },
    { i: 7, x: 450, y: 360, importance: 0.6, dist: 100, title: 'Stony Run', detail: 'stream' },
  ];
  const placed = placeLabels(cands, { w: 960, h: 540, budget: 4, measure, avoid });
  const ids = placed.map((p) => p.i);
  assert.equal(new Set(ids).size, ids.length, `no duplicate labels: ${ids}`);
  assert.ok(ids.includes(5) && ids.includes(6), `kept original visible places: ${ids}`);
  assert.ok(ids.includes(7), `backfilled with next unseen visible place: ${ids}`);
});
