"""
data/structure/v2/build_sv2.py — S_struct v2 sidecar builder (Layer A of the s_struct_v2 plan).
================================================================================================
Writes pairs/<cell>.sv2.npz with S_oracle_core_v2 [12,512,512] uint8 per cell. NEVER touches the
existing pair npz (read-only): rasterize + pack happen in ONE pass straight into the sidecar, so
the v1 corpus stays bit-identical and v2 is deletable without trace.

Channels (values 0–255 like v1):
   0 building_occupancy  per-instance interiors, buffer(-1.25 m); shrunk area < 4 px → un-shrunk
   1 building_wall       1-px binary per-polygon rings (exterior+interior), all_touched, no blur
   2 building_boundary   gaussian σ=1 of ch1 (thin per-polygon aux target, NOT v1's merged blob)
   3 road_corridor       class-halfwidth buffered highways EXCL. service; width/lanes override up
   4 road_service        highway=service (parking_aisle etc.), own channel, 3 m halfwidth
   5 road_centerline     unbuffered lines, ALL classes incl. service
   6 rail                track classes buffered 3.5 m halfwidth (no soft ridge)
   7 water               natural=water ∪ waterways buffered 2.5 m ∪ SEA polygons  (×free as v1)
   8 vegetation          max(landuse_veg, v1 ExG) × free, supra-threshold speckle opened away
   9 bare_or_other       clip(free − max(veg, water), 0, 1)                        (as v1)
  10 ag_row_hint         landuse ∈ {vineyard, orchard} (unused downstream for now)
  11 confidence          v1 recipe, ownership extended with wall + road_service
free = 1 − clip(occupancy + wall + road_corridor + road_service, 0, 1).
Rasterization: all_touched=False for area features; True only for centerlines and walls.
Grid: affine_from_bounds(*meta.bbox_core, 512, 512) — identical to v1 osm_raster.

    source scripts/_env.sh
    python -m data.structure.v2.build_sv2 --cells koper_00,novomesto_07     # pilot
    python -m data.structure.v2.build_sv2                                   # all 730 (idempotent)
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import logging
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import geopandas as gpd
from rasterio.features import rasterize
from rasterio.transform import from_bounds as affine_from_bounds
from scipy import ndimage
from shapely.geometry import LineString

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from data.slovenia.coregister_pairs import _lum, _grad  # noqa: E402
from data.slovenia.npz_io import save_npz  # noqa: E402
from data.slovenia.rasterize_osm import ROAD_HALFWIDTH, ROAD_HALFWIDTH_DEFAULT, WATERWAY_HALFWIDTH  # noqa: E402
from data.structure.v2.osm_cache_v2 import GPKG_V2_DEFAULT, PBF_DEFAULT, build_cache_v2  # noqa: E402
from data.structure.v2 import sea_polygons  # noqa: E402

log = logging.getLogger("sv2.build")

VERSION = "S_core_v2.1"
KEY = "S_oracle_core_v2"
CHANNELS_V2 = ["building_occupancy", "building_wall", "building_boundary", "road_corridor",
               "road_service", "road_centerline", "rail", "water", "vegetation", "bare_or_other",
               "ag_row_hint", "confidence"]

PAIRS = Path("data/sat_data/slovenia_corpus/pairs")
MANIFEST = Path("data/sat_data/slovenia_corpus/manifest_v5.1.csv")
LOGFILE = Path("logs/sv2_build.log")

PX = 512
GSD = 2.5
SHRINK_M = 1.25                      # buffer(-1.25 m) per-instance interior shrink
MIN_SHRUNK_M2 = 4 * GSD * GSD        # shrunk polygons below 4 px burn UN-shrunk
SERVICE_HW = ROAD_HALFWIDTH["service"]   # 3 m
RAIL_HW = 3.5
LANE_HW = 1.75                       # halfwidth per lane (m)
HW_CAP = 25.0                        # vandalism guard on width/lanes overrides
CLIP_MARGIN_M = 30.0                 # clip window pad so buffered features just outside reach in
RAIL_CLASSES = {"rail", "light_rail", "narrow_gauge", "tram", "subway", "funicular", "monorail"}
# v2.1 veg recipe (G2 HOLD deltas, 2026-07-06): perennial landuse may burn veg directly; annual/
# permanent-crop landuse gets NO direct burn — within those polygons ExG alone decides state.
VEG_PERENNIAL_LANDUSE = {"forest", "meadow", "grass", "village_green", "recreation_ground"}
VEG_ANNUAL_LANDUSE = {"farmland", "greenfield", "vineyard", "orchard"}
VEG_NATURAL = {"wood", "scrub", "grassland"}          # perennial (burn directly)
AG_ROW_LANDUSE = {"vineyard", "orchard"}
NDWI_THR = 0.1                                        # ExG suppressor only — NOT a water source
LOCAL_WATER_PATCHES = Path("data/osm/local_water_patches.geojson")

_CROSS = ndimage.generate_binary_structure(2, 1)   # 4-connectivity / disk(1) footprint


def builder_sha256() -> str:
    """No git in this repo → hash the v2 builder sources for provenance."""
    h = hashlib.sha256()
    for p in sorted(Path(__file__).resolve().parent.glob("*.py")):
        h.update(p.name.encode())
        h.update(p.read_bytes())
    return h.hexdigest()[:16]


def _clip(gdf, bbox, margin=0.0):
    minx, miny, maxx, maxy = bbox
    return gdf.cx[minx - margin:maxx + margin, miny - margin:maxy + margin]


def _rast(geoms, tr, all_touched=False):
    geoms = [g for g in geoms if g is not None and not g.is_empty]
    if not geoms:
        return np.zeros((PX, PX), np.float32)
    return rasterize([(g, 1) for g in geoms], out_shape=(PX, PX), transform=tr, fill=0,
                     all_touched=all_touched, dtype="uint8").astype(np.float32)


def _explode_polys(geoms):
    for g in geoms:
        if g is None or g.is_empty:
            continue
        for p in (g.geoms if g.geom_type == "MultiPolygon" else [g]):
            if p.geom_type == "Polygon" and p.area > 0:
                yield p


def building_channels(bld, tr):
    """Per-instance occupancy (shrunk) + 1-px wall rings + soft boundary."""
    occ_geoms, wall_geoms = [], []
    n_shrunk = n_unshrunk = 0
    for p in _explode_polys(bld.geometry):
        s = p.buffer(-SHRINK_M)
        if s.is_empty or s.area < MIN_SHRUNK_M2:
            occ_geoms.append(p)          # small houses must never vanish
            n_unshrunk += 1
        else:
            occ_geoms.append(s)
            n_shrunk += 1
        wall_geoms.append(LineString(p.exterior))
        wall_geoms.extend(LineString(r) for r in p.interiors)
    occ = _rast(occ_geoms, tr, all_touched=False)
    wall = _rast(wall_geoms, tr, all_touched=True)
    b = ndimage.gaussian_filter(wall, sigma=1.0)
    boundary = b / b.max() if b.max() > 0 else b
    return occ, wall, boundary, n_shrunk + n_unshrunk, n_shrunk, n_unshrunk


def road_halfwidths(df):
    """Class table halfwidth, overridden UP by width=*/lanes=* when tagged (width wins)."""
    base = df["highway"].map(ROAD_HALFWIDTH).fillna(ROAD_HALFWIDTH_DEFAULT).to_numpy(float)
    hw = base.copy()
    w = df["width_m"].to_numpy(float)
    l = df["lanes"].to_numpy(float)
    use_w = np.isfinite(w)
    hw[use_w] = np.maximum(base[use_w], w[use_w] / 2.0)
    use_l = ~use_w & np.isfinite(l)
    hw[use_l] = np.maximum(base[use_l], l[use_l] * LANE_HW)
    return np.minimum(hw, HW_CAP), int(use_w.sum()), int(use_l.sum())


def road_channels(roads, tr):
    """corridor (non-service, buffered), service (own channel), centerline (all)."""
    stats = {"n_roads": int(len(roads)), "n_width_override": 0, "n_lanes_override": 0}
    if not len(roads):
        z = np.zeros((PX, PX), np.float32)
        return z, z.copy(), z.copy(), stats
    is_service = (roads["highway"] == "service").to_numpy()
    hw, nw, nl = road_halfwidths(roads)
    stats["n_width_override"], stats["n_lanes_override"] = nw, nl
    stats["n_service"] = int(is_service.sum())
    main, serv = roads[~is_service], roads[is_service]
    corridor = _rast(main.geometry.buffer(hw[~is_service], resolution=2), tr, all_touched=False) \
        if len(main) else np.zeros((PX, PX), np.float32)
    service = _rast(serv.geometry.buffer(hw[is_service], resolution=2), tr, all_touched=False) \
        if len(serv) else np.zeros((PX, PX), np.float32)
    centerline = _rast(roads.geometry, tr, all_touched=True)
    return corridor, service, centerline, stats


def build_cell(name, layers, sea, patches=None, force=False, pairs=PAIRS):
    out = pairs / f"{name}.sv2.npz"
    if out.exists() and not force:
        return "skip", None
    src = pairs / f"{name}.npz"
    if not src.exists():
        return "absent", None
    ndwi_up = None
    with np.load(src, allow_pickle=True) as z:
        if "hr_2.5" not in z.files:
            return "no_hr", None
        meta = json.loads(str(z["meta"]))
        hr = z["hr_2.5"].astype(np.float32)
        if "lr_coreg" in z.files and "lr_nir_coreg" in z.files:
            Gb = z["lr_coreg"][1].astype(np.float32)
            NIR = z["lr_nir_coreg"].astype(np.float32)
            ndwi = (Gb - NIR) / (Gb + NIR + 1e-6)
            ndwi_up = np.repeat(np.repeat(ndwi > NDWI_THR, 4, 0), 4, 1)   # ×4 nearest → 512²
    bc = meta["bbox_core"]
    tr = affine_from_bounds(*bc, PX, PX)

    # buildings (per-instance)
    occ, wall, boundary, n_bld, n_shr, n_unshr = building_channels(
        _clip(layers["buildings"], bc, CLIP_MARGIN_M), tr)
    # roads
    corridor, service, centerline, rstats = road_channels(
        _clip(layers["roads"], bc, CLIP_MARGIN_M), tr)
    # rail: track classes only, buffered halfwidth, no blur
    rl = _clip(layers["rail"], bc, CLIP_MARGIN_M)
    rl = rl[rl["railway"].isin(RAIL_CLASSES)]
    rail = _rast(rl.geometry.buffer(RAIL_HW, resolution=2), tr, all_touched=False) \
        if len(rl) else np.zeros((PX, PX), np.float32)
    # water: polygons ∪ buffered waterways ∪ sea ∪ basins ∪ local patches (v2.1)
    wgeoms = list(_clip(layers["water"], bc, CLIP_MARGIN_M).geometry)
    ww = _clip(layers["waterways"], bc, CLIP_MARGIN_M)
    if len(ww):
        wgeoms += list(ww.geometry.buffer(WATERWAY_HALFWIDTH, resolution=2))
    bs = _clip(layers["water_basin"], bc, CLIP_MARGIN_M)
    n_basin = int(len(bs))
    wgeoms += list(bs.geometry)
    n_sea = n_patch = 0
    if sea is not None and len(sea):
        sg = _clip(sea, bc, CLIP_MARGIN_M)
        n_sea = int(len(sg))
        wgeoms += list(sg.geometry)
    if patches is not None and len(patches):
        pg = _clip(patches, bc, CLIP_MARGIN_M)
        n_patch = int(len(pg))
        wgeoms += list(pg.geometry)
    water_mask = _rast(wgeoms, tr, all_touched=False)
    # landuse-driven rasters: perennial burns veg directly; annual/permanent-crop does NOT
    lu = _clip(layers["landuse"], bc, CLIP_MARGIN_M)
    perennial_geoms = list(lu[lu["landuse"].isin(VEG_PERENNIAL_LANDUSE)].geometry) + \
        list(_clip(layers["natural_veg"], bc, CLIP_MARGIN_M).geometry)
    perennial = _rast(perennial_geoms, tr, all_touched=False)
    ag_row = _rast(lu[lu["landuse"].isin(AG_ROW_LANDUSE)].geometry, tr, all_touched=False)

    # ── pack (v1 semantics unless the v2/v2.1 spec changes them) ──
    free = 1.0 - np.clip(occ + wall + corridor + service, 0, 1)
    water = water_mask * free
    R, G, B = hr[0], hr[1], hr[2]
    exg = 1.0 / (1.0 + np.exp(-((2.0 * G - R - B) - 0.04) / 0.06))       # exact v1 ExG formula
    if ndwi_up is not None:
        exg = exg * ~ndwi_up            # v2.1: NDWI suppresses image-derived veg ONLY (not a water source)
    veg = np.maximum(perennial, exg) * free
    veg = veg * (1.0 - water)           # v2.1: water owns the pixel over vegetation
    vbin = veg > 0.5
    veg[vbin & ~ndimage.binary_opening(vbin, structure=_CROSS)] = 0.0    # kill ≤~3 px speckle
    bare = np.clip(free - np.maximum(veg, water), 0, 1)
    # confidence: v1 recipe (pack_S.py:70-74), ownership extended with wall + service
    edge = _grad(_lum(hr))
    edge = (edge - edge.min()) / (np.ptp(edge) + 1e-6)
    vec_struct = np.clip(np.maximum.reduce([occ, wall, corridor, service, water, rail]), 0, 1)
    conf = 0.55 + 0.45 * vec_struct
    es = ndimage.gaussian_filter(edge, 1.0)
    bmask = occ > 0.4
    conf[bmask] *= (0.6 + 0.4 * np.clip(es[bmask] * 3, 0, 1))
    conf = np.clip(conf, 0, 1)

    S = np.stack([occ, wall, boundary, corridor, service, centerline, rail, water, veg, bare,
                  ag_row, conf])
    arr = (np.clip(S, 0, 1) * 255).astype(np.uint8)

    meta_v2 = {
        "version": VERSION, "channels": CHANNELS_V2, "cell": name, "bbox_core": bc,
        "grid": "affine_from_bounds(bbox_core,512,512) @2.5m — identical to v1 osm_raster",
        "builder_sha256": BUILD_INFO["builder_sha256"], "pbf_mtime": BUILD_INFO["pbf_mtime"],
        "gpkg": BUILD_INFO["gpkg"], "gpkg_layers": BUILD_INFO["gpkg_layers"],
        "sea": BUILD_INFO["sea"], "local_water_patches": BUILD_INFO.get("local_water_patches"),
        "built_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "params": {"shrink_m": SHRINK_M, "min_shrunk_px": 4, "rail_halfwidth_m": RAIL_HW,
                   "lane_halfwidth_m": LANE_HW, "halfwidth_cap_m": HW_CAP,
                   "clip_margin_m": CLIP_MARGIN_M, "rail_classes": sorted(RAIL_CLASSES),
                   "veg_perennial_landuse": sorted(VEG_PERENNIAL_LANDUSE),
                   "veg_annual_landuse_no_burn": sorted(VEG_ANNUAL_LANDUSE),
                   "veg_natural": sorted(VEG_NATURAL), "ndwi_veg_suppressor_thr": NDWI_THR,
                   "water_extra_sources": "landuse basin/reservoir/salt_pond + local_water_patches.geojson"},
        "cell_stats": {"n_buildings": n_bld, "n_shrunk": n_shr, "n_unshrunk": n_unshr,
                       "n_sea_polys": n_sea, "n_basin_polys": n_basin, "n_local_patches": n_patch,
                       "ndwi_available": ndwi_up is not None, **rstats},
    }
    save_npz(out, _compress=True, **{KEY: arr}, channels=np.array(CHANNELS_V2),
             meta_v2=json.dumps(meta_v2))
    cov = {c: round(float((arr[i] > 127).mean()), 3) for i, c in enumerate(CHANNELS_V2)}
    return "done", cov


BUILD_INFO = {}   # populated by main(); constant across cells


def load_layers_v2(gpkg: Path):
    names = ["roads", "rail", "waterways", "buildings", "water", "landuse", "natural_veg",
             "water_basin"]
    layers = {n: gpd.read_file(gpkg, layer=n, engine="pyogrio") for n in names}
    for n, g in layers.items():
        log.info("  %s: %d features", n, len(g))
    return layers


def manifest_cells(manifest=MANIFEST):
    with open(manifest) as f:
        return [r["name"] for r in csv.DictReader(f)]


def setup_logging():
    LOGFILE.parent.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for h in (logging.StreamHandler(), logging.FileHandler(LOGFILE)):
        h.setFormatter(fmt)
        root.addHandler(h)


def main():
    setup_logging()
    ap = argparse.ArgumentParser()
    ap.add_argument("--pbf", default=PBF_DEFAULT)
    ap.add_argument("--gpkg", default=GPKG_V2_DEFAULT)
    ap.add_argument("--pairs", default=str(PAIRS))
    ap.add_argument("--manifest", default=str(MANIFEST))
    ap.add_argument("--cells", default=None, help="comma list; default = all manifest cells")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    pairs = Path(a.pairs)

    build_cache_v2(Path(a.pbf), Path(a.gpkg))          # idempotent
    sea_prov = sea_polygons.stage(Path(a.gpkg))        # idempotent (the ONE download)
    sea = gpd.read_file(sea_polygons.OUT_GPKG, layer="sea", engine="pyogrio") \
        if sea_polygons.OUT_GPKG.exists() else None
    patches = None
    if LOCAL_WATER_PATCHES.exists():
        patches = gpd.read_file(LOCAL_WATER_PATCHES).to_crs("EPSG:3794")
        log.info("local water patches: %d feature(s) from %s", len(patches), LOCAL_WATER_PATCHES)

    log.info("loading v2 OSM layers from %s ...", a.gpkg)
    layers = load_layers_v2(Path(a.gpkg))
    BUILD_INFO.update({
        "builder_sha256": builder_sha256(),
        "pbf_mtime": datetime.fromtimestamp(Path(a.pbf).stat().st_mtime, timezone.utc).isoformat(timespec="seconds"),
        "gpkg": str(a.gpkg), "gpkg_layers": sorted(layers.keys()),
        "sea": sea_prov,
        "local_water_patches": {"path": str(LOCAL_WATER_PATCHES),
                                "n": 0 if patches is None else int(len(patches))},
    })
    log.info("BUILD_INFO: %s", json.dumps(BUILD_INFO))

    names = a.cells.split(",") if a.cells else manifest_cells(Path(a.manifest))
    log.info("building %d sidecar(s), workers=%d force=%s", len(names), a.workers, a.force)

    def _one(nm):
        try:
            return nm, *build_cell(nm, layers, sea, patches, a.force, pairs)
        except Exception as e:
            return nm, f"FAIL {repr(e)[:200]}", None

    counts = {}
    with ThreadPoolExecutor(max_workers=a.workers) as ex:
        futs = [ex.submit(_one, nm) for nm in names]
        for i, fut in enumerate(as_completed(futs)):
            nm, status, cov = fut.result()
            counts[status.split(" ")[0]] = counts.get(status.split(" ")[0], 0) + 1
            if status.startswith("FAIL"):
                log.warning("  %s: %s", nm, status)
            elif status == "done" and (counts["done"] <= 5 or counts["done"] % 50 == 0):
                log.info("  [%d/%d] %s coverage=%s", i + 1, len(names), nm, cov)
    log.info("SV2 BUILD DONE: %s", counts)


if __name__ == "__main__":
    main()
