"""
data/slovenia/make_manifest.py  —  STEP 5 of the national corpus build (spec §9)
================================================================================
Read the per-pair JSON sidecars in the corpus dir → one-row-per-pair manifest (CSV + parquet if
pyarrow present) with all metadata + grade, a QC summary, and a contact-sheet preview.

GRADE: a pair is `fidelity` if its granule anchor locked (trusted_scales nonempty), else
`conditioning`. Per the calibration, 2.5 m is treated as EARNED fidelity and **1.25 m as
PROVISIONAL** — the manifest splits trusted_scales into earned (≥2.5 m) vs provisional (1.25 m)
so 1.25 m is flagged, not asserted.

    source scripts/_env.sh
    python data/slovenia/make_manifest.py
"""
from __future__ import annotations

import argparse
import csv
import json
import logging
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

log = logging.getLogger(__name__)
PROVISIONAL_SCALE = 1.25     # earned fidelity = >=2.5 m; 1.25 m flagged provisional

COLS = ["name", "group", "label", "dom_class", "center_e", "center_n",
        "wc_built", "wc_tree", "wc_crop", "wc_water", "wc_bare",
        "mgrs_tile", "s2_scene_id", "s2_datetime", "cloud_pct", "s2_coverage",
        "dof_date", "date_match_path", "coreg_mode", "coreg_method",
        "anchor_scene_id", "anchor_date", "anchor_channel", "anchor_psr", "anchor_curvature",
        "anchor_vis_shift_m", "anchor_nir_shift_m", "anchor_vis_nir_agreement_m",
        "shift_m", "residual_m", "residual_px", "trusted_scales",
        "scales_fidelity_earned", "scales_provisional", "grade", "schema_version",
        "quarantine", "quarantine_reason", "misreg_flag", "split", "own_psr", "own_shift_m",
        "own_vs_anchor_m", "residual_m_hardened", "trusted_scales_hardened",
        # ── v4 multi-temporal stack (None until enrich_temporal.py runs) ──
        "temporal_schema", "ablation_mode", "reference_date", "reference_date_precision",
        "cas_cycle_year", "main_scene_id", "main_source", "n_frames_valid", "n_burst_valid",
        "n_seasonal_valid", "mean_frame_ncc", "n_anchor_fallback", "osm_rasterized"]


