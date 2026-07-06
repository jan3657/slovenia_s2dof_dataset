"""
data/slovenia/export_temporal_viewer.py
=======================================
Export COPIES for the temporal-stack alignment viewer (READ-ONLY on the corpus). For a curated set of
cells, render each lr_temporal frame (date-ordered) as RGB / NIR / false-color PNGs (per-frame
percentile stretch, NEAREST upsample to a common 1024-px grid so 10 m pixels stay blocky), a per-frame
non-clear mask overlay (from the stored valid/loose SCL masks), the DOF RGB and the osm_raster overlay
(already aligned — reused, not re-fetched), plus a per-cell metadata JSON (date/role/reg-method/NCC).

    source scripts/_env.sh && python -m data.slovenia.export_temporal_viewer
"""
from __future__ import annotations

import json
import logging
import sys
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from data.slovenia.temporal_config import METHOD_NAMES, QUALITY_COLS  # noqa: E402

log = logging.getLogger("export_temporal_viewer")
PAIRS = Path("data/sat_data/slovenia_corpus/pairs")
OUT = Path("reports/assets/temporal_viewer")
DISP = 1024
ROLE_NAME = {0: "burst-0 (main)", 1: "burst-1", 2: "burst-2", 3: "burst-3", 4: "burst-4", 5: "burst-5",
             6: "winter medoid", 7: "spring medoid", 8: "summer medoid", 9: "autumn medoid"}
OSM_COLORS = {  # channel -> RGBA tint
    "road_centerline": (255, 225, 77, 235), "road_corridor": (255, 200, 40, 120),
    "building": (127, 233, 255, 200), "water": (60, 140, 255, 180),
    "rail": (255, 123, 224, 230), "landuse": (120, 255, 150, 70)}

# curated: name -> editorial fusion-grade bucket (class/granule/ncc pulled from meta)
CURATED = {
    "maribor_08": "HIGH", "tail_water_03": "HIGH", "tail_crop_10": "HIGH",
    "tail_tree_13": "MID", "kamnik_01": "MID",
    "velenje_01": "POOR", "novagorica_00": "POOR",
    "kamnik_03": "NO-STACK",
}
CLASS_MAP = {"tree": "forest", "crop": "farmland", "water": "water", "bare": "karst-rock"}


def cls_of(m):
    return "urban" if m.get("group") == "urban" else CLASS_MAP.get(m.get("label"), m.get("label"))


def stretch(a, lo=2, hi=98):
    a = a.astype(np.float32)
    pl, ph = np.percentile(a, [lo, hi])
    if ph <= pl:
        ph = pl + 1.0
    return np.clip((a - pl) / (ph - pl), 0, 1)


def save_rgb(chw_idx, bands, path):
    """bands: [C,h,w] uint16 DN; chw_idx: 3 band indices → percentile-stretched RGB PNG @DISP (NEAREST)."""
    rgb = np.stack([stretch(bands[i]) for i in chw_idx], -1)  # [h,w,3]
    im = Image.fromarray((rgb * 255).astype(np.uint8)).resize((DISP, DISP), Image.NEAREST)
    im.save(path)


def save_nir(bands, idx, path):
    g = stretch(bands[idx])
    Image.fromarray((g * 255).astype(np.uint8)).resize((DISP, DISP), Image.NEAREST).save(path)


def save_mask(valid, loose, path):
    """non-clear overlay RGBA: clear→transparent, maybe(loose&~valid)→yellow, invalid(~loose)→red."""
    h, w = valid.shape
    rgba = np.zeros((h, w, 4), np.uint8)
    invalid = loose == 0
    maybe = (loose > 0) & (valid == 0)
    rgba[invalid] = (255, 60, 60, 150)
    rgba[maybe] = (255, 220, 60, 110)
    Image.fromarray(rgba, "RGBA").resize((DISP, DISP), Image.NEAREST).save(path)


def save_dof(hr, path):
    im = Image.fromarray((np.clip(hr, 0, 1).transpose(1, 2, 0) * 255).astype(np.uint8))
    im.resize((DISP, DISP), Image.BILINEAR).save(path)


def save_osm(osm, layers, path):
    h, w = osm.shape[1:]
    rgba = np.zeros((h, w, 4), np.float32)
    order = ["landuse", "road_corridor", "water", "building", "rail", "road_centerline"]  # paint back→front
    for name in order:
        if name not in layers:
            continue
        m = osm[layers.index(name)] > 0
        r, g, b, a = OSM_COLORS[name]
        af = (a / 255.0) * m
        for c, v in enumerate((r, g, b)):
            rgba[..., c] = rgba[..., c] * (1 - af) + v * af
        rgba[..., 3] = np.maximum(rgba[..., 3], a * m)
    Image.fromarray(rgba.astype(np.uint8), "RGBA").resize((DISP, DISP), Image.NEAREST).save(path)


