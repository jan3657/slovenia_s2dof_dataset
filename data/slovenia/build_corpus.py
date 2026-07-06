"""
data/slovenia/build_corpus.py  —  STEP 3-4 of the national corpus build (spec §9)
=================================================================================
Resumable, batchable per-cell pair builder driven by select_aois.py's AOI manifest. For each cell:
  1. choose the covering MGRS granule by FULL-MARGIN coverage (try covering tiles in cloud order,
     read S2, keep the first with ~full valid coverage over the cell) — implements the 33TVL/33TVM
     seam lesson operationally (a seam-edge granule has nodata over the cell → skipped).
  2. DOF-date match: GURS exposes no per-sheet acquisition-date field via WMS (verified §9), so
     FALL BACK to the recent CAS-cycle leaf-on window and record date_match_path="cas_fallback".
  3. fetch DOF5 @0.5 m + the chosen leaf-on training S2 over bbox+margin; save a schema-2 npz with
     WorldCover class/scores + chosen granule + date-match path. Coregistration/grading is the
     SEPARATE anchor pass (coregister_pairs.py --anchor-window), which fills schema-3 fields.

Idempotent: skips cells whose npz exists unless --force. Margins intact (non-destructive).

    source scripts/_env.sh
    python data/slovenia/build_corpus.py                         # all cells (resumable)
    python data/slovenia/build_corpus.py --limit 30 --groups urban,tail
"""
from __future__ import annotations

import argparse
import csv
import json
import logging
from pathlib import Path

import numpy as np
import rasterio
from rasterio.transform import from_bounds as affine_from_bounds

from data.slovenia.build_pair import (WMS, DOF_LAYER, STAC, MASTER_CRS, SCHEMA_VERSION,
                                      fetch_dof, _reproject_bbox, _read_s2_item)
from data.slovenia.coregister_pairs import mgrs_tile
from data.slovenia.npz_io import save_npz

log = logging.getLogger(__name__)


def covering_s2(bbox_read, s2_px, window, cloud_lt):
    """Pick the S2 scene whose granule covers the cell with FULL valid margin. Returns
    (bands, meta, tile, valid_frac) for the best-covered, lowest-cloud scene, or None."""
    from pystac_client import Client
    b4326 = _reproject_bbox(bbox_read, "EPSG:4326")
    items = list(Client.open(STAC).search(collections=["sentinel-2-l2a"], bbox=list(b4326),
                 datetime=window, query={"eo:cloud_cover": {"lt": cloud_lt}}, max_items=60).items())
    if not items:
        return None
    # group by granule, keep the lowest-cloud item per tile, then try tiles in cloud order
    by_tile = {}
    for it in items:
        t = mgrs_tile(it.id)
        if t not in by_tile or it.properties["eo:cloud_cover"] < by_tile[t].properties["eo:cloud_cover"]:
            by_tile[t] = it
    best = None
    for t, it in sorted(by_tile.items(), key=lambda kv: kv[1].properties["eo:cloud_cover"]):
        bands, meta = _read_s2_item(it, bbox_read, s2_px, with_nir=True)
        rgb = np.stack([bands[c] for c in ("red", "green", "blue")])
        valid = float((rgb.sum(0) > 0).mean())          # nodata (tile edge) reads as 0
        cand = (bands, meta, t, valid)
        if best is None or valid > best[3]:
            best = cand
        if valid >= 0.999:                                # full coverage → accept this granule
            return cand
    return best                                            # none full → best available (flagged)


