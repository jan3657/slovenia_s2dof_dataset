"""
tools/validation_probe/example_consume.py — minimal dataset-consumption EXAMPLE (not a trainer)
================================================================================================
Shows the downstream consumption contract for schema-v5 (see ../../docs/CONSUMPTION_CONTRACT.md):
how to read a corpus pair + its synthetic sidecar and assemble supervised / domain branches. This is
an EXAMPLE for the modelling repo to copy — it deliberately does NO training and defines NO model.

    source scripts/_env.sh
    python -m tools.validation_probe.example_consume --name brezice_00
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np

CORPUS = "data/sat_data/slovenia_corpus"


def load_pair(corpus: Path, name: str):
    """Return the schema-v5 branches for one tile. Sidecar is the source of truth for lr_synth;
    fall back to lr_coreg if no synth sidecar exists (configurable downstream)."""
    main = np.load(corpus / "pairs" / f"{name}.npz", allow_pickle=True)
    meta = json.loads(str(main["meta"]))                # original corpus meta (no v5 fields)
    hr = main["hr_2.5"].astype(np.float32)              # [3,512,512] DOF sRGB in [0,1]
    lr_coreg = main["lr_coreg"].astype(np.float32)      # [3,128,128] real S2 reflectance (NOT aligned)

    side = corpus / "pairs" / f"{name}.synth.npz"
    lr_synth = None
    if side.exists():
        sz = np.load(side, allow_pickle=True)
        lr_synth = sz["lr_synth"].astype(np.float32)    # [3,128,128] reflectance
        meta = json.loads(str(sz["meta"]))              # v5 metadata (temporal gap, provenance) is HERE
    elif "lr_synth" in main.files:                      # future embed mode → v5 meta is in main
        lr_synth = main["lr_synth"].astype(np.float32)

    return {
        "hr_2.5": hr,
        "lr_synth": lr_synth,                           # pixel-faithful supervision LR (or None)
        "lr_coreg": lr_coreg,                           # real-domain LR (weak/domain loss only)
        "is_pixel_faithful": lr_synth is not None,
        "temporal_gap_days": meta.get("temporal_gap_days"),
        "hr_acquisition_date_quality": meta.get("hr_acquisition_date_quality"),
        "s2_cloud_fraction": meta.get("s2_cloud_fraction"),
        "coreg_residual_px": meta.get("coreg_residual_px"),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--corpus", default=CORPUS)
    ap.add_argument("--name", default="brezice_00")
    a = ap.parse_args()
    p = load_pair(Path(a.corpus), a.name)
    print(f"tile {a.name}")
    for k in ("hr_2.5", "lr_synth", "lr_coreg"):
        v = p[k]
        print(f"  {k:10s} shape={None if v is None else v.shape} "
              f"range={'-' if v is None else f'[{v.min():.3f},{v.max():.3f}]'}")
    print(f"  is_pixel_faithful = {p['is_pixel_faithful']}  temporal_gap_days={p['temporal_gap_days']} "
          f"(quality={p['hr_acquisition_date_quality']})")
    print("\nRecommended downstream usage (see docs/CONSUMPTION_CONTRACT.md):")
    print("  • supervised SR / pixel loss : lr_synth → hr_2.5   (aligned by construction)")
    print("  • real-domain branch         : lr_coreg → hr_2.5   (NO full pixel loss; weak/domain/cycle)")


if __name__ == "__main__":
    main()
