#!/usr/bin/env python
"""Append natural=coastline ways to the osm_store_v2 cells (additive pass).

    python scripts/s_core_ingest_coastline.py --only germany-latest [...]

The main ingest kept only the slot-builder keys, and open ocean in OSM
is delimited by coastline ways, not water polygons — so sea rendered
empty wherever no polygon existed. This pass streams each pbf again
keeping only coastline ways that touch corpus cells and appends them to
the existing cell parquets (same schema). Append is safe exactly once:
a .done_coastline_<stem> marker guards re-runs, and the concurrency
rule is the main ingest's — extracts that can share a cell must not
run at the same time.
"""
from __future__ import annotations

import argparse
import json
import os
import time
from collections import defaultdict
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from data.aerial.corpus.osm_local import KEEP_TAGS, cells_spanned  # noqa: E402

VEGA_DATA = Path(os.environ.get("VEGA_DATA", "/ceph/hpc/data/s26t09-02-users"))


def main() -> int:
    import osmium
    import pandas as pd

    ap = argparse.ArgumentParser()
    ap.add_argument("--pbf", type=Path, default=VEGA_DATA / "corpus" / "osm_pbf")
    ap.add_argument("--store", type=Path,
                    default=VEGA_DATA / "corpus" / "osm_store_v2")
    ap.add_argument("--only", default=None)
    args = ap.parse_args()

    cells = {tuple(c) for c in json.loads(
        (args.store / "corpus_cells.json").read_text())}
    files = sorted(args.pbf.glob("*.osm.pbf"))
    if args.only:
        files = [f for f in files if args.only in f.name]

    for pbf in files:
        marker = args.store / f".done_coastline_{pbf.stem}"
        if marker.exists():
            print(f"skip {pbf.name}", flush=True)
            continue
        started = time.time()
        buckets = defaultdict(list)
        kept = 0
        # TagFilter runs in C++: only coastline ways ever reach Python. The
        # KeyFilter("natural") variant handed over every forest and scrub way
        # on the continent and turned the US pass into a >27 h projection.
        processor = (osmium.FileProcessor(str(pbf),
                                          osmium.osm.NODE | osmium.osm.WAY)
                     .with_locations()
                     .with_filter(osmium.filter.EntityFilter(osmium.osm.WAY))
                     .with_filter(osmium.filter.TagFilter(("natural",
                                                           "coastline"))))
        for way in processor:
            tags = dict(way.tags)
            if tags.get("natural") != "coastline":
                continue
            try:
                lons = [n.lon for n in way.nodes if n.location.valid()]
                lats = [n.lat for n in way.nodes if n.location.valid()]
            except Exception:
                continue
            if len(lons) < 2:
                continue
            touched = {c for c in cells_spanned(min(lons), min(lats),
                                                max(lons), max(lats))
                       if c in cells}
            if not touched:
                continue
            keep = {k: v for k, v in tags.items() if k in KEEP_TAGS}
            record = {
                "osm_id": way.id,
                "tag_keys": list(keep), "tag_values": list(keep.values()),
                "lons": lons, "lats": lats,
                "minx": min(lons), "maxx": max(lons),
                "miny": min(lats), "maxy": max(lats)}
            for cell in touched:
                buckets[cell].append(record)
            kept += 1
        for cell, rows in buckets.items():
            x, y = cell
            path = args.store / f"x{x:+05d}" / f"y{y:+05d}.parquet"
            frame = pd.DataFrame(rows)
            if path.exists():
                frame = pd.concat([pd.read_parquet(path), frame],
                                  ignore_index=True)
            path.parent.mkdir(exist_ok=True)
            frame.to_parquet(path, index=False)
        marker.write_text(json.dumps(
            {"coastline_kept": kept, "cells": len(buckets),
             "seconds": round(time.time() - started)}))
        print(f"{pbf.name}: {kept} coastline ways into {len(buckets)} cells "
              f"in {(time.time() - started) / 60:.1f} min", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
