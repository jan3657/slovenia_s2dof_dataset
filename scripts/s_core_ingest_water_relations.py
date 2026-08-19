#!/usr/bin/env python
"""Append relation-assembled water areas to the osm_store_v2 cells.

    python scripts/s_core_ingest_water_relations.py --only netherlands-latest

Big European rivers (and many lakes/reservoirs) are natural=water
multipolygon RELATIONS whose member ways carry no tags, so the ways-only
store held only their buffered centreline — the sign-off review caught
the Lek rendering 12 m wide. This pass runs osmium's area assembler over
each extract, keeps only relation-built water areas (closed-way water is
already in the store), and appends each ring as a record: outer rings as
natural=water polygons the rasteriser fills, inner rings tagged
s_core_ring=inner so it can carve the islands back out. Marker-guarded
(.done_waterrel_<stem>); same border-cell concurrency rule as every
store pass.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from data.aerial.corpus.osm_local import cells_spanned  # noqa: E402

VEGA_DATA = Path(os.environ.get("VEGA_DATA", "/ceph/hpc/data/s26t09-02-users"))

WATER_TAGS = (("natural", "water"), ("landuse", "reservoir"),
              ("waterway", "riverbank"))


def is_water(tags) -> bool:
    return any(tags.get(k) == v for k, v in WATER_TAGS)


def ring_record(area_id: int, ring_role: str, coords) -> dict | None:
    lons = [c[0] for c in coords]
    lats = [c[1] for c in coords]
    if len(lons) < 4:
        return None
    tags = ({"natural": "water", "s_core_ring": "outer"}
            if ring_role == "outer" else {"s_core_ring": "inner"})
    return {"osm_id": area_id,
            "tag_keys": list(tags), "tag_values": list(tags.values()),
            "lons": lons, "lats": lats,
            "minx": min(lons), "maxx": max(lons),
            "miny": min(lats), "maxy": max(lats)}


def main() -> int:
    import osmium
    import pandas as pd
    import shapely.wkb as swkb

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

    flt = osmium.filter.TagFilter(*WATER_TAGS)
    for pbf in files:
        marker = args.store / f".done_waterrel_{pbf.stem}"
        if marker.exists():
            print(f"skip {pbf.name}", flush=True)
            continue
        started = time.time()
        factory = osmium.geom.WKBFactory()
        buckets = defaultdict(list)
        kept = rings = 0
        fp = (osmium.FileProcessor(str(pbf))
              .with_areas(osmium.filter.TagFilter(*WATER_TAGS))
              .with_filter(osmium.filter.EntityFilter(osmium.osm.AREA))
              .with_filter(flt))
        for area in fp:
            if area.from_way():
                continue                      # closed ways are in the store
            tags = dict(area.tags)
            if not is_water(tags):
                continue
            try:
                geom = swkb.loads(factory.create_multipolygon(area))
            except Exception:
                continue
            area_id = area.orig_id()
            records = []
            for poly in geom.geoms:
                records.append(ring_record(area_id, "outer",
                                           poly.exterior.coords))
                for interior in poly.interiors:
                    records.append(ring_record(area_id, "inner",
                                               interior.coords))
            wrote_any = False
            for record in records:
                if record is None:
                    continue
                touched = {c for c in cells_spanned(
                    record["minx"], record["miny"],
                    record["maxx"], record["maxy"]) if c in cells}
                if not touched:
                    continue
                for cell in touched:
                    buckets[cell].append(record)
                rings += 1
                wrote_any = True
            kept += wrote_any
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
            {"relation_areas": kept, "rings": rings, "cells": len(buckets),
             "cell_list": sorted(list(buckets)),
             "seconds": round(time.time() - started)}))
        print(f"{pbf.name}: {kept} relation water areas, {rings} rings into "
              f"{len(buckets)} cells in {(time.time() - started) / 60:.1f} min",
              flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