def build_cell(row, args):
    half = args.size_m / 2.0
    ce, cn = float(row["center_e"]), float(row["center_n"])
    bbox_core = [ce - half, cn - half, ce + half, cn + half]
    m = args.margin_s2px * 10.0
    bbox_read = [bbox_core[0] - m, bbox_core[1] - m, bbox_core[2] + m, bbox_core[3] + m]
    read_m = args.size_m + 2 * m
    s2_px = round(read_m / 10.0); hr_px = round(read_m / args.hr_gsd)

    cov = covering_s2(bbox_read, s2_px, args.leafon_window, args.cloud_lt)
    if cov is None:
        log.warning("  %s: no leaf-on S2 in window → SKIP", row["name"]); return None
    bands, s2meta, tile, valid = cov
    if valid < args.min_valid:
        log.warning("  %s: best S2 coverage %.2f < %.2f (all granules seam/cloud) → SKIP",
                    row["name"], valid, args.min_valid); return None
    lr = np.stack([bands[b] for b in ("red", "green", "blue")]).astype(np.float32)
    nir = bands.get("nir")
    hr = fetch_dof(bbox_read, hr_px).astype(np.float32) / 255.0

    meta = {
        "schema_version": SCHEMA_VERSION, "name": row["name"], "crs": MASTER_CRS,
        "group": row["group"], "label": row["label"], "dom_class": row.get("dom_class"),
        "wc_built": float(row.get("built", 0)), "wc_tree": float(row.get("tree", 0)),
        "wc_crop": float(row.get("crop", 0)), "wc_water": float(row.get("water", 0)),
        "wc_bare": float(row.get("bare", 0)),
        "bbox_core": bbox_core, "bbox_read": bbox_read, "size_m": args.size_m,
        "margin_s2px": args.margin_s2px, "s2_gsd": 10.0, "dof_gsd": args.hr_gsd,
        "s2_transform": list(affine_from_bounds(*bbox_read, s2_px, s2_px)),
        "dof_transform": list(affine_from_bounds(*bbox_read, hr_px, hr_px)),
        "mgrs_tile": tile, "s2_coverage": round(valid, 4),
        "s2_scene_id": s2meta["s2_scene_id"], "s2_datetime": s2meta["s2_datetime"],
        "cloud_pct": s2meta["cloud_pct"],
        "dof_date": None, "date_match_path": args.date_path,    # CAS fallback (no GURS date field)
        "coreg_applied": False, "coreg_mode": None, "shift_m": [0.0, 0.0],
        "residual_m": None, "residual_px": None, "trusted_scales": None,
        "harmonization": "S2=reflectance, DOF=8bit sRGB — radiometric gap UNRESOLVED (v1)",
    }
    out = Path(args.out); out.mkdir(parents=True, exist_ok=True)
    save = {"lr": lr, "hr": hr, "meta": json.dumps(meta)}
    if nir is not None:
        save["lr_nir"] = np.asarray(nir, np.float32)
    save_npz(out / f"{row['name']}.npz", **save)
    (out / f"{row['name']}.json").write_text(json.dumps(meta, indent=2))
    log.info("  %s: tile=%s cov=%.3f cloud=%.1f%% date=%s lr%s hr%s", row["name"], tile, valid,
             s2meta["cloud_pct"], s2meta["s2_datetime"][:10], lr.shape, hr.shape)
    return row["name"]


def main(args):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    rows = list(csv.DictReader(open(args.manifest)))
    groups = set(args.groups.split(",")) if args.groups else None
    if groups:
        rows = [r for r in rows if r["group"] in groups]
    if args.cells:
        want = set(args.cells.split(",")); rows = [r for r in rows if r["name"] in want]
    if args.shard:
        k, nsh = (int(x) for x in args.shard.split("/"))
        rows = rows[k::nsh]
        log.info("shard %d/%d → %d cells", k, nsh, len(rows))
    out = Path(args.out)
    todo = [r for r in rows if args.force or not (out / f"{r['name']}.npz").exists()]
    if args.limit:
        todo = todo[:args.limit]
    log.info("corpus build: %d cell(s) to build (of %d in manifest); out=%s", len(todo), len(rows), out)
    built = skipped = 0
    for i, r in enumerate(todo):
        log.info("[%d/%d] %s (%s/%s)", i + 1, len(todo), r["name"], r["group"], r["label"])
        try:
            if build_cell(r, args):
                built += 1
            else:
                skipped += 1
        except Exception as e:
            log.warning("  %s: build FAILED (%s)", r["name"], repr(e)[:160]); skipped += 1
    log.info("DONE: built=%d skipped=%d. Next: coregister_pairs.py %s --anchor-window <leaf-off>",
             built, skipped, out)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--manifest", default="data/sat_data/slovenia_corpus/aoi_manifest.csv")
    p.add_argument("--out", default="data/sat_data/slovenia_corpus/pairs")
    p.add_argument("--groups", default=None, help="comma list filter e.g. 'urban,tail'")
    p.add_argument("--cells", default=None, help="comma list of cell names (subset)")
    p.add_argument("--limit", type=int, default=0, help="cap #cells this run (0=all)")
    p.add_argument("--shard", default=None, help="'k/n' process every n-th cell (parallel builds)")
    p.add_argument("--leafon-window", dest="leafon_window", default="2024-05-01/2024-09-30")
    p.add_argument("--date-path", default="cas_fallback_2024")
    p.add_argument("--cloud-lt", dest="cloud_lt", type=float, default=15.0)
    p.add_argument("--min-valid", type=float, default=0.98, help="min S2 valid coverage to accept a cell")
    p.add_argument("--size_m", type=float, default=1280.0)
    p.add_argument("--margin_s2px", type=int, default=4)
    p.add_argument("--hr_gsd", type=float, default=0.5)
    p.add_argument("--force", action="store_true")
    main(p.parse_args())