def row_from_meta(m):
    ts = m.get("trusted_scales") or []
    earned = [s for s in ts if s >= 2.5]
    provis = [s for s in ts if s == PROVISIONAL_SCALE]
    return {
        "name": m.get("name"), "group": m.get("group"), "label": m.get("label"),
        "dom_class": m.get("dom_class"), "center_e": (m.get("bbox_core") or [None])[0],
        "center_n": (m.get("bbox_core") or [None, None])[1],
        "wc_built": m.get("wc_built"), "wc_tree": m.get("wc_tree"), "wc_crop": m.get("wc_crop"),
        "wc_water": m.get("wc_water"), "wc_bare": m.get("wc_bare"),
        "mgrs_tile": m.get("mgrs_tile") or m.get("granule"), "s2_scene_id": m.get("s2_scene_id"),
        "s2_datetime": (m.get("s2_datetime") or "")[:10], "cloud_pct": m.get("cloud_pct"),
        "s2_coverage": m.get("s2_coverage"), "dof_date": m.get("dof_date"),
        "date_match_path": m.get("date_match_path"), "coreg_mode": m.get("coreg_mode"),
        "coreg_method": m.get("coreg_method"), "anchor_scene_id": m.get("anchor_scene_id"),
        "anchor_date": m.get("anchor_date"), "anchor_channel": m.get("anchor_channel"),
        "anchor_psr": m.get("anchor_psr"), "anchor_curvature": m.get("anchor_curvature"),
        "anchor_vis_shift_m": m.get("anchor_vis_shift_m"), "anchor_nir_shift_m": m.get("anchor_nir_shift_m"),
        "anchor_vis_nir_agreement_m": m.get("anchor_vis_nir_agreement_m"),
        "shift_m": m.get("shift_m"), "residual_m": m.get("residual_m"),
        "residual_px": m.get("residual_px"), "trusted_scales": ts,
        "scales_fidelity_earned": earned, "scales_provisional": provis,
        "grade": "fidelity" if earned else "conditioning", "schema_version": m.get("schema_version"),
        # additive overnight fields (None if the overnight pass hasn't run)
        "quarantine": m.get("quarantine"), "quarantine_reason": m.get("quarantine_reason"),
        "misreg_flag": m.get("misreg_flag"), "split": m.get("split"),
        "own_psr": m.get("own_psr"), "own_shift_m": m.get("own_shift_m"),
        "own_vs_anchor_m": m.get("own_vs_anchor_m"),
        "residual_m_hardened": m.get("residual_m_hardened"),
        "trusted_scales_hardened": m.get("trusted_scales_hardened"),
        # ── v4 multi-temporal stack ──
        "temporal_schema": m.get("temporal_schema"), "ablation_mode": m.get("ablation_mode"),
        "reference_date": m.get("reference_date"),
        "reference_date_precision": m.get("reference_date_precision"),
        "cas_cycle_year": m.get("cas_cycle_year"), "main_scene_id": m.get("main_scene_id"),
        "main_source": m.get("main_source"), "n_frames_valid": m.get("n_frames_valid"),
        "n_burst_valid": m.get("n_burst_valid"), "n_seasonal_valid": m.get("n_seasonal_valid"),
        "mean_frame_ncc": m.get("mean_frame_ncc"), "n_anchor_fallback": m.get("n_anchor_fallback"),
        "osm_rasterized": bool(m.get("osm_layers")),
    }


def contact_sheet(pairs_dir, rows, out_png, cols=6, thumb=150):
    sample = rows[:min(len(rows), cols * 5)]
    if not sample:
        return
    n = len(sample); ncol = min(cols, n); nrow = (n + ncol - 1) // ncol
    canvas = Image.new("RGB", (ncol * (thumb + 4), nrow * (thumb + 18)), (18, 18, 22))
    d = ImageDraw.Draw(canvas)
    for i, r in enumerate(sample):
        p = Path(pairs_dir) / f"{r['name']}.npz"
        if not p.exists():
            continue
        z = np.load(p, allow_pickle=True)
        hr = z["hr"].astype(np.float32)
        im = Image.fromarray((np.clip(hr, 0, 1).transpose(1, 2, 0) * 255).astype(np.uint8)).resize(
            (thumb, thumb), Image.LANCZOS)
        x, y = (i % ncol) * (thumb + 4), (i // ncol) * (thumb + 18)
        canvas.paste(im, (x, y + 14))
        col = (120, 230, 140) if r["grade"] == "fidelity" else (230, 200, 120)
        d.text((x + 2, y + 2), f"{r['name'][:20]} {r['grade'][:4]}", fill=col)
    Path(out_png).parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_png)
    log.info("contact sheet: %s (%d tiles)", out_png, n)


