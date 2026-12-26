// Dev only: seedlab fixtures in the dry run's shape (candidates.json and routes.json per case, see
// src/seed/model.js), for building the review page before the real run lands. A and B, the route and the
// live stops come from local tour packages (data/web/<slug>/drone/track.json and manifest.json); the
// candidates are made up (seeded, so the same every run), named and linked as fixtures.
//   node dev/make-seedlab-fixtures.mjs <data/web dir> [outDir]
import fs from 'node:fs';
import path from 'node:path';

const WEB = process.argv[2] || path.resolve('..', 'data', 'web');
const OUT = process.argv[3] || path.resolve('dev', 'seedlab-fixtures');
const CASES = [
  { case: 'la-default', slug: '301-platt-blvd-to-6222-bertha-st-kbyg2gls', prompt: '', label: 'LA · no prompt (fixture)', speed: 15, seed: 11 },
  { case: 'la-atlas', slug: '301-platt-blvd-to-6222-bertha-st-kbyg2gls', prompt: 'points of interest along the lines of Atlas Obscura', label: 'LA · Atlas Obscura (fixture)', speed: 15, seed: 11, atlas: true,
    plan: { criteria: [{ text: 'points of interest', judgedBy: 'kind (fixture)' }, { text: 'along the lines of Atlas Obscura', judgedBy: 'Atlas Obscura listing (fixture)' }], stopsWanted: 7, fameWeight: 0.35 } },
  { case: 'la-dinners', slug: '301-platt-blvd-to-6222-bertha-st-kbyg2gls', prompt: 'cheap and delicious one-of-a-kind dinners', label: 'LA · dinners (fixture)', speed: 15, seed: 23, dinners: true, n: 4910,
    plan: { criteria: [{ text: 'cheap', judgedBy: null }, { text: 'delicious', judgedBy: null }, { text: 'one-of-a-kind', judgedBy: 'not a chain (OSM brand tag; fixture)' },
      { text: 'dinners', judgedBy: 'OSM amenity restaurant open in the evening (fixture)' }], stopsWanted: 6, fameWeight: 0.15 } },
  { case: 'kardamyli-default', slug: 'kardamyli-to-thalames-tuqpwbtr', prompt: '', label: 'Kardamyli · no prompt (fixture)', speed: 11, seed: 7, noCurrentLine: true },
];
const ADJ = ['Old', 'Hidden', 'Little', 'Painted', 'Sunken', 'Upper', 'Stone', 'Iron', 'Mission', 'Lantern', 'Orchard', 'Signal', 'Cedar', 'Copper'];
const NOUN = ['Mill', 'Chapel', 'Garden', 'Bridge', 'Tower', 'Museum', 'Market', 'Mural', 'Overlook', 'Spring', 'Depot', 'Theatre', 'Ruins', 'Grove'];
const FOOD = ['restaurant', 'taqueria', 'noodle shop', 'diner', 'food truck', 'bbq', 'dim sum', 'pupuseria'];
const KINDS = ['museum', 'viewpoint', 'historic', 'church', 'park', 'artwork', 'monument', 'curiosity', 'ruins', 'market'];

function rng(seed) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

