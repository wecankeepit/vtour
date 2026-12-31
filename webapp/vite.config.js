import path from 'node:path';
import { fileURLToPath } from 'node:url';
import fs from 'node:fs';
import { execFileSync } from 'node:child_process';
import { defineConfig } from 'vite';

const here = path.dirname(fileURLToPath(import.meta.url));

// Dev only: the tour packages written by engine/webexport.py (data/web/<slug>/) are served at
// /tour-data/<slug>/ with range requests (video seeks). VTOUR_DATA points elsewhere, e.g. the main
// checkout's data/web when running from a worktree. Builds never include them: the hosted app reads
// them from Firebase Storage.
// The public example (VITE_DEMO=1, src/config.js) has its own tours, data/demo (tools/open_tour.py), and is the only build
// that takes them along: they are made from pictures that anyone may share.
const demo = process.env.VITE_DEMO === '1';
const dataDir = process.env.VTOUR_DATA || path.resolve(here, '..', 'data', demo ? 'demo' : 'web');
// Dev only: the seeding dry run's files (the seedlab page) at /seed-data/: VTOUR_SEED (e.g. the main
// checkout's data/seed-dryrun) or the dev fixtures; index.json made from the case folders when absent.
const seedDir = process.env.VTOUR_SEED || path.resolve(here, 'dev', 'seedlab-fixtures');

export default defineConfig(({ command }) => ({
  // The hosted frame policy (firebase.json) in dev too: only the youtube-nocookie embed (and Firebase
  // Auth's own frame) may be framed.
  // (dev also 'self': dev/fake-yt.html, the local stand-in for the embed in the captions checks)
  server: { port: 4177, strictPort: true, host: '127.0.0.1', headers: { 'Content-Security-Policy': "frame-src 'self' https://www.youtube-nocookie.com https://your-project-id.firebaseapp.com https://bloomwinnow.firebaseapp.com" } },
  preview: { port: 4177, strictPort: true, host: '127.0.0.1' },
  publicDir: 'public', // the web app manifest and its icons (scripts/make-icons.mjs)
  plugins: [
    {
      name: 'vtour-local-data',
      apply: 'serve',
      async configureServer(server) {
        const { default: sirv } = await import('sirv');
        const serve = sirv(dataDir, { dev: true, etag: true });
        // Dev only: VTOUR_THROTTLE_KBPS / VTOUR_STALL slow or hang the tour files (dev/throttle.mjs), to
        // reproduce a slow storage host's socket starvation locally; /dev-throttle-stats reports it.
        const { throttle } = await import('./dev/throttle.mjs');
        const slow = throttle({ kbps: +(process.env.VTOUR_THROTTLE_KBPS || 0), stall: +(process.env.VTOUR_STALL || 0) });
        server.middlewares.use('/dev-throttle-stats', (req, res) => { res.setHeader('Content-Type', 'application/json'); res.end(JSON.stringify(slow.stats)); });
        server.middlewares.use('/tour-data', slow);
        server.middlewares.use('/tour-data', (req, res, next) => serve(req, res, next));
        const serveSeed = sirv(seedDir, { dev: true, etag: true });
        // Dev only: the area-first stop step's fixtures for the mock runner (&mockCase=seed / dinners).
        const serveStep = sirv(path.resolve(here, 'dev', 'seedstep-fixtures'), { dev: true, etag: true });
        server.middlewares.use('/seed-step', (req, res, next) => serveStep(req, res, next));
        const { seedIndex } = await import('./dev/seedindex.mjs');
        const fsx = await import('node:fs');
        server.middlewares.use('/seed-data', (req, res, next) => {
          if (req.url.split('?')[0] === '/index.json' && !fsx.existsSync(path.join(seedDir, 'index.json'))) {
            res.setHeader('Content-Type', 'application/json');
            res.setHeader('Cache-Control', 'no-cache');
            res.end(JSON.stringify(seedIndex(seedDir)));
            return;
          }
          serveSeed(req, res, next);
        });
        // Dev only: the narrow Firestore proxy for checking the New tour screen against the real runner
        // (dev/firestore-proxy.mjs: the gcloud login stays server-side; writes only worker1-test-* requests).
        const { devFirestore } = await import('./dev/firestore-proxy.mjs');
        server.middlewares.use('/dev-firestore', devFirestore());
      },
    },
    demo && {
      name: 'vtour-demo-tours',
      apply: 'build',
      // Its page says nothing of a private app, and search engines may list it.
      transformIndexHtml: (html) => html.replace(/ *<p>Private\..*?<\/p>\n/, '').replace(/ *<meta name="robots".*?>\n/, ''),
      closeBundle() {
        const app = path.resolve(here, 'dist-demo', 'manifest.webmanifest');
        const words = { name: 'vtour', short_name: 'vtour', description: 'Any two places, one guided walk: the public example.' };
        fs.writeFileSync(app, JSON.stringify({ ...JSON.parse(fs.readFileSync(app, 'utf8')), ...words }, null, 2));
        // How vtour came to be, for the question marks beside its parts.
        execFileSync(process.execPath, ['functions/wikiware/story.js', '../annotations.json', 'story.parts.json', 'dist-demo/story.json'], { cwd: here, stdio: 'inherit' });
        // Only tours whose every picture carries its maker and an open licence.
        const tours = JSON.parse(fs.readFileSync(path.join(dataDir, 'index.json'), 'utf8'));
        const out = path.resolve(here, 'dist-demo', 'tour-data');
        for (const { slug } of tours) {
          const man = JSON.parse(fs.readFileSync(path.join(dataDir, slug, 'manifest.json'), 'utf8'));
          const bad = man.panos.find((p) => !['panoramax', 'mapillary'].includes(p.provider) || !p.credit || !p.license);
          if (bad || man.drone) throw new Error(`${slug}: not openly licensed throughout, so it can't be in the example`);
          fs.cpSync(path.join(dataDir, slug), path.join(out, slug), { recursive: true, filter: (f) => !f.endsWith('.id') });
        }
        fs.copyFileSync(path.join(dataDir, 'index.json'), path.join(out, 'index.json'));
      },
    },
  ].filter(Boolean),
  build: { target: 'es2022', chunkSizeWarningLimit: 1200, ...(demo ? { outDir: 'dist-demo' } : {}) },
}));
