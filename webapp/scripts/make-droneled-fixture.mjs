// A drone-led test fixture (manifest layout "drone-led") made from an existing street package, so the
// drone film and its track are real: the panos within KEEP_M of each stop's pano and of the route's two
// ends are kept (their original clips between neighbours too), every other pano goes, and a step between
// kept panos more than FAR_M apart is `far` (no clip): the drone film carries the ride across it. Each
// pano gets provider "streetview". Files are hard links (copies where a link cannot be made), so the
// fixture costs no disk; the drone's progressive drone.mp4 is left out (the player streams the segments).
//
//   node scripts/make-droneled-fixture.mjs [srcSlug] [dstSlug] [--data <data/web dir>]
// defaults: the Canton tour -> canton-drone-led-fixture, in the main checkout's data/web.
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const args = process.argv.slice(2);
const opt = (k, d) => { const i = args.indexOf(`--${k}`); return i >= 0 ? args[i + 1] : d; };
const pos = args.filter((a, i) => !a.startsWith('--') && !(i > 0 && args[i - 1].startsWith('--')));
const SRC = pos[0] || '100-example-street-baltimore-maryland-united-states-to-corner-dycmpapm';
const DST = pos[1] || 'canton-drone-led-fixture';
const WEB = opt('data', process.env.VTOUR_DATA || path.resolve(here, '..', '..', '..', '..', '..', 'data', 'web'));
const KEEP_M = 20;
const FAR_M = 60;

const src = path.join(WEB, SRC);
const dst = path.join(WEB, DST);
const man = JSON.parse(fs.readFileSync(path.join(src, 'manifest.json'), 'utf8'));
let links = 0;
let copies = 0;
const place = (rel) => {
  if (!rel) return;
  const a = path.join(src, rel);
  const b = path.join(dst, rel);
  if (!fs.existsSync(a)) return;
  fs.mkdirSync(path.dirname(b), { recursive: true });
  if (fs.existsSync(b)) fs.rmSync(b);
  try {
    fs.linkSync(a, b);
    links += 1;
  } catch {
    fs.copyFileSync(a, b);
    copies += 1;
  }
};
const placeDir = (rel) => {
  const a = path.join(src, rel);
  if (!fs.existsSync(a)) return;
  for (const e of fs.readdirSync(a, { withFileTypes: true })) {
    const r = path.join(rel, e.name);
    if (e.isDirectory()) placeDir(r);
    else place(r);
  }
};

const P = [...man.panos].sort((a, b) => a.s - b.s);
const stopS = (man.stops || []).map((st) => P[st.pano].s);
const keepIdx = P.map((p, i) => i).filter((i) => {
  const s = P[i].s;
  return Math.abs(s - P[0].s) <= KEEP_M || Math.abs(s - P[P.length - 1].s) <= KEEP_M || stopS.some((x) => Math.abs(s - x) <= KEEP_M);
});
const newOf = new Map(keepIdx.map((old, i) => [old, i]));
const stepOf = new Map(man.steps.map((st) => [`${st.a}-${st.b}`, st]));
const panos = keepIdx.map((old, i) => ({ ...P[old], i, provider: 'streetview' }));
const steps = [];
for (let j = 0; j + 1 < keepIdx.length; j += 1) {
  const a = keepIdx[j];
  const b = keepIdx[j + 1];
  const s0 = P[a].s;
  const s1 = P[b].s;
  const orig = b === a + 1 ? stepOf.get(`${a}-${b}`) : null;
  if (orig && s1 - s0 <= FAR_M) {
    steps.push({ ...orig, i: j, a: j, b: j + 1 });
  } else {
    steps.push({ i: j, key: `${String(j).padStart(3, '0')}_far_${s0}-${s1}`, a: j, b: j + 1, s0, s1, gapM: +(s1 - s0).toFixed(1),
      clip: null, rev: null, flags: ['far'], far: true });
  }
}
const stops = (man.stops || []).map((st) => ({ ...st, pano: newOf.get(st.pano) }));
if (stops.some((st) => st.pano == null)) throw new Error('a stop pano was not kept');
const out = {
  ...man,
  slug: DST,
  title: `${man.title} (drone-led test fixture)`,
  layout: 'drone-led',
  panos,
  steps,
  stops,
  hasClips: steps.some((s) => s.clip),
  hasDrone: !!man.drone,
  fixture: { from: SRC, keepM: KEEP_M, farM: FAR_M, made: new Date().toISOString(), note: 'TEST: made by webapp/scripts/make-droneled-fixture.mjs' },
};
// The inset list (worker2's inset.json shape, 2026-11-21): every panorama of the street tour (about one
// every 10 m), the files the street tour's own; the gaps where neighbours are more than 60 m apart.
const insetPanos = P.map((p) => ({ id: p.id, s: p.s, lat: p.lat, lon: p.lon, heading: p.heading, centerHeading: p.centerHeading ?? 0,
  date: p.date ?? null, provider: 'streetview', offsetM: 0, file: p.file, lo: p.lo || null }));
const gaps = [];
for (let j = 0; j + 1 < P.length; j += 1) if (P[j + 1].s - P[j].s > FAR_M) gaps.push({ s0: P[j].s, s1: P[j + 1].s });
const spacingM = +((P[P.length - 1].s - P[0].s) / Math.max(1, P.length - 1)).toFixed(1);
out.inset = { file: 'inset.json', count: insetPanos.length, spacingM };
delete out.bytes;

fs.mkdirSync(dst, { recursive: true });
for (const p of panos) {
  place(p.file);
  place(p.lo);
}
for (const st of steps) {
  place(st.clip);
  place(st.rev);
}
if (man.drone) {
  place(man.drone.track);
  if (man.drone.segments) {
    place(man.drone.segments.init);
    for (const f of man.drone.segments.files || []) place(f);
  }
}
if (man.minimap) {
  place(man.minimap.base);
  place(man.minimap.inlay);
}
for (const st of man.stops || []) place(st.narration);
placeDir('stops');
place('thumb.jpg');
for (const p of insetPanos) {
  place(p.file);
  place(p.lo);
}
fs.writeFileSync(path.join(dst, 'inset.json'), JSON.stringify({ spacingM, gaps, panos: insetPanos }));
fs.writeFileSync(path.join(dst, 'manifest.json'), JSON.stringify(out, null, 1));
const far = steps.filter((s) => s.far);
console.log(JSON.stringify({ dst, panos: panos.length, of: P.length, steps: steps.length, far: far.map((s) => [s.s0, s.s1]),
  inset: insetPanos.length, clips: steps.filter((s) => s.clip).length, stops: stops.map((s) => [s.title, s.pano]), links, copies }, null, 1));
