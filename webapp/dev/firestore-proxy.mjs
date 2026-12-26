// Dev only (vite dev, never built): a narrow Firestore proxy so the New tour screen can be checked
// headless against the PC's real runner without a browser sign-in. It uses the gcloud CLI's login on
// this PC (the runner's own way in, engine/tourd.py), keeps the token server-side, and allows:
//   GET  /dev-firestore/doc/<tours|runners|tourRequests>/<id>
//   GET  /dev-firestore/list/tours
//   POST /dev-firestore/create/tourRequests/worker1-test-<...>   (body: the document)
//   POST /dev-firestore/update/tourRequests/worker1-test-<...>   (body: a patch, dotted keys allowed)
//   GET  /dev-firestore/storage-url?path=tours/<...>  a Storage download URL exactly as the hosted app
//        gets it from getDownloadURL (percent-encoded path, the object's download token)
// Writes only ever touch request ids that start with worker1-test-.
import { spawn } from 'node:child_process';

const PROJECT = 'your-project-id';
const DOCS = `https://firestore.googleapis.com/v1/projects/${PROJECT}/databases/(default)/documents`;
const READ_COLS = new Set(['tours', 'runners', 'tourRequests']);
const TEST_ID = /^worker1-test-[A-Za-z0-9_-]{1,48}$/;

let tok = null;
let tokAt = 0;
function token() {
  if (tok && Date.now() - tokAt < 30 * 60 * 1000) return Promise.resolve(tok);
  return new Promise((resolve, reject) => {
    const p = spawn('gcloud', ['auth', 'print-access-token'], { shell: true, stdio: ['ignore', 'pipe', 'pipe'] });
    let out = '';
    let err = '';
    p.stdout.on('data', (d) => { out += d; });
    p.stderr.on('data', (d) => { err += d; });
    p.on('exit', (code) => {
      if (code === 0 && out.trim()) {
        tok = out.trim();
        tokAt = Date.now();
        resolve(tok);
      } else reject(new Error(`gcloud auth print-access-token: ${err.slice(0, 200)}`));
    });
  });
}

export function enc(v) {
  if (v === null || v === undefined) return { nullValue: null };
  if (typeof v === 'boolean') return { booleanValue: v };
  if (typeof v === 'number') return Number.isInteger(v) ? { integerValue: String(v) } : { doubleValue: v };
  if (typeof v === 'string') return { stringValue: v };
  if (Array.isArray(v)) {
    if (v.some(Array.isArray)) throw new Error('Firestore arrays cannot hold arrays');
    return { arrayValue: { values: v.map(enc) } };
  }
  if (typeof v === 'object') return { mapValue: { fields: Object.fromEntries(Object.entries(v).map(([k, x]) => [k, enc(x)])) } };
  throw new Error(`cannot store ${typeof v}`);
}
export function dec(v) {
  if (!v || 'nullValue' in v) return null;
  if ('booleanValue' in v) return v.booleanValue;
  if ('integerValue' in v) return Number(v.integerValue);
  if ('doubleValue' in v) return Number(v.doubleValue);
  if ('stringValue' in v) return v.stringValue;
  if ('timestampValue' in v) return v.timestampValue;
  if ('mapValue' in v) return Object.fromEntries(Object.entries(v.mapValue.fields || {}).map(([k, x]) => [k, dec(x)]));
  if ('arrayValue' in v) return (v.arrayValue.values || []).map(dec);
  if ('geoPointValue' in v) return { lat: v.geoPointValue.latitude, lon: v.geoPointValue.longitude };
  return null;
}
const fromDoc = (d) => ({ id: d.name.split('/').pop(), ...Object.fromEntries(Object.entries(d.fields || {}).map(([k, x]) => [k, dec(x)])) });

