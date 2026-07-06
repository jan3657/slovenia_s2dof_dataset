"""
data/slovenia/select_national.py  —  national built-up expansion selector (urban + suburb + village)
=====================================================================================================
Picks NEW 1.28 km cells (urban ≥30% built, suburb 10–30%) across ALL of Slovenia — not just the 20
city seeds select_aois.py used — so the corpus can grow from the dense-city sample to full settlement
coverage. ONE national WorldCover read (decimated via COG overviews → no 24k per-cell reads, no proxy
hang risk), block-aggregated onto the canonical EPSG:3794 1.28 km grid, clipped to the national
boundary (whole cell inside), deduped against the existing 128 corpus centers.

Output: a SEPARATE manifest CSV (default aoi_manifest_national.csv) consumed by build_corpus.py — the
existing aoi_manifest.csv is untouched.

    source scripts/_env.sh && python -m data.slovenia.select_national
"""
from __future__ import annotations

import argparse
import csv
import logging
import os
from pathlib import Path

import numpy as np

os.environ.setdefault("GDAL_DISABLE_READDIR_ON_OPEN", "EMPTY_DIR")
os.environ.setdefault("CPL_VSIL_CURL_ALLOWED_EXTENSIONS", ".tif")
os.environ.setdefault("GDAL_HTTP_TIMEOUT", "30")
os.environ.setdefault("GDAL_HTTP_CONNECTTIMEOUT", "20")
os.environ.setdefault("GDAL_HTTP_MAX_RETRY", "3")
os.environ.setdefault("GDAL_HTTP_RETRY_DELAY", "2")

import rasterio  # noqa: E402
from rasterio.transform import Affine, from_origin  # noqa: E402
from rasterio.warp import Resampling, reproject  # noqa: E402
from rasterio.features import rasterize  # noqa: E402
import geopandas as gpd  # noqa: E402
from pyproj import Transformer  # noqa: E402
from scipy.spatial import cKDTree  # noqa: E402

log = logging.getLogger("select_national")
WC = "https://esa-worldcover.s3.eu-central-1.amazonaws.com/v200/2021/map/ESA_WorldCover_10m_2021_v200_{tile}_Map.tif"
WC_TILES = ("N45E012", "N45E015")
BBOX = (13.35, 45.42, 16.65, 46.90)          # Slovenia lon/lat
CELL_M = 1280.0
DECIM = 4                                     # ~40 m WC read via overview
RES4326 = 0.0004                              # ~44 m common 4326 mosaic grid
TO3794 = Transformer.from_crs("EPSG:4326", "EPSG:3794", always_xy=True)
# CITIES copied from select_aois.py for nearest-settlement labelling (lon, lat)
CITIES = {
    "ljubljana": (14.5058, 46.0569), "maribor": (15.6459, 46.5547), "celje": (15.2604, 46.2309),
    "kranj": (14.3556, 46.2389), "koper": (13.7302, 45.5481), "novomesto": (15.1710, 45.8010),
    "velenje": (15.1106, 46.3592), "ptuj": (15.8700, 46.4199), "novagorica": (13.6493, 45.9558),
    "murskasobota": (16.1664, 46.6625), "domzale": (14.5950, 46.1380), "kamnik": (14.6120, 46.2256),
    "jesenice": (14.0526, 46.4308), "trbovlje": (15.0453, 46.1501), "skofjaloka": (14.3064, 46.1656),
    "postojna": (14.2136, 45.7749), "slovenjgradec": (15.0808, 46.5103), "brezice": (15.5947, 45.9040),
    "kocevje": (14.8625, 45.6428), "izola": (13.6589, 45.5469),
}
# WorldCover class value -> output fraction column (bare folds in grass per select_aois.py)
CLASS_COLS = {"built": (50,), "tree": (10,), "crop": (40,), "water": (80,), "bare": (60, 30)}


