"""
data/slovenia/recover_dof_date.py
=================================
Stage 0 of the multi-temporal build (Q2): recover a per-cell DOF/CAS *reference date* so the burst
window can be centred on the aerial acquisition rather than on "clearest summer".

Tiered precision (every in-country cell is guaranteed at least the floor):
  exact_date       — a real per-sheet flight date (needs a local CAS table; none bundled yet)
  campaign_window  — CAS cycle YEAR known → centre on the summer campaign (mid-July)
  year_fallback    — FLOOR: default DOF year + campaign centre (matches the existing cas_fallback_2024)
  missing          — only if a cell cannot be mapped at all → should be ~0; nonzero ⇒ CAS-mapping bug

This script is READ-ONLY w.r.t. the corpus: it never rewrites pairs/<cell>.npz or their sidecars. It
writes overnight/dof_dates.json. The recovered date is consumed (and written into meta) later by
enrich_temporal.py.

It also runs a METADATA-ONLY re-pick-vs-legacy check on the smoke cells: find the nearest-clear S2
acquisition to the reference date (no pixel download) and compare it to the legacy summer main
(meta.s2_scene_id). Rationale: CAS is a summer campaign and the legacy lr_coreg is already the clearest
summer frame, so without day-level dates the "date-aligned main" collapses to ~the legacy frame.

    source scripts/_env.sh && python -m data.slovenia.recover_dof_date          # all cells + smoke compare
    source scripts/_env.sh && python -m data.slovenia.recover_dof_date --no-compare
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

# robust import whether launched as a module or a script
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from data.slovenia.build_pair import STAC, WMS, DOF_LAYER, _reproject_bbox  # noqa: E402
from data.slovenia.coregister_pairs import mgrs_tile                        # noqa: E402
from data.slovenia.temporal_config import TemporalConfig                    # noqa: E402

log = logging.getLogger("recover_dof_date")
SKIP_SUFFIXES = ("__S_core_v0",)          # don't treat the S-core target sidecars as cells


# ── corpus cell loading (from the sidecar meta — authoritative) ──────────────
def load_cells(pairs_dir: Path):
    cells = []
    for jp in sorted(pairs_dir.glob("*.json")):
        stem = jp.stem
        if stem.startswith("anchor_") or any(stem.endswith(s) for s in SKIP_SUFFIXES):
            continue
        m = json.loads(jp.read_text())
        if "bbox_read" not in m:           # not a pair sidecar
            continue
        bc = m["bbox_core"]
        cells.append({
            "name": m["name"], "bbox_read": m["bbox_read"],
            "center_e": (bc[0] + bc[2]) / 2.0, "center_n": (bc[1] + bc[3]) / 2.0,
            "mgrs_tile": m.get("mgrs_tile") or m.get("granule"),
            "legacy_main_scene_id": m.get("s2_scene_id"),
            "legacy_main_datetime": m.get("s2_datetime"),
        })
    return cells


# ── GURS WMS probe (provenance: confirm whether any temporal/date info is exposed) ───────────────────
def probe_gurs_wms(timeout=60) -> dict:
    import re
    import requests
    try:
        r = requests.get(WMS, params={"service": "WMS", "version": "1.3.0",
                                       "request": "GetCapabilities"}, timeout=timeout)
        txt = r.text
        names = re.findall(r"<Name>([^<]+)</Name>", txt)
        has_time = "<Dimension" in txt and "time" in txt.lower()
        return {"http_status": r.status_code, "layers": names, "has_time_dimension": has_time,
                "note": "DOF5 is a static national mosaic; no per-location date / time dimension exposed"
                        if not has_time else "time dimension present — investigate"}
    except Exception as e:
        return {"http_status": None, "error": repr(e)[:200]}


# ── CAS / DOF reference-date recovery ────────────────────────────────────────
def _load_cas_table(path):
    if not path:
        return None
    p = Path(path)
    return json.loads(p.read_text()) if p.exists() else None


def recover_one(cell: dict, cfg: TemporalConfig, cas_table) -> dict:
    """Return {reference_date(YYYY-MM-DD), reference_date_precision, cas_cycle, dof_date_source}."""
    name = cell["name"]
    # Tier 1/2 — local CAS table (pluggable; not bundled). Accept either a per-cell date or per-cell year.
    if cas_table and name in cas_table:
        rec = cas_table[name]
        if rec.get("date"):
            return {"reference_date": rec["date"], "reference_date_precision": "exact_date",
                    "cas_cycle": rec.get("cycle"), "dof_date_source": "cas_table:date"}
        if rec.get("year"):
            mm, dd = cfg.campaign_center_md
            return {"reference_date": f"{int(rec['year']):04d}-{mm:02d}-{dd:02d}",
                    "reference_date_precision": "campaign_window",
                    "cas_cycle": rec.get("cycle") or str(rec["year"]),
                    "dof_date_source": "cas_table:year+campaign_center"}
    # Tier 3 — FLOOR. Every in-country cell reaches at least here.
    if cell.get("center_e") is None:
        return {"reference_date": None, "reference_date_precision": "missing",
                "cas_cycle": None, "dof_date_source": "unmappable"}
    mm, dd = cfg.campaign_center_md
    return {"reference_date": f"{cfg.default_dof_year:04d}-{mm:02d}-{dd:02d}",
            "reference_date_precision": "year_fallback",
            "cas_cycle": f"fallback_{cfg.default_dof_year}",
            "dof_date_source": "default_year+campaign_center"}


# ── metadata-only re-pick vs legacy summer main ──────────────────────────────
def _parse_dt(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")).date() if s else None


def repick_nearest_clear(cell: dict, ref_date: date, cfg: TemporalConfig) -> dict:
    """STAC metadata search (NO pixel download): nearest-clear acquisition to ref_date in this granule."""
    from pystac_client import Client
    tile = cell["mgrs_tile"]
    b4326 = _reproject_bbox(cell["bbox_read"], "EPSG:4326")
    win = f"{(ref_date - timedelta(days=180)).isoformat()}/{(ref_date + timedelta(days=180)).isoformat()}"
    items = list(Client.open(STAC).search(
        collections=["sentinel-2-l2a"], bbox=list(b4326), datetime=win,
        query={"eo:cloud_cover": {"lt": cfg.repick_cloud_lt}}, max_items=80).items())
    items = [it for it in items if tile and f"_{tile}_" in it.id]
    if not items:
        return {"error": "no clear candidates in ±180 d", "n_candidates": 0}
    def key(it):
        d = _parse_dt(it.properties["datetime"])
        return (abs((d - ref_date).days), it.properties.get("eo:cloud_cover", 99), it.id)
    best = min(items, key=key)
    bd = _parse_dt(best.properties["datetime"])
    return {"scene_id": best.id, "date": bd.isoformat(), "cloud_pct": best.properties.get("eo:cloud_cover"),
            "days_from_ref": (bd - ref_date).days, "n_candidates": len(items)}


def classify_repick(cell: dict, repick: dict, cfg: TemporalConfig) -> dict:
    if repick.get("error"):
        return {"verdict": "no_candidates", **repick}
    legacy_id = cell.get("legacy_main_scene_id")
    legacy_d = _parse_dt(cell.get("legacy_main_datetime"))
    repick_d = _parse_dt(repick["date"] + "T00:00:00")
    if repick["scene_id"] == legacy_id:
        verdict = "same"
    elif legacy_d is not None and abs((repick_d - legacy_d).days) <= cfg.revisit_days:
        verdict = "adjacent"
    else:
        verdict = "different"
    return {"verdict": verdict, "legacy_scene_id": legacy_id,
            "legacy_date": legacy_d.isoformat() if legacy_d else None,
            "repick_scene_id": repick["scene_id"], "repick_date": repick["date"],
            "delta_days_vs_legacy": (repick_d - legacy_d).days if legacy_d else None,
            "n_candidates": repick["n_candidates"]}


# ── orchestration ────────────────────────────────────────────────────────────
def main(args):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    cfg = TemporalConfig()
    pairs = Path(args.pairs)
    cells = load_cells(pairs)
    if args.cells:
        want = set(args.cells.split(","))
        cells = [c for c in cells if c["name"] in want]
    log.info("loaded %d corpus cells from %s", len(cells), pairs)

    probe = probe_gurs_wms()
    log.info("GURS WMS probe: status=%s layers=%s time_dim=%s",
             probe.get("http_status"), probe.get("layers"), probe.get("has_time_dimension"))

    cas_table = _load_cas_table(cfg.cas_table_path)
    records, dist = {}, {"exact_date": 0, "campaign_window": 0, "year_fallback": 0, "missing": 0}
    for c in cells:
        rec = recover_one(c, cfg, cas_table)
        rec.update({"name": c["name"], "mgrs_tile": c["mgrs_tile"],
                    "legacy_main_scene_id": c["legacy_main_scene_id"],
                    "legacy_main_datetime": c["legacy_main_datetime"]})
        records[c["name"]] = rec
        dist[rec["reference_date_precision"]] = dist.get(rec["reference_date_precision"], 0) + 1

    # ── re-pick-vs-legacy on the smoke cells (metadata only) ──
    compare = {}
    if not args.no_compare:
        smoke = [c for c in cells if c["name"] in set(args.compare.split(","))]
        for c in smoke:
            ref = date.fromisoformat(records[c["name"]]["reference_date"])
            try:
                rp = repick_nearest_clear(c, ref, cfg)
                compare[c["name"]] = classify_repick(c, rp, cfg)
            except Exception as e:
                compare[c["name"]] = {"verdict": "error", "error": repr(e)[:200]}

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"config": {"default_dof_year": cfg.default_dof_year,
                                          "campaign_center_md": cfg.campaign_center_md,
                                          "cas_table_path": cfg.cas_table_path},
                               "gurs_wms_probe": probe, "distribution": dist,
                               "repick_vs_legacy": compare, "cells": records}, indent=2))

    # ── report ──
    print("\n================ DOF/CAS reference-date precision distribution ================")
    print(f"  cells total       : {len(cells)}")
    print(f"  exact_date        : {dist['exact_date']}")
    print(f"  campaign_window   : {dist['campaign_window']}")
    print(f"  year_fallback     : {dist['year_fallback']}   (floor)")
    print(f"  missing           : {dist['missing']}   (expect 0; nonzero ⇒ CAS-mapping coverage bug)")
    print(f"  GURS WMS date info: {probe.get('note') or probe.get('error')}")
    if compare:
        print("\n---------------- re-pick (nearest-clear to ref_date) vs legacy summer main ----------------")
        for nm, cmp in compare.items():
            if cmp.get("verdict") in ("error", "no_candidates"):
                print(f"  {nm:16s} {cmp['verdict']}: {cmp.get('error','')}")
            else:
                print(f"  {nm:16s} verdict={cmp['verdict']:9s} legacy={cmp['legacy_scene_id']} "
                      f"({cmp['legacy_date']})  repick={cmp['repick_scene_id']} ({cmp['repick_date']})  "
                      f"Δ={cmp['delta_days_vs_legacy']}d  n_cand={cmp['n_candidates']}")
    print(f"\nwrote {out}")
    print("STOP POINT: review the distribution + re-pick verdicts before any temporal downloads.")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--pairs", default="data/sat_data/slovenia_corpus/pairs")
    p.add_argument("--out", default="data/sat_data/slovenia_corpus/overnight/dof_dates.json")
    p.add_argument("--cells", default=None, help="comma list to restrict recovery (default: all)")
    p.add_argument("--compare", default="ljubljana_00,tail_tree_00", help="smoke cells for re-pick check")
    p.add_argument("--no-compare", action="store_true", help="skip the metadata-only re-pick check")
    main(p.parse_args())
