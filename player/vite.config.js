import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { defineConfig, loadEnv } from 'vite';
import cesium from 'vite-plugin-cesium';

const here = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(here, '..');
const RAILS = path.join(ROOT, 'rails');
const QA = path.join(ROOT, 'qa');
// A git worktree has no .env and no data/: JE_SHARED_ROOT (the main checkout)
// supplies the keys and the packages, read only. Outputs stay in this tree.
const SHARED = process.env.JE_SHARED_ROOT ? path.resolve(process.env.JE_SHARED_ROOT) : ROOT;
const PORT = Number(process.env.JE_PLAYER_PORT || 4174);

/** Serve rails/*.json and accept QA evidence (frames, telemetry) into qa/, dev only. */
function journeyFiles() {
  const safe = (name) => /^[\w.-]+$/.test(name || '');
  return {
    name: 'journey-files',
    configureServer(server) {
      server.middlewares.use('/rails', (req, res, next) => {
        const name = decodeURIComponent((req.url || '/').split('?')[0].replace(/^\//, ''));
        if (!name) {
          const list = fs.readdirSync(RAILS).filter((f) => f.endsWith('.json')).map((f) => f.replace(/\.json$/, ''));
          res.setHeader('Content-Type', 'application/json');
          return res.end(JSON.stringify(list));
        }
        if (!safe(name) || !fs.existsSync(path.join(RAILS, name))) return next();
        const types = { json: 'application/json', html: 'text/html; charset=utf-8', geojson: 'application/geo+json', kml: 'application/vnd.google-earth.kml+xml' };
        res.setHeader('Content-Type', types[name.split('.').pop()] || 'application/octet-stream');
        fs.createReadStream(path.join(RAILS, name)).pipe(res);
      });
      // Offline pano packages under data/packages/<name>/ (package.json, panos/*.jpg).
      server.middlewares.use('/packages', (req, res, next) => {
        const rel = decodeURIComponent((req.url || '/').split('?')[0].replace(/^\//, ''));
        if (!/^[\w.-]+(\/[\w.-]+)*$/.test(rel) || rel.includes('..')) return next();
        const file = path.join(SHARED, 'data', 'packages', rel);
        if (!fs.existsSync(file) || !fs.statSync(file).isFile()) return next();
        const types = { json: 'application/json', jpg: 'image/jpeg', jpeg: 'image/jpeg', png: 'image/png', webp: 'image/webp' };
        res.setHeader('Content-Type', types[rel.split('.').pop().toLowerCase()] || 'application/octet-stream');
        fs.createReadStream(file).pipe(res);
      });
      // QA fixtures (e.g. a real Earth Studio export) under qa/fixtures.
      server.middlewares.use('/fixtures', (req, res, next) => {
        const name = decodeURIComponent((req.url || '/').split('?')[0].replace(/^\//, ''));
        const file = path.join(QA, 'fixtures', name);
        if (!safe(name) || !fs.existsSync(file)) return next();
        res.setHeader('Content-Type', name.endsWith('.json') ? 'application/json' : 'application/octet-stream');
        fs.createReadStream(file).pipe(res);
      });
      // QA only: Earth Studio's rendered footage for side-by-side comparison, read in
      // place from STUDIO_FOOTAGE_DIR (never copied into the repo; it is Google imagery).
      server.middlewares.use('/__footage', (req, res, next) => {
        const dir = process.env.STUDIO_FOOTAGE_DIR;
        const name = decodeURIComponent((req.url || '/').split('?')[0].replace(/^\//, ''));
        if (!dir || !safe(name) || !fs.existsSync(path.join(dir, name))) return next();
        res.setHeader('Content-Type', 'image/jpeg');
        fs.createReadStream(path.join(dir, name)).pipe(res);
      });
      server.middlewares.use('/__qa/save', (req, res) => {
        const name = new URL(req.url, 'http://x').searchParams.get('name');
        if (req.method !== 'POST' || !safe(name)) {
          res.statusCode = 400;
          return res.end('bad request');
        }
        const chunks = [];
        req.on('data', (c) => chunks.push(c));
        req.on('end', () => {
          const raw = Buffer.concat(chunks);
          fs.mkdirSync(QA, { recursive: true });
          // Binary uploads (recordings) are written as sent; text may be a PNG data URL.
          if (/^video\//.test(req.headers['content-type'] || '')) {
            fs.writeFileSync(path.join(QA, name), raw);
            return res.end('ok');
          }
          const body = raw.toString('utf8');
          const m = body.match(/^data:image\/png;base64,(.*)$/s);
          fs.writeFileSync(path.join(QA, name), m ? Buffer.from(m[1], 'base64') : body);
          res.end('ok');
        });
      });
      // Mesh capture frames (phase 9, player/src/mesh.js): JPEGs into a directory under this
      // checkout's data/, written atomically so a resumed capture trusts finished files only.
      // Gate 11: trained splats (data/splat/<name>/<file>.ply) for player/splat.html.
      server.middlewares.use('/splat', (req, res, next) => {
        const rel = decodeURIComponent((req.url || '/').split('?')[0].replace(/^\//, ''));
        // Gate 20: plus the look-around path (data/splat/<name>/look-path.json) for ?look=1.
        if (!/^[\w.-]+\/([\w.-]+\.ply|look-path\.json)$/.test(rel)) return next();
        const file = path.join(ROOT, 'data', 'splat', rel);
        if (!fs.existsSync(file)) return next();
        res.setHeader('Content-Type', rel.endsWith('.json') ? 'application/json' : 'application/octet-stream');
        fs.createReadStream(file).pipe(res);
      });
      server.middlewares.use('/__mesh/save', (req, res) => {
        const q = new URL(req.url, 'http://x').searchParams;
        const dir = q.get('dir') || '';
        const name = q.get('name');
        const target = path.resolve(ROOT, 'data', dir);
        if (req.method !== 'POST' || !safe(name) || !/^[\w.\/-]+$/.test(dir) || dir.includes('..')
          || !target.startsWith(path.join(ROOT, 'data') + path.sep)) {
          res.statusCode = 400;
          return res.end('bad request');
        }
        const chunks = [];
        req.on('data', (c) => chunks.push(c));
        req.on('end', () => {
          fs.mkdirSync(target, { recursive: true });
          const file = path.join(target, name);
          fs.writeFileSync(`${file}.part`, Buffer.concat(chunks));
          fs.renameSync(`${file}.part`, file);
          res.end('ok');
        });
      });
    },
  };
}

export default defineConfig(({ mode }) => {
  // Keys live in journey-engine/.env, shared with the engine. Only the browser
  // key for Map Tiles and the Mapillary client token are exposed to the page.
  const env = loadEnv(mode, SHARED, '');
  return {
    plugins: [cesium(), journeyFiles()],
    define: {
      __GOOGLE_3D_KEY__: JSON.stringify(env.GOOGLE_MAPS_API_KEY || ''),
      // Mapillary client tokens are meant for browsers.
      __MAPILLARY_TOKEN__: JSON.stringify(env.MAPILLARY_CLIENT_TOKEN || ''),
    },
    // Fixed port: the Google browser key and the ion token allow this origin by
    // referrer. 4173 belongs to God's Eye View; never fall back to another port.
    // JE_PLAYER_PORT moves a second checkout's player (4175 for the mesh capture, 4176 for worker3).
    server: { port: PORT, strictPort: true, host: 'localhost' },
  };
});