/** A patch with dotted keys as Firestore fields (nested maps) and its update mask. */
export function patchBody(patch) {
  const fields = {};
  for (const [k, v] of Object.entries(patch)) {
    const parts = k.split('.');
    let o = fields;
    for (const p of parts.slice(0, -1)) o = o[p] && typeof o[p] === 'object' && !Array.isArray(o[p]) ? o[p] : (o[p] = {});
    o[parts[parts.length - 1]] = v;
  }
  return { fields: Object.fromEntries(Object.entries(fields).map(([k, x]) => [k, enc(x)])), mask: Object.keys(patch) };
}

async function rest(method, url, body) {
  const r = await fetch(url, { method, headers: { Authorization: `Bearer ${await token()}`, 'Content-Type': 'application/json' },
    body: body ? JSON.stringify(body) : undefined });
  const text = await r.text();
  if (r.status === 401) tok = null;
  return { status: r.status, json: text ? JSON.parse(text) : null };
}

const readBody = (req) => new Promise((resolve, reject) => {
  let s = '';
  req.on('data', (d) => { s += d; if (s.length > 200000) reject(new Error('too large')); });
  req.on('end', () => { try { resolve(JSON.parse(s || '{}')); } catch (e) { reject(e); } });
});

export function devFirestore() {
  return async (req, res, next) => {
    const send = (code, obj) => {
      res.statusCode = code;
      res.setHeader('Content-Type', 'application/json');
      res.setHeader('Cache-Control', 'no-store');
      res.end(JSON.stringify(obj));
    };
    try {
      const [, op, col, id] = (req.url || '').split('?')[0].split('/').map(decodeURIComponent);
      if (req.method === 'GET' && op === 'storage-url') {
        const path = new URL(req.url, 'http://x').searchParams.get('path') || '';
        if (!/^tours\/[A-Za-z0-9._\/-]+$/.test(path) || path.includes('..')) return send(400, { error: 'tours/ paths only' });
        const bucket = 'your-project-id.firebasestorage.app';
        const r = await rest('GET', `https://storage.googleapis.com/storage/v1/b/${bucket}/o/${encodeURIComponent(path)}`);
        if (r.status === 404) return send(200, null);
        if (r.status !== 200) return send(502, { error: r.json?.error?.message || r.status });
        const tok = String(r.json?.metadata?.firebaseStorageDownloadTokens || '').split(',')[0];
        if (!tok) return send(200, null);
        return send(200, { url: `https://firebasestorage.googleapis.com/v0/b/${bucket}/o/${encodeURIComponent(path)}?alt=media&token=${tok}` });
      }
      if (req.method === 'GET' && op === 'doc' && READ_COLS.has(col) && id) {
        const r = await rest('GET', `${DOCS}/${col}/${encodeURIComponent(id)}`);
        if (r.status === 404) return send(200, null);
        if (r.status !== 200) return send(502, { error: r.json?.error?.message || r.status });
        return send(200, fromDoc(r.json));
      }
      if (req.method === 'GET' && op === 'list' && col === 'tours') {
        const r = await rest('GET', `${DOCS}/tours?pageSize=100`);
        if (r.status !== 200) return send(502, { error: r.json?.error?.message || r.status });
        return send(200, (r.json?.documents || []).map(fromDoc));
      }
      if (req.method === 'POST' && (op === 'create' || op === 'update') && col === 'tourRequests' && TEST_ID.test(id || '')) {
        const body = await readBody(req);
        const { fields, mask } = patchBody(body);
        const q = op === 'create' ? 'currentDocument.exists=false' : ['currentDocument.exists=true', ...mask.map((m) => `updateMask.fieldPaths=${encodeURIComponent(m)}`)].join('&');
        const r = await rest('PATCH', `${DOCS}/tourRequests/${encodeURIComponent(id)}?${q}`, { fields });
        if (r.status !== 200) return send(502, { error: r.json?.error?.message || r.status });
        return send(200, fromDoc(r.json));
      }
      return next();
    } catch (e) {
      return send(500, { error: String(e?.message || e) });
    }
  };
}
