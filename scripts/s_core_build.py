#!/usr/bin/env python
"""Build s_core_v3.0 NPZs for one shard of the export (spec §6, §13).

    python scripts/s_core_build.py --shard 0 --nshards 32 \
        [--out $VEGA_DATA/sidecars/s_core_v3] [--store .../osm_store_v2] \
        [--crops ids.txt] [--limit N]

Crops are sorted by (source_id, lon, lat) and split into contiguous
shards, so one shard's crops share store cells and the page cache does
the caching. Resumable: an existing npz is re-hashed, not rebuilt. A
crop that fails keeps an explicit ``missing`` status and reason in the
shard index — the census (§15) counts every crop, not every success.
Shard rows use the ds/sidecar-contract column order and status
vocabulary, so assembling index.parquet is a concat, not a translation.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
import pandas as pd

from data.aerial.corpus import osm_local
from data.aerial.corpus.s_core import (
    S_CORE_VERSION, build_config, channel_stats, query_bbox, rasterize_crop,
    write_npz,
)
from data.sidecars.contract import (
    SIDECAR_ROOT, build_config_hash, load_crops, sha256_file,
)

VEGA_DATA = Path(os.environ.get("VEGA_DATA", "/ceph/hpc/data/s26t09-02-users"))
FLUSH_EVERY = 500

_EMPTY_STATS = {"frac_buildings": None, "frac_roads_major": None,
                "frac_roads_minor": None, "frac_railways": None,
                "frac_water": None}


def shard_crops(crops: pd.DataFrame, shard: int, nshards: int) -> pd.DataFrame:
    ordered = crops.sort_values(["source_id", "lon", "lat"],
                                kind="mergesort").reset_index(drop=True)
    bounds = np.linspace(0, len(ordered), nshards + 1).astype(int)
    return ordered.iloc[bounds[shard]:bounds[shard + 1]]


def build_one(row, npz_dir: Path, store: Path, config_hash: str) -> dict:
    started = time.time()
    target = npz_dir / f"{row.crop_id}.npz"
    base = {"crop_id": row.crop_id, "version": S_CORE_VERSION,
            "build_config_hash": config_hash}
    try:
        bbox = query_bbox(row)
        cells = osm_local.cells_for(bbox)
        present = sum(osm_local.cell_path(store, c).exists() for c in cells)
        if target.exists():
            digest = sha256_file(target)
            arr = np.load(target)["s_core"]
            elements_n = -1          # not re-queried on resume
        else:
            elements = osm_local.load_elements(bbox, store=store)
            elements_n = len(elements)
            arr = rasterize_crop(row, elements)
            digest = write_npz(target, arr)
        return {**base, "status": "usable", "reason": "",
                "checksum": digest, "n_elements": elements_n,
                "n_cells": len(cells), "n_cells_present": present,
                **channel_stats(arr), "npz_bytes": target.stat().st_size,
                "seconds": round(time.time() - started, 3)}
    except Exception as error:
        return {**base, "status": "missing",
                "reason": f"build_error:{type(error).__name__}",
                "checksum": "", "n_elements": None, "n_cells": None,
                "n_cells_present": None, **_EMPTY_STATS, "npz_bytes": None,
                "seconds": round(time.time() - started, 3),
                "_trace": traceback.format_exc()[-1500:]}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--shard", type=int, default=0)
    ap.add_argument("--nshards", type=int, default=1)
    ap.add_argument("--out", type=Path, default=SIDECAR_ROOT / "s_core_v3")
    ap.add_argument("--store", type=Path,
                    default=VEGA_DATA / "corpus" / "osm_store_v2")
    ap.add_argument("--crops", type=Path, default=None,
                    help="optional crop_id list; default is the full export")
    ap.add_argument("--limit", type=int, default=None)
    args = ap.parse_args()

    crops = load_crops()
    if args.crops:
        wanted = {line.strip() for line in args.crops.read_text().splitlines()
                  if line.strip()}
        crops = crops[crops.crop_id.isin(wanted)]
    part = shard_crops(crops, args.shard, args.nshards)
    if args.limit:
        part = part.head(args.limit)
    config_hash = build_config_hash(build_config())

    npz_dir = args.out / "npz"
    npz_dir.mkdir(parents=True, exist_ok=True)
    shard_dir = args.out / "index_shards"
    shard_dir.mkdir(exist_ok=True)
    shard_path = shard_dir / f"shard_{args.shard:04d}.parquet"
    trace_path = shard_dir / f"shard_{args.shard:04d}_traces.jsonl"

    rows = []
    started = time.time()
    for i, row in enumerate(part.itertuples(index=False), 1):
        record = build_one(row, npz_dir, args.store, config_hash)
        trace = record.pop("_trace", None)
        if trace:
            with trace_path.open("a") as handle:
                handle.write(json.dumps({"crop_id": record["crop_id"],
                                         "trace": trace}) + "\n")
        rows.append(record)
        if i % FLUSH_EVERY == 0 or i == len(part):
            pd.DataFrame(rows).to_parquet(shard_path, index=False)
            rate = i / max(time.time() - started, 1e-9) * 3600
            print(f"[shard {args.shard}] {i}/{len(part)} ({rate:.0f}/h)",
                  flush=True)
    failed = sum(r["status"] != "usable" for r in rows)
    print(f"[shard {args.shard}] done: {len(rows)} crops, {failed} failed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
