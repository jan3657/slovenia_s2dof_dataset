#!/usr/bin/env python
"""G-DEPLOY: per-family calibration and approval over the P-S2 stacks.

    python scripts/g_deploy_calibrate.py --ps2 <ps2_pilot> \
        --gold <gold_labels.jsonl> --out reports/g_deploy

For each deploy-derived fact family this reports the pair `protocol_g_deploy.md`
approves - the estimator and the emission threshold - together with
precision-when-emitted, coverage, recall where a denominator exists, calibration
error, and the per-stratum breakdown. A family is ruled on only when positive
support reaches 50 emitted instances and the Wilson 95% half-width on precision
is at or below 0.05; otherwise it is **UNDERPOWERED**, defaults to abstention,
and stays in the report so the top-up sampler can find it.

Truth is the gold labels, which describe the HR image. That matters for
*time-varying* families: gold is only valid truth for snow or phenology when
the reference date is pinned to the acquisition, so those families are scored
inside the `day`/`month` reference-precision stratum and abstain outside it.
Static families (water present, vegetated) are scored on the whole pairable
set. This is the evidence-not-truth rule applied to time as well as to source:
the S2 stack never scores itself.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from data.aerial.corpus.s2_temporal import FACT_FAMILIES, s2_temporal_slot  # noqa: E402

SUPPORT_MIN = 50
WILSON_HALF_WIDTH_MAX = 0.05
PRECISION_TARGET = 0.95

# how the gold labels evidence each family, and whether the family is
# time-varying (so gold is only truth where the reference date is pinned)
GOLD_MARKERS = {
    "snow_at_window": (("snow", "ice", "snow-covered", "snowfield"), True),
    "leaf_off_at_window": (("leaf-off", "leaf off", "bare branches",
                            "leafless", "winter"), True),
    "water_present": (("river", "lake", "reservoir", "pond", "water",
                       "sea", "estuary", "lagoon", "canal", "stream",
                       "inlet", "surf"), False),
    "vegetated_at_window": (("forest", "woodland", "grass", "pasture",
                             "crop", "vegetation", "meadow", "bush",
                             "trees", "canopy", "green"), False),
}
TIME_VARYING_PRECISIONS = ("day", "month")


def wilson(hits: int, total: int, z: float = 1.96):
    if total == 0:
        return 0.0, 1.0
    p = hits / total
    d = 1 + z * z / total
    centre = (p + z * z / (2 * total)) / d
    half = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / d
    return max(0.0, centre - half), min(1.0, centre + half)


def gold_says(record: dict, family: str) -> bool:
    markers, _ = GOLD_MARKERS[family]
    blob = " ".join(str(v) for v in record.values()).lower()
    return any(marker in blob for marker in markers)


def ece(pairs, bins: int = 10) -> float | None:
    if not pairs:
        return None
    total, error = len(pairs), 0.0
    for b in range(bins):
        lo, hi = b / bins, (b + 1) / bins
        chunk = [(c, y) for c, y in pairs if lo <= c < hi or
                 (b == bins - 1 and c == 1.0)]
        if not chunk:
            continue
        mean_conf = sum(c for c, _ in chunk) / len(chunk)
        accuracy = sum(1 for _, y in chunk if y) / len(chunk)
        error += (len(chunk) / total) * abs(mean_conf - accuracy)
    return round(error, 4)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--ps2", required=True, type=Path)
    parser.add_argument("--gold", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()

    gold = {json.loads(line)["crop_id"]: json.loads(line)
            for line in args.gold.read_text().splitlines() if line.strip()}

    rows = []
    stack_stats = Counter()
    for manifest_path in sorted((args.ps2 / "stacks").rglob("*.manifest.json")):
        manifest = json.loads(manifest_path.read_text())
        crop_id = manifest["crop_id"]
        stack_stats[manifest.get("status", "?")] += 1
        if manifest.get("status") != "built" or manifest.get("n_valid", 0) == 0:
            continue
        with np.load(manifest_path.with_suffix("").with_suffix(".npz")) as npz:
            made = s2_temporal_slot(npz["bands"], npz["scl"],
                                    npz["frame_valid"], manifest)
        interpretation = made.get("interpretation") or {}
        rows.append({
            "crop_id": crop_id, "block": manifest["block"],
            "n_valid": manifest["n_valid"],
            "reference_precision":
                manifest.get("target_reference_date_precision"),
            "reference_source": manifest.get("target_reference_date_source"),
            "draw_reason": manifest.get("draw_reason"),
            "gold": crop_id in gold,
            "confidence": (made.get("confidence") or {}).get("value"),
            **{f: interpretation.get(f) for f in FACT_FAMILIES},
            "measurement": made.get("measurement"),
        })

    families = {}
    for family in FACT_FAMILIES:
        _, time_varying = GOLD_MARKERS[family]
        scored = [r for r in rows if r["gold"]
                  and r[family] is not None
                  and (not time_varying
                       or r["reference_precision"] in TIME_VARYING_PRECISIONS)]
        emitted = [r for r in scored if r[family] is True]
        hits = sum(1 for r in emitted if gold_says(gold[r["crop_id"]], family))
        low, high = wilson(hits, len(emitted))
        half = (high - low) / 2

        truth_positive = [r for r in scored
                          if gold_says(gold[r["crop_id"]], family)]
        recall = (sum(1 for r in truth_positive if r[family] is True)
                  / len(truth_positive)) if truth_positive else None

        by_stratum = defaultdict(lambda: [0, 0])
        for r in emitted:
            key = f"{r['block']}|{r['reference_precision']}"
            by_stratum[key][1] += 1
            if gold_says(gold[r["crop_id"]], family):
                by_stratum[key][0] += 1

        powered = len(emitted) >= SUPPORT_MIN and half <= WILSON_HALF_WIDTH_MAX
        precision = hits / len(emitted) if emitted else None
        families[family] = {
            "time_varying": time_varying,
            "scored_population": len(scored),
            "emitted": len(emitted),
            "coverage": round(len(emitted) / len(scored), 4) if scored else None,
            "precision_when_emitted": round(precision, 4)
            if precision is not None else None,
            "precision_ci95": [round(low, 4), round(high, 4)],
            "wilson_half_width": round(half, 4),
            "recall": round(recall, 4) if recall is not None else None,
            "ece": ece([(r["confidence"] or 0.0,
                         gold_says(gold[r["crop_id"]], family))
                        for r in emitted]),
            "support_rule": {"support_min": SUPPORT_MIN,
                             "half_width_max": WILSON_HALF_WIDTH_MAX},
            "status": ("APPROVED" if powered and precision is not None
                       and precision >= PRECISION_TARGET
                       else "REJECTED" if powered else "UNDERPOWERED"),
            "per_stratum": {k: {"hits": v[0], "emitted": v[1]}
                            for k, v in sorted(by_stratum.items())},
        }

    report = {
        "profile": "D1",
        "estimator": "s2_indices@v1",
        "precision_target": PRECISION_TARGET,
        "stacks": dict(stack_stats),
        "usable_stacks": len(rows),
        "gold_stacks": sum(1 for r in rows if r["gold"]),
        "reference_precision": dict(Counter(r["reference_precision"]
                                            for r in rows)),
        "families": families,
        "note": ("Truth is the gold labels, which describe the HR image. "
                 "Time-varying families are scored only where the reference "
                 "date is pinned to the acquisition (day/month precision) "
                 "and abstain elsewhere; the S2 stack never scores itself."),
    }
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "g_deploy_round1.json").write_text(json.dumps(report, indent=1))
    slim = [{k: v for k, v in r.items() if k != "measurement"} for r in rows]
    (args.out / "per_crop_facts.json").write_text(json.dumps(slim, indent=1))
    print(json.dumps({k: v for k, v in report.items()
                      if k != "note"}, indent=1)[:4000])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
