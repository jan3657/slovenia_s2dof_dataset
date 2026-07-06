"""
data/structure/v2/osm_cache_v2.py — v2 OSM cache for the S_struct v2 sidecar build.
====================================================================================
The v1 cache (slovenia_osm_3794.gpkg) keeps only the class column per layer — no width/lanes/
service road tags, no natural=wood/scrub/grassland polygons, no coastline. v2 needs those, so it
builds its OWN cache (slovenia_osm_3794_v2.gpkg) from the same PBF; the v1 cache is never touched.

Layers written (all EPSG:3794):
  roads       lines,        highway IS NOT NULL          cols: highway, service, width_m, lanes
  rail        lines,        railway IS NOT NULL          cols: railway
  waterways   lines,        waterway IS NOT NULL         cols: waterway
  coastline   lines,        other_tags ~ natural=coastline  (sea-polygon FALLBACK source)
  buildings   multipolygons, building IS NOT NULL        (one row per instance)
  water       multipolygons, natural='water'
  landuse     multipolygons, landuse IS NOT NULL         cols: landuse
  natural_veg multipolygons, natural IN wood/scrub/grassland  cols: natural

width_m / lanes / service are parsed out of the OSM `other_tags` hstore string (the GDAL OSM
driver exposes untabled tags there). width parse is defensive: "3.5", "3,5", "4 m", "12'"/"ft"
handled; junk → NaN; sanity range 0.5–60 m (else NaN). lanes: first integer, range 1–12.

    source scripts/_env.sh
    python -m data.structure.v2.osm_cache_v2            # idempotent; --force rebuilds
"""
from __future__ import annotations

import argparse
import logging
import re
import sys
from pathlib import Path

import geopandas as gpd
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from data.slovenia.build_pair import MASTER_CRS  # noqa: E402

log = logging.getLogger("sv2.cache")

PBF_DEFAULT = "data/osm/slovenia-latest.osm.pbf"
GPKG_V2_DEFAULT = "data/osm/slovenia_osm_3794_v2.gpkg"

# layer → (pbf source layer, OGR where filter, columns to request)
LAYER_SPEC_V2 = {
    "roads":       ("lines", "highway IS NOT NULL", ["highway", "other_tags"]),
    "rail":        ("lines", "railway IS NOT NULL", ["railway"]),
    "waterways":   ("lines", "waterway IS NOT NULL", ["waterway"]),
    "coastline":   ("lines", "other_tags LIKE '%\"natural\"=>\"coastline\"%'", ["other_tags"]),
    "buildings":   ("multipolygons", "building IS NOT NULL", ["building"]),
    "water":       ("multipolygons", "natural = 'water'", ["natural"]),
    "landuse":     ("multipolygons", "landuse IS NOT NULL", ["landuse"]),
    "natural_veg": ("multipolygons", "natural IN ('wood','scrub','grassland')", ["natural"]),
    # v2.1: artificial open-water basins for the water channel (union with natural=water + sea)
    "water_basin": ("multipolygons", "landuse IN ('basin','reservoir','salt_pond')", ["landuse"]),
}

_RE_WIDTH = re.compile(r'"width"=>"([^"]*)"')
_RE_LANES = re.compile(r'"lanes"=>"([^"]*)"')
_RE_SERVICE = re.compile(r'"service"=>"([^"]*)"')
_RE_NUM = re.compile(r"(\d+(?:[.,]\d+)?)")


def parse_width_m(raw: str | None) -> float:
    """OSM width=* value → meters (NaN if unparseable/implausible)."""
    if not raw:
        return np.nan
    m = _RE_NUM.search(raw)
    if not m:
        return np.nan
    v = float(m.group(1).replace(",", "."))
    if "ft" in raw or "'" in raw:
        v *= 0.3048
    return v if 0.5 <= v <= 60.0 else np.nan


def parse_lanes(raw: str | None) -> float:
    if not raw:
        return np.nan
    m = _RE_NUM.search(raw)
    if not m:
        return np.nan
    v = float(m.group(1).replace(",", "."))
    return v if 1 <= v <= 12 else np.nan


def _tag(rx: re.Pattern, s):
    if not isinstance(s, str):
        return None
    m = rx.search(s)
    return m.group(1) if m else None


def build_cache_v2(pbf: Path, gpkg: Path, force=False):
    """Per-layer idempotent: only layers missing from the gpkg are extracted (all with --force)."""
    have = set()
    if gpkg.exists():
        if force:
            gpkg.unlink()
            log.info("--force: removed old %s", gpkg)
        else:
            import pyogrio
            have = {n for n, _ in pyogrio.list_layers(gpkg)}
    todo = [n for n in LAYER_SPEC_V2 if n not in have]
    if not todo:
        log.info("v2 OSM cache complete: %s (use --force to rebuild)", gpkg)
        return
    log.info("building v2 OSM cache layers %s from %s → %s", todo, pbf, gpkg)
    for name, (src, where, cols) in ((n, LAYER_SPEC_V2[n]) for n in todo):
        g = gpd.read_file(pbf, layer=src, where=where, columns=cols, engine="pyogrio")
        g = g[g.geometry.notna() & ~g.geometry.is_empty]
        g = g.to_crs(MASTER_CRS)
        if name == "roads":
            ot = g["other_tags"]
            g["service"] = ot.map(lambda s: _tag(_RE_SERVICE, s))
            g["width_m"] = ot.map(lambda s: parse_width_m(_tag(_RE_WIDTH, s))).astype(float)
            g["lanes"] = ot.map(lambda s: parse_lanes(_tag(_RE_LANES, s))).astype(float)
            g = g.drop(columns=["other_tags"])
            log.info("  roads tag stats: width=%d lanes=%d service=%d (of %d ways)",
                     int(np.isfinite(g["width_m"]).sum()), int(np.isfinite(g["lanes"]).sum()),
                     int(g["service"].notna().sum()), len(g))
        if name == "coastline":
            g = g.drop(columns=["other_tags"])
        g.to_file(gpkg, layer=name, driver="GPKG")
        log.info("  cached %s: %d features", name, len(g))
    log.info("v2 OSM cache done: %s", gpkg)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("--pbf", default=PBF_DEFAULT)
    ap.add_argument("--gpkg", default=GPKG_V2_DEFAULT)
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    build_cache_v2(Path(a.pbf), Path(a.gpkg), a.force)


if __name__ == "__main__":
    main()
