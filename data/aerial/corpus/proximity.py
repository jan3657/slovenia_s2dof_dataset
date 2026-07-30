"""Incremental radius queries over lon/lat points (design S5).

Two rules in this package are proximity rules: the 2 km minimum separation
between selected crop centres (design §7.2) and the 10 km buffer between
splits (parent §10). Both need insertion, removal and "is anything within R"
interleaved, so a static KD-tree does not fit.

Bucketing is only ever a SUPERSET filter. The scan is sized from geometry
that is provably sufficient, and every returned distance is an exact
haversine, so a bucketing bug can cost performance but can never change a
decision. `test_corpus_proximity.py` pins that with a brute-force comparison.

Why the scan is sufficient
--------------------------
Latitude: a point within `radius_m` differs in latitude by at most
`radius_m / _M_PER_DEG` degrees, which is exactly one band, so bands
`b-1, b, b+1` are enough.

Longitude: for a query at latitude `phi` and angular radius `delta`, every
point of the disc lies within

    dlambda = asin(sin(delta) / cos(phi))

degrees of longitude of the query (and the whole circle of latitude is inside
the disc when `cos(phi) <= sin(delta)`). That is the exact envelope of a
spherical cap, so the number of longitude cells to scan is computed from it -
`ceil(dlambda / cell_width)` - rather than assumed to be one. Bucket width is
then free to be a pure performance parameter.
"""
from __future__ import annotations

import math
from typing import Callable, Iterator

# WorldCover, and hence every proportion computed against it, is on a sphere
# of this radius. Using the same constant everywhere keeps the 2 km and 10 km
# thresholds consistent with the land-cover areas.
EARTH_RADIUS_M = 6_371_007.181
_M_PER_DEG = math.pi * EARTH_RADIUS_M / 180.0
_MIN_COS = 1e-6


def haversine_m(lon_a: float, lat_a: float, lon_b: float, lat_b: float) -> float:
    phi_a, phi_b = math.radians(lat_a), math.radians(lat_b)
    dphi = phi_b - phi_a
    dlam = math.radians(lon_b - lon_a)
    h = (math.sin(dphi / 2.0) ** 2
         + math.cos(phi_a) * math.cos(phi_b) * math.sin(dlam / 2.0) ** 2)
    return 2.0 * EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(h)))


class SpatialIndex:
    """Points bucketed into latitude bands of `radius_m`, each band divided
    into a whole number of equal longitude cells at least `radius_m` wide on
    the ground at the band's poleward edge.

    Equal cells matter: a grid whose last cell is a narrow remainder would
    make the wrap across the antimeridian unsound. Near the poles a band
    collapses to one cell, which is the only correct answer there - two points
    half a world apart in longitude can be metres apart on the ground.
    """

    def __init__(self, radius_m: float) -> None:
        if radius_m <= 0:
            raise ValueError("radius_m must be positive")
        self.radius_m = float(radius_m)
        self._dlat = self.radius_m / _M_PER_DEG
        self._delta = self.radius_m / EARTH_RADIUS_M  # angular radius, radians
        self._buckets: dict[tuple[int, int], list[str]] = {}
        self._points: dict[str, tuple[float, float]] = {}
        self._where: dict[str, tuple[int, int]] = {}
        self._ncells: dict[int, int] = {}

    # -- bucket geometry -------------------------------------------------
    def _band(self, lat: float) -> int:
        return math.floor(lat / self._dlat)

    def _cells_in_band(self, band: int) -> int:
        """How many equal longitude cells this band is cut into. Chosen so
        each cell is at least `radius_m` wide at the band's poleward edge,
        which keeps a typical scan to three cells."""
        cached = self._ncells.get(band)
        if cached is not None:
            return cached
        lo, hi = band * self._dlat, (band + 1) * self._dlat
        worst = min(max(abs(lo), abs(hi)), 90.0)
        cos = max(math.cos(math.radians(worst)), _MIN_COS)
        width = self._dlat / cos
        n = 1 if width >= 360.0 else max(1, int(math.floor(360.0 / width)))
        self._ncells[band] = n
        return n

    def _cell(self, band: int, lon: float) -> int:
        n = self._cells_in_band(band)
        if n == 1:
            return 0
        idx = int(math.floor(((lon + 180.0) % 360.0) * n / 360.0))
        return min(max(idx, 0), n - 1)

    def _lon_halfwidth_deg(self, lat: float) -> float:
        """Exact longitude half-extent of the spherical cap of angular radius
        `self._delta` centred at latitude `lat`."""
        if self._delta >= math.pi / 2.0:
            return 180.0
        cos_phi = math.cos(math.radians(lat))
        sin_delta = math.sin(self._delta)
        if cos_phi <= sin_delta:
            return 180.0
        return math.degrees(math.asin(sin_delta / cos_phi))

    def _cells_to_scan(self, lon: float, lat: float) -> Iterator[tuple[int, int]]:
        band0 = self._band(lat)
        half = self._lon_halfwidth_deg(lat)
        for band in (band0 - 1, band0, band0 + 1):
            n = self._cells_in_band(band)
            if n == 1:
                yield (band, 0)
                continue
            width = 360.0 / n
            reach = int(math.ceil(half / width))
            if 2 * reach + 1 >= n:
                for cell in range(n):
                    yield (band, cell)
                continue
            base = self._cell(band, lon)
            for offset in range(-reach, reach + 1):
                yield (band, (base + offset) % n)

    # -- mutation --------------------------------------------------------
    def add(self, key: str, lon: float, lat: float) -> None:
        if key in self._points:
            raise ValueError(f"{key!r} is already indexed")
        band = self._band(lat)
        bucket = (band, self._cell(band, lon))
        self._buckets.setdefault(bucket, []).append(key)
        self._points[key] = (lon, lat)
        self._where[key] = bucket

    def remove(self, key: str) -> None:
        bucket = self._where.pop(key, None)
        if bucket is None:
            raise KeyError(key)
        self._buckets[bucket].remove(key)
        if not self._buckets[bucket]:
            del self._buckets[bucket]
        del self._points[key]

    def __len__(self) -> int:
        return len(self._points)

    def __contains__(self, key: str) -> bool:
        return key in self._points

    # -- query -----------------------------------------------------------
    def neighbours(self, lon: float, lat: float, *, exclude: str | None = None,
                   accept: Callable[[str], bool] | None = None
                   ) -> list[tuple[str, float]]:
        """Every indexed key within `radius_m`, nearest first, ties broken by
        key so the order is total and deterministic."""
        seen: set[str] = set()
        hits: list[tuple[str, float]] = []
        for bucket in self._cells_to_scan(lon, lat):
            for key in self._buckets.get(bucket, ()):
                if key in seen or key == exclude:
                    continue
                seen.add(key)
                if accept is not None and not accept(key):
                    continue
                plon, plat = self._points[key]
                d = haversine_m(lon, lat, plon, plat)
                if d <= self.radius_m:
                    hits.append((key, d))
        hits.sort(key=lambda kv: (kv[1], kv[0]))
        return hits

    def any_within(self, lon: float, lat: float, *, exclude: str | None = None,
                   accept: Callable[[str], bool] | None = None) -> str | None:
        hits = self.neighbours(lon, lat, exclude=exclude, accept=accept)
        return hits[0][0] if hits else None
