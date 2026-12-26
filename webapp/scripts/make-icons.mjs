// The app icon, drawn in code (no image tools): a dark tile, an orange disc and a white "V" path, as
// PNGs for Add to Home Screen (public/icons/: 180 for iOS's apple-touch-icon, 192 and 512 for the web
// app manifest; the 512 also as a maskable icon, its art inside the safe circle).
//   node scripts/make-icons.mjs
import fs from 'node:fs';
import path from 'node:path';
import zlib from 'node:zlib';
import { fileURLToPath } from 'node:url';

const OUT = path.join(path.dirname(fileURLToPath(import.meta.url)), '..', 'public', 'icons');
const BG = [14, 15, 17];
const ORANGE = [235, 110, 25];
const WHITE = [255, 255, 255];

const CRC = new Uint32Array(256).map((_, n) => {
  let c = n;
  for (let k = 0; k < 8; k += 1) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
  return c >>> 0;
});
function crc32(buf) {
  let c = 0xffffffff;
  for (const b of buf) c = CRC[(c ^ b) & 0xff] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}
function chunk(type, data) {
  const len = Buffer.alloc(4);
  len.writeUInt32BE(data.length);
  const td = Buffer.concat([Buffer.from(type, 'ascii'), data]);
  const crc = Buffer.alloc(4);
  crc.writeUInt32BE(crc32(td));
  return Buffer.concat([len, td, crc]);
}
function png(size, rgb) {
  const raw = Buffer.alloc(size * (size * 3 + 1));
  for (let y = 0; y < size; y += 1) {
    raw[y * (size * 3 + 1)] = 0;
    rgb.copy(raw, y * (size * 3 + 1) + 1, y * size * 3, (y + 1) * size * 3);
  }
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(size, 0);
  ihdr.writeUInt32BE(size, 4);
  ihdr[8] = 8; // bit depth
  ihdr[9] = 2; // RGB
  return Buffer.concat([Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]), chunk('IHDR', ihdr),
    chunk('IDAT', zlib.deflateSync(raw, { level: 9 })), chunk('IEND', Buffer.alloc(0))]);
}

// Distance from point p to segment ab (unit square coordinates).
function segDist(px, py, ax, ay, bx, by) {
  const dx = bx - ax;
  const dy = by - ay;
  const t = Math.max(0, Math.min(1, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)));
  return Math.hypot(px - ax - t * dx, py - ay - t * dy);
}

/** The colour at (u, v) in 0..1: art scaled by `k` about the centre (maskable icons keep it inside 0.8). */
function shade(u, v, k) {
  const x = 0.5 + (u - 0.5) / k;
  const y = 0.5 + (v - 0.5) / k;
  const r = Math.hypot(x - 0.5, y - 0.5);
  if (r > 0.4) return BG;
  // A "V" stroke: two segments meeting low, round caps.
  const w = 0.055;
  if (segDist(x, y, 0.33, 0.32, 0.5, 0.68) < w || segDist(x, y, 0.67, 0.32, 0.5, 0.68) < w) return WHITE;
  return ORANGE;
}

function draw(size, k) {
  const ss = 4;
  const rgb = Buffer.alloc(size * size * 3);
  for (let y = 0; y < size; y += 1) {
    for (let x = 0; x < size; x += 1) {
      const acc = [0, 0, 0];
      for (let j = 0; j < ss; j += 1) {
        for (let i = 0; i < ss; i += 1) {
          const c = shade((x + (i + 0.5) / ss) / size, (y + (j + 0.5) / ss) / size, k);
          acc[0] += c[0];
          acc[1] += c[1];
          acc[2] += c[2];
        }
      }
      const o = (y * size + x) * 3;
      for (let c = 0; c < 3; c += 1) rgb[o + c] = Math.round(acc[c] / (ss * ss));
    }
  }
  return png(size, rgb);
}

fs.mkdirSync(OUT, { recursive: true });
for (const [name, size, k] of [['icon-180.png', 180, 1], ['icon-192.png', 192, 1], ['icon-512.png', 512, 1], ['icon-maskable-512.png', 512, 0.8]]) {
  fs.writeFileSync(path.join(OUT, name), draw(size, k));
  console.log(name, size);
}
