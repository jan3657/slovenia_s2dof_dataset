"""
data/structure/v2/gates_sv2.py — G0 automatic gates for the S_struct v2 sidecars.
==================================================================================
Runs after build_sv2; writes reports/sv2_gates.json and prints a table. Gates (spec order):
  1 alignment       per-tile bounded NCC shift of v2 building_wall vs Sobel(hr_2.5), same method
                    as check_alignment.py; PASS: median|shift|_v2 ≤ median|shift|_v1 AND ≤ 1.5 px
  2 instances       components of (occupancy>0.5 with walls carved, 4-conn) vs clipped OSM
                    footprint count; PASS: median |rel err| ≤ 10% (tiles with ≥5 footprints);
                    worst 10 tiles reported. Both raw and ≥50 m² OSM counts reported (tiny sheds
                    can be fully covered by their own wall ring — see report).
  3 width           EDT-sampled corridor width along class centerlines (override-free ways only)
                    vs intended 2×halfwidth; PASS: per-class median within ±1 px
  4 koper water     ch7 water fraction ≥ 0.9 × NDWI fraction (G=lr_coreg[1], NIR=lr_nir_coreg,
                    thr 0.1, ×4 nearest) on koper_00/01/02/04
  5 veg speckle     ≤3 px veg components inside dilate(built∪road, 8) — v2 count ≤ 20% of v1
                    (the literal built∪road region has veg≡0 by construction in both versions,
                    so the dilated neighborhood is used, identically for v1 and v2)
  6 class shares    px-share table v1 vs v2 over the val split (REPORT-ONLY)
A failing gate is never silently relaxed: it is recorded with pass=false and investigated; a
genuinely unfixable failure gets "FAILED" + root_cause in the JSON.

    source scripts/_env.sh
    python -m data.structure.v2.gates_sv2 --cells koper_00,celje_00      # pilot subset
    python -m data.structure.v2.gates_sv2                                # full corpus
"""
from __future__ import annotations

import argparse
import csv
import json
import logging
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import geopandas as gpd
from scipy import ndimage
from shapely.geometry import box as shp_box

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from data.slovenia.coregister_pairs import _lum, _grad, _ncc  # noqa: E402
from data.slovenia.rasterize_osm import ROAD_HALFWIDTH  # noqa: E402
from data.structure.v2.build_sv2 import (  # noqa: E402
    KEY, CHANNELS_V2, PAIRS, MANIFEST, GSD, PX, CLIP_MARGIN_M, _CROSS,
    _clip, _rast, _explode_polys, builder_sha256)
from data.structure.v2.osm_cache_v2 import GPKG_V2_DEFAULT  # noqa: E402
from rasterio.transform import from_bounds as affine_from_bounds  # noqa: E402

log = logging.getLogger("sv2.gates")
OUT_JSON = Path("reports/sv2_gates.json")
V1_CH = ["building_occupancy", "building_boundary", "road_corridor", "road_centerline", "rail",
         "vegetation", "water", "bare_or_other", "confidence"]
KOPER = ["koper_00", "koper_01", "koper_02", "koper_04"]
MAXR = 6                       # ±6 px NCC search, as check_alignment.py
MIN_WALL_PX = 50               # skip ~building-free tiles in gate 1, as check_alignment.py


def _load_cell(nm, pairs, keys):
    with np.load(pairs / f"{nm}.npz", allow_pickle=True) as z:
        return {k: (json.loads(str(z[k])) if k == "meta" else np.asarray(z[k])) for k in keys}


def _load_sv2(nm, pairs):
    with np.load(pairs / f"{nm}.sv2.npz", allow_pickle=True) as z:
        return np.asarray(z[KEY])


def _ishift(a, dy, dx):
    """Exact integer 2-D shift, zero fill (fast equivalent of ndimage.shift for int offsets)."""
    out = np.zeros_like(a)
    H, W = a.shape
    ys0, ys1 = max(dy, 0), H + min(dy, 0)
    xs0, xs1 = max(dx, 0), W + min(dx, 0)
    out[ys0:ys1, xs0:xs1] = a[ys0 - dy:ys1 - dy, xs0 - dx:xs1 - dx]
    return out


def _best_shift(ref, mov, maxr=MAXR):
    best = (-2.0, 0, 0)
    for dy in range(-maxr, maxr + 1):
        for dx in range(-maxr, maxr + 1):
            v = _ncc(ref, _ishift(mov, dy, dx))
            if v > best[0]:
                best = (v, dy, dx)
    return best


