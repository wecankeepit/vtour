// The embedded player's time, without any script from YouTube: the IFrame API's own postMessage protocol
// (the embed is opened with enablejsapi=1 and our origin). We say "listening"; the player then posts
// infoDelivery messages carrying currentTime, playerState and playbackRate, and we keep the last one,
// extrapolating between them (tour/captions.js playerTime). Only messages from the embed's own window and
// origin are read; they are data (numbers), never run.

import { playerTime } from '../tour/captions.js';

export function parseInfo(data) {
  let d = data;
  if (typeof d === 'string') {
    try { d = JSON.parse(d); } catch { return null; }
  }
  if (!d || typeof d !== 'object' || (d.event !== 'infoDelivery' && d.event !== 'initialDelivery') || !d.info || typeof d.info !== 'object') return null;
  const i = d.info;
  return {
    t: Number.isFinite(i.currentTime) ? i.currentTime : null,
    state: Number.isFinite(i.playerState) ? i.playerState : null, // 1 playing, 2 paused, 3 buffering, 0 ended
    rate: Number.isFinite(i.playbackRate) ? i.playbackRate : null,
  };
}

/** Watch an embed's time: {time(): seconds or null, stop()}. origin: the embed's origin. */
export function createYtBridge(iframe, { origin, now = () => performance.now(), win = window } = {}) {
  let last = null;
  let state = null;
  let rate = 1;
  const onMsg = (e) => {
    if (e.source !== iframe.contentWindow || e.origin !== origin) return;
    const info = parseInfo(e.data);
    if (!info) return;
    if (info.state != null) state = info.state;
    if (info.rate != null) rate = info.rate;
    if (info.t != null) last = { t: info.t, at: now(), playing: state === 1, rate };
    else if (last) last = { ...playerTimeNow(), at: now(), playing: state === 1, rate };
  };
  const playerTimeNow = () => ({ t: playerTime(last, now()) });
  const listen = () => {
    try { iframe.contentWindow?.postMessage(JSON.stringify({ event: 'listening', id: 'vtour', channel: 'widget' }), origin); } catch { /* gone */ }
  };
  win.addEventListener('message', onMsg);
  iframe.addEventListener('load', listen);
  // Say it again for a while: the player may not be listening yet when the frame's load fires.
  let tries = 0;
  const again = setInterval(() => {
    tries += 1;
    if (last || tries > 20) clearInterval(again);
    else listen();
  }, 500);
  return {
    time: () => playerTime(last, now()),
    get state() { return state; },
    stop() {
      clearInterval(again);
      win.removeEventListener('message', onMsg);
    },
  };
}
