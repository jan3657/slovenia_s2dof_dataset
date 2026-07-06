"""
data/structure/check_alignment.py — D1 GATE: GURS/OSM-vector vs hr_2.5 alignment check.
=======================================================================================
Vectors-only S is fine for structure-adherence (a global offset cancels in dead-end/APLS), but a
misaligned oracle biases the REFERENCE-similarity ceiling (LPIPS/DISTS vs HR) low — and that ceiling
is the number this pivot turns on. So: rasterize OSM building footprints + road centerlines on the
512² hr_2.5 frame, measure the systematic footprint-edge ↔ image-edge offset (bounded NCC), and save
overlays. Verdict: tight (≲1 px = 2.5 m) → vectors-only OK for the ceiling; visible drift → image
snapping must be in before the G1/G2 gate.

    source scripts/_env.sh
    python data/structure/check_alignment.py
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # project root → import data.slovenia

import numpy as np
from PIL import Image, ImageDraw
from pyproj import Transformer

from data.slovenia.coregister_pairs import _lum, _grad, _ncc, _shift2d

T_4326_3794 = Transformer.from_crs("EPSG:4326", "EPSG:3794", always_xy=True)
PAIRS = Path("data/sat_data/slovenia_corpus/pairs")
OSM = Path("reports/assets/align_viewer/osm")
OUT = Path("reports/assets/structure"); OUT.mkdir(parents=True, exist_ok=True)
S = 512
GSD = 2.5
MAXR = 6          # ±6 px = ±15 m search


def _px(lon, lat, bbox):
    minE, minN, maxE, maxN = bbox
    x, y = T_4326_3794.transform(lon, lat)
    return ((x - minE) / (maxE - minE) * S, (maxN - y) / (maxN - minN) * S)


def rasterize(gj, bbox):
    """OSM → (building_fill, building_boundary, road_line) rasters at 512² over bbox_core."""
    bfill = Image.new("L", (S, S), 0); bbnd = Image.new("L", (S, S), 0); road = Image.new("L", (S, S), 0)
    df, db, dr = ImageDraw.Draw(bfill), ImageDraw.Draw(bbnd), ImageDraw.Draw(road)
    for f in gj["features"]:
        t = f.get("properties", {}); g = f["geometry"]
        coords = g["coordinates"][0] if g["type"] == "Polygon" else g["coordinates"]
        pts = [_px(c[0], c[1], bbox) for c in coords]
        if len(pts) < 2:
            continue
        if "building" in t:
            if len(pts) >= 3:
                df.polygon(pts, fill=255)
            db.line(pts + [pts[0]], fill=255, width=2)
        elif "highway" in t:
            dr.line(pts, fill=255, width=2)
    return (np.asarray(bfill, np.float32) / 255, np.asarray(bbnd, np.float32) / 255,
            np.asarray(road, np.float32) / 255)


def best_offset(ref_edge, mov_raster, maxr=MAXR):
    """Shift the vector raster to maximise NCC with the image edge map; bounded ±maxr px."""
    best = (-2.0, 0.0, 0.0)
    for dy in range(-maxr, maxr + 1):
        for dx in range(-maxr, maxr + 1):
            v = _ncc(ref_edge, _shift2d(mov_raster, dy, dx, order=1))
            if v > best[0]:
                best = (v, float(dy), float(dx))
    # peak-to-sidelobe: best vs best outside a 3-px disc
    return best


def overlay(hr, bfill, bbnd, road, off, name, ncc_pk):
    rgb = (np.clip(hr, 0, 1).transpose(1, 2, 0) * 255).astype(np.uint8)
    im = Image.fromarray(rgb).resize((S * 2, S * 2), Image.NEAREST)  # 2× for visibility
    d = ImageDraw.Draw(im, "RGBA")
    # draw building boundary (red) + roads (yellow) at ZERO shift (what vectors-only would use)
    ys, xs = np.where(bbnd > 0.5)
    for y, x in zip(ys[::1], xs[::1]):
        d.point((x * 2, y * 2), fill=(255, 60, 60, 255))
    ys, xs = np.where(road > 0.5)
    for y, x in zip(ys[::1], xs[::1]):
        d.point((x * 2, y * 2), fill=(255, 225, 60, 220))
    d.text((6, 6), f"{name}  offset=({off[1]*GSD:+.1f},{off[2]*GSD:+.1f})m  |off|={math.hypot(*off[1:])*GSD:.1f}m "
                   f"ncc={ncc_pk:.3f}  (red=OSM bldg, yellow=roads, ZERO-shift)", fill=(255, 255, 255, 255))
    im.save(OUT / f"align_check_{name}.png")


def main():
    import logging
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    log = logging.getLogger()
    tiles = sorted(p.stem for p in OSM.glob("*.geojson"))
    rows = []
    print(f"{'tile':16}{'n_bldg_px':>10}{'offset(dy,dx)m':>18}{'|off|m':>8}{'ncc':>7}")
    for t in tiles:
        npz = PAIRS / f"{t}.npz"
        if not npz.exists():
            continue
        z = np.load(npz, allow_pickle=True)
        if "hr_2.5" not in z.files:
            continue
        meta = json.loads(str(z["meta"])); bbox = meta["bbox_core"]
        hr = z["hr_2.5"].astype(np.float32)
        gj = json.loads((OSM / f"{t}.geojson").read_text())
        bfill, bbnd, road = rasterize(gj, bbox)
        nb = int((bbnd > 0.5).sum())
        if nb < 50:                                  # skip tiles with ~no buildings (rural)
            continue
        edge = _grad(_lum(hr))                       # image gradient magnitude (zero-mean unit-std)
        pk, dy, dx = best_offset(edge, bbnd)         # align building boundary to image edges
        offm = math.hypot(dy, dx) * GSD
        rows.append((t, offm, dy * GSD, dx * GSD, pk))
        overlay(hr, bfill, bbnd, road, (pk, dy, dx), t, pk)
        print(f"{t:16}{nb:10d}{f'({dy*GSD:+.1f},{dx*GSD:+.1f})':>18}{offm:8.1f}{pk:7.3f}")
    if rows:
        offs = sorted(r[1] for r in rows)
        med = offs[len(offs) // 2]
        print(f"\nmedian |offset| over {len(rows)} building tiles = {med:.1f} m ({med/GSD:.2f} px @2.5m)")
        verdict = ("TIGHT (<2.5m=1px): vectors-only is enough for the reference-similarity ceiling."
                   if med < 2.5 else
                   "BORDERLINE (2.5-5m): vectors-only OK for structure-adherence; consider snapping for the ceiling."
                   if med < 5.0 else
                   "DRIFT (>5m=2px): image-snapping REQUIRED before the G1/G2 reference-similarity gate.")
        print("VERDICT:", verdict)
        print("overlays →", OUT)


if __name__ == "__main__":
    main()
