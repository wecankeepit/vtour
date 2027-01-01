// The inlay map, as in the films (engine/inlay.py, style from the journey's inlay.json): the static
// base the export rendered (minimap.png), with the route done, the stops lighting up as they are
// reached, the current stop's title and the moving marker drawn on top.

const R = 6371008.8;

/**
 * The route point nearest to map pixel (x, y): {s, d} with d its distance in map pixels, from the
 * route's polyline [{s, p: [x, y]}] (s interpolated along the nearest segment). Pure.
 */
export function nearestOnRoute(route, x, y) {
  let best = null;
  for (let j = 0; j < route.length; j += 1) {
    const a = route[j];
    const b = route[j + 1] || a;
    const dx = b.p[0] - a.p[0];
    const dy = b.p[1] - a.p[1];
    const L = dx * dx + dy * dy;
    const u = L > 0 ? Math.max(0, Math.min(1, ((x - a.p[0]) * dx + (y - a.p[1]) * dy) / L)) : 0;
    const d = Math.hypot(a.p[0] + u * dx - x, a.p[1] + u * dy - y);
    if (!best || d < best.d) best = { s: a.s + u * (b.s - a.s), d };
  }
  return best;
}
const rad = (d) => (d * Math.PI) / 180;

/**
 * How far up the map must go so that the touch buttons in the screen's corner (Walk, Ride) don't lie over it: 0 when they
 * don't meet. `hang` is how far its own buttons stick out below it. It never leaves the stage's top edge.
 * All are rects with left, top, right, bottom.
 */
export function liftOver(map, buttons, stage, hang = 0, gap = 6) {
  if (buttons.right <= buttons.left || map.right <= buttons.left || map.left >= buttons.right || map.top >= buttons.bottom) return 0;
  const lift = map.bottom + hang + gap - buttons.top;
  return Math.round(Math.max(0, Math.min(lift, map.top - stage.top - 4)));
}

/**
 * titles: the stops' titles in the viewer's language (the manifest's, in route order), drawn in place of
 * the inlay's own (which the export wrote in the place's language); used when the counts match.
 */