def export_cell(name, grade):
    z = np.load(PAIRS / f"{name}.npz", allow_pickle=True)
    m = json.loads(str(z["meta"]))
    d = OUT / name
    d.mkdir(parents=True, exist_ok=True)
    cell_meta = {"cell": name, "class": cls_of(m), "granule": m.get("mgrs_tile") or m.get("granule"),
                 "grade": grade, "mean_frame_ncc": m.get("mean_frame_ncc"),
                 "main_scene_id": m.get("main_scene_id"), "reference_date": m.get("reference_date"),
                 "split": m.get("split"), "misreg_flag": m.get("misreg_flag"),
                 "no_stack": "lr_temporal" not in z.files, "frames": []}
    # reference layers (always)
    save_dof(z["hr_2.5"].astype(np.float32), d / "dof.png")
    if "osm_raster" in z.files:
        save_osm(z["osm_raster"], m.get("osm_layers", []), d / "osm.png")
        cell_meta["has_osm"] = True
    if cell_meta["no_stack"]:
        (d / "meta.json").write_text(json.dumps(cell_meta, indent=2))
        log.info("  %s: NO-STACK → DOF+OSM only", name)
        return cell_meta
    lt = z["lr_temporal"]; fv = z["lr_frame_valid"]; role = z["lr_frame_role"]
    meth = z["lr_frame_method"]; dates = z["lr_dates"]; days = z["lr_days_from_ref"]
    Q = z["lr_quality"]; sid = z["lr_scene_ids"]; vmask = z["lr_valid_mask"]
    lmask = z["lr_loose_mask"] if "lr_loose_mask" in z.files else vmask
    qi = {c: QUALITY_COLS.index(c) for c in ("ncc_score", "psr", "clear_frac", "shift_dy_s2px", "shift_dx_s2px")}
    # collect valid frames, order by date
    idx = [i for i in range(len(fv)) if fv[i]]
    idx.sort(key=lambda i: int(dates[i]))
    for j, i in enumerate(idx):
        bands = lt[i]  # [4,h,w] = B02,B03,B04,B08
        save_rgb([2, 1, 0], bands, d / f"f{j:02d}_rgb.png")    # B04,B03,B02
        save_nir(bands, 3, d / f"f{j:02d}_nir.png")            # B08
        save_rgb([3, 2, 1], bands, d / f"f{j:02d}_fc.png")     # B08,B04,B03 false-color
        save_mask(vmask[i], lmask[i], d / f"f{j:02d}_scl.png")
        dt = int(dates[i]); ds = f"{dt//10000}-{dt//100%100:02d}-{dt%100:02d}"
        cell_meta["frames"].append({
            "j": j, "slot": i, "date": ds, "days_from_ref": int(days[i]),
            "role": ROLE_NAME.get(int(role[i]), str(role[i])),
            "method": METHOD_NAMES.get(int(meth[i]), "?"),
            "ncc": round(float(Q[i, qi["ncc_score"]]), 3), "psr": round(float(Q[i, qi["psr"]]), 2),
            "clear_frac": round(float(Q[i, qi["clear_frac"]]), 3),
            "shift_s2px": [round(float(Q[i, qi["shift_dy_s2px"]]), 2), round(float(Q[i, qi["shift_dx_s2px"]]), 2)],
            "scene_id": str(sid[i])})
    (d / "meta.json").write_text(json.dumps(cell_meta, indent=2))
    log.info("  %s [%s %s %s]: %d frames, %d anchor-fallback", name, cell_meta["class"],
             cell_meta["granule"], grade, len(idx), sum(1 for fr in cell_meta["frames"] if fr["method"] == "anchor_fallback"))
    return cell_meta


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    OUT.mkdir(parents=True, exist_ok=True)
    cells = []
    for name, grade in CURATED.items():
        if not (PAIRS / f"{name}.npz").exists():
            log.warning("  %s: missing npz, skip", name); continue
        cells.append(export_cell(name, grade))
    payload = {"cells": cells, "disp": DISP, "s2_px": 128, "m_per_disp_px": 1280.0 / DISP}
    (OUT / "cells.json").write_text(json.dumps(payload, indent=2))
    # data.js: metadata inlined so the viewer opens from file:// (fetch of local JSON is blocked;
    # <script src> + Image.src are not). PNGs stay folder-referenced + lazy-loaded.
    (OUT / "data.js").write_text("window.DATA=" + json.dumps(payload) + ";")
    log.info("wrote %d cells → %s  (open temporal_viewer.html)", len(cells), OUT)


if __name__ == "__main__":
    main()
