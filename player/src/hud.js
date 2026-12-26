// Thin HUD: distance travelled, next stop, speed, attribution, and the story card.
const $ = (id) => document.getElementById(id);

const BASE_ATTRIBUTION = 'Map data © OpenStreetMap contributors (ODbL) · Routing: GraphHopper · Stories: Explore Baltimore Heritage';
export let ATTRIBUTION = `Imagery: Google · ${BASE_ATTRIBUTION}`;

const km = (m) => (m >= 1000 ? `${(m / 1000).toFixed(2)} km` : `${Math.round(m)} m`);

export function createHud(idx, imagery = 'google-3d') {
  ATTRIBUTION = `Imagery: ${imagery === 'google-3d' ? 'Google' : 'OpenStreetMap tiles (fallback)'} · ${BASE_ATTRIBUTION}`;
  $('attribution').textContent = ATTRIBUTION;
  $('title').textContent = idx.rail.title;
  let cardStop = null;

  function update(ctrl, rig, next) {
    $('dist').textContent = `${km(ctrl.s)} of ${km(idx.length)}`;
    const v = ctrl.velocity.toFixed(1);
    $('speed').textContent = ctrl.paused
      ? 'paused'
      : ctrl.external
      ? `${Math.round(ctrl.targetSpeed * 10) / 10} panos/s${ctrl.rateNow && Math.abs(ctrl.rateNow - ctrl.targetSpeed) > 0.2 ? ` (now ${ctrl.rateNow.toFixed(1)})` : ''}`
      : `${v} m/s${Math.abs(ctrl.targetSpeed - ctrl.velocity) > 0.2 && !ctrl.dwell ? ` → ${Math.round(ctrl.targetSpeed * 10) / 10}` : ''}`;
    $('next').textContent = ctrl.arrived
      ? 'Arrived'
      : ctrl.dwell?.phase === 'hold'
        ? `At: ${ctrl.dwell.stop.title}`
        : next
        ? `Next: ${next.title} in ${km(Math.max(0, next.s - ctrl.s))}`
        : 'No more stops';
    $('view').textContent = `${ctrl.studio ? 'Earth Studio move' : ctrl.perspective === 'street' ? 'street level' : rig.preset().name}${rig.state.zoom !== 1 ? ` ×${rig.state.zoom.toFixed(2)}` : ''}`;
    const hold = ctrl.dwell?.phase === 'hold' ? ctrl.dwell.stop : null;
    if (hold !== cardStop) {
      cardStop = hold;
      showCard(hold);
    }
  }

  function showCard(stop) {
    const card = $('card');
    if (!stop) {
      card.hidden = true;
      return;
    }
    $('card-title').textContent = stop.title;
    $('card-sub').textContent = stop.subtitle || '';
    $('card-story').textContent = stop.story || '';
    const link = $('card-link');
    link.href = stop.sourceUrl;
    link.textContent = `${stop.source || 'Source'} ↗`;
    const tours = (stop.tours || []).slice(0, 2).join(' · ');
    $('card-tours').textContent = tours ? `On the tour: ${tours}` : '';
    const img = $('card-img');
    img.hidden = !stop.imageUrl;
    if (stop.imageUrl) img.src = stop.imageUrl;
    card.hidden = false;
  }

  function toast(text, ms = 2500) {
    const t = $('toast');
    t.textContent = text;
    t.hidden = false;
    clearTimeout(toast._t);
    toast._t = setTimeout(() => (t.hidden = true), ms);
  }

  /** Imagery provider part of the attribution line (the rest stays fixed). */
  function setImagery(text) {
    const next = `Imagery: ${text} · ${BASE_ATTRIBUTION}`;
    if (next === ATTRIBUTION) return;
    ATTRIBUTION = next;
    $('attribution').textContent = ATTRIBUTION;
  }

  return { update, toast, setImagery, card: () => cardStop };
}

/** Composite the WebGL frame with the HUD text, so saved frames carry attribution. */
export function composeFrame(canvas, { lines, card, credits }) {
  const out = document.createElement('canvas');
  out.width = canvas.width;
  out.height = canvas.height;
  const g = out.getContext('2d');
  g.drawImage(canvas, 0, 0);
  const scale = canvas.width / canvas.clientWidth;
  g.scale(scale, scale);
  const w = canvas.clientWidth;
  const h = canvas.clientHeight;
  g.font = '600 14px system-ui, sans-serif';
  const boxW = Math.max(...lines.map((l) => g.measureText(l).width)) + 24;
  g.fillStyle = 'rgba(15,18,24,0.72)';
  g.fillRect(12, 12, boxW, 14 + lines.length * 20);
  g.fillStyle = '#fff';
  lines.forEach((l, i) => g.fillText(l, 24, 32 + i * 20));
  if (card) {
    const cw = Math.min(380, w * 0.36);
    const words = (card.story || '').split(/\s+/);
    const wrapped = [];
    g.font = '13px system-ui, sans-serif';
    let cur = '';
    for (const word of words) {
      if (g.measureText(`${cur} ${word}`).width > cw - 28) {
        wrapped.push(cur);
        cur = word;
      } else cur = cur ? `${cur} ${word}` : word;
    }
    if (cur) wrapped.push(cur);
    const ch = 70 + wrapped.length * 18 + 22;
    const x = w - cw - 16;
    g.fillStyle = 'rgba(250,248,242,0.95)';
    g.fillRect(x, 16, cw, ch);
    g.fillStyle = '#1b1b1b';
    g.font = '700 16px system-ui, sans-serif';
    g.fillText(card.title, x + 14, 42);
    g.font = 'italic 12px system-ui, sans-serif';
    g.fillStyle = '#555';
    g.fillText(card.subtitle || '', x + 14, 60);
    g.font = '13px system-ui, sans-serif';
    g.fillStyle = '#1b1b1b';
    wrapped.forEach((l, i) => g.fillText(l, x + 14, 84 + i * 18));
    g.fillStyle = '#7a4b00';
    g.fillText(`${card.source}: ${card.sourceUrl}`, x + 14, 84 + wrapped.length * 18 + 8);
  }
  g.font = '12px system-ui, sans-serif';
  const attr = [ATTRIBUTION, credits].filter(Boolean).join('   |   ');
  g.fillStyle = 'rgba(0,0,0,0.6)';
  g.fillRect(0, h - 22, w, 22);
  g.fillStyle = '#fff';
  g.fillText(attr, 10, h - 7);
  return out.toDataURL('image/png');
}
