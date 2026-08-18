"""Record a non-mutation manifest of the frozen sd35_v1 export (spec §15).

Captures every crop PNG's relative path and byte size plus sha256 checksums
of the frozen top-level files (metadata.parquet and friends), so later
stages can prove the export stayed byte-identical. Excluded on purpose:
the relocatable build-generated per-crop *.json sidecars, .crop_index.json,
and the _work/ build workspace — they are regenerated and not part of the
frozen surface. Strictly read-only on the export.

    python scripts/manifest_sd35_v1.py
"""
from __future__ import annotations

import datetime
import json
import os
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from data.sidecars import contract

OUT_DIR = contract.SIDECAR_ROOT / "sd35_v1_manifest"
FROZEN_TOP_LEVEL = ["metadata.parquet", "export_report.json",
                    "attribution.json", "licences.json", "DATASET_CARD.md"]
EXCLUDED = ["crops/**/*.json (relocatable build-generated sidecars)",
            ".crop_index.json (regenerated index)",
            "_work/ (build workspace)"]


def scan_pngs(root: Path) -> list[dict]:
    rows = []
    for dirpath, _, filenames in os.walk(root / "crops"):
        for name in filenames:
            if name.endswith(".png"):
                full = Path(dirpath) / name
                rows.append({"path": str(full.relative_to(root)),
                             "bytes": full.stat().st_size})
    rows.sort(key=lambda r: r["path"])
    return rows


def main() -> int:
    root = contract.EXPORT_ROOT
    pngs = scan_pngs(root)
    df = pd.DataFrame(pngs)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    df.to_parquet(OUT_DIR / "png_manifest.parquet", index=False)

    checksums = {name: contract.sha256_file(root / name)
                 for name in FROZEN_TOP_LEVEL if (root / name).exists()}
    summary = {
        "generated_utc":
            datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "export_root": str(root),
        "n_png": len(df),
        "total_png_bytes": int(df.bytes.sum()),
        "png_manifest": str(OUT_DIR / "png_manifest.parquet"),
        "png_manifest_sha256":
            contract.sha256_file(OUT_DIR / "png_manifest.parquet"),
        "file_sha256": checksums,
        "excluded": EXCLUDED,
    }
    (OUT_DIR / "manifest.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps({k: summary[k] for k in
                      ("n_png", "total_png_bytes", "file_sha256")}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
