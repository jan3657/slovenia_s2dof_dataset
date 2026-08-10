#!/usr/bin/env python
"""Choose the `terrain` slot's bin edges against the gold labels (D-019).

    python scripts/calibrate_terrain_bins.py --corpus <pilot50k> \
        --gold <gold_labels.jsonl> --out reports/terrain_calibration

The four bins flat/rolling/hilly/steep are a *policy* over a measured median
slope, and a policy has to be answerable to something. The 100 gold crops
carry an independent human terrain judgement made from pixels alone, which is
the only terrain truth this programme has.

Fitting and reporting are split, because a threshold chosen on the same crops
it is scored on reports its own overfitting as accuracy: the crops are split
50/50 by a seeded hash of the crop id, edges are chosen by exhaustive search
on the fit half, and the number that goes in the record is the **held-out**
agreement.
"""
from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from data.aerial.corpus.dem_terrain import read_terrain  # noqa: E402
from data.aerial.corpus.s2in_io import apply_gdal_env  # noqa: E402

CLASSES = ("flat", "rolling", "hilly", "steep")
MARKERS = (
    ("steep", ("steep", "alpine", "mountain", "cliff")),
    ("hilly", ("hilly", "hill country", "dissected", "upland", "gorge")),
    ("rolling", ("rolling", "undulating", "sloping", "slope")),
    ("flat", ("flat", "plain", "lowland", "polder", "level", "valley floor",
              "floodplain", "water level")),
)


def gold_class(text: str) -> str | None:
    lowered = str(text or "").lower()
    for name, markers in MARKERS:
        if any(marker in lowered for marker in markers):
            return name
    return None


def half(crop_id: str) -> str:
    digest = hashlib.sha256(crop_id.encode()).hexdigest()
    return "fit" if int(digest[:8], 16) % 2 == 0 else "held_out"


def classify(slope: float, edges) -> str:
    for name, upper in zip(CLASSES, list(edges) + [float("inf")]):
        if slope < upper:
            return name
    return CLASSES[-1]


def agreement(rows, edges) -> float:
    hit = sum(1 for r in rows if classify(r["slope"], edges) == r["gold"])
    return hit / len(rows) if rows else 0.0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--corpus", required=True, type=Path)
    parser.add_argument("--gold", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    apply_gdal_env()

    rows = []
    misses = []
    for line in args.gold.read_text().splitlines():
        if not line.strip():
            continue
        record = json.loads(line)
        crop_id, block = record["crop_id"], record["block"]
        found = list((args.corpus / "crops" / block).rglob(f"{crop_id}.json"))
        target = gold_class(record.get("terrain"))
        if not found or target is None:
            misses.append(crop_id)
            continue
        meta = json.loads(found[0].read_text())
        made = read_terrain(meta)
        if made["measurement"] is None:
            misses.append(crop_id)
            continue
        rows.append({"crop_id": crop_id, "block": block, "gold": target,
                     "slope": made["measurement"]["slope_p50_deg"],
                     "slope_p90": made["measurement"]["slope_p90_deg"],
                     "relief": made["measurement"]["relief_m"],
                     "half": half(crop_id)})

    fit = [r for r in rows if r["half"] == "fit"]
    held = [r for r in rows if r["half"] == "held_out"]

    grid = [round(x * 0.5, 1) for x in range(1, 61)]      # 0.5 .. 30 degrees
    best, best_score = None, -1.0
    for edges in itertools.combinations(grid, 3):
        score = agreement(fit, edges)
        if score > best_score:
            best, best_score = edges, score

    def median_slope(name):
        values = sorted(r["slope"] for r in rows if r["gold"] == name)
        return round(values[len(values) // 2], 2) if values else None

    report = {
        "n_scored": len(rows), "n_skipped": len(misses), "skipped": misses,
        "fit_n": len(fit), "held_out_n": len(held),
        "chosen_edges_deg": list(best),
        "fit_agreement": round(best_score, 4),
        "held_out_agreement": round(agreement(held, best), 4),
        "gold_distribution": dict(Counter(r["gold"] for r in rows)),
        "predicted_distribution": dict(Counter(
            classify(r["slope"], best) for r in rows)),
        "confusion": dict(Counter(
            f"{r['gold']}->{classify(r['slope'], best)}" for r in rows
        ).most_common()),
        "median_slope_by_gold_class": {name: median_slope(name)
                                       for name in CLASSES},
    }
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "terrain_bins.json").write_text(json.dumps(report, indent=1))
    (args.out / "per_crop.json").write_text(json.dumps(rows, indent=1))
    print(json.dumps({k: v for k, v in report.items() if k != "skipped"},
                     indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
