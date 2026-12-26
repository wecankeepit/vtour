// Dev only: the seedlab case list (seedlab/index.json's shape) from a dry-run folder's case directories
// (<dir>/<case>/candidates.json), as engine/seedlab_upload.py writes it to the bucket.
import fs from 'node:fs';
import path from 'node:path';

export function seedIndex(dir) {
  const cases = [];
  let names = [];
  try { names = fs.readdirSync(dir, { withFileTypes: true }).filter((d) => d.isDirectory()).map((d) => d.name).sort(); } catch { return { cases }; }
  for (const name of names) {
    const f = path.join(dir, name, 'candidates.json');
    let c;
    try { c = JSON.parse(fs.readFileSync(f, 'utf8')); } catch { continue; }
    const end = (p) => (p && Number.isFinite(+p.lat) && Number.isFinite(+p.lon) ? { lat: +p.lat, lon: +p.lon, label: String(p.label || '') } : null);
    cases.push({ case: name, label: c.label || '', mode: c.mode || '', prompt: c.prompt || '', from: end(c.from), to: end(c.to),
      updatedAt: fs.statSync(f).mtime.toISOString(), hasRoutes: fs.existsSync(path.join(dir, name, 'routes.json')) });
  }
  return { cases };
}
