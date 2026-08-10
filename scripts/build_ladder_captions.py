#!/usr/bin/env python
"""Render the E-ladder caption columns from ccr_v3 records.

    python scripts/build_ladder_captions.py --captions-run <dir> \
        --enrichment <dir> --out reports/ladder_captions --seed 0

Produces one parquet with a row per crop and the columns the arms read:
`caption_e1` (canonical fixed rendering), `caption_e2` (paraphrase of the
same slots), `caption_hr` (the Phase-A view), `caption_deploy` (D1-eligible
facts only) and `caption_shuffled` (E1 deranged within block). The canonical
tuple and both hashes ride along so the entropy floor, the shuffle dose and
the render cache all key on the same thing the trainer conditioned on.

Slots come from migrating the shipped `ccr_v2` record and joining whatever
enrichment exists for that crop. A crop with no enrichment is not dropped -
it renders from the slots it has, which is the honest-missingness rule, and
the coverage is reported so a thin arm is visible rather than assumed.
"""
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from data.aerial.corpus.captions_v3 import (  # noqa: E402
    CAPTION_POLICY_VERSION, canonical_atoms_v3, render_deploy, render_hr,
    render_seed_for,
)
from data.aerial.corpus.ccr_v2 import ccr_v2_from_v1  # noqa: E402
from data.aerial.corpus.ccr_v3 import build_record, ccr_v3_from_v2  # noqa: E402
from data.aerial.corpus.deploy_profile import ApprovalRegistry  # noqa: E402


def derange(rows, seed):
    sys.path.insert(0, "/ceph/grid/home/jd3099/projects/semantic_conditioning")
    from semcond.eladder.arms import derange_within_blocks, shuffle_dose

    assignment = derange_within_blocks(rows, seed=seed)
    return assignment, shuffle_dose(rows, assignment)


def main() -> int:
    import pandas as pd

    parser = argparse.ArgumentParser()
    parser.add_argument("--captions-run", required=True, type=Path)
    parser.add_argument("--enrichment", default=None,
                        help="comma-separated slot directories, later ones "
                             "winning; the DEM and OSM halves run as separate "
                             "stages so they arrive separately")
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args()

    enrichment_dirs = [Path(d) for d in (args.enrichment or "").split(",")
                       if d.strip()]
    frames = [pd.read_parquet(p)
              for p in sorted(args.captions_run.glob("captions-*.parquet"))]
    source = pd.concat(frames, ignore_index=True)
    approvals = ApprovalRegistry([])          # nothing approved yet: D1 v0

    rows = []
    coverage = Counter()
    for record in source.to_dict(orient="records"):
        crop_id = record["crop_id"]
        v3 = ccr_v3_from_v2(json.loads(record["ccr_v2"]))
        slots = dict(v3["slots"])
        for directory in enrichment_dirs:
            path = directory / f"{crop_id}.json"
            if not path.exists():
                continue
            extra = json.loads(path.read_text()).get("slots") or {}
            for name, made in extra.items():
                if made.get("measurement") is not None:
                    slots[name] = made
        v3 = build_record(crop_id, slots)
        for name in slots:
            coverage[name] += 1

        hr = render_hr(v3)
        e1 = render_hr(v3, render_seed=0)
        # a STABLE hash: Python's `hash` is salted per process, so using it
        # here would have made caption_e2 different on every run of a stage
        # whose whole promise is that it is reproducible
        e2 = render_hr(v3, render_seed=1 + (render_seed_for(crop_id) % 997))
        deploy = render_deploy(v3, approvals=approvals)
        rows.append({
            "crop_id": crop_id, "block": record["block"],
            "caption_e1": e1["text"], "caption_e2": e2["text"],
            "caption_hr": hr["text"], "caption_deploy": deploy["text"],
            "canonical_tuple": "|".join(f"{a}={b}" for a, b in
                                        canonical_atoms_v3(v3)),
            "deploy_tuple": "|".join(f"{a}={b}" for a, b in
                                     canonical_atoms_v3(v3, side="deploy",
                                                        approvals=approvals)),
            "abstained": ";".join(deploy["abstained"]),
            "semantic_hash": v3["semantic_hash"],
            "evidence_hash": v3["evidence_hash"],
            "slots_used_hr": ";".join(hr["slots_used"]),
            "caption_policy_version": CAPTION_POLICY_VERSION,
            # the record itself, so the trainer can re-render under per-slot
            # dropout (Stage P) and per-step paraphrase (E2) instead of
            # reading frozen strings
            "ccr_v3": json.dumps(v3, sort_keys=True, default=str),
        })

    assignment, dose = derange(rows, args.seed)
    owner = {row["caption_e1"]: row["crop_id"] for row in rows}
    for row in rows:
        row["caption_shuffled"] = assignment[row["crop_id"]]
        # the donor's id, so per-slot dropout on the shuffled arm can
        # re-render the donor's record rather than mangle its string
        row["shuffled_from"] = owner[row["caption_shuffled"]]

    frame = pd.DataFrame(rows)
    args.out.mkdir(parents=True, exist_ok=True)
    frame.to_parquet(args.out / "ladder_captions.parquet", index=False)

    # determinism: re-render a subsample and compare. The renderer draws
    # through random.Random, whose stream is stable for a fixed seed within an
    # interpreter but is not guaranteed across versions - so an interpreter
    # upgrade that silently changes a caption fails here instead of shipping.
    recheck = []
    for row in rows[::max(len(rows) // 50, 1)][:50]:
        record = json.loads(row["ccr_v3"])
        crop_id = row["crop_id"]
        recheck.append(
            render_hr(record, render_seed=0)["text"] == row["caption_e1"]
            and render_hr(record, render_seed=1 + (render_seed_for(crop_id)
                                                   % 997))["text"]
            == row["caption_e2"])

    tuples = Counter(frame.canonical_tuple)
    total = sum(tuples.values())
    import math
    entropy = -sum((c / total) * math.log2(c / total) for c in tuples.values())
    report = {
        "n": len(frame), "seed": args.seed,
        "caption_policy_version": CAPTION_POLICY_VERSION,
        "slot_coverage": dict(coverage.most_common()),
        "distinct_canonical_tuples": len(tuples),
        "canonical_entropy_bits": round(entropy, 4),
        "distinct_e1_strings": frame.caption_e1.nunique(),
        "distinct_e2_strings": frame.caption_e2.nunique(),
        "shuffle_dose": round(dose, 4),
        "mean_words_e1": round(frame.caption_e1.str.split().str.len().mean(), 2),
        "mean_words_hr": round(frame.caption_hr.str.split().str.len().mean(), 2),
        "mean_words_deploy": round(
            frame.caption_deploy.str.split().str.len().mean(), 2),
        "empty_deploy_captions": int((frame.caption_deploy == "").sum()),
        "shuffled_donor_is_self": int(
            (frame.crop_id == frame.shuffled_from).sum()),
        "blocks": dict(Counter(frame.block)),
        "determinism": {"rechecked": len(recheck),
                        "identical": int(sum(recheck)),
                        "ok": bool(recheck) and all(recheck)},
        "slot_coverage_fraction": {
            name: round(count / max(len(frame), 1), 4)
            for name, count in coverage.most_common()},
    }
    (args.out / "ladder_captions_report.json").write_text(
        json.dumps(report, indent=1))
    print(json.dumps(report, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
