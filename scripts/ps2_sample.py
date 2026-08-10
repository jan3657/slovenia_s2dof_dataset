#!/usr/bin/env python
"""Draw the P-S2 pilot seed sample (plan V2.4 §4.1).

    python scripts/ps2_sample.py --corpus /path/to/pilot50k \
        --captions reports/captions_run_1k/captions-00000.parquet \
        --gold /path/to/gold_labels.jsonl --out reports/ps2_pilot

The frame is the pinned seed-1 1,000-crop proving sample: it is itself a
stratified draw over the corpus, every crop already carries a `ccr_v2` record
(so cover strata need no new label pass), and it contains all 100 gold crops,
which is what makes Track 2 poss1ible on the same draw.

Sampling is adaptive per §4.1, which in practice means three things:

  * every **pairable gold crop** is in, because Track 2 has no other truth;
  * **rare-but-decisive strata get quotas rather than their population
    share** - water-dynamic, densely built, snow-class, leaf-off-candidate.
    A proportional draw would put four snow crops in the sample and G-DEPLOY
    would rule on a denominator of four, which §5 exists to prevent;
  * the strata that are expected to **fail** are enumerated and sampled
    thinly rather than dropped: crops whose acquisition window predates the
    S2 epoch, and crops with no usable acquisition metadata at all. Both
    default to abstention, and a pilot that omitted them would be unable to
    show that they do.
"""
from __future__ import annotations

import argparse
import json
import random
from collections import Counter, defaultdict
from pathlib import Path

import pandas as pd

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from data.aerial.corpus.s2in_v1 import S2_EPOCH_START, resolve_reference_date

SEED = 20260810
TARGET_N = 400

WATER_CLASSES = ("permanent_water", "herbaceous_wetland")
WATER_T = 0.05
BUILT_T = 0.35
LEAF_OFF_MONTHS = (11, 12, 1, 2, 3)

# quotas for the cells a proportional draw would starve
QUOTAS = {
    "water_dynamic": 45,
    "dense_settlement": 45,
    "snow_class": 25,
    "leaf_off_candidate": 25,
    "unresolvable_reference": 20,
    "unpairable_pre_s2": 20,
}


def crop_meta(corpus: Path, crop_id: str, block: str) -> dict | None:
    for path in (corpus / "crops" / block).rglob(f"{crop_id}.json"):
        try:
            return json.loads(path.read_text())
        except (OSError, ValueError):
            return None
    return None


