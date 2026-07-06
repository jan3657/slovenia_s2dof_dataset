"""
data/structure/build_S.py — construct the explicit structure tensor S_core_v0 (oracle, MVO).
=============================================================================================
Builds S_core_v0 = [8, 512, 512] float32 at the Stage-A frame (2.5 m/px over bbox_core), aligned to
hr_2.5, from HR + OSM (oracle). Per-channel ranges [0,1]; thin channels dilated at 512² so they
survive the ×8 VAE/stem encode to 64². Vectors-only (D1: median footprint offset 0 m → fine for the
MVO ceiling). Versioned sidecars so a checkpoint always knows which S it trained on.

Channels (fixed order):
  0 building_occupancy  soft coverage (OSM polys, area-fraction)
  1 building_boundary   softened+dilated ridge
  2 road_corridor       buffered road surface (OSM highway, width by class)
  3 road_centerline     softened+dilated skeleton
  4 vegetation          RGB ExG veg-likelihood (sigmoid), ~0 under building/road  [MVO; FLAIR=Phase1]
  5 water               OSM water, ~0 under building/road
  6 bare_or_other       catch-all = 1-veg-water outside built/road, 0 under it
  7 confidence          vector-backed→high, image-only→mid, building w/o image-edge support→down

HARD RULES honored: no HR RGB/luminance/shadow/material leakage (veg is a class-likelihood, not
brightness); land-cover are INDEPENDENT sigmoids ~0 under building/road; NO roof/built land-cover
class; per-channel [0,1].

    source scripts/_env.sh
    python data/structure/build_S.py --cells domzale_00,celje_00   # subset
    python data/structure/build_S.py                                # all pairs (idempotent)
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import numpy as np
from PIL import Image, ImageDraw
from pyproj import Transformer
from scipy import ndimage

from data.slovenia.coregister_pairs import _lum, _grad

log = logging.getLogger("build_S")
T_4326_3794 = Transformer.from_crs("EPSG:4326", "EPSG:3794", always_xy=True)
PAIRS = Path("data/sat_data/slovenia_corpus/pairs")
OSM_CACHE = Path("reports/assets/align_viewer/osm")
VERSION = "S_core_v0"
CHANNELS = ["building_occupancy", "building_boundary", "road_corridor", "road_centerline",
            "vegetation", "water", "bare_or_other", "confidence"]
S = 512                  # Stage-A frame
HI = 2560                # 0.5 m working res over bbox_core (clean 5× to 512²)
GSD_HI = 0.5
# OSM highway → full corridor width (m); half is buffered each side of the centerline
ROAD_W = {"motorway": 24, "trunk": 18, "primary": 14, "secondary": 11, "tertiary": 9,
          "unclassified": 7, "residential": 7, "living_street": 6, "service": 4,
          "pedestrian": 5, "footway": 2, "path": 2, "track": 3, "cycleway": 2}
ROAD_W_DEFAULT = 7


def fetch_or_cache_osm(name, bbox_core):
    """Use the cached viewer GeoJSON if present, else Overpass (cache it). Returns list of
    (tags, [(lon,lat),...]) ways."""
    gj_path = OSM_CACHE / f"{name}.geojson"
    if gj_path.exists():
        gj = json.loads(gj_path.read_text())
        return [(f.get("properties", {}),
                 (f["geometry"]["coordinates"][0] if f["geometry"]["type"] == "Polygon"
                  else f["geometry"]["coordinates"]))
                for f in gj["features"]]
    from data.slovenia.export_align_viewer import fetch_overpass, osm_to_pixel_and_geojson
    oj = fetch_overpass(bbox_core)
    _, gj = osm_to_pixel_and_geojson(oj, bbox_core)          # also writes nothing; we cache here
    OSM_CACHE.mkdir(parents=True, exist_ok=True)
    gj_path.write_text(json.dumps(gj))
    time.sleep(2)                                            # polite Overpass pause
    return [(f.get("properties", {}),
             (f["geometry"]["coordinates"][0] if f["geometry"]["type"] == "Polygon"
              else f["geometry"]["coordinates"])) for f in gj["features"]]


def _to_px(coords, bbox, npx):
    minE, minN, maxE, maxN = bbox
    out = []
    for lon, lat in coords:
        x, y = T_4326_3794.transform(lon, lat)
        out.append(((x - minE) / (maxE - minE) * npx, (maxN - y) / (maxN - minN) * npx))
    return out


def _area_downsample(mask_hi):
    """2560² → 512² fractional coverage (exact 5×5 block mean)."""
    f = HI // S
    return mask_hi.reshape(S, f, S, f).mean((1, 3)).astype(np.float32)


def _soft_ridge(line_canvas_512, dilate_iter=3, sigma=2.0):
    """Binary 512² line raster → dilated + Gaussian-softened ridge in [0,1] (survives ×8 to 64²)."""
    d = ndimage.binary_dilation(line_canvas_512 > 0.5, iterations=dilate_iter).astype(np.float32)
    g = ndimage.gaussian_filter(d, sigma=sigma)
    return np.clip(g / (g.max() + 1e-6), 0, 1)


def build_one(name):
    z = np.load(PAIRS / f"{name}.npz", allow_pickle=True)
    if "hr_2.5" not in z.files:
        return None
    meta = json.loads(str(z["meta"])); bbox = meta["bbox_core"]
    hr = z["hr_2.5"].astype(np.float32)                      # [3,512,512] sRGB [0,1]
    ways = fetch_or_cache_osm(name, bbox)

    # ── rasterize OSM @0.5m (occupancy/corridor) and @512 (boundary/centerline) ──
    bfill_hi = Image.new("L", (HI, HI), 0); bdraw_hi = ImageDraw.Draw(bfill_hi)
    road_hi = Image.new("L", (HI, HI), 0); rdraw_hi = ImageDraw.Draw(road_hi)
    water_hi = Image.new("L", (HI, HI), 0); wdraw_hi = ImageDraw.Draw(water_hi)
    bbnd_512 = Image.new("L", (S, S), 0); bbnd_d = ImageDraw.Draw(bbnd_512)
    rcl_512 = Image.new("L", (S, S), 0); rcl_d = ImageDraw.Draw(rcl_512)
    for tags, coords in ways:
        if len(coords) < 2:
            continue
        if "building" in tags:
            p_hi = _to_px(coords, bbox, HI); p_lo = _to_px(coords, bbox, S)
            if len(p_hi) >= 3:
                bdraw_hi.polygon(p_hi, fill=255)
            bbnd_d.line(p_lo + [p_lo[0]], fill=255, width=1)
        elif "highway" in tags:
            w_m = ROAD_W.get(tags.get("highway"), ROAD_W_DEFAULT)
            p_hi = _to_px(coords, bbox, HI); p_lo = _to_px(coords, bbox, S)
            rdraw_hi.line(p_hi, fill=255, width=max(1, round(w_m / GSD_HI)))
            rcl_d.line(p_lo, fill=255, width=1)
        elif (tags.get("natural") == "water" or "water" in tags
              or tags.get("waterway") in ("riverbank", "dock")
              or tags.get("landuse") in ("reservoir", "basin")):
            p_hi = _to_px(coords, bbox, HI)
            if len(p_hi) >= 3:
                wdraw_hi.polygon(p_hi, fill=255)
        elif tags.get("waterway") in ("river", "stream", "canal", "ditch", "drain"):
            p_hi = _to_px(coords, bbox, HI)
            wdraw_hi.line(p_hi, fill=255, width=max(1, round(6 / GSD_HI)))

    occ = _area_downsample(np.asarray(bfill_hi, np.float32) / 255)         # ch0
    road_corr = _area_downsample(np.asarray(road_hi, np.float32) / 255)    # ch2
    water_lo = _area_downsample(np.asarray(water_hi, np.float32) / 255)
    bnd = _soft_ridge(np.asarray(bbnd_512, np.float32) / 255)              # ch1
    rcl = _soft_ridge(np.asarray(rcl_512, np.float32) / 255)               # ch3

    # ── land cover (independent sigmoids), ~0 under building/road ──
    built_road = np.clip(occ + road_corr, 0, 1)                            # ownership mask
    free = 1.0 - built_road
    R, G, B = hr[0], hr[1], hr[2]
    exg = 2.0 * G - R - B                                                   # excess-green veg index
    veg = 1.0 / (1.0 + np.exp(-(exg - 0.04) / 0.06))                       # → veg-likelihood [0,1]
    veg = (veg * free).astype(np.float32)                                  # ch4 (class identity, not brightness)
    water = (np.clip(water_lo, 0, 1) * free).astype(np.float32)           # ch5
    bare = np.clip(free - np.maximum(veg, water), 0, 1).astype(np.float32) # ch6 catch-all

    # ── confidence: vector-backed high, image-only mid, building w/o image edge support → down ──
    edge = _grad(_lum(hr)); edge = (edge - edge.min()) / (np.ptp(edge) + 1e-6)
    vec_struct = np.clip(np.maximum.reduce([occ, road_corr, water]), 0, 1)
    conf = 0.55 + 0.45 * vec_struct                                        # 0.55 image-only … 1.0 vector
    bmask = occ > 0.3
    edge_support = ndimage.gaussian_filter(edge, 1.0)
    conf[bmask] *= (0.6 + 0.4 * np.clip(edge_support[bmask] * 3, 0, 1))     # agreement on building pixels
    conf = np.clip(conf, 0, 1).astype(np.float32)

    Sten = np.stack([occ, bnd, road_corr, rcl, veg, water, bare, conf]).astype(np.float32)
    prov = {"version": VERSION, "channels": CHANNELS, "name": name, "frame": "hr_2.5 / bbox_core",
            "gsd_m": 2.5, "shape": list(Sten.shape), "source": "OSM(vectors-only)+ExG veg (MVO)",
            "veg_method": "RGB ExG sigmoid (FLAIR upgrade pending)", "n_ways": len(ways),
            "stats": {c: [round(float(Sten[i].min()), 3), round(float(Sten[i].mean()), 3),
                          round(float(Sten[i].max()), 3)] for i, c in enumerate(CHANNELS)}}
    out = PAIRS / f"{name}__{VERSION}.npz"
    np.savez_compressed(out, S=Sten, channels=np.array(CHANNELS), meta=json.dumps(prov))
    (PAIRS / f"{name}__{VERSION}.json").write_text(json.dumps(prov, indent=2))
    return Sten, prov


def visualize(name, Sten):
    """False-color sanity panel: [RGB= bldg/road/veg | boundary+centerline | water/bare/conf]."""
    out = Path("reports/assets/structure"); out.mkdir(parents=True, exist_ok=True)
    occ, bnd, road, rcl, veg, water, bare, conf = Sten
    a = np.stack([occ, road, veg], -1)                       # buildings R, roads G, veg B
    b = np.stack([bnd, rcl, np.zeros_like(bnd)], -1)         # boundary R, centerline G
    c = np.stack([water, bare, conf], -1)                    # water R, bare G, confidence B
    panel = np.concatenate([a, b, c], 1)
    Image.fromarray((np.clip(panel, 0, 1) * 255).astype(np.uint8)).resize((S * 3, S), Image.NEAREST) \
        .save(out / f"S_{name}.png")


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("--cells", default=None, help="comma list; default = all pairs")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--viz", type=int, default=4, help="how many to visualize")
    a = ap.parse_args()
    names = (a.cells.split(",") if a.cells else
             sorted(p.stem for p in PAIRS.glob("*.npz") if "__" not in p.stem))
    done = 0
    for i, n in enumerate(names):
        if not a.force and (PAIRS / f"{n}__{VERSION}.npz").exists():
            continue
        try:
            res = build_one(n)
            if res is None:
                continue
            Sten, prov = res
            if done < a.viz:
                visualize(n, Sten)
            done += 1
            log.info("[%d] %s  ways=%d  occ µ=%.3f road µ=%.3f veg µ=%.3f conf µ=%.3f",
                     done, n, prov["n_ways"], Sten[0].mean(), Sten[2].mean(), Sten[4].mean(), Sten[7].mean())
        except Exception as e:
            log.warning("  %s FAILED: %r", n, e)
    log.info("DONE: built %d %s sidecars → %s/<cell>__%s.npz", done, VERSION, PAIRS, VERSION)


if __name__ == "__main__":
    main()
