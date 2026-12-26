// Which place a URL hash names (pure).

/**
 * The place the URL names: #library, #new[/<request id>], the seeding dry run's review (#seedlab[/<case>], or
 * ?seedlab=<case> with no other place in the hash), else the player.
 */
export function routeOf(hash, search = '') {
  const h = String(hash || '').replace(/^#/, '');
  if (h === 'seedlab' || h.startsWith('seedlab/')) return { screen: 'seedlab', id: h.slice(8) || null };
  if (h === '' && new URLSearchParams(String(search || '')).has('seedlab')) return { screen: 'seedlab', id: null };
  if (h === 'library') return { screen: 'library' };
  if (h === 'new' || h.startsWith('new/')) return { screen: 'newtour', id: h.slice(4) || null };
  return { screen: 'app' };
}
