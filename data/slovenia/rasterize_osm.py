"""
data/slovenia/rasterize_osm.py
==============================
OSM structural-prior raster layer for the corpus (schema v4 `osm_raster`). Built from a LOCAL Geofabrik
Slovenia extract (NOT Overpass — Overpass is debug/viewer-only per the build spec). This is a COARSE
structural prior (roads/buildings/water/rail/landuse) kept SEPARATE from the S-core/GURS structure
labels — do not conflate `osm_raster` with the S oracle target.

Two steps (idempotent):
  1) cache: read the needed layers from the PBF, reproject to EPSG:3794, write data/osm/slovenia_osm_3794.gpkg
  2) rasterize: per cell, clip + rasterize each channel onto the bbox_core grid (default 2.5 m / 512²,
     matching hr_2.5) → osm_raster [K,512,512] uint8, written ADDITIVELY into pairs/<cell>.npz.

    source scripts/_env.sh
    python -m data.slovenia.rasterize_osm                      # build cache (if needed) + all cells
    python -m data.slovenia.rasterize_osm --cells ljubljana_00 # smoke
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

import numpy as np
import geopandas as gpd
from rasterio.features import rasterize
from rasterio.transform import from_bounds as affine_from_bounds

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from data.slovenia.build_pair import MASTER_CRS  # noqa: E402
from data.slovenia.npz_io import pair_paths, save_npz  # noqa: E402

log = logging.getLogger("rasterize_osm")

# channel order of osm_raster (documented in meta.osm_layers)
CHANNELS = ["road_centerline", "road_corridor", "building", "water", "rail", "landuse"]

# layer extraction: name → (source PBF layer, OGR where-filter, columns kept)
LAYER_SPEC = {
    "roads":      ("lines", "highway IS NOT NULL", ["highway"]),
    "rail":       ("lines", "railway IS NOT NULL", ["railway"]),
    "waterways":  ("lines", "waterway IS NOT NULL", ["waterway"]),
    "buildings":  ("multipolygons", "building IS NOT NULL", ["building"]),
    "water":      ("multipolygons", "natural = 'water'", ["natural"]),
    "landuse":    ("multipolygons", "landuse IS NOT NULL", ["landuse"]),
}

# road-corridor half-width (m) by highway class → buffer before rasterize
ROAD_HALFWIDTH = {"motorway": 12, "trunk": 10, "primary": 8, "secondary": 6, "tertiary": 5,
                  "unclassified": 4, "residential": 4, "living_street": 4, "service": 3,
                  "motorway_link": 8, "trunk_link": 7, "primary_link": 6, "secondary_link": 5,
                  "tertiary_link": 4}
ROAD_HALFWIDTH_DEFAULT = 3.0
WATERWAY_HALFWIDTH = 2.5


def build_cache(pbf: Path, gpkg: Path):
    """Read needed layers from the PBF, reproject to EPSG:3794, write one GPKG (idempotent)."""
    if gpkg.exists():
        log.info("OSM cache exists: %s", gpkg)
        return
    log.info("building OSM cache from %s → %s", pbf, gpkg)
    for i, (name, (src, where, cols)) in enumerate(LAYER_SPEC.items()):
        g = gpd.read_file(pbf, layer=src, where=where, columns=cols, engine="pyogrio")
        g = g[g.geometry.notna() & ~g.geometry.is_empty]
        g = g.to_crs(MASTER_CRS)
        g.to_file(gpkg, layer=name, driver="GPKG")
        log.info("  cached %s: %d features", name, len(g))


def load_layers(gpkg: Path):
    return {name: gpd.read_file(gpkg, layer=name, engine="pyogrio") for name in LAYER_SPEC}


def _clip(gdf, bbox):
    minx, miny, maxx, maxy = bbox
    return gdf.cx[minx:maxx, miny:maxy]


def _rasterize(geoms, transform, px, all_touched=True):
    geoms = [g for g in geoms if g is not None and not g.is_empty]
    if not geoms:
        return np.zeros((px, px), np.uint8)
    return rasterize([(g, 255) for g in geoms], out_shape=(px, px), transform=transform,
                     fill=0, all_touched=all_touched, dtype="uint8")


def rasterize_cell(meta, layers, osm_gsd):
    """Return osm_raster [K,px,px] uint8 over bbox_core at osm_gsd."""
    bc = meta["bbox_core"]
    px = round(meta["size_m"] / osm_gsd)
    tr = affine_from_bounds(*bc, px, px)
    roads = _clip(layers["roads"], bc)
    chans = {}
    chans["road_centerline"] = _rasterize(roads.geometry, tr, px, all_touched=True)
    # corridor: buffer each road line by its class half-width, then rasterize
    if len(roads):
        hw = roads["highway"].map(ROAD_HALFWIDTH).fillna(ROAD_HALFWIDTH_DEFAULT)
        corr = roads.geometry.buffer(hw.values, resolution=2)
        chans["road_corridor"] = _rasterize(corr, tr, px, all_touched=True)
    else:
        chans["road_corridor"] = np.zeros((px, px), np.uint8)
    chans["building"] = _rasterize(_clip(layers["buildings"], bc).geometry, tr, px, all_touched=True)
    # water = water-area polygons ∪ buffered waterway lines
    wa = list(_clip(layers["water"], bc).geometry)
    ww = _clip(layers["waterways"], bc)
    if len(ww):
        wa += list(ww.geometry.buffer(WATERWAY_HALFWIDTH, resolution=2))
    chans["water"] = _rasterize(wa, tr, px, all_touched=True)
    chans["rail"] = _rasterize(_clip(layers["rail"], bc).geometry, tr, px, all_touched=True)
    chans["landuse"] = _rasterize(_clip(layers["landuse"], bc).geometry, tr, px, all_touched=False)
    arr = np.stack([chans[c] for c in CHANNELS])      # [K,px,px]
    return arr, list(tr)[:6] + [0.0, 0.0, 1.0]


def enrich_cell(path: Path, layers, osm_gsd):
    z = dict(np.load(path, allow_pickle=True))
    meta = json.loads(str(z["meta"]))
    arr, transform = rasterize_cell(meta, layers, osm_gsd)
    meta.update({"osm_layers": CHANNELS, "osm_gsd": osm_gsd, "osm_transform": transform,
                 "osm_source": "geofabrik_slovenia_latest", "osm_note": "coarse structural prior; NOT the S-core/GURS label"})
    z["osm_raster"] = arr
    z["meta"] = json.dumps(meta)
    save_npz(path, **z)
    # MERGE into the existing sidecar — never clobber fields written by other stages (overnight QC etc.)
    sc = path.with_suffix(".json")
    base = json.loads(sc.read_text()) if sc.exists() else {}
    base.update(meta)
    sc.write_text(json.dumps(base, indent=2))
    cov = {c: round(float((arr[i] > 0).mean()), 3) for i, c in enumerate(CHANNELS)}
    return arr.shape, cov


def main(args):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    pbf = Path(args.pbf); gpkg = Path(args.gpkg)
    build_cache(pbf, gpkg)
    log.info("loading cached OSM layers ...")
    layers = load_layers(gpkg)
    for k, v in layers.items():
        log.info("  %s: %d features", k, len(v))
    pairs = Path(args.pairs)
    # via npz_io.pair_paths: the bare glob this replaced skipped `__S_core_v0` but still matched the
    # v5.1 <cell>.sv2.npz / <cell>.synth.npz sidecars, which carry no bbox_core meta → spurious FAILs.
    names = [p.name[:-4] for p in pair_paths(pairs, args.cells)]

    def _process(nm):
        path = pairs / f"{nm}.npz"
        if not path.exists():
            return nm, "absent", None
        if not args.force and "osm_raster" in np.load(path, allow_pickle=True).files:
            return nm, "skip", None
        try:
            _shape, cov = enrich_cell(path, layers, args.osm_gsd)   # layers shared read-only
            return nm, "done", cov
        except Exception as e:
            return nm, f"FAIL {repr(e)[:140]}", None

    done = skipped = failed = absent = 0
    log.info("rasterizing %d cell(s) with workers=%d (uncompressed atomic writes)", len(names), args.workers)
    from concurrent.futures import ThreadPoolExecutor, as_completed
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = [ex.submit(_process, nm) for nm in names]
        for n, fut in enumerate(as_completed(futs)):
            nm, status, cov = fut.result()
            if status == "done":
                done += 1
                if done <= 3 or done % 50 == 0:
                    log.info("  [%d/%d] %s coverage=%s", n + 1, len(names), nm, cov)
            elif status == "skip":
                skipped += 1
            elif status == "absent":
                absent += 1
            else:
                failed += 1; log.warning("  %s: %s", nm, status)
    log.info("OSM DONE: done=%d skipped=%d failed=%d absent=%d", done, skipped, failed, absent)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--pbf", default="data/osm/slovenia-latest.osm.pbf")
    p.add_argument("--gpkg", default="data/osm/slovenia_osm_3794.gpkg")
    p.add_argument("--pairs", default="data/sat_data/slovenia_corpus/pairs")
    p.add_argument("--cells", default=None)
    p.add_argument("--osm-gsd", dest="osm_gsd", type=float, default=2.5, help="raster GSD (m); 2.5→512px over bbox_core")
    p.add_argument("--workers", type=int, default=6, help="concurrent cells (threads; layers shared read-only)")
    p.add_argument("--force", action="store_true")
    main(p.parse_args())
