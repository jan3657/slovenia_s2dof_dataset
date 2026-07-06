"""
data/slovenia/select_aois.py  —  STEP 1 of the national corpus build (spec §9)
==============================================================================
Select urban-focused (+ multi-class tail) AOI cells on the canonical EPSG:3794 grid, scored by
ESA WorldCover 2021 (10 m, public AWS COG — no auth). Writes an AOI manifest CSV consumed by
build_corpus.py. Cheap (windowed COG reads only) — run the FULL national selection here; the
expensive DOF/S2 downloads happen in build_corpus.py.

URBAN: a grid of candidate cells around every town/city seed, scored by built-up (class 50)
fraction; keep the densest cells per city. TAIL: a coarse national grid, stratified by dominant
non-urban class (tree/crop/water/bare-karst) so the corpus supports later semantic-conditioned
generation, not urban-only. Granule assignment is deferred to build time (full-margin coverage
check) per the 33TVL/33TVM seam lesson.

    source scripts/_env.sh
    python data/slovenia/select_aois.py
"""
from __future__ import annotations

import csv
import logging
from pathlib import Path

import numpy as np
import rasterio
from rasterio.windows import from_bounds
from pyproj import Transformer

log = logging.getLogger(__name__)
WC = "https://esa-worldcover.s3.eu-central-1.amazonaws.com/v200/2021/map/ESA_WorldCover_10m_2021_v200_{tile}_Map.tif"
CELL_M = 1280.0                 # canonical core footprint (== v0)
TO4326 = Transformer.from_crs("EPSG:3794", "EPSG:4326", always_xy=True)
TO3794 = Transformer.from_crs("EPSG:4326", "EPSG:3794", always_xy=True)
WC_CLASS = {10: "tree", 20: "shrub", 30: "grass", 40: "crop", 50: "built",
            60: "bare", 70: "snow", 80: "water", 90: "wetland", 95: "mangrove", 100: "moss"}

# town/city seeds (lon, lat) — all major + several mid towns, national coverage
_BOUNDARY = None


def load_boundary(path):
    """Load the Slovenia national boundary polygon (EPSG:4326) for cell clipping."""
    global _BOUNDARY
    if _BOUNDARY is None and path and Path(path).exists():
        import geopandas as gpd
        _BOUNDARY = gpd.read_file(path).to_crs("EPSG:4326").union_all()
    return _BOUNDARY


def cell_inside(center_e, center_n):
    """True iff the FULL core cell is within Slovenia (all 4 corners inside the boundary) — keeps
    out-of-country tail cells (blank DOF) from ever being generated."""
    if _BOUNDARY is None:
        return True
    from shapely.geometry import Point
    h = CELL_M / 2
    for de in (-h, h):
        for dn in (-h, h):
            lon, lat = TO4326.transform(center_e + de, center_n + dn)
            if not _BOUNDARY.contains(Point(lon, lat)):
                return False
    return True


CITIES = {
    "ljubljana": (14.5058, 46.0569), "maribor": (15.6459, 46.5547), "celje": (15.2604, 46.2309),
    "kranj": (14.3556, 46.2389), "koper": (13.7302, 45.5481), "novomesto": (15.1710, 45.8010),
    "velenje": (15.1106, 46.3592), "ptuj": (15.8700, 46.4199), "novagorica": (13.6493, 45.9558),
    "murskasobota": (16.1664, 46.6625), "domzale": (14.5950, 46.1380), "kamnik": (14.6120, 46.2256),
    "jesenice": (14.0526, 46.4308), "trbovlje": (15.0453, 46.1501), "skofjaloka": (14.3064, 46.1656),
    "postojna": (14.2136, 45.7749), "slovenjgradec": (15.0808, 46.5103), "brezice": (15.5947, 45.9040),
    "kocevje": (14.8625, 45.6428), "izola": (13.6589, 45.5469),
}
# water bodies (lon, lat) — Slovenia's open water is small/sub-cell, so the national grid misses it;
# seed the few notable lakes/reservoirs so the water tail class is represented
WATER_SEEDS = {
    "bled": (14.0908, 46.3625), "bohinj": (13.8819, 46.2806), "ptujsko": (15.8550, 46.4200),
    "cerknica": (14.3700, 45.7500), "velenjsko": (15.1000, 46.3650),
}
_WC_CACHE = {}


