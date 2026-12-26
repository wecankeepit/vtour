// Recording: the active renderer's canvas plus the HUD, ticker, story card and
// attribution drawn into one 2D canvas, captured at 30 fps with MediaRecorder
// to WebM. The overlays are pixels in the video, not DOM. ffmpeg is not
// installed, so WebM is the delivered format.

const FPS = 30;

function pickType() {
  for (const t of ['video/webm;codecs=vp9', 'video/webm;codecs=vp8', 'video/webm']) {
    if (window.MediaRecorder?.isTypeSupported?.(t)) return t;
  }
  return '';
}

function wrap(g, text, width) {
  const out = [];
  let line = '';
  for (const word of String(text || '').split(/\s+/)) {
    if (line && g.measureText(`${line} ${word}`).width > width) {
      out.push(line);
      line = word;
    } else line = line ? `${line} ${word}` : word;
  }
  if (line) out.push(line);
  return out;
}

/**
 * @param {() => HTMLCanvasElement|null} source  the active renderer's canvas (Cesium or MapillaryJS)
 * @param {() => object} overlay  {lines, ticker, attribution, card}
 */
export function createRecorder({ source, overlay, onSaved }) {
  const out = document.createElement('canvas');
  const g = out.getContext('2d');
  const st = { recording: false, frames: 0, startedAt: 0, bytes: 0, mime: pickType(), lastBlob: null, lastName: null };
  let rec = null;
  let chunks = [];
  let timer = null;

  function draw() {
    const src = source();
    const w = window.innerWidth;
    const h = window.innerHeight;
    if (out.width !== w || out.height !== h) {
      out.width = w;
      out.height = h;
    }
    g.fillStyle = '#000';
    g.fillRect(0, 0, w, h);
    if (src && src.width && src.height) {
      // Fit the source canvas (device pixels) to the CSS-pixel frame.
      const r = src.getBoundingClientRect();
      g.drawImage(src, r.left, r.top, r.width || w, r.height || h);
    }
    const o = overlay();
    g.font = '600 14px system-ui, sans-serif';
    const boxW = Math.max(...o.lines.map((l) => g.measureText(l).width)) + 24;
    g.fillStyle = 'rgba(15,18,24,0.72)';
    g.fillRect(12, 12, boxW, 14 + o.lines.length * 20);
    g.fillStyle = '#fff';
    o.lines.forEach((l, i) => g.fillText(l, 24, 32 + i * 20));
    if (o.ticker) {
      g.font = '13px system-ui, sans-serif';
      const tw = g.measureText(o.ticker).width + 20;
      g.fillStyle = 'rgba(0,0,0,0.5)';
      g.fillRect((w - tw) / 2, h - 64, tw, 22);
      g.fillStyle = '#e8e8e8';
      g.fillText(o.ticker, (w - tw) / 2 + 10, h - 48);
    }
    if (o.card) {
      const cw = Math.min(380, w * 0.36);
      g.font = '13px system-ui, sans-serif';
      const lines = wrap(g, o.card.story, cw - 28).slice(0, 14);
      const ch = 74 + lines.length * 18 + 22;
      const x = w - cw - 16;
      g.fillStyle = 'rgba(250,248,242,0.95)';
      g.fillRect(x, 16, cw, ch);
      g.fillStyle = '#1b1b1b';
      g.font = '700 16px system-ui, sans-serif';
      g.fillText(o.card.title, x + 14, 42);
      g.font = 'italic 12px system-ui, sans-serif';
      g.fillStyle = '#555';
      g.fillText(o.card.subtitle || '', x + 14, 60);
      g.font = '13px system-ui, sans-serif';
      g.fillStyle = '#1b1b1b';
      lines.forEach((l, i) => g.fillText(l, x + 14, 84 + i * 18));
      g.fillStyle = '#7a4b00';
      g.fillText(`${o.card.source}: ${o.card.sourceUrl}`, x + 14, 84 + lines.length * 18 + 8);
    }
    g.font = '12px system-ui, sans-serif';
    g.fillStyle = 'rgba(0,0,0,0.6)';
    g.fillRect(0, h - 22, w, 22);
    g.fillStyle = '#fff';
    g.fillText(o.attribution, 10, h - 7);
    g.fillStyle = '#ff3b30';
    g.beginPath();
    g.arc(w - 18, h - 40, 6, 0, Math.PI * 2);
    g.fill();
    st.frames += 1;
  }

  function start(name) {
    if (st.recording) return false;
    if (!window.MediaRecorder || !st.mime) throw new Error('MediaRecorder with WebM is not available in this browser');
    chunks = [];
    st.frames = 0;
    st.bytes = 0;
    st.name = name;
    draw();
    const stream = out.captureStream(FPS);
    rec = new MediaRecorder(stream, { mimeType: st.mime, videoBitsPerSecond: 8_000_000 });
    rec.ondataavailable = (e) => {
      if (e.data?.size) {
        chunks.push(e.data);
        st.bytes += e.data.size;
      }
    };
    rec.onstop = () => {
      const blob = new Blob(chunks, { type: 'video/webm' });
      st.lastBlob = blob;
      st.lastName = st.name;
      onSaved?.(blob, st.name);
    };
    rec.start(1000);
    timer = setInterval(draw, 1000 / FPS);
    st.recording = true;
    st.startedAt = performance.now();
    return true;
  }

  function stop() {
    if (!st.recording) return false;
    clearInterval(timer);
    st.recording = false;
    st.seconds = (performance.now() - st.startedAt) / 1000;
    rec.stop();
    return true;
  }

  return { start, stop, state: st, canvas: out };
}

/** Hand a recording to the browser as a download (lands in the user's Downloads). */
export function download(blob, name) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = name;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 60_000);
}