for (const K of CASES) {
  const track = JSON.parse(fs.readFileSync(path.join(WEB, K.slug, 'drone', 'track.json'), 'utf8'));
  const man = JSON.parse(fs.readFileSync(path.join(WEB, K.slug, 'manifest.json'), 'utf8'));
  const route = track.route; // [[s, lat, lon, g]]
  const A = { lat: route[0][1], lon: route[0][2] };
  const B = { lat: route.at(-1)[1], lon: route.at(-1)[2] };
  const lat0 = (A.lat + B.lat) / 2;
  const kx = Math.cos((lat0 * Math.PI) / 180) * 111320;
  const ky = 110540;
  const xy = (p) => [(p.lon - A.lon) * kx, (p.lat - A.lat) * ky];
  const ll = ([x, y]) => ({ lat: A.lat + y / ky, lon: A.lon + x / kx });
  const [bx, by] = xy(B);
  const d = Math.hypot(bx, by);
  const ux = bx / d;
  const uy = by / d;
  const FACTOR = 1.5;
  const a = (FACTOR * d) / 2;
  const c = d / 2;
  const b = Math.sqrt(a * a - c * c);
  const at = (u, v) => [c * ux + u * ux - v * uy, c * uy + u * uy + v * ux]; // ellipse frame -> metres from A
  const outline = Array.from({ length: 72 }, (_, i) => {
    const t = (i / 72) * 2 * Math.PI;
    const p = ll(at(a * Math.cos(t), b * Math.sin(t)));
    return [+p.lon.toFixed(6), +p.lat.toFixed(6)];
  });
  const R = rng(K.seed);
  const cands = [];
  for (let i = 0; cands.length < (K.n || 140) && i < 20 * (K.n || 140); i += 1) {
    const u = (R() * 2 - 1) * a;
    const v = (R() * 2 - 1) * b;
    if ((u * u) / (a * a) + (v * v) / (b * b) > 1) continue;
    const p = ll(at(u, v));
    const n = cands.length;
    const atlasObscura = !K.dinners && R() < 0.1;
    const base = R() ** 1.6;
    cands.push({ id: `fx-${K.slug.slice(0, 6)}-${n}`, name: `${ADJ[Math.floor(R() * ADJ.length)]} ${NOUN[Math.floor(R() * NOUN.length)]}`,
      lat: +p.lat.toFixed(6), lon: +p.lon.toFixed(6), kind: K.dinners ? FOOD[Math.floor(R() * FOOD.length)] : atlasObscura ? 'curiosity' : KINDS[Math.floor(R() * KINDS.length)],
      source: atlasObscura ? 'atlasobscura' : R() < 0.6 ? 'wikidata' : 'osm', sourceUrl: `https://example.org/seedlab-fixture/${n}`,
      blurb: K.dinners ? 'Fixture.' : 'A made-up place for the review page fixtures; the real run names real places here.', sitelinks: Math.floor(base * 40),
      atlasObscura, relevance: +(K.atlas ? (atlasObscura ? 0.6 + R() * 0.4 : R() * 0.6) : R()).toFixed(2), notability: +base.toFixed(2),
      _t: (((p.lon - A.lon) * kx) * ux + ((p.lat - A.lat) * ky) * uy) / d });
  }
  // The live tour's stops are candidates too (their real names).
  for (const s of man.stops || []) {
    cands.push({ id: String(s.id), name: s.title, lat: s.lat, lon: s.lon, kind: 'live stop', source: 'live tour', sourceUrl: null,
      blurb: 'One of the live tour’s stops today.', sitelinks: 10, atlasObscura: false, relevance: 0.5, notability: 0.6,
      _t: (((s.lon - A.lon) * kx) * ux + ((s.lat - A.lat) * ky) * uy) / d });
  }
  for (const x of cands) {
    const fw = K.plan?.fameWeight ?? 0.7;
    x.score = +(fw * x.notability + (1 - fw) * x.relevance).toFixed(3);
    x.grade = x.score > 0.75 ? 'A' : x.score > 0.55 ? 'B' : x.score > 0.35 ? 'C' : 'D';
    x.why = K.dinners ? `Fixture: ${x.kind}; relevance ${x.relevance}` : `Fixture: ${x.kind}, notability ${x.notability}, relevance ${x.relevance}${K.atlas ? ' to the Atlas Obscura prompt' : ''}.`;
  }
  const ranked = [...cands].sort((p, q) => q.score - p.score);
  ranked.forEach((x, i) => { x.rank = i + 1; x.freeRank = i + 1; });
  // The alternatives: greedy, best score first, kept while the straight-line path times a road factor stays
  // within the budget of the direct drive; stops in order of progress from A to B.
  const ROAD = 1.3;
  const v = K.speed;
  const directM = route.at(-1)[0];
  const directS = directM / v;
  const len = (pts) => pts.reduce((s, p, i) => (i ? s + Math.hypot(...xy(p).map((q, j) => q - xy(pts[i - 1])[j])) : 0), 0);
  const pathOf = (stops) => [A, ...[...stops].sort((p, q) => p._t - q._t), B];
  const alt = (key, budget) => {
    let chosen = [];
    for (const x of ranked) {
      if (chosen.length >= 7 || x._t < 0.03 || x._t > 0.97) continue;
      const tryS = [...chosen, x];
      if (len(pathOf(tryS)) * ROAD <= budget * directM) chosen = tryS;
    }
    const pts = pathOf(chosen);
    const driveM = Math.round(len(pts) * ROAD);
    const stops = pts.slice(1, -1).map((s, i) => {
      const without = pts.filter((p) => p !== s);
      return { id: s.id, name: s.name, lat: s.lat, lon: s.lon, score: s.score, grade: s.grade,
        addedS: Math.round(((len(pts) - len(without)) * ROAD) / v), toBS: Math.round((len(pts.slice(i + 1)) * ROAD) / v) };
    });
    return { key, budget, driveS: Math.round(driveM / v), driveM, interest: +stops.reduce((s, x) => s + x.score, 0).toFixed(2), stops,
      line: pts.map((p) => [+p.lon.toFixed(6), +p.lat.toFixed(6)]),
      estimates: { droneFlightMin: Math.round((driveM / v / 60) * 1.15), droneUsd: +(((driveM / v / 3600) * 1.15 + 0.3) * 1.15).toFixed(2), stopPanos: stops.length * 5 } };
  };
  const step = Math.max(1, Math.floor(route.length / 400));
  const realLine = route.filter((_, i) => i % step === 0 || i === route.length - 1).map((r) => [+r[2].toFixed(6), +r[1].toFixed(6)]);
  const curStops = (man.stops || []).map((s) => ({ id: String(s.id), name: s.title, lat: s.lat, lon: s.lon }));
  const curByS = (man.stops || []).map((s) => ({ ...cands.find((x) => x.id === String(s.id)), s: s.s }));
  const routes = {
    case: K.case, directS: Math.round(directS), directM: Math.round(directM),
    alternatives: [alt('interesting', 1.4), alt('balanced', 1.2), alt('direct', 1.05)],
    current: { interest: +curByS.reduce((s, x) => s + (x.score || 0), 0).toFixed(2), driveS: Math.round(directS), driveM: Math.round(directM),
      stops: curByS.map((x) => ({ id: x.id, name: x.name, lat: x.lat, lon: x.lon, score: x.score, grade: x.grade, toBS: Math.round((directM - x.s) / v) })),
      ...(K.noCurrentLine ? {} : { line: realLine }) },
  };
  const candidates = {
    case: K.case, label: K.label, mode: 'ride', prompt: K.prompt,
    from: { ...A, label: man.title.split(' to ')[0] }, to: { ...B, label: man.title.split(' to ')[1] || 'B' },
    area: { factor: FACTOR, outline }, plan: { ...(K.plan || { criteria: [], stopsWanted: 7, fameWeight: 0.7 }), fixture: true, note: 'made-up candidates; A, B, the route and the live stops are real' },
    candidates: cands.map(({ _t, ...x }) => x), currentStops: curStops,
  };
  fs.mkdirSync(path.join(OUT, K.case), { recursive: true });
  fs.writeFileSync(path.join(OUT, K.case, 'candidates.json'), JSON.stringify(candidates, null, K.n ? 0 : 1));
  fs.writeFileSync(path.join(OUT, K.case, 'routes.json'), JSON.stringify(routes, null, 1));
  console.log(K.case, cands.length, 'candidates', routes.alternatives.map((x) => `${x.key}:${x.stops.length}`).join(' '), `current ${curStops.length}`);
}