def _wc_tile_for(lon):
    return "N45E012" if lon < 15.0 else "N45E015"


def class_fractions(center_e, center_n):
    """WorldCover class fractions over the CELL_M cell centered at (E,N) EPSG:3794."""
    lon, lat = TO4326.transform(center_e, center_n)
    # cell half-size in degrees (approx; scoring only)
    dlat = (CELL_M / 2) / 111320.0
    dlon = (CELL_M / 2) / (111320.0 * np.cos(np.radians(lat)))
    tile = _wc_tile_for(lon)
    if tile not in _WC_CACHE:
        _WC_CACHE[tile] = rasterio.open(WC.format(tile=tile))
    ds = _WC_CACHE[tile]
    try:
        w = from_bounds(lon - dlon, lat - dlat, lon + dlon, lat + dlat, ds.transform)
        a = ds.read(1, window=w)
    except Exception:
        return None
    if a.size == 0:
        return None
    vals, cnts = np.unique(a, return_counts=True)
    tot = cnts.sum()
    return {WC_CLASS.get(int(v), str(int(v))): c / tot for v, c in zip(vals, cnts)}


def main(args):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    bnd = load_boundary(args.boundary)
    log.info("boundary clip: %s", "ON (%s)" % args.boundary if bnd is not None else "OFF (no polygon)")
    rows = []

    # ── URBAN: grid around each city, keep densest built-up cells ────────────
    for city, (lon, lat) in CITIES.items():
        ce0, cn0 = TO3794.transform(lon, lat)
        cands = []
        for i in range(-args.city_radius, args.city_radius + 1):
            for j in range(-args.city_radius, args.city_radius + 1):
                ce, cn = ce0 + i * CELL_M, cn0 + j * CELL_M
                if not cell_inside(ce, cn):
                    continue
                f = class_fractions(ce, cn)
                if f is None:
                    continue
                built = f.get("built", 0.0)
                if built >= args.urban_min_built:
                    cands.append((built, ce, cn, f))
        cands.sort(reverse=True, key=lambda x: x[0])
        for k, (built, ce, cn, f) in enumerate(cands[:args.per_city]):
            rows.append({"name": f"{city}_{k:02d}", "group": "urban", "label": city,
                         "center_e": round(ce, 1), "center_n": round(cn, 1),
                         "built": round(built, 3), "tree": round(f.get("tree", 0), 3),
                         "crop": round(f.get("crop", 0), 3), "water": round(f.get("water", 0), 3),
                         "bare": round(f.get("bare", 0), 3) + round(f.get("grass", 0), 3),
                         "dom_class": max(f, key=f.get)})
        log.info("urban %-14s seeds=%d kept=%d", city, len(cands), min(len(cands), args.per_city))

    # ── TAIL: coarse national grid, stratified by dominant non-urban class ───
    # Slovenia EPSG:3794 extent (from WorldCover bbox corners)
    xs, ys = [], []
    for lon in (13.35, 16.65):
        for lat in (45.42, 46.90):
            e, n = TO3794.transform(lon, lat); xs.append(e); ys.append(n)
    e0, e1, n0, n1 = min(xs), max(xs), min(ys), max(ys)
    tail_by_class = {c: [] for c in ("tree", "crop", "water", "bare")}
    e = e0
    while e <= e1:
        n = n0
        while n <= n1:
            if not cell_inside(e, n):
                n += args.tail_step_m; continue
            f = class_fractions(e, n)
            if f and f.get("built", 0) < 0.10:
                dom = max(f, key=f.get); frac = f[dom]
                key = {"tree": "tree", "crop": "crop",
                       "bare": "bare", "grass": "bare", "shrub": "bare"}.get(dom)
                if key and frac >= args.tail_min_dom:
                    tail_by_class[key].append((frac, e, n, f, dom))
                # water is rare/sub-cell in Slovenia (reservoirs, Bled/Bohinj, river valleys) →
                # accept by FRACTION (mixed water+land keeps DOF valid), not dominance
                wf = f.get("water", 0.0)
                if args.tail_min_water <= wf < 0.95:
                    tail_by_class["water"].append((wf, e, n, f, "water"))
            n += args.tail_step_m
        e += args.tail_step_m
    # water seeds: grid around each lake/reservoir, keep cells with enough water (inside boundary)
    for wname, (lon, lat) in WATER_SEEDS.items():
        ce0, cn0 = TO3794.transform(lon, lat)
        for i in (-1, 0, 1):
            for j in (-1, 0, 1):
                ce, cn = ce0 + i * CELL_M, cn0 + j * CELL_M
                if not cell_inside(ce, cn):
                    continue
                f = class_fractions(ce, cn)
                if f and args.tail_min_water <= f.get("water", 0) < 0.95 and f.get("built", 0) < 0.2:
                    tail_by_class["water"].append((f["water"], ce, cn, f, "water"))

    for cls, lst in tail_by_class.items():
        lst.sort(reverse=True, key=lambda x: x[0])
        # spread: take an evenly-strided sample so tail cells aren't all clustered
        take = lst[:: max(1, len(lst) // max(1, args.per_tail_class))][:args.per_tail_class]
        for k, (frac, ce, cn, f, dom) in enumerate(take):
            rows.append({"name": f"tail_{cls}_{k:02d}", "group": "tail", "label": cls,
                         "center_e": round(ce, 1), "center_n": round(cn, 1),
                         "built": round(f.get("built", 0), 3), "tree": round(f.get("tree", 0), 3),
                         "crop": round(f.get("crop", 0), 3), "water": round(f.get("water", 0), 3),
                         "bare": round(f.get("bare", 0) + f.get("grass", 0), 3), "dom_class": dom})
        log.info("tail  %-6s candidates=%d kept=%d", cls, len(lst), len(take))

    out = Path(args.out); out.parent.mkdir(parents=True, exist_ok=True)
    cols = ["name", "group", "label", "center_e", "center_n", "built", "tree", "crop", "water",
            "bare", "dom_class"]
    with open(out, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols); w.writeheader(); w.writerows(rows)
    nurb = sum(r["group"] == "urban" for r in rows); ntail = len(rows) - nurb
    log.info("WROTE %s  total=%d  urban=%d  tail=%d", out, len(rows), nurb, ntail)


if __name__ == "__main__":
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument("--out", default="data/sat_data/slovenia_corpus/aoi_manifest.csv")
    p.add_argument("--boundary", default="data/sat_data/slovenia_corpus/svn_boundary.geojson",
                   help="national boundary GeoJSON; cells must be fully inside (out-of-country clip)")
    p.add_argument("--city-radius", type=int, default=2, help="±cells grid per city (2→5x5)")
    p.add_argument("--per-city", type=int, default=8, help="max urban cells kept per city")
    p.add_argument("--urban-min-built", type=float, default=0.30, help="min built-up fraction (urban)")
    p.add_argument("--tail-step-m", type=float, default=12000.0, help="national tail grid spacing")
    p.add_argument("--tail-min-dom", type=float, default=0.60, help="min dominant-class fraction (tail)")
    p.add_argument("--tail-min-water", type=float, default=0.25, help="min water fraction to keep a water cell")
    p.add_argument("--per-tail-class", type=int, default=18, help="tail cells per class")
    main(p.parse_args())
