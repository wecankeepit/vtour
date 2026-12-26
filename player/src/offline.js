// Offline street-level renderer for pano packages (?package=<name>): one
// equirectangular image per panorama, drawn by a small WebGL shader that looks
// in the controller's direction (rail heading + gaze offsets) and crossfades
// between consecutive panoramas as s advances. No key, no network beyond the
// local package files.
//
// journey-pano-package/2 (pkg.connector present) plays as the dash-cam connector instead: hard
// cuts pano to pano at the viewer's rate in panos a second (W/S), each pano facing its road heading,
// its pre-blurred texture mixed in by rate, easing into the stops (src/connector.js). v1 packages
// play as before.
import { advanceClock, blurMix, createClock, DEFAULTS, rateAt, seekPano, viewAt } from './connector.js';
import { sampleAt } from './rail.js';

const FADE_M = 14; // crossfade length between neighbouring panoramas (capped at 60% of their spacing)
const GAP_M = 40; // farther than this from every panorama counts as a gap
const KEEP_TEXTURES = 8;

const VERT = `attribute vec2 p; varying vec2 v; void main() { v = p; gl_Position = vec4(p, 0.0, 1.0); }`;
const FRAG = `precision highp float;
varying vec2 v;
uniform sampler2D texA, texB;
uniform float mixAB, centerA, centerB, yaw, pitch, tanHalf, aspect, dim;
const float PI = 3.14159265358979;
vec4 look(sampler2D t, float center, vec3 r) {
  float bearing = atan(r.x, r.y);
  float elev = asin(clamp(r.z, -1.0, 1.0));
  float u = fract(0.5 + (bearing - center) / (2.0 * PI));
  return texture2D(t, vec2(u, 0.5 - elev / PI));
}
void main() {
  vec3 f = vec3(sin(yaw) * cos(pitch), cos(yaw) * cos(pitch), sin(pitch));
  vec3 rt = normalize(vec3(cos(yaw), -sin(yaw), 0.0));
  vec3 up = cross(rt, f);
  vec3 r = normalize(f + v.x * tanHalf * aspect * rt + v.y * tanHalf * up);
  vec4 c = mix(look(texA, centerA, r), look(texB, centerB, r), mixAB);
  gl_FragColor = vec4(c.rgb * dim, 1.0);
}`;

/** Which panoramas to show at s, and how far into the crossfade (pure; tested). */
export function blendAt(panos, s) {
  const n = panos.length;
  if (!n) return null;
  let i = 0;
  while (i + 1 < n && panos[i + 1].s <= s) i += 1;
  const nearest = Math.min(...[i, i + 1].filter((k) => k < n).map((k) => Math.abs(panos[k].s - s)));
  if (s < panos[0].s) return { a: 0, b: 0, t: 0, gapM: panos[0].s - s, nearestM: nearest };
  if (i === n - 1) return { a: i, b: i, t: 0, gapM: s - panos[i].s, nearestM: nearest };
  const s0 = panos[i].s;
  const s1 = panos[i + 1].s;
  const fade = Math.min(FADE_M, 0.6 * (s1 - s0));
  const mid = (s0 + s1) / 2;
  const x = Math.max(0, Math.min(1, (s - (mid - fade / 2)) / fade));
  const t = x * x * (3 - 2 * x); // smoothstep
  return { a: i, b: i + 1, t, gapM: 0, nearestM: nearest };
}