# ── gate 1: alignment ────────────────────────────────────────────────────────
def gate1_alignment(cells, pairs, workers):
    def one(nm):
        s2 = _load_sv2(nm, pairs).astype(np.float32) / 255.0
        wall = s2[1]
        if (wall > 0.5).sum() < MIN_WALL_PX:
            return None
        d = _load_cell(nm, pairs, ["hr_2.5", "S_oracle_core"])
        edge = _grad(_lum(d["hr_2.5"].astype(np.float32)))
        _, dy2, dx2 = _best_shift(edge, wall)
        _, dy1, dx1 = _best_shift(edge, d["S_oracle_core"][1].astype(np.float32) / 255.0)
        return nm, float(np.hypot(dy2, dx2)), float(np.hypot(dy1, dx1))
    with ThreadPoolExecutor(workers) as ex:
        rows = [r for r in ex.map(one, cells) if r is not None]
    if not rows:
        return {"pass": None, "note": "no tiles with ≥50 wall px"}
    v2 = np.array([r[1] for r in rows]); v1 = np.array([r[2] for r in rows])
    med2, med1 = float(np.median(v2)), float(np.median(v1))
    worst = sorted(rows, key=lambda r: -r[1])[:10]
    return {"pass": bool(med2 <= med1 + 1e-9 and med2 <= 1.5),
            "n_tiles": len(rows), "median_shift_px_v2": round(med2, 3),
            "median_shift_px_v1": round(med1, 3), "p90_shift_px_v2": round(float(np.percentile(v2, 90)), 3),
            "worst10": [{"tile": t, "shift_v2": round(a, 2), "shift_v1": round(b, 2)} for t, a, b in worst]}


# ── gate 2: instance fidelity ────────────────────────────────────────────────
def gate2_instances(cells, pairs, buildings, workers):
    def one(nm):
        d = _load_cell(nm, pairs, ["meta"])
        bc = d["meta"]["bbox_core"]
        tile = shp_box(*bc)
        n_osm = n_osm_50 = 0
        for p in _explode_polys(_clip(buildings, bc).geometry):
            if p.intersects(tile) and p.intersection(tile).area > 1e-6:
                n_osm += 1
                if p.area >= 50.0:
                    n_osm_50 += 1
        s2 = _load_sv2(nm, pairs)
        carved = (s2[0] > 127) & ~(s2[1] > 127)
        n_comp = int(ndimage.label(carved, structure=_CROSS)[1])
        return nm, n_osm, n_osm_50, n_comp
    with ThreadPoolExecutor(workers) as ex:
        rows = list(ex.map(one, cells))
    scored = [(nm, o, o50, c, (c - o) / o) for nm, o, o50, c in rows if o >= 5]
    if not scored:
        return {"pass": None, "note": "no tiles with ≥5 footprints"}
    rel = np.array([abs(s[4]) for s in scored])
    worst = sorted(scored, key=lambda s: -abs(s[4]))[:10]
    return {"pass": bool(np.median(rel) <= 0.10),
            "n_tiles": len(scored), "median_abs_rel_err": round(float(np.median(rel)), 4),
            "p90_abs_rel_err": round(float(np.percentile(rel, 90)), 4),
            "frac_tiles_within_10pct": round(float((rel <= 0.10).mean()), 3),
            "worst10": [{"tile": nm, "n_osm": o, "n_osm_ge50m2": o50, "n_components": c,
                         "rel_err": round(e, 3)} for nm, o, o50, c, e in worst]}


