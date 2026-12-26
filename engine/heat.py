"""Scenic heat map, ported from scenic-routing-mcp (docs/algorithm.md) to GraphHopper.

scenic-routing-mcp discounts Valhalla edge costs by a per-request raster. A
GraphHopper custom model cannot read a raster, so the grid is contoured into
nested GeoJSON polygons ("areas") and each level boosts edge priority. The
rest follows the reference:

- 50 m cells; kernel heat = max_i(sim_i^4 * (1 - d_i / cutoff)^2), cutoff 450 m;
  max aggregation so dense clusters of middling features do not accumulate.
- Route quality = mean heat sampled every 50 m, normalised to the 95th
  percentile of non-zero heat. Below `min_score` the router missed the hot
  zones, and peaks become forced via-points (Gini gate, hot-cell components,
  PCA bucket split, minimum separation, Held-Karp subset under a detour budget).
"""
from __future__ import annotations

import itertools
import math
from collections import deque
from dataclasses import dataclass

import numpy as np
import shapely
from shapely.geometry import box, mapping

from .geo import to_lonlat, to_metric

CELL_M = 50.0
CUTOFF_M = 450.0
LEVELS = ((0.12, 1.35), (0.30, 1.35), (0.55, 1.35))  # (heat threshold, priority multiplier)


def _project(geom):
    return shapely.transform(geom, lambda c: np.column_stack(to_metric(c[:, 0], c[:, 1])))


def _unproject(geom):
    return shapely.transform(geom, lambda c: np.column_stack(to_lonlat(c[:, 0], c[:, 1])))


