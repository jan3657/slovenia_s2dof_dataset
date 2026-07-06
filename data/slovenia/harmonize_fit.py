"""
data/slovenia/harmonize_fit.py
==============================
Fit + apply the GLOBAL distribution harmonization that maps synthetic-degraded DOF (linear light)
onto the real Sentinel-2 reflectance distribution (schema v5).

WHY distribution-based, not pixelwise-learned: DOF and real S2 are temporally/content-misaligned
(harvested fields, moved cars, new buildings, vegetation change, residual coreg). A pixelwise
harmonizer would learn that mismatch. A per-band MONOTONIC QUANTILE MAP only matches marginal
histograms, so it is robust to local date/content disagreement — it corrects colour/brightness/scale
without inventing pixel correspondences.

Fit (corpus-level, one transform reused for every tile):
  for a sample of pairs:
     src = degrade(HR) with harmonization OFF, noise OFF  → linear-light LR [3,128,128]
     tgt = real S2 lr_coreg                               → reflectance LR [3,128,128]
     mask out nodata, then percentile-trim per band (drops residual cloud=bright / shadow=dark)
     pool per-band src & tgt pixel samples
  per band: knots q∈[0,1]; map = (quantile(src,q) → quantile(tgt,q))   # monotonic by construction
  apply(x) = np.interp(x, src_q, tgt_q)                   # clamped at the ends, no extrapolation blow-up

    source scripts/_env.sh
    python -m data.slovenia.harmonize_fit --max-pairs 300        # fit + save the global transform
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import logging
from pathlib import Path

import numpy as np

from data.slovenia.synthetic_config import SynthConfig
from data.slovenia.synthetic_s2_degradation import degrade

log = logging.getLogger("harmonize_fit")
HARMONIZATION_VERSION = "dof2s2_quantile_v1"


# ── the fitted transform ──────────────────────────────────────────────────────
class Harmonizer:
    """Per-band monotonic quantile map. `maps[kind][band] = (src_q, tgt_q)`."""

    def __init__(self, maps: dict, meta: dict | None = None):
        self.maps = maps                    # {"rgb": [(src_q,tgt_q)×C], "nir": [(src_q,tgt_q)] | []}
        self.meta = meta or {}

    def apply(self, img_chw: np.ndarray, kind: str = "rgb") -> np.ndarray:
        img = np.asarray(img_chw, np.float32)
        band_maps = self.maps.get(kind)
        if not band_maps:                   # no map for this kind → identity (e.g. NIR not fit yet)
            return img
        out = np.empty_like(img)
        for c in range(img.shape[0]):
            src_q, tgt_q = band_maps[c if c < len(band_maps) else 0]
            out[c] = np.interp(img[c], np.asarray(src_q), np.asarray(tgt_q)).astype(np.float32)
        return out

    # —— serialization ——
    def to_dict(self) -> dict:
        def enc(bm):
            return [{"src_q": list(map(float, s)), "tgt_q": list(map(float, t))} for s, t in bm]
        return {"version": HARMONIZATION_VERSION,
                "maps": {k: enc(v) for k, v in self.maps.items()}, "meta": self.meta}

    def save(self, path) -> None:
        p = Path(path); p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(self.to_dict(), indent=2))
        log.info("saved harmonization → %s", p)

    @classmethod
    def from_dict(cls, d: dict) -> "Harmonizer":
        maps = {k: [(np.asarray(b["src_q"], np.float32), np.asarray(b["tgt_q"], np.float32)) for b in v]
                for k, v in d.get("maps", {}).items()}
        meta = dict(d.get("meta", {}))
        meta.setdefault("version", d.get("version", HARMONIZATION_VERSION))
        return cls(maps, meta)

    @classmethod
    def load(cls, path) -> "Harmonizer":
        return cls.from_dict(json.loads(Path(path).read_text()))


# ── pixel pooling ─────────────────────────────────────────────────────────────
def _valid_mask(tgt_chw: np.ndarray, p_lo: float, p_hi: float) -> np.ndarray:
    """Bool [H,W]: drop nodata (all-zero) + per-band percentile tails (cloud=bright, shadow/water=dark)."""
    tgt = np.asarray(tgt_chw, np.float32)
    nodata = tgt.sum(0) <= 0
    keep = ~nodata
    for c in range(tgt.shape[0]):
        band = tgt[c]
        finite = band[keep]
        if finite.size == 0:
            continue
        lo, hi = np.percentile(finite, [p_lo, p_hi])
        keep &= (band >= lo) & (band <= hi)
    return keep


def _fit_cfg(cfg: SynthConfig) -> SynthConfig:
    """Degradation cfg used for the SRC distribution: harmonization OFF, noise OFF (raw linear LR)."""
    return dataclasses.replace(cfg, harmonization_mode="none", noise_enabled=False)


def collect_pairs(pairs_dir: Path, cfg: SynthConfig, names, max_pairs, pixels_per_pair,
                  p_lo, p_hi, fit_nir):
    fcfg = _fit_cfg(cfg)
    src_pool = {"rgb": [[], [], []], "nir": [[]]}
    tgt_pool = {"rgb": [[], [], []], "nir": [[]]}
    n_used = 0
    rng = np.random.default_rng(0)
    for name in names:
        if max_pairs and n_used >= max_pairs:
            break
        p = pairs_dir / f"{name}.npz"
        if not p.exists():
            continue
        try:
            z = np.load(p, allow_pickle=True)
            if cfg.hr_key not in z or cfg.real_lr_key not in z:
                continue
            hr = z[cfg.hr_key].astype(np.float32)
            tgt = z[cfg.real_lr_key].astype(np.float32)                       # real S2 refl [3,128,128]
            src = degrade(hr, fcfg, kind="rgb")["lr_synth"]                   # linear LR [3,128,128]
        except Exception as e:
            log.warning("  %s: skip (%s)", name, repr(e)[:100]); continue
        if src.shape[-2:] != tgt.shape[-2:]:
            log.warning("  %s: shape mismatch src%s tgt%s → skip", name, src.shape, tgt.shape); continue
        keep = _valid_mask(tgt, p_lo, p_hi)
        idx = np.flatnonzero(keep.ravel())
        if idx.size == 0:
            continue
        if pixels_per_pair and idx.size > pixels_per_pair:
            idx = rng.choice(idx, pixels_per_pair, replace=False)
        for c in range(3):
            src_pool["rgb"][c].append(src[c].ravel()[idx])
            tgt_pool["rgb"][c].append(tgt[c].ravel()[idx])
        if fit_nir and cfg.real_lr_nir_key in z and (cfg.hr_nir_key in z):
            nsrc = degrade(z[cfg.hr_nir_key].astype(np.float32), fcfg, kind="nir")["lr_synth"]
            ntgt = np.asarray(z[cfg.real_lr_nir_key], np.float32)
            src_pool["nir"][0].append(nsrc.ravel()[idx]); tgt_pool["nir"][0].append(ntgt.ravel()[idx])
        n_used += 1
    return src_pool, tgt_pool, n_used


def fit_harmonization(pairs_dir, cfg: SynthConfig, names, *, max_pairs=300, pixels_per_pair=4000,
                      p_lo=2.0, p_hi=98.0, n_knots=256, fit_nir=False) -> Harmonizer:
    pairs_dir = Path(pairs_dir)
    src_pool, tgt_pool, n_used = collect_pairs(pairs_dir, cfg, names, max_pairs, pixels_per_pair,
                                               p_lo, p_hi, fit_nir)
    if n_used == 0:
        raise RuntimeError("no usable pairs found for harmonization fit")
    q = np.linspace(0.0, 1.0, n_knots)
    maps, npix = {}, 0
    for kind in ("rgb", "nir"):
        band_maps, ok = [], True
        nbands = 3 if kind == "rgb" else 1
        for c in range(nbands):
            if not src_pool[kind][c]:
                ok = False; break
            s = np.concatenate(src_pool[kind][c]); t = np.concatenate(tgt_pool[kind][c])
            npix = max(npix, s.size)
            sq = np.quantile(s, q).astype(np.float32)
            tq = np.quantile(t, q).astype(np.float32)
            sq = np.maximum.accumulate(sq)                # guarantee strictly usable for np.interp
            band_maps.append((sq, tq))
        if ok and band_maps:
            maps[kind] = band_maps
    meta = {"version": HARMONIZATION_VERSION,
            "n_pairs": int(n_used), "pixels_per_pair": pixels_per_pair, "n_pixels_band": int(npix),
            "p_trim": [p_lo, p_hi], "n_knots": n_knots, "gamma_mode": cfg.gamma_mode,
            "sigma_rgb": list(cfg.sigma_rgb), "sigma_nir": cfg.sigma_nir, "sr_factor": cfg.sr_factor,
            "note": "src=degraded DOF linear light (harm off, noise off); tgt=real S2 lr_coreg reflectance"}
    log.info("fit harmonization on %d pairs, ~%d px/band, kinds=%s", n_used, npix, list(maps))
    return Harmonizer(maps, meta)


# ── CLI ───────────────────────────────────────────────────────────────────────
def _load_names(corpus: Path, split: str | None):
    import csv
    mf = corpus / "manifest.csv"
    if mf.exists():
        rows = list(csv.DictReader(open(mf)))
        rows = [r for r in rows if r.get("quarantine") != "True"]
        if split:
            rows = [r for r in rows if r.get("split") == split]
        return [r["name"] for r in rows]
    return sorted(p.stem for p in (corpus / "pairs").glob("*.npz"))


def main(args):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    cfg = SynthConfig()
    corpus = Path(args.corpus)
    names = _load_names(corpus, args.split)
    log.info("fitting DOF→S2 harmonization on up to %d/%d pairs (split=%s)",
             args.max_pairs or len(names), len(names), args.split)
    h = fit_harmonization(corpus / "pairs", cfg, names, max_pairs=args.max_pairs,
                          pixels_per_pair=args.pixels_per_pair, p_lo=args.p_lo, p_hi=args.p_hi,
                          n_knots=args.n_knots, fit_nir=args.fit_nir)
    out = Path(args.out or cfg.harmonization_path)
    h.save(out)
    # quick sanity: report per-band median shift src→tgt
    for kind, bm in h.maps.items():
        for c, (sq, tq) in enumerate(bm):
            mid = len(sq) // 2
            log.info("  %s band %d: src_median=%.4f → tgt_median=%.4f  (range tgt %.4f..%.4f)",
                     kind, c, sq[mid], tq[mid], tq[0], tq[-1])
    print(f"\nwrote {out}\nNext: python -m data.slovenia.gen_synth_lr --limit 8 --debug")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--corpus", default="data/sat_data/slovenia_corpus")
    p.add_argument("--split", default="train", help="fit on this split only (default train; '' = all)")
    p.add_argument("--out", default=None, help="output json (default: SynthConfig.harmonization_path)")
    p.add_argument("--max-pairs", dest="max_pairs", type=int, default=300)
    p.add_argument("--pixels-per-pair", dest="pixels_per_pair", type=int, default=4000)
    p.add_argument("--p-lo", dest="p_lo", type=float, default=2.0)
    p.add_argument("--p-hi", dest="p_hi", type=float, default=98.0)
    p.add_argument("--n-knots", dest="n_knots", type=int, default=256)
    p.add_argument("--fit-nir", dest="fit_nir", action="store_true", help="also fit NIR (needs DOF NIR HR)")
    a = p.parse_args()
    if a.split == "":
        a.split = None
    main(a)
