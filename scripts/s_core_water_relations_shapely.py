#!/usr/bin/env python
"""Relation-water append via shapely assembly — the US-scale fallback.

    python scripts/s_core_water_relations_shapely.py --only us-latest

libosmium's multipolygon assembler timed out (>6 h) on the US extract's
NHD-import mega-relations. This variant never asks it to assemble:
pass 1 streams water RELATIONS (C++ tag filter) and tracks member way
ids; pass 2 streams only those WAYS (C++ id filter) and keeps their
coordinates; rings are then merged and polygonised in GEOS, inner rings
assigned by containment, and everything funnels into the same clipped
ring records and .done_waterrel marker as the libosmium path. Broken
relations (unclosed outers) are counted and skipped, never guessed.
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

from scripts.s_core_ingest_water_relations import (  # noqa: E402
    WATER_TAGS, cell_pieces, is_water, ring_record, touched_cells,
)

VEGA_DATA = Path(os.environ.get("VEGA_DATA", "/ceph/hpc/data/s26t09-02-users"))
LOG_EVERY = 5000


def assemble(outer_coords, inner_coords):
    """Polygons-with-holes from raw member-way coordinate lists."""
    from shapely.geometry import LineString, Polygon
    from shapely.ops import linemerge, unary_union
    from shapely.prepared import prep

    def rings(chunks):
        lines = [LineString(c) for c in chunks if len(c) >= 2]
        if not lines:
            return []
        merged = unary_union(lines)
        # a single (already-closed) way unions to a bare LineString, which
        # linemerge refuses — it only merges collections
        if merged.geom_type != "LineString":
            merged = linemerge(merged)
        parts = getattr(merged, "geoms", [merged])
        out = []
        for part in parts:
            if part.geom_type == "LineString" and part.is_closed \
                    and len(part.coords) >= 4:
                ring = Polygon(part)
                if not ring.is_valid:
                    ring = ring.buffer(0)      # may split into a MultiPolygon
                for piece in getattr(ring, "geoms", [ring]):
                    if piece.geom_type == "Polygon" and not piece.is_empty:
                        out.append(piece)
        return out

    outers = rings(outer_coords)
    inners = rings(inner_coords)
    if not outers:
        return []
    result = []
    for outer in outers:
        holes = []
        ready = prep(outer)
        for inner in inners:
            if ready.contains(inner.representative_point()):
                holes.append(inner)
        if holes:
            # construct the holed polygon directly — subtracting thousands
            # of island holes one difference at a time is what burned hours
            # on NHD lakes (Lake of the Woods has ~14k islands)
            poly = Polygon(outer.exterior.coords,
                           [list(h.exterior.coords) for h in holes])
            if not poly.is_valid:
                from shapely import make_valid
                poly = make_valid(poly)
        else:
            poly = outer
        parts = getattr(poly, "geoms", [poly])
        result.extend(p for p in parts if p.geom_type == "Polygon"
                      and not p.is_empty)
    return result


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
        marker = args.store / f".done_waterrel_{pbf.stem}"
        if marker.exists():
            print(f"skip {pbf.name}", flush=True)
            continue
        started = time.time()

        # pass 1: water relations and their member way ids
        relations = []
        tracker = osmium.IdTracker()
        fp = (osmium.FileProcessor(str(pbf), osmium.osm.RELATION)
              .with_filter(osmium.filter.TagFilter(*WATER_TAGS)))
        for rel in fp:
            tags = dict(rel.tags)
            if not is_water(tags):
                continue
            members = [(m.role, m.ref) for m in rel.members if m.type == "w"]
            if not members:
                continue
            relations.append((rel.id, members))
            for _, ref in members:
                tracker.add_way(ref)
        print(f"  {pbf.name}: {len(relations)} water relations "
              f"({(time.time() - started) / 60:.1f} min)", flush=True)

        # pass 2: member way geometries only (C++ id filter)
        way_coords = {}
        fp = (osmium.FileProcessor(str(pbf),
                                   osmium.osm.NODE | osmium.osm.WAY)
              .with_locations()
              .with_filter(osmium.filter.EntityFilter(osmium.osm.WAY))
              .with_filter(tracker.id_filter()))
        for way in fp:
            try:
                coords = [(n.lon, n.lat) for n in way.nodes
                          if n.location.valid()]
            except Exception:
                continue
            if len(coords) >= 2:
                way_coords[way.id] = coords
        print(f"  {pbf.name}: {len(way_coords)} member ways "
              f"({(time.time() - started) / 60:.1f} min)", flush=True)

        # assembly + clipped records
        buckets = defaultdict(list)
        kept = rings_n = broken = 0
        for i, (rel_id, members) in enumerate(relations, 1):
            if i % LOG_EVERY == 0:
                print(f"  {pbf.name}: assembled {i}/{len(relations)} "
                      f"({kept} kept, {broken} broken, "
                      f"{(time.time() - started) / 60:.1f} min)", flush=True)
            outer = [way_coords[r] for role, r in members
                     if role in ("outer", "") and r in way_coords]
            inner = [way_coords[r] for role, r in members
                     if role == "inner" and r in way_coords]
            t0 = time.time()
            try:
                polys = assemble(outer, inner)
            except Exception:
                broken += 1
                continue
            if time.time() - t0 > 30:
                print(f"  slow relation {rel_id}: "
                      f"{time.time() - t0:.0f}s, {len(members)} members",
                      flush=True)
            if not polys:
                broken += 1
                continue
            wrote_any = False
            for poly in polys:
                touched = touched_cells(poly.bounds, cells)
                for cell in touched:
                    for piece in cell_pieces(poly, cell):
                        record = ring_record(rel_id, "outer",
                                             piece.exterior.coords)
                        if record is None:
                            continue
                        buckets[cell].append(record)
                        rings_n += 1
                        wrote_any = True
                        for hole in piece.interiors:
                            rec = ring_record(rel_id, "inner", hole.coords)
                            if rec is not None:
                                buckets[cell].append(rec)
                                rings_n += 1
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
            {"relation_areas": kept, "rings": rings_n, "cells": len(buckets),
             "broken_relations": broken, "engine": "shapely",
             "cell_list": sorted(list(buckets)),
             "seconds": round(time.time() - started)}))
        print(f"{pbf.name}: {kept} relation water areas, {rings_n} rings "
              f"into {len(buckets)} cells ({broken} broken) in "
              f"{(time.time() - started) / 60:.1f} min", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