@dataclass
class HeatGrid:
    x0: float
    y0: float
    nx: int
    ny: int
    heat: np.ndarray  # shape (ny, nx), row 0 at y0 (south)

    @classmethod
    def for_bbox(cls, bbox):
        w, s, e, n = bbox
        xs, ys = to_metric([w, e, w, e], [s, s, n, n])
        x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
        nx, ny = int(math.ceil((x1 - x0) / CELL_M)), int(math.ceil((y1 - y0) / CELL_M))
        return cls(x0, y0, nx, ny, np.zeros((ny, nx)))

    def centers(self, i0=0, i1=None, j0=0, j1=None):
        i1 = self.ny if i1 is None else i1
        j1 = self.nx if j1 is None else j1
        cx = self.x0 + (np.arange(j0, j1) + 0.5) * CELL_M
        cy = self.y0 + (np.arange(i0, i1) + 0.5) * CELL_M
        return np.meshgrid(cx, cy)

    def window(self, bounds, pad):
        minx, miny, maxx, maxy = bounds
        j0 = max(0, int((minx - pad - self.x0) // CELL_M))
        j1 = min(self.nx, int((maxx + pad - self.x0) // CELL_M) + 1)
        i0 = max(0, int((miny - pad - self.y0) // CELL_M))
        i1 = min(self.ny, int((maxy + pad - self.y0) // CELL_M) + 1)
        return i0, i1, j0, j1

    def add_feature(self, geom_m, sim: float):
        i0, i1, j0, j1 = self.window(geom_m.bounds, CUTOFF_M)
        if i0 >= i1 or j0 >= j1:
            return
        gx, gy = self.centers(i0, i1, j0, j1)
        d = shapely.distance(geom_m, shapely.points(gx, gy))
        k = sim ** 4 * np.clip(1.0 - d / CUTOFF_M, 0.0, 1.0) ** 2
        np.maximum(self.heat[i0:i1, j0:j1], k, out=self.heat[i0:i1, j0:j1])

    def add_density(self, lat_lon: list[tuple[float, float]], weight: float = 0.45, min_count: int = 3):
        """Trackpoint density layer: log counts per cell, 3x3 smoothed, scaled to `weight`."""
        if not lat_lon:
            return np.zeros_like(self.heat)
        lat, lon = np.array(lat_lon).T
        x, y = (np.asarray(v) for v in to_metric(lon, lat))
        j = ((x - self.x0) // CELL_M).astype(int)
        i = ((y - self.y0) // CELL_M).astype(int)
        ok = (i >= 0) & (i < self.ny) & (j >= 0) & (j < self.nx)
        counts = np.zeros_like(self.heat)
        np.add.at(counts, (i[ok], j[ok]), 1)
        counts[counts < min_count] = 0
        pad = np.pad(np.log1p(counts), 1)
        sm = sum(pad[a:a + self.ny, b:b + self.nx] for a in range(3) for b in range(3)) / 9.0
        top = np.percentile(sm[sm > 0], 98) if (sm > 0).any() else 1.0
        layer = weight * np.clip(sm / top, 0, 1)
        np.maximum(self.heat, layer, out=self.heat)
        return layer

    def sample(self, lon, lat):
        x, y = (np.asarray(v) for v in to_metric(lon, lat))
        j = np.clip(((x - self.x0) // CELL_M).astype(int), 0, self.nx - 1)
        i = np.clip(((y - self.y0) // CELL_M).astype(int), 0, self.ny - 1)
        return self.heat[i, j]

    def ceiling(self) -> float:
        nz = self.heat[self.heat > 0]
        return float(np.percentile(nz, 95)) if nz.size else 1.0

    def score_route(self, coords) -> float:
        """Mean normalised heat sampled every 50 m along a [lon, lat, ...] polyline."""
        from .geo import resample
        r = resample(coords, 50.0)
        return float(np.clip(self.sample(r["lon"], r["lat"]) / self.ceiling(), 0, 1).mean())

    def polygons(self, threshold: float, simplify_m: float = 20.0):
        """Contour heat >= threshold into one lon/lat (Multi)Polygon, or None."""
        mask = self.heat >= threshold
        boxes = []
        for i in range(self.ny):
            row = mask[i]
            if not row.any():
                continue
            edges = np.flatnonzero(np.diff(np.concatenate([[0], row.astype(int), [0]])))
            y0 = self.y0 + i * CELL_M
            for a, b in zip(edges[::2], edges[1::2]):
                boxes.append(box(self.x0 + a * CELL_M, y0, self.x0 + b * CELL_M, y0 + CELL_M))
        if not boxes:
            return None
        g = shapely.union_all(boxes).simplify(simplify_m).buffer(0)
        parts = [p for p in getattr(g, "geoms", [g]) if p.area >= 3 * CELL_M * CELL_M]
        if not parts:
            return None
        return _unproject(shapely.MultiPolygon(parts) if len(parts) > 1 else parts[0])

    def areas(self) -> list[dict]:
        out = []
        for k, (t, mult) in enumerate(LEVELS, start=1):
            g = self.polygons(t * self.ceiling())
            if g is not None:
                out.append({"id": f"heat_{k}", "multiply_by": mult, "threshold": round(t, 3),
                            "geometry": mapping(g)})
        return out

    # --- peaks fallback --------------------------------------------------

    def gini(self) -> float:
        v = np.sort(self.heat.ravel())
        n, tot = v.size, v.sum()
        if tot <= 0:
            return 0.0
        return float((2 * np.sum((np.arange(n) + 1) * v) - (n + 1) * tot) / (n * tot))

    def peaks(self, max_peaks=10, hot_frac=0.75, spacing_m=500.0, per_comp=4, min_sep_m=300.0,
              sigma_m=150.0, flat_gini=0.5) -> list[tuple[float, float, float]]:
        """Hot-spot peaks as (lat, lon, heat), strongest first."""
        if self.gini() < flat_gini:
            return []
        nz = np.sort(self.heat[self.heat > 0])
        if nz.size == 0:
            return []
        hot = self.heat >= nz[int(nz.size * hot_frac)]
        seen = np.zeros_like(hot)
        cands = []
        for i, j in zip(*np.nonzero(hot)):
            if seen[i, j]:
                continue
            comp, q = [], deque([(i, j)])
            seen[i, j] = True
            while q:
                a, b = q.popleft()
                comp.append((a, b))
                for da, db in itertools.product((-1, 0, 1), repeat=2):
                    c, d = a + da, b + db
                    if 0 <= c < self.ny and 0 <= d < self.nx and hot[c, d] and not seen[c, d]:
                        seen[c, d] = True
                        q.append((c, d))
            cands += self._split_component(comp, spacing_m, per_comp, sigma_m)
        cands.sort(key=lambda p: -p[2])
        kept = []
        for x, y, h in cands:
            if all(math.hypot(x - kx, y - ky) >= min_sep_m for kx, ky, _ in kept):
                kept.append((x, y, h))
            if len(kept) >= max_peaks:
                break
        out = []
        for x, y, h in kept:
            lon, lat = to_lonlat(x, y)
            out.append((float(lat), float(lon), float(h)))
        return out

    def _split_component(self, comp, spacing_m, per_comp, sigma_m):
        idx = np.array(comp)
        w = self.heat[idx[:, 0], idx[:, 1]]
        xs = self.x0 + (idx[:, 1] + 0.5) * CELL_M
        ys = self.y0 + (idx[:, 0] + 0.5) * CELL_M
        cx, cy = np.average(xs, weights=w), np.average(ys, weights=w)
        if len(comp) > 1:
            cov = np.cov(np.vstack([xs - cx, ys - cy]), aweights=w)
            axis = np.linalg.eigh(cov)[1][:, -1]
        else:
            axis = np.array([1.0, 0.0])
        proj = (xs - cx) * axis[0] + (ys - cy) * axis[1]
        extent = proj.max() - proj.min()
        k = int(min(per_comp, max(1, round(extent / spacing_m))))
        edges = np.linspace(proj.min(), proj.max() + 1e-6, k + 1)
        out = []
        for a, b in zip(edges, edges[1:]):
            sel = (proj >= a) & (proj < b)
            if not sel.any():
                continue
            bx, by = np.average(xs[sel], weights=w[sel]), np.average(ys[sel], weights=w[sel])
            d2 = (xs[sel] - bx) ** 2 + (ys[sel] - by) ** 2
            score = w[sel] * np.exp(-d2 / (2 * sigma_m ** 2))
            m = int(np.argmax(score))
            out.append((float(xs[sel][m]), float(ys[sel][m]), float(w[sel][m])))
        return out


def best_peak_subset(start, end, peaks, budget_m: float, detour_factor: float = 1.3):
    """Held-Karp over peaks: the feasible ordered subset with maximum total heat.

    Distances are straight-line metres times `detour_factor` (a street-grid
    estimate) rather than a router matrix; the caller re-routes and re-checks
    the real length. Returns peaks in visiting order.
    """
    pts = [start, end] + [(p[0], p[1]) for p in peaks]
    xy = [to_metric(lon, lat) for lat, lon in pts]
    n = len(peaks)
    if n == 0:
        return []
    dist = [[math.hypot(a[0] - b[0], a[1] - b[1]) * detour_factor for b in xy] for a in xy]
    INF = float("inf")
    dp = [[INF] * n for _ in range(1 << n)]
    prev = [[-1] * n for _ in range(1 << n)]
    for i in range(n):
        dp[1 << i][i] = dist[0][i + 2]
    for mask in range(1, 1 << n):
        for i in range(n):
            if dp[mask][i] == INF or not mask & (1 << i):
                continue
            for j in range(n):
                if mask & (1 << j):
                    continue
                nm = mask | (1 << j)
                c = dp[mask][i] + dist[i + 2][j + 2]
                if c < dp[nm][j]:
                    dp[nm][j], prev[nm][j] = c, i
    best, best_heat = None, -1.0
    for mask in range(1, 1 << n):
        for i in range(n):
            if dp[mask][i] + dist[i + 2][1] <= budget_m:
                h = sum(peaks[k][2] for k in range(n) if mask & (1 << k))
                if h > best_heat:
                    best, best_heat = (mask, i), h
    if best is None:
        return []
    order, (mask, i) = [], best
    while i != -1:
        order.append(i)
        mask, i = mask ^ (1 << i), prev[mask][i]
    return [peaks[k] for k in reversed(order)]
