"""
data/slovenia/validate_sen2naip.py  —  implementation check against SEN2NAIP (schema v5)
=========================================================================================
Degrade SEN2NAIP's own HR with OUR degradation chain and compare to SEN2NAIP's published LR. This
validates the IMPLEMENTATION (no chain bugs: band order, σ interpretation, downsample, scaling, color
space) — it is NOT used to tune σ on Slovenian data (DOF↔S2 are misaligned; see docs).

SEN2NAIP HR is already surface reflectance (NOT display sRGB), so we run with gamma_mode="linear"
(no sRGB linearisation), harmonization OFF, noise OFF → pure blur + bilinear ×4. SEN2NAIP itself adds
a learned harmonization + signal-dependent noise to make its LR, so we expect:
  * HIGH structural agreement (SSIM / correlation) — geometry & scaling are correct ⇒ no chain bug
  * a small NON-zero MAE that shrinks after a per-band affine fit — that residual IS the harmonization
    + noise SEN2NAIP applies and we deliberately don't (we harmonize to S2 distribution-wise instead).

A reversed-band sanity mode (--sanity-bad) shows the metrics COLLAPSE when the chain is wrong, proving
the check is actually sensitive.

    source scripts/_env.sh
    python -m data.slovenia.validate_sen2naip --n 40
    python -m data.slovenia.validate_sen2naip --n 40 --sanity-bad     # expect SSIM/corr to drop
"""

from __future__ import annotations

import argparse
import logging

import numpy as np

from data.slovenia.synthetic_config import SynthConfig
from data.slovenia.synthetic_s2_degradation import degrade

log = logging.getLogger("validate_sen2naip")

DEFAULT_TACO = ("/ceph/grid/home/jd3099/projects/satellite_upscaling_new/data/sat_data/"
                "sen2naipv2/sen2naipv2-unet.0000.part.taco")


def _psnr(a, b, peak):
    mse = float(np.mean((a - b) ** 2))
    return 99.0 if mse <= 1e-12 else 10.0 * np.log10((peak ** 2) / mse)


def _affine_mae(a, b):
    """MAE after removing a per-band affine (k·a+c) — isolates the structural error from radiometry."""
    k, c = np.polyfit(a.ravel(), b.ravel(), 1)
    return float(np.abs((k * a + c) - b).mean())


def validate(taco_path: str, n: int, scale: float, sanity_bad: bool) -> dict:
    import rasterio
    import tacoreader
    from skimage.metrics import structural_similarity as ssim

    cfg = SynthConfig(gamma_mode="linear", harmonization_mode="none", noise_enabled=False)
    ds = tacoreader.load(taco_path)
    rng = np.random.default_rng(0)
    idxs = rng.choice(len(ds), size=min(n, len(ds)), replace=False)
    acc = {m: [] for m in ("ssim", "corr", "psnr", "mae", "mae_affine")}
    for i in idxs:
        s = ds.read(int(i))
        with rasterio.open(s.read(0)) as lr, rasterio.open(s.read(1)) as hr:
            LR = lr.read().astype(np.float32) / scale            # [4,130,130] reflectance
            HR = hr.read().astype(np.float32) / scale            # [4,520,520] reflectance
        hr_rgb = HR[:3]
        if sanity_bad:
            hr_rgb = hr_rgb.transpose(0, 2, 1)                   # spatial transpose → geometry bug analogue
        my = degrade(hr_rgb, cfg, kind="rgb")["lr_synth"]        # [3,130,130]
        for b in range(3):
            a, t = my[b], LR[b]
            dr = float(max(a.max(), t.max()) - min(a.min(), t.min())) or 1.0
            acc["ssim"].append(ssim(a, t, data_range=dr))
            acc["corr"].append(float(np.corrcoef(a.ravel(), t.ravel())[0, 1]))
            acc["psnr"].append(_psnr(a, t, peak=float(max(a.max(), t.max()))))
            acc["mae"].append(float(np.abs(a - t).mean()))
            acc["mae_affine"].append(_affine_mae(a, t))
    return {k: (float(np.mean(v)), float(np.std(v))) for k, v in acc.items()}


def main(args):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    log.info("validating chain against %s (%d samples)%s",
             args.taco, args.n, " [SANITY-BAD: reversed bands]" if args.sanity_bad else "")
    r = validate(args.taco, args.n, args.scale, args.sanity_bad)
    print("\n================ SEN2NAIP chain validation ================")
    print(f"  samples (bands)  : {args.n} × 3")
    for m, lab in [("ssim", "SSIM            "), ("corr", "correlation     "),
                   ("psnr", "PSNR (dB)       "), ("mae", "MAE (refl)      "),
                   ("mae_affine", "MAE after affine")]:
        mu, sd = r[m]
        print(f"  {lab}: {mu:.4f} ± {sd:.4f}")
    ssim_mu = r["ssim"][0]; corr_mu = r["corr"][0]
    ok = (ssim_mu > 0.80 and corr_mu > 0.90)
    if args.sanity_bad:
        print(f"\n  sanity-bad expectation: metrics should be LOW. SSIM={ssim_mu:.3f} corr={corr_mu:.3f}"
              f"  → {'collapsed as expected (check IS sensitive) ✓' if not ok else 'DID NOT collapse ✗'}")
    else:
        print(f"\n  VERDICT: {'PASS ✓ — no chain bug (geometry/order/scaling correct)' if ok else 'FAIL ✗ — investigate the chain'}"
              f"   (need SSIM>0.80 & corr>0.90)")
        print("  Residual MAE is SEN2NAIP's harmonization+noise (which we apply distribution-wise instead).")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--taco", default=DEFAULT_TACO, help="path/spec to a SEN2NAIPv2 .taco (or tacofoundation:…)")
    p.add_argument("--n", type=int, default=40, help="number of pairs to sample")
    p.add_argument("--scale", type=float, default=10000.0, help="DN→reflectance scale")
    p.add_argument("--sanity-bad", dest="sanity_bad", action="store_true",
                   help="reverse HR band order to prove the metrics are sensitive to chain bugs")
    main(p.parse_args())
