#!/usr/bin/env python
"""Fit each family's emission threshold on the pre-declared fit half only.

    python scripts/g_deploy_fit_thresholds.py --ps2 <ps2_pilot> \
        --gold <gold_labels.jsonl> --out reports/g_deploy

`protocol_g_deploy.md` §1 approves an (estimator, emission-policy) pair, and
§2 fixes the policy: the threshold is the one that achieves >=0.95
precision-when-emitted. This script chooses that threshold **on the fit half
of `split_declaration.json` and reports it on the held-out half**, which is
the only way the reported precision means anything. The split was written and
committed before this file changed any number.

Where the fit half cannot support a choice - too few positives, or no
threshold reaching the precision target - the family is left at its declared
default and reported as unfitted. A threshold invented from four crops would
be worse than the arbitrary one it replaced, because it would look earned.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from collections import Counter
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from data.aerial.corpus.s2_temporal import s2_temporal_slot  # noqa: E402

PRECISION_TARGET = 0.95
SUPPORT_MIN = 50
HALF_WIDTH_MAX = 0.05
MIN_FIT_POSITIVES = 8

# family -> (measurement series in the slot, gold markers, time-varying)
FAMILY_EVIDENCE = {
    "water_present": ("water_fraction",
                      ("river", "lake", "reservoir", "pond", "water", "sea",
                       "estuary", "lagoon", "canal", "stream", "inlet",
                       "surf", "marsh", "tidal"), False),
    "snow_at_window": ("snow_fraction",
                       ("snow", "ice", "snowfield"), True),
    "vegetated_at_window": ("ndvi",
                            ("forest", "woodland", "grass", "pasture", "crop",
                             "vegetation", "meadow", "bush", "trees",
                             "canopy", "green"), False),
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


def gold_says(record: dict, markers) -> bool:
    blob = " ".join(str(v) for v in record.values()).lower()
    return any(marker in blob for marker in markers)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--ps2", required=True, type=Path)
    parser.add_argument("--gold", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()

    split = json.loads((args.out / "split_declaration.json").read_text())
    halves = split["assignment"]
    gold = {json.loads(line)["crop_id"]: json.loads(line)
            for line in args.gold.read_text().splitlines() if line.strip()}

    observations = []
    for path in sorted((args.ps2 / "stacks").rglob("*.manifest.json")):
        manifest = json.loads(path.read_text())
        crop_id = manifest["crop_id"]
        if crop_id not in gold or manifest.get("status") != "built":
            continue
        if manifest.get("n_valid", 0) == 0:
            continue
        with np.load(path.with_suffix("").with_suffix(".npz")) as npz:
            made = s2_temporal_slot(npz["bands"], npz["scl"],
                                    npz["frame_valid"], manifest)
        measurement = made.get("measurement") or {}
        reference = measurement.get("reference_index")
        row = {"crop_id": crop_id, "block": manifest["block"],
               "half": halves.get(crop_id, "unassigned"),
               "reference_precision":
                   manifest.get("target_reference_date_precision"),
               "n_valid": manifest["n_valid"],
               "provider": manifest.get("provider", "earth_search")}
        for family, (series, _, _) in FAMILY_EVIDENCE.items():
            values = measurement.get(series) or []
            row[family] = (values[reference]
                           if reference is not None and reference < len(values)
                           else None)
        observations.append(row)

    report = {"split_seed": split["seed"], "precision_target": PRECISION_TARGET,
              "n_observations": len(observations),
              "providers": dict(Counter(o["provider"] for o in observations)),
              "families": {}}

    for family, (_, markers, time_varying) in FAMILY_EVIDENCE.items():
        usable = [o for o in observations if o[family] is not None]
        if time_varying:
            usable = [o for o in usable
                      if o["reference_precision"] in TIME_VARYING_PRECISIONS]
        for o in usable:
            o["_truth"] = gold_says(gold[o["crop_id"]], markers)

        fit = [o for o in usable if o["half"] == "fit"]
        held = [o for o in usable if o["half"] == "held_out"]
        positives = sum(1 for o in fit if o["_truth"])

        chosen, chosen_stats = None, None
        if positives >= MIN_FIT_POSITIVES:
            candidates = sorted({round(o[family], 4) for o in fit})
            best_coverage = -1
            for tau in candidates:
                emitted = [o for o in fit if o[family] >= tau]
                if not emitted:
                    continue
                hits = sum(1 for o in emitted if o["_truth"])
                precision = hits / len(emitted)
                if precision >= PRECISION_TARGET and \
                        len(emitted) > best_coverage:
                    chosen, best_coverage = tau, len(emitted)
                    chosen_stats = {"fit_emitted": len(emitted),
                                    "fit_precision": round(precision, 4)}

        entry = {"time_varying": time_varying,
                 "fit_n": len(fit), "fit_positives": positives,
                 "held_out_n": len(held),
                 "min_fit_positives": MIN_FIT_POSITIVES,
                 "chosen_tau": chosen, "fit_stats": chosen_stats}

        if chosen is not None and held:
            emitted = [o for o in held if o[family] >= chosen]
            hits = sum(1 for o in emitted if o["_truth"])
            truth_positive = [o for o in held if o["_truth"]]
            low, high = wilson(hits, len(emitted))
            precision = hits / len(emitted) if emitted else None
            entry.update({
                "held_out_emitted": len(emitted),
                "held_out_precision": round(precision, 4)
                if precision is not None else None,
                "held_out_ci95": [round(low, 4), round(high, 4)],
                "held_out_half_width": round((high - low) / 2, 4),
                "held_out_coverage": round(len(emitted) / len(held), 4),
                "held_out_recall": round(
                    sum(1 for o in truth_positive if o[family] >= chosen)
                    / len(truth_positive), 4) if truth_positive else None,
            })
            powered = (len(emitted) >= SUPPORT_MIN
                       and (high - low) / 2 <= HALF_WIDTH_MAX)
            entry["status"] = ("APPROVED" if powered and precision
                               and precision >= PRECISION_TARGET
                               else "REJECTED" if powered else "UNDERPOWERED")
        else:
            entry["status"] = "UNFITTED"
            entry["why"] = ("fewer than the minimum positives in the fit half"
                            if positives < MIN_FIT_POSITIVES
                            else "no threshold reached the precision target")
        report["families"][family] = entry

    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "threshold_fit.json").write_text(json.dumps(report, indent=1))
    print(json.dumps(report, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
