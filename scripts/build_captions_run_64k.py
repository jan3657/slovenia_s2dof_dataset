#!/usr/bin/env python
"""The sd35_v1 export as a captions-run: one parquet with ccr_v2 per crop.

`build_ladder_captions.py` reads a captions-run directory whose rows carry
`crop_id`, `block` and a `ccr_v2` JSON blob. The 10k pin got those from a
producer captions run; the 64k export ships `ccr_v1` plus the raw
`cover_proportions` and `entropy_bits` columns instead, and
`ccr_v2_from_v1` exists precisely to bridge that - it may never raise on a
real record, so this script is a column map, not a judgement call.

    python scripts/build_captions_run_64k.py \
        --metadata /ceph/hpc/data/s26t09-02-users/sd35_v1/metadata.parquet \
        --out reports/captions_run_64k
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from data.aerial.corpus.ccr_v2 import ccr_v2_from_v1  # noqa: E402


def main() -> int:
    import pandas as pd

    parser = argparse.ArgumentParser()
    parser.add_argument("--metadata", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()

    frame = pd.read_parquet(args.metadata, columns=[
        "crop_id", "block", "ccr_v1", "cover_proportions", "entropy_bits"])
    started = time.time()
    rows = []
    for record in frame.to_dict(orient="records"):
        v2 = ccr_v2_from_v1(record["ccr_v1"], record["cover_proportions"],
                            record["entropy_bits"])
        rows.append({"crop_id": record["crop_id"], "block": record["block"],
                     "ccr_v2": json.dumps(v2, sort_keys=True, default=str)})
        if len(rows) % 10000 == 0:
            print(f"  {len(rows)}/{len(frame)}", flush=True)

    args.out.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_parquet(args.out / "captions-00000.parquet",
                                  index=False)
    print(f"{len(rows)} rows in {time.time() - started:.0f}s -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