export function createMinimap(canvas, inlay, baseImg, supersample = 2, { titles = null } = {}) {
  const ctx = canvas.getContext('2d');
  const mf = inlay.map;
  const style = inlay.style || {};
  const C = style.colors || {};
  const Z = style.sizes || {};
  const k0 = Math.cos(rad(mf.lat0));
  const px = (lat, lon) => {
    const x = rad(lon - mf.lon0) * R * k0;
    const y = rad(lat - mf.lat0) * R;
    return [(x - mf.cx_m) / mf.m_per_px + mf.w / 2, mf.h / 2 - (y - mf.cy_m) / mf.m_per_px];
  };
  const route = inlay.route.map((r) => ({ s: r[2], p: px(r[0], r[1]) }));
  const named = Array.isArray(titles) && titles.length === inlay.stops.length;
  const stops = inlay.stops.map((st, i) => ({ ...st, title: named && titles[i] ? titles[i] : st.title, p: px(st.lat, st.lon) }));
  const lightS = style.stopLightS || 0.8;

  return {
    /**
     * The route position under a click at client (x, y), or null when it is further than tolPx (CSS
     * px) from the route (or off the map).
     */
    pick(clientX, clientY, tolPx = 24) {
      const r = canvas.getBoundingClientRect();
      if (!r.width || !r.height) return null;
      const k = mf.w / r.width;
      const x = (clientX - r.left) * k;
      const y = (clientY - r.top) * (mf.h / r.height);
      if (x < 0 || y < 0 || x > mf.w || y > mf.h) return null;
      const n = nearestOnRoute(route, x, y);
      return n && n.d <= tolPx * k ? n.s : null;
    },
    /** Client (page) coordinates of route position s on the map (checks click there). */
    clientAt(s) {
      const r = canvas.getBoundingClientRect();
      let j = 0;
      while (j < route.length - 2 && route[j + 1].s < s) j += 1;
      const a = route[j];
      const b = route[j + 1] || a;
      const u = b.s > a.s ? Math.max(0, Math.min(1, (s - a.s) / (b.s - a.s))) : 0;
      const x = a.p[0] + u * (b.p[0] - a.p[0]);
      const y = a.p[1] + u * (b.p[1] - a.p[1]);
      return { x: r.left + (x * r.width) / mf.w, y: r.top + (y * r.height) / mf.h };
    },
    /** Size in CSS px for a stage of height stageH (the films' inlay is 384 px wide at 1080p). */
    /** Size it so its longer side is px pixels (the drone-led triptych's small corner map). */
    layoutPx(px) {
      this.layout((px * 1080) / Math.max(mf.w, mf.h));
    },
    layout(stageH) {
      const scale = stageH / 1080;
      const w = Math.round(mf.w * scale);
      const h = Math.round(mf.h * scale);
      canvas.style.width = `${w}px`;
      canvas.style.height = `${h}px`;
      canvas.width = mf.w * supersample;
      canvas.height = mf.h * supersample;
    },
    /** s: route position; latlon: marker; lit: Map stop -> time it lit (performance.now ms); active stop or null. */
    draw(s, latlon, lit, active, now) {
      const ss = supersample;
      ctx.setTransform(1, 0, 0, 1, 0, 0);
      ctx.globalAlpha = style.alpha || 0.92;
      ctx.drawImage(baseImg, 0, 0, canvas.width, canvas.height);
      ctx.globalAlpha = 1;
      ctx.setTransform(ss, 0, 0, ss, 0, 0);
      ctx.lineCap = 'round';
      ctx.lineJoin = 'round';
      ctx.beginPath();
      let started = false;
      for (const r of route) {
        if (r.s > s) break;
        if (started) ctx.lineTo(r.p[0], r.p[1]);
        else ctx.moveTo(r.p[0], r.p[1]);
        started = true;
      }
      const m = px(latlon.lat, latlon.lon);
      if (started) ctx.lineTo(m[0], m[1]);
      ctx.strokeStyle = C.routeDone || '#eb6e19';
      ctx.lineWidth = Z.routeDone || 4;
      ctx.stroke();
      stops.forEach((st, i) => {
        const at = lit.get(i);
        const on = at != null;
        const r = i === active ? Z.stopActive || 7 : Z.stop || 5;
        if (on && now - at < lightS * 1000) {
          const u = Math.max(0, Math.min(1, (now - at) / (lightS * 1000)));
          ctx.beginPath();
          ctx.arc(st.p[0], st.p[1], r + ((Z.stopPulseMax || 18) - r) * (1 - (1 - u) ** 2), 0, Math.PI * 2);
          ctx.strokeStyle = C.stopPulse || '#eb6e19';
          ctx.globalAlpha = 1 - u;
          ctx.lineWidth = 2;
          ctx.stroke();
          ctx.globalAlpha = 1;
        }
        ctx.beginPath();
        ctx.arc(st.p[0], st.p[1], r + 1, 0, Math.PI * 2);
        ctx.fillStyle = C.stopRing || '#fff';
        ctx.fill();
        ctx.beginPath();
        ctx.arc(st.p[0], st.p[1], r, 0, Math.PI * 2);
        if (on) {
          ctx.fillStyle = C.stopLit || '#eb6e19';
          ctx.fill();
        } else {
          ctx.strokeStyle = C.stopUnlit || '#737882';
          ctx.lineWidth = Z.stopUnlitStroke || 2;
          ctx.stroke();
        }
      });
      ctx.beginPath();
      ctx.arc(m[0], m[1], Z.markerRing || 9, 0, Math.PI * 2);
      ctx.fillStyle = C.markerRing || '#fff';
      ctx.fill();
      ctx.beginPath();
      ctx.arc(m[0], m[1], Z.marker || 6, 0, Math.PI * 2);
      ctx.fillStyle = C.marker || '#eb6e19';
      ctx.fill();
      if (active != null && stops[active]) {
        const t = stops[active].title;
        const fs = Math.max(12, Math.round(mf.h * (Z.labelFontFrac || 0.0417)));
        ctx.font = `bold ${fs}px Arial`;
        const tw = Math.min(ctx.measureText(t).width, mf.w - 20);
        const [x0, y0] = stops[active].p;
        const bx = Math.max(4, Math.min(mf.w - tw - 12, x0 - tw / 2 - 4));
        const by = y0 - 14 - fs - 8 < 4 ? y0 + 14 : y0 - 14 - fs - 8;
        ctx.fillStyle = 'rgba(35,35,35,0.88)';
        ctx.fillRect(bx, by, tw + 8, fs + 8);
        ctx.fillStyle = '#fff';
        ctx.fillText(t, bx + 4, by + fs + 1, mf.w - 20);
      }
      ctx.setTransform(1, 0, 0, 1, 0, 0);
      ctx.strokeStyle = C.border || '#5a5a5a';
      ctx.lineWidth = ss;
      ctx.strokeRect(0, 0, canvas.width, canvas.height);
    },
  };
}
