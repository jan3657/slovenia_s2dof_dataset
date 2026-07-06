"""
data/structure/v2/sea_polygons.py — stage the open-sea polygon for S_struct v2 channel 7.
==========================================================================================
v1 has ~0% water on koper open sea because the OSM extract only maps marina basins as
natural=water; the Adriatic itself exists only as natural=coastline ways. Fix source (the ONE
allowed download): osmdata.openstreetmap.de simplified "water polygons" (split, EPSG:3857),
fetched via the institute proxy, clipped to Slovenia bbox + 5 km, reprojected to EPSG:3794 and
stored as data/osm/sea_polygons_3794.gpkg (layer "sea"). The world zip is deleted after clipping;
provenance (URL, size, date, path used) goes to the log and a .provenance.json next to the gpkg.

FALLBACK (auto, if the download fails after honest retries): synthesize the sea polygon from the
natural=coastline ways in the PBF (cached by osm_cache_v2): polygonize the Slovenia AOI box split
by the merged coastline and keep the pieces on the SEAWARD side — OSM convention: land is LEFT of
the coastline direction, water is RIGHT.

    source scripts/_env.sh
    python -m data.structure.v2.sea_polygons            # idempotent; --force re-stages
"""
from __future__ import annotations

import argparse
import json
import logging
import shutil
import sys
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import geopandas as gpd
import numpy as np
from shapely.geometry import box as shp_box, Point
from shapely.ops import polygonize, unary_union, linemerge

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from data.slovenia.build_pair import MASTER_CRS  # noqa: E402
from data.structure.v2.osm_cache_v2 import GPKG_V2_DEFAULT  # noqa: E402

log = logging.getLogger("sv2.sea")

# v2.1: the NON-simplified product (the simplified one is generalized for low-zoom rendering and
# clipped the nearshore strip on koper tiles; user-directed replacement 2026-07-06)
URL = "https://osmdata.openstreetmap.de/download/water-polygons-split-3857.zip"
SOURCE_TAG = "osmdata_water_polygons_split_3857"
OUT_GPKG = Path("data/osm/sea_polygons_3794.gpkg")
DL_DIR = Path("data/osm/sea_download")
SVN_BOUNDARY = Path("data/sat_data/slovenia_corpus/svn_boundary.geojson")
MARGIN_M = 5000.0


def _aoi_bounds(crs) -> tuple:
    """Slovenia boundary bounds + 5 km margin, in the requested CRS."""
    b = gpd.read_file(SVN_BOUNDARY).to_crs(crs)
    minx, miny, maxx, maxy = b.total_bounds
    return (minx - MARGIN_M, miny - MARGIN_M, maxx + MARGIN_M, maxy + MARGIN_M)


def _download(url: str, dest: Path, attempts=3) -> Path:
    import requests
    dest.parent.mkdir(parents=True, exist_ok=True)
    for i in range(1, attempts + 1):
        try:
            log.info("downloading %s (attempt %d/%d, via env proxy) ...", url, i, attempts)
            t0 = time.time()
            with requests.get(url, stream=True, timeout=(30, 600)) as r:
                r.raise_for_status()
                n = 0
                with open(dest, "wb") as f:
                    for chunk in r.iter_content(chunk_size=1 << 20):
                        f.write(chunk)
                        n += len(chunk)
            log.info("downloaded %.1f MB in %.0f s → %s", n / 1e6, time.time() - t0, dest)
            return dest
        except Exception as e:
            log.warning("download attempt %d failed: %r", i, e)
            if i < attempts:
                time.sleep(10 * i)
    raise RuntimeError(f"download failed after {attempts} attempts: {url}")


