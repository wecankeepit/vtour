// The route-choice map's GeoJSON (src/seed/routeMap.js), pure: the area's ring, the candidate dots and the route
// lines. Lines and the outline are read in either shape (lineOf): the bucket files' [[lon, lat]] (the seedlab
// page) or a request document's [{lat, lon}] / {items: [...]} (contract 1.1, the wizard's stop step).

import { lineOf, scoreShare } from './model.js';

export const EMPTY = { type: 'FeatureCollection', features: [] };

/** The search area as a closed polygon, or an empty collection with fewer than three points. */
export function areaGeo(outline) {
  const pts = lineOf(outline);
  return pts.length > 2 ? { type: 'Feature', geometry: { type: 'Polygon', coordinates: [[...pts, pts[0]]] }, properties: {} } : EMPTY;
}

/** Every candidate as a dot: id, its score's share within the case, Atlas Obscura; the best drawn last (on top). */
export function candidatesGeo(c) {
  return { type: 'FeatureCollection', features: (c.candidates || []).map((x) => ({ type: 'Feature', geometry: { type: 'Point', coordinates: [x.lon, x.lat] },
    properties: { id: x.id, share: scoreShare(x.score, c.minScore, c.maxScore), atlas: !!x.atlasObscura } }))
    .sort((a, b) => a.properties.share - b.properties.share) };
}

/** The route choices' lines (one the same as another is not drawn twice; fewer than two points, not at all). */
export function choicesGeo(choices) {
  return { type: 'FeatureCollection', features: (choices || []).filter((c) => !c.sameAs).map((c) => ({ c, line: lineOf(c.line) })).filter((x) => x.line.length > 1)
    .map(({ c, line }) => ({ type: 'Feature', geometry: { type: 'LineString', coordinates: line }, properties: { key: c.key, color: c.color } })) };
}
