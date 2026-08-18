"""Build the dem_v1 sidecar index (spec v4 §7) from the DEM enrichment run.

Reads $VEGA_DATA/corpus/enrichment_64k_dem/{crop_id}.json for every crop_id
in the frozen export's metadata.parquet and writes
$VEGA_DATA/sidecars/dem_v1/index.parquet plus a build_report.json. The
export itself is never touched.

    python scripts/build_dem_v1_index.py
"""
from __future__ import annotations

import datetime
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from data.sidecars import contract
from data.sidecars.dem_v1_core import (SLOPE_BINS, VERSION, record_to_row,
                                       terrain_class)

SOURCE_DIR = contract.VEGA_DATA / "corpus" / "enrichment_64k_dem"
OUT_DIR = contract.SIDECAR_ROOT / "dem_v1"

BUILD_CONFIG = {
    "builder": "scripts/build_dem_v1_index.py",
    "builder_version": 1,
    "version": VERSION,
    "source_dir": str(SOURCE_DIR),
    "source_product": "copernicus_glo30",
    "spec": "dataset_spec_v4.md §7",
    "slope_bins_deg": list(SLOPE_BINS),
    "elevation_field": "elevation_p50_m",
}


def build_one(crop_id: str, config_hash: str) -> dict:
    path = SOURCE_DIR / f"{crop_id}.json"
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return record_to_row(crop_id, None, checksum="",
                             config_hash=config_hash)
    return record_to_row(crop_id, json.loads(raw),
                         checksum=contract.sha256_bytes(raw),
                         config_hash=config_hash)


def main() -> int:
    crop_ids = pd.read_parquet(contract.EXPORT_ROOT / "metadata.parquet",
                               columns=["crop_id"]).crop_id.tolist()
    cfg_hash = contract.build_config_hash(BUILD_CONFIG)
    rows = []
    with ThreadPoolExecutor(32) as ex:
        for i, row in enumerate(
                ex.map(lambda c: build_one(c, cfg_hash), crop_ids), 1):
            rows.append(row)
            if i % 5000 == 0:
                print(f"{i}/{len(crop_ids)} records", flush=True)
    df = pd.DataFrame(rows)
    contract.write_index(df, OUT_DIR / "index.parquet")

    usable = df[df.status == "usable"]
    mismatch = usable[(usable.terrain_bin_source != "")
                      & (usable.terrain_class != usable.terrain_bin_source)]
    report = {
        "generated_utc":
            datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "build_config": BUILD_CONFIG,
        "build_config_hash": cfg_hash,
        "n_crops": len(crop_ids),
        "status_counts": df.status.value_counts().to_dict(),
        "reason_counts": df[df.reason != ""].reason.value_counts().to_dict(),
        "terrain_class_counts":
            usable.terrain_class.value_counts().to_dict(),
        "n_terrain_bin_mismatch": int(len(mismatch)),
        "terrain_bin_mismatch_sample": mismatch.crop_id.tolist()[:10],
        "elevation_m_range": [float(usable.elevation_m.min()),
                              float(usable.elevation_m.max())],
        "slope_p50_deg_range": [float(usable.slope_p50_deg.min()),
                                float(usable.slope_p50_deg.max())],
    }
    (OUT_DIR / "build_report.json").write_text(json.dumps(report, indent=2))
    print(json.dumps({k: report[k] for k in
                      ("status_counts", "reason_counts",
                       "terrain_class_counts", "n_terrain_bin_mismatch")},
                     indent=2))
    return 0 if report["status_counts"].get("usable", 0) else 1


if __name__ == "__main__":
    raise SystemExit(main())