def stage_from_osmdata() -> dict:
    zp = DL_DIR / Path(URL).name
    _download(URL, zp)
    size_mb = zp.stat().st_size / 1e6
    with zipfile.ZipFile(zp) as z:
        z.extractall(DL_DIR)
    shps = sorted(DL_DIR.rglob("*.shp"))
    if not shps:
        raise RuntimeError(f"no .shp found in {zp}")
    shp = shps[0]
    log.info("extracted %s; reading with Slovenia bbox filter ...", shp)
    bbox_3857 = _aoi_bounds("EPSG:3857")
    g = gpd.read_file(shp, bbox=bbox_3857, engine="pyogrio")
    log.info("  %d sea polygons intersect Slovenia bbox+5km (of the world set)", len(g))
    g = gpd.clip(g, shp_box(*bbox_3857))
    g = g.to_crs(MASTER_CRS)
    g[["geometry"]].to_file(OUT_GPKG, layer="sea", driver="GPKG")
    shutil.rmtree(DL_DIR)
    log.info("staged %s (layer 'sea', %d features); deleted %s", OUT_GPKG, len(g), DL_DIR)
    return {"sea_source": SOURCE_TAG, "url": URL,
            "zip_size_mb": round(size_mb, 1), "n_features": int(len(g)),
            "date": datetime.now(timezone.utc).isoformat(timespec="seconds")}


def stage_from_coastline(gpkg_v2: Path) -> dict:
    """FALLBACK: close natural=coastline ways against the AOI box; keep the seaward pieces
    (OSM convention: land LEFT of way direction → water on the RIGHT)."""
    log.warning("FALLBACK: synthesizing sea polygon from natural=coastline ways")
    coast = gpd.read_file(gpkg_v2, layer="coastline", engine="pyogrio")
    if not len(coast):
        raise RuntimeError("no coastline ways in the v2 cache — cannot synthesize sea polygon")
    aoi = shp_box(*_aoi_bounds(MASTER_CRS))
    # markers 25 m either side of each segment: RIGHT of way direction = sea, LEFT = land
    sea_pts, land_pts = [], []
    for ls in coast.geometry:
        lines = ls.geoms if ls.geom_type == "MultiLineString" else [ls]
        for l in lines:
            c = np.asarray(l.coords)
            for k in range(len(c) - 1):
                (x0, y0), (x1, y1) = c[k], c[k + 1]
                dx, dy = x1 - x0, y1 - y0
                n = (dx * dx + dy * dy) ** 0.5
                if n < 1e-6:
                    continue
                mx, my, off = (x0 + x1) / 2, (y0 + y1) / 2, 25.0
                sea_pts.append(Point(mx + dy / n * off, my - dx / n * off))   # right normal
                land_pts.append(Point(mx - dy / n * off, my + dx / n * off))  # left normal
    merged = unary_union(list(coast.geometry))
    merged = linemerge(merged) if merged.geom_type != "LineString" else merged
    pieces = list(polygonize(unary_union([aoi.boundary, merged])))
    sea = []
    for p in pieces:
        n_sea = sum(p.contains(q) for q in sea_pts)
        n_land = sum(p.contains(q) for q in land_pts)
        if n_sea > n_land and n_sea > 0:
            sea.append(p)
    if not sea:
        raise RuntimeError("coastline fallback produced no seaward piece — inspect coastline ways")
    g = gpd.GeoDataFrame(geometry=[unary_union(sea)], crs=MASTER_CRS)
    g.to_file(OUT_GPKG, layer="sea", driver="GPKG")
    log.info("staged %s from coastline fallback (%d pieces kept)", OUT_GPKG, len(sea))
    return {"sea_source": "coastline_fallback", "url": None, "n_features": int(len(g)),
            "n_coastline_ways": int(len(coast)),
            "date": datetime.now(timezone.utc).isoformat(timespec="seconds")}


def stage(gpkg_v2=Path(GPKG_V2_DEFAULT), force=False) -> dict:
    prov_path = OUT_GPKG.with_suffix(".provenance.json")
    if OUT_GPKG.exists() and prov_path.exists() and not force:
        prov = json.loads(prov_path.read_text())
        log.info("sea polygons already staged (%s); skipping", prov.get("sea_source"))
        return prov
    try:
        prov = stage_from_osmdata()
    except Exception as e:
        log.warning("osmdata download path failed: %r", e)
        prov = stage_from_coastline(gpkg_v2)
    prov_path.write_text(json.dumps(prov, indent=2))
    log.info("sea provenance → %s : %s", prov_path, prov)
    return prov


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("--gpkg-v2", default=GPKG_V2_DEFAULT)
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    stage(Path(a.gpkg_v2), a.force)


if __name__ == "__main__":
    main()