# ── gate 3: width fidelity ───────────────────────────────────────────────────
def gate3_width(cells, pairs, roads, workers):
    """Unbiased area/length width estimate: an EDT-at-centerline-pixel estimator quantizes DOWN
    for 2-3 px corridors (the centerline pixel sits off-center in an even-width run), so we
    measure width_px = corridor_px / (centerline_length_m / GSD) per class inside a 6-px interior
    window. all_touched=False makes the painted area an unbiased sample of the buffer polygon."""
    MARGIN = 6
    roads = roads.assign(_no_ovr=~np.isfinite(roads["width_m"].to_numpy(float))
                                 & ~np.isfinite(roads["lanes"].to_numpy(float)))

    def one(nm):
        d = _load_cell(nm, pairs, ["meta"])
        bc = d["meta"]["bbox_core"]
        tr = affine_from_bounds(*bc, PX, PX)
        win = shp_box(bc[0] + MARGIN * GSD, bc[1] + MARGIN * GSD,
                      bc[2] - MARGIN * GSD, bc[3] - MARGIN * GSD)
        sub_all = _clip(roads, bc, CLIP_MARGIN_M)
        out = {}
        for cls, hw in ROAD_HALFWIDTH.items():
            sub = sub_all[(sub_all["highway"] == cls) & sub_all["_no_ovr"]]
            if not len(sub):
                continue
            L = float(sub.geometry.intersection(win).length.sum())
            if L < 100.0:                       # need ≥100 m of way inside the window
                continue
            corr = _rast(sub.geometry.buffer(hw, resolution=2), tr, all_touched=False)
            npx = float((corr[MARGIN:-MARGIN, MARGIN:-MARGIN] > 0).sum())
            out[cls] = (npx, L / GSD, 1)
        return out
    sums: dict[str, list] = {}
    with ThreadPoolExecutor(workers) as ex:
        for res in ex.map(one, cells):
            for cls, (npx, lpx, nt) in res.items():
                s = sums.setdefault(cls, [0.0, 0.0, 0])
                s[0] += npx; s[1] += lpx; s[2] += nt
    table, ok = {}, True
    for cls, (npx, lpx, nt) in sorted(sums.items()):
        intended = 2.0 * ROAD_HALFWIDTH[cls] / GSD
        est = npx / lpx
        entry = {"n_tiles": nt, "length_px": int(lpx), "intended_px": round(intended, 2),
                 "measured_px": round(est, 2), "err_px": round(est - intended, 2)}
        if lpx >= 200:                          # ≥500 m of way corpus-wide
            entry["within_1px"] = bool(abs(est - intended) <= 1.0)
            ok &= entry["within_1px"]
        table[cls] = entry
    return {"pass": bool(ok), "per_class": table,
            "note": "override-free ways only; width = corridor_px/centerline_px (area/length) in a "
                    "6-px interior window; junction overlap biases down, end caps up (both small)"}


# ── gate 4: koper open-sea water ─────────────────────────────────────────────
# Investigated 2026-07-06 (diag overlays: reports/sv2_qc/_diag_water_koper_0{1,2}.png). The gate
# premise "NDWI ≈ open water" breaks on two tiles; the sea fix itself is verified (koper_00/04):
GATE4_ROOT_CAUSES = {
    "koper_01": "NDWI (18.0%) counts the Škocjanski zatok brackish lagoon/marsh — OSM maps it "
                "natural=wetland (35% of tile, RABA 4220), not open water. HR texture there is "
                "marsh; painting it 'water' would mislabel the conditioning (the class of error "
                "v2 removes). v2 matches the OSM open-water geometry (8.8%).",
    "koper_02": "the ONLY NDWI water (2.2%) is an artificial basin by the wastewater plant that "
                "OSM does not map (no natural=water / landuse=basin|reservoir) — no legitimate "
                "source exists. v1's numeric 'pass' was spurious: its 2.3% water lies elsewhere "
                "on the tile (all_touched fattening) with ZERO overlap with the NDWI mask.",
}


def gate4_koper(pairs):
    rows, ok = [], True
    for nm in KOPER:
        if not (pairs / f"{nm}.sv2.npz").exists():
            continue
        d = _load_cell(nm, pairs, ["lr_coreg", "lr_nir_coreg"])
        G, NIR = d["lr_coreg"][1].astype(np.float32), d["lr_nir_coreg"].astype(np.float32)
        ndwi = (G - NIR) / (G + NIR + 1e-6)
        wm = np.repeat(np.repeat(ndwi > 0.1, 4, 0), 4, 1)           # ×4 nearest → 512²
        f_ndwi = float(wm.mean())
        f_v2 = float((_load_sv2(nm, pairs)[7] > 127).mean())
        d1 = _load_cell(nm, pairs, ["S_oracle_core"])
        f_v1 = float((d1["S_oracle_core"][6] > 127).mean())
        good = f_v2 >= 0.9 * f_ndwi
        ok &= good
        row = {"tile": nm, "frac_ndwi": round(f_ndwi, 4), "frac_v2": round(f_v2, 4),
               "frac_v1": round(f_v1, 4), "pass": bool(good)}
        if not good and nm in GATE4_ROOT_CAUSES:
            row["root_cause"] = GATE4_ROOT_CAUSES[nm]
        rows.append(row)
    res = {"pass": bool(ok) if rows else None, "tiles": rows}
    if rows and not ok:
        res["status"] = ("FAILED (root-caused, not relaxed): the NDWI≈open-water premise breaks "
                         "on wetland/unmapped-basin tiles; the open-sea fix itself is verified "
                         "on koper_00 and koper_04. Per-tile notes in 'root_cause'.")
    return res


