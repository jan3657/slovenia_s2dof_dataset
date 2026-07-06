"""
data/structure/v2/audit_basins.py — decision-15 close-out audit (READ-ONLY, report-only).
==========================================================================================
Lists every basin-class feature (landuse ∈ {basin, reservoir, salt_pond}) that intersects one of
the 730 tile footprints, with its basin=* subtag (from the PBF other_tags — the v2 gpkg kept only
the landuse column) and its per-feature NDWI water fraction (S2 lr_coreg G / lr_nir_coreg NIR,
thr 0.1, ×4 nearest, sampled over the feature's pixels in every tile it touches).

Rationale: detention/infiltration basins are dry most of the year — burning them as water would
repeat the farmland failure mode. This audit changes NOTHING (no rebuild, no threshold change);
if a train/val tile contains a dry-subtype basin it is recorded in DATASET_CARD_SV2.md as a known
contradiction.

    source scripts/_env.sh
    python -m data.structure.v2.audit_basins        # → reports/sv2_basin_audit.json + table
"""
from __future__ import annotations

import csv
import json
import logging
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import geopandas as gpd
from rasterio.features import rasterize
from rasterio.transform import from_bounds as affine_from_bounds

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from data.structure.v2.build_sv2 import PAIRS, MANIFEST, PX, NDWI_THR  # noqa: E402
from data.structure.v2.osm_cache_v2 import PBF_DEFAULT  # noqa: E402

log = logging.getLogger("sv2.audit_basins")
OUT = Path("reports/sv2_basin_audit.json")
BASIN_CLASSES = ("basin", "reservoir", "salt_pond")
DRY_SUBTYPES = {"detention", "dry_detention", "infiltration"}
_RE_TAG = {k: re.compile(rf'"{k}"=>"([^"]*)"') for k in ("basin", "name", "water")}


def _tag(s, key):
    if not isinstance(s, str):
        return None
    m = _RE_TAG[key].search(s)
    return m.group(1) if m else None


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.StreamHandler(), logging.FileHandler("logs/sv2_build.log")])
    where = "landuse IN " + str(BASIN_CLASSES)
    g = gpd.read_file(PBF_DEFAULT, layer="multipolygons", where=where,
                      columns=["osm_id", "osm_way_id", "landuse", "other_tags"], engine="pyogrio")
    g = g[g.geometry.notna() & ~g.geometry.is_empty].to_crs("EPSG:3794")
    g["basin_subtag"] = g["other_tags"].map(lambda s: _tag(s, "basin"))
    g["osm_name"] = g["other_tags"].map(lambda s: _tag(s, "name"))
    g["oid"] = g["osm_id"].fillna(g["osm_way_id"])
    log.info("basin-class features nationally: %d (subtags: %s)", len(g),
             g["basin_subtag"].value_counts(dropna=False).to_dict())

    with open(MANIFEST) as f:
        man = list(csv.DictReader(f))

    sidx = g.sindex
    rows = {}
    for r in man:
        with np.load(PAIRS / f"{r['name']}.npz", allow_pickle=True) as z:
            bc = json.loads(str(z["meta"]))["bbox_core"]
        hits = g.iloc[sidx.query(gpd.GeoSeries([__import__("shapely").geometry.box(*bc)]).iloc[0],
                                 predicate="intersects")]
        if not len(hits):
            continue
        tr = affine_from_bounds(*bc, PX, PX)
        ndwi = None
        with np.load(PAIRS / f"{r['name']}.npz", allow_pickle=True) as z:
            if "lr_coreg" in z.files and "lr_nir_coreg" in z.files:
                Gb = z["lr_coreg"][1].astype(np.float32)
                NIR = z["lr_nir_coreg"].astype(np.float32)
                ndwi = np.repeat(np.repeat((Gb - NIR) / (Gb + NIR + 1e-6) > NDWI_THR, 4, 0), 4, 1)
        for _, f in hits.iterrows():
            mask = rasterize([(f.geometry, 1)], out_shape=(PX, PX), transform=tr, fill=0,
                             all_touched=False, dtype="uint8").astype(bool)
            npx = int(mask.sum())
            if npx == 0:
                continue
            e = rows.setdefault(str(f["oid"]), {
                "osm_id": str(f["oid"]), "landuse": f["landuse"],
                "basin_subtag": f["basin_subtag"], "name": f["osm_name"],
                "area_m2": round(float(f.geometry.area)), "tiles": [], "n_px": 0, "n_wet_px": 0})
            e["tiles"].append({"tile": r["name"], "split": r["split"], "px": npx})
            e["n_px"] += npx
            e["n_wet_px"] += int((mask & ndwi).sum()) if ndwi is not None else 0
    feats = sorted(rows.values(), key=lambda e: e["n_px"] / max(e["area_m2"], 1), reverse=False)
    for e in feats:
        e["ndwi_frac"] = round(e["n_wet_px"] / max(e["n_px"], 1), 3)
        e["dry_subtype"] = e["basin_subtag"] in DRY_SUBTYPES
    dry_tv = [e for e in feats if e["dry_subtype"]
              and any(t["split"] in ("train", "val") for t in e["tiles"])]
    low_ndwi = [e for e in feats if e["ndwi_frac"] < 0.2]
    res = {"generated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "note": "READ-ONLY audit (decision 15); no rebuild, no threshold change",
           "n_features_national": int(len(g)), "n_features_on_tiles": len(feats),
           "n_dry_subtype_on_train_val": len(dry_tv),
           "features": sorted(feats, key=lambda e: e["ndwi_frac"])}
    OUT.write_text(json.dumps(res, indent=2))
    print(f"\n{'osm_id':>12} {'landuse':10} {'basin=':12} {'ndwi':>6} {'px':>6} {'dry':>4}  tiles")
    for e in res["features"]:
        tl = ",".join(f"{t['tile']}({t['split']})" for t in e["tiles"])
        print(f"{e['osm_id']:>12} {e['landuse']:10} {str(e['basin_subtag']):12} "
              f"{e['ndwi_frac']:6.3f} {e['n_px']:6d} {str(e['dry_subtype']):>4}  {tl}")
    print(f"\nfeatures on tiles: {len(feats)} of {len(g)} national | "
          f"dry-subtype on train/val tiles: {len(dry_tv)} | ndwi_frac<0.2: {len(low_ndwi)}")
    print(f"→ {OUT}")


if __name__ == "__main__":
    main()
