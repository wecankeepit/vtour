// Dev only: slow the tour files down the way a slow storage host does, to reproduce socket starvation
// locally (the browser allows 6 connections to a host over HTTP/1.1, the dev server's included):
//   VTOUR_THROTTLE_KBPS=300   all responses together sent at about this many kB/s (one slow link)
//   VTOUR_STALL=0.05          this fraction of responses send their headers, then nothing more
// Backpressure is honoured: write() returns false and 'drain' follows once the chunk has gone out.
export function throttle({ kbps = 0, stall = 0 } = {}) {
  const rate = kbps * 1024; // bytes a second
  const stats = { responses: 0, stalled: 0, open: 0 };
  let linkFreeAt = Date.now(); // the shared link: when it has sent everything queued so far
  const mw = (req, res, next) => {
    if (!rate && !stall) return next();
    stats.responses += 1;
    stats.open += 1;
    res.on('close', () => { stats.open -= 1; });
    const stallThis = stall > 0 && Math.random() < stall;
    if (stallThis) stats.stalled += 1;
    const write = res.write.bind(res);
    const end = res.end.bind(res);
    let pending = 0;
    let ended = null;
    const later = (fn, bytes) => {
      if (stallThis) return; // never sent: the connection stays open until the browser gives up
      const ms = rate ? (bytes / rate) * 1000 : 0;
      linkFreeAt = Math.max(Date.now(), linkFreeAt) + ms;
      const at = linkFreeAt;
      pending += 1;
      setTimeout(() => {
        pending -= 1;
        if (res.destroyed) return;
        fn();
        if (pending === 0) {
          if (ended) end(...ended);
          else res.emit('drain');
        }
      }, Math.max(0, at - Date.now()));
    };
    res.write = (chunk, enc, cb) => {
      const n = chunk ? (typeof chunk === 'string' ? Buffer.byteLength(chunk) : chunk.length) : 0;
      later(() => write(chunk, enc, cb), n);
      return false;
    };
    res.end = (chunk, enc, cb) => {
      if (chunk && typeof chunk !== 'function') {
        res.write(chunk, enc);
        ended = [undefined, undefined, typeof cb === 'function' ? cb : undefined];
      } else ended = [typeof chunk === 'function' ? chunk : cb];
      if (pending === 0 && !stallThis) end(...ended);
      return res;
    };
    return next();
  };
  mw.stats = stats;
  return mw;
}
