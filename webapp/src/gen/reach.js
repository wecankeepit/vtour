// How the route reaches each stop (2026-11-19, engine/stopreach.py; worker3): the route goes to each
// stop, adding a foot spur (out and back) where the road ends short of the place. Pure: the honest lines
// the suggestion list and the review show.
//
// candidate (before the build): detourEstM, adds: "adds about 3.2 km"   (a large detour only)
// candidate (after it): reach {standLat, standLon, reachM, approach, spurM, addedM, adds?},
//                       where: "on the route" | "a 140 m walk from the road, included" |
//                              "the tour stops 60 m short: no path closer"
// request / review: routeBuilt {lengthM, directM, addedM, engine, orderNote,
//                               stops: [{id, where, standLat, standLon, reachM, approach, spurM, addedM, adds?}]}

const num = (x) => (x != null && x !== '' && Number.isFinite(+x) ? +x : null);
export const kmText = (m) => (m >= 1000 ? `${(m / 1000).toFixed(m >= 100000 ? 0 : 1)} km` : `${Math.round(m)} m`);
const text = (x, max = 160) => (typeof x === 'string' && x.trim() ? x.trim().slice(0, max) : '');

/**
 * A candidate's reach for the list: {where, adds, warn}. where: the PC's honest line (else the distance
 * off the route, as before); adds: "adds about 3.2 km" when the PC says so; warn: a stop the tour stops
 * short of, or one that adds a lot.
 */
export function candidateReach(c) {
  const where = text(c?.where) || (num(c?.offRouteM) != null ? `${Math.round(+c.offRouteM)} m off the route` : '');
  const adds = text(c?.adds) || text(c?.reach?.adds);
  const short = c?.reach?.approach === 'short' || /stops .* short/.test(where);
  return { where, adds, warn: short || !!adds };
}

/**
 * The review's lines for the route as built: {summary, order, stops: [{id, title, where, adds, warn}]};
 * null without routeBuilt (an older runner). summary: "The route: 24.6 km, 3.4 km more than the direct
 * way (21.2 km)" (or "... the direct way" when the stops add nothing).
 */
export function routeBuiltLines(rb, candidates = []) {
  if (!rb || typeof rb !== 'object' || num(rb.lengthM) == null) return null;
  const len = +rb.lengthM;
  const direct = num(rb.directM);
  const added = num(rb.addedM) ?? (direct != null ? Math.max(0, len - direct) : null);
  let summary = `The route: ${kmText(len)}`;
  if (direct != null && added != null) summary += added >= 50 ? `, ${kmText(added)} more than the direct way (${kmText(direct)}) to reach the stops` : ', about the direct way';
  const byId = new Map((candidates || []).map((c) => [String(c.id), c]));
  const stops = (Array.isArray(rb.stops) ? rb.stops : []).map((s) => {
    const c = byId.get(String(s.id));
    const where = text(s.where);
    const adds = text(s.adds);
    return { id: String(s.id ?? ''), title: c?.title || '', titleOriginal: c?.titleOriginal || null, where, adds,
      warn: s.approach === 'short' || !!adds };
  });
  return { summary, order: text(rb.orderNote, 300), stops };
}
