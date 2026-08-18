#!/usr/bin/env python
"""Regenerate the store's cell set straight from metadata.parquet.

    python scripts/s_core_cells.py [--store $VEGA_DATA/corpus/osm_store_v2]

The first store derived its cells from the enrichment corpus sidecars
(centroid ± half-window), which silently missed ~9% of Niedersachsen's
cells. Here every export crop's exact bbox — padded 64 m so features
whose class buffer reaches into the crop are still fetched — maps
through its own CRS to the 0.02° cells it touches. metadata.parquet is
the census authority, so the cell set inherits its completeness.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
from pyproj import Transformer

from data.aerial.corpus.osm_local import CELL_DEG
from data.sidecars.contract import load_crops

PAD_M = 64.0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--store", type=Path, default=Path(
        os.environ.get("VEGA_DATA", "/ceph/hpc/data/s26t09-02-users"))
        / "corpus" / "osm_store_v2")
    args = ap.parse_args()

    crops = load_crops()
    cells: set[tuple[int, int]] = set()
    for crs, group in crops.groupby("crs"):
        tr = Transformer.from_crs(crs, "EPSG:4326", always_xy=True)
        w = group.bbox_west.to_numpy() - PAD_M
        s = group.bbox_south.to_numpy() - PAD_M
        e = group.bbox_east.to_numpy() + PAD_M
        n = group.bbox_north.to_numpy() + PAD_M
        lons, lats = tr.transform(
            np.concatenate([w, e, w, e]), np.concatenate([s, s, n, n]))
        lons, lats = lons.reshape(4, -1), lats.reshape(4, -1)
        lo_x = np.floor(lons.min(axis=0) / CELL_DEG).astype(int)
        hi_x = np.floor(lons.max(axis=0) / CELL_DEG).astype(int)
        lo_y = np.floor(lats.min(axis=0) / CELL_DEG).astype(int)
        hi_y = np.floor(lats.max(axis=0) / CELL_DEG).astype(int)
        for x0, x1, y0, y1 in zip(lo_x, hi_x, lo_y, hi_y):
            for x in range(x0, x1 + 1):
                for y in range(y0, y1 + 1):
                    cells.add((x, y))

    args.store.mkdir(parents=True, exist_ok=True)
    out = args.store / "corpus_cells.json"
    out.write_text(json.dumps(sorted(cells)))
    print(f"{len(crops)} crops -> {len(cells)} cells -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
