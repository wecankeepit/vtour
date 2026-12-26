// Overture Places in a box or in many (a corridor's tiles, split where saturated), for engine/ambient.py: imports godseye's reader (read-only; never edited here) and
// prints {places: [...]} as JSON on stdout. The box and options come as JSON on stdin:
//   {"west", "south", "east", "north"} or {"boxes": [{west, south, east, north}, ...]}, and "minConfidence", "limit", "minEdgeDeg"
// Where the data and the reader are: JE_OVERTURE_DIR (default E:/gev-data/overture-cache, godseye's Overture cache,
// whose places/ holds the global index) and JE_GODSEYE (default ../godseye). Exits 2 with a
// one-line reason on stderr when either is missing (E: is a USB drive that has dropped before).
import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';

const godseye = process.env.JE_GODSEYE || path.resolve(import.meta.dirname, '..', '..', 'godseye');
const dir = process.env.JE_OVERTURE_DIR || 'E:/gev-data/overture-cache';
const reader = path.join(godseye, 'server', 'providers', 'overture', 'placesIndex.js');
if (!fs.existsSync(reader)) { console.error(`no Overture reader at ${reader}`); process.exit(2); }
if (!fs.existsSync(path.join(dir, 'places'))) { console.error(`no Overture places index under ${dir}`); process.exit(2); }

const q = JSON.parse(fs.readFileSync(0, 'utf8') || '{}');
const { createPlacesIndex } = await import(pathToFileURL(reader).href);
const idx = createPlacesIndex({ dir });
const minConfidence = q.minConfidence ?? 0.6;
const limit = q.limit ?? 20000;
// One box (west, south, east, north), or many (boxes: [...], the corridor's tiles, 2026-11-23). A box whose answer is
// saturated (more places than `limit`, as the whole LA ride's box was) is split in four and asked again, down to
// minEdgeDeg; the places are merged by id (a place's id is its position in the index, the same from any box).
const queue = (q.boxes || [{ west: q.west, south: q.south, east: q.east, north: q.north }]).map((b) => ({ ...b }));
const minEdge = q.minEdgeDeg ?? 0.0025;
const seen = new Map();
let version = null;
let asked = 0;
let saturated = false;
while (queue.length) {
  const b = queue.shift();
  const r = idx.pins({ ...b, minConfidence, limit });
  asked += 1;
  if (r.status && r.status !== 200) { console.error(r.error || `status ${r.status}`); process.exit(2); }
  version = r.version;
  const body = typeof r.body === 'string' ? JSON.parse(r.body) : r.body;
  if (body.saturated && Math.min(b.east - b.west, b.north - b.south) > minEdge) {
    const mx = (b.west + b.east) / 2, my = (b.south + b.north) / 2;
    queue.push({ west: b.west, south: b.south, east: mx, north: my }, { west: mx, south: b.south, east: b.east, north: my },
      { west: b.west, south: my, east: mx, north: b.north }, { west: mx, south: my, east: b.east, north: b.north });
    continue;
  }
  if (body.saturated) saturated = true;
  for (const p of body.places || []) if (!seen.has(p.id)) seen.set(p.id, p);
}
process.stdout.write(JSON.stringify({ version, saturated, boxes: asked, places: [...seen.values()] }));
