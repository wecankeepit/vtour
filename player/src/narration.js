// Stop narration with the Web Speech API (local, no key). Speaks a generated
// two-sentence summary when the Rail has one, otherwise the source caption and
// story. M mutes, N skips (and leaves the stop).

const WORDS_PER_SECOND = 2.6; // spoken pace used to time a dwell when speech is muted or absent

export function narrationText(stop) {
  if (stop.spoken?.text) return stop.spoken.text;
  const caption = (stop.caption || '').trim();
  const story = (stop.story || '').trim();
  // Captions often open the story; do not read the same words twice.
  const parts = [stop.title, caption && !story.startsWith(caption.replace(/…$/, '')) ? caption : '', story];
  return parts.filter(Boolean).join('. ').replace(/\.\.+/g, '.');
}

export function estimateSeconds(text) {
  return Math.max(4, text.split(/\s+/).length / WORDS_PER_SECOND + 1.5);
}

export function createNarrator() {
  const synth = typeof window !== 'undefined' ? window.speechSynthesis : null;
  const st = { muted: false, speaking: false, stopId: null, startedAt: 0, expectedS: 0, done: false, events: [] };

  function voice() {
    const voices = synth?.getVoices?.() || [];
    return voices.find((v) => /en-US/i.test(v.lang) && /natural|aria|jenny|guy/i.test(v.name))
      || voices.find((v) => /^en/i.test(v.lang)) || null;
  }

  /** Begin narrating a stop (once per stop). */
  function start(stop, now) {
    if (st.stopId === stop.id) return;
    stop.narration = narrationText(stop);
    st.stopId = stop.id;
    st.startedAt = now;
    st.expectedS = estimateSeconds(stop.narration);
    st.done = false;
    st.events.push({ type: 'start', stop: stop.title, chars: stop.narration.length, muted: st.muted, source: stop.spoken ? 'generated' : 'source' });
    if (st.muted || !synth) {
      st.speaking = false;
      return;
    }
    synth.cancel();
    const u = new SpeechSynthesisUtterance(stop.narration);
    const v = voice();
    if (v) u.voice = v;
    u.rate = 1;
    u.onstart = () => (st.speaking = true);
    u.onend = () => {
      st.speaking = false;
      st.done = true;
      st.events.push({ type: 'end', stop: stop.title });
    };
    u.onerror = (e) => {
      st.speaking = false;
      // cancel() (N, M, leaving the stop) reports "interrupted" or "canceled": a skip, not a fault.
      const skipped = e.error === 'interrupted' || e.error === 'canceled';
      st.events.push({ type: skipped ? 'skipped' : 'error', stop: stop.title, error: e.error });
    };
    synth.speak(u);
  }

  /** True once the narration for the current stop has finished (or would have, at spoken pace). */
  function finished(now) {
    if (st.done) return true;
    // Without audible speech (muted, no voices, headless) time the dwell by length.
    return !st.speaking && now - st.startedAt >= st.expectedS * 1000;
  }

  function stop() {
    synth?.cancel();
    st.speaking = false;
    st.stopId = null;
  }

  function toggleMute() {
    st.muted = !st.muted;
    if (st.muted) synth?.cancel();
    st.events.push({ type: st.muted ? 'mute' : 'unmute' });
    return st.muted;
  }

  return { start, finished, stop, toggleMute, state: st, available: !!synth };
}