def main(args):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    pdir = Path(args.pairs)
    metas = [json.loads(Path(j).read_text()) for j in sorted(pdir.glob("*.json"))
             if "coreg" not in Path(j).name and "anchor_" not in Path(j).name
             and not Path(j).stem.endswith("__S_core_v0")]
    metas = [m for m in metas if m.get("name")]
    rows = [row_from_meta(m) for m in metas]
    if not rows:
        log.warning("no pairs found under %s", pdir); return

    out = Path(args.out); out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=COLS); w.writeheader()
        for r in rows:
            w.writerow({k: (json.dumps(v) if isinstance(v, list) else v) for k, v in r.items()})
    try:
        import pyarrow as pa, pyarrow.parquet as pq
        pq.write_table(pa.Table.from_pylist([{k: (json.dumps(v) if isinstance(v, list) else v)
                                              for k, v in r.items()} for r in rows]),
                       str(out.with_suffix(".parquet")))
        log.info("wrote %s + .parquet", out)
    except Exception as e:
        log.info("wrote %s (parquet skipped: %s)", out, repr(e)[:80])

    # ── QC summary ───────────────────────────────────────────────────────────
    n = len(rows)
    grp = Counter(r["group"] for r in rows)
    grade = Counter(r["grade"] for r in rows)
    dpath = Counter(r["date_match_path"] for r in rows)
    per_gran = defaultdict(lambda: {"cells": 0, "psr": None, "locked": None})
    for r in rows:
        g = per_gran[r["mgrs_tile"]]; g["cells"] += 1
        g["psr"] = r["anchor_psr"]; g["locked"] = bool(r["scales_fidelity_earned"])
    clouds = [r["cloud_pct"] for r in rows if r["cloud_pct"] is not None]
    cov = [r["s2_coverage"] for r in rows if r["s2_coverage"] is not None]
    print("\n================= CORPUS QC SUMMARY =================")
    print(f"pairs: {n}   urban={grp.get('urban',0)} tail={grp.get('tail',0)}")
    print(f"grade: fidelity={grade.get('fidelity',0)}  conditioning={grade.get('conditioning',0)}"
          f"  ({100*grade.get('fidelity',0)/n:.0f}% fidelity)")
    print(f"date-match path: {dict(dpath)}")
    # ── fidelity vs conditioning BROKEN DOWN BY LAND-COVER CLASS ─────────────
    CLASS_MAP = {"tree": "forest", "crop": "farmland", "water": "water", "bare": "karst-rock"}
    def cls_of(r):
        return "urban" if r["group"] == "urban" else CLASS_MAP.get(r["label"], r["label"])
    by_cls = defaultdict(lambda: Counter())
    for r in rows:
        by_cls[cls_of(r)][r["grade"]] += 1
    print(f"\nfidelity vs conditioning BY land-cover class:")
    print(f"  {'class':12}{'n':>5}{'fidelity':>10}{'conditioning':>14}{'%fid':>7}")
    for c in ("urban", "forest", "farmland", "water", "karst-rock"):
        if c not in by_cls:
            continue
        cc = by_cls[c]; tot = sum(cc.values()); fid = cc.get("fidelity", 0)
        print(f"  {c:12}{tot:5d}{fid:10d}{cc.get('conditioning',0):14d}{100*fid/tot:6.0f}%")
    if clouds:
        print(f"cloud%%: min={min(clouds):.1f} med={np.median(clouds):.1f} max={max(clouds):.1f}")
    if cov:
        print(f"S2 coverage: min={min(cov):.3f} med={np.median(cov):.3f} (full-margin granule check)")
    print(f"\nper-granule anchor (coverage + PSR + fidelity-availability):")
    print(f"  {'tile':8}{'cells':>6}{'anchorPSR':>11}{'fidelity?':>11}")
    nfid_gran = 0
    for t, g in sorted(per_gran.items(), key=lambda kv: -kv[1]["cells"]):
        nfid_gran += 1 if g["locked"] else 0
        print(f"  {str(t):8}{g['cells']:6d}{(g['psr'] if g['psr'] is not None else float('nan')):11.2f}"
              f"{('YES' if g['locked'] else 'no'):>11}")
    print(f"granule fidelity coverage: {nfid_gran}/{len(per_gran)} granules locked")
    print("NOTE: trusted_scales 2.5/5.0 m = EARNED fidelity; 1.25 m = PROVISIONAL (scales_provisional).")

    contact_sheet(pdir, rows, args.contact)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--pairs", default="data/sat_data/slovenia_corpus/pairs")
    p.add_argument("--out", default="data/sat_data/slovenia_corpus/manifest.csv")
    p.add_argument("--contact", default="reports/assets/slovenia_corpus_contact.png")
    main(p.parse_args())