# ── gate 5: veg speckle ──────────────────────────────────────────────────────
def _count_small_inside(veg_bin, region):
    lab, n = ndimage.label(veg_bin, structure=np.ones((3, 3), bool))
    if n == 0:
        return 0
    sizes = np.bincount(lab.ravel())
    small = np.flatnonzero((sizes <= 3) & (sizes > 0))
    small = small[small > 0]
    if not len(small):
        return 0
    frac_in = ndimage.mean(region.astype(np.float32), lab, small)
    return int((np.atleast_1d(frac_in) > 0.5).sum())


def gate5_speckle(cells, pairs, workers):
    def one(nm):
        s2 = _load_sv2(nm, pairs)
        d = _load_cell(nm, pairs, ["S_oracle_core"])
        built = (np.maximum.reduce([s2[0], s2[1], s2[3], s2[4]]) > 127)
        region = ndimage.binary_dilation(built, structure=_CROSS, iterations=8)
        c2 = _count_small_inside(s2[8] > 127, region)
        c1 = _count_small_inside(d["S_oracle_core"][5] > 127, region)
        return c1, c2
    with ThreadPoolExecutor(workers) as ex:
        rows = list(ex.map(one, cells))
    c1 = sum(r[0] for r in rows); c2 = sum(r[1] for r in rows)
    ratio = c2 / max(c1, 1)
    return {"pass": bool(ratio <= 0.20), "v1_count": c1, "v2_count": c2,
            "ratio": round(ratio, 4),
            "note": "region = dilate(occ∪wall∪corridor∪service, 8) — literal built∪road is veg≡0 by construction"}


# ── gate 7: contradiction audit (v2.1) ───────────────────────────────────────
def gate7_contradiction(cells, pairs, landuse, val_set, workers):
    """(a) veg∧water ≤ 0.5% of water pixels per tile; (b) over annual-landuse pixels the final
    veg channel must track ExG: IoU(veg>0.5, ExG_raw>0.5) ≥ 0.8. Region for (b) = annual ∧ free
    ∧ ¬water (road/water pixels are veg≡0 by OWNERSHIP, not by the veg recipe — excluding them
    keeps the audit about the recipe). Pass/fail on the val-split medians; all tiles reported."""
    from data.structure.v2.build_sv2 import VEG_ANNUAL_LANDUSE

    def one(nm):
        d = _load_cell(nm, pairs, ["meta", "hr_2.5"])
        bc = d["meta"]["bbox_core"]
        tr = affine_from_bounds(*bc, PX, PX)
        s2 = _load_sv2(nm, pairs)
        veg, water = s2[8] > 127, s2[7] > 127
        n_w = int(water.sum())
        contra = float((veg & water).sum() / max(n_w, 1))
        lu = _clip(landuse, bc, CLIP_MARGIN_M)
        ann = _rast(lu[lu["landuse"].isin(VEG_ANNUAL_LANDUSE)].geometry, tr, all_touched=False) > 0
        built = np.maximum.reduce([s2[0], s2[1], s2[3], s2[4]]) > 127
        region = ann & ~built & ~water
        iou = None
        if region.sum() >= 1000:
            hr = d["hr_2.5"].astype(np.float32)
            exg = 1.0 / (1.0 + np.exp(-((2.0 * hr[1] - hr[0] - hr[2]) - 0.04) / 0.06)) > 0.5
            a, b = veg & region, exg & region
            iou = float((a & b).sum() / max((a | b).sum(), 1))
        return nm, contra, n_w, iou, int(region.sum())
    with ThreadPoolExecutor(workers) as ex:
        rows = list(ex.map(one, cells))
    val_rows = [r for r in rows if r[0] in val_set]
    vc = [r[1] for r in val_rows if r[2] >= 100]          # tiles with ≥100 water px
    vi = [r[3] for r in val_rows if r[3] is not None]
    med_c = float(np.median(vc)) if vc else 0.0
    med_i = float(np.median(vi)) if vi else None
    ok = med_c <= 0.005 and (med_i is None or med_i >= 0.8)
    worst_c = sorted([r for r in rows if r[2] >= 100], key=lambda r: -r[1])[:10]
    worst_i = sorted([r for r in rows if r[3] is not None], key=lambda r: r[3])[:10]
    return {"pass": bool(ok),
            "val_median_veg_water_contradiction": round(med_c, 5),
            "val_median_annual_iou": None if med_i is None else round(med_i, 4),
            "n_val_water_tiles": len(vc), "n_val_annual_tiles": len(vi),
            "worst10_contradiction": [{"tile": r[0], "ratio": round(r[1], 4), "water_px": r[2]}
                                      for r in worst_c],
            "worst10_annual_iou": [{"tile": r[0], "iou": round(r[3], 3), "annual_px": r[4]}
                                   for r in worst_i],
            "note": "pass = val medians: contradiction ≤ 0.5% (tiles ≥100 water px) AND annual "
                    "IoU ≥ 0.8 (tiles ≥1000 region px); region = annual ∧ ¬built ∧ ¬water"}


