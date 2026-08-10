#!/usr/bin/env python
"""Pre-declare the G-DEPLOY calibration split, before any threshold moves.

    python scripts/g_deploy_declare_split.py --ps2 <ps2_pilot> \
        --gold <gold_labels.jsonl> --out reports/g_deploy

Writes `split_declaration.json`: the rule, the seed, and the resulting
assignment for every crop that can be scored. It is written and committed
*first*, so that a threshold fitted afterwards cannot have been chosen with
the evaluation half in view. The terrain bins were calibrated this way and
the settlement bins were refused on the same grounds; this makes the
discipline mechanical for G-DEPLOY too.

The rule is a seeded hash of the crop id, so it is reproducible, independent
of file order, and cannot be nudged by re-running.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

SPLIT_SEED = "g_deploy_round1_2026-08-10"


def half_of(crop_id: str, seed: str = SPLIT_SEED) -> str:
    digest = hashlib.sha256(f"{seed}:{crop_id}".encode()).hexdigest()
    return "fit" if int(digest[:8], 16) % 2 == 0 else "held_out"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--ps2", required=True, type=Path)
    parser.add_argument("--gold", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()

    gold = {json.loads(line)["crop_id"]
            for line in args.gold.read_text().splitlines() if line.strip()}
    rows = []
    for path in sorted((args.ps2 / "stacks").rglob("*.manifest.json")):
        manifest = json.loads(path.read_text())
        if manifest["crop_id"] not in gold:
            continue
        rows.append({
            "crop_id": manifest["crop_id"], "block": manifest["block"],
            "status": manifest.get("status"),
            "n_valid": manifest.get("n_valid", 0),
            "reference_precision":
                manifest.get("target_reference_date_precision"),
            "half": half_of(manifest["crop_id"]),
        })

    scoreable = [r for r in rows if r["status"] == "built" and r["n_valid"]]
    declaration = {
        "rule": "sha256(f'{seed}:{crop_id}')[:8] % 2 == 0 -> fit",
        "seed": SPLIT_SEED,
        "declared_before": "any change to any estimator threshold",
        "n_gold_with_stack": len(rows),
        "n_scoreable": len(scoreable),
        "halves": dict(Counter(r["half"] for r in scoreable)),
        "halves_by_block": {
            block: dict(Counter(r["half"] for r in scoreable
                                if r["block"] == block))
            for block in sorted({r["block"] for r in scoreable})},
        "halves_by_reference_precision": {
            precision: dict(Counter(r["half"] for r in scoreable
                                    if r["reference_precision"] == precision))
            for precision in sorted({str(r["reference_precision"])
                                     for r in scoreable})},
        "assignment": {r["crop_id"]: r["half"] for r in sorted(
            rows, key=lambda r: r["crop_id"])},
    }
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "split_declaration.json").write_text(
        json.dumps(declaration, indent=1))
    print(json.dumps({k: v for k, v in declaration.items()
                      if k != "assignment"}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