def strata_of(record: dict, meta: dict, entropy_cuts) -> dict:
    slots = record["slots"]
    cover = slots["cover_proportions"]["value"] or {}
    entropy = slots["entropy_bits"]["value"]
    metadata = record["metadata"]

    try:
        reference = resolve_reference_date(
            {k: metadata[k]["value"] for k in
             ("acquired_start", "acquired_end", "acquired_precision")})
        resolvable = True
        reference_precision = reference.precision
        window_end = reference.window[1]
    except ValueError:
        resolvable = False
        reference_precision = "unresolved"
        window_end = None

    water = sum(cover.get(c, 0.0) for c in WATER_CLASSES)
    month = None
    start = metadata["acquired_start"]["value"]
    if isinstance(start, str) and len(start) >= 7 \
            and metadata["acquired_precision"]["value"] in ("day", "month"):
        month = int(start[5:7])

    tercile = ("low" if entropy is None or entropy < entropy_cuts[0]
               else "mid" if entropy < entropy_cuts[1] else "high")
    return {
        "block": record["metadata"]["region_block"]["value"],
        "acquired_precision": metadata["acquired_precision"]["value"],
        "reference_precision": reference_precision,
        "entropy_tercile": tercile,
        "resolvable_reference": resolvable,
        "pairable": bool(window_end and window_end >= S2_EPOCH_START),
        "water_dynamic": water >= WATER_T,
        "dense_settlement": cover.get("built_up", 0.0) >= BUILT_T,
        "snow_class": cover.get("snow_and_ice", 0.0) > 0,
        "leaf_off_candidate": month in LEAF_OFF_MONTHS,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--corpus", required=True, type=Path)
    parser.add_argument("--captions", required=True, type=Path)
    parser.add_argument("--gold", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--n", type=int, default=TARGET_N)
    args = parser.parse_args()

    frame = pd.read_parquet(args.captions)
    records = {row.crop_id: json.loads(row.ccr_v2)
               for row in frame.itertuples()}
    blocks = dict(zip(frame.crop_id, frame.block))
    entropies = sorted(r["slots"]["entropy_bits"]["value"] or 0.0
                       for r in records.values())
    cuts = (entropies[len(entropies) // 3],
            entropies[2 * len(entropies) // 3])

    gold_ids = {json.loads(line)["crop_id"]
                for line in args.gold.read_text().splitlines() if line.strip()}

    rows = []
    for crop_id, record in records.items():
        meta = crop_meta(args.corpus, crop_id, blocks[crop_id])
        if meta is None:
            continue
        row = strata_of(record, meta, cuts)
        row.update(crop_id=crop_id, gold=crop_id in gold_ids,
                   bbox=meta["bbox"], crs=meta["crs"],
                   centroid_lonlat=meta["centroid_lonlat"],
                   acquired_start=meta.get("acquired_start"),
                   acquired_end=meta.get("acquired_end"),
                   acquired_precision=meta.get("acquired_precision"),
                   png_path=meta.get("png_path"))
        rows.append(row)

    rng = random.Random(SEED)
    chosen: dict[str, str] = {}          # crop_id -> why it was drawn

    for row in rows:
        if row["gold"] and row["pairable"]:
            chosen[row["crop_id"]] = "gold_pairable"

    for cell, quota in QUOTAS.items():
        if cell == "unresolvable_reference":
            pool = [r for r in rows if not r["resolvable_reference"]]
        elif cell == "unpairable_pre_s2":
            pool = [r for r in rows
                    if r["resolvable_reference"] and not r["pairable"]]
        else:
            pool = [r for r in rows if r[cell] and r["pairable"]]
        pool = [r for r in pool if r["crop_id"] not in chosen]
        rng.shuffle(pool)
        for row in pool[:quota]:
            chosen[row["crop_id"]] = cell

    # the balanced remainder, spread over block x reference-precision x
    # entropy tercile so the ordinary population is not all one thing
    remainder = args.n - len(chosen)
    if remainder > 0:
        cells: dict[tuple, list] = defaultdict(list)
        for row in rows:
            if row["crop_id"] in chosen or not row["pairable"]:
                continue
            cells[(row["block"], row["reference_precision"],
                   row["entropy_tercile"])].append(row)
        keys = sorted(cells)
        for pool in cells.values():
            rng.shuffle(pool)
        cursor = 0
        while remainder > 0 and any(cells[k] for k in keys):
            pool = cells[keys[cursor % len(keys)]]
            cursor += 1
            if pool:
                chosen[pool.pop()["crop_id"]] = "balanced"
                remainder -= 1

    by_id = {r["crop_id"]: r for r in rows}
    sample = [dict(by_id[c], draw_reason=why) for c, why in chosen.items()]
    sample.sort(key=lambda r: r["crop_id"])

    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "seed_sample.json").write_text(
        json.dumps({"seed": SEED, "n": len(sample),
                    "entropy_cuts": list(cuts),
                    "quotas": QUOTAS, "frame": str(args.captions),
                    "crops": sample}, indent=1, default=str))

    report = {
        "frame_size": len(rows),
        "sample_size": len(sample),
        "draw_reason": dict(Counter(r["draw_reason"] for r in sample)),
        "block": dict(Counter(r["block"] for r in sample)),
        "reference_precision": dict(Counter(r["reference_precision"]
                                            for r in sample)),
        "entropy_tercile": dict(Counter(r["entropy_tercile"] for r in sample)),
        "gold_in_sample": sum(1 for r in sample if r["gold"]),
        "gold_total": len(gold_ids),
        "gold_unpairable": sorted(
            r["crop_id"] for r in rows if r["gold"] and not r["pairable"]),
        "frame_pairable": sum(1 for r in rows if r["pairable"]),
        "frame_unresolvable_reference": sum(
            1 for r in rows if not r["resolvable_reference"]),
        "rare_cells_in_sample": {
            cell: sum(1 for r in sample if r.get(cell))
            for cell in ("water_dynamic", "dense_settlement", "snow_class",
                         "leaf_off_candidate")},
    }
    (args.out / "seed_sample_report.json").write_text(
        json.dumps(report, indent=1))
    print(json.dumps(report, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