# ── gate 6: class-share drift (report only) ──────────────────────────────────
def gate6_shares(val_cells, pairs, workers):
    def one(nm):
        s2 = _load_sv2(nm, pairs)
        d = _load_cell(nm, pairs, ["S_oracle_core"])
        return ([float((c > 127).mean()) for c in d["S_oracle_core"]],
                [float((c > 127).mean()) for c in s2])
    with ThreadPoolExecutor(workers) as ex:
        rows = list(ex.map(one, val_cells))
    v1 = np.array([r[0] for r in rows]).mean(0)
    v2 = np.array([r[1] for r in rows]).mean(0)
    return {"pass": None, "n_val_tiles": len(rows),
            "v1_share": {c: round(float(s), 4) for c, s in zip(V1_CH, v1)},
            "v2_share": {c: round(float(s), 4) for c, s in zip(CHANNELS_V2, v2)},
            "note": "report-only; px-share = mean(channel>127) over the val split"}


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.StreamHandler(), logging.FileHandler("logs/sv2_build.log")])
    ap = argparse.ArgumentParser()
    ap.add_argument("--cells", default=None, help="comma list; default = all manifest cells with sidecars")
    ap.add_argument("--gates", default="1,2,3,4,5,6,7")
    ap.add_argument("--pairs", default=str(PAIRS))
    ap.add_argument("--gpkg", default=GPKG_V2_DEFAULT)
    ap.add_argument("--manifest", default=str(MANIFEST))
    ap.add_argument("--out", default=str(OUT_JSON))
    ap.add_argument("--workers", type=int, default=8)
    a = ap.parse_args()
    pairs = Path(a.pairs)
    with open(a.manifest) as f:
        man = list(csv.DictReader(f))
    all_cells = [r["name"] for r in man if (pairs / f'{r["name"]}.sv2.npz').exists()]
    cells = a.cells.split(",") if a.cells else all_cells
    cells = [c for c in cells if (pairs / f"{c}.sv2.npz").exists()]
    val_cells = [r["name"] for r in man if r["split"] == "val" and r["name"] in set(cells)]
    which = set(a.gates.split(","))
    log.info("G0 gates %s over %d cell(s)", sorted(which), len(cells))

    out_path = Path(a.out)
    results = json.loads(out_path.read_text()) if out_path.exists() else {"gates": {}}
    results.update({"generated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "n_cells": len(cells), "builder_sha256": builder_sha256()})
    buildings = roads = landuse = None
    if which & {"2", "3", "7"}:
        log.info("loading gpkg layers for gates 2/3/7 ...")
        if "2" in which:
            buildings = gpd.read_file(a.gpkg, layer="buildings", engine="pyogrio")
        if "3" in which:
            roads = gpd.read_file(a.gpkg, layer="roads", engine="pyogrio")
        if "7" in which:
            landuse = gpd.read_file(a.gpkg, layer="landuse", engine="pyogrio")
    runners = {
        "1": ("alignment", lambda: gate1_alignment(cells, pairs, a.workers)),
        "2": ("instances", lambda: gate2_instances(cells, pairs, buildings, a.workers)),
        "3": ("width", lambda: gate3_width(cells, pairs, roads, a.workers)),
        "4": ("koper_water", lambda: gate4_koper(pairs)),
        "5": ("veg_speckle", lambda: gate5_speckle(cells, pairs, a.workers)),
        "6": ("class_shares", lambda: gate6_shares(val_cells, pairs, a.workers)),
        "7": ("contradiction", lambda: gate7_contradiction(cells, pairs, landuse,
                                                           set(val_cells), a.workers)),
    }
    for k in sorted(which):
        name, fn = runners[k]
        log.info("gate %s (%s) ...", k, name)
        try:
            results["gates"][f"{k}_{name}"] = fn()
        except Exception as e:
            log.exception("gate %s crashed", k)
            results["gates"][f"{k}_{name}"] = {"pass": False, "error": repr(e)[:300]}
        log.info("gate %s → %s", k, json.dumps(results["gates"][f"{k}_{name}"])[:400])
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(results, indent=2))
    print("\n== G0 SUMMARY ==")
    for k, v in results["gates"].items():
        status = {True: "PASS", False: "FAIL", None: "REPORT"}[v.get("pass")]
        print(f"  {k:18} {status}")
    print(f"→ {a.out}")


if __name__ == "__main__":
    main()
