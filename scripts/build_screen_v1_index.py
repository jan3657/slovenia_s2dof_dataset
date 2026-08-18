"""Build the screen_v1 sidecar index (spec v4 §8) from screen_flags.parquet.

Flags-only QA sidecar: $VEGA_DATA/sidecars/screen_v1/index.parquet with one
explicit row per HR crop_id. Read-only on the export.

    python scripts/build_screen_v1_index.py
"""
from __future__ import annotations

import datetime
import json
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from data.sidecars import contract
from data.sidecars.screen_v1_core import VERSION, build_screen_index

SOURCE = contract.EXPORT_ROOT / "screen_flags.parquet"
OUT_DIR = contract.SIDECAR_ROOT / "screen_v1"

BUILD_CONFIG = {
    "builder": "scripts/build_screen_v1_index.py",
    "builder_version": 1,
    "version": VERSION,
    "source": str(SOURCE),
    "source_sha256": None,  # filled at runtime
    "spec": "dataset_spec_v4.md §8",
}


def main() -> int:
    cfg = dict(BUILD_CONFIG, source_sha256=contract.sha256_file(SOURCE))
    cfg_hash = contract.build_config_hash(cfg)
    crop_ids = pd.read_parquet(contract.EXPORT_ROOT / "metadata.parquet",
                               columns=["crop_id"]).crop_id.tolist()
    flags = pd.read_parquet(SOURCE)
    df = build_screen_index(crop_ids, flags, cfg_hash)
    contract.write_index(df, OUT_DIR / "index.parquet")

    usable = df[df.status == "usable"]
    report = {
        "generated_utc":
            datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "build_config": cfg,
        "build_config_hash": cfg_hash,
        "n_crops": len(crop_ids),
        "status_counts": df.status.value_counts().to_dict(),
        "n_flagged": int(usable.flagged.sum()),
        "flag_counts": {c: int(usable[c].sum())
                        for c in ("f_decode_error", "f_near_blank",
                                  "f_saturated", "f_uniform_texture")},
    }
    (OUT_DIR / "build_report.json").write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
