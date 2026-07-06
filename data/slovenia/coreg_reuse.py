"""
data/slovenia/coreg_reuse.py  —  apply the cached per-granule anchor to NEW cells (no network)
==============================================================================================
The S2→DOF anchor offset is sensor/orbit GEOMETRY, not season/date — already solved per granule for the
existing corpus and stored in anchor_<g>.coreg.json. For new cells in those granules we REUSE that shift
via coregister_pairs.apply_and_write: identical pipeline to the existing 128, ZERO network (no leaf-off
reads → no proxy hang), and byte-consistent grading. Cells whose granule has NO cached anchor are
reported to overnight/coreg_no_anchor.json (run a real anchor pass for those granules).

MUST run BEFORE enrich_temporal: apply_and_write rebuilds the npz from lr/hr (+coreg+pyramid) and would
otherwise wipe lr_temporal / osm_raster. Order is build → coreg_reuse → temporal → osm.

    source scripts/_env.sh && python -m data.slovenia.coreg_reuse --cells nat_u_074_073
"""
from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path

import numpy as np

from data.slovenia.coregister_pairs import load_pair, apply_and_write, mgrs_tile, grade_levels

LEVELS = [0.5, 1.25, 2.5, 5.0]
log = logging.getLogger("coreg_reuse")


def main(args):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    pairs = Path(args.pairs)
    t3 = pairs.parent / "overnight" / "task3_calibration.json"
    hard = json.loads(t3.read_text()).get("hardened_residual_by_granule", {}) if t3.exists() else {}

    names = args.cells.split(",") if args.cells else \
        [p.stem for p in sorted(pairs.glob("*.npz"))
         if not p.stem.startswith("anchor_") and not p.stem.endswith("__S_core_v0")]

    done = skipped = failed = 0
    no_anchor: dict[str, list[str]] = {}
    for nm in names:
        path = pairs / f"{nm}.npz"
        if not path.exists():
            continue
        z, meta = load_pair(path)
        if meta.get("coreg_mode") == "anchor" and not args.force:
            skipped += 1; continue
        tile = meta.get("mgrs_tile") or mgrs_tile(meta.get("s2_scene_id", nm))
        aj = pairs / f"anchor_{tile}.coreg.json"
        if not aj.exists():
            no_anchor.setdefault(tile, []).append(nm); continue
        a = json.loads(aj.read_text())
        locked = bool(a.get("locked"))
        shift_m = tuple(a["shift_m"])
        residual_m = float(a["residual_m"])
        peak = float(a.get("anchor_peak") or 0.0)
        chan = a.get("anchor_channel", "vis")
        method = "anchor" if locked else "anchor_rejected"
        extra = {"coreg_mode": "anchor", "anchor_scene_id": a.get("anchor_scene_id"),
                 "anchor_date": a.get("anchor_date"), "anchor_channel": chan,
                 "anchor_psr": a.get("anchor_psr"), "anchor_peak": a.get("anchor_peak"),
                 "anchor_locked": locked, "granule": tile, "residual_model": "psr_calibrated_v1",
                 "anchor_curvature": a.get("anchor_curvature"),
                 "anchor_vis_shift_m": a.get("vis_shift_m"), "anchor_nir_shift_m": a.get("nir_shift_m"),
                 "anchor_vis_nir_agreement_m": a.get("vis_nir_agreement_m"), "anchor_reused": True}
        try:
            meta2, _, _, _ = apply_and_write(path, z, meta, shift_m, residual_m, peak, method, chan,
                                             10.0, LEVELS, not locked, extra_meta=extra, schema=3)
        except Exception as e:
            log.warning("  %s: FAILED %s", nm, repr(e)[:160]); failed += 1; continue
        # apply_and_write already wrote the sidecar = schema-3 meta; add the overnight-style QC fields
        sc = path.with_suffix(".json")
        base = json.loads(sc.read_text())
        rh = hard.get(tile)
        if rh is not None:
            _g, trusted = grade_levels(rh, LEVELS)
            base["residual_m_hardened"] = rh; base["trusted_scales_hardened"] = trusted
        base["misreg_flag"] = False; base["quarantine"] = False; base["quarantine_reason"] = None
        sc.write_text(json.dumps(base, indent=2))
        done += 1
        if done % 25 == 0:
            log.info("  coreg-reuse progress: applied=%d", done)
    log.info("COREG-REUSE done: applied=%d skipped(already)=%d failed=%d", done, skipped, failed)
    if no_anchor:
        outp = pairs.parent / "overnight" / "coreg_no_anchor.json"
        outp.write_text(json.dumps(no_anchor, indent=2))
        log.warning("granules with NO cached anchor (need a real anchor pass): %s  → %s",
                    {t: len(v) for t, v in no_anchor.items()}, outp)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--pairs", default="data/sat_data/slovenia_corpus/pairs")
    p.add_argument("--cells", default=None, help="comma list (default: all uncoregistered)")
    p.add_argument("--force", action="store_true", help="re-apply even if already anchor-coregistered")
    main(p.parse_args())
