"""
data/slovenia/export_synth_viewer.py  —  visual QC of the synthetic-LR branch (schema v5)
==========================================================================================
Per cell, write a side-by-side panel so a human can sanity-check the synthetic chain:

    [ HR @2.5 m ] [ synth LR (pre-harm, linear) ] [ synth LR (harmonized) ] [ real S2 lr_coreg ] [ |synth−real| ]

The |synth−real| panel is shown for context only — synth and real are BOTH aligned to HR, so this
difference is dominated by temporal/content mismatch + harmonization residual, NOT by degradation
error. It is deliberately NOT used to tune σ (see docs). Summary stats are printed per cell.

    source scripts/_env.sh
    python -m data.slovenia.export_synth_viewer --cells brezice_00,celje_00 --debug-from-sidecar
    python -m data.slovenia.export_synth_viewer --n 8
"""

from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from data.slovenia.synthetic_s2_degradation import linear_to_srgb, degrade
from data.slovenia.synthetic_config import SynthConfig

log = logging.getLogger("export_synth_viewer")
GAIN = 3.5          # reflectance→display gain (matches build_pair.py preview)
TILE = 256          # display size per panel
# pre-harm = the degradation chain with harmonization + noise OFF (linear-light blurred/downsampled HR).
# Recomputed on the fly so the QC panel shows the TRUE pre-harm even when the production sidecar (no
# --debug) didn't store lr_synth_unharmonized — otherwise that panel silently duplicates the harmonized one.
_PREHARM_CFG = SynthConfig(harmonization_mode="none", noise_enabled=False, noise_mode="none")


def _recompute_preharm(hr_chw):
    return degrade(np.asarray(hr_chw, np.float32), _PREHARM_CFG, kind="rgb")["lr_synth"]


def _disp_refl(chw):
    a = np.clip(np.asarray(chw, np.float32) * GAIN, 0, 1).transpose(1, 2, 0)
    return Image.fromarray((a * 255).astype(np.uint8)).resize((TILE, TILE), Image.NEAREST)


def _disp_linear(chw):
    a = np.clip(linear_to_srgb(np.asarray(chw, np.float32)), 0, 1).transpose(1, 2, 0)
    return Image.fromarray((a * 255).astype(np.uint8)).resize((TILE, TILE), Image.NEAREST)


def _disp_srgb(chw):
    a = np.clip(np.asarray(chw, np.float32), 0, 1).transpose(1, 2, 0)
    return Image.fromarray((a * 255).astype(np.uint8)).resize((TILE, TILE), Image.LANCZOS)


def _disp_diff(a, b):
    d = np.abs(np.asarray(a, np.float32) - np.asarray(b, np.float32)).mean(0)
    d = np.clip(d * GAIN * 2, 0, 1)
    return Image.fromarray((d * 255).astype(np.uint8)).resize((TILE, TILE), Image.NEAREST).convert("RGB")


def panel_for(name, pairs_dir: Path, out_dir: Path, prefer_sidecar: bool):
    main = np.load(pairs_dir / f"{name}.npz", allow_pickle=True)
    side_p = pairs_dir / f"{name}.synth.npz"
    side = np.load(side_p, allow_pickle=True) if side_p.exists() else None
    src = side if (prefer_sidecar and side is not None) else main
    if "lr_synth" not in src and side is not None and "lr_synth" in side:
        src = side
    if "lr_synth" not in src:
        log.warning("  %s: no lr_synth (run gen_synth_lr first) → skip", name); return None

    hr = main["hr_2.5"]; real = main["lr_coreg"]; synth = src["lr_synth"]
    unh = src["lr_synth_unharmonized"] if "lr_synth_unharmonized" in src.files else None
    if unh is None:                       # production sidecars don't store debug intermediates —
        unh = _recompute_preharm(hr)      # recompute the TRUE pre-harm so it isn't a copy of harmonized

    imgs = [("HR 2.5m (sRGB)", _disp_srgb(hr)),
            ("synth pre-harm (linear)", _disp_linear(unh)),
            ("synth LR (harmonized)", _disp_refl(synth)),
            ("real S2 lr_coreg", _disp_refl(real)),
            ("|synth-real| (content)", _disp_diff(synth, real))]
    pad, lab = 8, 18
    W = len(imgs) * TILE + (len(imgs) + 1) * pad
    canvas = Image.new("RGB", (W, TILE + lab + 2 * pad), (245, 245, 245))
    d = ImageDraw.Draw(canvas)
    x = pad
    for title, im in imgs:
        canvas.paste(im, (x, lab + pad))
        d.text((x, 4), title, fill=(20, 20, 20))
        x += TILE + pad
    out_dir.mkdir(parents=True, exist_ok=True)
    canvas.save(out_dir / f"synth_{name}.png")

    sm = [float(np.median(synth[b])) for b in range(3)]
    rm = [float(np.median(real[b])) for b in range(3)]
    log.info("  %s: synth_med=%s real_med=%s  synth_range[%.3f,%.3f]",
             name, [round(v, 3) for v in sm], [round(v, 3) for v in rm],
             float(synth.min()), float(synth.max()))
    return name


def main(args):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    corpus = Path(args.corpus); pairs = corpus / "pairs"
    out_dir = Path(args.out)
    if args.cells:
        names = args.cells.split(",")
    else:
        names = [p.stem.replace(".synth", "") for p in sorted(pairs.glob("*.synth.npz"))][:args.n]
        if not names:
            names = sorted(p.stem for p in pairs.glob("*.npz"))[:args.n]
    log.info("rendering %d synth viewer panels → %s", len(names), out_dir)
    done = [panel_for(n, pairs, out_dir, args.debug_from_sidecar) for n in names]
    done = [d for d in done if d]
    print(f"\nwrote {len(done)} panels → {out_dir}")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--corpus", default="data/sat_data/slovenia_corpus")
    p.add_argument("--out", default="reports/assets/synth_viewer")
    p.add_argument("--cells", default=None, help="comma list (default: cells with sidecars / first N)")
    p.add_argument("--n", type=int, default=8)
    p.add_argument("--debug-from-sidecar", dest="debug_from_sidecar", action="store_true",
                   help="prefer the .synth.npz sidecar (has lr_synth_unharmonized for the pre-harm panel)")
    main(p.parse_args())
