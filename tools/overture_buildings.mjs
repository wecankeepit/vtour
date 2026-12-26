// Overture building footprints with heights in a lat/lon box, from godseye's local Overture buildings
// buckets (its `npm run overture:build`; heights mostly from the USGS 3D Elevation Program lidar in
// the US), written in engine/chase_los.py's buildings format.
//
//   node tools/overture_buildings.mjs <south> <west> <north> <east> <out.json>
//   node tools/overture_buildings.mjs --tiles <tiles.json> --ndjson <out.ndjson>
//   node tools/overture_buildings.mjs --tiles <tiles.json> --count      (or a box with --count)
//
// --tiles: only the z14 blocks listed in tiles.json ([[tx, ty], ...]: the ones a route's corridor touches,
// engine/chase_los.py overture_tiles), not a whole box (a 56 km LA route's box was 300 km2 against a 47 km2
// corridor, 2026-11-23). --ndjson: each building written as it is read, one JSON line ({id, tags, outer, inner}),
// never held (the box form builds one array and one JSON string: large areas ran the PC out of memory). --count:
// count only.
//
// GODSEYE_ROOT (default ../godseye) supplies the bucket reader;
// OVERTURE_BUILDINGS_DIR (default E:/gev-data/overture-cache/buildings) the buckets. Read only.
import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';

const GODSEYE = process.env.GODSEYE_ROOT || path.resolve(import.meta.dirname, '..', '..', 'godseye');
const DIR = process.env.OVERTURE_BUILDINGS_DIR || 'E:/gev-data/overture-cache/buildings';
const F = await import(pathToFileURL(path.join(GODSEYE, 'server/providers/overture/buildingsFile.js')).href);

const args = process.argv.slice(2);
const flag = (name) => {
  const i = args.indexOf(name);
  if (i < 0) return null;
  const v = args[i + 1] && !args[i + 1].startsWith('--') ? args[i + 1] : true;
  args.splice(i, v === true ? 1 : 2);
  return v;
};
const tilesFile = flag('--tiles');
const ndjson = flag('--ndjson');
const countOnly = flag('--count');
const manifest = JSON.parse(fs.readFileSync(path.join(DIR, JSON.parse(fs.readFileSync(path.join(DIR, 'current.json'), 'utf8')).manifest), 'utf8'));
const TILE_BITS = F.WORLD_BITS - F.BLOCK_ZOOM; // units a z 14 tile side, as a power of two
const DZ = F.BLOCK_ZOOM - F.BUCKET_ZOOM;
const lonOf = (x) => (x / F.WORLD_UNITS) * 360 - 180;
const tile = (u) => Math.floor(u / 2 ** TILE_BITS);

let tiles;
let box = null;
let out = null;
if (tilesFile) {
  tiles = JSON.parse(fs.readFileSync(tilesFile, 'utf8'));
} else {
  const [south, west, north, east] = args.slice(0, 4).map(Number);
  out = args[4];
  if ((!out && !countOnly) || [south, west, north, east].some((v) => !Number.isFinite(v))) {
    console.error('usage: node tools/overture_buildings.mjs <south> <west> <north> <east> <out.json> | --tiles <t.json> --ndjson <out> | --count');
    process.exit(2);
  }
  box = `${south},${west},${north},${east}`;
  tiles = [];
  for (let ty = tile(F.unitY(north)); ty <= tile(F.unitY(south)); ty++)
    for (let tx = tile(F.unitX(west)); tx <= tile(F.unitX(east)); tx++) tiles.push([tx, ty]);
}
if (!countOnly && tilesFile && !ndjson) {
  console.error('--tiles needs --ndjson <out> (or --count)');
  process.exit(2);
}

const stream = ndjson && !countOnly ? fs.openSync(ndjson + '.part', 'w') : null;
const buildings = [];
const open = new Map();
let n = 0;
let withHeight = 0;
let pending = [];
const flush = () => {
  if (stream && pending.length) fs.writeSync(stream, pending.join('\n') + '\n');
  pending = [];
};
for (const [tx, ty] of tiles) {
  const bx = tx >> DZ;
  const by = ty >> DZ;
  const entry = manifest.buckets[String(by * 2 ** F.BUCKET_ZOOM + bx)];
  if (!entry) continue;
  const file = path.join(DIR, 'buckets', entry.file);
  if (!open.has(file)) open.set(file, F.openBucket(file));
  const key = (tx - (bx << DZ)) + (ty - (by << DZ)) * 2 ** DZ;
  const raw = open.get(file).block(F.KIND.F, key);
  if (!raw) continue;
  F.eachBuilding(raw, tx * 2 ** TILE_BITS, ty * 2 ** TILE_BITS, ({ height, polygons }) => {
    for (const rings of polygons) {
      n += 1;
      if (height > 0) withHeight += 1;
      if (countOnly) continue;
      const ll = rings.map((ring) => {
        const pts = [];
        for (let i = 0; i < ring.length; i += 2) pts.push([+F.latOfUnitY(ring[i + 1]).toFixed(7), +lonOf(ring[i]).toFixed(7)]);
        pts.push(pts[0]);
        return pts;
      });
      const b = { id: `o${n}`, tags: height > 0 ? { height: String(height) } : {}, outer: [ll[0]], inner: ll.slice(1) };
      if (stream) {
        pending.push(JSON.stringify(b));
        if (pending.length >= 2000) flush();
      } else buildings.push(b);
    }
  });
}
for (const b of open.values()) b.close();
if (stream) {
  flush();
  fs.closeSync(stream);
  fs.renameSync(ndjson + '.part', ndjson);
} else if (!countOnly) {
  fs.writeFileSync(out, JSON.stringify({
    source: `Overture Maps buildings ${manifest.release} via godseye's local buckets (${manifest.attribution})`,
    bbox: box, buildings,
  }));
}
console.log(JSON.stringify({ buildings: n, withHeight, tiles: tiles.length, release: manifest.release,
  source: `Overture Maps buildings ${manifest.release} via godseye's local buckets (${manifest.attribution})` }));
