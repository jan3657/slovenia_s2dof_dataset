#!/usr/bin/env python
"""Audit OSM store coverage against every crop in the sd35_v1 export.

    python scripts/s_core_coverage_audit.py [--store ...] [--out reports/s_core_v3]

For each crop the WGS84 footprint is mapped to the store's 0.02-degree
cells, and each cell is classified three ways: *planned* (in the
corpus_cells.json set the ingest was filtered by), *present* (a parquet
exists — the extract had wanted ways there), or *absent*. A planned cell
with no parquet is normal where the ground is genuinely empty, so the
signal for an ingestion gap is regional, not per-crop: a source region
whose crops are near 0% present was never ingested at all (spec §6 gates
the s_core build on this).
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
import pandas as pd
from pyproj import Transformer

from data.aerial.corpus.osm_local import CELL_DEG, OSM_STORE
from data.sidecars.contract import load_crops


def crop_cells(df: pd.DataFrame) -> dict[str, list[tuple[int, int]]]:
    """crop_id -> the store cells its WGS84 footprint spans, batched by CRS."""
    out: dict[str, list[tuple[int, int]]] = {}
    for crs, group in df.groupby("crs"):
        tr = Transformer.from_crs(crs, "EPSG:4326", always_xy=True)
        w, s = group.bbox_west.to_numpy(), group.bbox_south.to_numpy()
        e, n = group.bbox_east.to_numpy(), group.bbox_north.to_numpy()
        lons, lats = tr.transform(
            np.concatenate([w, e, w, e]), np.concatenate([s, s, n, n]))
        lons, lats = lons.reshape(4, -1), lats.reshape(4, -1)
        lo_x = np.floor(lons.min(axis=0) / CELL_DEG).astype(int)
        hi_x = np.floor(lons.max(axis=0) / CELL_DEG).astype(int)
        lo_y = np.floor(lats.min(axis=0) / CELL_DEG).astype(int)
        hi_y = np.floor(lats.max(axis=0) / CELL_DEG).astype(int)
        for crop_id, x0, x1, y0, y1 in zip(group.crop_id, lo_x, hi_x,
                                           lo_y, hi_y):
            out[crop_id] = [(x, y) for x in range(x0, x1 + 1)
                            for y in range(y0, y1 + 1)]
    return out


def present_cells(store: Path) -> set[tuple[int, int]]:
    cells = set()
    for xdir in store.glob("x*"):
        try:
            x = int(xdir.name[1:])
        except ValueError:
            continue
        for f in xdir.iterdir():
            if f.suffix == ".parquet":
                cells.add((x, int(f.stem[1:])))
    return cells


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--store", type=Path, default=OSM_STORE)
    ap.add_argument("--out", type=Path, default=Path("reports/s_core_v3"))
    args = ap.parse_args()

    crops = load_crops()
    cells = crop_cells(crops)
    present = present_cells(args.store)
    planned_path = args.store / "corpus_cells.json"
    planned = ({tuple(c) for c in json.loads(planned_path.read_text())}
               if planned_path.exists() else set())
    print(f"{len(crops)} crops, {len(present)} present cells, "
          f"{len(planned)} planned cells", flush=True)

    per_source: dict[str, dict] = {}
    for source_id, group in crops.groupby("source_id"):
        slot_total = slot_planned = slot_present = 0
        zero_present = full_present = unplanned_crops = 0
        for crop_id in group.crop_id:
            cs = cells[crop_id]
            n_planned = sum(c in planned for c in cs)
            n_present = sum(c in present for c in cs)
            slot_total += len(cs)
            slot_planned += n_planned
            slot_present += n_present
            zero_present += n_present == 0
            full_present += n_present == len(cs)
            unplanned_crops += n_planned < len(cs)
        per_source[source_id] = {
            "n_crops": int(len(group)),
            "cells_per_crop": round(slot_total / len(group), 2),
            "planned_frac": round(slot_planned / slot_total, 4),
            "present_frac": round(slot_present / slot_total, 4),
            "crops_all_cells_present": int(full_present),
            "crops_zero_cells_present": int(zero_present),
            "crops_with_unplanned_cells": int(unplanned_crops),
        }

    args.out.mkdir(parents=True, exist_ok=True)
    report = {"store": str(args.store),
              "n_crops": int(len(crops)),
              "n_present_cells": len(present),
              "n_planned_cells": len(planned),
              "per_source": per_source}
    (args.out / "coverage_audit.json").write_text(json.dumps(report, indent=2))

    hdr = (f"{'source':<18}{'crops':>7}{'planned%':>10}{'present%':>10}"
           f"{'all-present':>12}{'zero-present':>13}{'unplanned':>10}")
    print(hdr)
    for sid, r in sorted(per_source.items()):
        print(f"{sid:<18}{r['n_crops']:>7}{r['planned_frac'] * 100:>9.1f}%"
              f"{r['present_frac'] * 100:>9.1f}%"
              f"{r['crops_all_cells_present']:>12}"
              f"{r['crops_zero_cells_present']:>13}"
              f"{r['crops_with_unplanned_cells']:>10}")
    print(f"-> {args.out / 'coverage_audit.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
