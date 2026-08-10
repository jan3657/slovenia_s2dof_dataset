#!/usr/bin/env python
"""Index Geofabrik country extracts into the local OSM cell store.

    python scripts/osm_build_store.py --pbf /path/to/osm_pbf \
        --corpus /path/to/pilot50k --store /path/to/osm_store

Only the cells the corpus actually touches are kept, and only the ways the
slot builders read. A country extract holds tens of millions of ways; the
corpus needs the few thousand 0.25-degree cells its crops fall in, so the
filter is applied while streaming rather than after.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from data.aerial.corpus.crop_index import load_index  # noqa: E402
from data.aerial.corpus.osm_local import (  # noqa: E402
    CELL_DEG, KEEP_TAGS, WANTED_KEYS, cell_of, cell_path, cells_spanned,
    wanted,
)

FLUSH_EVERY = 200_000
# One write per file, not one per flush: the old periodic flush re-read and
# re-wrote every touched cell's parquet each time, which is quadratic in the
# number of flushes and was the second reason this stage was slow.


def corpus_cells(corpus: Path, crops: Path | None = None) -> set:
    """The 0.25-degree cells the wanted crops fall in.

    Given a crop list this reads only those sidecars. Walking the whole
    corpus instead - 55k files on a network filesystem - is what starved the
    ceph metadata server earlier and slowed every other job on the node to a
    crawl, so the list is the default path and the walk is the fallback.
    """
    cells = set()
    index = load_index(corpus)
    if crops is not None and crops.exists():
        wanted_ids = [line.strip() for line in crops.read_text().splitlines()
                      if line.strip()]
        paths = [Path(index[c]) for c in wanted_ids if c in index]
    else:
        paths = [Path(p) for p in index.values()]
    for path in paths:
        try:
            meta = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        lon, lat = meta.get("centroid_lonlat") or (None, None)
        if lon is None:
            continue
        # the crop's own 1.28 km window, in degrees: half a window of latitude
        # and the same in longitude widened by the local convergence. Four
        # corners is enough - at this cell size a crop spans at most 2x2.
        import math
        half_lat = 0.0072
        half_lon = half_lat / max(math.cos(math.radians(lat)), 0.2)
        for dx in (-half_lon, half_lon):
            for dy in (-half_lat, half_lat):
                cells.add(cell_of(lon + dx, lat + dy))
    return cells


def main() -> int:
    import osmium
    import pandas as pd

    parser = argparse.ArgumentParser()
    parser.add_argument("--pbf", required=True, type=Path)
    parser.add_argument("--corpus", required=True, type=Path)
    parser.add_argument("--store", required=True, type=Path)
    parser.add_argument("--only", default=None)
    parser.add_argument("--crops", type=Path, default=None,
                        help="pinned crop id list; without it the whole "
                             "corpus is walked, which is slow and noisy")
    args = parser.parse_args()

    cache = args.store / "corpus_cells.json"
    if cache.exists():
        cells = {tuple(c) for c in json.loads(cache.read_text())}
    else:
        cells = corpus_cells(args.corpus, args.crops)
        args.store.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(sorted(cells)))
    print(f"{len(cells)} corpus cells", flush=True)

    files = sorted(args.pbf.glob("*.osm.pbf"))
    if args.only:
        files = [f for f in files if args.only in f.name]

    for pbf in files:
        marker = args.store / f".done_{pbf.stem}"
        if marker.exists():
            print(f"skip {pbf.name}", flush=True)
            continue
        started = time.time()
        buckets = defaultdict(list)
        kept = seen = 0
        # NODE|WAY, not WAY alone: `with_locations` builds its index from the
        # node pass, so a processor restricted to ways has no locations to
        # cache and pyosmium refuses with "Nodes not read from file". The
        # entity filter then keeps ways out of the loop body without stopping
        # the nodes reaching the location index.
        processor = (osmium.FileProcessor(str(pbf),
                                          osmium.osm.NODE | osmium.osm.WAY)
                     .with_locations()
                     .with_filter(osmium.filter.EntityFilter(osmium.osm.WAY))
                     .with_filter(osmium.filter.KeyFilter(*WANTED_KEYS)))
        for way in processor:
            seen += 1
            tags = dict(way.tags)
            if not wanted(tags):
                continue
            try:
                lons = [n.lon for n in way.nodes if n.location.valid()]
                lats = [n.lat for n in way.nodes if n.location.valid()]
            except Exception:
                continue
            if len(lons) < 2:
                continue
            # every cell the way's extent touches, not just its centroid's.
            # A motorway's centroid can be tens of kilometres from the crop it
            # crosses, and roads are the enrichment priority - indexing by
            # centroid alone would drop exactly the long linear features the
            # slot exists to measure.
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
            if kept % FLUSH_EVERY == 0:
                print(f"  {pbf.name}: {kept} kept / {seen} ways", flush=True)
        flush(buckets, args.store)
        marker.write_text(json.dumps({"kept": kept, "ways_seen": seen,
                                      "seconds": round(time.time() - started)}))
        print(f"{pbf.name}: {kept} kept / {seen} ways in "
              f"{(time.time() - started) / 60:.1f} min", flush=True)
    return 0


def flush(buckets, store: Path) -> None:
    import pandas as pd

    for cell, rows in buckets.items():
        path = cell_path(store, cell)
        path.parent.mkdir(parents=True, exist_ok=True)
        frame = pd.DataFrame(rows)
        if path.exists():
            frame = pd.concat([pd.read_parquet(path), frame],
                              ignore_index=True)
        frame.to_parquet(path, index=False)


if __name__ == "__main__":
    raise SystemExit(main())