export function createOfflinePlayer({ host, pkg, base, idx }) {
  const panos = pkg.panos.slice().sort((x, y) => x.s - y.s);
  const canvas = document.createElement('canvas');
  canvas.className = 'offline-canvas';
  host.appendChild(canvas);
  const gl = canvas.getContext('webgl', { preserveDrawingBuffer: true, antialias: false });
  if (!gl) throw new Error('WebGL is not available for the offline player');
  const sh = (type, src) => {
    const s = gl.createShader(type);
    gl.shaderSource(s, src);
    gl.compileShader(s);
    if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s));
    return s;
  };
  const prog = gl.createProgram();
  gl.attachShader(prog, sh(gl.VERTEX_SHADER, VERT));
  gl.attachShader(prog, sh(gl.FRAGMENT_SHADER, FRAG));
  gl.linkProgram(prog);
  gl.useProgram(prog);
  const buf = gl.createBuffer();
  gl.bindBuffer(gl.ARRAY_BUFFER, buf);
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);
  const loc = gl.getAttribLocation(prog, 'p');
  gl.enableVertexAttribArray(loc);
  gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);
  const U = Object.fromEntries(['texA', 'texB', 'mixAB', 'centerA', 'centerB', 'yaw', 'pitch', 'tanHalf', 'aspect', 'dim']
    .map((k) => [k, gl.getUniformLocation(prog, k)]));
  gl.uniform1i(U.texA, 0);
  gl.uniform1i(U.texB, 1);

  const st = { fovDeg: 75, shownA: null, shownB: null, t: 0, gap: true, loaded: 0, failed: 0, current: null, frames: 0 };
  const cfg = pkg.connector ? { ...DEFAULTS, ...pkg.connector } : null;
  const keep = cfg ? 48 : KEEP_TEXTURES;
  const clock = cfg ? createClock(panos, cfg) : null;
  let synced = false;
  let zoom = 1;
  // Each rail stop's pano (by id: the dwell pano), and the look to hold there.
  const byId = new Map(panos.map((p, k) => [p.id, k]));
  const stopPano = new Map();
  if (cfg) {
    (cfg.stopPanoIds || []).forEach((id, i) => {
      if (byId.has(id)) stopPano.set(byId.get(id), i);
    });
  }
  const railStops = idx.rail.stops || [];
  const stopLook = (i, p) => {
    const rs = railStops[i];
    if (!rs) return null;
    if (rs.dwellPano?.heading != null) return rs.dwellPano.heading;
    const r = Math.PI / 180;
    const y = Math.sin((rs.lon - p.lon) * r) * Math.cos(rs.lat * r);
    const x = Math.cos(p.lat * r) * Math.sin(rs.lat * r) - Math.sin(p.lat * r) * Math.cos(rs.lat * r) * Math.cos((rs.lon - p.lon) * r);
    return ((Math.atan2(y, x) / r) + 360) % 360;
  };
  const textures = new Map(); // key (index, or index + 'b' for the blur texture) -> {tex, used}
  const loading = new Map();
  const blank = gl.createTexture();
  gl.bindTexture(gl.TEXTURE_2D, blank);
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, 1, 1, 0, gl.RGBA, gl.UNSIGNED_BYTE, new Uint8Array([20, 20, 24, 255]));

  function texture(k, blur = false) {
    const key = blur ? `${k}b` : k;
    const file = blur ? panos[k].blur?.file : panos[k].file;
    if (!file) return null;
    const e = textures.get(key);
    if (e) {
      e.used = performance.now();
      return e.tex;
    }
    if (!loading.has(key)) {
      const img = new Image();
      loading.set(key, img);
      img.onload = () => {
        const tex = gl.createTexture();
        gl.bindTexture(gl.TEXTURE_2D, tex);
        gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, false);
        gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGB, gl.RGB, gl.UNSIGNED_BYTE, img);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
        textures.set(key, { tex, used: performance.now() });
        loading.delete(key);
        st.loaded += 1;
        if (textures.size > keep) {
          const old = [...textures.entries()].sort((x, y) => x[1].used - y[1].used)[0];
          gl.deleteTexture(old[1].tex);
          textures.delete(old[0]);
        }
      };
      img.onerror = () => {
        loading.delete(key);
        st.failed += 1;
        console.error(`offline package: could not load ${file}`);
      };
      img.src = `${base}/${file}`;
    }
    return null;
  }

  function resize() {
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    const w = Math.round(host.clientWidth * dpr);
    const h = Math.round(host.clientHeight * dpr);
    if (canvas.width !== w || canvas.height !== h) {
      canvas.width = w;
      canvas.height = h;
    }
    gl.viewport(0, 0, canvas.width, canvas.height);
  }

  const nearestPano = (sv) => {
    let best = 0;
    for (let k = 0; k < panos.length; k += 1) if (Math.abs(panos[k].s - sv) < Math.abs(panos[best].s - sv)) best = k;
    return best;
  };

  /**
   * package/2: run the connector clock for dt seconds and put the controller where it is. The
   * controller (external) keeps the dwell, pause and visited state; its targetSpeed is the rate in
   * panos a second. A seek elsewhere (J.seek, the HUD) resyncs the clock to the nearest pano.
   */
  function advance(ctrl, dt, nowS) {
    if (!clock) return;
    if (!synced || Math.abs(ctrl.s - panos[clock.k].s) > 0.5) {
      seekPano(clock, nearestPano(ctrl.s));
      synced = true;
    }
    const holding = ctrl.paused || ctrl.arrived || ctrl.dwell?.phase === 'hold';
    const res = advanceClock(clock, holding ? 0 : dt, {
      rate: holding ? 0 : ctrl.targetSpeed,
      stopAt: (k) => stopPano.has(k) && !ctrl.visited.has(stopPano.get(k)),
      ready: (k) => textures.has(k),
    });
    if (holding) clock.rate = ctrl.targetSpeed; // keep the asked rate for when play resumes
    const p = panos[clock.k];
    ctrl.s = p.s;
    const r = holding ? 0 : rateAt(p, ctrl.targetSpeed, cfg);
    ctrl.rateNow = r;
    ctrl.velocity = r && clock.k > 0 ? r * Math.max(0, p.s - panos[clock.k - 1].s) : 0;
    if (res.stopped != null) {
      const stop = idx.stops.find((x) => x.index === stopPano.get(res.stopped));
      if (stop) {
        ctrl.dwell = { stop, phase: 'hold', since: nowS };
        ctrl.events.push({ type: 'hold', stop, s: ctrl.s });
        ctrl.velocity = 0;
      }
    }
    if (clock.k >= panos.length - 1 && !ctrl.dwell && !ctrl.arrived) {
      ctrl.arrived = true;
      ctrl.events.push({ type: 'arrive', s: ctrl.s });
    }
  }

  function updateConnector(ctrl) {
    const k = clock.k;
    for (let j = k; j <= Math.min(panos.length - 1, k + 16); j += 1) texture(j);
    for (let j = k; j <= Math.min(panos.length - 1, k + 8); j += 1) texture(j, true);
    const ta = texture(k);
    const tb = texture(k, true);
    const p = panos[k];
    st.gap = false;
    st.shownA = k;
    st.shownB = k;
    const holding = ctrl.paused || ctrl.dwell?.phase === 'hold';
    let mix = tb && !holding ? blurMix(rateAt(p, ctrl.targetSpeed, cfg), cfg) : 0;
    if (tb && typeof window !== 'undefined' && window.__qaBlurMix != null) mix = window.__qaBlurMix; // QA: force the blur mix
    st.t = mix;
    st.current = p;
    st.rate = holding ? 0 : rateAt(p, ctrl.targetSpeed, cfg);
    st.stalls = clock.stalls;
    const v = viewAt(panos, k, stopLook, cfg);
    st.fovDeg = Math.max(30, Math.min(120, v.fov * zoom));
    gl.activeTexture(gl.TEXTURE0);
    gl.bindTexture(gl.TEXTURE_2D, ta || blank);
    gl.activeTexture(gl.TEXTURE1);
    gl.bindTexture(gl.TEXTURE_2D, tb || ta || blank);
    const rad = Math.PI / 180;
    gl.uniform1f(U.mixAB, ta ? mix : 0);
    gl.uniform1f(U.centerA, p.centerHeading * rad);
    gl.uniform1f(U.centerB, p.centerHeading * rad);
    gl.uniform1f(U.yaw, (v.yaw + ctrl.headingOffset) * rad);
    gl.uniform1f(U.pitch, Math.max(-85, Math.min(85, ctrl.pitchOffset)) * rad);
    gl.uniform1f(U.tanHalf, Math.tan((st.fovDeg / 2) * rad));
    gl.uniform1f(U.aspect, canvas.width / canvas.height);
    gl.uniform1f(U.dim, 1);
    gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
    st.frames += 1;
    return st;
  }

  /** Draw the view for the controller's state; called every frame while shown. */
  function update(ctrl) {
    resize();
    if (clock) return updateConnector(ctrl);
    const b = blendAt(panos, ctrl.s);
    if (!b) return st;
    // Prefetch around the current panorama.
    for (let k = Math.max(0, b.a - 1); k <= Math.min(panos.length - 1, b.a + 3); k += 1) texture(k);
    const ta = texture(b.a);
    const tb = texture(b.b);
    st.gap = b.nearestM > GAP_M;
    st.shownA = b.a;
    st.shownB = b.b;
    st.t = b.t;
    st.current = panos[b.t < 0.5 ? b.a : b.b];
    st.nextGapM = b.gapM;
    gl.activeTexture(gl.TEXTURE0);
    gl.bindTexture(gl.TEXTURE_2D, ta || blank);
    gl.activeTexture(gl.TEXTURE1);
    gl.bindTexture(gl.TEXTURE_2D, tb || ta || blank);
    const rad = Math.PI / 180;
    gl.uniform1f(U.mixAB, tb ? b.t : 0);
    gl.uniform1f(U.centerA, panos[b.a].centerHeading * rad);
    gl.uniform1f(U.centerB, panos[b.b].centerHeading * rad);
    gl.uniform1f(U.yaw, (sampleAt(idx, ctrl.s).heading + ctrl.headingOffset) * rad);
    gl.uniform1f(U.pitch, Math.max(-85, Math.min(85, ctrl.pitchOffset)) * rad);
    gl.uniform1f(U.tanHalf, Math.tan((st.fovDeg / 2) * rad));
    gl.uniform1f(U.aspect, canvas.width / canvas.height);
    gl.uniform1f(U.dim, st.gap ? 0.35 : 1);
    gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
    st.frames += 1;
    return st;
  }

  return {
    canvas,
    state: st,
    update,
    advance,
    panos,
    connector: cfg,
    zoomBy(f) {
      if (cfg) zoom = Math.max(0.3, Math.min(1.1, zoom * f));
      else st.fovDeg = Math.max(30, Math.min(110, st.fovDeg * f));
    },
  };
}
