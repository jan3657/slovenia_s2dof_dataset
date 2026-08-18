#!/usr/bin/env python
"""Merge the banded US ingest stores into osm_store_v2.

    python scripts/s_core_merge_us.py [--bands 6] [--apply]

The bands hold disjoint cell sets, so the merge is a rename per cell
parquet — never a concat. Any collision (a cell already in the target,
or in two bands) aborts before anything moves; the dry run is the
default. Writes a .done_us-latest marker aggregating the bands' counts.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

VEGA_DATA = Path(os.environ.get("VEGA_DATA", "/ceph/hpc/data/s26t09-02-users"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--store", type=Path,
                    default=VEGA_DATA / "corpus" / "osm_store_v2")
    ap.add_argument("--bands", type=int, default=6)
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    moves: list[tuple[Path, Path]] = []
    seen: set[str] = set()
    totals = {"kept": 0, "ways_seen": 0, "seconds": 0}
    for k in range(args.bands):
        band = Path(f"{args.store}_us{k}")
        marker = band / ".done_us-latest.osm"
        if not marker.exists():
            raise SystemExit(f"band {k}: ingest incomplete (no marker)")
        counts = json.loads(marker.read_text())
        for key in totals:
            totals[key] += counts[key]
        for src in band.glob("x*/y*.parquet"):
            rel = f"{src.parent.name}/{src.name}"
            dst = args.store / src.parent.name / src.name
            if rel in seen:
                raise SystemExit(f"cell {rel} appears in two bands")
            if dst.exists():
                raise SystemExit(f"cell {rel} already in target store")
            seen.add(rel)
            moves.append((src, dst))

    print(f"{len(moves)} cell files across {args.bands} bands, "
          f"kept={totals['kept']}, seen(max-band)={totals['ways_seen']}")
    if not args.apply:
        print("dry run — pass --apply to move")
        return 0
    for src, dst in moves:
        dst.parent.mkdir(exist_ok=True)
        os.rename(src, dst)
    (args.store / ".done_us-latest.osm").write_text(json.dumps(
        {**totals, "banded": args.bands}))
    print(f"merged into {args.store}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