def national_label_grid():
    """Mosaic the two WorldCover tiles into ONE EPSG:4326 label array over Slovenia (decimated)."""
    nx = int((BBOX[2] - BBOX[0]) / RES4326); ny = int((BBOX[3] - BBOX[1]) / RES4326)
    dst_t = from_origin(BBOX[0], BBOX[3], RES4326, RES4326)
    M = np.zeros((ny, nx), np.uint8)
    for tile in WC_TILES:
        with rasterio.open(WC.format(tile=tile)) as ds:
            src = ds.read(1, out_shape=(ds.height // DECIM, ds.width // DECIM))
            src_t = ds.transform * Affine.scale(ds.width / src.shape[1], ds.height / src.shape[0])
            tmp = np.zeros((ny, nx), np.uint8)
            reproject(src, tmp, src_transform=src_t, src_crs="EPSG:4326",
                      dst_transform=dst_t, dst_crs="EPSG:4326", resampling=Resampling.nearest)
            M = np.where(tmp > 0, tmp, M)          # disjoint tiles → place where data
    return M, dst_t


def fractions_on_3794_grid(M, m_t, e0, n1, ncol, nrow):
    """Reproject each class-binary from the 4326 label mosaic onto the 1.28 km EPSG:3794 grid
    (Resampling.average → per-cell class fraction). Returns {col_name: [nrow,ncol] float}."""
    grid_t = from_origin(e0, n1, CELL_M, CELL_M)
    out = {}
    for col, vals in CLASS_COLS.items():
        b = np.isin(M, vals).astype(np.float32)
        f = np.zeros((nrow, ncol), np.float32)
        reproject(b, f, src_transform=m_t, src_crs="EPSG:4326",
                  dst_transform=grid_t, dst_crs="EPSG:3794", resampling=Resampling.average)
        out[col] = f
    return out, grid_t


def main(args):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    # national 3794 extent (snap origin to the 1.28 km grid)
    xs, ys = [], []
    for lon in (BBOX[0], BBOX[2]):
        for lat in (BBOX[1], BBOX[3]):
            e, n = TO3794.transform(lon, lat); xs.append(e); ys.append(n)
    e0 = np.floor(min(xs) / CELL_M) * CELL_M; e1 = np.ceil(max(xs) / CELL_M) * CELL_M
    n0 = np.floor(min(ys) / CELL_M) * CELL_M; n1 = np.ceil(max(ys) / CELL_M) * CELL_M
    ncol = int((e1 - e0) / CELL_M); nrow = int((n1 - n0) / CELL_M)
    log.info("national 3794 grid: %d x %d cells (%.0f km E-W x %.0f km N-S)",
             ncol, nrow, (e1 - e0) / 1000, (n1 - n0) / 1000)

    log.info("reading national WorldCover (2 decimated COG reads)…")
    M, m_t = national_label_grid()
    fr, grid_t = fractions_on_3794_grid(M, m_t, e0, n1, ncol, nrow)
    built = fr["built"]

    # whole-cell-inside mask: erode the boundary by the cell half-diagonal, rasterize centers
    bnd = gpd.read_file(args.boundary).to_crs("EPSG:3794").union_all()
    eroded = bnd.buffer(-CELL_M * np.sqrt(2) / 2)            # center-in-eroded ⇒ all corners inside
    inside = rasterize([(eroded, 1)], out_shape=(nrow, ncol), transform=grid_t,
                       fill=0, all_touched=False).astype(bool)

    # existing corpus centers (dedup against ACTUALLY-BUILT pairs, ground truth)
    import json
    ex = []
    for sc in sorted(Path(args.pairs).glob("*.json")):
        if sc.stem.startswith("anchor_") or sc.stem.endswith("__S_core_v0"):
            continue
        try:
            bc = json.loads(sc.read_text()).get("bbox_core")
        except Exception:
            bc = None
        if bc:
            ex.append([(bc[0] + bc[2]) / 2, (bc[1] + bc[3]) / 2])
    log.info("dedup against %d existing built pairs", len(ex))
    extree = cKDTree(np.array(ex, float))
    city_e = {c: TO3794.transform(lon, lat) for c, (lon, lat) in CITIES.items()}
    cnames = list(city_e); cxy = np.array([city_e[c] for c in cnames])
    ctree = cKDTree(cxy)

    rows, ndup = [], 0
    rr, cc = np.where(inside & (built >= args.min_built))
    for r, c in zip(rr.tolist(), cc.tolist()):
        ce = e0 + (c + 0.5) * CELL_M; cn = n1 - (r + 0.5) * CELL_M
        if extree.query([ce, cn])[0] < args.dedup_m:        # overlaps an existing cell
            ndup += 1; continue
        b = float(built[r, c])
        group = "urban" if b >= args.urban_thr else "suburb"
        d_city, ci = ctree.query([ce, cn])
        near = cnames[ci] if d_city < args.city_radius_m else "rural"
        rows.append({
            "name": f"nat_{group[0]}_{c:03d}_{r:03d}", "group": group, "label": near,
            "center_e": round(ce, 1), "center_n": round(cn, 1), "built": round(b, 3),
            "tree": round(float(fr["tree"][r, c]), 3), "crop": round(float(fr["crop"][r, c]), 3),
            "water": round(float(fr["water"][r, c]), 3), "bare": round(float(fr["bare"][r, c]), 3),
            "dom_class": max(("tree", "crop", "water", "bare", "built"),
                             key=lambda k: fr[k][r, c])})
    # priority order: urban first, then suburb; within group densest-built first
    rows.sort(key=lambda x: (x["group"] != "urban", -x["built"]))

    out = Path(args.out); out.parent.mkdir(parents=True, exist_ok=True)
    cols = ["name", "group", "label", "center_e", "center_n", "built", "tree", "crop", "water",
            "bare", "dom_class"]
    with open(out, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols); w.writeheader(); w.writerows(rows)

    nurb = sum(r["group"] == "urban" for r in rows)
    log.info("kept %d NEW cells (urban=%d suburb=%d); deduped %d overlapping existing → %s",
             len(rows), nurb, len(rows) - nurb, ndup, out)
    from collections import Counter
    log.info("by nearest settlement: %s", dict(Counter(r["label"] for r in rows).most_common()))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--out", default="data/sat_data/slovenia_corpus/aoi_manifest_national.csv")
    p.add_argument("--pairs", default="data/sat_data/slovenia_corpus/pairs",
                   help="existing built pairs (dedup against their centers)")
    p.add_argument("--boundary", default="data/sat_data/slovenia_corpus/svn_boundary.geojson")
    p.add_argument("--min-built", type=float, default=0.10, help="min built fraction (incl. village)")
    p.add_argument("--urban-thr", type=float, default=0.30, help="≥ this → group=urban, else suburb")
    p.add_argument("--dedup-m", type=float, default=640.0, help="drop cells within this of an existing center")
    p.add_argument("--city-radius-m", type=float, default=9000.0, help="label as nearest city within this")
    main(p.parse_args())
